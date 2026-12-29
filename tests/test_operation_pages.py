"""Tool output is bound to an immutable event, even while the agent is writing."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
from unittest.mock import patch

import pytest

from parallel_codex_runner_core.plugin import operation_pages
from parallel_codex_runner_core.plugin.errors import PluginRunError
from parallel_codex_runner_core.plugin.operation_pages import OperationOutputPages


def record(path: Path, item: dict) -> dict:
    offset = path.stat().st_size if path.exists() else 0
    raw = json.dumps({"item": item}, ensure_ascii=False).encode() + b"\n"
    with path.open("ab") as stream:
        stream.write(raw)
    return {"stream": "stdout", "pcr_log_offset": offset, "pcr_log_length": len(raw),
            "pcr_log_sha256": hashlib.sha256(raw).hexdigest()}


def test_file_change_is_verified_and_decoded_once_across_unicode_pages(tmp_path):
    log = tmp_path / "stdout.log"
    diff = "文件𐍈\n" * 2500
    log.write_bytes(b"previous\n")
    event = record(log, {"type": "file_change", "changes": [
        {"path": "a.txt", "diff": diff}, None, {"path": "b.txt"}, {"path": "c.txt", "diff": "+end"},
    ]})
    next_event = record(log, {"stdout": "another operation"})
    pages = OperationOutputPages()
    data = bytearray()
    with patch.object(operation_pages, "_verified_range", wraps=operation_pages._verified_range) as read:
        while True:
            page = pages.read(event, tmp_path.joinpath, cursor=len(data), max_bytes=4096)
            data.extend(page["text"].encode())
            assert 0 < len(page["text"].encode()) <= 4096
            assert len(data) == page["next_cursor"]
            if not page["has_more"]:
                break
        assert data.decode() == f"a.txt\n{diff}\n\nc.txt\n+end"
        assert len(data) == page["total_bytes"]
        assert read.call_count == 1
        assert pages.read(next_event, tmp_path.joinpath, cursor=0, max_bytes=4096)["text"] == "another operation"
        altered = dict(event, pcr_log_sha256=next_event["pcr_log_sha256"])
        assert pages.read(altered, tmp_path.joinpath, cursor=0, max_bytes=4096)["availability"] == "removed"
        assert read.call_count == 3


@pytest.mark.parametrize("mutation", ["edit", "replace", "truncate", "delete"])
def test_invalidated_record_never_serves_cached_bytes(tmp_path, mutation):
    log = tmp_path / "stdout.log"
    event = record(log, {"output": "first"})
    pages = OperationOutputPages()
    assert pages.read(event, tmp_path.joinpath, cursor=0, max_bytes=4096)["text"] == "first"
    original = log.stat()
    if mutation == "delete":
        log.unlink()
    elif mutation == "truncate":
        log.write_bytes(b"x")
    else:
        edited = log.read_bytes().replace(b"first", b"later")
        if mutation == "replace":
            replacement = tmp_path / "new"
            replacement.write_bytes(edited)
            replacement.replace(log)
        else:
            log.write_bytes(edited)
        os.utime(log, ns=(original.st_atime_ns, original.st_mtime_ns))
    missing = pages.read(event, tmp_path.joinpath, cursor=0, max_bytes=4096)
    assert missing == {"availability": "removed", "has_more": False, "total_bytes": 0, "text": "", "next_cursor": 0}


@pytest.mark.parametrize("append", [True, False])
def test_change_during_decoding_must_still_match_the_original_range(tmp_path, monkeypatch, append):
    log = tmp_path / "stdout.log"
    event = record(log, {"output": "original"})
    render = operation_pages._output

    def update_while_rendering(item):
        if append:
            record(log, {"output": "subsequent output"})
        else:
            log.write_bytes(log.read_bytes().replace(b"original", b"modified"))
        return render(item)

    monkeypatch.setattr(operation_pages, "_output", update_while_rendering)
    page = OperationOutputPages().read(event, tmp_path.joinpath, cursor=0, max_bytes=4096)
    assert page["availability"] == ("available" if append else "removed")
    assert page["text"] == ("original" if append else "")


def test_another_agent_can_page_while_one_output_is_being_rendered(tmp_path, monkeypatch):
    log = tmp_path / "stdout.log"
    events = [record(log, {"output": name}) for name in ("slow", "fast")]
    entered, resume = threading.Event(), threading.Event()
    render = operation_pages._output
    pages = OperationOutputPages()
    results = []

    def slow_render(item):
        if item["output"] == "slow":
            entered.set()
            resume.wait(5)
        return render(item)

    def read(event):
        page = pages.read(event, tmp_path.joinpath, cursor=0, max_bytes=4096)
        results.append(page["text"])

    monkeypatch.setattr(operation_pages, "_output", slow_render)
    worker = threading.Thread(target=read, args=(events[0],))
    worker.start()
    try:
        assert entered.wait(3)
        read(events[1])
        assert results == ["fast"]
    finally:
        resume.set()
        worker.join(5)
    assert results == ["fast", "slow"]


def test_cache_evicts_least_recent_output_and_skips_oversized_values(tmp_path, monkeypatch):
    log = tmp_path / "stdout.log"
    events = [record(log, {"output": str(i)}) for i in range(5)]
    large = record(log, {"output": "too large"})
    monkeypatch.setattr(operation_pages, "_MAX_CACHED_OUTPUT", 4)
    pages = OperationOutputPages()
    with patch.object(operation_pages, "_verified_range", wraps=operation_pages._verified_range) as read:
        for i in (0, 1, 2, 3, 0, 4, 0, 1):
            page = pages.read(events[i], tmp_path.joinpath, cursor=0, max_bytes=1)
            assert page["text"] == str(i)
        assert read.call_count == 6
        for _ in range(2):
            assert pages.read(large, tmp_path.joinpath, cursor=0, max_bytes=1)["text"] == "too large"
        assert read.call_count == 8


def test_inline_search_and_invalid_references_never_read_random_files():
    def forbid_read(name):
        pytest.fail(f"Unexpected file lookup {name}")

    pages = OperationOutputPages()
    parts = {"query": "hello", "results": ["世界"]}
    search = {"text": json.dumps({"payload": {"type": "web_search", **parts}})}
    page = pages.read(search, forbid_read, cursor=0, max_bytes=4096)
    assert json.loads(page["text"]) == parts
    for event in ({"pcr_output_bytes": -1}, {"pcr_output_bytes": 0, "pcr_work_operation": "bad"},
                  {"pcr_log_offset": 2, "stream": "missing"}):
        with pytest.raises(PluginRunError):
            pages.read(event, forbid_read, cursor=0, max_bytes=4096)
