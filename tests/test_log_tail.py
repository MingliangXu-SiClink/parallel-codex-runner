import io
from pathlib import Path
from unittest.mock import patch

import pytest

from parallel_codex_runner_core.paths import safe_tail


@pytest.mark.parametrize("limit", [1, 5, 7, 12, 5000])
def test_log_tail_keeps_the_byte_boundary_and_replaces_partial_utf8(tmp_path: Path, limit: int) -> None:
    data = "  example\n 测试🚀  \n".encode() + b"\xff\n"
    path = tmp_path / "output.log"
    path.write_bytes(data)
    assert safe_tail(path, limit) == data[-limit:].decode("utf-8", errors="replace").strip()


def test_log_tail_handles_missing_empty_and_unreadable_files(tmp_path: Path) -> None:
    path = tmp_path / "error.log"
    assert safe_tail(path) == safe_tail(tmp_path) == ""
    path.touch()
    assert safe_tail(path) == ""
    path.write_text(" \n  hello\n")
    assert safe_tail(path) == "hello"
    assert safe_tail(path, 0) == safe_tail(path, -1) == ""
    with patch.object(Path, "open", side_effect=PermissionError):
        assert safe_tail(path) == ""


def test_log_tail_never_reads_the_prefix_or_an_unbounded_append() -> None:
    class GrowingLog(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            assert self.tell() == 1024 * 1024
            assert size == len(b"end")
            return super().read(size)

    with patch.object(Path, "open", return_value=GrowingLog(b"x" * (1024 * 1024) + b"end")):
        assert safe_tail(Path("stdout.log"), 3) == "end"
