"""Every numeric CLI option declares its range where it is declared (#1541).

The property: every ``int`` or ``float`` option or argument of every registered
command has ``min`` or ``max`` on it (so click refuses an out-of-range value as a
usage error, exit 2, before any code runs), or sits on the reviewed ``UNBOUNDED``
list with the reason no range makes sense, or on the seeded ``NOT_YET`` list, which may only
shrink: ``scripts/check_ratchets_only_shrink.py`` refuses an added row in CI unless a
commit carries ``Ratchet-raise: NOT_YET <reason>``. A new numeric option without a
range fails here.

The list of commands is the registry, not a scan of the source: the click tree
Typer builds from the three root apps, extension groups included, through the
walk the other CLI structure tests use (``_commands``, ``outcome_walk.leaves``).
The checker takes any such mapping, so the planted tests below point it at a
small app built in the test.

What counts: Click's INT, FLOAT, IntRange and FloatRange, or Typer 0.29's
int and float annotations (so ``Optional[int]``, ``int | None``, ``Annotated[int, typer.Option()]``,
``list[int]`` and the members of a ``tuple[int, int]`` are all seen). Bounded means
a Range whose type REFUSES a value just outside each declared bound (#1541: "Typer
refuses an out-of-range value as a usage error"). One exclusion: a ``count=True`` option
(``-v -v``). Typer gives it a plain INT type, but the user types no number: the
value is how many times the flag was repeated and cannot be out of range.

What decides whether a Range refuses (locked click 8.5.0, ``_NumberRangeBase``;
Typer exposes only ``min``, ``max`` and ``clamp``, a hand-built click type all five):
``min`` and ``max``: a declared bound, none declared means unbounded; ``min_open``
and ``max_open``: the bound itself is outside, so it is the value probed; ``clamp``:
``convert`` returns the bound instead of failing, so the type does not refuse and
the option is NOT bounded (the FIX says to drop ``clamp=True``). Nothing else in
click's range types affects refusal. The check is behavioural, not an attribute
scan: for each declared bound the parameter's own converter is called on a value
just outside it (int: one step; float: ``math.nextafter``). Click rejects with
``BadParameter``; Typer 0.29's leaf validator raises ``ValidationError``. Where no value can be stepped to (an infinite bound) the
declared attribute stands. Limit: a hand-written type that subclasses a known
non-numeric one (a ``StringParamType`` whose ``convert`` returns an int) is classified
by its base class and counted non-numeric.

Typer 0.29 uses the private ``typer._adapters.build_leaf_adapter``; if that
API moves, the guard errors so the compatibility code can be updated.

Where a parameter can be declared between a root and a leaf, and what the walk
(``every_command``: roots, every group at every depth, every leaf, hidden ones
included) does with each; "planted" means a test below goes red without it:

- a root's own options (``--verbose``): seen, planted (``..._on_the_root_group``);
- a group's callback, three ways (``@sub.callback()``, ``add_typer(callback=)``,
  two groups deep): seen, planted;
- a leaf, hidden or not, with a hidden or envvar-fed option: seen, planted (an
  envvar-only option cannot occur: click and Typer always give an option a flag);
- a ``click.Command``/``click.Group`` grafted on without Typer: seen, planted;
- ``typer.Context`` and ``--help`` are not parameters of a user's value.

Ways Typer hands click a number: ``int``/``float``, ``Optional``, ``| None``,
``Annotated``, ``list[...]`` (``multiple``), ``tuple[...]`` (a mixed tuple is
numeric, and bounded only if every numeric member is): seen, planted. ``min=``
and ``max=``: a Range. ``count=True``: excluded, see above. ``parser=``:
a custom parser controls coercion, so the checker flags it as unknown. Unknown
parameters require a reviewed row in ``UNCLASSIFIED``. An ``Enum`` (an int-valued one too) is a ``Choice`` of text:
a closed set, not a range. Any click type outside the known numeric and
non-numeric ones is "unknown" and refused the same way.
"""

from __future__ import annotations

import inspect
import math
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from io import IOBase
from pathlib import Path
from typing import Annotated, Literal, Optional, get_args, get_origin
from uuid import UUID

import pytest
import typer
from pydantic import ValidationError
from typer.models import ParameterInfo
from typer.testing import CliRunner

