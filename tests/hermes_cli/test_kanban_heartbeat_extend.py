"""Tests for `hermes kanban heartbeat --extend` (claim-TTL fix, t_f25bc73f).

A CLI heartbeat is issued by a fresh process whose ``_claimer_id()``
(host:pid) differs from the lock the claim was taken with, so the plain
liveness heartbeat must not be the only thing a long lane pass can do:
``--extend`` has to move ``claim_expires`` using the task row's STORED
``claim_lock`` (diagnosis t_887f124c, defect 1).
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import pytest

from hermes_cli import kanban as kc
from hermes_cli import kanban_db as kb


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _claimed_task_with_foreign_lock(ttl_seconds=60):
    """Create a task claimed by a *different* process's lock, the way a
    lane-pass CLI claim looks from the next fresh CLI invocation."""
    with kb.connect() as conn:
        t = kb.create_task(conn, title="x", assignee="a")
        kb.claim_task(conn, t, claimer="other-host:12345", ttl_seconds=ttl_seconds)
        before = kb.get_task(conn, t).claim_expires
    assert before is not None
    return t, before


def test_heartbeat_extend_moves_claim_expires(kanban_home):
    t, before = _claimed_task_with_foreign_lock(ttl_seconds=60)
    args = argparse.Namespace(task_id=t, note=None, extend=True)
    assert kc._cmd_heartbeat(args) == 0
    with kb.connect() as conn:
        after = kb.get_task(conn, t).claim_expires
    assert after is not None
    assert after > before
    # Default claim TTL (15 min) applied from the extend call.
    assert after > int(time.time()) + 800


def test_heartbeat_extend_also_records_liveness(kanban_home):
    t, _before = _claimed_task_with_foreign_lock(ttl_seconds=60)
    args = argparse.Namespace(task_id=t, note="extending", extend=True)
    assert kc._cmd_heartbeat(args) == 0
    with kb.connect() as conn:
        task = kb.get_task(conn, t)
    assert task.last_heartbeat_at is not None
    assert task.last_heartbeat_at >= int(time.time()) - 5


def test_heartbeat_without_extend_does_not_move_claim_expires(kanban_home):
    # Regression pin for defect 1: plain heartbeat is liveness-only.
    t, before = _claimed_task_with_foreign_lock(ttl_seconds=60)
    args = argparse.Namespace(task_id=t, note=None, extend=False)
    assert kc._cmd_heartbeat(args) == 0
    with kb.connect() as conn:
        task = kb.get_task(conn, t)
    assert task.claim_expires == before
    assert task.last_heartbeat_at is not None


def test_heartbeat_extend_not_running_returns_1(kanban_home):
    with kb.connect() as conn:
        t = kb.create_task(conn, title="x", assignee="a")
    args = argparse.Namespace(task_id=t, note=None, extend=True)
    assert kc._cmd_heartbeat(args) == 1
