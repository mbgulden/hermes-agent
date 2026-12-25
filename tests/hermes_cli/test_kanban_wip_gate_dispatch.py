"""Batch WIP gate wiring: dispatch_once (the consumer) must pause over-cap
worktree tasks BEFORE claiming (no claimed-task leak), pass under-cap tasks,
derive the repo root correctly, and fail closed on gate errors.

The gate script here is a fixture double (records argv, rc by marker file);
the live proof against the real wip_gate.py runs through the same
dispatch_once entry point in the P5 finish3 report.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import pytest


@pytest.fixture()
def env(monkeypatch, tmp_path):
    home = tempfile.mkdtemp(prefix="kanban_wip_gate_test_")
    for prof in ("alpha", "default"):
        os.makedirs(os.path.join(home, "profiles", prof), exist_ok=True)
        Path(home, "profiles", prof, "config.yaml").write_text("{}\n")
    monkeypatch.setenv("HERMES_HOME", home)
    monkeypatch.delenv("HERMES_WIP_GATE_DISABLED", raising=False)
    # Fixture gate: rc=1 when <repo>/OVER_CAP exists, else rc=0; logs argv.
    gate = tmp_path / "gate.py"
    gate.write_text(
        "import sys, pathlib\n"
        "repo = sys.argv[sys.argv.index('--repo-path') + 1]\n"
        "pathlib.Path(repo, 'gate_argv.txt').write_text(repo)\n"
        "over = pathlib.Path(repo, 'OVER_CAP').exists()\n"
        "print('STOCKING PAUSED: WIP cap exceeded' if over else 'STOCKING ALLOWED', file=sys.stderr)\n"
        "sys.exit(1 if over else 0)\n"
    )
    monkeypatch.setenv("HERMES_WIP_GATE_SCRIPT", str(gate))
    from hermes_cli import kanban_db
    return kanban_db, tmp_path


def _repo(tmp_path, name, over=False):
    repo = tmp_path / name
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for a in (["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(repo), *a], check=True)
    (repo / "README.md").write_text("x\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
    if over:
        (repo / "OVER_CAP").write_text("x")
    return repo


def _dispatch(kb, workspace_path):
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd
    spawned = []
    with kbc.connect_closing() as conn:
        kb.create_board(slug="default", name="Test")
        tid = kb.create_task(conn, title="t", assignee="alpha",
                             workspace_kind="worktree",
                             workspace_path=str(workspace_path))
    with kbc.connect_closing() as conn:
        res = kbd.dispatch_once(
            conn, spawn_fn=lambda task, ws: spawned.append(task.id) or 4242)
        row = conn.execute(
            "SELECT status, claim_lock FROM tasks WHERE id = ?", (tid,)).fetchone()
    return tid, res, spawned, row


def test_over_cap_pauses_pre_claim_no_leak(env):
    kb, tmp_path = env
    repo = _repo(tmp_path, "over", over=True)
    # workspace_path = <repo>/.worktrees/<id> (not yet materialized):
    # gate must be called with the repo root, not the workspace parent.
    tid, res, spawned, row = _dispatch(kb, repo / ".worktrees" / "t_x")
    assert spawned == [] and res.spawned == []
    assert [t for t, _ in res.skipped_wip_gate] == [tid]
    assert "over_cap" in res.skipped_wip_gate[0][1]
    assert row["status"] == "ready" and row["claim_lock"] is None
    assert (repo / "gate_argv.txt").read_text() == str(repo)


def test_under_cap_passes_and_spawns(env):
    kb, tmp_path = env
    repo = _repo(tmp_path, "under")
    tid, res, spawned, row = _dispatch(kb, repo)  # repo-root workspace_path
    assert spawned == [tid]
    assert res.skipped_wip_gate == []
    assert (repo / "gate_argv.txt").read_text() == str(repo)


def test_gate_error_fails_closed(env, monkeypatch):
    kb, tmp_path = env
    monkeypatch.setenv("HERMES_WIP_GATE_SCRIPT", str(tmp_path / "missing.py"))
    repo = _repo(tmp_path, "errcase")
    tid, res, spawned, row = _dispatch(kb, repo)
    assert spawned == [] and res.spawned == []
    assert "wip_gate_error" in res.skipped_wip_gate[0][1]
    assert row["status"] == "ready" and row["claim_lock"] is None
