"""`task list --status` refuses a value outside TASK_STATUSES (#2018)."""

import json

import pytest

from pyrite.config import KBConfig
from pyrite.models.task import TASK_STATUSES


def _task(entry_id, status):
    return f"---\nid: {entry_id}\ntype: task\ntitle: {entry_id}\nstatus: {status}\n---\nBody\n"


@pytest.fixture
def task_world(cli_world, tmp_path):
    world = cli_world(kbs=[KBConfig(name="tasks", path=tmp_path / "tasks", kb_type="task")])
    world.add_entry("tasks", _task("open-task", "open"), filename="tasks/open-task.md")
    # Hand-edited to a status outside the set: `-s wip` used to find it.
    world.add_entry("tasks", _task("wip-task", "wip"), filename="tasks/wip-task.md")
    return world


def _ids(result):
    assert result.exit_code == 0, result.output
    return sorted(task["id"] for task in json.loads(result.stdout)["tasks"])


@pytest.mark.cli
@pytest.mark.parametrize(
    "args",
    [
        ("--status", "bogus"),
        ("--status", "OPEN"),
        ("-s", "bogus"),
        ("-s", "wip"),
        ("-s", "bogus", "--priority", "5"),
        ("-s", "bogus", "--parked"),
        ("-s", "bogus", "--dispatchable"),
    ],
)
def test_list_refuses_unknown_status(task_world, args):
    result = task_world.cli("task", "list", "-k", "tasks", *args)

    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)
    assert error["error_code"] == "USAGE_ERROR"
    assert "--status" in error["error"]
    for status in TASK_STATUSES:
        assert status in error["error"]


@pytest.mark.cli
@pytest.mark.control(reason="filtering by a known status already works")
@pytest.mark.parametrize("status", TASK_STATUSES)
def test_list_accepts_every_known_status(task_world, status):
    result = task_world.cli("task", "list", "-k", "tasks", "--status", status)
    assert _ids(result) == (["open-task"] if status == "open" else [])


@pytest.mark.cli
@pytest.mark.control(reason="listing without a status filter already works")
def test_list_without_status_lists_everything(task_world):
    result = task_world.cli("task", "list", "-k", "tasks")
    assert _ids(result) == ["open-task", "wip-task"]
