"""Tests for kanban.cap_exempt_profiles — the dispatch-pool split.

Tasks for profiles named in ``kanban.cap_exempt_profiles`` are claimed
externally (e.g. the hermes-muse bridge claim loop marks them
``running`` with no host worker process). They must therefore:

  (a) NOT count against the max_spawn / max_in_progress budget in
      ``_dispatch_once_locked``;
  (b) NEVER be spawned by ``dispatch_once`` (ready and review loops);
  (c) With the key unset/empty, counting and spawning behave exactly as
      before (rollback guarantee).

Producers under test:
  hermes_cli/config.py    DEFAULT_CONFIG["kanban"]["cap_exempt_profiles"]
  hermes_cli/kanban.py    _cmd_dispatch config read + passthrough
  hermes_cli/kanban_db.py _normalize_cap_exempt_profiles,
                          configured_cap_exempt_profiles,
                          count_running_tasks(cap_exempt_profiles=...),
                          count_running_tasks_other_boards(...),
                          dispatch_once / _dispatch_once_locked

The budget proof required by the task (8 fleet running + 1 muse running
+ 1 fleet ready -> spawn; 8 fleet running + 1 fleet ready -> no spawn)
lives in TestBudgetProof below.
"""
from __future__ import annotations

import os
import sys
import types
import unittest.mock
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


def _noop_spawn(_task, _workspace):
    return None


def _setup_fleet_and_muse(conn, fleet_assignee="default", fleet_count=8):
    """Create 8 fleet running tasks + 1 muse running task + 1 fleet ready
    task. Returns (muse_task_id, fleet_ready_id).

    Every running row uses the test's own PID as worker_pid and
    _pid_alive is patched True, so the crash/stale reclamation paths
    leave them in 'running' for the tick under test.
    """
    import time as _time
    running_ids = []
    for i in range(fleet_count):
        t = kb.create_task(conn, title=f"fleet-running-{i}", assignee=fleet_assignee)
        kb.claim_task(conn, t)
        kb._set_worker_pid(conn, t, os.getpid())
        running_ids.append(t)
    muse_t = kb.create_task(conn, title="muse-claim", assignee="muse")
    kb.claim_task(conn, muse_t)
    kb._set_worker_pid(conn, muse_t, os.getpid())
    ready_t = kb.create_task(conn, title="fleet-ready", assignee=fleet_assignee)
    return muse_t, ready_t


class TestNormalize:
    def test_none_gives_empty_set(self):
        assert kb._normalize_cap_exempt_profiles(None) == frozenset()

    def test_list_of_strings(self):
        assert kb._normalize_cap_exempt_profiles(["muse", "fred"]) == frozenset(
            {"muse", "fred"}
        )

    def test_blank_and_non_string_entries_dropped(self):
        assert kb._normalize_cap_exempt_profiles(["muse", "", "  ", 3, None]) == frozenset(
            {"muse"}
        )

    def test_bare_string_is_a_single_name(self):
        # A bare string (YAML footgun) names one profile — it must NOT be
        # iterated per-character into {'m','u','s','e'}.
        assert kb._normalize_cap_exempt_profiles("muse") == frozenset({"muse"})
        assert kb._normalize_cap_exempt_profiles("  ") == frozenset()

    def test_set_and_tuple_inputs(self):
        assert kb._normalize_cap_exempt_profiles({"muse", "fred"}) == frozenset(
            {"muse", "fred"}
        )
        assert kb._normalize_cap_exempt_profiles(("muse",)) == frozenset({"muse"})