from tests.cli_help import plain
from tests.outcome_walk import root_app

sys.path.insert(0, str(Path(__file__).parent))
from test_requested_effect_exit_code import _commands  # noqa: E402

ROOTS = ("pyrite", "pyrite-read", "pyrite-admin")

_INT = "IntParamType"
_FLOAT = "FloatParamType"


@dataclass(frozen=True)
class NumericParam:
    command: str
    name: str
    kind: str  # "int" or "float"
    bounded: bool
    clamps: bool = False

    @property
    def row(self) -> tuple[str, str]:
        return (self.command, self.name)


def _class_names(obj) -> set[str]:
    return {k.__name__ for k in type(obj).__mro__}


#: Click types whose values are not numbers, so no range applies. Anything not here
#: and not INT/FLOAT is "unknown" (see ``unclassified_params``). ``TyperPath`` is Typer's own
#: path type; an int-valued ``Enum`` reaches click as a ``Choice`` of text.
_NOT_NUMERIC = {
    "StringParamType",
    "BoolParamType",
    "Choice",
    "Path",
    "TyperPath",
    "File",
    "DateTime",
    "UUIDParamType",
    "UnprocessedParamType",
}


def _members(click_type) -> list:
    """The leaf types inside a parameter type (a tuple type has several)."""
    members = getattr(click_type, "types", None)
    if members is not None:
        return [m for t in members for m in _members(t)]
    return [click_type]


@dataclass(frozen=True)
class TyperNumber:
    """One numeric leaf of a Typer 0.29 parameter."""

    annotation: type
    parameter_info: ParameterInfo

    @property
    def min(self):
        return self.parameter_info.min

    @property
    def max(self):
        return self.parameter_info.max

    @property
    def clamp(self):
        return self.parameter_info.clamp

    def convert(self, value, _param, _ctx):
        # The same leaf adapter Typer uses inside its scalar, list and tuple
        # parsers. Probe the leaf without running a CLI callback.
        from typer._adapters import build_leaf_adapter

        return build_leaf_adapter(self.annotation, self.parameter_info).validate_python(value)


def _typer_members(annotation, info) -> list:
    """Return numeric leaves and unrecognized annotations, omitting known text shapes."""
    origin = get_origin(annotation)
    if origin in (list, tuple):
        return [member for arg in get_args(annotation) for member in _typer_members(arg, info)]
    if info.parser is not None:
        return [info.parser]
    if annotation in (int, float):
        return [TyperNumber(annotation, info)]
    if origin is Literal or (
        isinstance(annotation, type)
        and issubclass(annotation, (str, bool, Enum, Path, IOBase, datetime, UUID))
    ):
        return []
    return [annotation]


def _parameter_members(param) -> list:
    """Click's types through Typer 0.27, or Typer's own coercion leaves from 0.29."""
    if hasattr(param, "type"):
        return _members(param.type)
    descriptor = param.type_descriptor
    return _typer_members(descriptor.annotation, descriptor.parameter_info)


def _numeric_kind(member) -> str | None:
    if isinstance(member, TyperNumber):
        return member.annotation.__name__
    names = _class_names(member)
    if _INT in names:
        return "int"
    if _FLOAT in names:
        return "float"
    return None


def _is_unknown(member) -> bool:
    return _numeric_kind(member) is None and not (_class_names(member) & _NOT_NUMERIC)


def _refuses(click_type, value) -> bool:
    """Check the parser's own conversion without running a CLI callback."""
    try:
        click_type.convert(value, None, None)
    except Exception as exc:
        if "BadParameter" in _class_names(exc) or (
            isinstance(click_type, TyperNumber) and isinstance(exc, ValidationError)
        ):
            return True
        raise
    return False


def _just_outside(member, bound, direction: int):
    """A value just outside ``bound`` (``direction`` -1 below, +1 above), or None
    when none can be stepped to (an infinite bound)."""
    if getattr(member, "min_open" if direction < 0 else "max_open", False):
        return bound  # an open bound excludes itself
    if _numeric_kind(member) == "int":
        return bound + direction
    stepped = math.nextafter(bound, direction * math.inf)
    return None if stepped == bound else stepped


