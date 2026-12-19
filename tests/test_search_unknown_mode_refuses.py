"""#1006: `search --mode zzz` ends the command in rich format too.

The rich path caught the refusal in its generic "index search failed" handler
and answered with a file search: exit 0 and a result table for a mode the
command had just refused. JSON already exited 1. A refusal is a refusal on
every format.

#1969: the machine formats now refuse in the standard error shape
(`error_code: VALIDATION_FAILED`) instead of the ad-hoc object that carried
`error_type`, `query`, `count` and `results`.
"""

import json

import pytest

pytest.importorskip("fastapi", reason="fastapi not installed")


def test_rich_refuses_an_unknown_mode_and_does_not_run_a_file_search(cli_world):
    world = cli_world()
    made = world.cli("create", "-k", "test-kb", "-t", "note", "--title", "Kestrel")
    assert made.exit_code == 0, made.output

    result = world.cli("search", "kestrel", "-k", "test-kb", "--mode", "zzz", "--format", "rich")

    assert result.exit_code == 1, result.output
    assert "Unknown search mode" in result.output, result.output
    for mode in ("keyword", "semantic", "hybrid"):
        assert mode in result.output, result.output
    assert "Falling back" not in result.output, result.output
    assert "Search Results" not in result.output, result.output


def test_json_refuses_the_same_mode_with_the_same_contract(cli_world):
    """The control: the machine format exits 1 with the standard error shape."""
    world = cli_world()
    made = world.cli("create", "-k", "test-kb", "-t", "note", "--title", "Kestrel")
    assert made.exit_code == 0, made.output
    world.index("test-kb")

    result = world.cli("search", "kestrel", "-k", "test-kb", "--mode", "zzz", "--format", "json")

    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["error_code"] == "VALIDATION_FAILED", payload
    assert payload["retryable"] is False, payload
    assert "zzz" in payload["error"], payload
    for key in ("error_type", "query", "count", "results"):
        assert key not in payload, payload


def test_yaml_refuses_the_same_mode_with_the_same_contract(cli_world):
    """--format yaml prints the same standard shape as YAML, not JSON (#1969)."""
    import yaml

    world = cli_world()
    made = world.cli("create", "-k", "test-kb", "-t", "note", "--title", "Kestrel")
    assert made.exit_code == 0, made.output
    world.index("test-kb")

    result = world.cli("search", "kestrel", "-k", "test-kb", "--mode", "zzz", "--format", "yaml")

    assert result.exit_code == 1, result.output
    assert not result.output.lstrip().startswith("{"), result.output
    payload = yaml.safe_load(result.output)
    assert payload["error_code"] == "VALIDATION_FAILED", payload
    assert payload["retryable"] is False, payload
    assert "zzz" in payload["error"], payload
    for key in ("error_type", "query", "count", "results"):
        assert key not in payload, payload
