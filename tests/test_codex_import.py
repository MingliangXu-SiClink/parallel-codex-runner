import json
import sqlite3
from pathlib import Path

import pytest

from parallel_codex_runner_core.remote.controller import RemoteController, RemoteControllerError
from parallel_codex_runner_core.remote.imported_chatgpt import ImportedChatGPTError, ImportedChatGPTStore
from parallel_codex_runner_core.remote.imported_codex import CodexImportCatalog
from parallel_codex_runner_core.remote.protocol import RemoteRequest


FIRST = "01900000-0000-7000-8000-111111111111"
SECOND = "01900000-0000-7000-8000-222222222222"
THIRD = "01900000-0000-7000-8000-333333333333"


def rollout(path, identity, *records, base=None):
    headers = {"id": identity, "cwd": "/previous/workspace"}
    if base is not None:
        headers.update(history_mode="paginated", history_base=base)
    values = [{"type": "session_meta", "payload": headers}, *records]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(
        json.dumps({**value, "ordinal": number}, ensure_ascii=False) + "\n"
        for number, value in enumerate(values)
    ), encoding="utf-8")
    return path


def event(kind, **fields):
    return {"type": "event_msg", "payload": {"type": kind, **fields}}


def turn(turn_id, question, answer):
    return (
        event("task_started", turn_id=turn_id),
        event("user_message", message=question),
        event("agent_reasoning", text="Never show internal reasoning"),
        event("agent_message", message=answer),
    )


