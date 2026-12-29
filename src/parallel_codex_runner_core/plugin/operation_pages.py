"""Byte-addressed output for one tool event, independent of the run manager."""
from __future__ import annotations

import hashlib
from io import BytesIO
import json
import os
import threading
from pathlib import Path
from typing import Any, BinaryIO, Callable, Mapping

from ..work_operations import operation_output_name, tool_item
from .cache import LruCache, file_version, is_current_file
from .errors import PluginRunError

_MAX_RECORD = 32 * 1024 * 1024
_MAX_CACHED_OUTPUT = 4 * 1024 * 1024
_MAX_PAGE = 64 * 1024


def _removed() -> dict[str, Any]:
    return {"text": "", "next_cursor": 0, "has_more": False, "total_bytes": 0, "availability": "removed"}


def _page(data: bytes, start: int, total: int, limit: int) -> dict[str, Any]:
    """Both readers supply one lookahead byte to detect a split scalar."""
    if data and data[0] & 0xC0 == 0x80:
        raise PluginRunError("The operation output cursor is invalid.")
    end = min(limit, len(data))
    while 0 < end < len(data) and data[end] & 0xC0 == 0x80:
        end -= 1
    try:
        text = data[:end].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PluginRunError("The operation output is not valid UTF-8.") from exc
    return {"text": text, "next_cursor": start + end, "has_more": start + end < total,
            "total_bytes": total, "availability": "available"}


def _indexed_page(path: Path, total: int, cursor: int, limit: int) -> dict[str, Any]:
    # Only the prefix published by this event belongs to it. Later appends
    # to the same operation must neither leak into it nor invalidate it.
    start = min(cursor, total)
    length = min(total - start, limit + 1)
    try:
        if path.parent.is_symlink() or path.is_symlink():
            return _removed()
        with path.open("rb") as source:
            if os.fstat(source.fileno()).st_size < total:
                return _removed()
            source.seek(start)
            data = source.read(length)
            if len(data) != length:
                return _removed()
    except OSError:
        return _removed()
    return _page(data, start, total, limit)


def _item(raw: str) -> Mapping[str, Any]:
    try:
        return tool_item(json.loads(raw)) or {}
    except (ValueError, TypeError):
        return {}


def _output(item: Mapping[str, Any]) -> bytes:
    for key in ("aggregated_output", "output", "stdout", "stderr"):
        value = item.get(key)
        if isinstance(value, str):
            return value.encode("utf-8")
    if isinstance(item.get("changes"), list):
        # Write directly into the byte representation clients page through.
        # A second full Unicode copy can be several times larger than the diff.
        diffs = BytesIO()
        for change in item["changes"]:
            if not isinstance(change, dict) or not isinstance(change.get("diff"), str):
                continue
            if diffs.tell():
                diffs.write(b"\n\n")
            diffs.write(str(change.get("path", "")).encode("utf-8"))
            diffs.write(b"\n")
            diffs.write(change["diff"].encode("utf-8"))
        if diffs.tell():
            return diffs.getvalue()
    if item.get("type") in {"web_search", "tool_call"}:
        parts = {key: item[key] for key in ("query", "arguments", "result", "results", "error")
                 if item.get(key) is not None}
        if parts:
            return json.dumps(parts, ensure_ascii=False, indent=2).encode("utf-8")
    return b""


def _verified_range(source: BinaryIO, offset: int, length: int, digest: str) -> bytes | None:
    source.seek(offset)
    data = source.read(length)
    if len(data) != length or hashlib.sha256(data).hexdigest() != digest:
        return None
    return data


class OperationOutputPages:
    """Keep up to four verified outputs per manager. Never cache a missing record."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: LruCache[tuple[Any, ...], bytes] = LruCache(4)

    def read(self, event: Mapping[str, Any], resolve: Callable[[str], Path], *,
             cursor: int, max_bytes: int) -> dict[str, Any]:
        cursor = max(0, int(cursor))
        limit = min(_MAX_PAGE, max(4096, int(max_bytes)))
        if event.get("pcr_output_unavailable"):
            return _removed()
        if "pcr_output_bytes" in event:
            total = event["pcr_output_bytes"]
            operation = event.get("pcr_work_operation")
            identity = operation.get("id") if isinstance(operation, dict) else None
            if type(total) is not int or total < 0 or not isinstance(identity, str) or not identity:
                raise PluginRunError("The operation output reference is invalid.")
            return _indexed_page(resolve(operation_output_name(identity)), total, cursor, limit)
        if "pcr_log_offset" in event:
            stream = event.get("stream")
            if stream not in ("stdout", "stderr"):
                raise PluginRunError("The operation log is unavailable.")
            output = self._record(resolve(f"{stream}.log"), event)
            if output is None:
                return _removed()
        else:
            output = _output(_item(str(event.get("text") or "")))
        start = min(cursor, len(output))
        return _page(output[start:start + limit + 1], start, len(output), limit)

    def _record(self, path: Path, event: Mapping[str, Any]) -> bytes | None:
        offset, length = event.get("pcr_log_offset"), event.get("pcr_log_length")
        digest = event.get("pcr_log_sha256")
        if type(offset) is not int or offset < 0 or type(length) is not int or not 0 < length <= _MAX_RECORD:
            raise PluginRunError("The recorded operation is too large to preview.")
        if not isinstance(digest, str) or len(digest) != 64:
            return None
        try:
            with path.open("rb") as source:
                before = os.fstat(source.fileno())
                if offset + length > before.st_size:
                    return None
                key = path, file_version(before), offset, length, digest
                with self._lock:
                    cached = self._records.get(key)
                if cached is not None and is_current_file(source, path, before):
                    return cached

                data = _verified_range(source, offset, length, digest)
                if data is None:
                    return None
                item = _item(data.decode("utf-8", errors="replace"))
                del data
                output = _output(item)
                # Appends can race a read on an active run. A verified range is
                # still readable, but do not memoize it under stale metadata.
                if is_current_file(source, path, before):
                    if len(output) <= _MAX_CACHED_OUTPUT:
                        with self._lock:
                            self._records.put(key, output)
                else:
                    with path.open("rb") as current:
                        if not os.path.samestat(before, os.fstat(current.fileno())):
                            return None
                        if _verified_range(current, offset, length, digest) is None:
                            return None
                return output
        except OSError:
            return None
