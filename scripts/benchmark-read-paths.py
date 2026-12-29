"""Measure local readers against synthetic data. No service or model account is used."""
from __future__ import annotations

import argparse
from collections.abc import Callable
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
import tracemalloc
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from parallel_codex_runner_core.conversation_search import matching_excerpt
from parallel_codex_runner_core.models import CodexHistoryEntry
from parallel_codex_runner_core.native_history import merge_candidates
from parallel_codex_runner_core.paths import safe_tail
from parallel_codex_runner_core.plugin.answer_pages import DEFAULT_FINAL_MESSAGE_PAGE_BYTES, FinalMessagePages
from parallel_codex_runner_core.plugin.history_pages import HistorySnapshot
from parallel_codex_runner_core.plugin.operation_pages import OperationOutputPages
from parallel_codex_runner_core.visible_paths import WorkspacePathMapping


def consume_pages(read: Callable[[int], dict[str, Any]], expected: bytes) -> int:
    """Check every byte and the identity of each page before accepting a sample."""
    cursor = pages = 0
    identity = None
    while True:
        page = read(cursor)
        data = page["text"].encode("utf-8")
        if not pages:
            identity = page.get("message_id")
        if (page.get("message_id") != identity or page.get("cursor", cursor) != cursor
                or not data or not expected.startswith(data, cursor)
                or page["total_bytes"] != len(expected)):
            raise ValueError(f"Wrong page content at byte {cursor}")
        cursor += len(data)
        pages += 1
        if page["next_cursor"] != cursor or page["has_more"] != (cursor < len(expected)):
            raise ValueError(f"Wrong continuation at byte {cursor}")
        if not page["has_more"]:
            return pages


def measure(run: Callable[[], int], size: int, samples: int) -> dict[str, Any]:
    # Trace allocations separately. Tracing changes the cost of small objects
    # and should not bias the wall time when comparing two implementations.
    times = []
    for _ in range(samples):
        start = perf_counter_ns()
        run()
        times.append((perf_counter_ns() - start) / 1e6)
    tracemalloc.start()
    try:
        pages = run()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return {"bytes": size, "pages": pages, "median_ms": round(median(times), 3),
            "max_ms": round(max(times), 3), "python_peak_bytes": peak}


def history_benchmarks(samples: int) -> dict[str, Any]:
    paragraph = 'What habit did you keep this week? 这周坚持了哪些习惯？📕 "阅读"\n' * 10
    rows = [
        CodexHistoryEntry("user" if i % 2 == 0 else "output", f"{i}: {paragraph}",
                          f"history:{i}", turn_id=f"turn:{i // 2}")
        for i in range(4096)
    ]
    size = sum(len(row.text.encode()) for row in rows)

    def consume(history: HistorySnapshot) -> int:
        cursor = pages = 0
        while cursor < len(rows):
            page = history.page(cursor=cursor, limit=100, conversation_only=True)
            if not page["entries"] or page["cursor"] != cursor:
                raise ValueError(f"Missing history page at {cursor}")
            for item in page["entries"]:
                row = rows[cursor]
                if (item["id"], item["turn_id"], item["category"], item["text"]) != (
                        row.id, row.turn_id, row.category, row.text):
                    raise ValueError(f"Wrong history entry at {cursor}")
                cursor += 1
            if page["next_cursor"] != cursor or page["has_more"] != (cursor < len(rows)):
                raise ValueError(f"Wrong history continuation at {cursor}")
            pages += 1
        return pages

    initial = measure(lambda: consume(HistorySnapshot(rows)), size, samples)
    cached = HistorySnapshot(rows)
    consume(cached)
    repeat = measure(lambda: consume(cached), size, samples)
    parts = [f"[Section {i}] 为阅读计划做一份详细记录。" + "Weekly report. 每天一本好书。📖 " * 3
             for i in range(1024)]
    events = [(i, "event", "t", CodexHistoryEntry("output", text, f"row-{i}", "t"))
              for i, text in enumerate(parts)]
    expected = [CodexHistoryEntry("output", "\n".join(parts), "row-0", "t")]

    def merge() -> int:
        if merge_candidates(events, ()) != expected:
            raise ValueError("An output fragment or its original identity was lost")
        return 1

    return {"history_first": initial, "history_repeat": repeat,
            "history_merge_1024": measure(merge, len(expected[0].text.encode()), samples)}


def benchmark(root: Path, samples: int) -> dict[str, Any]:
    results = {}
    sample = "建议每晚阅读十分钟，读完一章再换一本书。引用 test 文件。😀\n".encode()
    source, target = root / "candidate", root / "chosen"
    for folder in (source, target):
        folder.mkdir()
        (folder / "notes.md").touch()
    answer = root / "answer.md"
    for adopted, size in ((False, 4 * 1024**2), (True, 1024**2)):
        text = sample * (size // len(sample) + 1)
        mapping = WorkspacePathMapping.create(source, target) if adopted else None
        link = f"[参考]({source / 'notes.md'})\n" if adopted else ""
        visible = f"[参考]({target / 'notes.md'})\n" if adopted else ""
        answer.write_bytes(text + link.encode())
        expected = text + visible.encode()

        def read_answer() -> int:
            reader = FinalMessagePages()
            return consume_pages(lambda cursor: reader.read(
                answer, cursor=cursor, max_bytes=DEFAULT_FINAL_MESSAGE_PAGE_BYTES, mapping=mapping,
            ), expected)

        results["answer_with_link" if adopted else "answer"] = measure(read_answer, len(expected), samples)

    diff = "+new line in a chapter：简洁而易读。\n" * 47300
    item = {"type": "file_change", "changes": [{"path": "chapter.md", "diff": diff}]}
    raw = (json.dumps({"type": "item.completed", "item": item}, ensure_ascii=False) + "\n").encode()
    (root / "stdout.log").write_bytes(b"lead\n" + raw + b"next\n")
    event = {"stream": "stdout", "pcr_log_offset": 5, "pcr_log_length": len(raw),
             "pcr_log_sha256": hashlib.sha256(raw).hexdigest()}
    output = ("chapter.md\n" + diff).encode()

    def read_output() -> int:
        reader = OperationOutputPages()
        return consume_pages(lambda cursor: reader.read(
            event, root.joinpath, cursor=cursor, max_bytes=65536,
        ), output)

    results["file_change"] = measure(read_output, len(output), samples)
    results.update(history_benchmarks(samples))
    passage = "谢谢你。" * 16000 + "见图a2026"

    def search() -> int:
        if "见图a2026" not in (matching_excerpt(passage, "见图A2026") or ""):
            raise ValueError("Case-insensitive search missed the original text")
        return 1

    results["search"] = measure(search, len(passage.encode()), samples)
    log = root / "run.log"
    chunk = b"simulated log\n" * 74898 + b"end\n"
    with log.open("wb") as handle:
        for _ in range(64):
            handle.write(chunk)

    def tail() -> int:
        if safe_tail(log) != chunk[-5000:].decode().strip():
            raise ValueError("The log preview is incomplete")
        return 1

    results["log_tail"] = measure(tail, log.stat().st_size, samples)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=9)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    with TemporaryDirectory(prefix="pcr-reader-") as folder:
        print(json.dumps({"python": platform.python_version(), "os": platform.system(),
                          "arch": platform.machine(), "samples": args.samples,
                          "readers": benchmark(Path(folder).resolve(), args.samples)}, indent=2))
