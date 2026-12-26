"""Wiring-level regression tests for the P1a runtime fix (t_e76855d3).

Each test drives the REAL dispatch / goal-loop path, not just the guard
library, and fails on the pre-fix behavior proven at review t_1c3aefab:

1. Spawn cap was checked inside ``_default_spawn`` AFTER claim, counting
   ALL running tasks (incl. muse + the just-claimed row); a refused spawn
   returned None and the caller counted it as spawned, stranding a
   running row with no worker.
2. The stagnation breaker recorded ``note(True)`` after every settled
   goal-loop turn, so it could never trip, and a trip never stopped
   the loop.
3. The okf single-flight flock raised RuntimeError for every concurrent
   client after the first.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time

import pytest


@pytest.fixture()
def kanban_home(monkeypatch):
    """Fresh HERMES_HOME with kanban DB + alpha/beta/muse profiles."""
    test_home = tempfile.mkdtemp(prefix="p1a_fix_test_")
    for prof in ("alpha", "beta", "muse", "default"):
        os.makedirs(os.path.join(test_home, "profiles", prof), exist_ok=True)
        with open(os.path.join(test_home, "profiles", prof, "config.yaml"), "w") as fh:
            fh.write("{}\n")
    monkeypatch.setenv("HERMES_HOME", test_home)
    from hermes_cli import kanban_db

    yield kanban_db


def _seed_running(kb, conn, *, assignee, pid=None, heartbeat_age=None):
    """Create a task and force it into a running state with the given
    worker binding (pid / heartbeat), bypassing dispatch."""
    task_id = kb.create_task(conn, title=f"seed-{assignee}", assignee=assignee)
    now = int(time.time())
    # Fresh heartbeat + live claim so the reclaim phase leaves the seed
    # alone; pid defaults to this (alive) process for bound workers.
    heartbeat = now - (heartbeat_age or 0)
    with kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET status='running', worker_pid=?, "
            "worker_started_at=?, last_heartbeat_at=?, claim_lock=?, "
            "claim_expires=? WHERE id=?",
            (pid, now - 60 if pid else None, heartbeat,
             f"seed-{task_id}", now + 3600, task_id),
        )
    return task_id


def _task_row(conn, task_id):
    return conn.execute(
        "SELECT status, claim_lock, worker_pid, current_run_id, "
        "consecutive_failures FROM tasks WHERE id=?",
        (task_id,),
    ).fetchone()


# ---------------------------------------------------------------------------
# 1. Pre-claim spawn gate
# ---------------------------------------------------------------------------

def test_spawn_cap_refuses_pre_claim_and_leaves_task_ready(kanban_home, monkeypatch):
    """Cap full of heartbeat-bound fleet workers: the ready task must not
    be claimed, no run may be created, and the spawn fn must not be called."""
    kb = kanban_home
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd

    monkeypatch.setenv("P1A_SPAWN_CAP", "2")
    calls = []
    monkeypatch.setattr(
        kbd, "_default_spawn",
        lambda task, workspace, board=None: calls.append(task.id) or 4242,
    )
    with kbc.connect_closing() as conn:
        kb.create_board(slug="default", name="Test")
        _seed_running(kb, conn, assignee="alpha", pid=os.getpid(), heartbeat_age=10)
        _seed_running(kb, conn, assignee="beta", pid=os.getpid(), heartbeat_age=10)
        ready_id = kb.create_task(conn, title="ready", assignee="alpha")

    with kbc.connect_closing() as conn:
        res = kbd.dispatch_once(conn, spawn_fn=None)

    assert calls == [], "spawn fn called despite cap being full"
    assert ready_id not in [s[0] for s in res.spawned]
    assert ready_id in [s[0] for s in res.skipped_spawn_capped]
    with kbc.connect_closing() as conn:
        row = _task_row(conn, ready_id)
        assert row["status"] == "ready"
        assert row["claim_lock"] is None
        assert row["current_run_id"] is None
        runs = conn.execute(
            "SELECT COUNT(*) FROM task_runs WHERE task_id=?", (ready_id,)
        ).fetchone()[0]
        assert runs == 0, "refused pre-claim spawn must not create a run"


def test_spawn_cap_excludes_muse_and_claimed_not_spawned(kanban_home, monkeypatch):
    """Muse running rows and claimed-but-unspawned rows (no pid/heartbeat)
    must not consume the managed-worker cap: with cap=2 and only one
    heartbeat-bound fleet worker, a ready fleet task still spawns even
    with 6 muse + 3 claimed-not-spawned rows running."""
    kb = kanban_home
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd

    monkeypatch.setenv("P1A_SPAWN_CAP", "2")
    calls = []
    monkeypatch.setattr(
        kbd, "_default_spawn",
        lambda task, workspace, board=None: calls.append(task.id) or 4242,
    )
    with kbc.connect_closing() as conn:
        kb.create_board(slug="default", name="Test")
        for _ in range(6):
            _seed_running(kb, conn, assignee="muse", pid=os.getpid(), heartbeat_age=5)
        for _ in range(3):
            _seed_running(kb, conn, assignee="alpha")  # claimed, never spawned
        _seed_running(kb, conn, assignee="beta", pid=os.getpid(), heartbeat_age=10)
        ready_id = kb.create_task(conn, title="ready", assignee="alpha")

    with kbc.connect_closing() as conn:
        res = kbd.dispatch_once(conn, spawn_fn=None)

    assert calls == [ready_id]
    assert ready_id in [s[0] for s in res.spawned]
    with kbc.connect_closing() as conn:
        row = _task_row(conn, ready_id)
        assert row["status"] == "running"
        assert row["worker_pid"] == 4242


def test_spawn_returning_none_releases_claim_back_to_ready(kanban_home, monkeypatch):
    """Defense in depth: if the spawn fn still refuses (returns None)
    after claim, the claim is released back to ready with no failure
    counted — never stranded running and never counted as spawned."""
    kb = kanban_home
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd

    monkeypatch.setenv("P1A_SPAWN_CAP", "20")
    monkeypatch.setattr(
        kbd, "_default_spawn", lambda task, workspace, board=None: None
    )
    with kbc.connect_closing() as conn:
        kb.create_board(slug="default", name="Test")
        ready_id = kb.create_task(conn, title="ready", assignee="alpha")

    with kbc.connect_closing() as conn:
        res = kbd.dispatch_once(conn, spawn_fn=None)

    assert ready_id not in [s[0] for s in res.spawned]
    with kbc.connect_closing() as conn:
        row = _task_row(conn, ready_id)
        assert row["status"] == "ready", f"stranded in {row['status']}"
        assert row["claim_lock"] is None
        assert row["worker_pid"] is None
        assert row["current_run_id"] is None
        assert row["consecutive_failures"] == 0
        run = conn.execute(
            "SELECT outcome FROM task_runs WHERE task_id=? ORDER BY id DESC",
            (ready_id,),
        ).fetchone()
        assert run is not None and run["outcome"] == "spawn_capped"


# ---------------------------------------------------------------------------
# 2. Stagnation breaker through the real goal loop
# ---------------------------------------------------------------------------

def _patch_judge_continue(monkeypatch):
    from hermes_cli import goals

    monkeypatch.setattr(
        goals, "judge_goal",
        lambda goal, response, **kw: ("continue", "no change", False, True, False),
    )
    return goals


def test_stagnation_trips_and_stops_goal_loop(monkeypatch):
    """No-progress turns trip the breaker and STOP the loop (block +
    return), instead of note(True) every turn burning the full budget."""
    goals = _patch_judge_continue(monkeypatch)
    from hermes_cli.p1a_worker_guard import StagnationBreaker

    breaker = StagnationBreaker(no_progress_limit=3, hard_cap=90)
    turns, blocks = [], []

    def check(verdict, wait):
        tripped, why = breaker.note(False)
        return why if tripped else None

    res = goals.run_kanban_goal_loop(
        task_id="t1",
        goal_text="do the thing",
        run_turn=lambda p: turns.append(p) or "same output",
        task_status_fn=lambda: "running",
        block_fn=blocks.append,
        max_turns=20,
        first_response="same output",
        stagnation_check=check,
    )
    assert res["outcome"] == "blocked_stagnation"
    assert len(turns) < 20, "loop kept continuing after the trip"
    assert blocks and "stagnation" in blocks[0].lower()


def test_progressing_turns_do_not_trip_goal_loop(monkeypatch):
    """Real progress every turn never trips; the loop ends via the
    worker completing the task."""
    goals = _patch_judge_continue(monkeypatch)
    from hermes_cli.p1a_worker_guard import StagnationBreaker

    breaker = StagnationBreaker(no_progress_limit=3, hard_cap=90)
    state = {"status": "running", "turns": 0}

    def run_turn(prompt):
        state["turns"] += 1
        if state["turns"] >= 6:
            state["status"] = "done"
        return f"progress {state['turns']}"

    blocks = []
    res = goals.run_kanban_goal_loop(
        task_id="t1",
        goal_text="do the thing",
        run_turn=run_turn,
        task_status_fn=lambda: state["status"],
        block_fn=blocks.append,
        max_turns=20,
        first_response="start",
        stagnation_check=lambda verdict, wait: (
            None if not breaker.note(True)[0] else "tripped"
        ),
    )
    assert res["outcome"] == "completed_by_worker"
    assert blocks == []


def test_stagnation_breaker_unit():
    from hermes_cli.p1a_worker_guard import StagnationBreaker

    breaker = StagnationBreaker(no_progress_limit=25, hard_cap=90)
    for _ in range(24):
        tripped, _ = breaker.note(False)
        assert not tripped
    tripped, why = breaker.note(False)
    assert tripped and "no progress" in why

    breaker2 = StagnationBreaker(no_progress_limit=25, hard_cap=90)
    for _ in range(60):
        tripped, _ = breaker2.note(True)
        assert not tripped


def test_board_progress_snapshot_ignores_heartbeats(tmp_path):
    """The session_kanban progress signal counts board mutations
    (comments / lifecycle events), never heartbeats."""
    from gateway.session_kanban import _p1a_progress_snapshot

    db = tmp_path / "kanban.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, "
        "run_id INTEGER, kind TEXT, payload TEXT, created_at INTEGER)"
    )
    conn.execute(
        "CREATE TABLE task_comments (id INTEGER PRIMARY KEY, task_id TEXT, "
        "body TEXT, created_at INTEGER)"
    )
    for kind in ("claimed", "spawned", "heartbeat", "heartbeat", "worker_bound"):
        conn.execute(
            "INSERT INTO task_events (task_id, kind, created_at) VALUES ('t1', ?, 1)",
            (kind,),
        )
    conn.commit()
    assert _p1a_progress_snapshot(str(db), "t1") == 0
    conn.execute(
        "INSERT INTO task_comments (task_id, body, created_at) VALUES ('t1', 'checkpoint', 2)"
    )
    conn.execute(
        "INSERT INTO task_events (task_id, kind, created_at) VALUES ('t1', 'commented', 2)"
    )
    conn.commit()
    conn.close()
    assert _p1a_progress_snapshot(str(db), "t1") == 2


# ---------------------------------------------------------------------------
# 3. okf flock: concurrent clients degrade gracefully, never raise
# ---------------------------------------------------------------------------

def test_okf_single_flight_second_client_degrades_without_raising(tmp_path):
    from hermes_cli.p1a_worker_guard import acquire_single_flight

    lock_path = tmp_path / "p1a-okf.lock"
    first = acquire_single_flight(lock_path)
    assert first is not None, "first client holds the single-flight lock"
    # Second concurrent client: no exception, returns None so the caller
    # proceeds with its own server instead of failing the worker.
    second = acquire_single_flight(lock_path)
    assert second is None
    first.release()
    third = acquire_single_flight(lock_path)
    assert third is not None
    third.release()