def _refuses_outside_its_bounds(member) -> bool:
    """Bounded means refused: a declared bound whose just-outside value ``convert``
    refuses. ``clamp=True`` converts it instead, so it is not bounded. Where no value
    can be stepped to (an infinite bound) the declared attribute stands."""
    declared = [
        (b, d)
        for b, d in ((getattr(member, "min", None), -1), (getattr(member, "max", None), 1))
        if b is not None
    ]
    if not declared:
        return False
    for bound, direction in declared:
        probe = _just_outside(member, bound, direction)
        if probe is not None and not _refuses(member, probe):
            return False
    return True


def numeric_params(commands: Mapping[str, object]) -> list[NumericParam]:
    """Every numeric parameter of the given click commands (path -> command)."""
    found = []
    for path, cmd in commands.items():
        for param in getattr(cmd, "params", ()):
            if getattr(param, "count", False):
                continue
            members = [m for m in _parameter_members(param) if _numeric_kind(m)]
            if not members:
                continue
            bounded = all(_refuses_outside_its_bounds(m) for m in members)
            clamps = any(getattr(m, "clamp", False) for m in members)
            kind = _numeric_kind(members[0])
            assert kind is not None
            found.append(NumericParam(path, param.name, kind, bounded, clamps))
    return found


@dataclass(frozen=True)
class Unclassified:
    command: str
    name: str
    type_name: str

    @property
    def row(self) -> tuple[str, str]:
        return (self.command, self.name)


def unclassified_params(commands: Mapping[str, object]) -> list[Unclassified]:
    """Parameters with an unknown type or custom coercion, such as ``parser=``."""
    found = []
    for path, cmd in commands.items():
        for param in getattr(cmd, "params", ()):
            if getattr(param, "count", False):
                continue
            for member in _parameter_members(param):
                if _is_unknown(member):
                    type_name = getattr(member, "__name__", type(member).__name__)
                    found.append(Unclassified(path, param.name, type_name))
                    break
    return found


def every_command(roots: Mapping[str, object]) -> dict[str, object]:
    """Every node of the click trees under ``roots`` (name -> click command): the
    roots, every group at every depth, and every leaf. ``outcome_walk.leaves`` yields
    leaves only, which is why a group's own callback options were invisible."""
    found: dict[str, object] = {}

    def walk(cmd, path: tuple[str, ...]) -> None:
        found[" ".join(path)] = cmd
        if hasattr(cmd, "list_commands"):  # Typer vendors click: no isinstance
            ctx = cmd.make_context(path[-1], [], resilient_parsing=True)
            for name in cmd.list_commands(ctx):
                walk(cmd.get_command(ctx, name), (*path, name))

    for prog, root in roots.items():
        walk(root, (prog,))
    return found


def commands_of(app: typer.Typer, prog: str = "app") -> dict[str, object]:
    """The mapping ``registry()`` gives for the real roots, for a small app."""
    return every_command({prog: typer.main.get_command(app)})


def registry() -> dict[str, object]:
    """Every command of the three roots, groups and leaves, with their options."""
    return every_command({prog: typer.main.get_command(root_app(prog)) for prog in ROOTS})


# --------------------------------------------------------------------------
# The lists
# --------------------------------------------------------------------------

#: (command path, parameter name) -> why no range makes sense. A row is added
#: only with a true reason, never to make the test pass. Empty today.
UNBOUNDED: dict[tuple[str, str], str] = {}

