"""Derive a REST parameter's bounds from the argument spec (#2046).

``limit: int = Query(20, **query_bounds(SEARCH_LIMIT))``; for a closed choice
set, annotate with ``choice_type(ARG)``. The spec is ``pyrite/arguments.py``;
this adapter only translates an entry's REST bounds (``Arg.on("rest")``) into
pydantic's and FastAPI's keywords, so an out-of-range value gets FastAPI's
validation refusal, unchanged (``docs/json-contracts.md``).

``tests/test_argument_bounds_have_one_source.py`` does not scan this file: it is
where ``ge``/``le``/``pattern``/``Literal`` are meant to be written.
"""

from __future__ import annotations

from typing import Any, Literal

from ..arguments import Arg

__all__ = ["choice_type", "query_bounds"]


def query_bounds(arg: Arg) -> dict[str, Any]:
    """``Query`` / ``Path`` / ``Field`` keywords for ``arg``'s REST bounds.

    A range gives ``ge``/``le``; a format ``pattern``; a string length
    ``min_length``/``max_length``; a list's item count ``max_length`` (pydantic
    2 bounds a sequence's length with the same keyword). A choice set is a type,
    not a keyword: it raises, pointing at :func:`choice_type`.
    """
    bounds = arg.on("rest")
    if bounds.choices is not None:
        raise ValueError(
            f"Arg {arg.name!r} is a choice set: annotate the parameter with "
            "choice_type(arg) instead of query_bounds(arg)"
        )
    kwargs: dict[str, Any] = {}
    if bounds.min is not None:
        kwargs["ge"] = bounds.min
    if bounds.max is not None:
        kwargs["le"] = bounds.max
    if bounds.pattern is not None:
        kwargs["pattern"] = bounds.pattern
    if bounds.min_length is not None:
        kwargs["min_length"] = bounds.min_length
    if bounds.max_length is not None:
        kwargs["max_length"] = bounds.max_length
    if bounds.max_items is not None:
        kwargs["max_length"] = bounds.max_items
    return kwargs


def choice_type(arg: Arg) -> Any:
    """``Literal[...]`` of ``arg``'s REST choices, for a parameter annotation."""
    bounds = arg.on("rest")
    if bounds.choices is None:
        raise ValueError(f"Arg {arg.name!r} has no choices; use query_bounds(arg)")
    return Literal[bounds.choices]  # type: ignore[valid-type]
