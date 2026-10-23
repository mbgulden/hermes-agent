"""Tests for creation-side planned-scope counts on kanban tasks.

``hermes_cli.kanban_db.create_task`` derives two counts from the task
body at creation time and stores them on the ``tasks`` row:

- ``acceptance_criteria_count`` — number of list items in the body's
  acceptance-criteria section; NULL when the body has no such section
  (the author didn't scope it).
- ``planned_files_count`` — number of distinct file paths named in the
  body; 0 when the body names none.

Explicit ``create_task`` kwargs win over the parse.  Parsing is
fail-soft: it never raises and never blocks creation.  The columns are
added by the additive migration in ``_migrate_add_optional_columns``;
existing rows keep NULL.
"""

from __future__ import annotations

import re
import sqlite3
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


BODY_WITH_COUNTS = """\
Write the weekly summary and file the outputs.

Deliverable: the report at `/home/ubuntu/work/example/REPORT.md`.
Also update /home/ubuntu/work/example/NOTES.md and the settings in
~/work/example/config.yaml before wrapping up.

ACCEPTANCE CRITERIA:
- report file written with all sections filled
- notes file updated with the new figures
- config points at the new report path
- summary posted to the task as a comment
"""

BODY_NO_ACCEPTANCE = """\
Just fix the thing in /home/ubuntu/work/example/fix.py and check
`scripts/run.sh` afterwards.
"""


def _counts(conn, task_id: str):
    row = conn.execute(
        "SELECT acceptance_criteria_count, planned_files_count FROM tasks WHERE id = ?",
        (task_id,),
    ).fetchone()
    assert row is not None
    return row["acceptance_criteria_count"], row["planned_files_count"]


def test_create_task_parses_acceptance_and_paths(kanban_home):
    """(a) Acceptance section of 4 bullets + 3 distinct paths -> (4, 3)."""
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="counts", body=BODY_WITH_COUNTS)
        assert _counts(conn, tid) == (4, 3)
        task = kb.get_task(conn, tid)
        assert task.acceptance_criteria_count == 4
        assert task.planned_files_count == 3


def test_create_task_no_acceptance_section_criteria_null(kanban_home):
    """(b) No acceptance section -> criteria NULL; named paths still count."""
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="no-ac", body=BODY_NO_ACCEPTANCE)
        criteria, planned = _counts(conn, tid)
        assert criteria is None
        assert planned == 2


def test_create_task_kwargs_override_parse(kanban_home):
    """(c) Explicit kwargs win over the body parse."""
    with kb.connect() as conn:
        tid = kb.create_task(
            conn,
            title="override",
            body=BODY_WITH_COUNTS,
            acceptance_criteria_count=9,
            planned_files_count=7,
        )
        assert _counts(conn, tid) == (9, 7)


def test_create_task_empty_and_malformed_bodies_fail_soft(kanban_home):
    """(d) Empty/None/malformed bodies still create; counts per the rules."""
    with kb.connect() as conn:
        tid = kb.create_task(conn, title="none-body", body=None)
        assert _counts(conn, tid) == (None, 0)

        tid = kb.create_task(conn, title="empty-body", body="")
        assert _counts(conn, tid) == (None, 0)

        # Section present but no list items -> 0, not NULL.
        tid = kb.create_task(conn, title="bare-section", body="Acceptance criteria:")
        assert _counts(conn, tid) == (0, 0)

        # Non-string body must not raise either.
        tid = kb.create_task(conn, title="weird-body", body=12345)
        assert _counts(conn, tid) == (None, 0)


def test_migration_adds_count_columns_idempotently(tmp_path, monkeypatch):
    """(e) A legacy DB gains both columns on init; existing rows keep NULL;
    running init again is a no-op."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    db_path = kb.kanban_db_path(board="counts-legacy")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))

    # Build a "legacy" DB: the current schema minus the two count
    # columns (the filter is a no-op on code that predates them), plus
    # one old task row. Filtering the DDL text sidesteps ALTER TABLE
    # ... DROP COLUMN, which SQLite rejects on this table ("incomplete
    # input" while reparsing dependent objects).
    legacy_schema = "\n".join(
        line
        for line in kb.SCHEMA_SQL.splitlines()
        if "acceptance_criteria_count" not in line and "planned_files_count" not in line
    )
    # Removing the column lines leaves a dangling comma before the
    # tasks table's closing paren (only comment lines intervene).
    legacy_schema = re.sub(r",(\s*(?:--[^\n]*\n\s*)*)\)", r"\1)", legacy_schema)
    raw = sqlite3.connect(str(db_path))
    raw.executescript(legacy_schema)
    raw.execute(
        "INSERT INTO tasks (id, title, status, created_at) "
        "VALUES ('legacy-1', 'Old task', 'done', 1000)"
    )
    raw.commit()
    raw.close()

    for _ in range(2):  # init twice — the second pass must change nothing
        kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
        with kb.connect(db_path) as conn:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
            assert "acceptance_criteria_count" in cols
            assert "planned_files_count" in cols
            row = conn.execute(
                "SELECT acceptance_criteria_count, planned_files_count "
                "FROM tasks WHERE id = 'legacy-1'"
            ).fetchone()
            assert row["acceptance_criteria_count"] is None
            assert row["planned_files_count"] is None
