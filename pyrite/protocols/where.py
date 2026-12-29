"""The query algebra's one parser: text to a clause tree (ADR-0056 section 5).

A clause tree is JSON: a list of clauses, all of which must hold.

    {"path": "quantifiable.value", "op": ">=", "value": "10000"}
    {"path": "temporal", "op": "overlaps", "args": ["2024-01", "2024-04"]}
    {"path": "connective", "op": "reachable", "args": ["acme"], "named": {"relation": "owns"}}
    {"path": "statusable", "op": "open"}

``at`` is the clause's offset in the text it came from, for messages. MCP and
REST may send the text or the tree: both go through :func:`clauses`.
"""

from __future__ import annotations

import re
from typing import Any

from ..exceptions import QueryClauseError
from .registry import PROTOCOLS

COMPARISONS = ("=", "!=", ">", ">=", "<", "<=")
FUNCTIONS = ("sum", "avg", "min", "max", "count")
MAX_CLAUSES = 50
MAX_ARGS = 200

_SPACE = re.compile(r"\s*")
_NAME = re.compile(r"[^\W\d][\w-]*")
_OPERATOR = re.compile(r"!=|>=|<=|=|>|<")
_QUOTED = re.compile(r"\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)'", re.S)
_BARE = re.compile(r"[^\s,()\"'=<>!]+")
_WORD = re.compile(r"\w")


class _Text:
    def __init__(self, text: str):
        self.text, self.at = text, 0
        self.space()

    def fail(self, why: str, at: int | None = None) -> QueryClauseError:
        return QueryClauseError(why, clause=self.text, position=self.at if at is None else at)

    def space(self) -> None:
        self.at = _SPACE.match(self.text, self.at).end()  # type: ignore[union-attr]

    @property
    def done(self) -> bool:
        return self.at >= len(self.text)

    def take(self, literal: str) -> bool:
        if not self.text.startswith(literal, self.at):
            return False
        self.at += len(literal)
        self.space()
        return True

    def need(self, literal: str, why: str) -> None:
        if not self.take(literal):
            raise self.fail(why)

    def word(self) -> str | None:
        """The bare word here, not consumed."""
        found = _NAME.match(self.text, self.at)
        return found.group() if found else None

    def path(self) -> str:
        start, parts = self.at, []
        while True:
            found = _NAME.match(self.text, self.at)
            if found is None:
                raise self.fail("expected a field or protocol name")
            parts.append(found.group())
            self.at = found.end()
            if not self.text.startswith(".", self.at):
                break
            self.at += 1
        if parts[0].lower() in ("or", "not"):
            raise self.fail(f"`{parts[0]}` is reserved and not supported yet", start)
        self.space()
        return ".".join(parts)

    def value(self) -> tuple[str, bool]:
        """A value and whether it was quoted."""
        if quoted := _QUOTED.match(self.text, self.at):
            self.at = quoted.end()
            self.space()
            return re.sub(r"\\(.)", r"\1", quoted[1] if quoted[1] is not None else quoted[2]), True
        if self.text[self.at : self.at + 1] in ("'", '"'):
            raise self.fail("this quote is not closed")
        bare = _BARE.match(self.text, self.at)
        if bare is None:
            raise self.fail("expected a value")
        self.at = bare.end()
        self.space()
        return bare.group(), False

    def arguments(self) -> tuple[list[str], dict[str, str]]:
        """``a, b, name=c)`` after the opening bracket."""
        args: list[str] = []
        named: dict[str, str] = {}
        if self.take(")"):
            return args, named
        while True:
            start = self.at
            name = _NAME.match(self.text, self.at)
            after = _SPACE.match(self.text, name.end()).end() if name else 0  # type: ignore[union-attr]
            if name and self.text.startswith("=", after):
                self.at = after + 1
                self.space()
                if name.group() in named:
                    raise self.fail(f"`{name.group()}` is given twice", start)
                named[name.group()] = self.value()[0]
            elif named:
                raise self.fail("a plain argument cannot follow a named one", start)
            else:
                args.append(self.value()[0])
            if len(args) + len(named) > MAX_ARGS:
                raise self.fail(f"more than {MAX_ARGS} arguments", start)
            if self.take(")"):
                return args, named
            self.need(",", "expected `,` or `)`: quote a value that has spaces")


def _clause(text: _Text) -> dict[str, Any]:
    at = text.at
    path = text.path()
    if text.take("("):
        path, dot, operator = path.rpartition(".")
        if not dot:
            raise text.fail(
                f"`{operator}` is not an operator: write `<protocol>.{operator}(...)`", at
            )
        args, named = text.arguments()
        clause: dict[str, Any] = {"path": path, "op": operator, "args": args, "at": at}
        return {**clause, "named": named} if named else clause
    if found := _OPERATOR.match(text.text, text.at):
        text.at = found.end()
        text.space()
        value, quoted = text.value()
        clause = {"path": path, "op": found.group(), "value": value, "at": at}
        return {**clause, "text": True} if quoted else clause
    if (text.word() or "").lower() == "in":
        text.at += 2
        text.space()
        text.need("(", "expected `(` after `in`")
        args, named = text.arguments()
        if named or not args:
            raise text.fail("`in` takes a list of values", at)
        return {"path": path, "op": "in", "args": args, "at": at}
    head, dot, last = path.rpartition(".")
    protocol = PROTOCOLS.get(head)
    if dot and protocol is not None and last in protocol.predicates:
        return {"path": head, "op": last, "at": at}
    raise text.fail(
        f"expected an operator after `{path}`: one of {' '.join(COMPARISONS)} or `in (...)`"
    )


