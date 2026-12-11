"""recompute_ready resolves failure_limit from kanban.failure_limit config.

Callers that pass no limit (most of them) previously fell back straight to
DEFAULT_FAILURE_LIMIT, ignoring an operator's configured
``kanban.failure_limit``. With config at 1, a blocked task at
consecutive_failures=1 with no sticky event auto-recovered on the next
tick even though the breaker was configured to trip at 1.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _set_config_limit(monkeypatch: pytest.MonkeyPatch, value) -> None:
    import hermes_cli.config as cfg
    monkeypatch.setattr(
        cfg, "load_config_readonly",
        lambda: {"kanban": {"failure_limit": value}},
    )


def _blocked_task(conn, *, failures: int, max_retries=None, sticky: bool = False) -> str:
    tid = kb.create_task(conn, title="blocked record")
    conn.execute(
        "UPDATE tasks SET status='blocked', consecutive_failures=?, max_retries=? "
        "WHERE id=?", (failures, max_retries, tid),
    )
    if sticky:
        kb._append_event(conn, tid, "blocked", {"reason": "operator"})
    conn.commit()
    return tid


def test_config_limit_1_holds_cf1_blocked(kanban_home, monkeypatch):
    _set_config_limit(monkeypatch, 1)
    with kbc.connect() as conn:
        tid = _blocked_task(conn, failures=1)
        assert kb.recompute_ready(conn) == 0
        assert kb.get_task(conn, tid).status == "blocked"


def test_config_limit_2_promotes_cf1_blocked(kanban_home, monkeypatch):
    _set_config_limit(monkeypatch, 2)
    with kbc.connect() as conn:
        tid = _blocked_task(conn, failures=1)
        assert kb.recompute_ready(conn) == 1
        assert kb.get_task(conn, tid).status == "ready"


def test_explicit_limit_beats_config(kanban_home, monkeypatch):
    _set_config_limit(monkeypatch, 1)
    with kbc.connect() as conn:
        tid = _blocked_task(conn, failures=1)
        assert kb.recompute_ready(conn, failure_limit=2) == 1
        assert kb.get_task(conn, tid).status == "ready"


def test_sticky_holds_at_any_limit(kanban_home, monkeypatch):
    _set_config_limit(monkeypatch, 5)
    with kbc.connect() as conn:
        tid = _blocked_task(conn, failures=0, sticky=True)
        assert kb.recompute_ready(conn) == 0
        assert kb.get_task(conn, tid).status == "blocked"


def test_transient_cf0_still_auto_recovers(kanban_home, monkeypatch):
    _set_config_limit(monkeypatch, 1)
    with kbc.connect() as conn:
        tid = _blocked_task(conn, failures=0)
        assert kb.recompute_ready(conn) == 1
        assert kb.get_task(conn, tid).status == "ready"


def test_todo_promotion_unchanged(kanban_home, monkeypatch):
    _set_config_limit(monkeypatch, 1)
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="todo task")
        conn.execute("UPDATE tasks SET status='todo' WHERE id=?", (tid,))
        conn.commit()
        assert kb.recompute_ready(conn) == 1
        assert kb.get_task(conn, tid).status == "ready"


def test_max_retries_override_wins_over_config(kanban_home, monkeypatch):
    _set_config_limit(monkeypatch, 1)
    with kbc.connect() as conn:
        tid = _blocked_task(conn, failures=1, max_retries=3)
        assert kb.recompute_ready(conn) == 1
        assert kb.get_task(conn, tid).status == "ready"


def test_max_retries_below_config_holds(kanban_home, monkeypatch):
    _set_config_limit(monkeypatch, 5)
    with kbc.connect() as conn:
        tid = _blocked_task(conn, failures=1, max_retries=1)
        assert kb.recompute_ready(conn) == 0
        assert kb.get_task(conn, tid).status == "blocked"


def test_invalid_config_falls_back_to_default(kanban_home, monkeypatch):
    _set_config_limit(monkeypatch, "not-a-number")
    assert kb._configured_failure_limit() == kb.DEFAULT_FAILURE_LIMIT
    _set_config_limit(monkeypatch, 0)
    assert kb._configured_failure_limit() == kb.DEFAULT_FAILURE_LIMIT
    _set_config_limit(monkeypatch, None)
    assert kb._configured_failure_limit() == kb.DEFAULT_FAILURE_LIMIT
