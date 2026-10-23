"""Tests for kanban run instrumentation (turn/token usage in run metadata).

When a run closes, ``hermes_cli.kanban_db._end_run`` enriches the run's
metadata with usage read from the worker profile's state.db: turn count
(assistant messages), token totals, and the model.  The enrichment is
fail-soft — any problem (no session, missing state.db, locked DB) leaves
the caller's metadata untouched and never breaks run close.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME with an empty kanban DB."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _make_state_db(path: Path, sessions, messages) -> None:
    """Create a minimal profile state.db with sessions/messages rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE sessions ("
        " id TEXT PRIMARY KEY, source TEXT, model TEXT, started_at REAL,"
        " input_tokens INTEGER, output_tokens INTEGER,"
        " cache_read_tokens INTEGER, cache_write_tokens INTEGER,"
        " reasoning_tokens INTEGER, message_count INTEGER)"
    )
    conn.execute(
        "CREATE TABLE messages ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,"
        " role TEXT, content TEXT)"
    )
    conn.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)", sessions)
    conn.executemany(
        "INSERT INTO messages (session_id, role, content) VALUES (?,?,?)",
        messages,
    )
    conn.commit()
    conn.close()


def _closed_run_metadata(conn, task_id: str):
    row = conn.execute(
        "SELECT metadata FROM task_runs WHERE task_id = ? ORDER BY id DESC",
        (task_id,),
    ).fetchone()
    assert row is not None
    return json.loads(row["metadata"]) if row["metadata"] else None


def test_end_run_records_usage_from_task_session(kanban_home):
    """tasks.session_id set -> usage copied from that session's state.db row."""
    sid = "sess_usage_1"
    state_db = kanban_home / "profiles" / "kai" / "state.db"
    _make_state_db(
        state_db,
        sessions=[(sid, "kanban", "test-model", time.time(), 1000, 200, 30, 40, 50, 6)],
        messages=[
            (sid, "user", "work kanban task t_placeholder"),
            (sid, "assistant", "a1"),
            (sid, "tool", "tool out"),
            (sid, "assistant", "a2"),
            (sid, "user", "u2"),
            (sid, "assistant", "a3"),
        ],
    )
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="usage", assignee="kai", session_id=sid)
        kb.claim_task(conn, tid)
        assert kb.complete_task(conn, tid, result="ok")
        md = _closed_run_metadata(conn, tid)
    assert md["turn_count"] == 3
    assert md["input_tokens"] == 1000
    assert md["output_tokens"] == 200
    assert md["total_tokens"] == 1200
    assert md["cache_read_tokens"] == 30
    assert md["cache_write_tokens"] == 40
    assert md["reasoning_tokens"] == 50
    assert md["model"] == "test-model"
    assert md["usage_session_id"] == sid


def test_end_run_resolves_worker_session_by_spawn_prompt(kanban_home):
    """No tasks.session_id (the dispatcher case): the worker session is
    found in the profile state.db by its literal spawn prompt."""
    sid = "sess_spawn_1"
    state_db = kanban_home / "profiles" / "kai" / "state.db"
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="spawn", assignee="kai")
    _make_state_db(
        state_db,
        sessions=[(sid, "kanban", "spawn-model", time.time(), 500, 60, 0, 0, 5, 3)],
        messages=[
            (sid, "user", f"work kanban task {tid}"),
            (sid, "assistant", "working"),
            (sid, "assistant", "done"),
        ],
    )
    with kb.connect() as conn:
        kb.claim_task(conn, tid)
        assert kb.complete_task(conn, tid, result="ok")
        md = _closed_run_metadata(conn, tid)
    assert md["usage_session_id"] == sid
    assert md["turn_count"] == 2
    assert md["input_tokens"] == 500
    assert md["output_tokens"] == 60
    assert md["total_tokens"] == 560
    assert md["model"] == "spawn-model"


def test_end_run_without_session_data_closes_cleanly(kanban_home):
    """Fail-soft: session_id points nowhere and no state.db exists; the
    run still closes and the caller's metadata is stored unchanged."""
    with kb.connect() as conn:
        tid = kb.create_task(
            conn, title="plain", assignee="kai", session_id="sess_missing"
        )
        kb.claim_task(conn, tid)
        assert kb.complete_task(conn, tid, result="ok", metadata={"worker_note": "hi"})
        md = _closed_run_metadata(conn, tid)
    assert md == {"worker_note": "hi"}
