"""Regression tests for software-kb CLI ID preservation (#1293, #1866).

Verifies that:
- sw backlog (flat and grouped), sw epics, sw epic, sw adrs, and sw components tables
  preserve full IDs without slicing or truncation, even with COLUMNS=80.
- sw components JSON rows include "id" and "kb_name".
- sw components Rich table renders an ID column without cutting the id.
- With no standard stream a terminal and `COLUMNS` unset, a much longer id
  does not squeeze the other columns blank; an explicit `COLUMNS` still
  bounds the table exactly as before (#1866).
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest
from pyrite_software_kb import cli
from typer.testing import CliRunner

import pyrite.cli  # noqa: F401
from pyrite.cli.output import cli_console
from pyrite.config import KBConfig
from tests._world import build_world


def _make_sw_world(tmp_path: Path):
    kb_path = tmp_path / "sw-kb"
    return build_world(
        tmp_path,
        kbs=[KBConfig(name="sw-kb", path=kb_path, kb_type="software")],
        rest=False,
    )


def _invoke_sw(world, args: list[str], columns: int = 80):
    runner = CliRunner()
    env = {"COLUMNS": str(columns), "TERM": "xterm-256color"}
    with world.pointed():
        return runner.invoke(cli.sw_app, args, env=env)


def _rebuild_console_with_piped_stdout(monkeypatch):
    """Rebuild `cli.console` as `cli_console()` builds it when stdout is piped
    and `COLUMNS` is unset (even if stdin/stderr are terminals), independent of
    whatever this pytest session pinned before `cli.console` was first built at
    import (tests/conftest.py pins `COLUMNS=80` for the whole process).
    """

    class _FakeTTY:
        def isatty(self):
            return True

    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.setattr(sys, "stdin", _FakeTTY())
    monkeypatch.setattr(sys, "stderr", _FakeTTY())
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(cli, "console", cli_console())


@pytest.mark.parametrize(
    ("args", "entries", "expected_id"),
    [
        # sw backlog (flat table)
        (
            ["backlog", "-k", "sw-kb", "--format", "rich"],
            [
                """---
id: login-endpoint-auth-service-30
type: backlog_item
title: Login endpoint implementation
status: accepted
priority: high
kind: feature
---
Body
"""
            ],
            "login-endpoint-auth-service-30",
        ),
        # sw backlog (grouped by epic)
        (
            ["backlog", "-k", "sw-kb", "--group-by", "epic", "--format", "rich"],
            [
                """---
id: epic-for-user-authentication-30
type: backlog_item
title: User Auth Epic
kind: epic
status: in_progress
priority: high
---
Auth Epic
""",
                """---
id: order-processing-queue-item-30
type: backlog_item
title: Order processing queue
kind: feature
status: planned
priority: medium
links:
  - target: epic-for-user-authentication-30
    relation: subtask_of
---
Order queue
""",
            ],
            "order-processing-queue-item-30",
        ),
        # sw epics
        (
            ["epics", "-k", "sw-kb", "--format", "rich"],
            [
                """---
id: epic-notification-pipeline-030
type: backlog_item
title: Notification Pipeline Epic
kind: epic
status: in_progress
priority: high
---
Pipeline Epic
"""
            ],
            "epic-notification-pipeline-030",
        ),
        # sw epic (detail view)
        (
            ["epic", "epic-database-migration-pipeline", "-k", "sw-kb", "--format", "rich"],
            [
                """---
id: epic-database-migration-pipeline
type: backlog_item
title: Database Migration
kind: epic
status: in_progress
priority: high
---
Migration Epic
""",
                """---
id: subtask-schema-migration-v2-30
type: backlog_item
title: Run schema migration script
kind: feature
status: in_progress
priority: high
links:
  - target: epic-database-migration-pipeline
    relation: subtask_of
---
Migration Script
""",
            ],
            "subtask-schema-migration-v2-30",
        ),
        # sw adrs
        (
            ["adrs", "-k", "sw-kb", "--format", "rich"],
            [
                """---
id: adr-distributed-event-bus-v2-30
type: adr
title: Adopt Event Bus
status: accepted
adr_number: 1
---
ADR body
"""
            ],
            "adr-distributed-event-bus-v2-30",
        ),
        # sw components (rich table)
        (
            ["components", "-k", "sw-kb", "--format", "rich"],
            [
                """---
