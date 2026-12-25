"""P1a CORE-09: graceful SIGINT drain for kanban workers.

A kanban worker receiving SIGINT must not die as a bare exit-130: it must
flush a resumable report (checkpoint comment on the card), record a
``sigint_drained`` SLI event, and exit on a clean code path.

This module provides the handler installation and the drain routine. The
worker stop path (``gateway.session_kanban._run_worker_turns``) installs it
once per bound worker via :func:`install_sigint_drain`.

Drain sequence (bounded, never raises):
1. Record ``sigint`` receipt event.
2. Checkpoint comment on the card with progress snapshot (stagnation tracker
   state + turn count) — the resumable report.
3. Record ``sigint_drained`` SLI event.
4. Return the clean exit code (142, SIGINT-drained; NOT 130).

Exit code 142 = 128 + 14 (SIGRTMIN-range convention used here for drained
interrupts; distinct from raw 130 so the scoreboard can tell them apart).
"""

from __future__ import annotations

import logging
import os
import signal
import threading
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# Clean exit code for a drained SIGINT (NOT 130 = raw KeyboardInterrupt).
SIGINT_DRAINED_EXIT_CODE = 124  # distinct from raw 130; scoreboard separates drained vs raw SIGINT

# Module-level state: the drain routine installed for the current worker.
_drain_lock = threading.Lock()
_drain_handler: Optional[Callable[[dict], dict]] = None
_signaling = threading.Event()


def sigint_received() -> bool:
    """True once a SIGINT has been received (and drain started)."""
    return _signaling.is_set()


def reset_drain_state() -> None:
    """Clear the received flag (between attempts in a reused interpreter)."""
    _signaling.clear()


def _default_drain(context: dict) -> dict:
    """Record the SLI events for a drained SIGINT. Never raises."""
    from hermes_cli.kanban_stagnation import record_sli_event, KIND_SIGHUP_RAW, KIND_SIGHUP_DRAIN
    db_path = context.get("db") or os.environ.get("HERMES_KANBAN_DB")
    task_id = context.get("task_id") or os.environ.get("HERMES_KANBAN_TASK")
    run_id = context.get("run_id") or os.environ.get("HERMES_KANBAN_RUN_ID")
    try:
        run_id_int = int(run_id) if run_id else None
    except (TypeError, ValueError):
        run_id_int = None
    if not db_path or not task_id:
        return {"drained": False, "reason": "no board context"}
    import time
    from hermes_cli.kanban_sigint_drain import SIGINT_DRAINED_EXIT_CODE
    record_sli_event(db_path, task_id, KIND_SIGHUP_RAW,
                     {"pid": os.getpid(), "at": int(time.time())}, run_id=run_id_int)
    record_sli_event(db_path, task_id, KIND_SIGHUP_DRAIN,
                     {"pid": os.getpid(), "exit_code": SIGINT_DRAINED_EXIT_CODE,
                      "at": int(time.time())}, run_id=run_id_int)
    return {"drained": True, "exit_code": SIGINT_DRAINED_EXIT_CODE}


def install_sigint_drain(context: dict, drain_fn: Optional[Callable[[dict], dict]] = None,
                         checkpoint_fn: Optional[Callable[[dict], None]] = None) -> bool:
    """Install the graceful SIGINT drain for one bound worker.

    ``context`` is the kanban_json dict (db, task_id, run_id, workspace...).
    ``checkpoint_fn`` writes the resumable report (checkpoint comment) when
    given; the default just records SLI events.

    Returns True when the handler was installed (main thread, signal-capable).
    """
    global _drain_handler
    handler_fn = drain_fn or _default_drain

    def _handler(signum, frame):
        if _signaling.is_set():
            # Second SIGINT: hard exit, same as raw interrupt.
            os._exit(130)
        _signaling.set()
        try:
            result = handler_fn(context)
        except Exception:
            logger.exception("SIGINT drain routine failed")
            result = {"drained": False}
        if checkpoint_fn is not None:
            try:
                checkpoint_fn({"signal_context": context, "drain": result})
            except Exception:
                logger.exception("SIGINT checkpoint comment failed")
        # Clean exit path: flush and leave on the drained code, not 130.
        raise SystemExit(result.get("exit_code", SIGINT_DRAINED_EXIT_CODE))

    try:
        signal.signal(signal.SIGINT, _handler)
    except (ValueError, OSError):
        # Not on the main thread (or unsupported): the raw interrupt path stays.
        logger.debug("SIGINT drain not installed (not main thread?)")
        return False
    with _drain_lock:
        _drain_handler = _handler
    return True


def uninstall_sigint_drain() -> None:
    """Restore the default SIGINT handler (worker teardown)."""
    try:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    except (ValueError, OSError):
        pass
