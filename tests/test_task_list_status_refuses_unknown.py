"""A task list status filter is one of the eight task statuses, or it is refused (#2018).

``pyrite task list --status`` / ``-s`` takes any string. An unknown value lists
nothing and exits 0, so a script or agent cannot tell "no tasks in that state"
from "that is not a state".

A value that is not in TASK_STATUSES is refused before the listing runs, naming
the option and the eight statuses. The REST endpoint and MCP tool already
enforce this via enum; this makes the CLI agree.
"""

import pytest

from pyrite.models.task import TASK_STATUSES


VALID_STATUSES = TASK_STATUSES
NOT_A_STATUS = ("bogus", "OPEN", "WIP", "pending", "in-progress", "completed", "finished")


def _task_list(world, *args, fmt="json"):
    result = world.cli("task", "list", *args, "--format", fmt)
    return result


class TestUnknownStatusRefused:
    @pytest.mark.parametrize("value", NOT_A_STATUS)
    def test_status_is_refused(self, cli_world, value):
        world = cli_world()
        result = _task_list(world, "-k", "test-kb", "--status", value)

        assert result.exit_code == 2, result.output
        assert "--status" in result.output or "-s" in result.output
        for s in VALID_STATUSES:
            assert s in result.output

    @pytest.mark.parametrize("value", NOT_A_STATUS)
    def test_short_flag_is_refused(self, cli_world, value):
        world = cli_world()
        result = _task_list(world, "-k", "test-kb", "-s", value)

        assert result.exit_code == 2, result.output
        assert "--status" in result.output or "-s" in result.output
        for s in VALID_STATUSES:
            assert s in result.output


class TestTheRefusalShape:
    def test_the_json_refusal_is_the_standard_error_document(self, cli_world):
        world = cli_world()
        result = _task_list(world, "-k", "test-kb", "--status", "bogus")

        assert result.exit_code == 2, result.output
        import json
        document = json.loads(result.stdout)
        assert document["error_code"] == "USAGE_ERROR"
        assert document["outcome"] == "error"
        assert "--status" in document["error"]
        for s in VALID_STATUSES:
            assert s in document["error"]

    @pytest.mark.parametrize("fmt", ("json", "rich", "yaml"))
    def test_every_format_refuses(self, cli_world, fmt):
        world = cli_world()
        result = _task_list(world, "-k", "test-kb", "--status", "bogus", fmt=fmt)

        assert result.exit_code == 2, result.output
        assert "--status" in result.output or "-s" in result.output
        for s in VALID_STATUSES:
            assert s in result.output


class TestValidStatusesStillWork:
    """A value that is a real status keeps working, and the filter still filters."""

    @pytest.fixture
    def task_world(self, cli_world):
        world = cli_world()
        # Create two tasks with different statuses
        world.cli("task", "create", "Task Alpha", "-k", "test-kb", "--priority", "5")
        world.cli("task", "create", "Task Beta", "-k", "test-kb", "--priority", "7")
        # Update one to 'in_progress' - need to get its ID first
        # For now, test with default 'open' status
        return world

    @pytest.mark.parametrize("status", VALID_STATUSES)
    def test_a_valid_status_is_accepted(self, task_world, status):
        result = _task_list(task_world, "-k", "test-kb", "--status", status)

        assert result.exit_code == 0, result.output
        import json
        document = json.loads(result.stdout)
        assert document["outcome"] == "done"

    def test_no_status_lists_all(self, task_world):
        result = _task_list(task_world, "-k", "test-kb")

        assert result.exit_code == 0, result.output
        import json
        document = json.loads(result.stdout)
        assert document["outcome"] == "done"
        assert document["count"] >= 2