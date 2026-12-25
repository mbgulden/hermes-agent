"""P1a CORE-09: stagnation detection + worker-stability SLI counters.

Two pieces, both feeding the Monday kpi-scoreboard-weekly fleet rows:

1. :class:`StagnationTracker` — watches a kanban worker run's tool-call stream and
   detects stagnation: no file deliverable written and no kanban lifecycle
   mutation for ``window`` consecutive tool calls. On trip it emits one
   ``stagnation_detected`` event and the caller stops the run early with a
   resumable report instead of burning the full iteration budget into a
   ``timed_out`` classification.

2. ``worker_sli_counts`` — the SLI read path the scoreboard queries: stagnation
   trips, graceful SIGINT drains, plain SIGINT (exit-130) exits, per class.
   Counts come only from ``task_events`` kinds this module owns; Muse reaper
   kills stay a separate class (``reaped``) and are never counted here.

Progress definition (deliverable/checkpoint progress):
- a successful file write / patch / deliverable file creation tool call
- a kanban lifecycle mutation (comment/complete/block/request_review/heartbeat
  — anything that moves the card)
- anything else (reads, searches) does NOT count: a run may read forever and
  still be stagnant.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# Default stagnation window: consecutive tool calls without progress.
DEFAULT_STAGNATION_WINDOW = 30
# Tool-name fragments that count as file deliverable progress.
FILE_WRITE_MARKERS = (
    "write_file", "writefile", "patch", "create_file", "edit_file",
    "str_replace", "file_edit", "apply_patch", "notebookedit",
)
# Kanban lifecycle mutation tools (anything that advances the card's durable state).
KANBAN_MUTATION_TOOLS = (
    "kanban_complete", "kanban_block", "kanban_comment", "kanban_request_review",
    "kanban_request_changes", "kanban_heartbeat", "kanban_attach",
)
# Event kinds owned by this SLI module (task_events.kind).
KIND_STAGNATION_TRIP = "stagnation_detected"
KIND_SIGHUP_DRAIN = "sigint_drained"
KIND_SIGHUP_RAW = "sigint"  # raw signal receipt (drain may follow)


def is_progress_tool(name: str) -> bool:
    """True when a tool call is deliverable/checkpoint progress, not idle reading."""
    if not name:
        return False
    lowered = name.lower()
    if any(marker in lowered for marker in FILE_WRITE_MARKERS):
        return True
    if any(marker in lowered for marker in KANBAN_MUTATION_TOOLS):
        return True
    return False


class StagnationTracker:
    """Per-run stagnation detector over the worker's tool-call stream.

    ``on_trip`` is called once when stagnation is detected, with the trip
    payload dict (turn count, window, last tool names). It must not raise.
    The tracker never stops the run itself — the stop path decides.
    """

    def __init__(
        self,
        window: int = DEFAULT_STAGNATION_WINDOW,
        on_trip: Optional[Callable[[dict], None]] = None,
    ) -> None:
        self.window = int(window)
        self._no_progress = 0
        self._calls = 0
        self._trip_fired = False
        self._on_trip = on_trip
        self._last_tools: list[str] = []

    @property
    def tripped(self) -> bool:
        return self._trip_fired

    def record(self, tool_name: str) -> None:
        """Record one tool call; fires ``on_trip`` at most once, on first trip."""
        self._calls += 1
        self._last_tools.append(tool_name or "")
        if len(self._last_tools) > 8:
            self._last_tools = self._last_tools[-8:]
        if is_progress_tool(tool_name):
            self._no_progress = 0
            return
        self._no_progress += 1
        if (not self._trip_fired and self._no_progress >= self.window
                and self._on_trip is not None):
            self._trip_fired = True
            payload = {
                "tool_calls": self._calls,
                "no_progress_streak": self._no_progress,
                "window": self.window,
                "last_tools": self._last_tools[-5:],
            }
            try:
                self._on_trip(payload)
            except Exception:
                logger.exception("stagnation on_trip callback failed")

    def snapshot(self) -> dict:
        return {
            "tool_calls": self._calls,
            "no_progress_streak": self._no_progress,
            "window": self.window,
            "tripped": self._trip_fired,
        }


def record_sli_event(db_path: str, task_id: str, kind: str, payload: dict, *,
                     run_id: Optional[int] = None) -> None:
    """Append one SLI-class event to the board DB. Never raises.

    Writes with plain sqlite3 (INSERT only) so the drain path has no heavy
    module-chain dependency — a signal handler must not import half the CLI.
    """
    import json as _json
    import sqlite3 as _sqlite3
    import time as _time
    try:
        conn = _sqlite3.connect(db_path, timeout=5)
        try:
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (task_id, run_id, kind, _json.dumps(payload, default=str),
                 int(_time.time())),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.exception("SLI event write failed (kind=%s task=%s)", kind, task_id)


def worker_sli_counts(db_path: str, *, since_epoch: Optional[int] = None) -> dict:
    """SLI counters for the scoreboard read path.

    Returns stagnation trips, SIGINT drains, raw SIGINT receipts, and the
    separately-tracked Muse reaper kills (``reaped`` — never mixed in).
    """
    import sqlite3
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        where = ""
        params: tuple = ()
        if since_epoch is not None:
            where = "WHERE created_at >= ?"
            params = (int(since_epoch),)
        out: dict[str, int] = {}
        for kind in (KIND_STAGNATION_TRIP, KIND_SIGHUP_DRAIN, KIND_SIGHUP_RAW,
                     "reaped", "timed_out"):
            row = conn.execute(
                f"SELECT COUNT(*) FROM task_events WHERE kind=? {where}",
                (kind, *params),
            ).fetchone()
            out[kind] = int(row[0])
        return out
    finally:
        conn.close()
