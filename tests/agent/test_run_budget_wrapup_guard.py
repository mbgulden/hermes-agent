"""Run-budget wrap-up notice: the kanban board-cap guard (2026-11-10).

The core wrap-up notice keys off ``agent.run_budget_seconds``, a
profile-config value. On kanban worker sessions the task's board cap
is the run's real limit, so ``_maybe_inject_run_budget_wrapup`` must:

- never fire from a config budget below the board cap (the phantom
  that cut Proof A2 short: checkpoint-test carried a leftover 120s
  config budget and the worker obeyed its notice at ~96s);
- fire at 80% of the BOARD cap when the config budget is at/above it;
- fail open (config budget governs) when no board cap is resolvable;
- leave non-kanban sessions exactly as they were.
"""

from __future__ import annotations

import sqlite3
import time
import types

import pytest

from agent import conversation_loop as cl


def _board(tmp_path, rows):
    db = tmp_path / "board.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE tasks (id TEXT, max_runtime_seconds REAL)")
    con.executemany("INSERT INTO tasks VALUES (?, ?)", rows)
    con.commit()
    con.close()
    return str(db)


def _agent(budget, elapsed):
    return types.SimpleNamespace(
        run_budget_seconds=budget,
        _run_budget_started_at=time.time() - elapsed,
        _run_budget_wrapup_injected=False,
    )


def _messages():
    return [{"role": "tool", "content": "tool result"}]


@pytest.fixture
def kanban_env(tmp_path, monkeypatch):
    def _set(rows, task_id="t1"):
        db = _board(tmp_path, rows)
        monkeypatch.setenv("HERMES_KANBAN_TASK", task_id)
        monkeypatch.setenv("HERMES_KANBAN_DB", db)
        return db

    return _set


def test_config_below_board_cap_never_injects(kanban_env):
    """Phantom shape: a 120s config budget against a 14400s board cap,
    elapsed well past 80% of the config budget → suppressed, and the
    message is left untouched."""
    kanban_env([("t1", 14400)])
    agent = _agent(budget=120, elapsed=300)
    msgs = _messages()
    assert cl._maybe_inject_run_budget_wrapup(agent, msgs) is False
    assert msgs[0]["content"] == "tool result"
    assert agent._run_budget_wrapup_injected is False


def test_config_above_board_cap_fires_at_board_cap(kanban_env):
    """Config 20000 >= cap 14400: at 12000s elapsed the run is past 80%
    of the board cap (11520) but not 80% of the config budget (16000),
    so a firing here proves the timing derives from the board cap."""
    kanban_env([("t1", 14400)])
    agent = _agent(budget=20000, elapsed=12000)
    msgs = _messages()
    assert cl._maybe_inject_run_budget_wrapup(agent, msgs) is True
    assert cl.RUN_BUDGET_WRAPUP_NOTICE in msgs[0]["content"]
    assert agent._run_budget_wrapup_injected is True


def test_kanban_without_config_budget_stays_dormant(kanban_env):
    kanban_env([("t1", 14400)])
    agent = _agent(budget=None, elapsed=99999)
    msgs = _messages()
    assert cl._maybe_inject_run_budget_wrapup(agent, msgs) is False
    assert msgs[0]["content"] == "tool result"


def test_kanban_null_board_cap_fails_open(kanban_env):
    """A legacy NULL-cap row gives the guard nothing to contradict, so
    the config budget governs exactly as it did before the guard."""
    kanban_env([("t1", None)])
    agent = _agent(budget=120, elapsed=300)
    msgs = _messages()
    assert cl._maybe_inject_run_budget_wrapup(agent, msgs) is True
    assert cl.RUN_BUDGET_WRAPUP_NOTICE in msgs[0]["content"]


def test_non_kanban_session_unchanged(monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    agent = _agent(budget=120, elapsed=300)
    msgs = _messages()
    assert cl._maybe_inject_run_budget_wrapup(agent, msgs) is True
    assert cl.RUN_BUDGET_WRAPUP_NOTICE in msgs[0]["content"]


def test_non_kanban_before_threshold_stays_quiet(monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    agent = _agent(budget=3600, elapsed=60)
    msgs = _messages()
    assert cl._maybe_inject_run_budget_wrapup(agent, msgs) is False
    assert msgs[0]["content"] == "tool result"