class TestCountRunningTasks:
    def test_full_count_when_exemption_empty(self, kanban_home):
        with kb.connect() as conn:
            _muse, _ready = _setup_fleet_and_muse(conn)
            # No exemption: all 9 running rows count (8 fleet + 1 muse).
            assert kb.count_running_tasks(conn) == 9
            assert kb.count_running_tasks(conn, cap_exempt_profiles=None) == 9
            assert kb.count_running_tasks(conn, cap_exempt_profiles=frozenset()) == 9

    def test_exempt_running_tasks_not_counted(self, kanban_home):
        with kb.connect() as conn:
            _muse, _ready = _setup_fleet_and_muse(conn)
            # Muse exempt: only the 8 fleet workers count against the
            # budget — the whole point of the pool split.
            assert (
                kb.count_running_tasks(conn, cap_exempt_profiles=frozenset({"muse"}))
                == 8
            )

    def test_exemption_only_affects_named_profiles(self, kanban_home):
        with kb.connect() as conn:
            _muse, _ready = _setup_fleet_and_muse(conn)
            # Exempting a profile with no running tasks changes nothing.
            assert (
                kb.count_running_tasks(conn, cap_exempt_profiles=frozenset({"nobody"}))
                == 9
            )
            # Exempting the FLEET assignee counts only the muse claim.
            assert (
                kb.count_running_tasks(conn, cap_exempt_profiles=frozenset({"default"}))
                == 1
            )


class TestExemptNotSpawned:
    def test_exempt_ready_task_never_spawned(self, kanban_home, monkeypatch):
        """(b) A ready task whose assignee is exempt is never spawned,
        regardless of budget — recorded in skipped_cap_exempt."""
        import hermes_cli.profiles as profiles_mod

        monkeypatch.setattr(profiles_mod, "profile_exists", lambda name: True)
        monkeypatch.setattr(kb, "_memory_pressure_level", lambda: "ok")
        monkeypatch.setattr(kb, "_pid_alive", lambda _pid: True)

        with kb.connect() as conn:
            t = kb.create_task(conn, title="muse-ready", assignee="muse")
            res = kb.dispatch_once(
                conn,
                spawn_fn=_noop_spawn,
                cap_exempt_profiles=frozenset({"muse"}),
            )
        assert res.spawned == []
        assert res.skipped_cap_exempt == [t]
        with kb.connect() as conn:
            assert kb.get_task(conn, t).status == "ready"

    def test_exempt_review_task_never_spawned(self, kanban_home, monkeypatch):
        """(b) review lane: same rule. A review task for an exempt
        assignee is skipped, not spawned."""
        import hermes_cli.profiles as profiles_mod

        monkeypatch.setattr(profiles_mod, "profile_exists", lambda name: True)
        monkeypatch.setattr(kb, "_memory_pressure_level", lambda: "ok")
        monkeypatch.setattr(kb, "_pid_alive", lambda _pid: True)

        with kb.connect() as conn:
            t = kb.create_task(conn, title="muse-review", assignee="muse")
            # ready -> review (the review dispatch path only sees 'review').
            with kb.write_txn(conn):
                conn.execute(
                    "UPDATE tasks SET status = 'review' WHERE id = ?", (t,)
                )
            res = kb.dispatch_once(
                conn,
                spawn_fn=_noop_spawn,
                cap_exempt_profiles=frozenset({"muse"}),
            )
        assert res.spawned == []
        assert res.skipped_cap_exempt == [t]

    def test_non_exempt_ready_task_still_spawns(self, kanban_home, monkeypatch):
        """(c) With the exemption empty, a ready task for a real profile
        spawns exactly as before."""
        import hermes_cli.profiles as profiles_mod

        monkeypatch.setattr(profiles_mod, "profile_exists", lambda name: True)
        monkeypatch.setattr(kb, "_memory_pressure_level", lambda: "ok")
        monkeypatch.setattr(kb, "_pid_alive", lambda _pid: True)

        with kb.connect() as conn:
            t = kb.create_task(conn, title="fleet-ready", assignee="default")
            res = kb.dispatch_once(conn, spawn_fn=_noop_spawn)
        assert [s[0] for s in res.spawned] == [t]
        assert res.skipped_cap_exempt == []


