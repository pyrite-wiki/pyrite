"""Timeline callers see dated entries with their type and effective status (#1505)."""

import json

import pytest
import yaml

from pyrite.cli import app as pyrite_app
from pyrite.config import KBConfig
from pyrite.read_cli import app as read_app
from tests._world import build_world

KB_NAME = "timeline-kb"
EXPECTED_ROWS = {
    "alleged-event": ("2026-10-02", "event", "alleged"),
    "confirmed-event": ("2026-10-03", "event", "confirmed"),
    "parent-task": ("2026-10-04", "task", "done"),
}


@pytest.fixture
def timeline_world(tmp_path):
    kb_path = tmp_path / "kb"
    world = build_world(tmp_path, kbs=[KBConfig(name=KB_NAME, path=kb_path, kb_type="generic")])
    entries = {
        "dateless-task": {"type": "task", "date": "", "status": "open"},
        "alleged-event": {"type": "event", "date": "2026-10-02", "status": "alleged"},
        "confirmed-event": {"type": "event", "date": "2026-10-03", "status": "confirmed"},
        "parent-task": {"type": "task", "date": "2026-10-04", "status": "open"},
        "finished-child": {"type": "task", "status": "done", "parent": "parent-task"},
    }
    try:
        for entry_id, fields in entries.items():
            front = yaml.safe_dump({"id": entry_id, "title": entry_id, "importance": 5, **fields})
            (kb_path / f"{entry_id}.md").write_text(f"---\n{front}---\n", encoding="utf-8")
        world.index(KB_NAME)
        yield world
    finally:
        world.close()


def _cli_rows(world, app):
    result = world.cli("timeline", "--format", "json", app=app)
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _rest_rows(world):
    response = world.client.get("/api/timeline", params={"kb": KB_NAME})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("surface", ["pyrite", "pyrite-read", "mcp", "rest"])
def test_timeline_rows_have_dates_types_and_effective_status(timeline_world, surface):
    if surface == "mcp":
        result = timeline_world.mcp(tier="read")._dispatch_tool("kb_timeline", {})
    elif surface == "rest":
        result = _rest_rows(timeline_world)
    else:
        result = _cli_rows(timeline_world, pyrite_app if surface == "pyrite" else read_app)

    rows = {
        row["id"]: (row["date"], row.get("entry_type"), row.get("status"))
        for row in result["events"]
    }
    assert rows == EXPECTED_ROWS
    assert result["count"] == len(EXPECTED_ROWS)


@pytest.mark.parametrize("app", [pyrite_app, read_app], ids=["pyrite", "pyrite-read"])
def test_rich_timeline_shows_entry_types_and_statuses(timeline_world, app, console_width):
    console_width(100)
    result = timeline_world.cli("timeline", "--format", "rich", app=app)
    assert result.exit_code == 0, result.output
    assert "Type" in result.output
    assert "Status" in result.output
    assert "alleged" in result.output
    assert "done" in result.output
    assert "dateless-task" not in result.output


def test_timeline_status_filter_agrees_with_row_status(timeline_world):
    mcp = timeline_world.mcp(tier="read")
    result = mcp._dispatch_tool(
        "kb_timeline",
        {"status": "done", "date_from": "2026-10-04", "date_to": "2026-10-05"},
    )
    assert [row["id"] for row in result["events"]] == ["parent-task"]
    assert result["events"][0].get("status") == "done"
