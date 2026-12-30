"""A backend's side of the protocol tables: writing an entry's rows and
answering a ``ProtocolQuery`` (ADR-0056). Shared by SQLite and Postgres; the
SQL that differs is the compiler's (``pyrite/protocols/compile.py``)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from ...protocols import tables
from ...protocols.registry import REPORTS

if TYPE_CHECKING:
    from ...protocols.compile import Context
    from ...protocols.graph import Key
    from ...protocols.query import ProtocolQuery
    from ...protocols.relations import Relation


class ProtocolOps:
    """Mixed into ``BaseBackend``: uses its ``_session``, ``_exec`` and filters."""

    _session: Any
    _exec: Any

    #: Whether ``proto_location_rtree`` exists; asked once per backend.
    _rtree: bool | None = None

    @property
    def protocol_dialect(self) -> str:
        return str(self._session.get_bind().dialect.name)

    @property
    def protocol_rtree(self) -> bool:
        if self._rtree is None:
            self._rtree = self.protocol_dialect == "sqlite" and bool(
                self._exec("SELECT 1 FROM sqlite_master WHERE name = 'proto_location_rtree'")
            )
        return self._rtree

    # -- writes ---------------------------------------------------------------

    def _sync_protocol_rows(
        self, entry_id: str, kb_name: str, rows: dict[str, list[dict]], *, new: bool = False
    ) -> None:
        """Replace the entry's row in every protocol table, in the write's
        transaction. A ``new`` entry has none to take away: rows go with their
        entry (``ON DELETE CASCADE``)."""
        key = {"entry_id": entry_id, "kb_name": kb_name}
        for statement in () if new else tables.DELETES:
            self._session.execute(text(statement), key)
        for statement, params in tables.rows_for(entry_id, kb_name, rows):
            self._session.execute(text(statement), params)

    def protocol_stamp(self, kb_name: str) -> dict[str, str]:
        """``{type: fingerprint}`` the KB's rows were derived under. On the
        session, as the rest of a write is."""
        said = self._session.execute(
            text(f"SELECT bindings FROM {tables.STAMP} WHERE kb_name = :kb"), {"kb": kb_name}
        ).scalar()
        stamp: dict[str, str] = json.loads(said or "{}")
        return stamp

    def stamp_first(self, kb_name: str, entry_type: str, binding: str) -> None:
        """A KB's first entry of a type has its rows under today's slots; with
        others there, only a sync can say so (``_protocol_stale_paths``)."""
        stamp = self.protocol_stamp(kb_name)
        if entry_type not in stamp and self.protocol_held(kb_name, entry_type) == 1:
            self.set_protocol_stamp(kb_name, {**stamp, entry_type: binding})

    def protocol_held(self, kb_name: str, entry_type: str) -> int:
        """How many entries of the type the KB has: 0, 1, or 2 for more."""
        held = self._session.execute(
            text(
                "SELECT COUNT(*) FROM (SELECT 1 FROM entry WHERE kb_name = :kb "
                "AND entry_type = :type LIMIT 2) held"
            ),
            {"kb": kb_name, "type": entry_type},
        )
        return int(held.scalar())

    def set_protocol_stamp(self, kb_name: str, bindings: dict[str, str]) -> None:
        params = {
            "kb": kb_name,
            "layout": tables.LAYOUT,
            "bindings": json.dumps(bindings, sort_keys=True),
        }
        self._session.execute(
            text(
                f"INSERT INTO {tables.STAMP} (kb_name, layout, bindings) VALUES (:kb, :layout, :bindings) "
                "ON CONFLICT (kb_name) DO UPDATE SET layout = :layout, bindings = :bindings"
            ),
            params,
        )
        self._session.commit()

    def protocol_reports(
        self, protocols: Iterable[str], kbs: list[str] | None, *, exclude: set[Key] | None = None
    ) -> Counter[tuple[str, str, str]]:
        """``{(protocol, field, reason): entries}`` of the values that made no row."""
        params: dict[str, Any] = {}
        where = self._in("protocol", "p", sorted(protocols), params)
        where += self._in("kb_name", "kb", kbs, params)
        rows = self._exec(
            f"SELECT DISTINCT entry_id, kb_name, protocol, field, reason FROM {REPORTS} "
            f"WHERE 1 = 1{where}",
            params,
        )
        dead = exclude or set()
        return Counter(
            (r["protocol"], r["field"], r["reason"])
            for r in rows
            if (r["entry_id"], r["kb_name"]) not in dead
        )

    # -- the reads a query needs before it is one statement -------------------

    def _keys_from(self, keys: Iterable[Key]) -> tuple[str, dict[str, Any]]:
        """``keys`` as a derived table ``k(id, kb)`` from one bound JSON value."""
        params = {"keys": json.dumps(sorted(keys))}
        if self.protocol_dialect == "postgresql":
            return (
                "(SELECT x ->> 0 AS id, x ->> 1 AS kb FROM jsonb_array_elements(CAST(:keys AS jsonb)) x) k",
                params,
            )
        return (
            "(SELECT json_extract(value, '$[0]') AS id, json_extract(value, '$[1]') AS kb "
            "FROM json_each(:keys)) k",
            params,
        )

    @staticmethod
    def _in(column: str, name: str, values: list[str] | None, params: dict[str, Any]) -> str:
        if values is None:
            return ""
        if not values:
            return " AND 1 = 0"
        params.update({f"{name}{i}": v for i, v in enumerate(values)})
        return f" AND {column} IN ({', '.join(f':{name}{i}' for i in range(len(values)))})"

    def protocol_step(
        self,
        keys: Iterable[Key],
        *,
        forward: bool,
        relations: list[str] | None,
        origins: list[str] | None,
        kbs: list[str] | None,
        exclude: set[Key] | None = None,
    ) -> set[Key]:
        """One level of a walk: what ``keys`` point at, or what points at them.

        ``exclude`` drops the edges those entries assert (a change set answers
        for them)."""
        source, params = self._keys_from(keys)
        near, far = ("source", "target") if forward else ("target", "source")
        parts = []
        for table, owner_id, owner_kb, origin in (
            ("link", "source_id", "source_kb", "'wikilink'"),
            ("proto_edge", "entry_id", "kb_name", "v.origin"),
        ):
            where = self._in("v.relation", "rel", relations, params)
            where += self._in(origin, "org", origins, params)
            where += self._in(f"v.{owner_kb}", "kb", kbs, params)
            if table == "link":
                where += " AND COALESCE(v.target_resolved, 1) = 1"
            parts.append(
                f"SELECT v.{far}_id AS id, v.{far}_kb AS kb, v.{owner_id} AS oid, v.{owner_kb} AS okb "
                f"FROM {source} JOIN {table} v ON v.{near}_id = k.id AND v.{near}_kb = k.kb "
                f"WHERE 1 = 1{where}"
            )
        rows = self._exec(" UNION ".join(parts), params)
        dead = exclude or set()
        return {(r["id"], r["kb"]) for r in rows if (r["oid"], r["okb"]) not in dead}

    def protocol_keys(self, entry_id: str, kbs: list[str] | None) -> set[Key]:
        params: dict[str, Any] = {"id": entry_id}
        where = self._in("kb_name", "kb", kbs, params)
        rows = self._exec(f"SELECT id, kb_name FROM entry WHERE id = :id{where}", params)
        return {(r["id"], r["kb_name"]) for r in rows}

    def protocol_identifiers(self, keys: Iterable[Key]) -> set[tuple[str, str]]:
        source, params = self._keys_from(keys)
        rows = self._exec(
            f"SELECT v.scheme, v.norm FROM {source} JOIN proto_identifier v ON v.entry_id = k.id "
            "AND v.kb_name = k.kb WHERE v.kind = 'identifier'",
            params,
        )
        return {(r["scheme"], r["norm"]) for r in rows}

    def protocol_waiting(self, relations: list[Relation], context: Context) -> set[Key]:
        from ...protocols.compile import Compiler

        compiler = Compiler(replace(context, prefix="w"))
        rows = self._exec(compiler.waiting(relations), dict(compiler.params))
        return {tuple(r.values()) for r in rows}  # type: ignore[misc]

    def protocol_unsettled(self, kbs: list[str] | None) -> set[Key]:
        params: dict[str, Any] = {}
        where = self._in("kb_name", "kb", kbs, params)
        rows = self._exec(
            f"SELECT entry_id, kb_name FROM proto_status WHERE settled = 0{where}", params
        )
        return {(r["entry_id"], r["kb_name"]) for r in rows}

    def protocol_edges(
        self, relations: list[str], kbs: list[str] | None
    ) -> list[tuple[Key, Key, Key, str]]:
        """``(asserting entry, source, target, relation)`` of every such edge."""
        params: dict[str, Any] = {}
        where = self._in("relation", "rel", relations, params) + self._in(
            "kb_name", "kb", kbs, params
        )
        rows = self._exec(f"SELECT * FROM {tables.EDGES} v WHERE 1 = 1{where}", params)
        return [
            (
                (r["entry_id"], r["kb_name"]),
                (r["source_id"], r["source_kb"]),
                (r["target_id"], r["target_kb"]),
                r["relation"],
            )
            for r in rows
        ]

    def protocol_kb_names(self) -> set[str]:
        return {r["name"] for r in self._exec("SELECT name FROM kb")}

    # -- one condition, wherever a filter goes --------------------------------

    def resolve_protocols(
        self, query: ProtocolQuery, kb_name: str | None, kb_names: Iterable[str] | None
    ) -> ProtocolQuery:
        """The query with its walks done, limited to the KBs this read may see."""
        if query.context is not None:
            return query
        from .. import effective_status

        kbs = scope(kb_name, kb_names)
        resolved, notes = query.resolve(
            self,
            dialect=self.protocol_dialect,
            kbs=kbs,
            done_keys=lambda: effective_status.derived_done_keys(self._session, None, kbs),
            rtree=self.protocol_rtree,
        )
        query.notes.extend(n for n in notes if n not in query.notes)
        return resolved

    def protocol_condition(
        self,
        query: ProtocolQuery | None,
        kb_name: str | None,
        kb_names: Iterable[str] | None,
        *,
        alias: str = "e",
    ) -> tuple[str, dict[str, Any]]:
        """``(" AND ...", params)`` for a listing or a search; empty without a query."""
        if query is None or not (query.tree or query.context):
            return "", {}
        sql, params = self.resolve_protocols(query, kb_name, kb_names).condition(alias)
        return f" AND {sql}", params

    def aggregate_groups(
        self, query: ProtocolQuery, base: str, params: dict[str, Any], *, limit: int | None
    ) -> tuple[list[dict[str, Any]], Any]:
        sql, bound, shape = query.aggregate(base, limit=limit)
        return self._exec(sql, {**bound, **params}), shape

    def aggregate(self, query: ProtocolQuery, **filters: Any) -> dict[str, Any]:
        """The aggregate over the entries ``list_entries(**filters)`` would give."""
        from ...protocols.compile import MAX_GROUPS, merge_groups

        resolved = self.resolve_protocols(query, filters.get("kb_name"), filters.get("kb_names"))
        rows, shape = self.aggregate_rows(resolved, limit=MAX_GROUPS + 1, **filters)
        return merge_groups([rows], shape)

    def aggregate_rows(
        self, query: ProtocolQuery, *, limit: int | None, **filters: Any
    ) -> tuple[list[dict[str, Any]], Any]:
        base, params = self._listing_sql(**filters)
        return self.aggregate_groups(query, base, params, limit=limit)

    def _listing_sql(
        self,
        kb_name: str | None = None,
        kb_names: Iterable[str] | None = None,
        entry_type: str | None = None,
        tag: str | None = None,
        include_archived: bool = False,
        status: str | None = None,
        min_importance: int | None = None,
        text: str | None = None,
        entry_types: list[str] | None = None,
        exclude_types: list[str] | None = None,
        tags: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        fips: str | None = None,
        state: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """``list_entries``'s filters on ``e``, for a statement that is not a listing."""
        params: dict[str, Any] = {}
        sql = self._in("e.kb_name", "lkb", scope(kb_name, kb_names), params)
        if not include_archived:
            sql += " AND COALESCE(e.lifecycle, 'active') != 'archived'"
        if entry_type:
            sql += " AND e.entry_type = :l_type"
            params["l_type"] = entry_type
        sql += self._in("e.entry_type", "l_types", entry_types or None, params)
        if exclude_types:
            sql += (
                " AND NOT (1 = 1" + self._in("e.entry_type", "l_not", exclude_types, params) + ")"
            )
        for bound, op in ((date_from, ">="), (date_to, "<=")):
            if bound:
                name = "l_from" if op == ">=" else "l_to"
                sql += f" AND e.date {op} :{name}"
                params[name] = bound
        for column, value in (("fips", fips), ("state", state)):
            if value:
                sql += f" AND e.{column} = :l_{column}"
                params[f"l_{column}"] = value
        for number, name in enumerate([*([tag] if tag else []), *(tags or [])]):
            sql += (
                " AND EXISTS (SELECT 1 FROM entry_tag let JOIN tag lt ON lt.id = let.tag_id WHERE "
                f"let.entry_id = e.id AND let.kb_name = e.kb_name AND lt.name = :l_tag{number})"
            )
            params[f"l_tag{number}"] = name
        if status:
            from .. import effective_status

            view = None if kb_names is None else set(kb_names)
            keys = effective_status.derived_done_keys(self._session, kb_name, view)
            sql += f" AND {effective_status.status_sql('e.', keys, params)} = :l_status"
            params["l_status"] = status
        if min_importance is not None:
            sql += " AND e.importance >= :l_importance"
            params["l_importance"] = min_importance
        if text is not None:
            sql += (
                " AND e.fts_vector @@ plainto_tsquery('english', :l_text)"
                if self.protocol_dialect == "postgresql"
                else " AND e.rowid IN (SELECT rowid FROM entry_fts WHERE entry_fts MATCH :l_text)"
            )
            params["l_text"] = text
        return sql, params


def scope(kb_name: str | None, kb_names: Iterable[str] | None) -> list[str] | None:
    """The KBs a read covers: one, a set, or None for all."""
    if kb_names is None:
        return [kb_name] if kb_name else None
    names = sorted(kb_names)
    return [n for n in names if n == kb_name] if kb_name else names
