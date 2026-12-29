"""Pyrite's surfaces on the engine interface alone (experimental).

``EngineService`` answers the calls a surface makes on ``KBService`` and
``SearchService`` from a ``Session``, in the shapes those services return, so a
command's body runs unchanged on any engine. What a surface asks for that the
contract has no word for is refused as ``ENGINE_UNSUPPORTED`` and names the
call: the list of those refusals is what stands between the surfaces and the
line. ``PYRITE_ENGINE`` chooses the engine (``native`` or ``fes``); unset, the
surfaces run as they always have.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ..exceptions import (
    AmbiguousEntryError,
    EngineUnsupportedError,
    EntryNotFoundError,
    EntryUnreadableError,
    KBNotFoundError,
    ValidationError,
    public_text,
)
from ..plugins import get_registry
from ..schema.provenance import known_inverse_relation, relation_warning
from .contract import Caller
from .host import Host, model
from .records import to_row

VARIABLE = "PYRITE_ENGINE"
#: The contract's sort names for the columns a surface sorts by.
_SORTS = {
    "title": "title",
    "entry_type": "type",
    "created_at": "created",
    "updated_at": "updated",
    "importance": "importance",
    "date": "date",
}


def open_engine(config: Any, db: Any = None, name: str | None = None) -> Any:
    """The engine ``PYRITE_ENGINE`` names, over the KBs of ``config``."""
    name = name or os.environ.get(VARIABLE)
    if name == "native":
        from .native import NativeEngine

        return NativeEngine(config, db, plugins=False)
    if name == "fes":
        from .fes import FesEngine

        scratch = Path(config.settings.index_path).parent
        return FesEngine({kb.name: Path(kb.path) for kb in config.all_kbs()}, scratch)
    raise ValidationError(f"{VARIABLE} is '{name}': use native or fes")


def engine_over(service: Any) -> Any:
    """The engine ``PYRITE_ENGINE`` names, over the KBs and index of ``service``."""
    if os.environ.get(VARIABLE) == "native":
        from .native import NativeEngine

        return NativeEngine.under(service)
    return open_engine(service.config)


def absent(name: str) -> EngineUnsupportedError:
    return EngineUnsupportedError(f"the engine interface has no operation for `{name}`")


class NoDatabase:
    """What stands where a surface expects the database."""

    def close(self) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        raise absent(f"db.{name}")


class EngineService:
    def __init__(self, engine: Any, config: Any, caller: Caller | None = None):
        self.config, self.engine = config, engine
        who = caller or Caller.operator()
        self.session = Host(engine, get_registry()).session(who)
        local = who.reach == "local"  # else no path of the machine leaves
        self._roots = {kb.name: str(kb.path) for kb in config.all_kbs()} if local else {}

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        raise absent(f"svc.{name}")

    def close(self) -> None:
        close = getattr(self.engine, "close", None)
        if close:
            close()

    # -- shapes ---------------------------------------------------------------

    def _row(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """The flat row, its path placed for a local caller: the surface's job."""
        row = to_row(record, root=self._roots.get(record["kb"]))
        if not record.get("native"):
            _spread(row)
        return row

    def _backlink_row(self, link: Mapping[str, Any]) -> dict[str, Any]:
        """``relation`` as the target reads it: the inverse of the word the
        source wrote, which is what crosses the line."""
        inverse = known_inverse_relation(link["relation"])
        row = _link_row(link)
        if "relation" not in (link.get("native") or {}):
            row |= {"relation": inverse or "related_to", "inverse_relation": inverse}
        return row

    def require_kb(self, name: str) -> Any:
        return self.config.require_kb(name)

    # -- reading --------------------------------------------------------------

    def _kb_of(self, entry_id: str, kb_name: str | None) -> str:
        if kb_name:
            return kb_name
        held = []
        for kb in self.session.call("kb.list")["kbs"]:
            try:
                self.session.call("entry.get", kb=kb["name"], id=entry_id)
                held.append(kb["name"])
            except EntryNotFoundError:
                continue
        if len(held) > 1:
            raise AmbiguousEntryError(entry_id, held)
        if not held:
            raise EntryNotFoundError(f"Entry '{entry_id}' not found")
        return held[0]

    def read_entry(self, entry_id: str, kb_name: str | None = None, **_: Any) -> dict[str, Any]:
        kb = self._kb_of(entry_id, kb_name)
        answer = self.session.call("entry.get", kb=kb, id=entry_id, links=True)
        row = self._row(answer["entry"])
        row["outlinks"] = [_link_row(link) for link in answer["links"]["out"]]
        if not answer["entry"].get("native"):
            row["links"] = [_written(link) for link in answer["links"]["out"]]
        row["backlinks"] = [self._backlink_row(link) for link in answer["links"]["in"]]
        return row

    def get_entries(
        self, ids: Iterable[tuple[str, str]], *, unreadable: Any = None, **_: Any
    ) -> list[dict[str, Any]]:
        rows = []
        for entry_id, kb in dict.fromkeys(ids):
            try:
                row = self._row(self.session.call("entry.get", kb=kb, id=entry_id)["entry"])
                # A batch says what a listing does, less than one read says.
                rows.append({k: v for k, v in row.items() if k not in ("content_hash", "derived")})
            except (EntryNotFoundError, KBNotFoundError):
                continue
            except EntryUnreadableError as exc:
                if unreadable is not None:
                    told = {"code": exc.error_code, "message": public_text(exc)}
                    unreadable.append({"entry_id": entry_id, "kb_name": kb, **told})
        return rows

    def split_gone_kb_pairs(self, ids: list[tuple[str, str]], **_: Any) -> Any:
        return ids, []

    def get_entry(self, entry_id: str, kb_name: str | None = None, **_: Any) -> Any:
        try:
            return self.read_entry(entry_id, kb_name)
        except EntryNotFoundError:
            return None

    def require_entry(self, entry_id: str, kb_name: str | None = None, **_: Any) -> dict[str, Any]:
        return self.read_entry(entry_id, kb_name)

    def get_backlinks(
        self, entry_id: str, kb_name: str, *, link_origin: str = "wikilink", **_: Any
    ):
        links = self.session.call(
            "index.links", kb=kb_name, id=entry_id, direction="in", origin=link_origin
        )
        said = ("origin",) if link_origin == "all" else ()
        return [{**self._backlink_row(k), **{n: k[n] for n in said}} for k in links["in"]]

    def protocol_query(self, where: Any = None, agg: Any = None, **_: Any) -> Any:
        """The clauses as sent: the engine reads them."""
        if not where and not agg:
            return None
        return SimpleNamespace(where=where, agg=agg, notes=None)

    def protocol_notices(self, query: Any, kb_name: str | None = None, **_: Any) -> list[str]:
        """What the engine said with its answer, or would say if asked first."""
        if query.notes is None:
            asked = self._filters(kb_name, where=query)
            query.notes = self.session.call("index.query", limit=0, **asked)["notes"]
        return list(query.notes)

    def _filters(
        self,
        kb_name: str | None = None,
        entry_type: str | None = None,
        tag: str | None = None,
        status: str | None = None,
        min_importance: int | None = None,
        where: Any = None,
        include_archived: bool = False,
    ) -> dict[str, Any]:
        clauses: list[Any] = list(where.where or []) if where is not None else []
        if isinstance(clauses, str):
            clauses = [clauses]
        if status:
            clauses.append({"path": "status", "op": "=", "value": status})
        if min_importance is not None:
            clauses.append({"path": "importance", "op": ">=", "value": min_importance})
        given = {
            "kb": kb_name,
            "types": [entry_type] if entry_type else None,
            "tags": [tag] if tag else None,
            "where": clauses or None,
            "archived": True if include_archived else None,
        }
        return {k: v for k, v in given.items() if v is not None}

    def list_entries(
        self,
        kb_name: str | None = None,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        limit: int = 50,
        offset: int = 0,
        include_warnings: bool = False,
        where: Any = None,
        **filters: Any,
    ) -> list[dict[str, Any]]:
        if sort_by not in _SORTS:
            raise absent(f"a listing sorted by `{sort_by}`")
        answer = self.session.call(
            "index.query",
            sort=_SORTS[sort_by],
            order=sort_order,
            limit=limit,
            offset=offset,
            include=["fields", "body", "native"],
            **self._filters(kb_name, where=where, **filters),
        )
        if where is not None:
            where.notes = answer["notes"]
        return [self._row(hit) for hit in answer["hits"]]

    def count_entries(self, kb_name: str | None = None, where: Any = None, **filters: Any) -> int:
        asked = self._filters(kb_name, where=where, **filters)
        return self.session.call("index.query", limit=1, **asked)["total"]

    def aggregate(self, query: Any, **filters: Any) -> dict[str, Any]:
        answer = self.session.call(
            "index.aggregate", agg=query.agg, **self._filters(where=query, **filters)
        )
        query.notes = answer.pop("notes")
        return answer

    def aggregate_search(
        self, query: Any, text: str, *, mode: str = "keyword", **asked: Any
    ) -> dict[str, Any]:
        for name in ("date_from", "date_to", "fips", "state"):
            if asked.pop(name, None):
                raise absent(f"a total of a search with `{name}`")
        lists = {"types": asked.pop("entry_types", None)}
        lists["exclude_types"] = asked.pop("exclude_types", None)
        answer = self.session.call(
            "index.aggregate",
            agg=query.agg,
            text=text,
            mode=mode,
            **self._filters(where=query, **asked),
            **{k: v for k, v in lists.items() if v},
        )
        query.notes = answer.pop("notes")
        return answer

    def get_timeline(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        min_importance: int = 1,
        kb_name: str | None = None,
        limit: int = 50,
        offset: int = 0,
        sort_order: str = "asc",
        **_: Any,
    ) -> list[dict[str, Any]]:
        """Dated entries by the `date` field as text, as `pyrite timeline` has
        always compared it; `temporal` would find spans and months too."""
        bounds = [(">=", date_from or "0000-01-01"), ("<=", date_to)]
        clauses = [{"path": "date", "op": op, "value": v} for op, v in bounds if v]
        if min_importance > 1:
            clauses.append({"path": "importance", "op": ">=", "value": min_importance})
        answer = self.session.call(
            "index.query",
            sort="date",
            order=sort_order,
            limit=limit,
            offset=offset,
            include=["fields", "body", "native"],
            where=clauses,
            **({"kb": kb_name} if kb_name else {}),
        )
        said = ("id", "kb_name", "title", "date", "importance", "location", "summary")
        rows = [self._row(hit) for hit in answer["hits"]]
        return [{k: row.get(k) for k in (*said, "entry_type", "status")} for row in rows]

    def recent(
        self,
        kb_name: str | None = None,
        entry_type: str | None = None,
        since: Any = None,
        limit: int = 20,
        offset: int = 0,
        include_warnings: bool = False,
        **_: Any,
    ) -> tuple[list[dict[str, Any]], int]:
        if since is not None:
            raise absent("entries changed since a time")
        rows = self.list_entries(kb_name, limit=limit, offset=offset, entry_type=entry_type)
        return rows, self.count_entries(kb_name, entry_type=entry_type)

    def get_tags(
        self, kb_name: str | None = None, limit: int = 100, prefix: str | None = None, **_: Any
    ) -> list[dict[str, Any]]:
        given = {"kb": kb_name} if kb_name else {}
        if prefix:
            raise absent("tags by prefix")
        return self.session.call("index.tags", limit=limit, **given)["tags"]

    def search_response(self, query: str, **asked: Any) -> dict[str, Any]:
        for name in ("expand", "date_from", "date_to", "fips", "state"):
            if asked.get(name):
                raise absent(f"a search with `{name}`")
        filters = {
            "kb": asked.get("kb_name"),
            "types": asked.get("entry_types"),
            "exclude_types": asked.get("exclude_types"),
            "tags": asked.get("tags"),
        }
        clauses = self._filters(status=asked.get("status"), where=asked.get("where")).get("where")
        answer = self.session.call(
            "index.query",
            text=query,
            mode=asked.get("mode") or "keyword",
            limit=asked["limit"],
            offset=asked.get("offset", 0),
            archived=bool(asked.get("include_archived")),
            include=["fields", "body", "snippet", "native"],
            **{k: v for k, v in filters.items() if v},
            **({"where": clauses} if clauses else {}),
        )
        results = []
        for hit in answer["hits"]:
            found = dict(hit.get("found") or {})
            results.append({**self._row(hit), **found})
        # What the page is worth. An engine that does not say leaves it unsaid.
        worth = answer.get("search") or {
            "match": "weak",
            "match_basis": "the engine does not say how good its matches are",
            "legs_run": [asked.get("mode") or "keyword"],
        }
        said = asked.get("warnings")
        said = [] if said is None else said
        said += [note for note in answer["notes"] if note not in said]
        notes = {"warnings": said} if said else {}
        return {"results": results, "has_more": answer["more"], **worth, **notes}

    # -- writing --------------------------------------------------------------

    def create(
        self, kb_name: str, spec: Mapping[str, Any], *, allow_undeclared: bool = False, **_: Any
    ) -> Any:
        fields = {k: v for k, v in spec.items() if k not in ("entry_type", "type", "body", "id")}
        if str(fields.get("importance")).isdecimal():
            fields["importance"] = int(fields["importance"])  # a command line has only text
        if allow_undeclared:
            raise absent("a create of a type the KB does not declare")
        given = {"id": spec["id"]} if spec.get("id") else {}
        return self._written(
            self.session.call(
                "entry.create",
                kb=kb_name,
                type=spec.get("entry_type") or spec.get("type"),
                fields=fields,
                body=spec.get("body") or "",
                **given,
            )
        )

    def update(
        self,
        entry_id: str,
        kb_name: str,
        updates: Mapping[str, Any],
        *,
        append: Mapping[str, Any] | None = None,
        remove: Mapping[str, Any] | None = None,
        unset: Iterable[str] | None = None,
        content_hash: str | None = None,
        **_: Any,
    ) -> Any:
        ops: list[dict[str, Any]] = []
        for name, value in updates.items():
            if name == "body":
                ops.append({"op": "body", "value": value})
            else:
                ops.append({"op": "set", "field": name, "value": value})
        for op, items in (("append", append), ("remove", remove)):
            for name, value in (items or {}).items():
                for one in value if isinstance(value, list) else [value]:
                    ops.append({"op": op, "field": name, "value": one})
        ops += [{"op": "unset", "field": name} for name in unset or ()]
        guard = {"if_hash": content_hash} if content_hash else {}
        return self._written(
            self.session.call("entry.edit", kb=kb_name, id=entry_id, ops=ops, **guard)
        )

    def _written(self, answer: Mapping[str, Any]) -> Any:
        return SimpleNamespace(
            entry=model(answer["entry"]),
            warnings=answer["warnings"],
            changed=answer["changed"],
            locked=answer.get("locked", True),
            not_moved=answer.get("not_moved"),
            removed=answer.get("removed"),
            not_found=answer.get("not_found"),
        )

    def delete_entry(self, entry_id: str, kb_name: str, **_: Any) -> Any:
        inbound = self.session.call("index.links", kb=kb_name, id=entry_id, direction="in")["in"]
        answer = self.session.call("entry.delete", kb=kb_name, id=entry_id)
        left = [
            {"id": link["id"], "kb_name": link["kb"], "relation": link["relation"]}
            for link in inbound
            if (link["kb"], link["id"]) != (kb_name, entry_id)
        ]
        return _Deleted(left, answer.get("links_left") or [], answer["warnings"])

    def rename_entry(self, old_id: str, new_id: str, kb_name: str, **asked: Any) -> dict[str, Any]:
        if asked.get("dry_run") or not asked.get("update_links", True):
            raise absent("a rename that is a dry run or leaves the links")
        answer = self.session.call("entry.rename", kb=kb_name, id=old_id, to=new_id)
        said = {"renamed": answer["changed"], "old_id": old_id, "new_id": answer["id"]}
        return said | (answer.get("native") or {"warnings": answer["warnings"]})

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
        from ..services.kb_service import _norm_relation, _same_target, check_link_spec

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

    # -- the index ------------------------------------------------------------

    def sync(self, kb_name: str | None = None) -> dict[str, Any]:
        return self.session.call("index.sync", **({"kb": kb_name} if kb_name else {}))


