"""One declaration per bounded argument, for every surface (#2046).

**Alpha** plugin-facing API (ADR-0040, maintainer decision 2026-12-02): an
extension may import this module to declare the bounds of its own CLI options
and MCP tool arguments; the names and fields may change before the plugin
contract freezes.

A bounded argument is one whose accepted values are limited: a numeric range,
a closed choice set, a value format, a string length or a list's item count.
The same argument usually reaches one operation through several surfaces (CLI,
MCP, REST). Each surface used to declare the bound itself, so a limit added in
one place was missing in the others. Now:

- the bound is declared **once**, as an :class:`Arg` here (or, for a plugin's
  own arguments, in the plugin, built from :class:`Arg`);
- each surface **derives** its native declaration from the entry:
  :meth:`Arg.json_schema` for MCP's ``inputSchema``,
  ``pyrite.server.arguments.query_bounds`` / ``choice_type`` for pydantic and
  FastAPI, ``pyrite.cli.arguments.typer_bounds`` for ``typer.Option``;
- each surface keeps its **own refusal**: click's usage error (exit 2), the MCP
  SDK's schema check, FastAPI's 422. This module refuses nothing at run time.

**Per-surface values.** One value everywhere is the default, but a surface may
differ on purpose (ADR-0034: the CLI is complete by default, MCP reads are
bounded; P10: each surface serves its own primary user). The difference is
written in the same entry, ``per_surface={"cli": {"max": ...}}``, with ``why``
saying the reason, so it is visible and reviewed rather than accidental. An
override value of ``None`` means "no such bound on that surface".

``tests/test_argument_bounds_have_one_source.py`` fails when a surface writes a
bound keyword of its own instead of deriving it. The import-free core: this
module imports neither typer nor fastapi, so every layer may use it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, fields
from types import MappingProxyType
from typing import Any

__all__ = [
    "QA_SEVERITY",
    "ROW_COUNT_MAX",
    "SEARCH_LIMIT",
    "SEARCH_OFFSET",
    "LINK_ORIGIN",
    "SURFACES",
    "EXPORT_BUNDLE",
    "EXPORT_SOURCES",
    "SKILL_TARGET",
    "SOCIAL_VOTE_DIRECTION",
    "SW_BACKLOG_GROUP_BY",
    "SW_BACKLOG_SORT",
    "WIKI_REVIEW_ACTION",
    "Arg",
    "Bounds",
]

#: The surfaces an argument can reach, the keys ``per_surface`` accepts.
SURFACES: tuple[str, ...] = ("cli", "mcp", "rest")

#: SQLite's 64-bit signed integer maximum (2**63 - 1). Not a user-facing
#: limit: the largest row count or offset the index can be asked for without
#: an overflow error (#1800). The CLI's limits and offsets stop here, because
#: the CLI is complete by default (ADR-0034).
ROW_COUNT_MAX: int = 9223372036854775807


@dataclass(frozen=True)
class Bounds:
    """The bounds one surface applies to an argument: :meth:`Arg.on`'s answer.

    ``None`` is "no such bound". ``min``/``max`` are inclusive. ``choices`` is a
    closed set and excludes the numeric and format bounds. ``pattern`` is a
    regular expression the whole value must match (anchor it). ``min_length``
    and ``max_length`` bound a string's length, ``max_items`` a list's size.
    """

    min: int | float | None = None
    max: int | float | None = None
    choices: tuple[str, ...] | None = None
    pattern: str | None = None
    min_length: int | None = None
    max_length: int | None = None
    max_items: int | None = None

    def __post_init__(self) -> None:
        problem = _problem({name: getattr(self, name) for name in _BOUND_NAMES})
        if problem:
            raise ValueError(problem)


_BOUND_NAMES: frozenset[str] = frozenset(f.name for f in fields(Bounds))


@dataclass(frozen=True, eq=False)
class Arg:
    """One bounded argument: its shared bounds and any per-surface values.

    ``name`` says what it is in words (it appears in errors about the entry,
    never to a caller). The bound fields are :class:`Bounds`' fields.
    ``per_surface`` maps a surface (:data:`SURFACES`) to the bounds that differ
    there; ``why`` is required with it. An inconsistent entry raises
    ``ValueError`` when it is declared, at import, not when a caller sends a
    value.
    """

    name: str
    min: int | float | None = None
    max: int | float | None = None
    choices: Iterable[str] | None = None
    pattern: str | None = None
    min_length: int | None = None
    max_length: int | None = None
    max_items: int | None = None
    per_surface: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    why: str = ""

    def __post_init__(self) -> None:
        if self.choices is not None:
            object.__setattr__(self, "choices", tuple(self.choices))
        for surface, overrides in self.per_surface.items():
            if surface not in SURFACES:
                raise ValueError(
                    f"Arg {self.name!r}: per_surface names surface {surface!r}; "
                    f"the surfaces are {', '.join(SURFACES)}"
                )
            unknown = set(overrides) - _BOUND_NAMES
            if unknown:
                raise ValueError(
                    f"Arg {self.name!r}: per_surface[{surface!r}] names "
                    f"{', '.join(sorted(unknown))}, not a bound; the bounds are "
                    f"{', '.join(sorted(_BOUND_NAMES))}"
                )
        if self.per_surface and not self.why.strip():
            raise ValueError(
                f"Arg {self.name!r}: a per_surface value needs `why`, the reason this "
                "surface differs (ADR-0034, P10), so the difference is reviewed"
            )
        frozen = {s: MappingProxyType(dict(o)) for s, o in self.per_surface.items()}
        object.__setattr__(self, "per_surface", MappingProxyType(frozen))
        # Resolve every surface now: an inconsistent entry fails at declaration,
        # with the entry and surface named.
        for surface in SURFACES:
            problem = _problem(self._resolved(surface))
            if problem:
                raise ValueError(f"Arg {self.name!r} on {surface}: {problem}")

    def _resolved(self, surface: str) -> dict[str, Any]:
        values = {name: getattr(self, name) for name in _BOUND_NAMES}
        values.update(self.per_surface.get(surface, {}))
        if values["choices"] is not None:
            values["choices"] = tuple(values["choices"])
        return values

    def on(self, surface: str) -> Bounds:
        """The bounds ``surface`` applies: the shared ones, with its overrides."""
        if surface not in SURFACES:
            raise ValueError(f"unknown surface {surface!r}; the surfaces are {', '.join(SURFACES)}")
        return Bounds(**self._resolved(surface))

    def json_schema(self, surface: str = "mcp") -> dict[str, Any]:
        """JSON Schema keywords for ``surface``'s bounds, to splat into a property.

        ``{"type": "integer", **SEARCH_LIMIT.json_schema("mcp"), "description": ...}``.
        A fresh dict each call; an unbounded argument gives ``{}``.
        """
        bounds = self.on(surface)
        schema: dict[str, Any] = {}
        if bounds.min is not None:
            schema["minimum"] = bounds.min
        if bounds.max is not None:
            schema["maximum"] = bounds.max
        if bounds.choices is not None:
            schema["enum"] = list(bounds.choices)
        if bounds.pattern is not None:
            schema["pattern"] = bounds.pattern
        if bounds.min_length is not None:
            schema["minLength"] = bounds.min_length
        if bounds.max_length is not None:
            schema["maxLength"] = bounds.max_length
        if bounds.max_items is not None:
            schema["maxItems"] = bounds.max_items
        return schema


def _problem(b: Mapping[str, Any]) -> str | None:
    """Why no value could satisfy these bounds, or they mix incompatible kinds;
    ``None`` when they are consistent. The text is this module's own."""
    for name in ("min", "max"):
        value = b[name]
        if value is not None and (isinstance(value, bool) or not isinstance(value, int | float)):
            return f"{name} must be a number, got {value!r}"
    for name in ("min_length", "max_length", "max_items"):
        value = b[name]
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            return f"{name} must be a whole number of 0 or more, got {value!r}"
    if b["min"] is not None and b["max"] is not None and b["min"] > b["max"]:
        return f"min {b['min']} is above max {b['max']}"
    if (
        b["min_length"] is not None
        and b["max_length"] is not None
        and b["min_length"] > b["max_length"]
    ):
        return f"min_length {b['min_length']} is above max_length {b['max_length']}"
    if b["choices"] is not None:
        if not b["choices"] or not all(isinstance(c, str) for c in b["choices"]):
            return "choices must be a non-empty collection of strings"
        mixed = [
            n for n in ("min", "max", "pattern", "min_length", "max_length") if b[n] is not None
        ]
        if mixed:
            return f"choices is a closed set; it cannot be combined with {', '.join(mixed)}"
    if b["max_items"] is not None:
        mixed = [n for n in ("pattern", "min_length", "max_length") if b[n] is not None]
        if mixed:
            return f"max_items bounds a list; it cannot be combined with {', '.join(mixed)}"
    if b["pattern"] is not None:
        try:
            re.compile(b["pattern"])
        except re.error:
            return f"pattern {b['pattern']!r} is not a regular expression"
    return None


