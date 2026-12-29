"""Contract of the native-history pages served by pcrd."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import pytest

from parallel_codex_runner_core import plugin_runtime
from parallel_codex_runner_core.models import CodexHistoryEntry, ResumeSession
from parallel_codex_runner_core.plugin import history_pages
from parallel_codex_runner_core.plugin_runtime import PluginRunManager, PluginRunError
from parallel_codex_runner_core.visible_paths import record_session_workspace_mapping


def message(text):
    return json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": text}}) + "\n"


@pytest.mark.parametrize("recorded", ["", "missing.jsonl"])
def test_resolved_history_tracks_the_real_file_even_with_an_incomplete_index(tmp_path, recorded, monkeypatch):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    rollout = sessions / "rollout-sample.jsonl"
    rollout.write_text(message("Earlier answer"))
    session = ResumeSession("sample", "title", str(tmp_path), 1,
                            rollout_path=str(tmp_path / recorded) if recorded else "")
    monkeypatch.setattr(plugin_runtime, "get_codex_home", lambda: tmp_path)
    with PluginRunManager(tmp_path / "state", run_maintenance=False) as manager:
        monkeypatch.setattr(manager, "_resume_sessions_cached", lambda *_: [session])

        def read():
            return manager.resume_history(str(tmp_path), "sample")["entries"][0]["text"]

        assert read() == "Earlier answer"
        rollout.write_text(message("The current answer"))
        assert read() == "The current answer"
        rollout.unlink()
        with pytest.raises(PluginRunError, match="rollout not found"):
            read()


def test_reopening_history_tracks_the_adopted_link_and_its_target(tmp_path, monkeypatch):
    old, target = tmp_path / "agent", tmp_path / "source"
    target.mkdir()
    linked = target / "notes.txt"
    linked.write_text("content")
    rollout = tmp_path / "history.jsonl"
    raw = f"[notes]({old}/notes.txt)"
    rollout.write_text(message(raw))
    session = ResumeSession("sample", "title", str(tmp_path), 1, rollout_path=str(rollout))
    monkeypatch.setattr(plugin_runtime, "get_codex_home", lambda: tmp_path)
    with PluginRunManager(tmp_path / "state", run_maintenance=False) as manager:
        monkeypatch.setattr(manager, "_resume_sessions_cached", lambda *_: [session])

        def read():
            page = manager.resume_history(str(tmp_path), "sample")
            assert page["serialized_bytes"] == encoded_size(page["entries"])
            return page["entries"][0]["text"]

        assert read() == raw
        record_session_workspace_mapping(tmp_path, "sample", old, target)
        assert read() == f"[notes]({linked})"
        linked.unlink()
        assert read() == raw
        linked.write_text("again")
        assert read() == f"[notes]({linked})"


def test_concurrent_history_readers_share_only_their_own_session(tmp_path, monkeypatch):
    entered, release = Event(), Event()
    sessions = []
    for name in ("slow", "ready"):
        path = tmp_path / f"{name}.jsonl"
        path.write_text(message(name))
        sessions.append(ResumeSession(name, "title", str(tmp_path), 1, rollout_path=str(path)))
    real_load = plugin_runtime.load_codex_session_history
    calls = []

    def load(home, session_id, *args, **kwargs):
        calls.append(session_id)
        if session_id == "slow":
            entered.set()
            assert release.wait(timeout=5)
        return real_load(home, session_id, *args, **kwargs)

    monkeypatch.setattr(plugin_runtime, "get_codex_home", lambda: tmp_path)
    monkeypatch.setattr(plugin_runtime, "load_codex_session_history", load)
    with PluginRunManager(tmp_path / "state", run_maintenance=False) as manager:
        monkeypatch.setattr(manager, "_resume_sessions_cached", lambda *_: sessions)

        def read(session_id):
            return manager.resume_history(str(tmp_path), session_id)["entries"][0]["text"]

        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(read, "slow")
            try:
                assert entered.wait(timeout=2)
                second = pool.submit(read, "slow")
                assert pool.submit(read, "ready").result(timeout=2) == "ready"
            finally:
                release.set()
            assert first.result() == second.result() == "slow"
        assert calls == ["slow", "ready"]


def encoded_size(rows):
    return len(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def test_sizing_is_lazy_exact_and_independent_of_response_mutations():
    rows = [CodexHistoryEntry("user", f'雪 "a"\\b\n\t😺 {i}', f"row-{i}") for i in range(200)]
    history = history_pages.HistorySnapshot(rows)
    with patch.object(history_pages, "_encoded_size", wraps=history_pages._encoded_size) as size:
        first = history.page(limit=20)
        assert size.call_count == 20
        assert first["serialized_bytes"] == encoded_size(first["entries"])
        first["entries"][0]["text"] = "local change"
        assert history.page(limit=1)["entries"][0]["text"] == rows[0].text
        second = history.page(cursor=10, limit=20)
        assert size.call_count == 30
        assert second["serialized_bytes"] == encoded_size(second["entries"])


def test_even_an_oversized_first_row_advances_the_cursor_without_losing_provenance():
    text = "中😀" * 40_000
    history = history_pages.HistorySnapshot([CodexHistoryEntry("user", text, "u", "t", "manual")])
    parts = []
    cursor = 0
    while True:
        page = history.page(cursor=cursor, limit=1000, max_bytes=1)
        assert page["next_cursor"] == cursor + 1
        assert page["oversized_entry"] and page["byte_limit"] == 4096
        assert page["serialized_bytes"] == encoded_size(page["entries"])
        row, = page["entries"]
        assert row["id"] == f"u:bytes:{sum(len(s.encode()) for s in parts)}"
        assert row["turn_id"] == "t" and row["input_origin"] == "manual"
        parts.append(row["text"])
        if not page["has_more"]:
            break
        cursor = page["next_cursor"]
    assert "".join(parts) == text
    assert history.page(cursor=999)["serialized_bytes"] == 2
