"""How an entry's ``_schema_version`` is read: one rule for every reader.

``schema migrate`` and ``qa validate`` both read the value from an entry's
frontmatter. Only an ``int`` that is not a ``bool`` is a schema version; a
quoted ``"2"``, a float, ``true`` or a list is a problem to report on that
entry, never a value to coerce (``int("2")``, ``int(2.9)``, ``int(True)``) and
never a crash.
"""

from __future__ import annotations

from typing import Any


def schema_version_problem(raw: Any) -> str | None:
    """The reason ``raw`` is not a usable ``_schema_version``, or ``None`` when it is."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        return f"invalid _schema_version: {raw!r}"
    return None
