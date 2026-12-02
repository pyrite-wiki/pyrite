"""A search date filter is a real calendar date, or it is refused (#2019).

``pyrite search --from`` / ``--to`` are documented as ``YYYY-MM-DD`` but took
any string and compared it to entry dates as text. A value that is not a date
gave a confidently wrong answer with exit 0: ``--from bogus`` matched nothing
(and said "nothing matched"), ``--to bogus`` returned the entry it should have
excluded.

A value that is not a calendar date in ``YYYY-MM-DD`` form is refused before
the search runs, naming the option. The REST endpoint already refuses a value
of the wrong shape (``pyrite/server/endpoints/search.py``); this makes the CLI
agree with it.
"""

import json

import pytest

#: Values that are not a calendar date written ``YYYY-MM-DD``: a word, a
#: date in another format, a year, and two that have the right shape but are
#: not real dates.
NOT_A_DATE = ("bogus", "03/04/2026", "2026", "2026-13-45", "2026-02-30")

#: The formats the refusal is printed in. Every one of them must carry the
#: refusal, not only the default.
FORMATS = ("json", "rich", "yaml")


def _search(world, *args, fmt="json"):
    result = world.cli("search", *args, "--format", fmt)
    return result


class TestNonDateRefused:
    @pytest.mark.parametrize("value", NOT_A_DATE)
    def test_from_is_refused(self, cli_world, value):
        world = cli_world()
        result = _search(world, "meeting", "-k", "test-kb", "--from", value)

        assert result.exit_code == 2, result.output
        assert "--from" in result.output
        assert "YYYY-MM-DD" in result.output

    @pytest.mark.parametrize("value", NOT_A_DATE)
    def test_to_is_refused(self, cli_world, value):
        world = cli_world()
        result = _search(world, "meeting", "-k", "test-kb", "--to", value)

        assert result.exit_code == 2, result.output
        assert "--to" in result.output
        assert "YYYY-MM-DD" in result.output

    @pytest.mark.parametrize("value", NOT_A_DATE)
    def test_a_batch_is_refused_once_before_any_query_runs(self, cli_world, value):
        world = cli_world()
        batch = world.config_dir / "queries.json"
        batch.write_text(json.dumps([{"query": "meeting"}]), encoding="utf-8")

        result = _search(world, "--batch", str(batch), "-k", "test-kb", "--from", value)

        assert result.exit_code == 2, result.output
        assert "--from" in result.output
        # Refused before the batch ran: no slot's result is in the output.
        assert "searches" not in result.output


class TestTheRefusalShape:
    def test_the_json_refusal_is_the_standard_error_document(self, cli_world):
        world = cli_world()
        result = _search(world, "meeting", "-k", "test-kb", "--from", "bogus")

        assert result.exit_code == 2, result.output
        document = json.loads(result.stdout)
        assert document["error_code"] == "USAGE_ERROR"
        assert document["outcome"] == "error"
        assert "--from" in document["error"]
        assert "YYYY-MM-DD" in document["error"]

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_every_format_refuses(self, cli_world, fmt):
        world = cli_world()
        result = _search(world, "meeting", "-k", "test-kb", "--from", "bogus", fmt=fmt)

        assert result.exit_code == 2, result.output
        assert "--from" in result.output
        assert "YYYY-MM-DD" in result.output


class TestRealDatesStillWork:
    """A value that is a real date keeps working, and the filter still filters."""

    @pytest.fixture
    def dated_world(self, cli_world):
        world = cli_world()
        world.add_entry(
            "test-kb",
            "---\nid: big-meeting\ntitle: Big meeting\ntype: event\ndate: 2026-03-04\n"
            "---\nmet about stuff\n",
        )
        return world

    def test_a_date_in_range_returns_the_entry(self, dated_world):
        result = _search(dated_world, "meeting", "-k", "test-kb", "--from", "2026-01-01")

        assert result.exit_code == 0, result.output
        document = json.loads(result.output)
        assert document["count"] == 1

    def test_a_date_after_the_entry_excludes_it(self, dated_world):
        result = _search(dated_world, "meeting", "-k", "test-kb", "--from", "2026-12-31")

        assert result.exit_code == 0, result.output
        document = json.loads(result.output)
        assert document["count"] == 0

    def test_both_ends_of_a_range(self, dated_world):
        result = _search(
            dated_world,
            "meeting",
            "-k",
            "test-kb",
            "--from",
            "2026-01-01",
            "--to",
            "2026-12-31",
        )

        assert result.exit_code == 0, result.output
        document = json.loads(result.output)
        assert document["count"] == 1
