"""Tests verifying date validation for investigation --from/--to options (#2102).

`query_timeline`, `query_sources` and `_get_all_transactions` compare dates
as text, so `timeline --from bogus` used to answer zero events with exit 0 and
`--to bogus` returned every event it should have filtered out. A value that
is not `YYYY-MM-DD` is now a usage error naming the option, before any query
runs; the empty default (no bound) stays legal, and a real date range answers
as before.
"""

from __future__ import annotations

import json
import re

import pytest
from pyrite_journalism_investigation.cli import investigation_app
from typer.testing import CliRunner

from pyrite.config import KBConfig
from pyrite.services.kb_service import KBService
from tests._world import build_world

runner = CliRunner()
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_ENV = {"COLUMNS": "200", "NO_COLOR": "1"}

NOT_DATES = ["bogus", "03/04/2026", "2026", "2026-13-45", "20260304", "2026-W10-3"]

#: One prefix per command that takes --from/--to; the callback fires during
#: parameter parsing, so no KB has to exist for a refusal to be checked.
_DATE_BOUNDED_COMMANDS = [
    ["timeline", "-k", "test"],
    ["sources", "-k", "test"],
    ["money-flow", "acme", "-k", "test"],
]


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", _ANSI_RE.sub("", text))


@pytest.fixture
def populated_kb(tmp_path):
    """A world with one investigation event and one document source, both
    dated 2026-03-04."""
    kb = KBConfig(name="test", path=tmp_path / "test-kb", kb_type="journalism-investigation")
    world = build_world(tmp_path / "world", kbs=[kb], rest=False)
    svc = KBService(world.config, world.db)
    svc.create_entry(
        "test",
        "kickoff-meeting",
        "Kickoff meeting",
        "investigation_event",
        body="met about stuff",
        date="2026-03-04",
        importance=5,
    )
    svc.create_entry(
        "test",
        "leaked-doc-4427",
        "Leaked Doc 4427",
        "document_source",
        body="a leaked spreadsheet",
        reliability="high",
        classification="leaked",
        date="2026-03-04",
        importance=9,
    )
    try:
        with world.pointed():
            yield world
    finally:
        world.close()


def _doc(result) -> dict:
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.mark.parametrize("command", _DATE_BOUNDED_COMMANDS)
@pytest.mark.parametrize("option", ["--from", "--to"])
@pytest.mark.parametrize("value", NOT_DATES)
def test_a_non_date_is_a_usage_error_naming_the_option(command, option, value):
    result = runner.invoke(investigation_app, [*command, option, value], env=_ENV)
    output = _plain(result.output)
    assert result.exit_code == 2
    assert option in output
    assert "YYYY-MM-DD" in output
    assert "Traceback" not in output


@pytest.mark.parametrize("option", ["--from", "--to"])
def test_json_output_refuses_a_non_date_the_same_way(option):
    result = runner.invoke(
        investigation_app, ["timeline", "-k", "test", "--json", option, "bogus"], env=_ENV
    )
    output = _plain(result.output)
    assert result.exit_code == 2
    assert option in output
    assert "YYYY-MM-DD" in output


@pytest.mark.control(reason="the empty default still means no bound once the callback exists")
def test_the_empty_default_is_not_a_refusal(populated_kb):
    result = runner.invoke(investigation_app, ["timeline", "-k", "test", "--json"], env=_ENV)
    assert _doc(result)["count"] == 1


@pytest.mark.control(reason="a real date range still filters as before; only the refusal is new")
def test_a_real_date_range_still_filters_timeline(populated_kb):
    base = ["timeline", "-k", "test", "--json"]
    assert (
        _doc(runner.invoke(investigation_app, [*base, "--from", "2026-03-04"], env=_ENV))["count"]
        == 1
    )
    assert (
        _doc(runner.invoke(investigation_app, [*base, "--to", "2026-03-04"], env=_ENV))["count"]
        == 1
    )
    assert (
        _doc(runner.invoke(investigation_app, [*base, "--to", "2026-03-03"], env=_ENV))["count"]
        == 0
    )
    assert (
        _doc(runner.invoke(investigation_app, [*base, "--from", "2026-03-05"], env=_ENV))["count"]
        == 0
    )
    # --from after --to is allowed and simply matches nothing.
    assert (
        _doc(
            runner.invoke(
                investigation_app,
                [*base, "--from", "2026-12-31", "--to", "2026-01-01"],
                env=_ENV,
            )
        )["count"]
        == 0
    )


@pytest.mark.control(reason="a real date range still filters as before; only the refusal is new")
def test_a_real_date_range_still_filters_sources(populated_kb):
    base = ["sources", "-k", "test", "--json"]
    assert (
        _doc(runner.invoke(investigation_app, [*base, "--from", "2026-03-04"], env=_ENV))["count"]
        == 1
    )
    assert (
        _doc(runner.invoke(investigation_app, [*base, "--to", "2026-03-03"], env=_ENV))["count"]
        == 0
    )
