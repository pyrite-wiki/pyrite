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
    "depends_on": {"inverse": "dependency_of", "topology": "dag"},
    "dependency_of": {"inverse": "depends_on", "topology": "dag", "points": "up"},
    "blocked_by": {"inverse": "blocks", "topology": "dag"},
    "blocks": {"inverse": "blocked_by", "topology": "dag", "points": "up"},
    "related_to": {"topology": "symmetric"},
}


@dataclass(frozen=True)
class Relation:
    name: str
    inverse: str | None = None
    topology: str = "network"
    points: str = "down"


class Relations:
    """The relations a query may name: core's, the plugins', then ``kb.yaml``'s."""

    def __init__(self, *layers: dict[str, dict[str, Any]]):
        merged: dict[str, dict[str, Any]] = {}
        for layer in (RELATIONSHIP_TYPES, _CORE, *layers):
            for name, spec in layer.items():
                kept = {k: v for k, v in (spec or {}).items() if v}
                merged[name] = {**merged.get(name, {}), **kept}
        self.known = {
            name: Relation(
                name,
                spec.get("inverse"),
                spec.get("topology", "network"),
                spec.get("points", "down"),
            )
            for name, spec in merged.items()
        }

    def get(self, name: str) -> Relation:
        return self.known.get(name) or Relation(name)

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
