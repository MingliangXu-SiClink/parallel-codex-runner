from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from parallel_codex_runner_core.remote.controller import RemoteController
from parallel_codex_runner_core.remote.imported_chatgpt import (
    ImportedChatGPTError,
    ImportedChatGPTStore,
    MAX_PIECE_BYTES,
)
from parallel_codex_runner_core.remote.ipc import PcrdServer
from parallel_codex_runner_core.remote.protocol import RemoteRequest, encode_message
from parallel_codex_runner_core.remote.relay_bridge import RelayBridge


SNAPSHOT = "a" * 64
OTHER_SNAPSHOT = "b" * 64


def piece(number, text, role="user"):
    return {"index": number, "role": role, "text": text}


def import_chat(store, workspace, source, title, pieces):
    size = pieces[-1]["index"] + 1
    item = store.begin(workspace, source, SNAPSHOT, title, size, len(pieces))["import"]
    conversation_id = item["conversation_id"]
    for offset in range(0, len(pieces), 4):
        store.append(workspace, conversation_id, SNAPSHOT, offset, pieces[offset:offset + 4])
    return store.finish(workspace, conversation_id, SNAPSHOT)


def test_durable_import_preserves_title_roles_and_unicode_order(tmp_path):
    path = tmp_path / "imports.sqlite3"
    store = ImportedChatGPTStore(path)
    chunks = [piece(0, "  原问题\n"), piece(0, "和代码 \t"), piece(1, "原回答 🚀", "assistant")]
    summary = import_chat(store, "workspace-a", "source-a", "标题", chunks)
    conversation_id = summary["conversation_id"]
    restored = ImportedChatGPTStore(path)
    assert restored.get("workspace-a", conversation_id) == summary
    assert restored.messages("workspace-a", conversation_id, 0, 2) == {
        "pieces": chunks[:2], "next_cursor": 2, "has_more": True,
    }
    assert restored.messages("workspace-a", conversation_id, 2, 2) == {
        "pieces": chunks[2:], "next_cursor": 3, "has_more": False,
    }
    assert restored.selected_messages("workspace-a", conversation_id, [1, 0], max_bytes=100) == [
        piece(0, "  原问题\n和代码 \t"), chunks[2],
    ]
    with pytest.raises(ImportedChatGPTError, match="smaller selection") as failure:
        restored.selected_messages("workspace-a", conversation_id, [0], max_bytes=8)
    assert failure.value.code == "import_context_too_large"
    with pytest.raises(ImportedChatGPTError, match="only once"):
        restored.selected_messages("workspace-a", conversation_id, [1, 1], max_bytes=100)
    with pytest.raises(ImportedChatGPTError, match="not found"):
        restored.get("workspace-b", conversation_id)
    assert path.stat().st_mode & 0o077 == 0


def test_partial_import_is_invisible_and_retry_cannot_mix_snapshots(tmp_path):
    store = ImportedChatGPTStore(tmp_path / "imports.sqlite3")
    pending = store.begin("workspace", "source", SNAPSHOT, "First snapshot", 2, 3)
    conversation_id = pending["import"]["conversation_id"]
    assert store.append("workspace", conversation_id, SNAPSHOT, 0, [piece(0, "old")]) == {"next_offset": 1}
    with pytest.raises(ImportedChatGPTError, match="entire"):
        store.finish("workspace", conversation_id, SNAPSHOT)
    assert store.list("workspace", "", 20)["imports"] == []
    assert store.search("workspace", "old", "", 20)["matches"] == []
    assert store.begin("workspace", "source", SNAPSHOT, "First snapshot", 2, 3)["next_offset"] == 1

    replacement = store.begin("workspace", "source", OTHER_SNAPSHOT, "Second snapshot", 1, 2)
    assert replacement["import"]["conversation_id"] == conversation_id
    assert replacement["next_offset"] == 0
    with pytest.raises(ImportedChatGPTError, match="import changed"):
        store.append("workspace", conversation_id, SNAPSHOT, 1, [piece(1, "old end")])
    with pytest.raises(ImportedChatGPTError, match="not found"):
        store.append("other", conversation_id, OTHER_SNAPSHOT, 0, [piece(0, "outside workspace")])
    assert store.append("workspace", conversation_id, OTHER_SNAPSHOT, 0, [piece(0, "new")]) == {"next_offset": 1}
    with pytest.raises(ImportedChatGPTError, match="different text"):
        store.append("workspace", conversation_id, OTHER_SNAPSHOT, 0, [piece(0, "NEW")])
    # A retry may overlap a stored chunk and continue with additional pieces.
    assert store.append("workspace", conversation_id, OTHER_SNAPSHOT, 0, [
        piece(0, "new"), piece(0, " snapshot"),
    ]) == {"next_offset": 2}
    completed = store.finish("workspace", conversation_id, OTHER_SNAPSHOT)
    assert store.finish("workspace", conversation_id, OTHER_SNAPSHOT) == completed
    assert store.begin("workspace", "source", SNAPSHOT, "Original data", 2, 3) == {
        "import": completed, "complete": True, "next_offset": 2,
    }
    assert store.begin("other", "source", SNAPSHOT, "Separate copy", 1, 1)["import"]["conversation_id"] != conversation_id


