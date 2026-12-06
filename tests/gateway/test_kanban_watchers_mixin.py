"""Tests for the extracted GatewayKanbanWatchersMixin (god-file Phase 3).

The kanban watcher loops were lifted out of gateway/run.py into a mixin that
GatewayRunner inherits. These tests confirm the mixin exposes the methods and
that GatewayRunner picks them up via the MRO (behavior-neutral relocation).
"""

from __future__ import annotations

import inspect

from gateway.kanban_watchers import GatewayKanbanWatchersMixin

KANBAN_METHODS = [
    "_kanban_notifier_watcher",
    "_kanban_dispatcher_watcher",
    "_kanban_advance",
    "_kanban_unsub",
    "_kanban_rewind",
    "_deliver_kanban_artifacts",
]


def test_mixin_defines_kanban_methods():
    for m in KANBAN_METHODS:
        assert hasattr(GatewayKanbanWatchersMixin, m), f"mixin missing {m}"


def test_gateway_runner_inherits_mixin():
    # Import here so a heavy gateway import only happens if the first test passed.
    from gateway.run import GatewayRunner

    assert issubclass(GatewayRunner, GatewayKanbanWatchersMixin)
    # Each kanban method resolves to the mixin's implementation via the MRO.
    for m in KANBAN_METHODS:
        owner = next(c for c in GatewayRunner.__mro__ if m in c.__dict__)
        assert owner is GatewayKanbanWatchersMixin, (
            f"{m} resolved to {owner.__name__}, expected the mixin"
        )


def test_watcher_loops_are_coroutines():
    # The two long-running watchers are async loops.
    assert inspect.iscoroutinefunction(GatewayKanbanWatchersMixin._kanban_notifier_watcher)
    assert inspect.iscoroutinefunction(GatewayKanbanWatchersMixin._kanban_dispatcher_watcher)


def test_singleton_dispatcher_lock_is_exclusive(tmp_path):
    """Only one holder of the dispatcher lock at a time — the backstop that
    stops concurrent dispatchers double reclaiming and corrupting shared
    kanban SQLite index pages under wal_autocheckpoint=0."""
    import os

    from gateway.kanban_watchers import _acquire_singleton_lock, _release_singleton_lock

    lock = tmp_path / "kanban" / ".dispatcher.lock"

    h1, st1 = _acquire_singleton_lock(lock)
    assert st1 == "held" and h1 is not None

    # A second acquire while the first is held must be refused, not granted.
    h2, st2 = _acquire_singleton_lock(lock)
    assert st2 == "contended" and h2 is None

    # Releasing the first lets a fresh acquire succeed (lock is reusable).
    _release_singleton_lock(h1)
    h3, st3 = _acquire_singleton_lock(lock)
    assert st3 == "held" and h3 is not None
    _release_singleton_lock(h3)


def _fake_tick_result(**overrides):
    """Minimal DispatchResult stand-in for the B3 aggregation tests."""
    from types import SimpleNamespace

    base = {
        "spawned": [],
        "skipped_locked": False,
        "respawn_guarded": [],
        "skipped_cap_exempt": [],
        "memory_pressure": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_aggregate_tick_results_sums_boards_and_keeps_worst_pressure():
    """B3: the tick summary sums spawned across boards, ORs
    skipped_locked, concatenates the guard/exempt buckets, and keeps the
    worst memory pressure; a None (quarantined) board contributes
    nothing."""
    from gateway.kanban_watchers import _aggregate_tick_results

    results = [
        (
            "main",
            _fake_tick_result(
                spawned=[("t1", "kai", "/w")],
                skipped_locked=True,
                respawn_guarded=[("t2", "recent_success")],
                skipped_cap_exempt=["t3"],
                memory_pressure="elevated",
            ),
        ),
        ("other", None),
        (
            "third",
            _fake_tick_result(
                respawn_guarded=[("t4", "blocker_auth")],
                memory_pressure="critical",
            ),
        ),
    ]
    agg = _aggregate_tick_results(results)
    assert agg["spawned_total"] == 1
    assert agg["skipped_locked"] is True
    assert agg["respawn_guarded"] == [
        ("t2", "recent_success"),
        ("t4", "blocker_auth"),
    ]
    assert agg["skipped_cap_exempt"] == ["t3"]
    assert agg["memory_pressure"] == "critical"


def test_tick_result_log_line_fires_only_on_pending_zero_spawn():
    """B3 (AC1): the log line fires only when work is pending and nothing
    spawned, and carries every named field."""
    from gateway.kanban_watchers import _tick_result_log_line

    agg = {
        "spawned_total": 0,
        "skipped_locked": True,
        "respawn_guarded": [("t2", "recent_success")],
        "skipped_cap_exempt": ["t3"],
        "memory_pressure": "elevated",
    }
    line = _tick_result_log_line(agg, ready_pending=True)
    assert line is not None
    for fragment in (
        "ready_pending=true",
        "spawned=0",
        "skipped_locked=True",
        "respawn_guarded=1",
        "respawn_guarded_ids=['t2']",
        "skipped_cap_exempt=1",
        "memory_pressure=elevated",
    ):
        assert fragment in line, f"{fragment!r} missing from {line!r}"
    # No line when something spawned, or when nothing is pending.
    assert (
        _tick_result_log_line({**agg, "spawned_total": 1}, ready_pending=True)
        is None
    )
    assert _tick_result_log_line(agg, ready_pending=False) is None


def test_spawn_budget_available():
    """B2 (§2.4): the spawn budget is positive exactly when the running
    total is below the effective cap; no configured cap means a spawn
    was possible."""
    from gateway.kanban_watchers import _spawn_budget_available

    assert _spawn_budget_available(24, 24) is False  # at cap: no budget
    assert _spawn_budget_available(24, 23) is True
    assert _spawn_budget_available(1, 0) is True
    assert _spawn_budget_available(1, 1) is False
    assert _spawn_budget_available(None, 500) is True  # no cap configured