def parse_where(source: str) -> list[dict[str, Any]]:
    """The clauses of ``a and b and c``. Raises :class:`QueryClauseError`."""
    text = _Text(source)
    if text.done:
        raise text.fail("the clause is empty")
    out = [_clause(text)]
    while not text.done:
        word = text.word()
        if (word or "").lower() == "or":
            raise text.fail("`or` is reserved and not supported yet")
        if (word or "").lower() != "and":
            raise text.fail("expected `and` between clauses")
        text.at += 3
        text.space()
        if text.done:
            raise text.fail("expected a clause after `and`")
        out.append(_clause(text))
    return out


def parse_agg(source: str) -> dict[str, Any]:
    """``sum(quantifiable.value) by quantifiable.unit`` as ``{fn, path, by, at}``."""
    text = _Text(source)
    name = text.word()
    if (name or "").lower() not in FUNCTIONS:
        raise text.fail(f"expected one of {', '.join(FUNCTIONS)}")
    text.at += len(name or "")
    text.space()
    text.need("(", "expected `(`")
    if text.take("*") or (str(name).lower() == "count" and text.text.startswith(")", text.at)):
        path = "*"
        if str(name).lower() != "count":
            raise text.fail(f"`{name}` needs a path, not `*`")
    else:
        path = text.path()
    text.need(")", "expected `)`")
    by: list[str] = []
    if not text.done:
        if (text.word() or "").lower() != "by":
            raise text.fail("expected `by`")
        text.at += 2
        text.space()
        by.append(text.path())
        while text.take(","):
            by.append(text.path())
        if not text.done:
            raise text.fail("unexpected text after the last `by` path")
    return {"fn": str(name).lower(), "path": path, "by": by, "at": 0}


_KEYS = {"path", "op", "value", "args", "named", "text", "at"}


def _checked(raw: Any, number: int) -> dict[str, Any]:
    """A clause sent as data, checked to have the shape the parser gives."""

    def fail(why: str) -> QueryClauseError:
        return QueryClauseError(f"clause {number}: {why}", clause=str(raw)[:200], position=0)

    if not isinstance(raw, dict) or not set(raw) <= _KEYS:
        raise fail(f"must be an object with keys from {', '.join(sorted(_KEYS - {'at'}))}")
    path, op = raw.get("path"), raw.get("op")
    if not isinstance(path, str) or not re.fullmatch(rf"{_NAME.pattern}(\.{_NAME.pattern})*", path):
        raise fail("`path` must be a field or protocol path")
    if not isinstance(op, str) or not op:
        raise fail("`op` must be an operator")
    out: dict[str, Any] = {"path": path, "op": op, "at": 0}
    if op in COMPARISONS:
        value = raw.get("value")
        if isinstance(value, bool):
            value = "true" if value else "false"
        if not isinstance(value, (str, int, float)):
            raise fail("`value` must be text or a number")
        out["value"] = str(value)
        if raw.get("text"):
            out["text"] = True
        return out
    args, named = raw.get("args", []), raw.get("named", {})
    if not isinstance(args, list) or len(args) > MAX_ARGS:
        raise fail(f"`args` must be a list of at most {MAX_ARGS} values")
    if not isinstance(named, dict):
        raise fail("`named` must be an object")
    for value in [*args, *named.values()]:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise fail("an argument must be text or a number")
    if args:
        out["args"] = [str(a) for a in args]
    if named:
        out["named"] = {str(k): str(v) for k, v in named.items()}
    return out


def clauses(where: Any) -> list[dict[str, Any]]:
    """Any accepted spelling to one clause tree: text, a clause, or a list of either."""
    if where is None or where == [] or where == "":
        return []
    items = where if isinstance(where, (list, tuple)) else [where]
    out: list[dict[str, Any]] = []
    for number, item in enumerate(items, start=1):
        out.extend(parse_where(item) if isinstance(item, str) else [_checked(item, number)])
    if len(out) > MAX_CLAUSES:
        raise QueryClauseError(f"more than {MAX_CLAUSES} clauses", clause="", position=0)
    return out


def aggregate(agg: Any) -> dict[str, Any] | None:
    """Text or ``{fn, path, by}`` to one aggregate."""
    if agg is None or agg == "":
        return None
    if isinstance(agg, str):
        return parse_agg(agg)
    if not isinstance(agg, dict) or not set(agg) <= {"fn", "path", "by", "at"}:
        raise QueryClauseError(
            "`agg` must be an object with fn, path and by", clause=str(agg)[:200], position=0
        )
    by = agg.get("by") or []
    if not isinstance(by, list) or not all(isinstance(b, str) for b in by):
        raise QueryClauseError("`by` must be a list of paths", clause=str(agg)[:200], position=0)
    spelled = f"{agg.get('fn')}({agg.get('path') or '*'})" + (f" by {', '.join(by)}" if by else "")
    return parse_agg(spelled)
