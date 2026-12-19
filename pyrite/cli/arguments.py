"""Derive a CLI option's bounds from the argument spec (#2046).

``typer.Option(20, "--limit", "-n", **typer_bounds(SEARCH_LIMIT), help=...)``.
The spec is ``pyrite/arguments.py``; this adapter only translates an entry's
CLI bounds (``Arg.on("cli")``) into typer's keywords, so click refuses an
out-of-range value as a usage error (exit 2, ADR-0046) before any code runs.

**Alpha** plugin-facing API (ADR-0040), with ``pyrite.arguments``.

``tests/test_argument_bounds_have_one_source.py`` does not scan this file: it is
where typer's ``min``/``max`` and the refusing ``parser`` are meant to be written.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import typer

from ..arguments import Arg, Bounds

__all__ = ["typer_bounds"]


def _parser(bounds: Bounds) -> Callable[[str], str]:
    """A typer ``parser`` that refuses a value outside ``bounds`` with
    ``typer.BadParameter``, which click reports as a usage error (exit 2).

    Typer vendors its own click, so a type built from the ``click`` package
    would raise an exception Typer does not recognise (exit 1); ``parser`` and
    ``typer.BadParameter`` are Typer's public way to the same refusal.
    """

    def parse(value: str) -> str:
        text = value if isinstance(value, str) else str(value)
        if bounds.choices is not None and text not in bounds.choices:
            raise typer.BadParameter(f"{text!r} is not one of {', '.join(bounds.choices)}")
        if bounds.pattern is not None and re.fullmatch(bounds.pattern, text) is None:
            raise typer.BadParameter(f"{text!r} does not match the format {bounds.pattern}")
        if bounds.min_length is not None and len(text) < bounds.min_length:
            raise typer.BadParameter(f"{text!r} is shorter than {bounds.min_length} characters")
        if bounds.max_length is not None and len(text) > bounds.max_length:
            raise typer.BadParameter(f"{text!r} is longer than {bounds.max_length} characters")
        return text

    return parse


def typer_bounds(arg: Arg) -> dict[str, Any]:
    """``typer.Option`` / ``typer.Argument`` keywords for ``arg``'s CLI bounds.

    A range gives ``min``/``max`` (typer builds a click IntRange or FloatRange
    that refuses, never clamps). A choice set, a format or a length gives a
    ``parser`` that refuses a value outside it; a choice set also gives a
    ``metavar`` listing the choices for ``--help``. An unbounded argument gives
    ``{}``.

    An item count (``max_items``) has no typer keyword; a CLI value for it
    raises ``ValueError`` until an adapter for repeated options exists. Set the
    CLI's value to ``None`` in ``per_surface`` when the CLI does not bound it.
    """
    bounds = arg.on("cli")
    if bounds.max_items is not None:
        raise ValueError(
            f"Arg {arg.name!r}: max_items has no CLI derivation yet; set "
            'per_surface={"cli": {"max_items": None}} or add one here'
        )
    kwargs: dict[str, Any] = {}
    if bounds.min is not None:
        kwargs["min"] = bounds.min
    if bounds.max is not None:
        kwargs["max"] = bounds.max
    if (bounds.choices, bounds.pattern, bounds.min_length, bounds.max_length) != (None,) * 4:
        kwargs["parser"] = _parser(bounds)
    if bounds.choices is not None:
        kwargs["metavar"] = "[" + "|".join(bounds.choices) + "]"
    return kwargs
