#!/usr/bin/env python3
"""End-to-end SIGINT drain proof: spawn a worker-like process that installs the
drain handler, send it SIGINT mid-run, verify it exits on the drained code (124,
NOT 130) with the sigint + sigint_drained events flushed to the board DB.

This is the known-bad SIGINT fixture: raw interrupt = exit 130 + no drain events.
"""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FORK = "/home/ubuntu/work/hermes-agent-fork"
sys.path.insert(0, FORK)

CHILD = '''
import os, signal, sys, time
sys.path.insert(0, "%(FORK)s")
from hermes_cli.kanban_sigint_drain import install_sigint_drain, SIGINT_DRAINED_EXIT_CODE
from hermes_cli.kanban_stagnation import record_sli_event, KIND_SIGHUP_RAW

# The child pretends to be a worker: install the drain, record the receipt,
# then "work" until interrupted.
installed = install_sigint_drain(
    {"db": "%(DB)s", "task_id": "t_sige2e", "run_id": 99},
)
print(f"INSTALLED={installed}", flush=True)

# Simulate mid-run work: touch the stagnation tracker so we know the run
# is alive, then idle until the parent SIGINTs us.
import hermes_cli.kanban_stagnation as ks
t = ks.StagnationTracker(window=5, on_trip=lambda p: None)
for i in range(3):
    t.record(f"read_file_{i}")
print("WORKING", flush=True)

# Idle; the parent will SIGINT us here.
time.sleep(30)
print("UNEXPECTED: process was not interrupted", flush=True)
sys.exit(99)
'''


def main():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "kanban.db"
        # Create a minimal task_events table the drain can write to.
        conn = sqlite3.connect(db)
        conn.execute("""
            CREATE TABLE task_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                run_id INTEGER,
                kind TEXT NOT NULL,
                payload TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL
            )
        """)
        conn.commit()
        conn.close()

        # Spawn the child.
        child_code = CHILD % {"FORK": FORK, "DB": str(db)}
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        # Wait for the child to report installed + working.
        deadline = time.time() + 20
        lines = []
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            lines.append(line.strip())
            if "WORKING" in line:
                break
        print("CHILD OUTPUT:", lines)
        assert any("INSTALLED=True" in l for l in lines), \
            f"drain handler not installed: {lines}"
        assert any("WORKING" in l for l in lines), f"child not working: {lines}"

        # Send SIGINT mid-run.
        proc.send_signal(signal.SIGINT)
        rc = proc.wait(timeout=15)
        print(f"EXIT CODE: {rc}")
        print("STDERR:", proc.stderr.read()[:500])

        # Assertions: drained exit code, NOT 130.
        assert rc != 130, f"FAIL: child exited on raw 130, drain did not work"
        from hermes_cli.kanban_sigint_drain import SIGINT_DRAINED_EXIT_CODE
        assert rc == SIGINT_DRAINED_EXIT_CODE, \
            f"FAIL: exit {rc} != drained code {SIGINT_DRAINED_EXIT_CODE}"

        # Verify the SLI events were flushed.
        conn = sqlite3.connect(db)
        kinds = [r[0] for r in conn.execute(
            "SELECT kind FROM task_events WHERE task_id='t_sige2e' ORDER BY id")]
        conn.close()
        print("EVENTS FLUSHED:", kinds)
        assert "sigint" in kinds, f"FAIL: no sigint receipt event: {kinds}"
        assert "sigint_drained" in kinds, f"FAIL: no sigint_drained event: {kinds}"

        print("\n✅ E2E SIGINT DRAIN PROOF PASS")
        print(f"   raw interrupt would be exit 130; drained exit = {rc}")
        print(f"   events flushed: {kinds}")
        return 0


if __name__ == "__main__":
    sys.exit(main())