#: (command path, parameter name) -> why the checker cannot classify the type (a
#: ``parser=`` option) and why that is safe. Rows: `qa duplicates --threshold`, and
#: `create`/`update --field`, `update --append`/`--remove`, `kb meta propose --format`,
#: `task list --status`, `sw backlog --sort`/`--group-by`, `wiki review <action>`,
#: `social vote <direction>`, `export collection --bundle`/`--sources`, `skill install --target`
#: and `qa validate`/`ci --severity`, which are text, never a number.
_FIELD_TEXT = (
    "a key=value text option, never a number; its ``parser=`` function returns the "
    "text unchanged and refuses `tags=...` at parse time (usage error, exit 2, #1502)"
)
_ITEM_TEXT = (
    "a key=value text option, never a number; its ``parser=`` function returns the "
    "text unchanged and refuses a comma in `tags=...` at parse time (usage error, "
    "exit 2, #1502)"
)
_SEVERITY_TEXT = (
    "a QA severity, text, never a number; its ``parser=`` function, from "
    "``typer_bounds(QA_SEVERITY)``, returns error, warning or info unchanged and "
    "refuses any other at parse time (usage error, exit 2, #2301)"
)
_ORIGIN_TEXT = (
    "which links count, text, never a number; its ``parser=`` function, from "
    "``typer_bounds(LINK_ORIGIN)``, returns a declared choice unchanged and refuses any "
    "other at parse time (usage error, exit 2)"
)
UNCLASSIFIED: dict[tuple[str, str], str] = {
    ("pyrite qa duplicates", "threshold"): (
        "a click float range accepts NaN; its ``parser=`` function refuses a non-finite or "
        "out-of-range value at parse time (usage error, exit 2); to be replaced by the "
        "shared finite-float type tracked on #1541"
    ),
    ("pyrite create", "field"): _FIELD_TEXT,
    ("pyrite update", "field"): _FIELD_TEXT,
    ("pyrite update", "append"): _ITEM_TEXT,
    ("pyrite update", "remove"): _ITEM_TEXT,
    ("pyrite kb meta propose", "output_format"): (
        "a text format name. The parser maps text to rich before the shared format check."
    ),
    ("pyrite skill install", "target"): (
        "a coding agent name, text, never a number; ``typer_bounds(SKILL_TARGET)`` "
        "accepts pi and refuses any other value at parse time (usage error, exit 2, #2613)"
    ),
    ("pyrite task list", "status"): (
        "a task status, text, never a number; its ``parser=`` function returns a status "
        "in TASK_STATUSES unchanged and refuses any other at parse time (usage error, "
        "exit 2, #2018)"
    ),
    ("pyrite sw backlog", "sort"): (
        "a sort order, text, never a number; its ``parser=`` function (``typer_bounds`` of "
        "SW_BACKLOG_SORT) returns a declared choice unchanged and refuses any other at "
        "parse time (usage error, exit 2, #2302)"
    ),
    ("pyrite sw backlog", "group_by"): (
        "a grouping, text, never a number; its ``parser=`` function (``typer_bounds`` of "
        "SW_BACKLOG_GROUP_BY) returns a declared choice unchanged and refuses any other at "
        "parse time (usage error, exit 2, #2302)"
    ),
    ("pyrite wiki review", "action"): (
        "a review action, text, never a number; its ``parser=`` function (``typer_bounds`` of "
        "WIKI_REVIEW_ACTION) returns a declared choice unchanged and refuses any other at "
        "parse time (usage error, exit 2, #2321)"
    ),
    ("pyrite social vote", "direction"): (
        "a vote direction, text, never a number; its ``parser=`` function (``typer_bounds`` of "
        "SOCIAL_VOTE_DIRECTION) returns a declared choice unchanged and refuses any other at "
        "parse time (usage error, exit 2, #2321)"
    ),
    ("pyrite export collection", "bundle"): (
        "a bundle strategy, text, never a number; its ``parser=`` function (``typer_bounds`` of "
        "EXPORT_BUNDLE) returns a declared choice unchanged and refuses any other at "
        "parse time (usage error, exit 2, #2321)"
    ),
    ("pyrite export collection", "sources"): (
        "a source mode, text, never a number; its ``parser=`` function (``typer_bounds`` of "
        "EXPORT_SOURCES) returns a declared choice unchanged and refuses any other at "
        "parse time (usage error, exit 2, #2321)"
    ),
    ("pyrite qa validate", "severity"): _SEVERITY_TEXT,
    ("pyrite ci", "severity"): _SEVERITY_TEXT,
    ("pyrite backlinks", "origin"): _ORIGIN_TEXT,
}

