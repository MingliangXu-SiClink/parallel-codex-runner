"""The paged client must see exactly the visible answer, including changing file links."""

import hashlib
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from parallel_codex_runner_core.plugin import answer_pages
from parallel_codex_runner_core.plugin.answer_pages import FinalMessagePages
from parallel_codex_runner_core.plugin.errors import PluginRunError
from parallel_codex_runner_core.visible_paths import WorkspacePathMapping, rewrite_workspace_references


def collect(reader: FinalMessagePages, path: Path, mapping: WorkspacePathMapping | None = None) -> tuple[str, str]:
    cursor = 0
    text = []
    identity = None
    while True:
        page = reader.read(path, cursor=cursor, max_bytes=4096, mapping=mapping)
        assert page["cursor"] == cursor
        assert page["next_cursor"] == cursor + len(page["text"].encode())
        assert 0 <= page["next_cursor"] - cursor <= 4096
        assert identity is None or identity == page["message_id"]
        identity = page["message_id"]
        text.append(page["text"])
        if not page["has_more"]:
            assert page["next_cursor"] == page["total_bytes"]
            return "".join(text), identity
        assert page["next_cursor"] > cursor
        cursor = page["next_cursor"]


@pytest.mark.parametrize("with_directive", [False, True])
def test_project_once_across_pages_and_detect_split_directives(tmp_path: Path, with_directive: bool) -> None:
    path = tmp_path / "final_message.md"
    body = ("a" * (answer_pages._SCAN_BYTES - 9))
    if with_directive:
        body += ':codex-file-citation{path="/project/My Paper.docx" purpose="report"}'
    body += "中文🚀\r\n" * 12_000
    path.write_bytes(body.encode())
    expected = rewrite_workspace_references(body, ())
    info = path.stat()
    version = f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}".encode()
    expected_id = hashlib.sha256(version + b":" + hashlib.sha256(expected.encode()).digest()).hexdigest()
    reader = FinalMessagePages()
    with patch.object(answer_pages, "_render", wraps=answer_pages._render) as render:
        text, identity = collect(reader, path)
        assert (text, identity) == (expected, expected_id)
        assert render.call_count == 1
        assert with_directive == (expected != body)


def test_adoption_and_target_changes_invalidate_links_without_rewriting_the_source(tmp_path: Path) -> None:
    source, target = tmp_path / "copy", tmp_path / "actual"
    target.mkdir()
    mapping = WorkspacePathMapping.create(source, target)
    template = "文" * 1363 + "[结果]({}/paper.txt)"
    path = tmp_path / "answer.md"
    original = template.format(source)
    path.write_text(original)
    reader = FinalMessagePages()
    first, unstaged = collect(reader, path)
    assert first == original
    assert collect(reader, path, mapping) == (original, unstaged)
    (target / "paper.txt").touch()
    adopted, mapped = collect(reader, path, mapping)
    assert adopted == template.format(target)
    assert mapped != unstaged
    assert collect(reader, path) == (original, unstaged)
    (target / "paper.txt").unlink()
    assert collect(reader, path, mapping) == (original, unstaged)
    assert path.read_text() == original


def test_same_length_and_restored_mtime_cannot_reuse_an_edit_or_deleted_file(tmp_path: Path) -> None:
    path = tmp_path / "answer.md"
    reader = FinalMessagePages()
    path.write_text("old " * 4000)
    info = path.stat()
    old, first = collect(reader, path)
    path.write_text("new " * 4000)
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    new, second = collect(reader, path)
    assert old != new == "new " * 4000
    assert first != second
    path.unlink()
    assert collect(reader, path) == ("", "")


def test_path_replaced_during_a_read_restarts_on_the_new_file(tmp_path: Path) -> None:
    path = tmp_path / "answer.md"
    path.write_text("previous " * 4000)
    replacement = tmp_path / "next.md"
    replacement.write_text("new answer")
    real_render = answer_pages._render

    def replace_once(*args):
        projection = real_render(*args)
        if replacement.exists():
            replacement.replace(path)
        return projection

    with patch.object(answer_pages, "_render", side_effect=replace_once):
        page = FinalMessagePages().read(path, cursor=5, max_bytes=4096, mapping=None)
    assert page["text"] == "new answer"
    assert page["cursor"] == 0 and not page["has_more"]


def test_plain_pages_validate_the_whole_source_even_if_only_the_tail_is_invalid(tmp_path: Path) -> None:
    path = tmp_path / "answer.md"
    path.write_bytes(b"A" * (answer_pages._SCAN_BYTES * 2) + b"\xe4\xb8")
    with pytest.raises(PluginRunError, match="not valid UTF-8"):
        FinalMessagePages().read(path, cursor=0, max_bytes=4096, mapping=None)
