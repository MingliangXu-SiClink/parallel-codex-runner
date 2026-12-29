"""Read native Codex conversations without importing a CLI or a runner.

Resume uses a disposable cache of raw rows. Imports and reviews request only
visible messages within a byte limit and can supply an already verified source.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextlib import closing, nullcontext
from dataclasses import replace
from io import TextIOWrapper
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from .history_cache import HistoryCandidate, HistoryReadCache
from .history_origins import RECOVERY_CONTENT_KIND, RECOVERY_INPUT, RECOVERY_ORIGIN, retained_recovery_turns
from .models import CodexHistoryEntry
from .resume_history import logical_rollout, open_rollout, stored_rollout
from .scoped_history import readonly_database_uri
from .visible_paths import (
    WorkspacePathMapping,
    WorkspaceReferenceState,
    load_session_workspace_mappings,
    rewrite_workspace_references,
)

RESUME_JSONL_META_BYTES = 128 * 1024


def session_meta_thread_id(meta: dict[str, Any]) -> str:
    """Return the actual thread id from Codex session metadata."""
    return str(meta.get("id") or meta.get("session_id") or "").strip()


def jsonl_objects(data: bytes, *, discard_first_partial: bool = False) -> Iterator[dict[str, Any]]:
    if discard_first_partial:
        newline = data.find(b"\n")
        if newline < 0:
            return
        data = data[newline + 1 :]
    for raw_line in data.splitlines():
        try:
            value = json.loads(raw_line.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(value, dict):
            yield value


def find_rollout_path_for_session(codex_home: Path, session_id: str, *, include_compressed: bool = False) -> Path | None:
    database = codex_home / "state_5.sqlite"
    if database.exists():
        try:
            with closing(sqlite3.connect(readonly_database_uri(database), uri=True)) as connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(threads)")}
                fields = "rollout_path, history_mode" if "history_mode" in columns else "rollout_path"
                row = connection.execute(f"SELECT {fields} FROM threads WHERE id = ?", (session_id,)).fetchone()
            if row and row[0]:
                selected = Path(row[0]).expanduser()
                if include_compressed:
                    selected = stored_rollout(selected)
                if selected.is_file():
                    # Fork/revert rollouts share a stable thread id. Only the
                    # database identifies the selected physical generation.
                    with open_rollout(selected) as stream:
                        metadata = next((record for record in jsonl_objects(stream.read(RESUME_JSONL_META_BYTES))
                                         if record.get("type") == "session_meta" and isinstance(record.get("payload"), dict)), None)
                    if (not metadata and not selected.name.endswith(".jsonl.zst")
                            or metadata and session_meta_thread_id(metadata["payload"]) == session_id):
                        return selected
            if row and len(row) > 1 and row[1] == "paginated":
                return None
        except sqlite3.Error:
            pass
    sessions_root = codex_home / "sessions"
    if not sessions_root.exists():
        return None

    try:
        matches = sorted(
            (path for path in sessions_root.rglob(f"*{session_id}*.jsonl*")
             if path.suffix == ".jsonl" or (include_compressed and path.name.endswith(".jsonl.zst")
                                            and not logical_rollout(path).is_file())),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        matches = []
    if matches:
        for match in matches:
            if not match.name.endswith(".jsonl.zst") or _archived_rollout_matches(match, session_id):
                return match

    for path in sessions_root.rglob("*.jsonl"):
        try:
            with path.open("r", encoding="utf-8", errors="replace") as f:
                for _ in range(20):
                    line = f.readline()
                    if not line:
                        break
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    payload = obj.get("payload")
                    if obj.get("type") != "session_meta" or not isinstance(payload, dict):
                        continue
                    if session_meta_thread_id(payload) == session_id:
                        return path
                    # Once identified, this rollout cannot belong to the target
                    # session. Its later message bodies can be very large.
                    if session_meta_thread_id(payload):
                        break
        except OSError:
            continue
    return None


_INTERNAL_HISTORY_PREFIXES = (
    "# AGENTS.md instructions",
    "<apps_instructions>",
    "<collaboration_mode>",
    "<environment_context>",
    "<permissions instructions>",
    "<recommended_plugins>",
    "<skills_instructions>",
)


def codex_history_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(text for item in value if (text := codex_history_text(item)))
    if isinstance(value, dict):
        for key in ("message", "text", "input_text", "output_text", "content", "summary", "reasoning"):
            text = codex_history_text(value.get(key))
            if text:
                return text
    return ""


def is_internal_codex_history_message(text: str) -> bool:
    stripped = text.lstrip()
    return any(stripped.startswith(prefix) for prefix in _INTERNAL_HISTORY_PREFIXES)


def clean_codex_history_text(category: str, text: str) -> str:
    if category != "thought":
        return text.strip()
    return "\n".join(line for line in text.splitlines() if line.strip() != "<!-- -->").strip()


_OAI_MEMORY_CITATION_PATTERN = re.compile(
    r"<oai-mem-citation\b[^>]*>.*?</oai-mem-citation\s*>",
    re.IGNORECASE | re.DOTALL,
)


def comparable_codex_history_text(category: str, text: str) -> str:
    """Normalize mirrored Codex events without changing retained history text."""
    value = text
    if category == "output":
        value = _OAI_MEMORY_CITATION_PATTERN.sub("", value)
    return " ".join(value.split())


def history_rollout_path(
    codex_home: Path, session_id: str, rollout_path: str | Path | None,
) -> Path | None:
    """Resolve a stale or missing index entry exactly as the history reader does."""
    if rollout_path:
        path = stored_rollout(Path(rollout_path).expanduser())
        if path.is_file():
            return path
    return find_rollout_path_for_session(codex_home, session_id, include_compressed=True)


def load_codex_session_history(
    codex_home: Path,
    session_id: str,
    rollout_path: str | Path | None = None,
    max_lines: int | None = None,
    *,
    reference_state: WorkspaceReferenceState | None = None,
) -> list[CodexHistoryEntry]:
    """Load the readable conversation from one Codex rollout JSONL file."""
    path = history_rollout_path(codex_home, session_id, rollout_path)
    if path is None or not path.is_file():
        raise FileNotFoundError(f"Codex rollout not found for session {session_id}")
    path_mappings = load_session_workspace_mappings(codex_home, session_id)
    cache = HistoryReadCache(codex_home, path, session_id, max_lines)
    fingerprint = cache.fingerprint()
    candidates = cache.load(fingerprint)
    if candidates is None:
        candidates = read_candidates(path, session_id, max_lines)
        cache.store(fingerprint, candidates)
    return merge_candidates(candidates, path_mappings, reference_state=reference_state)


def _archived_rollout_matches(path: Path, session_id: str) -> bool:
    with open_rollout(path) as stream:
        records = jsonl_objects(stream.read(RESUME_JSONL_META_BYTES))
        metadata = next((r.get("payload") for r in records if r.get("type") == "session_meta"), None)
        return isinstance(metadata, dict) and session_meta_thread_id(metadata) == session_id


def read_candidates(
    path: Path, session_id: str, max_lines: int | None, *,
    line_source: Iterable[str] | None = None, visible_only: bool = False,
    max_content_bytes: int | None = None,
) -> list[HistoryCandidate]:
    candidates: list[HistoryCandidate] = []
    current_turn_id = ""
    current_cwd = ""
    recovery_turns: set[str] = set()
    checked_workspaces: set[str] = set()
    first_users: dict[str, tuple[str, str, set[str]]] = {}
    content_bytes = 0
    if line_source is None and path.name.endswith(".jsonl.zst") and not _archived_rollout_matches(path, session_id):
        raise ValueError("Archived Codex history does not match the selected session")
    stream = (TextIOWrapper(open_rollout(path), encoding="utf-8", errors="replace")
              if line_source is None else nullcontext(line_source))
    with stream as f:
        for line_number, line in enumerate(f):
            if max_lines is not None and line_number >= max(0, int(max_lines)):
                break
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            payload = obj.get("payload")
            if not isinstance(payload, dict):
                continue

            obj_type = str(obj.get("type") or "")
            payload_type = str(payload.get("type") or "")
            metadata = payload.get("internal_chat_message_metadata_passthrough")
            turn_id = str(metadata.get("turn_id") or "") if isinstance(metadata, dict) else ""
            resolved_turn_id = turn_id or current_turn_id
            if obj_type == "turn_context":
                current_cwd = str(payload.get("cwd") or current_cwd)
                continue
            if (obj_type == "response_item" and payload_type == "message"
                    and payload.get("role") == "developer" and isinstance(metadata, dict)
                    and RECOVERY_CONTENT_KIND in (metadata.get("content_item_kinds") or [])
                    and resolved_turn_id):
                recovery_turns.add(resolved_turn_id)
                continue
            if obj_type == "event_msg" and payload_type == "task_started":
                current_turn_id = str(payload.get("turn_id") or "")
                continue
            category = ""
            source = ""
            text = ""
            if obj_type == "session_meta":
                rollout_session_id = session_meta_thread_id(payload)
                if rollout_session_id and rollout_session_id != session_id:
                    raise ValueError(
                        f"Codex rollout session mismatch: expected {session_id}, found {rollout_session_id}"
                    )
                current_cwd = str(payload.get("cwd") or current_cwd)
                continue
            if obj_type == "event_msg":
                source = "event"
                if payload_type == "user_message":
                    category = "user"
                    text = codex_history_text(payload.get("message"))
                elif payload_type == "agent_reasoning" and not visible_only:
                    category = "thought"
                    text = codex_history_text(
                        payload.get("message") or payload.get("text") or payload.get("reasoning")
                    )
                elif payload_type == "agent_message":
                    category = "output"
                    text = codex_history_text(payload.get("message"))
            elif obj_type == "response_item":
                source = "response"
                if payload_type == "message":
                    role = str(payload.get("role") or "")
                    if role == "user":
                        category = "user"
                    elif role == "assistant":
                        category = "output"
                    text = codex_history_text(payload.get("content"))
                elif payload_type == "reasoning" and not visible_only:
                    category = "thought"
                    text = codex_history_text(payload.get("summary"))

            text = clean_codex_history_text(category, text)
            if not category or not text:
                continue
            if category == "user" and is_internal_codex_history_message(text):
                continue
            if max_content_bytes is not None:
                content_bytes += len(text.encode("utf-8"))
                if content_bytes > max_content_bytes:
                    raise ValueError("The visible Codex conversation is too large to import in one snapshot")
            origin = ""
            if category == "user" and resolved_turn_id:
                first = first_users.get(resolved_turn_id)
                if first is None:
                    if text == RECOVERY_INPUT:
                        if resolved_turn_id not in recovery_turns and current_cwd not in checked_workspaces:
                            checked_workspaces.add(current_cwd)
                            recovery_turns.update(retained_recovery_turns(current_cwd, session_id))
                        if resolved_turn_id in recovery_turns:
                            origin = RECOVERY_ORIGIN
                    first_users[resolved_turn_id] = (text, origin, {source})
                elif first[0] == text and source not in first[2]:
                    # Native event/response mirrors share provenance. A later
                    # human message in the same turn does not inherit it.
                    origin = first[1]
                    first[2].add(source)
            candidates.append(
                (
                    line_number,
                    source,
                    resolved_turn_id,
                    CodexHistoryEntry(
                        category,
                        text,
                        id=f"history:{session_id}:{line_number}",
                        turn_id=resolved_turn_id,
                        input_origin=origin,
                    ),
                )
            )

    return candidates


class _PendingMessage:
    """Collect a single turn's fragments without rebuilding its growing prefix."""

    def __init__(self, source: str, turn: str, entry: CodexHistoryEntry):
        self.source = source
        self.turn = turn
        self.entry = entry
        self.parts: list[str] = []
        self._size: int | None = None

    def finish(self) -> CodexHistoryEntry:
        if not self.parts:
            return self.entry
        return replace(self.entry, text="\n".join(self.parts))

    def accept(self, source: str, turn: str, entry: CodexHistoryEntry) -> bool:
        if self.entry.category != entry.category or self.entry.input_origin != entry.input_origin:
            return False
        same_turn = bool(turn and turn == self.turn)
        if not same_turn and source == self.source:
            return False

        incoming = comparable_codex_history_text(entry.category, entry.text)
        if self._size is None or self._size == len(incoming):
            current = comparable_codex_history_text(entry.category, self.finish().text)
            if current == incoming:
                # Prefer the clean native event to its citation-enriched mirror.
                if source == "event" and self.source != "event":
                    self.source, self.turn, self.entry = source, turn, entry
                    self.parts.clear()
                    self._size = None
                return True
            self._size = _comparable_size(entry.category, current)
        if not same_turn:
            return False

        if not self.parts:
            self.parts.append(self.entry.text)
        self.parts.append(entry.text)
        if not self.entry.turn_id and entry.turn_id:
            self.entry = replace(self.entry, turn_id=entry.turn_id)
        size = _comparable_size(entry.category, incoming)
        if size is None or self._size is None:
            self._size = None
        elif size:
            # Normalization collapses the joining newline to one space.
            self._size += size + int(self._size > 0)
        return True