#: #1541: unbounded on ``dev`` today, grouped by the module that declares them.
#: Each module is a good first issue: add the range where the option is
#: declared and delete its rows here (``test_listed_rows_are_not_stale`` requires
#: it). Nothing else needs editing: this list is its own pin.
#:
#: It may shrink and never grow. Growth is refused on the diff, not by a count:
#: ``scripts/check_ratchets_only_shrink.py --range BASE HEAD`` (a CI step) fails a
#: pull request that adds a row unless one of its commits carries the trailer
#: ``Ratchet-raise: NOT_YET <reason>``.
#:
#: Layout, so that two pull requests that remove different rows never touch the
#: same line: one row per line, and a line holding only ``#`` between module
#: groups (``ruff format`` deletes a blank line here and keeps this one). Delete
#: a group's comment line and rows and leave the separators: an unchanged line
#: then stands between your hunk and the next group's, so the two merge.
#:
#: The ``pyrite-read`` rows are the same declarations as their ``pyrite`` twins,
#: except ``timeline``: a second copy in read_cli.py.
NOT_YET: set[tuple[str, str]] = {
    #
    # pyrite/cli/browse_commands.py
    #
    #
    # pyrite/cli/collection_commands.py
    #
    #
    # pyrite/cli/link_commands.py
    ("pyrite links batch-suggest", "limit_per_entry"),
    ("pyrite links orphans", "min_importance"),
    #
}

FIX = "declare min= or max= in the option where it is declared, see #1541"


# --------------------------------------------------------------------------
# The real registry
# --------------------------------------------------------------------------


def test_the_walk_reaches_the_core_and_every_extension():
    """CI installs all five extensions; a walk without one would shrink silently
    and the stale-row test would then fail for the wrong reason. Say it here."""
    commands = registry()
    for expected in (
        "pyrite search",
        "pyrite-read search",
        "pyrite sw backlog",
        "pyrite investigation timeline",
        "pyrite wiki stubs",
        "pyrite social top",
        "pyrite zettel new",
    ):
        assert expected in commands, (
            f"{expected!r} is not in the registry: is its extension installed in this "
            "environment? (the ratchet needs all five, as CI has)"
        )
    params = numeric_params(commands)
    assert len(params) >= 50, f"the walk saw only {len(params)} numeric parameters"
    assert any(p.bounded for p in params) and any(not p.bounded for p in params)


def test_the_walk_sees_the_same_leaves_as_the_other_cli_structure_tests():
    """``registry()`` also holds the groups; its leaves must be exactly the
    commands ``_commands()`` (the walk the other tests share) finds."""
    leaves_here = {name for name, cmd in registry().items() if not hasattr(cmd, "list_commands")}
    assert leaves_here == set(_commands())


def test_every_parameter_type_is_classified_or_listed():
    """A parameter the checker cannot classify (``parser=``, ``click_type=``, a
    custom ``click.ParamType``) may hide a number or a range from it: refused unless
    on UNCLASSIFIED with a reason. Declare the option with a plain Python type
    (``int``, ``float``, ``min=``, ``max=``) instead, see #1541."""
    offenders = [u for u in unclassified_params(registry()) if u.row not in UNCLASSIFIED]
    assert not offenders, "\n".join(
        f"`{u.command}` option/argument `{u.name}` has click type {u.type_name}, which the "
        f"range check cannot classify: use a plain int/float with min= or max=, see #1541"
        for u in offenders
    )


def test_every_numeric_option_declares_a_range_or_is_listed():
    offenders = [
        p
        for p in numeric_params(registry())
        if not p.bounded and p.row not in UNBOUNDED and p.row not in NOT_YET
    ]
    assert not offenders, "\n".join(
        f"`{p.command}` option/argument `{p.name}` ({p.kind}) has a range with clamp=True, "
        "which changes an out-of-range value without a word instead of refusing it: "
        "drop clamp=True, see #1541"
        if p.clamps
        else f"`{p.command}` option/argument `{p.name}` ({p.kind}) declares no min or max: {FIX}"
        for p in offenders
    )


def test_listed_rows_are_not_stale():
    """A fix must delete its row: a row naming a command or parameter that is gone,
    or one that is now bounded, fails."""
    by_row = {p.row: p for p in numeric_params(registry())}
    problems = []
    for label, rows in (("NOT_YET", NOT_YET), ("UNBOUNDED", UNBOUNDED)):
        for command, name in sorted(rows):
            found = by_row.get((command, name))
            if found is None:
                problems.append(
                    f"{label} row `{command}` `{name}`: no such numeric option; delete the row"
                )
            elif found.bounded:
                problems.append(
                    f"{label} row `{command}` `{name}` is bounded now; delete the row "
                    "(nothing else to edit: NOT_YET is its own pin, see its comment)"
                )
    unclassified = {u.row for u in unclassified_params(registry())}
    for command, name in sorted(UNCLASSIFIED):
        if (command, name) not in unclassified:
            problems.append(
                f"UNCLASSIFIED row `{command}` `{name}` is not an unclassifiable option; delete the row"
            )
    assert not problems, "\n".join(problems)


