"""Which tests a change can reach, by the coverage map, and which to run first (#2695).

Pure functions for `scripts/test-affected`; `scripts/coverage_map.py` makes the map.

What changed in a product file is read from its syntax tree, not its lines, so a
comment or a reformatting reaches nothing. Two kinds of change are told apart:

- a function's **body**: it reaches the tests recorded running that function;
- anything **outside** a function body (a constant, a class attribute, a
  decorator, a default value, an annotation, a removed import): it acts when the
  module is imported or the function is called, which the map cannot see. It
  reaches every test that ran anything in the file, and the caller says so.

The order of what a scope holds counts as outside a body: two routes swapped are
two routes matched the other way round.

Three additions cannot change what existing code does, so on their own they reach
nothing: an import, an undecorated module-level function, and an undecorated
method of a class with no base. That holds only for a new name: one that the code
already used (``known``) may now mean something else, and Python calls a dunder
unasked. Code written to use the addition has changed too, and is judged by itself.
An addition can still stop the module from importing (a package that is not there,
a cycle, a default value that names nothing), so it asks for one test that imports
it. ``from __future__ import`` changes what the rest of the module means: outside.
"""

from __future__ import annotations

import ast
import builtins
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class _Parts:
    """A module taken apart; every value is an `ast.dump`, so positions are gone."""

    bodies: dict[str, list[str]] = field(default_factory=dict)  # qualname -> each definition's body
    headers: dict[str, list[str]] = field(default_factory=dict)  # qualname -> each `def` line
    addable: set[str] = field(default_factory=set)
    imports: dict[str, str] = field(default_factory=dict)  # import -> the name it binds
    order: list[str] = field(default_factory=list)  # everything in every scope, as written


def _functions_in(nodes: Iterable[ast.AST], prefix: str = "") -> list[tuple[str, ast.AST]]:
    """(name, function) for those in ``nodes`` with no other function in between."""
    found: list[tuple[str, ast.AST]] = []
    for node in nodes:
        if isinstance(node, _FUNCTION):
            found.append((prefix + node.name, node))
        else:
            within = f"{prefix}{node.name}." if isinstance(node, ast.ClassDef) else prefix
            found += _functions_in(ast.iter_child_nodes(node), within)
    return found


def _take_function(parts: _Parts, node, name: str, addable: bool) -> None:
    # A nested function has its own name in the map, so its body is its own entry
    # and only its `def` line is part of this one.
    for inner_name, inner in _functions_in(node.body):
        _take_function(parts, inner, f"{name}.<locals>.{inner_name}", addable=True)
    if node.decorator_list and ast.get_docstring(node) is not None:
        # A decorator may read it (it is a command's help text): part of the header.
        node.decorator_list.append(node.body.pop(0))
    parts.bodies.setdefault(name, []).append(repr([ast.dump(s) for s in node.body]))
    node.body = []
    parts.headers.setdefault(name, []).append(ast.dump(node))
    if addable and not node.decorator_list:
        parts.addable.add(name)


def _take_scope(parts: _Parts, body: list[ast.stmt], prefix: str, addable: bool) -> None:
    for position, node in enumerate(body):
        if isinstance(node, _FUNCTION):
            parts.order.append(f"def {prefix}{node.name}")
            _take_function(parts, node, prefix + node.name, addable)
        elif isinstance(node, ast.ClassDef):
            baseless = not (node.bases or node.keywords or node.decorator_list)
            within, node.body = node.body, []
            parts.order.append(prefix + ast.dump(node))
            _take_scope(parts, within, f"{prefix}{node.name}.", baseless)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            source = f"{getattr(node, 'level', 0)}:{getattr(node, 'module', None)}"
            for alias in node.names:
                key = f"import {prefix}{source}:{alias.name}:{alias.asname}"
                parts.imports[key] = alias.asname or alias.name.partition(".")[0]
                parts.order.append(key)
        elif position == 0 and not prefix and ast.get_docstring(ast.Module(body, [])):
            continue
        else:
            # A function under an `if` or a `try` stays part of the statement: it
            # may or may not be the one that was defined.
            parts.order.append(prefix + ast.dump(node))


def _take_apart(source: str) -> _Parts:
    parts = _Parts()
    _take_scope(parts, ast.parse(source).body, "", addable=True)
    return parts


@dataclass
class Change:
    functions: set[str] = field(default_factory=set)  # qualnames whose body changed
    outside: bool = False  # something outside every function body changed
    added: bool = False  # something new runs when the module is imported


def _words(source: str) -> set[str]:
    return set(re.findall(r"\w+", source))


def _is_new(name: str, words: set[str]) -> bool:
    dunder = name.startswith("__") and name.endswith("__")
    return name != "*" and not dunder and name not in words and not hasattr(builtins, name)


def compare(old: str | None, new: str | None, known: Callable[[str], bool] | None = None) -> Change:
    """What changed between two versions of a product file (None: no such file).

    ``known(name)``: does the rest of the product's code, before the change, hold
    this word? It may look the name up with `getattr`, or inherit past it.
    """
    if old is None:
        return Change()  # nothing recorded ran it: the caller looks at who imports it
    if new is None:
        return Change(outside=True)
    try:
        before, after = _take_apart(old), _take_apart(new)
    except (SyntaxError, ValueError):
        return Change(outside=True)
    words = _words(old)
    added = {f"def {name}" for name in after.addable - before.bodies.keys()}
    for key, name in after.imports.items():
        future = key.startswith("import 0:__future__:")
        if key not in before.imports and not future and _is_new(name, words):
            added.add(key)
    # What is left once the harmless additions are out must be as it was, in order.
    change = Change(
        outside=before.order != [item for item in after.order if item not in added],
        added=bool(added),
    )
    for name in before.bodies.keys() | after.bodies.keys():
        if name not in before.bodies:
            last = name.rpartition(".")[2]
            if name not in after.addable:
                change.outside = True
            elif "<locals>" not in name:
                change.outside |= not _is_new(last, words) or bool(known and known(last))
        elif name not in after.bodies:
            # What looked it up may find another. (The order says so too, for
            # any but a nested one.)
            change.functions.add(name)
        else:
            if before.bodies[name] != after.bodies[name]:
                change.functions.add(name)
            if before.headers[name] != after.headers[name]:
                change.outside = True
    return change