# --- The entries --------------------------------------------------------------
# Declare a bounded argument here once; a #2046 slice migrates a surface's own
# declaration to it and removes that site from the guard's ALLOWLIST.

#: ``limit`` of a search: CLI ``pyrite search --limit``, REST ``GET /search``,
#: MCP ``kb_search``.
SEARCH_LIMIT = Arg(
    "search limit",
    min=1,
    max=100,
    per_surface={
        "cli": {"max": ROW_COUNT_MAX},
        "mcp": {"min": None, "max": None},
    },
    why=(
        "REST pages at most 100 results. The CLI is complete by default "
        "(ADR-0034), so it stops only at the index's integer maximum. MCP's "
        "schema declares no bound yet, but MCP is not unbounded: "
        "SearchService.search refuses a limit below 1 on every surface, and on "
        "MCP that is the only refusal; #2046 slice (g) decides MCP's cap. These are the "
        "values each surface had before #2046, kept so slice 0 changes no "
        "behaviour."
    ),
)

#: ``offset`` of a search: CLI ``pyrite search --offset``, REST ``GET /search``,
#: MCP ``kb_search``. One range on every surface: a page cannot start before the
#: first row. The CLI stops at the index's integer maximum, as ``SEARCH_LIMIT`` does.
SEARCH_OFFSET = Arg(
    "search offset",
    min=0,
    per_surface={"cli": {"max": ROW_COUNT_MAX}},
    why=(
        "A search page starts at a row, and the first row is 0, so no surface "
        "takes a negative offset (#1986). REST and MCP declare no upper bound, "
        "as nothing past the last row is an error: that page is empty. The CLI "
        "stops at the index's integer maximum, as the CLI's limit does."
    ),
)

