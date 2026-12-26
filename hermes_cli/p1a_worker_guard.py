#!/usr/bin/env python3
"""P1a worker-stability guards (t_019ca6ce / t_4b5cb7d9 / t_7cce481c).

Library the hermes worker/dispatcher spawn+stop path imports. Wired
into: dispatcher pre-claim spawn gate (kanban_db_dispatch), goal-loop
stagnation breaker (gateway/session_kanban + hermes_cli/goals), okf
single-flight (tools/mcp/connection). Fix t_e76855d3: the cap counts
only heartbeat-bound managed fleet workers (never muse, never
claimed-but-unspawned rows), a refused spawn releases the claim,
stagnation progress is a measured signal and a trip stops the loop,
and concurrent okf clients degrade gracefully instead of raising.
"""
import fcntl, json, os, signal, sys
from pathlib import Path

# --- host-io: concurrency cap + okf single instance (t_4b5cb7d9) ---
# Assignees that are NOT managed fleet workers and never consume the
# spawn cap: muse runs outside the dispatcher spawn path.
NON_MANAGED_ASSIGNEES = frozenset({"muse"})

def is_managed_assignee(assignee):
    """True when *assignee* is a managed fleet profile subject to the cap."""
    return bool(assignee) and str(assignee).strip().lower() not in NON_MANAGED_ASSIGNEES

def spawn_decision(running_managed_workers, cap=6):
    if running_managed_workers >= cap:
        return False, f"queue: {running_managed_workers} managed_workers >= cap {cap}"
    return True, f"spawn: {running_managed_workers} < cap {cap}"

class SingleInstance:
    """flock guard: second okf-mcp spawn is rejected, never duplicated."""
    def __init__(self, lock_path):
        self.lock_path = Path(lock_path); self._fh = None
    def acquire(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.lock_path, "w")
        try:
            fcntl.flock(self._fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            self._fh.close(); self._fh = None
            return False
    def release(self):
        if self._fh:
            fcntl.flock(self._fh, fcntl.LOCK_UN); self._fh.close(); self._fh = None

def acquire_single_flight(lock_path):
    """Try to become the single-flight holder for *lock_path*.

    Returns the held :class:`SingleInstance`, or ``None`` when another
    client already holds it. NEVER raises for contention: concurrent
    clients degrade gracefully (the caller proceeds with its own
    server) instead of failing the worker (t_e76855d3).
    """
    lock = SingleInstance(lock_path)
    try:
        return lock if lock.acquire() else None
    except OSError:
        return None

# --- stagnation breaker + SIGINT drain (t_019ca6ce) ---
class StagnationBreaker:
    """Per-run no-progress breaker fed a MEASURED progress signal.

    ``note(progress)`` once per settled turn: progress must come from
    a real signal (board mutation / judge verdict), never an
    unconditional True — that was the t_1c3aefab defect that made the
    breaker unable to trip. Returns ``(tripped, why)``; once tripped
    it stays tripped and the caller must stop continuing.
    """
    def __init__(self, no_progress_limit=25, hard_cap=90):
        self.no_progress_limit = int(no_progress_limit)
        self.hard_cap = int(hard_cap)
        self.turn = 0
        self.last_progress_turn = 0
        self.tripped = False
        self.why = ""
    def note(self, progress):
        self.turn += 1
        if progress:
            self.last_progress_turn = self.turn
        tripped, why = stagnation_tripped(
            self.turn, self.last_progress_turn,
            no_progress_limit=self.no_progress_limit, hard_cap=self.hard_cap)
        if tripped:
            self.tripped = True
            self.why = why
        return self.tripped, why

def stagnation_tripped(turn, last_progress_turn, no_progress_limit=25, hard_cap=90):
    """Trip before the 90/90 wall: no deliverable/checkpoint progress."""
    if turn >= hard_cap:
        return True, f"hard turn cap {hard_cap} reached"
    if turn - last_progress_turn >= no_progress_limit:
        return True, f"no progress for {turn - last_progress_turn} turns (limit {no_progress_limit})"
    return False, "progressing"

def install_sigint_drain(report_path, flush_fn=None):
    """SIGINT flushes a resumable report and exits 0-path, not exit-130."""
    def handler(signum, frame):
        p = Path(report_path); p.parent.mkdir(parents=True, exist_ok=True)
        note = "\n\nSIGINT drain: report flushed, resumable checkpoint.\n"
        if flush_fn:
            flush_fn()
        with open(p, "a") as fh:
            fh.write(note)
        raise SystemExit(0)
    signal.signal(signal.SIGINT, handler)
    return handler

# --- telemetry SLI classifier (t_7cce481c) ---
def classify_run(outcome="", error="", summary="", exit_code=None, turns=None):
    """One class per run; Muse reaper never counts as local crash."""
    text = f"{outcome} {error} {summary}".lower()
    if "reaper" in text or "muse" in text and "kill" in text:
        return "muse_reaper"
    if exit_code == 130 or "exit-130" in text or "sigint" in text:
        return "sigint_exit130"
    if outcome == "timed_out" and turns is not None and turns >= 90:
        return "timeout_90_90"
    if outcome == "timed_out":
        return "timeout_cap"
    if any(s in text for s in ("upstream", "502", "503", "connection reset", "provider error")):
        return "upstream_error"
    if outcome == "crashed":
        return "local_crash"
    if outcome == "completed":
        return "completed"
    return outcome or "unknown"

def sli_counts(runs):
    counts = {}
    for r in runs:
        c = classify_run(**r)
        counts[c] = counts.get(c, 0) + 1
    counts["_total"] = len(runs)
    assert sum(v for k, v in counts.items() if k != "_total") == len(runs)
    return counts

if __name__ == "__main__":
    print(json.dumps({"spawn": spawn_decision(int(sys.argv[1]) if len(sys.argv) > 1 else 0)}))
