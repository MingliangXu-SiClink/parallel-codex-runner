"""Bounded-memory, literal search of saved conversation text."""

from __future__ import annotations

import codecs
from pathlib import Path


_READ_BYTES = 64 * 1024
_BEFORE = 60
_AFTER = 120


def _source_index(text: str, offset: int) -> int:
    """Map a folded code point (even inside 'ß' -> 'ss') to its source."""
    # Python folds a character into at least one code point. Skip whole
    # blocks in C and inspect only a block containing an expansion.
    for base in range(0, len(text), 1024):
        block = text[base:base + 1024]
        width = len(block.casefold())
        if offset >= width:
            offset -= width
        elif len(block) == width:
            return base + offset
        else:
            for index, character in enumerate(block):
                offset -= len(character.casefold())
                if offset < 0:
                    return base + index
    return len(text)


def matching_excerpt(text: str, query: str) -> str | None:
    return _excerpt(text, query.casefold())


def _excerpt(text: str, needle: str) -> str | None:
    if not needle:
        return None
    folded = text.casefold()
    start = folded.find(needle)
    if start < 0:
        return None
    end = start + len(needle)
    if len(folded) != len(text):
        start = _source_index(text, start)
        end = _source_index(text, end - 1) + 1
    return " ".join(text[max(0, start - _BEFORE):end + _AFTER].split())


def search_file(path: Path, query: str) -> str | None:
    needle = query.casefold()
    if not needle:
        return None
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    overlap = ""
    try:
        with path.open("rb") as stream:
            while True:
                data = stream.read(_READ_BYTES)
                text = overlap + decoder.decode(data, final=not data)
                excerpt = _excerpt(text, needle)
                if excerpt is not None or not data:
                    return excerpt
                # The same folded string may occupy more original characters
                # in the answer than in the query (for example "ss" and "ß").
                overlap = text[-(len(needle) - 1 + _BEFORE):]
    except OSError:
        return None
