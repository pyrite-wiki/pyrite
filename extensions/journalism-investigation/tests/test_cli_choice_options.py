"""Tests verifying choice validation for investigation money-flow and export options."""

import re
from pathlib import Path

import pytest
from pyrite_journalism_investigation.cli import investigation_app
from pyrite_journalism_investigation.plugin import JournalismInvestigationPlugin
from typer.testing import CliRunner

runner = CliRunner()
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_ENV = {"COLUMNS": "200", "NO_COLOR": "1"}


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", _ANSI_RE.sub("", text))


@pytest.mark.parametrize(
    "args",
    [
        ["money-flow", "acme", "-k", "inv", "--direction", "bogus"],
        ["money-flow", "acme", "-k", "inv", "-d", "bogus"],
        ["money-flow", "acme", "-k", "inv", "--direction", "OUTBOUND"],
        ["money-flow", "acme", "-k", "inv", "--direction", "Outbound"],
    ],
)
def test_money_flow_rejects_unknown_direction(args: list[str]) -> None:
    result = runner.invoke(investigation_app, args, env=_ENV)
    output = _plain(result.output)
    assert result.exit_code == 2
    assert "--direction" in output
    for allowed in ("outbound", "inbound", "both"):
        assert allowed in output


@pytest.mark.parametrize(
    "args",
    [
        ["export", "-k", "inv", "--format", "bogus"],
        ["export", "-k", "inv", "-f", "bogus"],
        ["export", "-k", "inv", "--format", "JSON"],
    ],
)
def test_export_rejects_unknown_format_without_writing(args: list[str], tmp_path: Path) -> None:
    out_file = tmp_path / "pack.json"
    result = runner.invoke(investigation_app, [*args, "--output", str(out_file)], env=_ENV)
    output = _plain(result.output)
    assert result.exit_code == 2
    assert "--format" in output
    assert "json" in output
    assert "markdown" in output
    assert not out_file.exists()


def test_money_flow_mcp_schema_declares_direction_enum() -> None:
    tools = JournalismInvestigationPlugin().get_mcp_tools("read")
    direction = tools["investigation_money_flow"]["inputSchema"]["properties"]["direction"]
    assert direction["enum"] == ["outbound", "inbound", "both"]
