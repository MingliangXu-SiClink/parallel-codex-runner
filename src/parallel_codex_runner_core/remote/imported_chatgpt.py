"""Durable workspace-scoped snapshots of user-selected ChatGPT transcripts."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from ..conversation_search import matching_excerpt
from .protocol import utc_now


MAX_CHUNK_PIECES = 8
MAX_PIECE_BYTES = 32 * 1024
MAX_TRANSCRIPT_BYTES = 64 * 1024 * 1024
MAX_TRANSCRIPT_PIECES = 100_000
MAX_SELECTED_MESSAGES = 400
MAX_QUERY_LENGTH = 256
PAGE_BYTES = 512 * 1024
# Folded text can expand. Keep enough overlap for a query that crosses pieces.
SEARCH_OVERLAP = MAX_QUERY_LENGTH * 4
IMPORT_NAMESPACE = uuid.UUID("1dfab65f-2c8b-446f-bda4-7cd7c02860ab")
ROLES = frozenset({"user", "assistant"})
SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_imports (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL UNIQUE,
    workspace_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    title TEXT NOT NULL,
    title_folded TEXT NOT NULL,
    message_count INTEGER NOT NULL,
    piece_count INTEGER NOT NULL,
    received INTEGER NOT NULL DEFAULT 0,
    text_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    complete INTEGER NOT NULL DEFAULT 0,
    UNIQUE (workspace_id, source_id)
);
CREATE INDEX IF NOT EXISTS chat_imports_workspace_list
    ON chat_imports(workspace_id, complete, sequence);
CREATE TABLE IF NOT EXISTS chat_import_pieces (
    conversation_id TEXT NOT NULL REFERENCES chat_imports(conversation_id) ON DELETE CASCADE,
    offset INTEGER NOT NULL,
    message_index INTEGER NOT NULL,
    message_offset INTEGER NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    text_bytes INTEGER NOT NULL,
    text_folded TEXT NOT NULL,
    PRIMARY KEY (conversation_id, offset)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS chat_import_pieces_message
    ON chat_import_pieces(conversation_id, message_index, message_offset);
"""


class ImportedChatGPTError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _text(value: Any, description: str, max_bytes: int, *, preserve_whitespace: bool = False) -> str:
    if not isinstance(value, str):
        raise ImportedChatGPTError("invalid_argument", f"{description} must be text")
    if not preserve_whitespace:
        value = value.strip()
    if not value or len(value.encode("utf-8")) > max_bytes:
        raise ImportedChatGPTError(
            "invalid_argument", f"{description} must contain 1–{max_bytes} UTF-8 bytes"
        )
    return value


