"""`investigation money-flow --direction` and `export --format` refuse unknown values."""

import pytest
from pyrite_journalism_investigation.cli import investigation_app
from pyrite_journalism_investigation.plugin import JournalismInvestigationPlugin
from typer.testing import CliRunner

from tests.cli_help import plain

runner = CliRunner()


def _flat(output: str) -> str:
    """The error box wraps long lines; join them back before matching."""
    return " ".join(plain(output).replace("│", " ").split())


@pytest.mark.parametrize("flag", ["--direction", "-d"])
@pytest.mark.parametrize("value", ["bogus", "OUTBOUND", "Both"])
def test_money_flow_refuses_unknown_direction(flag, value):
    result = runner.invoke(investigation_app, ["money-flow", "acme", "-k", "inv", flag, value])
    assert result.exit_code == 2
    assert "direction" in _flat(result.output)
    assert "outbound, inbound, both" in _flat(result.output)


@pytest.mark.parametrize("flag", ["--format", "-f"])
@pytest.mark.parametrize("value", ["bogus", "JSON", "yaml"])
def test_export_refuses_unknown_format_and_writes_nothing(flag, value, tmp_path):
    out = tmp_path / "pack.out"
    for extra in ([], ["--output", str(out)]):
        result = runner.invoke(investigation_app, ["export", "-k", "inv", flag, value, *extra])
        assert result.exit_code == 2
        assert "json, markdown" in _flat(result.output)
    assert not out.exists()


@pytest.mark.parametrize("value", ["outbound", "inbound", "both"])
def test_known_direction_gets_past_option_parsing(value):
    result = runner.invoke(investigation_app, ["money-flow", "acme", "-k", "inv", "-d", value])
    assert "choose one of" not in _flat(result.output)


@pytest.mark.parametrize("value", ["json", "markdown"])
def test_known_format_gets_past_option_parsing(value):
    result = runner.invoke(investigation_app, ["export", "-k", "inv", "-f", value])
    assert "choose one of" not in _flat(result.output)


def test_mcp_money_flow_schema_declares_direction_enum():
    plugin = JournalismInvestigationPlugin()
    tool = plugin.get_mcp_tools("read")["investigation_money_flow"]
    assert tool["inputSchema"]["properties"]["direction"]["enum"] == [
        "outbound",
        "inbound",
        "both",
    ]
