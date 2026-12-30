"""What a surface asks of ``KBService`` that is made of other reads, on the
engine interface (experimental spike; see ``pyrite/engine/surface.py``).

``orient`` is not an engine operation: it is counts, tags and a listing, with
the KB's schema and Pyrite's own words around them. Its body is
``KBService``'s, unchanged, run on a service whose reads are a session's.
"""

from __future__ import annotations

from typing import Any

from ..engine.host import model
from ..engine.surface import EngineService, open_engine
from ..exceptions import EntryNotFoundError
from ..schema.provenance import relation_warning
from .kb_service import KBService, _norm_relation, _same_target, check_link_spec


class ServiceOnEngine(EngineService):
    @classmethod
    def opened(cls, config: Any, db: Any) -> ServiceOnEngine:
        """Over the KBs of ``config`` and those only the registry in ``db`` knows:
        `kb add` writes there, and an engine cannot tell it was given too few."""
        db.merge_registered_kbs(config)
        return cls(open_engine(config, db), config)

    orient = KBService.orient
    _orient_detail = KBService.__dict__["_orient_detail"]
    _operational_contracts = KBService.__dict__["_operational_contracts"]
    _pyrite_guidance = KBService.__dict__["_pyrite_guidance"]
    ORIENT_DETAILS = KBService.ORIENT_DETAILS
    _ORIENT_WRITE_SIDE_KEYS = KBService._ORIENT_WRITE_SIDE_KEYS
    _kb_authored = KBService._kb_authored
    _kb_source = KBService.__dict__["_kb_source"]

    def require_kb(self, name: str, **asked: Any) -> Any:
        """The KB's configuration, once the session has said it may be named."""
        self.session.call("index.query", kb=name, limit=0)
        return self.config.require_kb(name, **asked)

    def add_link(
        self,
        source_id: str,
        source_kb: str,
        target_id: str,
        relation: str = "related_to",
        target_kb: str | None = None,
        note: str = "",
        allow_dangling: bool = False,
    ) -> dict[str, Any]:
        """A link is an item appended to ``links``: one write, no operation of its
        own. One the entry has (``KBService.add_link``'s key) is not a second."""
        target_id, relation, note = check_link_spec(
            target_id, relation, note=note, target_kb=target_kb
        )
        kb = target_kb or source_kb
        said = relation_warning(
            relation, self.config.require_kb(source_kb).kb_schema.relationship_types
        )
        warnings = [said] if said else []
        source = model(self.session.call("entry.get", kb=source_kb, id=source_id)["entry"])
        there = self.get_entry(target_id, kb) is not None
        for link in source.links:
            same = self.config.link_kb(link.kb, source_kb) == kb
            same = same and _same_target(link.target, target_id)
            if same and _norm_relation(link.relation) == _norm_relation(relation):
                out = {"created": False, "relation": link.relation, "resolved": there}
                return out | ({"warnings": warnings} if warnings else {})
        if not there and not allow_dangling:
            raise EntryNotFoundError(f"Entry not found: {target_id}")
        item = {"target": target_id, "relation": relation, "kb": kb}
        item |= {"note": note} if note else {}
        answer = self.session.call(
            "entry.edit",
            kb=source_kb,
            id=source_id,
            ops=[{"op": "append", "field": "links", "value": item}],
        )
        warnings += answer["warnings"]
        out = {"created": answer["changed"], "relation": relation, "resolved": there}
        return out | ({"warnings": warnings} if warnings else {})

    def get_distinct_types(self, kb_name: str | None = None) -> list[str]:
        kb: dict[str, Any] = {"kb": kb_name} if kb_name else {}
        groups = self.session.call("index.aggregate", agg="count(*) by type", **kb)["groups"]
        return [group["key"]["type"] for group in groups]

    def orient_overview(
        self,
        *,
        readable_kbs: Any,
        detail: str | None = None,
        limit: int | None = 50,
        offset: int = 0,
        **_: Any,
    ) -> dict[str, Any]:
        self._orient_detail(detail)
        kbs = [
            {
                "name": kb["name"],
                "type": kb["type"],
                "description": kb["description"],
                "entry_count": kb["entries"],
                "read_only": kb["read_only"],
            }
            for kb in sorted(self.session.call("kb.list")["kbs"], key=lambda kb: kb["name"])
        ]
        end = None if limit is None else offset + limit
        told = {
            "knowledge_bases": kbs[offset:end],
            "operational_contracts": self._operational_contracts(),
            "next": KBService.ORIENT_NEXT,
        }
        if limit is not None:
            told |= {"limit": limit, "offset": offset, "has_more": len(kbs) > offset + limit}
        return told