def test_the_lists_do_not_overlap_and_every_reason_is_a_sentence():
    both = sorted(NOT_YET & set(UNBOUNDED))
    assert not both, f"on both NOT_YET and UNBOUNDED, pick one: {both}"
    for row, reason in {**UNBOUNDED, **UNCLASSIFIED}.items():
        assert isinstance(reason, str) and len(reason.split()) >= 3, (
            f"UNBOUNDED/UNCLASSIFIED row {row} needs a reason that says why no range makes sense, got {reason!r}"
        )


# --------------------------------------------------------------------------
# Planted violations: the checker, on a small app
# --------------------------------------------------------------------------


def _app(*functions, nested=()) -> typer.Typer:
    app = typer.Typer()
    for fn in functions:
        app.command()(fn)
    # a Typer with one command collapses into that command; keep a group
    app.command("filler")(lambda: None)
    if nested:
        sub = typer.Typer()
        for fn in nested:
            sub.command()(fn)
        sub.command("filler")(lambda: None)
        app.add_typer(sub, name="grp")
    return app


def _report(app: typer.Typer) -> dict[tuple[str, str], bool]:
    """(command, parameter) -> bounded, for every numeric parameter."""
    return {p.row: p.bounded for p in numeric_params(commands_of(app))}


def plant_int(n: int = 5): ...
def plant_float(x: float = 1.0): ...
def plant_argument(n: int = typer.Argument(1)): ...
def plant_optional(n: Optional[int] = None): ...  # noqa: UP045
def plant_union(n: int | None = None): ...
def plant_annotated(n: Annotated[int, typer.Option()] = 3): ...
def plant_list(n: list[int] = typer.Option([])): ...  # noqa: B008
def plant_tuple(n: tuple[int, int] = (1, 2)): ...


@pytest.mark.parametrize(
    ("function", "param"),
    [
        (plant_int, "n"),
        (plant_float, "x"),
        (plant_argument, "n"),
        (plant_optional, "n"),
        (plant_union, "n"),
        (plant_annotated, "n"),
        (plant_list, "n"),
        (plant_tuple, "n"),
    ],
    ids=lambda v: getattr(v, "__name__", v),
)
def test_planted_unbounded_numeric_parameter_is_reported(function, param):
    name = function.__name__.removeprefix("plant_")
    report = _report(_app(function))
    assert report == {(f"app {function.__name__.replace('_', '-')}", param): False}, (
        f"{name}: expected the planted parameter to be seen and unbounded, got {report}"
    )


def test_planted_unbounded_option_in_a_nested_group_is_reported():
    report = _report(_app(nested=(plant_int,)))
    assert report == {("app grp plant-int", "n"): False}


def test_planted_unbounded_option_on_the_root_group_is_reported():
    app = _app()

    @app.callback()
    def root(depth: int = 1): ...

    assert _report(app) == {("app", "depth"): False}


@pytest.mark.control(reason="a bounded or non-numeric option must not be reported")
def test_controls_are_not_reported_unbounded():
    def min_only(n: int = typer.Option(1, min=0)): ...
    def max_only(n: int = typer.Option(1, max=9)): ...
    def float_bounded(x: float = typer.Option(0.5, min=0.0, max=1.0)): ...
    def text(s: str = "x"): ...
    def flag(f: bool = False): ...
    def verbose(v: int = typer.Option(0, "--verbose", "-v", count=True)): ...

    report = _report(_app(min_only, max_only, float_bounded, text, flag, verbose))
    assert report == {
        ("app min-only", "n"): True,
        ("app max-only", "n"): True,
        ("app float-bounded", "x"): True,
    }, report


@pytest.mark.control(
    reason="the count exclusion is a decision, not an accident: pin what Typer gives"
)
def test_a_count_option_is_a_plain_int_to_click_and_is_excluded_by_the_checker():
    def verbose(v: int = typer.Option(0, "--verbose", "-v", count=True)): ...

    cmd = commands_of(_app(verbose))["app verbose"]
    param = next(p for p in cmd.params if p.name == "v")
    assert (
        param.count and getattr(_parameter_members(param)[0], "min", None) is None
    )  # Typer: not an IntRange
    assert numeric_params({"app verbose": cmd}) == []


