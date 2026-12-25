"""Safe parsing helpers for frontmatter values."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def safe_int(value, default: int = 0) -> int:
    """Safely convert a value to int, returning *default* on failure.

    Handles None, non-numeric strings (e.g. ``importance: high``), floats,
    non-finite numbers, and any other type that ``int()`` would reject.
    """
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return default


def parse_utc(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp to an aware UTC datetime, or None.

    A value with no timezone is read as UTC: Pyrite stores timestamps in UTC,
    and a naive datetime cannot be compared with ``datetime.now(UTC)``.
    """
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
