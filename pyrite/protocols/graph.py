"""The graph operators, one breadth-first level at a time (ADR-0056 section 3).

A walk is a few set reads, not a recursive statement: it then works the same
over a change set's two halves, stops at a hop and a size limit it can report,
and ends on a cycle because a key is visited once.

**Whose edges count.** An edge is asserted by one entry's file, and the walk
uses it when the caller may read that entry. An edge that *names* an entry the
caller cannot read is still there, as an edge to a missing entry is; the
unreadable entry's own edges are not.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from typing import Protocol as Interface

from ..exceptions import QueryClauseError
from .registry import ORIGINS
from .relations import Relation, Relations, both_ways

Key = tuple[str, str]  # (id, kb)

DEFAULT_HOPS = 10
MAX_HOPS = 50
#: Where a walk stops, and says so.
MAX_KEYS = 50_000

WALKS = ("links_to", "linked_from", "reachable", "descendants_of", "ancestors_of")
WAITS = ("blocked", "ready")


class EdgeReader(Interface):
    """The reads a walk needs. A backend has them; so does an overlay of two."""

    def protocol_step(
        self,
        keys: Iterable[Key],
        *,
        forward: bool,
        relations: list[str] | None,
        origins: list[str] | None,
        kbs: list[str] | None,
    ) -> set[Key]: ...

    def protocol_keys(self, entry_id: str, kbs: list[str] | None) -> set[Key]: ...

    def protocol_identifiers(self, keys: Iterable[Key]) -> set[tuple[str, str]]: ...

    def protocol_waiting(self, relations: list[Relation], context: Any) -> set[Key]: ...

    def protocol_kb_names(self) -> set[str]: ...


def named_key(text: str, reader: EdgeReader, kbs: list[str] | None) -> set[Key]:
    """The entries ``acme`` or ``kb:acme`` names. A colon is legal in an id, so
    a prefix is a KB when one in view has that name. One that is not in view is
    read both ways, whether or not there is such a KB: the caller is not told.
    An id nothing has is kept as written in every KB in view: links to a
    missing entry are links."""
    view = kbs if kbs is not None else reader.protocol_kb_names()
    prefix, colon, rest = text.partition(":")
    if colon and rest and prefix in view:
        return {(rest, prefix)}
    beyond = {(rest, prefix)} if colon and rest and kbs is not None else set()
    return beyond | (reader.protocol_keys(text, kbs) or {(text, kb) for kb in view})


def _hops(clause: dict[str, Any], fault: Any) -> int:
    raw = clause.get("named", {}).get("hops")
    if clause["op"] in ("links_to", "linked_from"):
        if raw is not None:
            raise fault(f"`{clause['op']}` is one hop: use `reachable` for more")
        return 1
    if raw is None:
        return DEFAULT_HOPS if clause["op"] == "reachable" else MAX_HOPS
    if not raw.isdigit() or not 1 <= int(raw) <= MAX_HOPS:
        raise fault(f"`hops` is 1 to {MAX_HOPS}")
    return int(raw)


def _steps(
    op: str, relation: Relation | None, relations: Relations
) -> list[tuple[bool, list[str] | None]]:
    """``(follow source to target?, relation names)`` for each read of a level."""
    if op in ("descendants_of", "ancestors_of"):
        down, up = both_ways([relation] if relation else relations.trees())
        toward = op == "descendants_of"
        return [(toward, down), (not toward, up)]
    # `links_to(x)` finds what points at x: it reads x's edges backwards.
    forward = op != "links_to"
    if relation is None:
        return [(forward, None)]
    steps: list[tuple[bool, list[str] | None]] = [(forward, list(relation.names))]
    if relation.topology == "symmetric":
        steps.append((not forward, list(relation.names)))
    elif relation.inverses:
        steps.append((not forward, list(relation.inverses)))
    return steps


def traverse(
    clause: dict[str, Any], reader: EdgeReader, relations: Relations, kbs: list[str] | None
) -> tuple[set[Key], list[str]]:
    """The entries a graph clause matches, and notes on what cut it short."""

    def fault(why: str) -> QueryClauseError:
        from .compile import spell

        return QueryClauseError(why, clause=spell(clause), position=0)

    op, args, named = clause["op"], clause.get("args", []), clause.get("named", {})
    if len(args) != 1:
        raise fault(f"`{op}` takes one entry id: {op}(id, relation=NAME, hops=N)")
    if extra := set(named) - {"relation", "hops", "origin"}:
        raise fault(f"`{op}` takes relation=, hops= and origin=, not {', '.join(sorted(extra))}=")
    origins = None
    if (origin := named.get("origin", "all")) != "all":
        if origin not in ORIGINS:
            raise fault(f"`origin` is all, {', '.join(ORIGINS)}")
        origins = [origin]
    hops = _hops(clause, fault)
    relation = relations.get(named["relation"]) if "relation" in named else None
    steps = [(f, names) for f, names in _steps(op, relation, relations) if names != []]
    start = named_key(args[0], reader, kbs)
    seen, edge = set(start), set(start)
    notes: list[str] = []
    for _ in range(hops):
        found: set[Key] = set()
        for forward, names in steps:
            found |= reader.protocol_step(
                edge, forward=forward, relations=names, origins=origins, kbs=kbs
            )
        edge = found - seen
        seen |= edge
        if not edge:
            break
        if len(seen) > MAX_KEYS:
            notes.append(f"`{op}` stopped at {MAX_KEYS} entries: name a relation or fewer hops")
            break
    else:
        if edge and hops > 1 and "hops" not in named:
            notes.append(f"`{op}` stopped at {hops} hops: there may be more")
    if op in ("descendants_of", "ancestors_of") and relation is None and seen == start:
        names = ", ".join(sorted(r.name for r in relations.trees()))
        notes.append(
            f"`{op}` follows the relations declared `topology: tree`: {names}. Name another "
            "with `relation=`"
        )
    return seen - start, notes