# --------------------------------------------------------------------------
# Places a parameter can be declared, and ways Typer hands click a number
# (fix round 1). Planted on a small app; each runs with the one command
#   pytest tests/test_cli_numeric_options_declare_a_range.py -k <name>
# --------------------------------------------------------------------------

import click  # noqa: E402


def _depth_one_callback(depth: int = 1): ...


def test_planted_int_on_a_nested_groups_own_callback_is_reported():
    app = _app()
    sub = typer.Typer()
    sub.callback()(_depth_one_callback)
    sub.command("leaf")(lambda: None)
    sub.command("leaf2")(lambda: None)
    app.add_typer(sub, name="grp")
    assert _report(app) == {("app grp", "depth"): False}


def test_planted_int_on_add_typer_callback_is_reported():
    app = _app()
    sub = typer.Typer()
    sub.command("leaf")(lambda: None)
    sub.command("leaf2")(lambda: None)
    app.add_typer(sub, name="grp", callback=_depth_one_callback)
    assert _report(app) == {("app grp", "depth"): False}


def test_planted_int_two_groups_deep_is_reported():
    app, mid, inner = _app(), typer.Typer(), typer.Typer()
    inner.callback()(_depth_one_callback)
    inner.command("leaf")(lambda: None)
    inner.command("leaf2")(lambda: None)
    mid.add_typer(inner, name="inner")
    mid.command("leaf")(lambda: None)
    app.add_typer(mid, name="mid")
    assert _report(app) == {("app mid inner", "depth"): False}


def test_planted_hidden_command_with_hidden_envvar_option_is_reported():
    """Hidden and envvar-fed options are still typed by a user, and hidden commands
    are still listed by click: both are seen."""
    app = _app()

    @app.command(hidden=True)
    def secret(n: int = typer.Option(1, envvar="SOME_NUMBER", hidden=True)): ...

    assert _report(app) == {("app secret", "n"): False}


def test_planted_click_command_added_without_typer_is_reported():
    """A click.Command (and a click.Group holding one) grafted onto the tree, the way
    a plugin could, is walked: the walk reads the click tree, not Typer's registry."""

    def noop(): ...

    root = typer.main.get_command(_app(noop))  # two commands: a group, not a collapsed command
    grafted = click.Group(
        "grafted", commands={"c": click.Command("c", params=[click.Option(["--n"], type=int)])}
    )
    root.add_command(grafted)
    root.add_command(
        click.Command("bare", params=[click.Option(["--m"], type=click.IntRange(min=0))])
    )
    found = {p.row: p.bounded for p in numeric_params(every_command({"app": root}))}
    assert found == {("app grafted c", "n"): False, ("app bare", "m"): True}


def test_planted_mixed_tuple_is_numeric_and_unbounded_but_a_text_tuple_is_not():
    def mixed(t: tuple[int, str] = (1, "x")): ...
    def text(t: tuple[str, str] = ("a", "b")): ...

    assert _report(_app(mixed, text)) == {("app mixed", "t"): False}


def test_planted_custom_click_type_cannot_be_classified():
    class Odd(click.ParamType):
        name = "odd"

        def convert(self, value, param, ctx):
            return int(value)

    cmd = click.Command("c", params=[click.Option(["--n"], type=Odd())])
    assert [(u.command, u.name) for u in unclassified_params({"app c": cmd})] == [("app c", "n")]


_LEGACY_CLICK_TYPE = pytest.mark.skipif(
    "click_type" not in inspect.signature(typer.Option).parameters,
    reason="Typer 0.29 removed the click_type= option keyword",
)


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"parser": int}, id="parser"),
        pytest.param({"parser": int, "min": 0}, id="parser-with-min"),
        pytest.param({"click_type": click.INT}, id="click-int", marks=_LEGACY_CLICK_TYPE),
        pytest.param({"click_type": click.IntRange()}, id="click-range", marks=_LEGACY_CLICK_TYPE),
        pytest.param(
            {"click_type": click.IntRange(min=0)}, id="click-min", marks=_LEGACY_CLICK_TYPE
        ),
    ],
)
def test_planted_typer_parser_or_click_type_cannot_be_classified(options):
    """A custom parser can decide whether to enforce its own bounds."""
    option = typer.Option(1, **options)

    def command(n: int = option): ...

    commands = commands_of(_app(command))
    assert [(u.command, u.name) for u in unclassified_params(commands)] == [("app command", "n")]
    assert numeric_params(commands) == []