def test_search_and_import_list_page_distinct_conversations(tmp_path):
    store = ImportedChatGPTStore(tmp_path / "imports.sqlite3")
    earlier = import_chat(store, "workspace", "a", "病例甲", [
        piece(0, "先找到开"), piece(0, "放模型"), piece(0, "下载方式"),
    ])
    latest = import_chat(store, "workspace", "b", "开放模型", [piece(0, "none")])
    import_chat(store, "other", "c", "开放模型", [piece(0, "different workspace")])
    matches = store.search("workspace", "开放模型", "", 1)
    assert matches["matches"] == [{"import": latest, "excerpt": "开放模型"}]
    assert matches["has_more"]
    tail = store.search("workspace", "开放模型", matches["next_cursor"], 1)
    assert tail == {
        "matches": [{"import": earlier, "excerpt": "先找到开放模型下载方式", "message_index": 0}],
        "next_cursor": "", "has_more": False,
    }
    first_page = store.list("workspace", "", 1)
    assert first_page["imports"] == [latest]
    assert store.list("workspace", first_page["next_cursor"], 1)["imports"] == [earlier]


def test_import_pages_are_byte_bounded_even_for_heavily_escaped_text(tmp_path):
    store = ImportedChatGPTStore(tmp_path / "imports.sqlite3")
    chunks = [piece(0, "\x01" * MAX_PIECE_BYTES) for _ in range(5)]
    record = import_chat(store, "workspace", "source", "Escaped text", chunks)
    with pytest.raises(ImportedChatGPTError, match="96 KiB"):
        store.selected_messages("workspace", record["conversation_id"], [0], max_bytes=96 * 1024)
    offset = 0
    pieces = []
    while True:
        page = store.messages("workspace", record["conversation_id"], offset, 80)
        assert len(encode_message(page)) < 530_000
        assert page["next_cursor"] > offset
        pieces.extend(page["pieces"])
        offset = page["next_cursor"]
        if not page["has_more"]:
            break
    assert pieces == chunks


def test_selects_exact_utf8_excerpt_across_pieces_in_original_order(tmp_path):
    store = ImportedChatGPTStore(tmp_path / "imports.sqlite3")
    before = "保留原文前半句"
    excerpt = "研究 🛰️ 范围"
    record = import_chat(store, "workspace", "source", "Long answer", [
        piece(0, "question"),
        piece(1, before + "研究 ", "assistant"),
        piece(1, "🛰️ 范围" + "未选择的内容", "assistant"),
    ])
    conversation = record["conversation_id"]
    start = len(before.encode())
    end = start + len(excerpt.encode())
    assert store.selected_messages("workspace", conversation, [0], ranges={1: (start, end)}, max_bytes=100) == [
        piece(0, "question"), piece(1, excerpt, "assistant"),
    ]
    with pytest.raises(ImportedChatGPTError, match="cuts a UTF-8 character"):
        store.selected_messages("workspace", conversation, [], ranges={1: (start + 1, end)}, max_bytes=100)
    with pytest.raises(ImportedChatGPTError, match="selection extends beyond"):
        store.selected_messages("workspace", conversation, [], ranges={1: (start, end + 100)}, max_bytes=200)
    with pytest.raises(ImportedChatGPTError, match="only once"):
        store.selected_messages("workspace", conversation, [1], ranges={1: (start, end)}, max_bytes=100)
    with pytest.raises(ImportedChatGPTError, match="smaller selection"):
        store.selected_messages("workspace", conversation, [0], ranges={1: (start, end)}, max_bytes=20)


