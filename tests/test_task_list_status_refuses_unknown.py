"""`task list --status` refuses a value outside TASK_STATUSES (#2018).

An unknown status used to list nothing and exit 0, so a script could not
tell "no tasks in that state" from "that is not a state". It is refused
before the listing runs, as `task update --status` already refuses one.
"""

import json

import pytest

from pyrite.config import KBConfig
from pyrite.models.task import TASK_STATUSES

from tests.cli_help import plain

STATUSES = ", ".join(TASK_STATUSES)


@pytest.fixture
def task_world(cli_world, tmp_path):
    world = cli_world(
        kbs=[KBConfig(name="test-kb", path=tmp_path / "kb", kb_type="task")]
    )
    world.add_entry(
        "test-kb",
        "---\nid: alpha\ntype: task\ntitle: Alpha task\nstatus: open\n---\n\nAlpha body\n",
    )
    world.add_entry(
        "test-kb",
        "---\nid: beta\ntype: task\ntitle: Beta task\nstatus: done\n---\n\nBeta body\n",
    )
    return world


@pytest.mark.cli
@pytest.mark.parametrize("fmt", ["json", "rich"])
@pytest.mark.parametrize(
    "args",
    [
        ["--status", "bogus"],
        ["-s", "bogus"],
        ["--status", "OPEN"],
    ],
)
def test_task_list_refuses_unknown_status(task_world, fmt, args):
    result = task_world.cli("task", "list", "-k", "test-kb", "-f", fmt, *args)
    assert result.exit_code == 2, result.output
    if fmt == "json":
        error = json.loads(result.stdout)
        assert error["error_code"] == "USAGE_ERROR"
        assert "--status" in error["error"]
        for status in TASK_STATUSES:
            assert status in error["error"]
    else:
        assert "USAGE_ERROR" in result.output
        assert "--status" in plain(result.output)
        for status in TASK_STATUSES:
            assert status in plain(result.output)


@pytest.mark.cli
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("open", {"Alpha task"}),
        ("done", {"Beta task"}),
        ("claimed", set()),
        ("in_progress", set()),
        ("blocked", set()),
        ("review", set()),
        ("failed", set()),
        ("cancelled", set()),
    ],
)
def test_task_list_accepts_every_valid_status(task_world, status, expected):
    result = task_world.cli("task", "list", "-k", "test-kb", "-f", "json", "--status", status)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert {task["title"] for task in data["tasks"]} == expected


@pytest.mark.cli
def test_task_list_without_status_lists_all(task_world):
    result = task_world.cli("task", "list", "-k", "test-kb", "-f", "json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert {task["title"] for task in data["tasks"]} == {"Alpha task", "Beta task"}