def _integer(value: Any, description: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ImportedChatGPTError(
            "invalid_argument", f"{description} must be an integer between {low} and {high}"
        )
    return value


def _snapshot(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ImportedChatGPTError("invalid_argument", "Invalid ChatGPT export snapshot")
    return value


def _summary(row: sqlite3.Row) -> dict[str, Any]:
    summary = {
        name: row[name]
        for name in ("conversation_id", "source_id", "title", "message_count", "piece_count", "created_at")
    }
    if row["source_id"].startswith("codex:"):
        summary["source_kind"] = "codex"
    return summary


def _piece(row: sqlite3.Row) -> dict[str, Any]:
    return {"index": row["message_index"], "role": row["role"], "text": row["text"]}


def _piece_values(raw: Any) -> tuple[int, str, str]:
    if not isinstance(raw, dict):
        raise ImportedChatGPTError("invalid_argument", "Each imported message piece must be an object")
    role = raw.get("role")
    if not isinstance(role, str) or role not in ROLES:
        raise ImportedChatGPTError("invalid_argument", "Imported messages must be from the user or assistant")
    index = _integer(raw.get("index"), "Message index", 0, MAX_TRANSCRIPT_PIECES - 1)
    content = _text(raw.get("text"), "Message piece", MAX_PIECE_BYTES, preserve_whitespace=True)
    return index, role, content


def _page_item_bytes(item: dict[str, Any]) -> int:
    return 1 + len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class ImportedChatGPTStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._schema_lock = threading.Lock()
        self._initialized = False

    @contextmanager
    def _database(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self._schema_lock:
            if not self._initialized:
                self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                try:
                    os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                except FileExistsError:
                    pass
                with closing(sqlite3.connect(self.path, timeout=5)) as setup:
                    setup.execute("PRAGMA journal_mode=WAL")
                    setup.executescript(SCHEMA)
                self._initialized = True
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    @staticmethod
    def _import(
        db: sqlite3.Connection, workspace_id: str, conversation_id: str, *, complete: bool = True
    ) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM chat_imports WHERE workspace_id=? AND conversation_id=?",
            (workspace_id, conversation_id),
        ).fetchone()
        if row is None or (complete and not row["complete"]):
            raise ImportedChatGPTError("not_found", "ChatGPT conversation was not found in this workspace")
        return row

    @staticmethod
    def _check_snapshot(row: sqlite3.Row, snapshot_id: str) -> None:
        if row["snapshot_id"] != _snapshot(snapshot_id):
            raise ImportedChatGPTError("import_conflict", "This ChatGPT import changed. Open the export again.")

    def get(self, workspace_id: str, conversation_id: str) -> dict[str, Any]:
        with self._database() as db:
            return _summary(self._import(db, workspace_id, conversation_id))

    def find_source(self, workspace_id: str, source_id: str) -> dict[str, Any] | None:
        with self._database() as db:
            row = db.execute(
                "SELECT * FROM chat_imports WHERE workspace_id=? AND source_id=? AND complete=1",
                (workspace_id, source_id),
            ).fetchone()
            return _summary(row) if row is not None else None

    def begin(
        self, workspace_id: str, source_id: Any, snapshot_id: Any, title: Any,
        message_count: Any, piece_count: Any,
    ) -> dict[str, Any]:
        source_id = _text(source_id, "ChatGPT source ID", 512)
        snapshot_id = _snapshot(snapshot_id)
        title = _text(title, "ChatGPT conversation title", 4096, preserve_whitespace=True)
        message_count = _integer(message_count, "Message count", 1, MAX_TRANSCRIPT_PIECES)
        piece_count = _integer(piece_count, "Piece count", message_count, MAX_TRANSCRIPT_PIECES)
        conversation_id = "chatgpt:" + str(uuid.uuid5(IMPORT_NAMESPACE, f"{workspace_id}\0{source_id}"))
        with self._database(write=True) as db:
            row = db.execute(
                "SELECT * FROM chat_imports WHERE workspace_id=? AND source_id=?", (workspace_id, source_id)
            ).fetchone()
            if row is not None:
                if row["complete"]:
                    return {"import": _summary(row), "complete": True, "next_offset": row["received"]}
                if row["snapshot_id"] == snapshot_id:
                    if (row["title"], row["message_count"], row["piece_count"]) != (title, message_count, piece_count):
                        raise ImportedChatGPTError("import_conflict", "Metadata changed within the same ChatGPT export")
                    return {"import": _summary(row), "complete": False, "next_offset": row["received"]}
                # The author selected a newer snapshot of an unfinished upload.
                # Deleting the draft also removes its pieces in this transaction.
                db.execute("DELETE FROM chat_imports WHERE sequence=?", (row["sequence"],))
            db.execute(
                """INSERT INTO chat_imports
                   (conversation_id, workspace_id, source_id, snapshot_id, title, title_folded,
                    message_count, piece_count, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (conversation_id, workspace_id, source_id, snapshot_id, title, title.casefold(),
                 message_count, piece_count, utc_now()),
            )
            row = self._import(db, workspace_id, conversation_id, complete=False)
        return {"import": _summary(row), "complete": False, "next_offset": 0}

    def append(
        self, workspace_id: str, conversation_id: str, snapshot_id: str, offset: Any, pieces: Any
    ) -> dict[str, int]:
        offset = _integer(offset, "Upload offset", 0, MAX_TRANSCRIPT_PIECES)
        if not isinstance(pieces, list) or not 1 <= len(pieces) <= MAX_CHUNK_PIECES:
            raise ImportedChatGPTError("invalid_argument", f"Upload 1–{MAX_CHUNK_PIECES} message pieces at a time")
        values = [_piece_values(piece) for piece in pieces]
        with self._database(write=True) as db:
            row = self._import(db, workspace_id, conversation_id, complete=False)
            self._check_snapshot(row, snapshot_id)
            received = row["received"]
            if offset > received or offset + len(values) > row["piece_count"]:
                raise ImportedChatGPTError("import_conflict", "ChatGPT upload is outside the expected range")
            overlap = min(received - offset, len(values))
            if overlap:
                existing = db.execute(
                    """SELECT message_index, role, text FROM chat_import_pieces
                       WHERE conversation_id=? AND offset>=? AND offset<? ORDER BY offset""",
                    (conversation_id, offset, offset + overlap),
                )
                if list(map(tuple, existing)) != values[:overlap]:
                    raise ImportedChatGPTError("import_conflict", "A retried ChatGPT upload contains different text")
            if overlap == len(values):
                return {"next_offset": received}
            for offset, value in enumerate(values[overlap:], start=received):
                self._insert_piece(db, row, offset, value)
            next_offset = received + len(values) - overlap
            added_bytes = sum(len(value[2].encode("utf-8")) for value in values[overlap:])
            if row["text_bytes"] + added_bytes > MAX_TRANSCRIPT_BYTES:
                raise ImportedChatGPTError("import_too_large", "This ChatGPT conversation exceeds the 64 MiB text limit")
            db.execute(
                "UPDATE chat_imports SET received=?, text_bytes=text_bytes+? WHERE conversation_id=?",
                (next_offset, added_bytes, conversation_id),
            )
        return {"next_offset": next_offset}

    @staticmethod
    def _insert_piece(
        db: sqlite3.Connection, row: sqlite3.Row, offset: int, value: tuple[int, str, str]
    ) -> None:
        conversation_id = row["conversation_id"]
        index, role, content = value
        previous = db.execute(
            """SELECT message_index, message_offset, text_bytes, role, text_folded FROM chat_import_pieces
               WHERE conversation_id=? AND offset=?""", (conversation_id, offset - 1)
        ).fetchone()
        message_offset = 0
        folded = content.casefold()
        if previous is None:
            valid_index = index == 0
        elif index == previous["message_index"]:
            valid_index = role == previous["role"]
            message_offset = previous["message_offset"] + previous["text_bytes"]
            folded = previous["text_folded"][-SEARCH_OVERLAP:] + folded
        else:
            valid_index = index == previous["message_index"] + 1
        if not valid_index or index >= row["message_count"]:
            raise ImportedChatGPTError("invalid_argument", "ChatGPT message pieces must be uploaded in order")
        db.execute(
            """INSERT INTO chat_import_pieces
               (conversation_id, offset, message_index, message_offset, role, text, text_bytes, text_folded)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (conversation_id, offset, index, message_offset, role, content, len(content.encode("utf-8")), folded),
        )

    def finish(self, workspace_id: str, conversation_id: str, snapshot_id: str) -> dict[str, Any]:
        with self._database(write=True) as db:
            row = self._import(db, workspace_id, conversation_id, complete=False)
            self._check_snapshot(row, snapshot_id)
            if not row["complete"]:
                last = db.execute(
                    "SELECT message_index FROM chat_import_pieces WHERE conversation_id=? AND offset=?",
                    (conversation_id, row["piece_count"] - 1),
                ).fetchone()
                if row["received"] != row["piece_count"] or last is None or last[0] + 1 != row["message_count"]:
                    raise ImportedChatGPTError("import_incomplete", "Finish uploading the entire ChatGPT conversation")
                db.execute("UPDATE chat_imports SET complete=1, created_at=? WHERE sequence=?", (utc_now(), row["sequence"]))
                row = self._import(db, workspace_id, conversation_id)
        return _summary(row)

    def messages(self, workspace_id: str, conversation_id: str, cursor: Any, limit: Any) -> dict[str, Any]:
        cursor = _integer(cursor, "Message cursor", 0, MAX_TRANSCRIPT_PIECES)
        limit = min(_integer(limit, "Page size", 1, 2**31 - 1), 80)
        with self._database() as db:
            row = self._import(db, workspace_id, conversation_id)
            if cursor > row["piece_count"]:
                raise ImportedChatGPTError("invalid_argument", "Invalid ChatGPT message cursor")
            pieces: list[dict[str, Any]] = []
            page_size = 0
            for raw in db.execute(
                """SELECT message_index, role, text FROM chat_import_pieces
                   WHERE conversation_id=? AND offset>=? ORDER BY offset LIMIT ?""",
                (conversation_id, cursor, limit),
            ):
                piece = _piece(raw)
                page_size += _page_item_bytes(piece)
                if page_size > PAGE_BYTES:
                    break
                pieces.append(piece)
            next_cursor = cursor + len(pieces)
        return {"pieces": pieces, "next_cursor": next_cursor, "has_more": next_cursor < row["piece_count"]}

    @staticmethod
    def _append_page_item(
        items: list[dict[str, Any]], item: dict[str, Any], page_size: int, limit: int
    ) -> int | None:
        total = page_size + _page_item_bytes(item)
        if len(items) == limit or total > PAGE_BYTES:
            return None
        items.append(item)
        return total

    @staticmethod
    def _page_cursor(cursor: Any) -> int | None:
        if cursor == "":
            return None
        if not isinstance(cursor, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", cursor):
            raise ImportedChatGPTError("invalid_argument", "Invalid ChatGPT import cursor")
        return _integer(int(cursor), "Import cursor", 1, 2**63 - 1)

    def list(self, workspace_id: str, cursor: Any, limit: Any) -> dict[str, Any]:
        return self._list_or_search(workspace_id, cursor, limit, None)

    def search(self, workspace_id: str, query: Any, cursor: Any, limit: Any) -> dict[str, Any]:
        query = _text(query, "Search query", MAX_QUERY_LENGTH * 4)
        if len(query) > MAX_QUERY_LENGTH:
            raise ImportedChatGPTError("invalid_argument", "Search for up to 256 characters")
        return self._list_or_search(workspace_id, cursor, limit, query)

    def _list_or_search(self, workspace_id: str, cursor: Any, limit: Any, query: str | None) -> dict[str, Any]:
        cursor = self._page_cursor(cursor)
        limit = min(_integer(limit, "Page size", 1, 2**31 - 1), 60)
        sql = "SELECT * FROM chat_imports WHERE workspace_id=? AND complete=1"
        parameters: list[Any] = [workspace_id]
        if cursor is not None:
            sql += " AND sequence<?"
            parameters.append(cursor)
        sql += " ORDER BY sequence DESC"
        key = "matches" if query is not None else "imports"
        output: list[dict[str, Any]] = []
        page_size = 0
        last_sequence = 0
        has_more = False
        with self._database() as db:
            for row in db.execute(sql, parameters):
                item = _summary(row)
                if query is not None:
                    match = self._excerpt(db, row, query)
                    if match is None:
                        continue
                    excerpt, message_index = match
                    item = {"import": item, "excerpt": excerpt}
                    if message_index is not None:
                        item["message_index"] = message_index
                next_page_size = self._append_page_item(output, item, page_size, limit)
                if next_page_size is None:
                    has_more = True
                    break
                page_size = next_page_size
                last_sequence = row["sequence"]
        return {key: output, "next_cursor": str(last_sequence) if has_more else "", "has_more": has_more}

    @staticmethod
    def _excerpt(db: sqlite3.Connection, row: sqlite3.Row, query: str) -> tuple[str, int | None] | None:
        folded = query.casefold()
        if folded in row["title_folded"]:
            excerpt = matching_excerpt(row["title"], query)
            return (excerpt, None) if excerpt is not None else None
        match = db.execute(
            """SELECT offset, message_index, text FROM chat_import_pieces
               WHERE conversation_id=? AND instr(text_folded, ?) > 0 ORDER BY offset LIMIT 1""",
            (row["conversation_id"], folded),
        ).fetchone()
        if match is None:
            return None
        before: list[str] = []
        remaining = SEARCH_OVERLAP
        for part in db.execute(
            """SELECT text FROM chat_import_pieces
               WHERE conversation_id=? AND message_index=? AND offset<? ORDER BY offset DESC""",
            (row["conversation_id"], match["message_index"], match["offset"]),
        ):
            tail = part["text"][-remaining:]
            before.append(tail)
            remaining -= len(tail)
            if remaining <= 0:
                break
        after: list[str] = []
        remaining = SEARCH_OVERLAP
        for part in db.execute(
            """SELECT text FROM chat_import_pieces
               WHERE conversation_id=? AND message_index=? AND offset>? ORDER BY offset""",
            (row["conversation_id"], match["message_index"], match["offset"]),
        ):
            head = part["text"][:remaining]
            after.append(head)
            remaining -= len(head)
            if remaining <= 0:
                break
        text = "".join(reversed(before)) + match["text"] + "".join(after)
        excerpt = matching_excerpt(text, query)
        return (excerpt, match["message_index"]) if excerpt is not None else None

    @staticmethod
    def _too_large(max_bytes: int) -> ImportedChatGPTError:
        return ImportedChatGPTError(
            "import_context_too_large",
            f"Choose a smaller selection of imported messages (up to {max_bytes // 1024} KiB of text)",
        )

    @staticmethod
    def _range_bytes(
        db: sqlite3.Connection, conversation_id: str, index: int, start: int, end: int
    ) -> tuple[str, bytes]:
        role = ""
        parts = bytearray()
        for piece in db.execute(
            """SELECT message_offset, role, text FROM chat_import_pieces
               WHERE conversation_id=? AND message_index=? AND message_offset<?
               AND message_offset+text_bytes>? ORDER BY message_offset""",
            (conversation_id, index, end, start),
        ):
            role = piece["role"]
            offset = piece["message_offset"]
            parts.extend(piece["text"].encode("utf-8")[max(0, start - offset):end - offset])
        if len(parts) != end - start:
            raise ImportedChatGPTError("invalid_argument", "The imported text selection extends beyond its message")
        return role, bytes(parts)

    @staticmethod
    def _selected_range(
        db: sqlite3.Connection, conversation_id: str, index: int, start: int, end: int
    ) -> dict[str, Any]:
        role, parts = ImportedChatGPTStore._range_bytes(db, conversation_id, index, start, end)
        try:
            text = parts.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ImportedChatGPTError("invalid_argument", "The imported text selection cuts a UTF-8 character") from exc
        if not text.strip():
            raise ImportedChatGPTError("invalid_argument", "Select some text from the imported message")
        return {"index": index, "role": role, "text": text}

    def automatic_messages(
        self, workspace_id: str, conversation_id: str, *, max_bytes: int, max_messages: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return a bounded coherent suffix without loading the entire archive."""
        if max_bytes < 4 or max_messages < 1:
            raise ValueError("Imported context requires room for a message")
        with self._database() as db:
            record = self._import(db, workspace_id, conversation_id)
            selected: list[sqlite3.Row] = []
            remaining = max_bytes
            for row in db.execute(
                """SELECT message_index, MIN(role) AS role, SUM(text_bytes) AS size
                   FROM chat_import_pieces WHERE conversation_id=?
                   GROUP BY message_index ORDER BY message_index DESC LIMIT ?""",
                (conversation_id, max_messages),
            ):
                size = row["size"]
                index = row["message_index"]
                if size > remaining:
                    if not selected:
                        role, tail = self._range_bytes(db, conversation_id, index, size - remaining, size)
                        # Only the first code point can cross this suffix cut.
                        text = tail.decode("utf-8", errors="ignore")
                        return [{"index": index, "role": role, "text": text}], True
                    break
                selected.append(row)
                remaining -= size
            if not selected:
                return [], False
            # Start a reduced suffix at a user message when there is one in
            # the budget. Short conversations are retained in full.
            start = selected[-1]["message_index"]
            omitted = len(selected) < record["message_count"]
            if omitted:
                start = next(
                    (row["message_index"] for row in reversed(selected) if row["role"] == "user"),
                    start,
                )
            messages = self._joined_messages(db.execute(
                """SELECT message_index, role, text FROM chat_import_pieces
                   WHERE conversation_id=? AND message_index>=? ORDER BY message_index, message_offset""",
                (conversation_id, start),
            ))
            return messages, omitted

    def selected_messages(
        self, workspace_id: str, conversation_id: str, indices: Sequence[int], *, max_bytes: int,
        ranges: Mapping[int, tuple[int, int]] | None = None,
    ) -> list[dict[str, Any]]:
        ranges = {} if ranges is None else ranges
        with self._database() as db:
            row = self._import(db, workspace_id, conversation_id)
            if (not isinstance(indices, (list, tuple)) or not isinstance(ranges, Mapping)
                    or len(indices) + len(ranges) > MAX_SELECTED_MESSAGES):
                raise ImportedChatGPTError("invalid_argument", "Choose at most 400 imported messages")
            index_limit = row["message_count"] - 1
            full = {_integer(index, "Message index", 0, index_limit) for index in indices}
            if len(full) != len(indices) or full.intersection(ranges):
                raise ImportedChatGPTError("invalid_argument", "Choose each imported message only once")
            ranges = self._checked_ranges(ranges, index_limit)
            range_bytes = sum(end - start for start, end in ranges.values())
            if range_bytes > max_bytes:
                raise self._too_large(max_bytes)
            messages = self._selected_full_messages(db, conversation_id, sorted(full), max_bytes - range_bytes, max_bytes)
            for index, (start, end) in ranges.items():
                messages.append(self._selected_range(db, conversation_id, index, start, end))
            return sorted(messages, key=lambda message: message["index"])

    @staticmethod
    def _checked_ranges(
        ranges: Mapping[int, tuple[int, int]], index_limit: int
    ) -> dict[int, tuple[int, int]]:
        checked = {}
        for index, span in ranges.items():
            _integer(index, "Message index", 0, index_limit)
            if not isinstance(span, (list, tuple)) or len(span) != 2:
                raise ImportedChatGPTError("invalid_argument", "Invalid imported message selection")
            start = _integer(span[0], "Selection start", 0, MAX_TRANSCRIPT_BYTES - 1)
            end = _integer(span[1], "Selection end", start + 1, MAX_TRANSCRIPT_BYTES)
            checked[index] = (start, end)
        return checked

    def _selected_full_messages(
        self, db: sqlite3.Connection, conversation_id: str, indices: list[int], byte_budget: int, max_bytes: int
    ) -> list[dict[str, Any]]:
        if not indices:
            return []
        placeholders = ",".join("?" for _ in indices)
        arguments = (conversation_id, *indices)
        where = f"WHERE conversation_id=? AND message_index IN ({placeholders})"
        size = db.execute(f"SELECT SUM(text_bytes) FROM chat_import_pieces {where}", arguments).fetchone()[0]
        if size is None or size > byte_budget:
            raise self._too_large(max_bytes)
        return self._joined_messages(db.execute(
            f"SELECT message_index, role, text FROM chat_import_pieces {where} ORDER BY message_index, message_offset",
            arguments,
        ))

    @staticmethod
    def _joined_messages(pieces: Iterator[sqlite3.Row]) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for piece in pieces:
            if not messages or messages[-1]["index"] != piece["message_index"]:
                messages.append({"index": piece["message_index"], "role": piece["role"], "text": []})
            messages[-1]["text"].append(piece["text"])
        for message in messages:
            message["text"] = "".join(message["text"])
        return messages