def index(home, rows):
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute("""CREATE TABLE threads(
            id TEXT PRIMARY KEY, title TEXT, cwd TEXT, rollout_path TEXT, archived INTEGER,
            recency_at INTEGER, source TEXT, thread_source TEXT
        )""")
        db.executemany("INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)


def source_row(identity, title, path, *, date=1_750_000_000_000, archived=0, source="vscode", thread_source="user"):
    return (identity, title, "/previous/workspace", str(path), archived, date, source, thread_source)


def test_catalog_is_read_only_and_paginates_actual_source_index(tmp_path):
    home = tmp_path / "codex"
    first = rollout(home / "sessions" / f"rollout-{FIRST}.jsonl", FIRST, *turn("a", "旧题", "旧答案"))
    second = rollout(home / "archived_sessions" / f"rollout-{SECOND}.jsonl", SECOND, *turn("b", "问题", "答案"))
    third = rollout(home / "sessions" / f"rollout-{THIRD}.jsonl", THIRD, *turn("c", "子任务", "完成"))
    index(home, [
        source_row(FIRST, "语义参数", first),
        source_row(SECOND, "归档会话", second, archived=1),
        source_row(THIRD, "内部 Agent", third, source='{"subagent":"review"}', thread_source="subagent"),
    ])
    archive = CodexImportCatalog(home)
    immutable = {path: path.read_bytes() for path in (first, second, third, home / "state_5.sqlite")}
    page = archive.catalog("", "", 1, True)
    assert page["has_more"]
    assert page["sessions"][0] == {
        "session_id": SECOND, "title": "归档会话", "workspace": "/previous/workspace",
        "updated_at": "2025-06-15T15:06:40+00:00", "archived": True,
    }
    assert [item["session_id"] for item in archive.catalog("", page["next_cursor"], 1, True)["sessions"]] == [FIRST]
    assert [item["session_id"] for item in archive.catalog("语义", "", 4, False)["sessions"]] == [FIRST]
    first_page = archive.preview(FIRST, 0, 1)
    assert first_page["has_more"] and first_page["pieces"] == [{"index": 0, "role": "user", "text": "旧题"}]
    assert archive.preview(FIRST, first_page["next_cursor"], 1)["pieces"] == [
        {"index": 1, "role": "assistant", "text": "旧答案"},
    ]
    assert all(path.read_bytes() == content for path, content in immutable.items())
    assert not (home / ".pcr").exists()
    with pytest.raises(ImportedChatGPTError, match="missing"):
        archive.preview(THIRD, 0, 10)


def test_catalog_rejects_unindexed_and_outside_rollouts(tmp_path):
    home = tmp_path / "codex"
    home.mkdir()
    external = rollout(tmp_path / "secret" / "outside.jsonl", FIRST, *turn("a", "Question", "Answer"))
    symlink = home / "sessions" / "linked.jsonl"
    symlink.parent.mkdir()
    symlink.symlink_to(external)
    index(home, [source_row(FIRST, "Outside source", symlink)])
    archive = CodexImportCatalog(home)
    for identity, code in ((FIRST, "codex_history_unavailable"), (SECOND, "not_found"), (str(external), "invalid_argument")):
        with pytest.raises(ImportedChatGPTError) as failure:
            archive.preview(identity, 0, 24)
        assert failure.value.code == code


def test_forked_native_history_preserves_only_the_selected_lineage(tmp_path):
    home = tmp_path / "codex"
    parent = rollout(home / "sessions" / f"rollout-{FIRST}.jsonl", FIRST, *turn("a", "原问题", "原答案"))
    end = parent.stat().st_size
    with parent.open("ab") as stream:
        stream.write((json.dumps(event("agent_message", message="Abandoned later branch")) + "\n").encode())
    child = rollout(
        home / "sessions" / f"rollout-{SECOND}.jsonl", SECOND, *turn("b", "新分支", "新答案"),
        base={"thread_id": FIRST, "end_byte_offset": end, "end_ordinal_exclusive": 5},
    )
    index(home, [source_row(FIRST, "Parent", parent), source_row(SECOND, "Child", child)])
    selected = CodexImportCatalog(home)
    display = selected.preview(SECOND, 0, 24)
    assert [message["text"] for message in display["pieces"]] == ["原问题", "原答案", "新分支", "新答案"]
    store = ImportedChatGPTStore(tmp_path / "imported.sqlite3")
    saved = selected.select("target", SECOND, store)
    assert saved["import"]["source_id"] == f"codex:{SECOND}"
    assert saved["import"]["source_kind"] == "codex"
    assert not saved["duplicate"]
    assert selected.select("target", SECOND, store) == {"import": saved["import"], "duplicate": True}
    assert store.messages("target", saved["import"]["conversation_id"], 0, 20)["pieces"] == display["pieces"]
    assert store.automatic_messages("target", saved["import"]["conversation_id"], max_bytes=500, max_messages=3) == (
        display["pieces"][2:], True,
    )


def test_large_latest_message_uses_a_valid_utf8_suffix_automatically(tmp_path):
    home = tmp_path / "codex"
    original = "留" * 50_000 + "核对 🚀"
    path = rollout(home / "sessions" / f"rollout-{FIRST}.jsonl", FIRST, *turn("a", "历史问题", original))
    index(home, [source_row(FIRST, "长对话", path)])
    store = ImportedChatGPTStore(tmp_path / "imported.sqlite3")
    saved = CodexImportCatalog(home).select("target", FIRST, store)["import"]
    messages, clipped = store.automatic_messages(
        "target", saved["conversation_id"], max_bytes=101, max_messages=100,
    )
    assert clipped and len(messages) == 1
    assert messages[0]["role"] == "assistant"
    assert original.endswith(messages[0]["text"])
    assert messages[0]["text"].endswith("核对 🚀")
    assert 97 <= len(messages[0]["text"].encode()) <= 101


def test_authenticated_rpc_imports_a_snapshot_without_launching_an_agent(tmp_path):
    home = tmp_path / "codex"
    source = rollout(home / "sessions" / f"rollout-{FIRST}.jsonl", FIRST, *turn("a", "问题", "答案"))
    index(home, [source_row(FIRST, "原始标题", source)])
    destination = tmp_path / "destination"
    destination.mkdir()
    controller = RemoteController(state_dir=tmp_path / "state", manager=object())
    controller.codex_import = CodexImportCatalog(home)

    def call(action, **body):
        return controller.dispatch(RemoteRequest(action=action, body=body))

    try:
        with pytest.raises(RemoteControllerError, match="Unknown workspace"):
            call("codex.import.catalog", workspace_id="unknown")
        workspace = call("workspaces.add", path=str(destination))["workspace"]["workspace_id"]
        pages = call("codex.import.catalog", workspace_id=workspace)
        assert pages["sessions"][0]["session_id"] == FIRST
        preview = call("codex.import.preview", workspace_id=workspace, session_id=FIRST)
        assert preview["pieces"][1]["text"] == "答案"
        with pytest.raises(RemoteControllerError, match="Choose a local Codex conversation"):
            call("chatgpt.import.begin", workspace_id=workspace, source_id=f"codex:{FIRST}")
        selected = call("codex.import.select", workspace_id=workspace, session_id=FIRST)["import"]
        assert call("chatgpt.import.list", workspace_id=workspace)["imports"] == [selected]
        assert call("chatgpt.import.search", workspace_id=workspace, query="答案")["matches"][0]["message_index"] == 1
    finally:
        controller.close()
