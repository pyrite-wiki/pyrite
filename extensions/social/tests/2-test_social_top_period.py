"""`pyrite social top --period` refuses a value it does not know."""

import pytest
from pyrite_social.cli import social_app
from typer.testing import CliRunner

from tests.cli_help import plain

runner = CliRunner()


def _flat(output: str) -> str:
    """The error box wraps long lines; join them back before matching."""
    return " ".join(plain(output).replace("│", " ").split())


@pytest.mark.parametrize("flag", ["--period", "-p"])
@pytest.mark.parametrize("value", ["bogus", "WEEK", "Month", ""])
def test_unknown_period_is_refused(flag, value):
    result = runner.invoke(social_app, ["top", flag, value])
    assert result.exit_code == 2
    assert "period" in _flat(result.output)
    assert "week, month, all" in _flat(result.output)


@pytest.mark.parametrize("value", ["week", "month", "all"])
def test_known_period_gets_past_option_parsing(value):
    result = runner.invoke(social_app, ["top", "--period", value])
    assert "choose one of" not in _flat(result.output)