_OPEN_MEMORY_CITATION = re.compile(r"<oai-mem-citation\b", re.IGNORECASE)


def _comparable_size(category: str, normalized: str) -> int | None:
    # Complete citations have already been stripped. If an opening tag is
    # still present, its closing tag may be in the next fragment. Compare
    # the full text until it closes instead of relying on separate lengths.
    if category == "output" and _OPEN_MEMORY_CITATION.search(normalized):
        return None
    return len(normalized)


def merge_candidates(
    candidates: Sequence[HistoryCandidate], path_mappings: Sequence[WorkspacePathMapping],
    *,
    reference_state: WorkspaceReferenceState | None = None,
) -> list[CodexHistoryEntry]:
    """Drop duplicate mirrors and keep the first native ID for each combined message."""
    if reference_state is None:
        reference_state = WorkspaceReferenceState()
    history: list[CodexHistoryEntry] = []
    pending: _PendingMessage | None = None
    seen: set[tuple[str, str, str, str]] = set()
    for _line_number, source, turn, entry in sorted(candidates, key=lambda item: item[0]):
        if entry.category == "output":
            text = rewrite_workspace_references(entry.text, path_mappings, state=reference_state)
            if text != entry.text:
                entry = replace(entry, text=text)
        key = (turn, entry.category, entry.text, entry.input_origin)
        if key in seen:
            continue
        seen.add(key)
        if pending is not None:
            if pending.accept(source, turn, entry):
                continue
            history.append(pending.finish())
        pending = _PendingMessage(source, turn, entry)
    if pending is not None:
        history.append(pending.finish())
    return history


def read_visible_history(
    path: Path,
    session_id: str,
    *,
    max_content_bytes: int,
    max_lines: int | None = None,
    line_source: Iterable[str] | None = None,
) -> list[CodexHistoryEntry]:
    """Read visible turns in native order, preserving input provenance for the caller."""
    candidates = read_candidates(
        path, session_id, max_lines, line_source=line_source,
        visible_only=True, max_content_bytes=max_content_bytes,
    )
    return [item for item in merge_candidates(candidates, ()) if item.category in {"user", "output"}]
