"""A claim is judged on the file, on every surface (#2074).

The property: when the index row has fallen behind the file (a `git pull`,
a hand edit), the file's status and assignee decide a claim. A task the file
says is held is refused to a second claimer whatever the row says, the file
keeps its bytes, and the row is rebuilt from the file. A task the file says
is open is claimable whatever the row says.

Each case drives the production entry point: the CLI through `world.cli`,
MCP through the dispatcher, REST through `create_app`'s own client
(`tests._world`), for `task claim` and for `task start` (#1685), which
decides through the same `claim_entry`. Expected values are written by hand.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

KB = "work"
A = "agent:a"
B = "agent:b"


def _task(status_lines: str) -> str:
    return f"---\ntype: task\nid: t\ntitle: Task t\n{status_lines}---\n\nDo the thing.\n"


@pytest.fixture
def world(tmp_path):
    w = build_world(tmp_path, kbs=[KBConfig(name=KB, path=tmp_path / "kb", kb_type="generic")])
    with w.pointed():
        yield w
    w.close()


def _row(world) -> dict:
    [row] = world.db.execute_sql(
        "SELECT status, assignee FROM entry WHERE id = 't' AND kb_name = :kb", {"kb": KB}
    )
    return {"status": row.get("status"), "assignee": row.get("assignee") or None}


def _cli(world, command: str, who: str) -> dict:
    result = world.cli("task", command, "t", "-k", KB, "-a", who, "--format", "json")
    return json.loads(result.stdout)


def _mcp(world, command: str, who: str) -> dict:
    server = world.mcp("write")
    return server._dispatch_tool(
        f"task_{command}", {"task_id": "t", "kb_name": KB, "assignee": who}
    )


def _rest(world, command: str, who: str) -> dict:
    response = world.client.post(
        f"/api/tasks/t/{command}", params={"kb": KB}, json={"assignee": who}
    )
    assert response.status_code == 200, response.text
    return response.json()


SURFACES = {"cli": _cli, "mcp": _mcp, "rest": _rest}


def _held_behind_the_index(world) -> Path:
    """An open task, indexed, then claimed by A in the file alone."""
    path = world.add_entry(KB, _task("status: open\n"))
    assert _row(world) == {"status": "open", "assignee": None}
    path.write_text(_task(f"status: claimed\nassignee: {A}\n"))
    return path


@pytest.mark.parametrize("command", ["claim", "start"])
@pytest.mark.parametrize("surface", sorted(SURFACES))
def test_a_task_the_file_says_is_held_is_refused_whatever_the_row_says(world, surface, command):
    path = _held_behind_the_index(world)
    held = path.read_bytes()

    data = SURFACES[surface](world, command, B)

    assert data["claimed"] is False, data
    assert data["current_status"] == "claimed"
    assert data["error"] == "Entry 't' is 'claimed', not 'open'"
    assert path.read_bytes() == held
    assert _row(world) == {"status": "claimed", "assignee": A}


@pytest.mark.parametrize(("command", "to_status"), [("claim", "claimed"), ("start", "in_progress")])
@pytest.mark.parametrize("surface", sorted(SURFACES))
def test_a_task_the_file_says_is_open_is_claimable_whatever_the_row_says(
    world, surface, command, to_status
):
    path = world.add_entry(KB, _task(f"status: claimed\nassignee: {A}\n"))
    path.write_text(_task("status: open\n"))  # released in the file alone

    data = SURFACES[surface](world, command, B)

    assert data["claimed"] is True, data
    assert data["status"] == to_status
    text = path.read_text()
    assert f"status: {to_status}\n" in text and f"assignee: {B}\n" in text
    assert _row(world) == {"status": to_status, "assignee": B}
