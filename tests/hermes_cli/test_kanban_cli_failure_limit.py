"""CLI dispatch/daemon failure_limit resolution (item-6 fix #1).

Explicit --failure-limit > kanban.failure_limit config > packaged
default, mirroring the gateway dispatcher.
"""
import argparse

from hermes_cli.kanban_ops import _resolve_cli_failure_limit
from hermes_cli import kanban_db_dispatch as kbd


def _args(v):
    return argparse.Namespace(failure_limit=v)


def test_explicit_wins_over_config():
    assert _resolve_cli_failure_limit(_args(3), {"failure_limit": 1}) == 3


def test_config_wins_over_default():
    assert _resolve_cli_failure_limit(_args(None), {"failure_limit": 1}) == 1


def test_default_when_unset():
    assert _resolve_cli_failure_limit(_args(None), {}) == kbd.DEFAULT_FAILURE_LIMIT
    assert _resolve_cli_failure_limit(_args(None), {"failure_limit": 0}) == kbd.DEFAULT_FAILURE_LIMIT
    assert _resolve_cli_failure_limit(_args(None), {"failure_limit": "x"}) == kbd.DEFAULT_FAILURE_LIMIT
