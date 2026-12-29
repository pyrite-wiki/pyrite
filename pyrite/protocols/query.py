"""A protocol query on its way to a database: parsed, then resolved, then compiled.

A backend is handed one of these, never text. ``resolve`` does the reads whose
answer is a set of keys (a walk, an entry's identifiers); what is left is one
SQL condition a listing, a search and an aggregate all add in the same place.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from . import graph
from .compile import Context, Grouping, aggregate_sql, grouping, predicate, protocol_of
from .registry import KEY
from .relations import Relations
from .where import aggregate, clauses


@dataclass(frozen=True)
class ProtocolQuery:
    tree: list[dict[str, Any]]
    agg: dict[str, Any] | None = None
    #: The clock reading ``now`` and ``today`` stand for.
    now: str = ""
    relations: Relations = field(default_factory=Relations)
    #: Set by ``resolve``.
    context: Context | None = None
    #: What the answer leaves out and why; filled while the query runs.
    notes: list[str] = field(default_factory=list)

    @classmethod
    def parse(
        cls, where: Any = None, agg: Any = None, *, now: str, relations: Relations | None = None
    ) -> ProtocolQuery | None:
        """None when there is nothing to ask. Raises ``QueryClauseError``."""
        tree, one = clauses(where), aggregate(agg)
        if not tree and one is None:
            return None
        if one is not None:
            grouping(one)
        return cls(tree, one, now, relations or Relations())

    def paths(self) -> list[str]:
        """Every path it names, protocols' and plain fields'."""
        paths = [c["path"] for c in self.tree]
        return paths + ([self.agg["path"], *self.agg["by"]] if self.agg else [])

    def protocols(self) -> set[str]:
        """The protocols it names."""
        return {p.name for path in self.paths() if (p := protocol_of(path)[0]) is not None}

    def reads_status(self) -> bool:
        paths = [c["path"] for c in self.tree] + (self.agg["by"] if self.agg else [])
        return any(p.partition(".")[0] in ("status", "statusable", "connective") for p in paths)

    def resolve(
        self,
        reader: graph.EdgeReader,
        *,
        dialect: str,
        kbs: list[str] | None,
        done_keys: Callable[[], list[str]],
        rtree: bool = False,
        split: bool = False,
    ) -> tuple[ProtocolQuery, list[str]]:
        """This query with its walks done. ``split``: two databases answer, so a
        clause about a *second* entry is read across both beforehand."""
        if self.context is not None:
            return self, []
        context = Context(
            dialect=dialect,
            now=self.now,
            kbs=kbs,
            relations=self.relations,
            rtree=rtree,
            done_keys=done_keys() if self.reads_status() else [],
        )
        notes: list[str] = []
        for number, clause in enumerate(self.tree):
            protocol, rest = protocol_of(clause["path"])
            if protocol is None:
                continue
            if (end := protocol.attributes.get(rest)) is not None and end.type == KEY:
                named = clause["value"] if clause["op"] == "=" else clause.get("args") or []
                context.ends[number] = {
                    key
                    for text in ([named] if isinstance(named, str) else named)
                    for key in graph.named_key(text, reader, kbs)
                }
            if rest:
                continue
            if protocol.name == "connective" and clause["op"] in graph.WALKS:
                context.reach[number], more = graph.traverse(clause, reader, self.relations, kbs)
                notes += more
            elif split and protocol.name == "connective" and clause["op"] in graph.WAITS:
                named = clause.get("named", {}).get("relation")
                chosen = [self.relations.get(named)] if named else self.relations.dags()
                context.reach[number] = reader.protocol_waiting(chosen, context)
            elif clause["op"] == "shares_identifier_with" and clause.get("args"):
                # What an entry *has* is asked of it, so it must be in view.
                keys = {
                    key
                    for key in graph.named_key(clause["args"][0], reader, kbs)
                    if kbs is None or key[1] in kbs
                }
                context.itself[number] = keys
                context.identifiers[number] = reader.protocol_identifiers(keys)
        return replace(self, context=context), notes

    def without(self, keys: set[graph.Key], *, dialect: str, rtree: bool) -> ProtocolQuery:
        """The same query for a half that does not answer for ``keys``."""
        assert self.context is not None
        return replace(
            self, context=replace(self.context, exclude=keys, dialect=dialect, rtree=rtree)
        )

    def condition(self, alias: str = "e", prefix: str = "pq") -> tuple[str, dict[str, Any]]:
        assert self.context is not None, "resolve() first"
        return predicate(self.tree, replace(self.context, alias=alias, prefix=prefix))

    def aggregate(self, base: str, *, limit: int | None) -> tuple[str, dict[str, Any], Grouping]:
        assert self.context is not None and self.agg is not None
        return aggregate_sql(self.agg, self.tree, replace(self.context, prefix="pq"), base, limit)
