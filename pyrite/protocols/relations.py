"""What a relation means to a traversal: its inverse, shape and direction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..schema.provenance import RELATIONSHIP_TYPES

TOPOLOGIES = ("tree", "dag", "network", "symmetric")

#: Facts core's relation table does not carry yet. ``points: up`` says the
#: source sits below the target (a child names its parent).
_CORE = {
    "parent": {"inverse": "child", "topology": "tree", "points": "up"},
    "child": {"inverse": "parent", "topology": "tree"},
    "is_part_of": {"topology": "tree", "points": "up"},
    "contains_part": {"topology": "tree"},
    "member_of": {"points": "up"},
    "owned_by": {"points": "up"},
    "controlled_by": {"points": "up"},
    "directed_by": {"points": "up"},
    "employed_by": {"points": "up"},
    "funded_by": {"points": "up"},
    "depends_on": {"inverse": "dependency_of", "topology": "dag"},
    "dependency_of": {"inverse": "depends_on", "topology": "dag", "points": "up"},
    "blocked_by": {"inverse": "blocks", "topology": "dag"},
    "blocks": {"inverse": "blocked_by", "topology": "dag", "points": "up"},
    "subtask_of": {"inverse": "has_subtask", "topology": "tree", "points": "up"},
    "related_to": {"topology": "symmetric"},
}


@dataclass(frozen=True)
class Relation:
    name: str
    inverse: str | None = None
    topology: str = "network"
    points: str = "down"
    #: Its names, and its inverse's. A plugin that calls an inverse something
    #: else (``depended_on_by`` for core's ``dependency_of``) adds a name to
    #: it: an edge written with either is that relation read backwards.
    names: tuple[str, ...] = ()
    inverses: tuple[str, ...] = ()


class Relations:
    """The relations a query may name: core's, the plugins', then ``kb.yaml``'s."""

    def __init__(self, *layers: dict[str, dict[str, Any]]):
        merged: dict[str, dict[str, Any]] = {}
        inverses: dict[str, dict[str, None]] = {}
        for layer in (RELATIONSHIP_TYPES, _CORE, *layers):
            for name, spec in layer.items():
                kept = {k: v for k, v in (spec or {}).items() if v}
                merged[name] = {**merged.get(name, {}), **kept}
                if other := kept.get("inverse"):
                    inverses.setdefault(name, {})[other] = None
                    inverses.setdefault(other, {})[name] = None
        # An inverse is the same edges read backwards: what is said of one of
        # the two is known of the other. Of two that say nothing, each points
        # down from its own source, as a relation alone does.
        said = {name: dict(spec) for name, spec in merged.items()}
        for name, others in inverses.items():
            mine = merged.setdefault(name, {})
            for other in others:
                theirs = said.get(other, {})
                mine.setdefault("inverse", other)
                if "topology" in theirs:
                    mine.setdefault("topology", theirs["topology"])
                if "points" in theirs or "topology" in theirs or name not in said:
                    up = theirs.get("points", "down") == "down"
                    mine.setdefault("points", "up" if up else "down")
        self.known = {
            name: Relation(
                name,
                spec.get("inverse"),
                spec.get("topology", "network"),
                spec.get("points", "down"),
                *_sides(name, inverses),
            )
            for name, spec in merged.items()
        }

    def get(self, name: str) -> Relation:
        return self.known.get(name) or Relation(name, names=(name,))

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return {
            r.name: {"inverse": r.inverse, "topology": r.topology, "points": r.points}
            for r in self.known.values()
        }

    def trees(self) -> list[Relation]:
        """The relations by which one entry is part of another."""
        return [r for r in self.known.values() if r.topology == "tree"]

    def dags(self) -> list[Relation]:
        """The relations by which one entry waits for another: ``x depends_on y``."""
        return [r for r in self.known.values() if r.topology == "dag" and r.points == "down"]


def _sides(name: str, inverses: dict[str, dict[str, None]]) -> tuple[tuple[str, ...], ...]:
    """The names that mean ``name``, and those that mean its inverse."""
    sides: tuple[set[str], set[str]] = ({name}, set())
    size = 0
    while size != (size := len(sides[0]) + len(sides[1])):
        for mine, other in (sides, sides[::-1]):
            other.update(*(inverses.get(n, ()) for n in mine))
    return tuple(sorted(sides[0])), tuple(sorted(sides[1]))


def both_ways(relations: list[Relation]) -> tuple[list[str], list[str]]:
    """``(down, up)``: the names whose source is the upper end of the edge, or
    the one that waits, and the names whose target is."""
    down: set[str] = set()
    up: set[str] = set()
    for r in relations:
        near, far = (up, down) if r.points == "up" else (down, up)
        near.update(r.names)
        far.update(r.inverses)
    return sorted(down), sorted(up)
