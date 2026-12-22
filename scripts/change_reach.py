"""Which tests a change can reach, by the coverage map, and which to run first (#2695).

Pure functions for `scripts/test-affected`; `scripts/coverage_map.py` makes the map.

What changed in a product file is read from its syntax tree, not its lines, so a
comment or a reformatting reaches nothing. Two kinds of change are told apart:

- a function's **body**: it reaches the tests recorded running that function;
- anything **outside** a function body (a constant, a class attribute, a
  decorator, a default value, an annotation, a removed import): it acts when the
  module is imported or the function is called, which the map cannot see. It
  reaches every test that ran anything in the file, and the caller says so.

Three additions cannot change what existing code does, so on their own they reach
nothing: an import of a new name, an undecorated module-level function, and an
undecorated method of a class with no base. Code that uses them has changed too,
and is judged by itself.
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class _Parts:
    """A module taken apart; every value is an `ast.dump`, so positions are gone."""

    bodies: dict[str, list[str]] = field(default_factory=dict)  # qualname -> each definition's body
    headers: dict[str, list[str]] = field(default_factory=dict)  # qualname -> each `def` line
    addable: set[str] = field(default_factory=set)
    imports: Counter[str] = field(default_factory=Counter)
    other: Counter[str] = field(default_factory=Counter)


def _functions_in(nodes: Iterable[ast.AST]) -> list:
    """The functions defined in ``nodes`` with no other function in between."""
    found: list = []
    for node in nodes:
        if isinstance(node, _FUNCTION):
            found.append(node)
        else:
            found += _functions_in(ast.iter_child_nodes(node))
    return found


def _take_function(parts: _Parts, node, name: str, addable: bool) -> None:
    # A nested function has its own name in the map, so its body is its own entry
    # and only its `def` line is part of this one.
    for inner in _functions_in(node.body):
        _take_function(parts, inner, f"{name}.<locals>.{inner.name}", addable=True)
        inner.body = []
    parts.bodies.setdefault(name, []).append(repr([ast.dump(s) for s in node.body]))
    node.body = []
    parts.headers.setdefault(name, []).append(ast.dump(node))
    if addable and not node.decorator_list:
        parts.addable.add(name)


def _take_scope(parts: _Parts, body: list[ast.stmt], prefix: str, addable: bool) -> None:
    for position, node in enumerate(body):
        if isinstance(node, _FUNCTION):
            _take_function(parts, node, prefix + node.name, addable)
        elif isinstance(node, ast.ClassDef):
            baseless = not (node.bases or node.keywords or node.decorator_list)
            _take_scope(parts, node.body, f"{prefix}{node.name}.", baseless)
            node.body = []
            parts.other[prefix + ast.dump(node)] += 1
        elif isinstance(node, ast.Import | ast.ImportFrom):
            source = f"{getattr(node, 'level', 0)}:{getattr(node, 'module', None)}"
            for alias in node.names:
                parts.imports[f"{prefix}{source}:{alias.name}:{alias.asname}"] += 1
        elif position == 0 and not prefix and ast.get_docstring(ast.Module(body, [])):
            continue
        else:
            # A function under an `if` or a `try` stays part of the statement: it
            # may or may not be the one that was defined.
            parts.other[prefix + ast.dump(node)] += 1


def _take_apart(source: str) -> _Parts:
    parts = _Parts()
    _take_scope(parts, ast.parse(source).body, "", addable=True)
    return parts


@dataclass
class Change:
    functions: set[str] = field(default_factory=set)  # qualnames whose body changed
    outside: bool = False  # something outside every function body changed


def compare(old: str | None, new: str | None) -> Change:
    """What changed between two versions of a product file (None: no such file)."""
    if old is None:
        return Change()  # nothing recorded ran it; what imports it changed too
    if new is None:
        return Change(outside=True)
    try:
        before, after = _take_apart(old), _take_apart(new)
    except (SyntaxError, ValueError):
        return Change(outside=True)
    change = Change(outside=before.other != after.other or bool(before.imports - after.imports))
    for name in before.bodies.keys() | after.bodies.keys():
        if name not in before.bodies:
            change.outside |= name not in after.addable
        elif name not in after.bodies:
            change.functions.add(name)
            change.outside |= "<locals>" not in name  # what looked it up may find another
        else:
            if before.bodies[name] != after.bodies[name]:
                change.functions.add(name)
            if before.headers[name] != after.headers[name]:
                change.outside = True
    return change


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
) -> list[str]:
    """The tests to run within ``budget`` seconds of test time, likeliest failure first.

    First one test for each group, so no changed function goes untested whatever
    the budget; then the rest, until the budget is spent. Within each, the order
    is failures caught per second (``failures``: test file -> count), then how
    many of the groups a test reaches per second.
    """
    hits = Counter(test for tests in groups.values() for test in tests)

    def rank(test: str) -> tuple:
        cost = max(seconds.get(test, 0.0), 0.01)
        caught = failures.get(test.partition("::")[0], 0)
        return (-caught / cost, -hits[test] / cost, test)

    ordered = sorted(hits, key=rank)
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