@pytest.mark.control(reason="a custom parser is unknown and the plain types are classified")
def test_custom_parser_and_plain_types_are_classified_separately():
    def command(
        a: int = typer.Option(1, parser=int),
        b: int = 1,
        c: str = "x",
        d: bool = False,
        e: float = typer.Option(0.5, min=0.0),
    ): ...

    cmd = commands_of(_app(command))["app command"]
    assert [u.name for u in unclassified_params({"app command": cmd})] == ["a"]


# --------------------------------------------------------------------------
# Bounded means refused (fix round 2): planted on a small app
# --------------------------------------------------------------------------


def _one_param(**kw):
    def command(limit: int = typer.Option(5, **kw)): ...

    return command


def _params_for(app) -> list[NumericParam]:
    return numeric_params(commands_of(app))


@pytest.mark.parametrize(
    "kw",
    [
        {"min": 1, "clamp": True},
        {"max": 9, "clamp": True},
        {"min": 1, "max": 9, "clamp": True},
    ],
    ids=["min+clamp", "max+clamp", "min+max+clamp"],
)
def test_planted_clamped_int_range_is_not_bounded(kw):
    (param,) = _params_for(_app(_one_param(**kw)))
    assert not param.bounded and param.clamps, param


def test_planted_clamped_float_range_is_not_bounded():
    def command(x: float = typer.Option(0.5, min=0.0, max=1.0, clamp=True)): ...

    (param,) = _params_for(_app(command))
    assert param.kind == "float" and not param.bounded and param.clamps, param


@pytest.mark.control(reason="a plain min= is refused at min-1 and accepted at min")
def test_a_plain_min_is_refused_just_outside_and_accepted_at_the_bound():
    command = _one_param(min=1)
    (param,) = _params_for(_app(command))
    assert param.bounded and not param.clamps
    app = _app(command)
    runner = CliRunner()
    assert runner.invoke(app, ["command", "--limit", "1"]).exit_code == 0
    refused = runner.invoke(app, ["command", "--limit", "0"])
    assert refused.exit_code == 2, refused.output
    assert "--limit" in plain(refused.output)


@pytest.mark.control(reason="a plain float range and an open bound are refused outside, so bounded")
def test_a_float_range_and_an_open_bound_are_bounded_and_a_clamped_open_bound_is_not():
    def tenth(x: float = typer.Option(0.5, min=0.0, max=1.0)): ...

    root = typer.main.get_command(_app(tenth))
    root.add_command(
        click.Command(
            "open", params=[click.Option(["--n"], type=click.IntRange(min=0, min_open=True))]
        )
    )
    root.add_command(
        click.Command(
            "openclamp",
            params=[click.Option(["--n"], type=click.IntRange(min=0, min_open=True, clamp=True))],
        )
    )
    found = {p.row: p.bounded for p in numeric_params(every_command({"app": root}))}
    assert found == {
        ("app tenth", "x"): True,
        ("app open", "n"): True,
        ("app openclamp", "n"): False,
    }


@pytest.mark.control(
    reason="a row-count option bounded by ROW_COUNT_MAX refuses 2**63 and accepts 2**63-1 (#1800)"
)
def test_a_row_count_bounded_by_max_refuses_sqlite_overflow_and_accepts_at_the_bound():
    from pyrite.cli.context import ROW_COUNT_MAX

    command = _one_param(min=1, max=ROW_COUNT_MAX)
    (param,) = _params_for(_app(command))
    assert param.bounded and not param.clamps
    click_type = next(
        p for p in commands_of(_app(command))["app command"].params if p.name == "limit"
    ).type
    assert click_type.convert(ROW_COUNT_MAX, None, None) == ROW_COUNT_MAX
    with pytest.raises(Exception, match="not in the range") as refused:
        click_type.convert(ROW_COUNT_MAX + 1, None, None)
    assert "BadParameter" in {k.__name__ for k in type(refused.value).__mro__}
