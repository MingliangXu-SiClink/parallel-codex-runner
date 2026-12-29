"""Project native history onto PCR messages and select UTF-8 bounded JSON pages."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable, Sequence

from ..models import CodexHistoryEntry
from ..visible_paths import WorkspacePathMapping, WorkspaceReferenceState, rewrite_workspace_references
from .cache import LruCache, file_fingerprint

DEFAULT_HISTORY_PAGE_BYTES = 512 * 1024
MAX_HISTORY_PAGE_BYTES = 640 * 1024
MAX_HISTORY_ENTRY_TEXT_BYTES = 256 * 1024


def history_payloads(
    entries: Sequence[CodexHistoryEntry],
    *,
    path_mappings: Sequence[WorkspacePathMapping] = (),
    reference_state: WorkspaceReferenceState | None = None,
) -> list[dict[str, str]]:
    """Preserve original message identities, fragmenting only unusually long text."""
    payloads = []
    for index, entry in enumerate(entries):
        text = entry.text
        if entry.category.strip().casefold() in {"output", "assistant", "agent_message"}:
            text = rewrite_workspace_references(text, path_mappings, state=reference_state)
        payload = {"category": entry.category, "text": text}
        if entry.id.strip():
            payload["id"] = entry.id
        if entry.turn_id.strip():
            payload["turn_id"] = entry.turn_id
        if entry.input_origin:
            payload["input_origin"] = entry.input_origin

        # At most four UTF-8 bytes per code point. Most messages need no
        # encoded copy until a client requests a page that contains them.
        if len(text) <= MAX_HISTORY_ENTRY_TEXT_BYTES // 4:
            payloads.append(payload)
            continue
        encoded = text.encode("utf-8")
        if len(encoded) <= MAX_HISTORY_ENTRY_TEXT_BYTES:
            payloads.append(payload)
            continue

        entry_id = entry.id.strip()
        start = 0
        while start < len(encoded):
            end = min(len(encoded), start + MAX_HISTORY_ENTRY_TEXT_BYTES)
            while end < len(encoded) and encoded[end] & 0xC0 == 0x80:
                end -= 1
            fragment_id = (f"{entry_id}:bytes:{start}" if entry_id else f"history-fragment:{index}:{start}")
            payloads.append(dict(payload, id=fragment_id, text=encoded[start:end].decode("utf-8")))
            start = end
    return payloads


def _encoded_size(payload: dict[str, str]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class _Projection:
    def __init__(self, rows: list[dict[str, str]], source_count: int, references: WorkspaceReferenceState):
        self.rows = rows
        self.source_count = source_count
        self.references = references
        self._sizes = [0] * len(rows)

    def page(self, cursor: int, limit: int, max_bytes: int) -> dict[str, Any]:
        cursor = min(len(self.rows), max(0, int(cursor)))
        limit = min(max(1, int(limit)), 100)
        max_bytes = min(max(4096, int(max_bytes)), MAX_HISTORY_PAGE_BYTES)
        entries = []
        used = 2  # JSON array brackets
        for index in range(cursor, min(cursor + limit, len(self.rows))):
            row = self.rows[index]
            if not self._sizes[index]:
                self._sizes[index] = _encoded_size(row)
            size = self._sizes[index] + (1 if entries else 0)
            # Always include one entry if available, even under a tiny budget.
            if entries and used + size > max_bytes:
                break
            entries.append(row.copy())
            used += size
            if used >= max_bytes:
                break
        end = cursor + len(entries)
        return {
            "cursor": cursor,
            "next_cursor": end,
            "has_more": end < len(self.rows),
            "total_entries": len(self.rows),
            "source_entries": self.source_count,
            "serialized_bytes": used,
            "byte_limit": max_bytes,
            "oversized_entry": used > max_bytes,
            "entries": entries,
        }


class HistorySnapshot:
    """Readers share projection and page sizes only for the same source revision."""

    def __init__(self, entries: Sequence[CodexHistoryEntry]) -> None:
        self._entries = tuple(entries)
        self._lock = threading.Lock()
        self._projections: LruCache[tuple[Any, ...], _Projection] = LruCache(2)

    def page(
        self, *, cursor: int = 0, limit: int = 50, max_bytes: int = DEFAULT_HISTORY_PAGE_BYTES,
        legacy_prompt: str = "", conversation_only: bool = False,
        mappings: Sequence[WorkspacePathMapping] = (),
    ) -> dict[str, Any]:
        key = legacy_prompt, conversation_only, tuple(mappings)
        with self._lock:
            cached = self._projections.get(key)
            if cached is None or not cached.references.is_current():
                cached = self._project(legacy_prompt, conversation_only, mappings)
                self._projections.put(key, cached)
            return cached.page(cursor, limit, max_bytes)

    def _project(
        self, legacy_prompt: str, conversation_only: bool, mappings: Sequence[WorkspacePathMapping],
    ) -> _Projection:
        history = self._entries
        if legacy_prompt:
            normalized = legacy_prompt.split()
            for index in range(len(history) - 1, -1, -1):
                if history[index].category == "user" and history[index].text.split() == normalized:
                    history = history[:index]
                    break
        source_count = len(history)
        if conversation_only:
            history = tuple(entry for entry in history if entry.category in {"user", "output"})
        references = WorkspaceReferenceState()
        rows = history_payloads(history, path_mappings=mappings, reference_state=references)
        return _Projection(rows, source_count, references)


class HistorySource:
    """Share one revision per session and boundary, independently of other sessions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshot: HistorySnapshot | None = None
        self._revision: tuple[Any, ...] = ()
        self._references = WorkspaceReferenceState()

    def snapshot(
        self,
        rollout: Path | None,
        mapping: Path,
        load: Callable[[WorkspaceReferenceState], Sequence[CodexHistoryEntry]],
    ) -> HistorySnapshot:
        # Native links are already rewritten during deduplication, before the
        # optional per-run mappings in HistorySnapshot. Both layers can change.
        with self._lock:
            revision = file_fingerprint(rollout), file_fingerprint(mapping)
            if (self._snapshot is not None and self._revision == revision
                    and self._references.is_current()):
                return self._snapshot
            references = WorkspaceReferenceState()
            snapshot = HistorySnapshot(load(references))
            self._snapshot = snapshot
            self._revision = revision
            self._references = references
            return snapshot
