"""`pyrite search --from/--to` refuse a value that is not a calendar date (#2019).

The index compares entry dates as text, so `--from bogus` used to return
nothing with exit 0 ("keyword: nothing matched") and `--to bogus` returned the
entry it should have excluded. A value that is not `YYYY-MM-DD` is now a usage
error naming the option, before any search runs; a real date range answers as
before.
"""

from __future__ import annotations

import json

import pytest
from click import unstyle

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


def _ids(result) -> list[str]:
    assert result.exit_code == 0, result.output
    return [row["id"] for row in json.loads(result.stdout)["results"]]


@pytest.mark.cli
@pytest.mark.parametrize("option", ["--from", "--to"])
@pytest.mark.parametrize("value", NOT_DATES)
@pytest.mark.parametrize("fmt", ["json", "rich"])
def test_a_non_date_is_a_usage_error_naming_the_option(world, option, value, fmt):
    res = world.cli("search", "meeting", "-k", "test-kb", option, value, "--format", fmt)
    assert res.exit_code == 2, res.output
    plain = unstyle(res.output)
    assert option in plain
    assert "YYYY-MM-DD" in plain
    assert "Traceback" not in plain
    if fmt == "json":
        assert json.loads(res.stdout)["error_code"] == "USAGE_ERROR"


@pytest.mark.cli
def test_a_real_date_range_still_filters(world):
    base = ("search", "meeting", "-k", "test-kb", "--format", "json")
    assert _ids(world.cli(*base, "--from", "2026-01-01", "--to", "2026-12-31")) == ["big-meeting"]
    assert _ids(world.cli(*base, "--from", "2026-03-04")) == ["big-meeting"]
    assert _ids(world.cli(*base, "--to", "2026-03-04")) == ["big-meeting"]
    assert _ids(world.cli(*base, "--to", "2026-03-03")) == []
    assert _ids(world.cli(*base, "--from", "2026-03-05")) == []
    # --from after --to is allowed and simply matches nothing.
    assert _ids(world.cli(*base, "--from", "2026-12-31", "--to", "2026-01-01")) == []


@pytest.mark.cli
def test_a_batch_with_a_bad_date_is_refused_before_any_query_runs(world, tmp_path):
    batch = tmp_path / "queries.json"
    batch.write_text(json.dumps([{"query": "meeting"}, {"query": "stuff"}]), encoding="utf-8")
    res = world.cli("search", "-k", "test-kb", "--batch", str(batch), "--to", "bogus")
    assert res.exit_code == 2, res.output
    doc = json.loads(res.stdout)
    assert doc["error_code"] == "USAGE_ERROR"
    assert "--to" in unstyle(res.output)
    assert "results" not in doc