id: api-gateway-service-component-30
type: component
title: Api gateway
kind: service
path: services/gateway
owner: platform
---
Gateway component
"""
            ],
            "api-gateway-service-component-30",
        ),
    ],
)
def test_sw_rich_preserves_30_char_id_at_80_columns(
    tmp_path: Path, args: list[str], entries: list[str], expected_id: str
):
    assert len(expected_id) >= 30
    world = _make_sw_world(tmp_path)
    try:
        for entry in entries:
            world.add_entry("sw-kb", entry)
        result = _invoke_sw(world, args, columns=80)
        assert result.exit_code == 0, result.output
        assert expected_id in result.output
        lines_with_id = [line for line in result.output.splitlines() if expected_id in line]
        assert len(lines_with_id) == 1
    finally:
        world.close()


def test_sw_backlog_rich_off_terminal_keeps_all_columns_for_long_id(tmp_path: Path, monkeypatch):
    """A long id must not squeeze the other columns to blank cells when no
    standard stream is a terminal and `COLUMNS` is unset: the table must
    render unbounded rather than at Rich's 80-column fallback (#1866)."""
    long_id = "signer-should-reject-tokens-signed-with-a-rotated-key-after-the-grace-period"
    assert len(long_id) > 70
    _rebuild_console_with_piped_stdout(monkeypatch)
    world = _make_sw_world(tmp_path)
    try:
        world.add_entry(
            "sw-kb",
            f"""---
id: {long_id}
type: backlog_item
title: Reject rotated signer tokens
status: accepted
priority: high
kind: bug
---
Body
""",
        )
        result = _invoke_sw(world, ["backlog", "-k", "sw-kb", "--format", "rich"])
        assert result.exit_code == 0, result.output
        assert long_id in result.output, "long id truncated off-terminal (#1866): " + result.output
        assert "Reject rotated signer tokens" in result.output, (
            "Title column dropped off-terminal: " + result.output
        )
    finally:
        world.close()


@pytest.mark.parametrize(
    ("args", "entry", "long_id", "expected_title"),
    [
        # sw backlog (grouped by epic)
        (
            ["backlog", "-k", "sw-kb", "--group-by", "epic", "--format", "rich"],
            """---
id: {id}
type: backlog_item
title: Reject rotated signer tokens
status: accepted
priority: high
kind: bug
links:
  - target: epic-for-grouped-view-long-id
    relation: subtask_of
---
Body
""",
            "signer-should-reject-tokens-signed-with-a-rotated-key-after-the-grace-period",
            "Reject rotated signer tokens",
        ),
        # sw epics
        (
            ["epics", "-k", "sw-kb", "--format", "rich"],
            """---
id: {id}
type: backlog_item
title: Notification pipeline overhaul
kind: epic
status: in_progress
priority: high
---
Body
""",
            "epic-notification-pipeline-signed-tokens-must-expire-after-key-rotation-grace",
            "Notification pipeline overhaul",
        ),
        # sw adrs
        (
            ["adrs", "-k", "sw-kb", "--format", "rich"],
            """---
id: {id}
type: adr
title: Adopt distributed event bus
status: accepted
adr_number: 1
---
Body
""",
            "adr-signer-should-reject-tokens-signed-with-a-rotated-key-after-the-grace-pd",
            "Adopt distributed event bus",
        ),
        # sw components
        (
            ["components", "-k", "sw-kb", "--format", "rich"],
            """---
id: {id}
type: component
title: Api gateway service
kind: service
path: services/gateway
owner: platform
---
Body
""",
            "component-signer-should-reject-tokens-signed-with-a-rotated-key-after-grace",
            "Api gateway service",
        ),
    ],
)
def test_sw_rich_off_terminal_keeps_all_columns_for_a_long_id(
    tmp_path: Path, args: list[str], entry: str, long_id: str, expected_title: str, monkeypatch
):
    """A long id must not squeeze the other columns to blank cells when no
    standard stream is a terminal and `COLUMNS` is unset: the table must
    render unbounded rather than at Rich's 80-column fallback (#1866)."""
    assert len(long_id) > 70
    _rebuild_console_with_piped_stdout(monkeypatch)
    world = _make_sw_world(tmp_path)
    try:
        if "epic-for-grouped-view-long-id" in entry:
            world.add_entry(
                "sw-kb",
                """---
id: epic-for-grouped-view-long-id
type: backlog_item
title: Grouped view epic
kind: epic
status: in_progress
priority: high
---
Body
""",
            )
        world.add_entry("sw-kb", entry.format(id=long_id))
        result = _invoke_sw(world, args)
        assert result.exit_code == 0, result.output
        assert long_id in result.output, "long id truncated off-terminal (#1866): " + result.output
        assert expected_title in result.output, (
            "Title column dropped off-terminal: " + result.output
        )
    finally:
        world.close()


