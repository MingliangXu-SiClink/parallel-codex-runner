"""Browse the host Codex index and copy a selected visible transcript."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from ..app import codex_subagent_parent_thread_id, get_codex_home
from ..native_history import read_visible_history, session_meta_thread_id
from ..history_origins import RECOVERY_ORIGIN
from ..resume_history import resolve_resume_history, stored_rollout
from ..scoped_history import readonly_database_uri
from .imported_chatgpt import (
    MAX_CHUNK_PIECES,
    MAX_PIECE_BYTES,
    MAX_TRANSCRIPT_BYTES,
    MAX_TRANSCRIPT_PIECES,
    PAGE_BYTES,
    ImportedChatGPTError,
    ImportedChatGPTStore,
    _integer,
    _page_item_bytes,
)


THREAD_ID = r"[A-Za-z0-9_-]{1,128}"
THREAD_FIELDS = (
    "id", "cwd", "title", "first_user_message", "preview", "source", "thread_source",
    "parent_thread_id", "rollout_path", "archived",
)
DATE_FIELDS = ("recency_at_ms", "recency_at", "updated_at_ms", "updated_at", "created_at_ms", "created_at")


def _activity_date(timestamp: int) -> str | None:
    if timestamp <= 0:
        return None
    try:
        seconds = timestamp / 1000 if timestamp >= 100_000_000_000 else timestamp
        return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _fit_title(text: str) -> str:
    encoded = text.encode("utf-8")
    return text if len(encoded) <= 4096 else encoded[:4093].decode("utf-8", errors="ignore") + "…"


@dataclass(frozen=True)
class NativeCodexConversation:
    session_id: str
    title: str
    workspace: str
    updated_at: str | None
    archived: bool
    rollout: Path

    def summary(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id, "title": self.title, "workspace": self.workspace,
            "updated_at": self.updated_at, "archived": self.archived,
        }


class CodexImportCatalog:
    def __init__(self, home: Path | None = None) -> None:
        self._configured_home = home

    @property
    def home(self) -> Path:
        return self._configured_home or get_codex_home()

    @property
    def _history_roots(self) -> tuple[Path, ...]:
        return tuple((self.home / name).resolve() for name in ("sessions", "archived_sessions"))

    @contextmanager
    def _index(self) -> Iterator[tuple[sqlite3.Connection, dict[str, bool]]]:
        database = self.home / "state_5.sqlite"
        if not database.is_file():
            raise ImportedChatGPTError("codex_database_unavailable", "No local Codex conversation database was found")
        try:
            with closing(sqlite3.connect(readonly_database_uri(database), uri=True, timeout=0.75)) as db:
                db.execute("PRAGMA query_only=ON")
                db.row_factory = sqlite3.Row
                columns = {str(row[1]): bool(row[3]) for row in db.execute("PRAGMA table_info(threads)")}
                if not {"id", "cwd", "rollout_path"}.issubset(columns):
                    raise ImportedChatGPTError("codex_database_unavailable", "This Codex conversation database format is unsupported")
                yield db, columns
        except sqlite3.Error as exc:
            raise ImportedChatGPTError("codex_database_unavailable", "Could not read the local Codex conversation database") from exc

    @staticmethod
    def _fields(columns: dict[str, bool]) -> tuple[str, str]:
        fields = ", ".join(field for field in (*THREAD_FIELDS, *DATE_FIELDS) if field in columns)
        # Use the native indexed column as-is. An expression such as
        # COALESCE(date,...) forces SQLite to read and sort every conversation.
        activity = next((field for field in DATE_FIELDS if field in columns), "0")
        return fields, activity

    @staticmethod
    def _visible(data: dict[str, Any]) -> bool:
        source = data.get("source")
        source_type = str(data.get("thread_source") or "").strip().lower()
        return (
            re.fullmatch(THREAD_ID, str(data.get("id") or "")) is not None
            and bool(data.get("rollout_path"))
            and source_type != "subagent"
            and not str(source or "").lstrip().startswith('{"subagent"')
            and codex_subagent_parent_thread_id(source, source_type, data.get("parent_thread_id")) is None
        )

    @staticmethod
    def _summary(data: dict[str, Any]) -> dict[str, Any]:
        session_id = str(data["id"])
        title = next(
            (value for name in ("title", "first_user_message", "preview")
             if isinstance(value := data.get(name), str) and value.strip()),
            session_id,
        )
        return {
            "session_id": session_id, "title": _fit_title(title),
            "workspace": str(data.get("cwd") or ""),
            "updated_at": _activity_date(next(
                (value for field in DATE_FIELDS if type(value := data.get(field)) is int and value > 0),
                0,
            )),
            "archived": bool(data.get("archived")),
        }

    def catalog(self, query: Any, cursor: Any, limit: Any, include_archived: Any) -> dict[str, Any]:
        if not isinstance(query, str) or len(query) > 256 or type(include_archived) is not bool:
            raise ImportedChatGPTError("invalid_argument", "Invalid Codex conversation search")
        limit = min(_integer(limit, "Page size", 1, 2**31 - 1), 60)
        token = re.fullmatch(rf"(null|-?\d{{1,19}}):({THREAD_ID})", cursor) if isinstance(cursor, str) and cursor else None
        if cursor != "" and token is None:
            raise ImportedChatGPTError("invalid_argument", "Invalid Codex conversation cursor")
        folded = query.strip().casefold()
        page: list[dict[str, Any]] = []
        page_bytes = 0
        next_cursor = ""
        has_more = False
        with self._index() as (db, columns):
            fields, activity = self._fields(columns)
            where = ["rollout_path IS NOT NULL", "rollout_path != ''"]
            arguments: list[Any] = []
            if "archived" in columns and not include_archived:
                where.append("COALESCE(archived, 0)=0")
            if token is not None:
                if activity == "0":
                    where.append("id < ?")
                    arguments.append(token[2])
                elif token[1] == "null":
                    where.append(f"{activity} IS NULL AND id < ?")
                    arguments.append(token[2])
                else:
                    sort_time = _integer(int(token[1]), "Cursor activity", -(2**63), 2**63 - 1)
                    before = f"({activity}, id) < (?, ?)"
                    where.append(before if columns[activity] else f"({before} OR {activity} IS NULL)")
                    arguments.extend((sort_time, token[2]))
            rows = db.execute(
                f"SELECT {fields}, {activity} AS sort_time FROM threads "
                f"WHERE {' AND '.join(where)} ORDER BY sort_time DESC, id DESC",
                arguments,
            )
            for row in rows:
                data = dict(row)
                if not self._visible(data):
                    continue
                summary = self._summary(data)
                fields = (summary["title"], summary["workspace"], data.get("first_user_message"), data.get("preview"))
                if folded and not any(isinstance(text, str) and folded in text.casefold() for text in fields):
                    continue
                page_bytes += _page_item_bytes(summary)
                if len(page) == limit or page_bytes > PAGE_BYTES:
                    has_more = True
                    break
                page.append(summary)
                sort_time = row["sort_time"] if row["sort_time"] is not None else "null"
                next_cursor = f"{sort_time}:{summary['session_id']}"
        return {"sessions": page, "next_cursor": next_cursor if has_more else "", "has_more": has_more}

    def resolve(self, session_id: Any) -> NativeCodexConversation:
        if not isinstance(session_id, str) or not re.fullmatch(THREAD_ID, session_id):
            raise ImportedChatGPTError("invalid_argument", "Invalid Codex conversation ID")
        with self._index() as (db, columns):
            fields, activity = self._fields(columns)
            row = db.execute(
                f"SELECT {fields}, {activity} AS sort_time FROM threads WHERE id=?", (session_id,),
            ).fetchone()
        if row is None or not self._visible(dict(row)):
            raise ImportedChatGPTError("not_found", "The selected conversation is missing from the local Codex index")
        path = Path(row["rollout_path"]).expanduser()
        if not path.is_absolute():
            path = self.home / path
        try:
            path = stored_rollout(path).resolve(strict=True)
            if (
                not path.is_file() or not path.name.endswith((".jsonl", ".jsonl.zst"))
                or not any(path.is_relative_to(root) for root in self._history_roots)
            ):
                raise ValueError("Codex history is outside its expected directories")
        except (OSError, RuntimeError, ValueError) as exc:
            raise ImportedChatGPTError("codex_history_unavailable", "The selected Codex history could not be opened") from exc
        return NativeCodexConversation(**self._summary(dict(row)), rollout=path)

    def _snapshot(self, record: NativeCodexConversation) -> tuple[list[dict[str, Any]], int, str]:
        try:
            history = resolve_resume_history(self.home, record.rollout, allowed_roots=self._history_roots)
            metadata = history.segments[-1].metadata.get("payload") or {}
            if session_meta_thread_id(metadata) != record.session_id:
                raise ValueError("Codex history does not match the selected conversation")
            entries = read_visible_history(
                record.rollout, record.session_id, line_source=history.lines(record.session_id),
                max_content_bytes=4 * MAX_TRANSCRIPT_BYTES,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise ImportedChatGPTError(
                "codex_history_unavailable", "The complete Codex history could not be read. Reopen the conversation and try again.",
            ) from exc
        messages = [entry for entry in entries if entry.input_origin != RECOVERY_ORIGIN]
        if not messages:
            raise ImportedChatGPTError("codex_history_unavailable", "This Codex conversation has no visible messages yet")
        digest = hashlib.sha256(record.title.encode("utf-8"))
        pieces: list[dict[str, Any]] = []
        byte_count = 0
        for index, message in enumerate(messages):
            content = message.text.encode("utf-8")
            byte_count += len(content)
            if byte_count > MAX_TRANSCRIPT_BYTES:
                raise ImportedChatGPTError("import_too_large", "This Codex conversation exceeds the 64 MiB text limit")
            role = "assistant" if message.category == "output" else "user"
            digest.update(role.encode("ascii"))
            digest.update(len(content).to_bytes(8, "big"))
            digest.update(content)
            offset = 0
            while offset < len(content):
                end = min(offset + MAX_PIECE_BYTES, len(content))
                while end < len(content) and content[end] & 0xc0 == 0x80:
                    end -= 1
                pieces.append({"index": index, "role": role, "text": content[offset:end].decode("utf-8")})
                if len(pieces) > MAX_TRANSCRIPT_PIECES:
                    raise ImportedChatGPTError("import_too_large", "This Codex conversation contains too many messages to import")
                offset = end
        return pieces, len(messages), digest.hexdigest()

    def preview(self, session_id: Any, cursor: Any, limit: Any) -> dict[str, Any]:
        cursor = _integer(cursor, "Message cursor", 0, MAX_TRANSCRIPT_PIECES)
        limit = min(_integer(limit, "Page size", 1, 2**31 - 1), 80)
        record = self.resolve(session_id)
        pieces, message_count, snapshot_id = self._snapshot(record)
        if cursor > len(pieces):
            raise ImportedChatGPTError("invalid_argument", "Invalid Codex message cursor")
        page: list[dict[str, Any]] = []
        page_bytes = 0
        for piece in pieces[cursor:cursor + limit]:
            page_bytes += _page_item_bytes(piece)
            if page_bytes > PAGE_BYTES:
                break
            page.append(piece)
        next_cursor = cursor + len(page)
        return {
            "session": record.summary(), "pieces": page, "next_cursor": next_cursor,
            "has_more": next_cursor < len(pieces), "message_count": message_count, "snapshot_id": snapshot_id,
        }

    def select(
        self, workspace_id: str, session_id: Any, archive: ImportedChatGPTStore,
    ) -> dict[str, Any]:
        record = self.resolve(session_id)
        source_id = f"codex:{record.session_id}"
        if existing := archive.find_source(workspace_id, source_id):
            return {"import": existing, "duplicate": True}
        pieces, message_count, snapshot_id = self._snapshot(record)
        opened = archive.begin(workspace_id, source_id, snapshot_id, record.title, message_count, len(pieces))
        if opened["complete"]:
            return {"import": opened["import"], "duplicate": True}
        conversation_id = opened["import"]["conversation_id"]
        offset = opened["next_offset"]
        while offset < len(pieces):
            response = archive.append(
                workspace_id, conversation_id, snapshot_id, offset, pieces[offset:offset + MAX_CHUNK_PIECES],
            )
            offset = response["next_offset"]
        return {"import": archive.finish(workspace_id, conversation_id, snapshot_id), "duplicate": False}
