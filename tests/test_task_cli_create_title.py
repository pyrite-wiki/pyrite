"""CLI tests for `pyrite task create` title ergonomics.

Regression coverage for
`bug-task-create-title-is-positional-while-body-priority-are-flags-inconsistent-cli`:
title was positional-only while body/priority/parent were flags, so
`task create --title X --body Y` failed with "No such option: --title".

Fix: accept the title EITHER as a positional argument OR via `--title`,
so both invocation styles work. Supplying neither (or both) is a clear error.
"""

import json

import pytest
from typer.testing import CliRunner

from tests._world import build_world
from tests.cli_help import plain

from pyrite.cli import app
from pyrite.config import KBConfig
from pyrite.utils.yaml import load_yaml

runner = CliRunner()


def _task_frontmatter(task_cli_env, entry_id: str) -> dict:
    """Load the persisted frontmatter for a task created by the CLI."""
    tasks_path = task_cli_env["config"].get_kb("test-tasks").path
    content = (tasks_path / "tasks" / f"{entry_id}.md").read_text(encoding="utf-8")
    return load_yaml(content.split("---", 2)[1])


@pytest.fixture
def task_cli_env(tmp_path):
    tasks_path = tmp_path / "tasks-kb"
    (tasks_path / "tasks").mkdir(parents=True)
    kb_config = KBConfig(
        name="test-tasks", path=tasks_path, kb_type="task", description="Test task KB"
    )
    world = build_world(tmp_path, kbs=[kb_config], rest=False)
    try:
        with world.pointed():
            yield {"config": world.config}
    finally:
        world.close()


@pytest.mark.cli
def test_task_create_with_positional_title(task_cli_env):
    """The original positional form still works."""
    result = runner.invoke(
        app, ["task", "create", "Positional title", "-k", "test-tasks", "-f", "json"]
    )
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)
    assert data["title"] == "Positional title"


@pytest.mark.cli
def test_task_create_with_title_flag(task_cli_env):
    """`--title` flag now works as an alternative to the positional argument."""
    result = runner.invoke(
        app, ["task", "create", "--title", "Flag title", "-k", "test-tasks", "-f", "json"]
    )
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)
    assert data["title"] == "Flag title"


@pytest.mark.cli
def test_task_create_missing_title_is_clear_error(task_cli_env):
    """Supplying no title at all fails with a helpful message, not a crash."""
    result = runner.invoke(app, ["task", "create", "-k", "test-tasks"])
    assert result.exit_code != 0
    assert "title" in (result.stdout + result.stderr).lower()


@pytest.mark.cli
@pytest.mark.parametrize("tags", ["alpha,beta", "alpha, beta"])
def test_task_create_persists_comma_separated_tags(task_cli_env, tags):
    """Tags are split on commas and stripped before the task is saved."""
    result = runner.invoke(
        app, ["task", "create", "Tagged task", "-k", "test-tasks", "--tags", tags, "-f", "json"]
    )
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)
    assert _task_frontmatter(task_cli_env, data["entry_id"])["tags"] == ["alpha", "beta"]


@pytest.mark.cli
def test_task_create_without_tags_preserves_existing_behavior(task_cli_env):
    """Omitting --tags leaves the persisted task without a tags field."""
    result = runner.invoke(
        app, ["task", "create", "Untagged task", "-k", "test-tasks", "-f", "json"]
    )
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)
    assert "tags" not in _task_frontmatter(task_cli_env, data["entry_id"])


@pytest.mark.cli
def test_task_create_help_lists_tags_option():
    """The task-create help exposes the tags option."""
    result = runner.invoke(app, ["task", "create", "--help"])
    assert result.exit_code == 0, result.stdout
    assert "--tags" in plain(result.stdout)