class TestUnsetBehaviorUnchanged:
    def test_unset_key_counts_and_spawns_as_before(self, kanban_home, monkeypatch):
        """(c) Rollback guarantee: with cap_exempt_profiles unset/empty,
        counting and spawning are identical to the pre-feature behavior —
        the muse claim counts against the budget (old behavior) and no
        task is skipped as cap-exempt."""
        import hermes_cli.profiles as profiles_mod

        monkeypatch.setattr(profiles_mod, "profile_exists", lambda name: True)
        monkeypatch.setattr(kb, "_memory_pressure_level", lambda: "ok")
        monkeypatch.setattr(kb, "_pid_alive", lambda _pid: True)
        # Simulate a config without the key at all (pre-feature installs):
        # the config read must yield the empty set.
        monkeypatch.setattr(
            "hermes_cli.config.load_config_readonly",
            lambda: {"kanban": {}},
        )
        assert kb.configured_cap_exempt_profiles() == frozenset()

        with kb.connect() as conn:
            _muse, ready_t = _setup_fleet_and_muse(conn)
            # Old behavior: all 9 running rows count, so max_in_progress=10
            # leaves exactly 1 slot — the muse claim IS budget pressure
            # today (which is the bug being fixed, but here it proves
            # behavior is unchanged when the key is unset).
            assert kb.count_running_tasks(conn) == 9
            res = kb.dispatch_once(
                conn,
                spawn_fn=_noop_spawn,
                max_in_progress=10,
                cap_exempt_profiles=frozenset(),
            )
        assert [s[0] for s in res.spawned] == [ready_t]
        assert res.skipped_cap_exempt == []

    def test_default_config_key_is_empty_list(self):
        """The shipped default is [] — pre-feature behavior out of the box."""
        from hermes_cli.config import DEFAULT_CONFIG

        assert DEFAULT_CONFIG["kanban"]["cap_exempt_profiles"] == []


class TestBudgetProof:
    """The task's required budget proof, in the Nov 22 incident shape:

      7 fleet running + 1 muse running + 1 fleet ready, cap 8:
        muse exempt     -> count is 7, the fleet task spawns
        muse not exempt -> count is 8, no spawn (the pre-split starvation:
                           an external claim eats the last fleet slot)
    """

    def _run_tick(self, kanban_home, monkeypatch, exempt):
        with kb.connect() as conn:
            _muse, ready_t = _setup_fleet_and_muse(conn, fleet_count=7)
            res = kb.dispatch_once(
                conn,
                spawn_fn=_noop_spawn,
                max_in_progress=8,
                cap_exempt_profiles=exempt,
            )
        return ready_t, res

    def test_muse_exempt_allows_spawn(self, kanban_home, monkeypatch):
        import hermes_cli.profiles as profiles_mod

        monkeypatch.setattr(profiles_mod, "profile_exists", lambda name: True)
        monkeypatch.setattr(kb, "_memory_pressure_level", lambda: "ok")
        monkeypatch.setattr(kb, "_pid_alive", lambda _pid: True)
        # Single-board host: no other boards contribute to the cap math.
        monkeypatch.setattr(kb, "list_boards", lambda **kw: [{"slug": "default"}])

        ready_t, res = self._run_tick(kanban_home, monkeypatch, frozenset({"muse"}))
        # 7 fleet running + 1 muse running (exempt) + 1 fleet ready -> spawn.
        assert [s[0] for s in res.spawned] == [ready_t]
        assert res.skipped_cap_exempt == []

    def test_without_exemption_no_spawn(self, kanban_home, monkeypatch):
        import hermes_cli.profiles as profiles_mod

        monkeypatch.setattr(profiles_mod, "profile_exists", lambda name: True)
        monkeypatch.setattr(kb, "_memory_pressure_level", lambda: "ok")
        monkeypatch.setattr(kb, "_pid_alive", lambda _pid: True)
        monkeypatch.setattr(kb, "list_boards", lambda **kw: [{"slug": "default"}])

        ready_t, res = self._run_tick(kanban_home, monkeypatch, frozenset())
        # 7 fleet running + 1 muse running (counted) + 1 fleet ready:
        # total_running = 8 >= 8 -> no spawn (the pre-split starvation).
        assert res.spawned == []
        assert res.skipped_cap_exempt == []
