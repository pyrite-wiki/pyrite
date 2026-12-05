"""`pyrite timeline` and `pyrite-read timeline` refuse a --from/--to that is not a date (#2101).

The index compares entry dates as text, so `--from bogus` used to answer "No
timeline events found." and `--to bogus` returned an event it should have
excluded, both with exit 0. This is the fix #2019 made for `pyrite search`: a
value that is not a calendar date written `YYYY-MM-DD` is a usage error naming
the option, before the query runs.
"""

from __future__ import annotations

import json

import pytest
from click import unstyle

from pyrite.read_cli import app as read_app

NOT_DATES = ["bogus", "03/04/2026", "2026", "2026-13-45", "20260304", "2026-W10-3"]

EVENT = (
    "---\nid: big-meeting\ntype: event\ntitle: Big meeting\ndate: 2026-03-04\n---\n"
    "met about stuff\n"
)


@pytest.fixture
def world(cli_world):
    w = cli_world()
    w.add_entry("test-kb", EVENT)
    return w


def _timeline(world, program, *args):
    if program == "pyrite-read":
        return world.cli("timeline", *args, "--format", "json", app=read_app)
    return world.cli("timeline", "-k", "test-kb", *args, "--format", "json")


def _ids(result) -> list[str]:
    assert result.exit_code == 0, result.output
    if "No timeline events found." in result.output:
        return []
    return [row["id"] for row in json.loads(result.stdout)["events"]]


@pytest.mark.cli
@pytest.mark.parametrize("program", ["pyrite", "pyrite-read"])
@pytest.mark.parametrize("option", ["--from", "--to"])
@pytest.mark.parametrize("value", NOT_DATES)
def test_a_non_date_is_a_usage_error_naming_the_option(world, program, option, value):
    res = _timeline(world, program, option, value)
    assert res.exit_code == 2, res.output
    plain = unstyle(res.output)
    assert option in plain
    assert "YYYY-MM-DD" in plain
    assert "Traceback" not in plain


@pytest.mark.cli
def test_the_pyrite_usage_error_is_a_usage_error_code_in_json(world):
    res = _timeline(world, "pyrite", "--from", "bogus")
    assert json.loads(res.stdout)["error_code"] == "USAGE_ERROR"


@pytest.mark.cli
@pytest.mark.parametrize("program", ["pyrite", "pyrite-read"])
def test_a_real_date_range_still_filters(world, program):
    assert _ids(_timeline(world, program, "--from", "2026-01-01", "--to", "2026-12-31")) == [
        "big-meeting"
    ]
    assert _ids(_timeline(world, program, "--from", "2026-03-04")) == ["big-meeting"]
    assert _ids(_timeline(world, program, "--to", "2026-03-04")) == ["big-meeting"]
    assert _ids(_timeline(world, program, "--to", "2026-03-03")) == []
    assert _ids(_timeline(world, program, "--from", "2026-03-05")) == []


@pytest.mark.cli
@pytest.mark.parametrize("program", ["pyrite", "pyrite-read"])
def test_a_from_after_the_to_is_allowed_and_matches_nothing(world, program):
    assert _ids(_timeline(world, program, "--from", "2026-06-01", "--to", "2026-01-01")) == []


@pytest.mark.cli
@pytest.mark.parametrize("program", ["pyrite", "pyrite-read"])
def test_an_option_given_twice_uses_the_last_value_and_still_validates_it(world, program):
    # The last --from wins, as for any click option, and it is checked like a single one.
    assert _ids(_timeline(world, program, "--from", "2026-06-01", "--from", "2026-03-04")) == [
        "big-meeting"
    ]
    res = _timeline(world, program, "--from", "2026-03-04", "--from", "bogus")
    assert res.exit_code == 2, res.output
    assert "--from" in unstyle(res.output)


@pytest.mark.cli
@pytest.mark.parametrize("program", ["pyrite", "pyrite-read"])
def test_when_both_options_are_bad_the_first_one_parsed_is_named(world, program):
    res = _timeline(world, program, "--from", "bogus", "--to", "also-bad")
    assert res.exit_code == 2, res.output
    plain = unstyle(res.output)
    assert "--from" in plain
    assert "--to" not in plain
