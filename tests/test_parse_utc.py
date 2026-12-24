"""`parse_utc` reads a naive ISO timestamp as UTC and returns None for bad input (#2753)."""

from datetime import UTC, datetime

import pytest

from pyrite.utils.parse import parse_utc


def test_a_naive_timestamp_is_read_as_utc():
    assert parse_utc("2026-12-24T12:00:00") == datetime(2026, 12, 24, 12, tzinfo=UTC)


def test_an_offset_timestamp_is_normalised_to_utc():
    assert parse_utc("2026-12-24T20:00:00+08:00") == datetime(2026, 12, 24, 12, tzinfo=UTC)


@pytest.mark.parametrize("value", [None, "", "not a date", 5])
def test_an_unparseable_value_is_none(value):
    assert parse_utc(value) is None
