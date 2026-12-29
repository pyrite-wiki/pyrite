"""What a surface asks of ``KBService`` that is made of other reads, on the
engine interface (experimental spike; see ``pyrite/engine/surface.py``).

``orient`` is not an engine operation: it is counts, tags and a listing, with
the KB's schema and Pyrite's own words around them. Its body is
``KBService``'s, unchanged, run on a service whose reads are a session's.
"""

from __future__ import annotations

from typing import Any

from ..engine.surface import EngineService
from .kb_service import KBService


class ServiceOnEngine(EngineService):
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

    def get_distinct_types(self, kb_name: str | None = None) -> list[str]:
        kb = {"kb": kb_name} if kb_name else {}
        groups = self.session.call("index.aggregate", agg="count(*) by type", **kb)["groups"]
        return [group["key"]["type"] for group in groups]

    def orient_overview(
        self, *, detail: str | None = None, limit: int | None = 50, offset: int = 0, **_: Any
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
