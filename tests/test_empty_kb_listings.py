"""Empty KB and repo listings print the command's shape under machine formats (#2260).

Under every format except ``rich``, an empty listing is an ordinary result:
the command's own non-empty shape with an empty list, and exit code 0.
Only ``--format rich`` prints the human sentence; ``kb list --type X`` names
the filter when KBs exist but none match.
"""

from __future__ import annotations

import json

import pytest
import yaml

from pyrite.read_cli import app as read_app

EMPTY_COMMANDS = [
    pytest.param(
        ("kb", "list"),
        None,
        {"kbs": []},
        "No knowledge bases configured.",
        id="kb-list",
    ),
    pytest.param(
        ("list",),
        None,
        {"kbs": [], "total": 0},
        "No knowledge bases configured.",
        id="list",
    ),
    pytest.param(
        ("list",),
        read_app,
        {"kbs": [], "total": 0},
        "No knowledge bases configured.",
        id="pyrite-read-list",
    ),
    pytest.param(
        ("kb", "discover"),
        None,
        {"discovered": []},
        "No KB configurations found.",
        id="kb-discover",
    ),
    pytest.param(
        ("repo", "list"),
        None,
        {"repos": []},
        "No repositories configured.",
        id="repo-list",
    ),
]

JSON_DEFAULT_COMMANDS = [
    pytest.param(("kb", "list"), {"kbs": []}, id="kb-list"),
    pytest.param(("list",), {"kbs": [], "total": 0}, id="list"),
    pytest.param(("kb", "discover"), {"discovered": []}, id="kb-discover"),
    pytest.param(("repo", "list"), {"repos": []}, id="repo-list"),
]


def _invoke(world, tmp_path, cmd, app, *extra: str):
    args = list(cmd)
    if cmd == ("kb", "discover"):
        empty_dir = tmp_path / "empty-discover"
        empty_dir.mkdir(exist_ok=True)
        args.append(str(empty_dir))
    args.extend(extra)
    result = world.cli(*args, app=app)
    assert result.exit_code == 0, result.output
    return result.stdout


@pytest.mark.parametrize("fmt", ["json", "yaml"])
@pytest.mark.parametrize(("cmd", "app", "expected", "_sentence"), EMPTY_COMMANDS)
def test_empty_listings_machine_formats_print_empty_envelope(
    cli_world, tmp_path, cmd, app, expected, _sentence, fmt
):
    world = cli_world(kbs=[])
    stdout = _invoke(world, tmp_path, cmd, app, "--format", fmt)
    parsed = json.loads(stdout) if fmt == "json" else yaml.safe_load(stdout)
    assert parsed == expected


@pytest.mark.parametrize(("cmd", "expected"), JSON_DEFAULT_COMMANDS)
def test_empty_listings_default_format_is_json(cli_world, tmp_path, cmd, expected):
    world = cli_world(kbs=[])
    stdout = _invoke(world, tmp_path, cmd, None)
    assert json.loads(stdout) == expected


@pytest.mark.control(reason="Rich mode keeps the empty-state sentence before and after the fix")
@pytest.mark.parametrize(("cmd", "app", "_expected", "sentence"), EMPTY_COMMANDS)
def test_empty_listings_rich_keeps_sentence(cli_world, tmp_path, cmd, app, _expected, sentence):
    world = cli_world(kbs=[])
    stdout = _invoke(world, tmp_path, cmd, app, "--format", "rich")
    assert sentence in stdout


@pytest.mark.parametrize("fmt", ["json", "yaml"])
def test_kb_list_type_filter_no_match_machine_formats(cli_world, fmt):
    world = cli_world()  # registers one generic KB (`test-kb`)
    result = world.cli("kb", "list", "--type", "research", "--format", fmt)
    assert result.exit_code == 0, result.output
    parsed = json.loads(result.stdout) if fmt == "json" else yaml.safe_load(result.stdout)
    assert parsed == {"kbs": []}


def test_kb_list_type_filter_no_match_rich_names_filter(cli_world):
    world = cli_world()  # registers one generic KB (`test-kb`)
    result = world.cli("kb", "list", "--type", "research", "--format", "rich")
    assert result.exit_code == 0, result.output
    assert "No KBs of type 'research'." in result.stdout
    assert "No knowledge bases configured." not in result.stdout
