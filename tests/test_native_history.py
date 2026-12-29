"""The same native thread may have several physical rollout generations."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

import pytest

from parallel_codex_runner_core import app, native_history
from parallel_codex_runner_core.models import CodexHistoryEntry


@pytest.mark.parametrize("name", ["Notes #1", "选择?版本", "100%2Fready"])
def test_index_beats_the_newer_reverted_file_under_literal_paths(tmp_path, name):
    home = tmp_path / name
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    files = [sessions / f"rollout-{n}-task.jsonl" for n in (1, 2)]
    for index, (path, answer) in enumerate(zip(files, ("selected", "reverted"))):
        row = {"type": "event_msg", "payload": {"type": "agent_message", "message": answer}}
        path.write_text(json.dumps(row) + "\n")
        os.utime(path, (1000 + index, 1000 + index))
    index = home / "state_5.sqlite"
    with closing(sqlite3.connect(index)) as database, database:
        database.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT, rollout_path TEXT)")
        database.execute("INSERT INTO threads VALUES (?, ?, ?)", ("task", str(tmp_path), str(files[0])))

    records = native_history.load_codex_session_history(home, "task")
    assert [entry.text for entry in records] == ["selected"]
    sessions = app.query_resume_sessions_from_state(home, tmp_path, include_non_interactive=True)
    assert [item.session_id for item in sessions.sessions] == ["task"]
    assert list(tmp_path.iterdir()) == [home]
    copy = tmp_path / "copy.sqlite"
    app.copy_sqlite_database(index, copy)
    with closing(sqlite3.connect(copy)) as database:
        assert database.execute("SELECT id FROM threads").fetchone() == ("task",)


def test_visible_history_preserves_turn_boundaries_and_limits_before_deduplication():
    rows = [
        {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "问"}},
        {"type": "event_msg", "payload": {"type": "agent_reasoning", "text": "internal"}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "答"}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": "答"}},
    ]

    def read(budget, limit=None):
        return native_history.read_visible_history(
            Path("unused"), "thread", line_source=map(json.dumps, rows),
            max_content_bytes=budget, max_lines=limit,
        )

    assert [(row.text, row.id, row.turn_id) for row in read(9)] == [
        ("问", "history:thread:1", "t"), ("答", "history:thread:3", "t"),
    ]
    assert [row.text for row in read(3, limit=3)] == ["问"]
    with pytest.raises(ValueError, match="too large"):
        read(8)


def fragment(number, text, *, source="event", turn="first"):
    entry = CodexHistoryEntry("output", text, f"row-{number}", turn)
    return number, source, turn, entry


def test_long_output_compares_each_fragment_without_rescanning_the_entire_prefix(monkeypatch):
    parts = [f"第 {index:04d} 段  📕" for index in range(1024)]
    original = native_history.comparable_codex_history_text
    visited = 0

    def measure(category, text):
        nonlocal visited
        visited += len(text)
        return original(category, text)

    monkeypatch.setattr(native_history, "comparable_codex_history_text", measure)
    chunks = [fragment(i, text) for i, text in enumerate(parts)]
    combined = "\n".join(parts)
    mirror = " ".join(parts) + "<oai-mem-citation>src</oai-mem-citation>"
    rows = native_history.merge_candidates([fragment(len(parts), mirror, source="response"), *chunks], ())
    assert rows == [CodexHistoryEntry("output", combined, "row-0", "first")]
    assert visited < 4 * len(combined)


def test_a_split_memory_citation_still_matches_the_clean_event():
    rows = [
        fragment(1, "Earlier<oai-mem-citation>nested", source="response"),
        fragment(2, "information</oai-mem-citation>", source="response"),
        fragment(3, "Earlier"),
        fragment(4, "Later", turn="second"),
    ]
    assert native_history.merge_candidates(rows, ()) == [rows[2][-1], rows[3][-1]]


def test_equal_length_output_needs_an_exact_comparison_and_distinct_turns_stay_separate():
    rows = [fragment(1, "yes"), fragment(2, "and"), fragment(3, "yes", turn="next")]
    assert native_history.merge_candidates(rows, ()) == [
        CodexHistoryEntry("output", "yes\nand", "row-1", "first"), rows[2][-1],
    ]


def test_copying_history_respects_both_literal_database_names(tmp_path):
    source = tmp_path / "Agent #3"
    target = tmp_path / "100%2F ?"
    for directory in (source, target):
        directory.mkdir()
        with closing(sqlite3.connect(directory / "thread_history_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_turns(thread_id TEXT, title TEXT)")
            db.execute("INSERT INTO thread_turns VALUES ('task', ?)", (directory.name,))
            db.execute("INSERT INTO thread_turns VALUES ('other', ?)", (directory.name,))

    app.import_history_projection(source, target, ("task",))
    with closing(sqlite3.connect(target / "thread_history_1.sqlite")) as db:
        assert dict(db.execute("SELECT thread_id, title FROM thread_turns")) == {
            "task": source.name, "other": target.name,
        }