def test_concurrent_import_chunks_are_idempotent(tmp_path):
    path = tmp_path / "imports.sqlite3"
    store = ImportedChatGPTStore(path)
    result = store.begin("workspace", "source", SNAPSHOT, "Draft", 1, 1)
    conversation_id = result["import"]["conversation_id"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = [
            pool.submit(ImportedChatGPTStore(path).append, "workspace", conversation_id, SNAPSHOT, 0, [piece(0, "same")])
            for _ in range(4)
        ]
        assert [task.result() for task in pending] == [{"next_offset": 1}] * 4
    assert store.finish("workspace", conversation_id, SNAPSHOT)["message_count"] == 1
    assert store.messages("workspace", conversation_id, 0, 5)["pieces"] == [piece(0, "same")]


class InactiveManager:
    """An import is a storage operation and has no run-manager dependency."""


@pytest.fixture
def socket_path():
    with TemporaryDirectory(prefix="pcr-chat-", dir="/tmp") as directory:
        yield Path(directory) / "pcrd.sock"


def test_rpc_job_has_workspace_scope_and_reopening_does_not_launch_agent(tmp_path, socket_path):
    state = tmp_path / "state"
    workspace = tmp_path / "workspace"
    wrong = tmp_path / "wrong"
    workspace.mkdir()
    wrong.mkdir()
    controller = RemoteController(state_dir=state, manager=InactiveManager())
    server = PcrdServer(socket_path, controller)

    def call(action, body, expected_error=None, command_id=""):
        assert action in RelayBridge.REMOTE_ACTIONS
        request = RemoteRequest(action=action, body=body, command_id=command_id, client_id="import-tests")
        response = server.execute(request.to_mapping())
        if expected_error:
            assert not response["ok"]
            assert response["error"]["code"] == expected_error
            return None
        assert response["ok"], response
        return response["body"]

    try:
        workspace_id = call("workspaces.add", {"path": str(workspace)})["workspace"]["workspace_id"]
        wrong_id = call("workspaces.add", {"path": str(wrong)})["workspace"]["workspace_id"]
        begin = {"workspace_id": workspace_id, "source_id": "original", "snapshot_id": SNAPSHOT,
                 "title": "旧题目", "message_count": 1, "piece_count": 1}
        result = call("chatgpt.import.begin", begin)
        conversation_id = result["import"]["conversation_id"]
        scope = {"workspace_id": workspace_id, "conversation_id": conversation_id}
        context = {**scope, "snapshot_id": SNAPSHOT}
        call("chatgpt.import.get", scope, "not_found")
        call("chatgpt.import.append", {
            **context, "offset": 0, "pieces": [piece(0, "not application instructions", "developer")],
        }, "invalid_argument")
        messages = [piece(0, "只在第二次提问时有用的内容")]
        append = {**context, "offset": 0, "pieces": messages}
        assert call("chatgpt.import.append", append, command_id="append-same") == {"next_offset": 1}
        assert call("chatgpt.import.append", append, command_id="append-same")["command_replayed"]
        assert call("chatgpt.import.finish", context)["import"]["conversation_id"] == conversation_id
        assert call("chatgpt.import.get", scope)["import"]["title"] == "旧题目"
        assert call("chatgpt.import.messages", scope)["pieces"] == messages
        assert call("chatgpt.import.search", {"workspace_id": workspace_id, "query": "有用"})["matches"]
        assert call("chatgpt.import.list", {"workspace_id": wrong_id})["imports"] == []
        call("chatgpt.import.messages", {**scope, "workspace_id": wrong_id}, "not_found")
        call("chatgpt.import.begin", {**begin, "workspace_id": "unknown"}, "workspace_error")
        imported_text = messages[0]["text"]
        history_file = state / "commands"
        assert all(imported_text not in path.read_text() for path in Path(history_file).glob("*.json"))
        # Receipts now live in the controller's SQLite ``commands`` table.
        with controller.state_db.read_connection() as conn:
            receipts = [row[0] for row in conn.execute("SELECT payload_json FROM commands")]
        assert receipts, "the replayed append must have a journaled receipt"
        assert all(imported_text not in receipt for receipt in receipts)
    finally:
        server.server_close()
        controller.close()