#: Which edges a read of links counts (ADR-0056 D19): CLI ``backlinks --origin``,
#: MCP ``kb_backlinks``, REST ``GET /graph``.
LINK_ORIGIN = Arg("link origin", choices=("wikilink", "all"))

#: ``sort`` of the software backlog: CLI ``pyrite sw backlog --sort``, MCP
#: ``sw_backlog``.
SW_BACKLOG_SORT = Arg("software backlog sort order", choices=("priority", "rank", "created"))

#: ``group_by`` of the software backlog: CLI ``pyrite sw backlog --group-by``,
#: MCP ``sw_backlog``.
SW_BACKLOG_GROUP_BY = Arg("software backlog grouping", choices=("epic",))

#: ``action`` of an article review: CLI ``pyrite wiki review``.
WIKI_REVIEW_ACTION = Arg("review action", choices=("approve", "reject", "comment"))

#: ``direction`` of a vote: CLI ``pyrite social vote``.
SOCIAL_VOTE_DIRECTION = Arg("vote direction", choices=("up", "down"))

#: ``--bundle`` of a collection export: CLI ``pyrite export collection``. The words
#: are the values of ``BundleStrategy`` (``pyrite.renderers.notebooklm``).
EXPORT_BUNDLE = Arg("export bundle strategy", choices=("auto", "none", "by-type", "single"))

#: ``--sources`` of a collection export: CLI ``pyrite export collection``. The words
#: are the values of ``SourceMode`` (``pyrite.renderers.notebooklm``).
EXPORT_SOURCES = Arg("export source mode", choices=("public", "full", "redact"))

#: ``--target`` of a project skill installation: CLI ``pyrite skill install``.
SKILL_TARGET = Arg("coding agent", choices=("pi",))

#: ``severity`` of QA validation, the least severe issue that counts: CLI
#: ``pyrite qa validate --severity`` and ``pyrite ci --severity``, MCP
#: ``kb_qa_validate``. Matched as written: ``ERROR`` is refused, not folded to
#: ``error`` (#2301).
QA_SEVERITY = Arg("QA severity", choices=("error", "warning", "info"))