def named(change: Change, old: str | None, new: str | None) -> set[str]:
    """The names a test aimed at this change would mention: the changed functions
    and their classes and, outside functions, what the changed lines hold."""
    names = {part for name in change.functions for part in name.split(".")}
    if change.outside:
        before, after = set((old or "").splitlines()), set((new or "").splitlines())
        names |= {word for line in before ^ after for word in _words(line)}
    return {name for name in names if len(name) > 3 and name.isidentifier()}


def edited(old: str | None, new: str | None) -> set[str] | None:
    """The functions of a test file whose body or ``def`` line (its parameters, its
    marks) differs; None when something they may share does, or it cannot be told."""
    try:
        before, after = _take_apart(old or ""), _take_apart(new or "")
    except (SyntaxError, ValueError):
        return None

    def shared(parts: _Parts, other: _Parts) -> list[str]:
        return [
            item
            for item in parts.order
            if not (item.startswith("def ") and item not in other.order)
            and not (parts is after and item in after.imports and item not in before.imports)
        ]

    if shared(before, after) != shared(after, before):
        return None
    return {
        name.partition(".<locals>")[0]
        for name in before.bodies.keys() | after.bodies.keys()
        if before.bodies.get(name) != after.bodies.get(name)
        or before.headers.get(name) != after.headers.get(name)
    }


@dataclass
class Reach:
    # Each group is the tests that reach one changed function (or one file whose
    # change is outside every function); a selection should hit every group.
    groups: dict[str, set[str]] = field(default_factory=dict)
    outside: list[str] = field(default_factory=list)  # files changed outside a function body
    unmapped: list[str] = field(default_factory=list)  # changed functions no recorded test runs

    @property
    def tests(self) -> set[str]:
        return set().union(*self.groups.values())


def reach(
    changes: Mapping[str, Change],
    by_function: Mapping[str, set[str]],
    by_file: Mapping[str, set[str]],
    seconds: Mapping[str, float],
) -> Reach:
    """The recorded tests that ``changes`` ({path: Change}) can reach."""
    result = Reach()
    for path, change in sorted(changes.items()):
        for name in sorted(change.functions):
            key = f"{path}:{name}"
            if by_function.get(key):
                result.groups[key] = set(by_function[key])
            else:
                result.unmapped.append(key)
        if change.added and not change.outside:
            importers = by_file.get(path)
            if importers:
                cheapest = min(importers, key=lambda test: (seconds.get(test, 0.0), test))
                result.groups[path] = {cheapest}
            else:
                result.unmapped.append(path)
        if change.outside:
            result.outside.append(path)
            if by_file.get(path):
                result.groups[path] = set(by_file[path])
    return result


def choose(
    groups: Mapping[str, set[str]],
    seconds: Mapping[str, float],
    failures: Mapping[str, int],
    budget: float,
    size: Mapping[str, int] = MappingProxyType({}),
    aim: Callable[[str], tuple] = lambda file: (),
) -> list[str]:
    """The tests to run within ``budget`` seconds of test time, likeliest failure first.

    First one test for each group, so no changed function goes untested whatever
    the budget; then the rest, until the budget is spent. A test's second case
    waits until every test has had a first: cases of one test mostly fail together.
    Within that, first by ``aim(test file)``, smallest first: does it name what
    changed? Then the cheapest and narrowest (``size``: how many functions a test
    runs; one that runs few is about them), more so if its file has caught
    failures (``failures``: test file -> count) or it reaches several groups.

    Measured on planted bugs: by failures per second alone, a test that fails came
    within 60 s for 3 of 14; in this order, for 11 (#2695).
    """
    hits = Counter(test for tests in groups.values() for test in tests)
    aimed = {file: aim(file) for file in {test.partition("::")[0] for test in hits}}

    def rank(test: str) -> tuple:
        file = test.partition("::")[0]
        cost = max(seconds.get(test, 0.0), 0.01) * max(size.get(test, 1), 1)
        return (*aimed[file], cost / ((1 + failures.get(file, 0)) * hits[test]), test)

    cases: Counter[str] = Counter()  # of each test, how many came before
    turn = {}
    for test in sorted(hits, key=rank):
        name = test.partition("[")[0]
        turn[test] = cases[name]
        cases[name] += 1
    ordered = sorted(turn, key=turn.__getitem__)  # stable: by rank within a turn
    place = {test: i for i, test in enumerate(ordered)}
    chosen: set[str] = set()
    for _, tests in sorted(groups.items(), key=lambda item: (len(item[1]), item[0])):
        if tests and not tests & chosen:
            chosen.add(min(tests, key=place.__getitem__))
    spent = sum(seconds.get(test, 0.0) for test in chosen)
    for test in ordered:
        cost = seconds.get(test, 0.0)
        if test not in chosen and spent + cost <= budget:
            chosen.add(test)
            spent += cost
    return [test for test in ordered if test in chosen]
