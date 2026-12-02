"""Investigation CLI options refuse unknown values before the command acts (#1977).

`pyrite investigation money-flow --direction` and `pyrite investigation export --format`
accept any string. Unknown values exit 0 with wrong answers instead of refusing.

This file adds tests for the refusal behavior, matching the pattern of
`tests/test_cli_format_refuses_unknown.py` in core.
"""

import pytest
from tests._world import build_world
from pyrite.config import KBConfig


@pytest.fixture
def investigation_world(tmp_path):
    """Create a real world with investigation KB for CLI testing."""
    kb_path = tmp_path / "inv"
    kb_path.mkdir()

    kb = KBConfig(name="inv", path=kb_path, kb_type="journalism-investigation")

    world = build_world(
        tmp_path / "world",
        kbs=[kb],
        rest=False,
    )

    # Create test data through the CLI
    world.cli("investigation", "start", "--title", "Test Investigation", "-k", "inv", "--json")
    acme_result = world.cli("investigation", "start", "--title", "Acme Corp", "-k", "inv", "--json")
    beta_result = world.cli("investigation", "start", "--title", "Beta Inc", "-k", "inv", "--json")
    world.cli("investigation", "start", "--title", "Acme pays Beta", "-k", "inv", "--json")

    # Extract entity IDs from the JSON output
    import json
    acme_id = json.loads(acme_result.stdout)["created"]
    beta_id = json.loads(beta_result.stdout)["created"]

    try:
        yield world, acme_id, beta_id
    finally:
        world.close()


def _invoke_money_flow(world, entity_id, direction, output_json=True):
    args = ["investigation", "money-flow", entity_id, "-k", "inv", "--direction", direction]
    if output_json:
        args.append("--json")
    return world.cli(*args)


def _invoke_export(world, fmt, output_file=None):
    args = ["investigation", "export", "-k", "inv", "--format", fmt]
    if output_file:
        args.extend(["--output", str(output_file)])
    return world.cli(*args)


class TestMoneyFlowDirectionRefused:
    """--direction accepts only outbound, inbound, both (case-sensitive)."""

    @pytest.mark.parametrize("value", ("bogus", "OUTBOUND", "Inbound", "Both", "upstream", "downstream"))
    def test_unknown_direction_refused(self, investigation_world, value):
        world, acme_id, _ = investigation_world
        result = _invoke_money_flow(world, acme_id, value)

        assert result.exit_code == 2, f"Expected exit 2 for {value!r}, got {result.exit_code}: {result.output}"
        assert "--direction" in result.output or "-d" in result.output
        for allowed in ("outbound", "inbound", "both"):
            assert allowed in result.output

    def test_short_flag_also_refused(self, investigation_world):
        world, acme_id, _ = investigation_world
        result = _invoke_money_flow(world, acme_id, "bogus")
        assert result.exit_code == 2


class TestExportFormatRefused:
    """--format accepts only json, markdown."""

    @pytest.mark.parametrize("value", ("bogus", "JSON", "MARKDOWN", "yaml", "csv", "xml"))
    def test_unknown_format_refused(self, investigation_world, value, tmp_path):
        world, _, _ = investigation_world
        output_file = tmp_path / "out.json" if value != "markdown" else tmp_path / "out.md"
        result = _invoke_export(world, value, output_file)

        assert result.exit_code == 2, f"Expected exit 2 for {value!r}, got {result.exit_code}: {result.output}"
        assert "--format" in result.output or "-f" in result.output
        for allowed in ("json", "markdown"):
            assert allowed in result.output

    def test_short_flag_also_refused(self, investigation_world, tmp_path):
        world, _, _ = investigation_world
        output_file = tmp_path / "out.json"
        result = _invoke_export(world, "bogus", output_file)
        assert result.exit_code == 2


class TestValidValuesStillWork:
    """Valid values keep working as before."""

    @pytest.mark.parametrize("direction", ("outbound", "inbound", "both"))
    def test_valid_direction_accepted(self, investigation_world, direction):
        world, acme_id, _ = investigation_world
        result = _invoke_money_flow(world, acme_id, direction)
        assert result.exit_code == 0, f"Valid direction {direction!r} should be accepted: {result.output}"

    @pytest.mark.parametrize("fmt", ("json", "markdown"))
    def test_valid_format_accepted(self, investigation_world, fmt, tmp_path):
        world, _, _ = investigation_world
        output_file = tmp_path / ("out.json" if fmt == "json" else "out.md")
        result = _invoke_export(world, fmt, output_file)
        assert result.exit_code == 0, f"Valid format {fmt!r} should be accepted: {result.output}"