class _Deleted:
    def __init__(self, inbound: list[dict[str, Any]], left: list[Any], warnings: list[Any]):
        self.inbound_links, self.links_left, self._warnings = inbound, left, warnings

    def as_dict(self) -> dict[str, Any]:
        return {
            "deleted": True,
            "inbound_links": self.inbound_links,
            "inbound_link_count": len(self.inbound_links),
            "links_left": self.links_left,
            "warnings": self._warnings,
        }


def _link_row(link: Mapping[str, Any]) -> dict[str, Any]:
    row = {
        "id": link["id"],
        "kb_name": link["kb"],
        "title": link.get("title"),
        "entry_type": link.get("type"),
        "relation": link["relation"],
        "forward_relation": link["relation"],
        "resolved": link["resolved"],
    }
    return row | (link.get("native") or {})


def _written(link: Mapping[str, Any]) -> dict[str, Any]:
    """One of an entry's ``links``: what a read lists, whichever way it was written."""
    return {
        "target_id": link["id"],
        "target_kb": link["kb"],
        "relation": link["relation"],
        "note": link.get("note") or "",
    }


def _spread(row: dict[str, Any]) -> None:
    """A read of one entry prints its own fields at the top, not under ``metadata``."""
    bag = row.get("metadata") or {}
    for name in list(bag):
        if name not in row:
            row[name] = bag.pop(name)