@pytest.mark.control(reason="explicit COLUMNS=40 bounds the table before and after #1866")
def test_sw_backlog_rich_still_bounded_by_an_explicit_columns(tmp_path: Path, monkeypatch):
    """`COLUMNS`, when set, is not discarded off a terminal: a value too
    narrow for the id still folds the id's own cell onto further lines
    (`no_wrap=True, overflow="fold"`), same as it would with no fix at all --
    this is the terminal-sizing behaviour the fix must leave unchanged (#1866).
    """
    long_id = "signer-should-reject-tokens-signed-with-a-rotated-key-after-the-grace-period"
    assert len(long_id) > 70
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    monkeypatch.setenv("COLUMNS", "40")
    monkeypatch.setattr(cli, "console", cli_console())
    assert cli.console.width == 40

    world = _make_sw_world(tmp_path)
    try:
        world.add_entry(
            "sw-kb",
            f"""---
id: {long_id}
type: backlog_item
title: Reject rotated signer tokens
status: accepted
priority: high
kind: bug
---
Body
""",
        )
        result = _invoke_sw(world, ["backlog", "-k", "sw-kb", "--format", "rich"])
        assert result.exit_code == 0, result.output
        # Too narrow for the id on one line: it folds across several instead
        # of appearing whole, same as Rich would with no fix at all.
        assert long_id not in result.output, (
            "an explicit COLUMNS=40 was overridden off a terminal (#1866): " + result.output
        )
    finally:
        world.close()


def test_sw_components_json_has_id_and_kb_name(tmp_path: Path):
    comp_id = "api-gateway-service-component-30"
    world = _make_sw_world(tmp_path)
    try:
        world.add_entry(
            "sw-kb",
            f"""---
id: {comp_id}
type: component
title: Api gateway
kind: service
path: services/gateway
owner: platform
---
Gateway component
""",
        )
        result = _invoke_sw(world, ["components", "-k", "sw-kb", "--format", "json"])
        assert result.exit_code == 0, result.output
        rows = json.loads(result.output)
        assert len(rows) == 1
        row = rows[0]
        assert row["id"] == comp_id
        assert row["kb_name"] == "sw-kb"
        assert row["title"] == "Api gateway"
        assert row["kind"] == "service"
        assert row["path"] == "services/gateway"
        assert row["owner"] == "platform"
    finally:
        world.close()


def test_sw_components_rich_has_id_column(tmp_path: Path):
    comp_id = "api-gateway-service-component-30"
    world = _make_sw_world(tmp_path)
    try:
        world.add_entry(
            "sw-kb",
            f"""---
id: {comp_id}
type: component
title: Api gateway
kind: service
path: services/gateway
owner: platform
---
Gateway component
""",
        )
        result = _invoke_sw(world, ["components", "-k", "sw-kb", "--format", "rich"], columns=80)
        assert result.exit_code == 0, result.output
        assert "ID" in result.output
    finally:
        world.close()


def test_sw_empty_listings(tmp_path: Path):
    world = _make_sw_world(tmp_path)
    try:
        res_backlog = _invoke_sw(world, ["backlog", "-k", "sw-kb", "--format", "rich"])
        assert res_backlog.exit_code == 0
        assert "No backlog items found." in res_backlog.output

        res_epics = _invoke_sw(world, ["epics", "-k", "sw-kb", "--format", "rich"])
        assert res_epics.exit_code == 0
        assert "No epics found." in res_epics.output

        res_comps = _invoke_sw(world, ["components", "-k", "sw-kb", "--format", "rich"])
        assert res_comps.exit_code == 0
        assert "No components found." in res_comps.output

        res_comp_json = _invoke_sw(world, ["components", "-k", "sw-kb", "--format", "json"])
        assert res_comp_json.exit_code == 0
        assert json.loads(res_comp_json.output) == []
    finally:
        world.close()


def test_sw_board_outputs_lane_statuses(tmp_path: Path):
    world = _make_sw_world(tmp_path)
    try:
        (world.kb_path("sw-kb") / "board.yaml").write_text(
            "lanes:\n"
            "  - name: Review\n"
            "    statuses: [accepted, review]\n"
            "  - name: Complete\n"
            "    statuses: [done]\n"
            "wip_policy: warn\n",
            encoding="utf-8",
        )

        json_result = _invoke_sw(world, ["board", "-k", "sw-kb", "--format", "json"])
        assert json_result.exit_code == 0, json_result.output
        assert json.loads(json_result.output)["lanes"] == [
            {"name": "Review", "statuses": ["accepted", "review"], "count": 0},
            {"name": "Complete", "statuses": ["done"], "count": 0},
        ]

        rich_result = _invoke_sw(
            world, ["board", "-k", "sw-kb", "--format", "rich"], columns=120
        )
        assert rich_result.exit_code == 0, rich_result.output
        assert "Review (accepted, review)" in rich_result.output
        assert "Complete (done)" in rich_result.output
    finally:
        world.close()
