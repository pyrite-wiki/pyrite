"""`bulk-edges` and `ftm-import` refuse unreadable input in the CLI error shape (#2319).

With `--json` a refusal is one JSON object with `error`, `error_code` and
`retryable`, as `docs/json-contracts.md` says; without it, the shared
one-line `ERROR [CODE]: message` form. Before, the four refusals below
printed a Rich `Error: ...` line under both.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pyrite_journalism_investigation.cli import investigation_app

from pyrite.config import KBConfig
from tests._world import build_world

INV = "inv"

CASES = [
    pytest.param(
        "bulk-edges",
        "not: [valid\n",
        "Could not parse input as JSON or YAML",
        id="bulk-edges-unparseable",
    ),
    pytest.param(
        "bulk-edges",
        "[" * 201,
        "Could not parse input as JSON or YAML",
        id="bulk-edges-nested-too-deep",
    ),
    pytest.param(
        "bulk-edges",
        "- 2020-13-45\n",
        "Could not parse input as JSON or YAML",
        id="bulk-edges-impossible-date",
    ),
    pytest.param(
        "bulk-edges",
        '{"a": 1}\n',
        'Input must be a list of edges or {"edges": [...]}',
        id="bulk-edges-not-a-list",
    ),
    pytest.param(
        "ftm-import",
        '"str"\n',
        "File must contain a JSON array or object",
        id="ftm-import-not-an-array",
    ),
    pytest.param(
        "ftm-import",
        "[1\n",
        "Could not parse line as JSON: [1...",
        id="ftm-import-unparseable-line",
    ),
]


@pytest.fixture
def env(tmp_path: Path):
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name=INV, path=tmp_path / INV, kb_type="journalism-investigation")],
        rest=False,
    )
    try:
        yield world, tmp_path
    finally:
        world.close()


def _run(env, command: str, content: str, *flags: str):
    world, tmp = env
    path = tmp / "input.txt"
    path.write_text(content)
    return world.cli(command, "--file", str(path), "-k", INV, *flags, app=investigation_app)


def _written(env) -> list[Path]:
    world, _ = env
    return sorted(world.config.get_kb(INV).path.rglob("*.md"))


@pytest.mark.parametrize(("command", "content", "message"), CASES)
def test_json_refusal_is_one_error_object(env, command, content, message):
    result = _run(env, command, content, "--json")

    assert result.exit_code == 1, result.output
    body = json.loads(result.stdout)
    assert body["error"] == message
    assert body["error_code"] == "VALIDATION_FAILED"
    assert body["retryable"] is False
    assert _written(env) == []


@pytest.mark.parametrize(("command", "content", "message"), CASES)
def test_rich_refusal_is_the_shared_one_line_form(env, command, content, message):
    result = _run(env, command, content)

    assert result.exit_code == 1, result.output
    assert f"ERROR [VALIDATION_FAILED]: {message}" in result.output
    assert _written(env) == []
