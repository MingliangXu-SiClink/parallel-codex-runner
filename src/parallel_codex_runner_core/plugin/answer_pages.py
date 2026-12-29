"""Stable, byte-addressed pages of the final answer visible to a PCR client."""

from __future__ import annotations

import codecs
import hashlib
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Callable

from ..visible_paths import (
    CODEX_FILE_CITATION_PREFIX,
    WorkspacePathMapping,
    WorkspaceReferenceState,
    rewrite_workspace_references,
)
from .cache import LruCache, file_version, is_current_file
from .errors import PluginRunError

DEFAULT_FINAL_MESSAGE_PAGE_BYTES = 192 * 1024
MAX_FINAL_MESSAGE_PAGE_BYTES = 256 * 1024
FINAL_MESSAGE_READ_ATTEMPTS = 3
_SCAN_BYTES = 128 * 1024
_MAX_CACHED_ANSWER_BYTES = 2 * 1024 * 1024
_MAX_TRACKED_PATHS = 256


def _empty_page(*, has_more: bool = False) -> dict[str, Any]:
    return {
        "cursor": 0,
        "next_cursor": 0,
        "has_more": has_more,
        "total_bytes": 0,
        "message_id": "",
        "text": "",
    }


def _message_id(info: os.stat_result, digest: bytes | None) -> str:
    # Preserve the existing client-visible identity across daemon upgrades.
    identity = ":".join(map(str, file_version(info)[:4])).encode("ascii")
    if digest is not None:
        identity += b":" + digest
    return hashlib.sha256(identity).hexdigest()


@dataclass(frozen=True)
class _Presentation:
    digest: bytes
    # When the displayed bytes are identical to the artifact, keep only its
    # digest. Later pages seek directly into the independently verified file.
    rendered: bytes | None
    references: WorkspaceReferenceState


def _plain_digest(stream: BinaryIO, size: int) -> bytes | None:
    """Hash and validate a plain response with bounded memory, even across UTF-8 splits."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    digest = hashlib.sha256()
    tail = ""
    remaining = size
    while remaining:
        chunk = stream.read(min(remaining, _SCAN_BYTES))
        if not chunk:
            break  # The enclosing file version check will retry a truncation.
        remaining -= len(chunk)
        digest.update(chunk)
        text = tail + decoder.decode(chunk, final=not remaining)
        if CODEX_FILE_CITATION_PREFIX in text:
            return None
        tail = text[1 - len(CODEX_FILE_CITATION_PREFIX):]
    return digest.digest()


def _render(stream: BinaryIO, size: int, mapping: WorkspacePathMapping | None) -> _Presentation:
    references = WorkspaceReferenceState()
    if mapping is None and size > _SCAN_BYTES:
        digest = _plain_digest(stream, size)
        if digest is not None:
            return _Presentation(digest, None, references)
        stream.seek(0)
    # Directives and adopted-workspace links can straddle a page and change
    # the visible byte offsets. Resolve them before applying the cursor.
    raw = stream.read(size)
    text = raw.decode("utf-8")
    visible = rewrite_workspace_references(text, (mapping,) if mapping else (), state=references)
    if visible == text:
        return _Presentation(hashlib.sha256(raw).digest(), None, references)
    rendered = visible.encode("utf-8")
    return _Presentation(hashlib.sha256(rendered).digest(), rendered, references)


class FinalMessagePages:
    """One manager's bounded cache. No filesystem calls run under a shared lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: LruCache[tuple[Path, WorkspacePathMapping | None, tuple[int, ...]], _Presentation] = LruCache(8)

    def read(self, path: Path | None, *, cursor: int, max_bytes: int,
             mapping: WorkspacePathMapping | None) -> dict[str, Any]:
        def resolve(stream: BinaryIO, before: os.stat_result) -> _Presentation:
            assert path is not None
            key = path, mapping, file_version(before)
            with self._lock:
                cached = self._entries.get(key)
            if cached is not None and cached.references.is_current():
                return cached
            projection = _render(stream, before.st_size, mapping)
            if (len(projection.rendered or b"") <= _MAX_CACHED_ANSWER_BYTES
                    and len(projection.references.paths) <= _MAX_TRACKED_PATHS
                    and file_version(os.fstat(stream.fileno())) == key[2]):
                with self._lock:
                    self._entries.put(key, projection)
            return projection

        return _read_page(path, cursor, max_bytes, resolve)


def read_utf8_text_page(path: Path | None, *, cursor: int, max_bytes: int,
                        transform: Callable[[str], str] | None = None) -> dict[str, Any]:
    """One-off reader for raw artifacts or a caller-specified transform."""
    def resolve(stream: BinaryIO, before: os.stat_result) -> _Presentation:
        assert transform is not None
        value = transform(stream.read(before.st_size).decode("utf-8")).encode("utf-8")
        return _Presentation(hashlib.sha256(value).digest(), value, WorkspaceReferenceState())

    return _read_page(path, cursor, max_bytes, resolve if transform is not None else None)


def _read_page(
    path: Path | None,
    cursor: int,
    max_bytes: int,
    resolve: Callable[[BinaryIO, os.stat_result], _Presentation] | None,
) -> dict[str, Any]:
    if path is None or not path.is_file():
        return _empty_page()
    cursor = max(0, int(cursor))
    limit = min(max(4096, int(max_bytes)), MAX_FINAL_MESSAGE_PAGE_BYTES)
    for _ in range(FINAL_MESSAGE_READ_ATTEMPTS):
        try:
            with path.open("rb") as stream:
                before = os.fstat(stream.fileno())
                try:
                    projection = resolve(stream, before) if resolve else None
                    rendered = projection.rendered if projection else None
                    size = before.st_size if rendered is None else len(rendered)
                    if cursor > size:
                        cursor = 0
                    raw = _slice(stream, rendered, cursor, limit, size)
                    if cursor and raw and _continuation(raw[0]):
                        # A replaced message can leave a cursor inside a new scalar.
                        cursor = 0
                        raw = _slice(stream, rendered, 0, limit, size)
                    text = raw.decode("utf-8")
                except UnicodeDecodeError as error:
                    if is_current_file(stream, path, before):
                        raise PluginRunError("The saved Agent response is not valid UTF-8.") from error
                    cursor = 0
                    continue
                if not is_current_file(stream, path, before):
                    cursor = 0
                    continue
        except FileNotFoundError:
            return _empty_page()
        except OSError as error:
            raise PluginRunError(f"Cannot read the saved Agent response: {error}") from error

        return {
            "cursor": cursor,
            "next_cursor": cursor + len(raw),
            "has_more": cursor + len(raw) < size,
            "total_bytes": size,
            "message_id": _message_id(before, projection.digest if projection else None),
            "text": text,
        }
    # Agent output is still changing. Ask the normal poller for another page.
    return _empty_page(has_more=True)


def _continuation(byte: int) -> bool:
    return byte & 0xC0 == 0x80


def _slice(stream: BinaryIO, rendered: bytes | None, cursor: int, limit: int, size: int) -> bytes:
    if rendered is None:
        stream.seek(cursor)
        data = stream.read(min(size - cursor, limit + 1))
    else:
        data = rendered[cursor:cursor + limit + 1]
    if len(data) <= limit:
        return data
    end = limit
    while end > 0 and _continuation(data[end]):
        end -= 1
    if not end:
        raise UnicodeDecodeError("utf-8", data, 0, 1, "unexpected continuation byte")
    return data[:end]
