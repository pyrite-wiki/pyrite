"""Overlay search backend for per-user diff indexes.

Wraps a main (shared) backend and a diff (per-user) backend.
Read operations merge results with diff-wins-on-ID-collision semantics.
Write operations go only to the diff backend.

Used by the worktree collaboration system (ADR-0024) so users see their
own pending edits overlaid on the shared main index.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...protocols.compile import Context, merge_groups
from ...protocols.graph import Key
from ...protocols.query import ProtocolQuery
from ...protocols.relations import Relation, both_ways
from .protocol import DEFAULT_MIN_SIMILARITY, EmbeddedRowIds, SearchBackend, SemanticRows

#: Rows requested per call when the merge pages through a half's results.
#: The merge needs every row of both halves before it can order and slice, so
#: it pages instead of asking for one fixed-size window (#2150).
_MERGE_PAGE_SIZE = 1000

#: Where a change set records an entry it deleted from main (#2150). The table
#: lives in the diff database, so it travels with the change set, and the
#: overlay creates it on first use: a diff database that never deletes from
#: main never gets the table.
_TOMBSTONE_DDL = (
    "CREATE TABLE IF NOT EXISTS overlay_tombstone ("
    "entry_id TEXT NOT NULL, kb_name TEXT NOT NULL, PRIMARY KEY (entry_id, kb_name))"
)


class OverlaySearchBackend:
    """Overlays a user's diff index on top of the shared main index.

    Read operations: query both, diff wins on entry ID collision.
    Write operations: only hit the diff backend.
    """

    def __init__(self, main: SearchBackend, diff: Any):
        self._main = main
        self._diff = diff

    @property
    def capabilities(self) -> set[Any]:
        """Whatever both halves can do.

        The overlay is only as capable as its weaker half for anything it has
        to combine, so the intersection is the honest answer. ``FILTERED_
        SEMANTIC`` (#56) survives it because ``search_semantic`` delegates
        straight to main with every filter passed through — main's guarantee
        is the overlay's guarantee, and both in-tree backends declare it.
        """
        main = getattr(self._main, "capabilities", set()) or set()
        diff = getattr(self._diff, "capabilities", set()) or set()
        return set(main) & set(diff)

    def close(self) -> None:
        # Don't close main — it's shared. Only close diff.
        self._diff.close()

    # ── write operations → diff only ────────────────────────────────

    def upsert_entry(self, entry_data: dict[str, Any]) -> None:
        self._diff.upsert_entry(entry_data)
        # A write brings the entry back: it is the diff's row now.
        self._clear_tombstone(entry_data["id"], entry_data["kb_name"])

    def delete_entry(self, entry_id: str, kb_name: str) -> bool:
        """Delete from the change set; hide an entry that main holds.

        Main is shared and read-only here, so a main entry is hidden by a
        tombstone in the diff database (#2150). Returns True when the entry
        was visible through the overlay before the call.
        """
        was_visible = self.get_entry(entry_id, kb_name) is not None
        self._diff.delete_entry(entry_id, kb_name)
        if self._main.get_entry(entry_id, kb_name) is not None:
            self._add_tombstone(entry_id, kb_name)
        return was_visible

    # ── tombstones ──────────────────────────────────────────────────

    def _tombstone_cursor(self):
        return self._diff._raw_cursor()

    def _add_tombstone(self, entry_id: str, kb_name: str) -> None:
        with self._tombstone_cursor() as cur:
            cur.execute(_TOMBSTONE_DDL)
            cur.execute(
                "INSERT OR IGNORE INTO overlay_tombstone (entry_id, kb_name) VALUES (?, ?)",
                (entry_id, kb_name),
            )
            self._diff._raw_conn.commit()

    def _clear_tombstone(self, entry_id: str, kb_name: str) -> None:
        with self._tombstone_cursor() as cur:
            if not self._has_tombstone_table(cur):
                return
            cur.execute(
                "DELETE FROM overlay_tombstone WHERE entry_id = ? AND kb_name = ?",
                (entry_id, kb_name),
            )
            self._diff._raw_conn.commit()

    @staticmethod
    def _has_tombstone_table(cur: Any) -> bool:
        return (
            cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'overlay_tombstone'"
            ).fetchone()
            is not None
        )

    def _tombstones(self) -> set[tuple[str, str]]:
        """The ``(id, kb_name)`` of every main entry this change set deleted."""
        with self._tombstone_cursor() as cur:
            if not self._has_tombstone_table(cur):
                return set()
            rows = cur.execute("SELECT entry_id, kb_name FROM overlay_tombstone").fetchall()
        return {(row[0], row[1]) for row in rows}

    def _without_tombstoned(
        self,
        rows: list[dict[str, Any]],
        id_field: str = "id",
        kb_field: str = "kb_name",
        tombstones: set[tuple[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        dead = self._tombstones() if tombstones is None else tombstones
        if not dead:
            return rows
        return [r for r in rows if (r.get(id_field), r.get(kb_field)) not in dead]

    @staticmethod
    def _all_pages(
        fetch: Callable[[int, int], list[dict[str, Any]]],
        key_fields: tuple[str, ...] = ("id", "kb_name"),
    ) -> list[dict[str, Any]]:
        """Every row ``fetch(limit, offset)`` can return, one page at a time.

        A half's sort can tie (search ranks, backlinks without an ORDER BY),
        so two offset pages may repeat a row or skip one. Offsets count fetched
        rows, not kept rows, and repeats are dropped on ``key_fields``.
        """
        rows: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        fetched = 0
        while True:
            page = fetch(_MERGE_PAGE_SIZE, fetched)
            fetched += len(page)
            for row in page:
                key = tuple(row.get(field, "") for field in key_fields)
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
            if len(page) < _MERGE_PAGE_SIZE:
                return rows

    def _window(self, limit: int) -> int:
        """Rows to ask main for so *limit* survive the merge.

        Main rows the diff overrides or a tombstone hides drop out of the
        merge, so main is asked for that many extra.
        """
        return limit + len(self._tombstones()) + self._diff_row_count()

    def _diff_window(self) -> int:
        """Rows to ask the diff for so none of its overrides is cut off.

        A main hit whose edited version sorts past the diff's own *limit*
        would otherwise come back stale.
        """
        return max(self._diff_row_count(), 1)

    def _diff_row_count(self) -> int:
        return self._diff.count_entries(include_archived=True)

    # ── protocol queries: resolved over both halves, then asked of each ──

    @property
    def _diff_backend(self) -> Any:
        """The diff's own backend: it is handed in as a ``PyriteDB`` or as one."""
        return getattr(self._diff, "backend", self._diff)

    def _overridden(self) -> set[Key]:
        """The entries main does not answer for: changed or deleted here."""
        rows = self._diff_backend._exec("SELECT id, kb_name FROM entry")
        return self._tombstones() | {(r["id"], r["kb_name"]) for r in rows}

    def _still_mains(
        self, main: list[dict[str, Any]], diff: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """``main`` without the rows the change set answers for otherwise: an
        entry it deleted, or edited so that it no longer matches. The edited
        entries that still match stay, for the merge to replace in place."""
        gone = self._overridden() - {(r["id"], r["kb_name"]) for r in diff}
        return self._without_tombstoned(main, tombstones=gone)

    def _protocol_halves(
        self,
        where: ProtocolQuery | None,
        kb_name: str | None,
        kb_names: set[str] | list[str] | None,
    ) -> tuple[ProtocolQuery | None, ProtocolQuery | None]:
        """``where`` for main and for the diff.

        A clause about a second entry (a walk, a dependency, a shared
        identifier) is answered over both halves first; the rest is about an
        entry's own rows, which are all in the half that holds the entry.
        """
        if where is None:
            return None, None
        from .protocol_ops import scope

        main: Any = self._main
        resolved, notes = where.resolve(
            self,
            dialect=main.protocol_dialect,
            kbs=scope(kb_name, kb_names),
            done_keys=lambda: self._done_keys(scope(kb_name, kb_names)),
            split=True,
        )
        where.notes.extend(n for n in notes if n not in where.notes)
        return (
            resolved.without(
                self._overridden(), dialect=main.protocol_dialect, rtree=main.protocol_rtree
            ),
            resolved.without(set(), dialect="sqlite", rtree=self._diff_backend.protocol_rtree),
        )

    def _done_keys(self, kbs: list[str] | None) -> list[str]:
        """Tasks their children finished, each half read as it stands, as
        ``status=`` is today: a task whose children are split between the
        halves keeps its file's status."""
        from .. import effective_status

        main: Any = self._main
        return sorted(
            {
                key
                for half in (main, self._diff_backend)
                for key in effective_status.derived_done_keys(half._session, None, kbs)
            }
        )

    def protocol_step(self, keys: Any, **kwargs: Any) -> set[Key]:
        main: Any = self._main
        mine: set[Key] = main.protocol_step(keys, **kwargs, exclude=self._overridden())
        theirs: set[Key] = self._diff_backend.protocol_step(keys, **kwargs)
        return mine | theirs

    def protocol_keys(self, entry_id: str, kbs: list[str] | None) -> set[Key]:
        main: Any = self._main
        kept: set[Key] = main.protocol_keys(entry_id, kbs) - self._tombstones()
        theirs: set[Key] = self._diff_backend.protocol_keys(entry_id, kbs)
        return kept | theirs

    def protocol_identifiers(self, keys: Any) -> set[tuple[str, str]]:
        main: Any = self._main
        kept = set(keys) - self._overridden()
        mine: set[tuple[str, str]] = main.protocol_identifiers(kept)
        theirs: set[tuple[str, str]] = self._diff_backend.protocol_identifiers(keys)
        return mine | theirs

    def protocol_reports(self, protocols: Any, kbs: list[str] | None) -> Counter[Any]:
        main: Any = self._main
        mine: Counter[Any] = main.protocol_reports(protocols, kbs, exclude=self._overridden())
        theirs: Counter[Any] = self._diff_backend.protocol_reports(protocols, kbs)
        return mine + theirs

    def protocol_stamp(self, kb_name: str) -> dict[str, str]:
        main: Any = self._main
        return {**self._diff_backend.protocol_stamp(kb_name), **main.protocol_stamp(kb_name)}

    def set_protocol_stamp(self, kb_name: str, bindings: dict[str, str]) -> None:
        self._diff_backend.set_protocol_stamp(kb_name, bindings)

    def stamp_first(self, kb_name: str, entry_type: str, binding: str) -> None:
        main: Any = self._main
        if entry_type not in main.protocol_stamp(kb_name) and not main.protocol_held(
            kb_name, entry_type
        ):
            self._diff_backend.stamp_first(kb_name, entry_type, binding)

    def protocol_kb_names(self) -> set[str]:
        main: Any = self._main
        mine: set[str] = main.protocol_kb_names()
        theirs: set[str] = self._diff_backend.protocol_kb_names()
        return mine | theirs

    def protocol_waiting(self, relations: list[Relation], context: Context) -> set[Key]:
        """Dependencies and statuses can be in different halves, so the join is
        made here: the dag edges of both, against the unsettled of both."""
        names, backs = both_ways(relations)
        dead = self._overridden()
        done = set(context.done_keys)
        unsettled: set[Key] = set()
        edges: set[tuple[Key, Key]] = set()
        halves: list[tuple[Any, set[Key]]] = [(self._main, dead), (self._diff_backend, set())]
        for half, gone in halves:
            for row in half.protocol_unsettled(context.kbs):
                if row not in gone and f"{row[1]}\x1f{row[0]}" not in done:
                    unsettled.add(row)
            for owner, source, target, relation in half.protocol_edges(
                [*names, *backs], context.kbs
            ):
                if owner not in gone:
                    edges.add((source, target) if relation in names else (target, source))
        return {a for a, b in edges if b in unsettled}

    def aggregate(self, query: ProtocolQuery, **filters: Any) -> dict[str, Any]:
        halves = self._protocol_halves(query, filters.get("kb_name"), filters.get("kb_names"))
        main, diff = (
            half.aggregate_rows(one, limit=None, **filters)  # type: ignore[union-attr]
            for half, one in zip((self._main, self._diff_backend), halves, strict=True)
        )
        return merge_groups([main[0], diff[0]], main[1])

    # ── entry CRUD reads → merge ────────────────────────────────────

    def get_entry(self, entry_id: str, kb_name: str) -> dict[str, Any] | None:
        # Diff wins if present
        diff_entry = self._diff.get_entry(entry_id, kb_name)
        if diff_entry is not None:
            return diff_entry
        if (entry_id, kb_name) in self._tombstones():
            return None
        return self._main.get_entry(entry_id, kb_name)

    def entry_ids_folding_like(self, entry_id: str, kb_name: str) -> list[str]:
        dead = self._tombstones()
        ids = {
            i
            for i in self._main.entry_ids_folding_like(entry_id, kb_name)
            if (i, kb_name) not in dead
        }
        ids.update(self._diff.entry_ids_folding_like(entry_id, kb_name))
        return sorted(ids)

    def entry_meta_states(self, ids: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
        # A row the diff holds is the diff's, with or without a state; a
        # tombstoned main row has none.
        dead = self._tombstones()
        in_diff = {(e["id"], e["kb_name"]) for e in self._diff.get_entries(ids)}
        out = {
            k: v
            for k, v in self._main.entry_meta_states(ids).items()
            if k not in dead and k not in in_diff
        }
        out.update(self._diff.entry_meta_states(ids))
        return out

    def get_entries(self, ids: list[tuple[str, str]]) -> list[dict[str, Any]]:
        main_entries = self._without_tombstoned(self._main.get_entries(ids))
        diff_entries = self._diff.get_entries(ids)
        # Build lookup by (id, kb_name) — diff wins
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for e in main_entries:
            merged[(e["id"], e["kb_name"])] = e
        for e in diff_entries:
            merged[(e["id"], e["kb_name"])] = e
        return list(merged.values())

    def get_tags_for_entries(
        self, entry_ids: list[tuple[str, str]]
    ) -> dict[tuple[str, str], list[str]]:
        """Tags by the rule ``get_entries`` follows: the diff's entry wins, its
        tags with it, even when it has none; any other key reads main (#1986)."""
        from sqlalchemy import tuple_

        from ..models import Entry

        if not entry_ids:
            return {}
        in_diff = {
            (row[0], row[1])
            for row in self._diff._session.query(Entry.id, Entry.kb_name)
            .filter(tuple_(Entry.id, Entry.kb_name).in_(entry_ids))
            .all()
        }
        # A tombstone hides a main entry, so its key has no tags, as `get_entries`
        # has no row for it; a diff entry that came back (re-upsert) is not tombstoned.
        dead = self._tombstones() - in_diff
        tags = self._main.get_tags_for_entries(
            [k for k in entry_ids if k not in in_diff and k not in dead]
        )
        tags.update(self._diff.get_tags_for_entries(sorted(in_diff)))
        return {key: tags.get(key, []) for key in entry_ids}

    def list_entries(
        self,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
        entry_type: str | None = None,
        tag: str | None = None,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        limit: int = 50,
        offset: int = 0,
        include_archived: bool = False,
        status: str | None = None,
        min_importance: int | None = None,
        where: ProtocolQuery | None = None,
    ) -> list[dict[str, Any]]:
        wheres = self._protocol_halves(where, kb_name, kb_names)
        # The merge needs every row of both halves before it can order and
        # slice, so page through them (#2150).
        main_results, diff_results = (
            self._all_pages(
                lambda page, at, half=half, where=where: half.list_entries(
                    kb_name=kb_name,
                    kb_names=kb_names,
                    entry_type=entry_type,
                    tag=tag,
                    sort_by=sort_by,
                    sort_order=sort_order,
                    limit=page,
                    offset=at,
                    include_archived=include_archived,
                    status=status,
                    min_importance=min_importance,
                    where=where,
                )
            )
            for half, where in zip((self._main, self._diff), wheres, strict=True)
        )
        main_results = self._still_mains(main_results, diff_results)
        merged = self._merge_entry_lists(main_results, diff_results, sort_by, sort_order)
        return merged[offset : offset + limit] if limit else merged

    def count_entries(
        self,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
        entry_type: str | None = None,
        tag: str | None = None,
        include_archived: bool = False,
        status: str | None = None,
        min_importance: int | None = None,
        where: ProtocolQuery | None = None,
    ) -> int:
        # One definition of the set: whatever list_entries would return, so
        # the count cannot drift from it under any filter (#2150).
        return len(
            self.list_entries(
                kb_name=kb_name,
                kb_names=kb_names,
                entry_type=entry_type,
                tag=tag,
                limit=0,
                include_archived=include_archived,
                status=status,
                min_importance=min_importance,
                where=where,
            )
        )

    def get_distinct_types(
        self,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[str]:
        main_types = set(self._main.get_distinct_types(kb_name, kb_names))
        diff_types = set(self._diff.get_distinct_types(kb_name, kb_names))
        return sorted(main_types | diff_types)

    def get_entries_for_indexing(self, kb_name: str) -> list[dict[str, Any]]:
        return self._main.get_entries_for_indexing(kb_name)

    # ── search → merge ──────────────────────────────────────────────

    def keyword_searched_parts(self, query: str) -> list[str]:
        return self._main.keyword_searched_parts(query)

    def search(
        self,
        query: str,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
        entry_type: str | None = None,
        entry_types: list[str] | None = None,
        exclude_types: list[str] | None = None,
        tags: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int = 50,
        offset: int = 0,
        include_archived: bool = False,
        lifecycle: str | None = None,
        fips: str | None = None,
        state: str | None = None,
        status: str | None = None,
        non_empty: bool = False,
        where: ProtocolQuery | None = None,
    ) -> list[dict[str, Any]]:
        wheres = self._protocol_halves(where, kb_name, kb_names)
        main_results, diff_results = (
            self._all_pages(
                lambda page, at, half=half, where=where: half.search(
                    query,
                    kb_name=kb_name,
                    kb_names=kb_names,
                    entry_type=entry_type,
                    entry_types=entry_types or None,
                    exclude_types=exclude_types or None,
                    tags=tags,
                    date_from=date_from,
                    date_to=date_to,
                    limit=page,
                    offset=at,
                    include_archived=include_archived,
                    lifecycle=lifecycle,
                    fips=fips,
                    state=state,
                    status=status,
                    non_empty=non_empty,
                    where=where,
                )
            )
            for half, where in zip((self._main, self._diff), wheres, strict=True)
        )
        main_results = self._still_mains(main_results, diff_results)
        merged = self._merge_entry_lists(main_results, diff_results)
        return merged[offset : offset + limit] if limit else merged

    def search_by_tag(
        self, tag: str, kb_name: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        main = self._without_tombstoned(
            self._main.search_by_tag(tag, kb_name, limit=self._window(limit))
        )
        diff = self._diff.search_by_tag(tag, kb_name, limit=self._diff_window())
        return self._merge_entry_lists(main, diff)[:limit]

    def search_by_date_range(
        self,
        date_from: str,
        date_to: str,
        kb_name: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        main = self._without_tombstoned(
            self._main.search_by_date_range(date_from, date_to, kb_name, limit=self._window(limit))
        )
        diff = self._diff.search_by_date_range(
            date_from, date_to, kb_name, limit=self._diff_window()
        )
        return self._merge_entry_lists(main, diff)[:limit]

    def search_by_tag_prefix(
        self, prefix: str, kb_name: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        main = self._without_tombstoned(
            self._main.search_by_tag_prefix(prefix, kb_name, limit=self._window(limit))
        )
        diff = self._diff.search_by_tag_prefix(prefix, kb_name, limit=self._diff_window())
        return self._merge_entry_lists(main, diff)[:limit]

    # ── edge endpoints → merge ───────────────────────────────────────
    #
    # Endpoint rows are written only to the diff, so reading main alone
    # made a change set's edges invisible (#1733). Rows keyed by the edge
    # entry itself come from the diff wholesale when the diff holds that
    # entry; rows keyed by an endpoint combine both halves by the edge
    # entry they name.

    def get_edge_endpoints(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        if self._diff.get_entry(entry_id, kb_name) is not None:
            rows = self._diff.get_edge_endpoints(entry_id, kb_name)
            return self._fill_titles(rows, "endpoint_id", "endpoint_kb")
        if (entry_id, kb_name) in self._tombstones():
            return []
        return self._main.get_edge_endpoints(entry_id, kb_name)

    def get_edges_by_endpoint(self, endpoint_id: str, kb_name: str) -> list[dict[str, Any]]:
        diff_rows = self._diff.get_edges_by_endpoint(endpoint_id, kb_name)
        main_rows = [
            row
            for row in self._without_tombstoned(
                self._main.get_edges_by_endpoint(endpoint_id, kb_name)
            )
            if self._diff.get_entry(row["id"], row["kb_name"]) is None
        ]
        return main_rows + diff_rows

    def get_edges_between(self, id_a: str, id_b: str, kb_name: str) -> list[dict[str, Any]]:
        diff_rows = self._diff.get_edges_between(id_a, id_b, kb_name)
        main_rows = [
            row
            for row in self._without_tombstoned(self._main.get_edges_between(id_a, id_b, kb_name))
            if self._diff.get_entry(row["id"], row["kb_name"]) is None
        ]
        return main_rows + diff_rows

    # ── graph → merge ───────────────────────────────────────────────

    def get_backlinks(
        self,
        entry_id: str,
        kb_name: str,
        limit: int = 0,
        offset: int = 0,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> list[dict[str, Any]]:
        main, diff = (
            self._all_pages(
                lambda page, at, half=half: half.get_backlinks(
                    entry_id,
                    kb_name,
                    limit=page,
                    offset=at,
                    readable_kbs=readable_kbs,
                    link_origin=link_origin,
                ),
                key_fields=("id", "kb_name", "forward_relation", "prefix"),
            )
            for half in (self._main, self._diff)
        )
        main = self._without_tombstoned(main)
        # The inverse relation may be shared by distinct custom relations, and
        # one source may write the same target twice through two prefixes:
        # rows are per written link (#1009), so the prefix is part of the
        # identity this merge may collapse on (#1062).
        merged = self._merge_entry_lists(
            main, diff, key_fields=("id", "kb_name", "forward_relation", "prefix")
        )
        if limit:
            return merged[offset : offset + limit]
        return merged

    def get_outlinks(
        self,
        entry_id: str,
        kb_name: str,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> list[dict[str, Any]]:
        main = self._main.get_outlinks(
            entry_id, kb_name, readable_kbs=readable_kbs, link_origin=link_origin
        )
        diff = self._diff.get_outlinks(
            entry_id, kb_name, readable_kbs=readable_kbs, link_origin=link_origin
        )
        merged = self._merge_entry_lists(
            main, diff, key_fields=("id", "kb_name", "relation", "prefix")
        )
        dead = self._tombstones()
        if dead:
            # Main's join still sees a tombstoned target; the overlay does not.
            merged = [
                {**row, "title": None, "entry_type": None, "resolved": False}
                if (row.get("id"), row.get("kb_name")) in dead
                else row
                for row in merged
            ]
        return self._resolve_over_both(merged, readable_kbs)

    def _resolve_over_both(
        self,
        merged: list[dict[str, Any]],
        readable_kbs: set[str] | None,
    ) -> list[dict[str, Any]]:
        """``resolved`` as the overlay's reader sees it (#64).

        Each half computed ``resolved`` against its own ``entry`` table, but an
        entry exists in the overlay when either half holds it (``get_entry``):
        a link written in main to a target created in the diff, or the other way
        round, is resolved here though one half said it was not. Each row that
        is unresolved in the merge is looked up once, in one batch over both
        halves, and filled as the LEFT JOIN would have filled it. A row that
        stays unresolved names the readable KBs holding its id in either half.
        A target in a KB the caller cannot read stays unresolved and unnamed
        (ADR-0037 section 4).
        """
        unresolved = [row for row in merged if not row.get("resolved", True)]
        if not unresolved:
            return merged
        wanted = [
            (str(row["id"]), str(row["kb_name"]))
            for row in unresolved
            if readable_kbs is None or row["kb_name"] in readable_kbs
        ]
        found = {(e["id"], e["kb_name"]): e for e in self.get_entries(wanted)} if wanted else {}
        ids = sorted({str(row["id"]) for row in unresolved})
        names: dict[str, set[str]] = {}
        for half in (self._main, self._diff):
            for target, kbs in half.get_kbs_holding(ids, readable_kbs=readable_kbs).items():
                names.setdefault(target, set()).update(kbs)
        dead = self._tombstones()
        for target, kbs in names.items():
            kbs.difference_update({kb for kb in kbs if (target, kb) in dead})
        out = []
        for row in merged:
            if row.get("resolved", True):
                out.append(row)
                continue
            entry = found.get((str(row["id"]), str(row["kb_name"])))
            if entry is not None:
                out.append(
                    {
                        **{k: v for k, v in row.items() if k != "resolved_in_kbs"},
                        "title": entry["title"],
                        "entry_type": entry["entry_type"],
                        "resolved": True,
                    }
                )
            else:
                out.append({**row, "resolved_in_kbs": sorted(names.get(str(row["id"]), set()))})
        return out

    def get_graph_data(
        self,
        center: str | None = None,
        center_kb: str | None = None,
        kb_name: str | None = None,
        entry_type: str | None = None,
        depth: int = 2,
        limit: int = 500,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> dict[str, Any]:
        # For V1, graph comes from main only — diff entries are few
        # and merging graph BFS is complex. User's new entries won't
        # appear in graph until merged.
        return self._main.get_graph_data(
            center=center,
            center_kb=center_kb,
            kb_name=kb_name,
            entry_type=entry_type,
            depth=depth,
            limit=limit,
            readable_kbs=readable_kbs,
            link_origin=link_origin,
        )

    def get_most_linked(self, kb_name: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        # Ask for the tombstoned rows too, so dropping them leaves a full page.
        rows = self._main.get_most_linked(kb_name, limit + len(self._tombstones()))
        return self._without_tombstoned(rows)[:limit]

    def get_orphans(
        self,
        kb_name: str | None = None,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> list[dict[str, Any]]:
        return self._without_tombstoned(
            self._main.get_orphans(kb_name, readable_kbs=readable_kbs, link_origin=link_origin)
        )

    # ── tags → merge ────────────────────────────────────────────────

    def get_all_tags(
        self,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[tuple[str, int]]:
        main_tags = dict(self._main.get_all_tags(kb_name, kb_names=kb_names))
        diff_tags = dict(self._diff.get_all_tags(kb_name, kb_names=kb_names))
        merged = dict(main_tags)
        for tag, count in diff_tags.items():
            merged[tag] = merged.get(tag, 0) + count
        return sorted(merged.items(), key=lambda x: -x[1])

    def get_tags_as_dicts(
        self,
        kb_name: str | None = None,
        limit: int = 100,
        offset: int = 0,
        prefix: str | None = None,
        kb_names: set[str] | list[str] | None = None,
        *,
        literal_prefix: bool = False,
    ) -> list[dict[str, Any]]:
        # Delegate to main for V1 — tag counts from diff are minimal
        return self._main.get_tags_as_dicts(
            kb_name=kb_name,
            limit=limit,
            offset=offset,
            prefix=prefix,
            kb_names=kb_names,
            literal_prefix=literal_prefix,
        )

    # ── timeline → delegate to main ─────────────────────────────────

    def get_timeline(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        min_importance: int = 1,
        kb_name: str | None = None,
        limit: int = 50,
        offset: int = 0,
        sort_order: str = "asc",
        kb_names: set[str] | list[str] | None = None,
        status: str | None = None,
        exclude_status: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self._main.get_timeline(
            date_from=date_from,
            date_to=date_to,
            min_importance=min_importance,
            kb_name=kb_name,
            limit=limit,
            offset=offset,
            sort_order=sort_order,
            kb_names=kb_names,
            status=status,
            exclude_status=exclude_status,
        )

    # ── embeddings → delegate to main ───────────────────────────────

    @property
    def vec_available(self) -> bool:
        return self._main.vec_available

    def upsert_embedding(self, entry_id: str, kb_name: str, embedding: list[float]) -> bool:
        return self._diff.upsert_embedding(entry_id, kb_name, embedding)

    def search_semantic(
        self,
        embedding: list[float],
        kb_name: str | None = None,
        limit: int = 20,
        min_similarity: float = DEFAULT_MIN_SIMILARITY,
        entry_type: str | None = None,
        entry_types: list[str] | None = None,
        exclude_types: list[str] | None = None,
        tags: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        fips: str | None = None,
        state: str | None = None,
        status: str | None = None,
        include_archived: bool = False,
        kb_names: set[str] | list[str] | None = None,
        non_empty: bool = False,
        where: ProtocolQuery | None = None,
    ) -> list[dict[str, Any]]:
        # For V1, semantic search from main only. Filters pass straight through
        # so the overlay honours them exactly as main does (#56). Main is asked
        # for extra rows so tombstoned ones can be dropped without a short page.
        results = self._main.search_semantic(
            embedding,
            kb_name,
            limit + len(self._tombstones()) if limit else limit,
            min_similarity,
            kb_names=kb_names,
            entry_type=entry_type,
            entry_types=entry_types or None,
            exclude_types=exclude_types or None,
            tags=tags,
            date_from=date_from,
            date_to=date_to,
            fips=fips,
            state=state,
            status=status,
            include_archived=include_archived,
            non_empty=non_empty,
            where=self._protocol_halves(where, kb_name, kb_names)[0],
        )
        kept = self._without_tombstoned(results)
        rows = SemanticRows(kept[:limit] if limit else kept)
        # Keep main's "could not consider every candidate" signal (#668).
        rows.capped = getattr(results, "capped", False)
        return rows

    def has_embeddings(
        self, kb_name: str | None = None, kb_names: set[str] | list[str] | None = None
    ) -> bool:
        return self._main.has_embeddings(kb_name, kb_names)

    def embedding_stats(self) -> dict[str, Any]:
        return self._main.embedding_stats()

    def get_embedded_rowids(self) -> EmbeddedRowIds:
        return self._main.get_embedded_rowids()

    def get_entries_for_embedding(self, kb_name: str | None = None) -> list[dict[str, Any]]:
        return self._main.get_entries_for_embedding(kb_name)

    def delete_embedding(self, entry_id: str, kb_name: str) -> None:
        self._diff.delete_embedding(entry_id, kb_name)

    # ── object refs → merge ──────────────────────────────────────────
    #
    # Ref rows are written only to the diff, so reading main alone made a
    # change set's refs invisible (#1733). ``get_refs_from`` is keyed by
    # the source entry: the diff's rows replace main's wholesale for an
    # entry the diff holds, so a ref the diff removed does not reappear
    # from main. ``get_refs_to`` is keyed by the target: main's rows count
    # only for source entries the diff does not hold, plus all diff rows.

    def get_refs_from(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        if self._diff.get_entry(entry_id, kb_name) is not None:
            rows = self._diff.get_refs_from(entry_id, kb_name)
            return self._fill_titles(rows, "id", "kb_name")
        dead = self._tombstones()
        if (entry_id, kb_name) in dead:
            return []
        rows = self._main.get_refs_from(entry_id, kb_name)
        return self._fill_titles(rows, "id", "kb_name", from_main=True, tombstones=dead)

    def get_refs_to(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        diff_rows = self._diff.get_refs_to(entry_id, kb_name)
        main_rows = [
            row
            for row in self._without_tombstoned(self._main.get_refs_to(entry_id, kb_name))
            if self._diff.get_entry(row["id"], row["kb_name"]) is None
        ]
        return main_rows + diff_rows

    def _fill_titles(
        self,
        rows: list[dict[str, Any]],
        id_field: str,
        kb_field: str,
        *,
        from_main: bool = False,
        tombstones: set[tuple[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Resolve ``title``/``entry_type`` through the overlay (#1733, #2441).

        A ref or endpoint row read from the diff joins its target in the
        diff's own table; a target that exists only in main comes back
        titleless, so it is filled from main unless tombstoned. A row read
        from main joins main's table, so a target in the diff takes the
        diff's metadata and a tombstoned target is cleared to ``None``.
        """
        if not rows:
            return rows
        dead = self._tombstones() if tombstones is None else tombstones
        for row in rows:
            target_id = row[id_field]
            target_kb = row[kb_field]
            if from_main:
                diff_target = self._diff.get_entry(target_id, target_kb)
                if diff_target is not None:
                    row["title"] = diff_target["title"]
                    row["entry_type"] = diff_target["entry_type"]
                elif (target_id, target_kb) in dead:
                    row["title"] = None
                    row["entry_type"] = None
            elif row.get("title") is None and (target_id, target_kb) not in dead:
                target = self._main.get_entry(target_id, target_kb)
                if target is not None:
                    row["title"] = target["title"]
                    row["entry_type"] = target["entry_type"]
        return rows

    # ── folder queries → delegate to main ───────────────────────────

    def list_entries_in_folder(
        self,
        kb_name: str,
        folder_path: str,
        sort_by: str = "title",
        sort_order: str = "asc",
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return self._main.list_entries_in_folder(
            kb_name, folder_path, sort_by, sort_order, limit, offset
        )

    def count_entries_in_folder(self, kb_name: str, folder_path: str) -> int:
        return self._main.count_entries_in_folder(kb_name, folder_path)

    # ── global counts → delegate to main ────────────────────────────

    def get_global_counts(self, kb_names: set[str] | list[str] | None = None) -> dict[str, int]:
        return self._main.get_global_counts(kb_names=kb_names)

    # ── internal merge helper ───────────────────────────────────────

    @staticmethod
    def _merge_entry_lists(
        main: list[dict[str, Any]],
        diff: list[dict[str, Any]],
        sort_by: str | None = None,
        sort_order: str = "desc",
        *,
        key_fields: tuple[str, ...] = ("id", "kb_name"),
    ) -> list[dict[str, Any]]:
        """Merge rows with diff winning on identity collisions.

        Preserves order from main, replacing entries where diff has a
        newer version, and appending new-in-diff entries at the end.
        Entry/search callers use entry identity; link callers include the
        stored relation. A missing diff link does not hide a main link.
        """
        if not diff:
            return main

        diff_by_id: dict[tuple[str, ...], dict[str, Any]] = {}
        for e in diff:
            diff_by_id[tuple(e.get(field, "") for field in key_fields)] = e

        # Replace main entries where diff has an override
        merged = []
        seen_ids: set[tuple[str, ...]] = set()
        for e in main:
            key = tuple(e.get(field, "") for field in key_fields)
            seen_ids.add(key)
            if key in diff_by_id:
                merged.append(diff_by_id[key])
            else:
                merged.append(e)

        # Append entries only in diff (new entries)
        for key, e in diff_by_id.items():
            if key not in seen_ids:
                merged.append(e)

        # Re-sort if requested
        if sort_by:
            reverse = sort_order == "desc"
            # A missing value sorts first going up and last going down, as in SQLite.
            merged.sort(
                key=lambda e: (
                    (e.get(sort_by) is not None, e.get(sort_by) or 0)
                    if sort_by == "importance"
                    else (e.get(sort_by) is not None, e.get(sort_by) or "")
                ),
                reverse=reverse,
            )

        return merged


class WorktreeDB:
    """Proxy that routes search operations through an OverlaySearchBackend
    while forwarding app-state operations to the main DB.

    Behaves like a PyriteDB for KBService and other consumers.
    """

    #: Writes through this handle land in a user's change set, not on main:
    #: code that writes the shared index directly (a claim's compare-and-swap)
    #: checks this instead of writing main (ADR-0044 §1).
    is_change_set = True

    def __init__(
        self, main_db: Any, diff_db: Any, *, kb_roots: dict[str, tuple[Any, ...]] | None = None
    ):
        self._main = main_db
        self._diff = diff_db
        self._overlay = OverlaySearchBackend(main_db._backend, diff_db._backend)
        #: KB name -> the other copies of that KB this handle's rows may
        #: name: the user's working copy (a read with main's config) or
        #: main's folder (a write into the change set, whose config names the
        #: working copy). A row's file outside the configured root is read
        #: only inside one of these (``KBService._read_overlay_file``), never
        #: through a link out of it.
        self.kb_roots: dict[str, tuple[Any, ...]] = dict(kb_roots or {})

    @property
    def _backend(self):
        return self._overlay

    @property
    def backend(self):
        return self._overlay

    @property
    def vec_available(self):
        return self._main.vec_available

    @property
    def session(self):
        return self._main.session

    @property
    def _raw_conn(self):
        return self._main._raw_conn

    # Search/entry methods go through overlay
    def get_entry(self, entry_id: str, kb_name: str) -> dict[str, Any] | None:
        return self._overlay.get_entry(entry_id, kb_name)

    def get_entries(self, ids: list[tuple[str, str]]) -> list[dict[str, Any]]:
        return self._overlay.get_entries(ids)

    def entry_ids_folding_like(self, entry_id: str, kb_name: str) -> list[str]:
        return self._overlay.entry_ids_folding_like(entry_id, kb_name)

    def entry_meta_states(self, ids: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
        return self._overlay.entry_meta_states(ids)

    def search(self, query: str, **kwargs) -> list[dict[str, Any]]:
        return self._overlay.search(query, **kwargs)

    def list_entries(self, **kwargs) -> list[dict[str, Any]]:
        return self._overlay.list_entries(**kwargs)

    def count_entries(self, **kwargs) -> int:
        return self._overlay.count_entries(**kwargs)

    def get_backlinks(
        self,
        entry_id: str,
        kb_name: str,
        limit: int = 0,
        offset: int = 0,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> list[dict[str, Any]]:
        return self._overlay.get_backlinks(
            entry_id,
            kb_name,
            limit=limit,
            offset=offset,
            readable_kbs=readable_kbs,
            link_origin=link_origin,
        )

    def get_outlinks(
        self,
        entry_id: str,
        kb_name: str,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> list[dict[str, Any]]:
        return self._overlay.get_outlinks(
            entry_id, kb_name, readable_kbs=readable_kbs, link_origin=link_origin
        )

    # Derived-row reads (refs, edge endpoints) merge the change set like
    # the entry reads do (#1733); they are defined here, not forwarded to
    # main, for the same reason.
    def get_refs_from(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        return self._overlay.get_refs_from(entry_id, kb_name)

    def get_refs_to(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        return self._overlay.get_refs_to(entry_id, kb_name)

    def get_edge_endpoints(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        return self._overlay.get_edge_endpoints(entry_id, kb_name)

    def get_edges_by_endpoint(self, endpoint_id: str, kb_name: str) -> list[dict[str, Any]]:
        return self._overlay.get_edges_by_endpoint(endpoint_id, kb_name)

    def get_edges_between(self, id_a: str, id_b: str, kb_name: str) -> list[dict[str, Any]]:
        return self._overlay.get_edges_between(id_a, id_b, kb_name)

    def get_all_tags(self, kb_name: str | None = None) -> list[tuple[str, int]]:
        return self._overlay.get_all_tags(kb_name)

    def upsert_entry(self, entry_data: dict[str, Any]) -> None:
        return self._overlay.upsert_entry(entry_data)

    def delete_entry(self, entry_id: str, kb_name: str) -> bool:
        return self._overlay.delete_entry(entry_id, kb_name)

    def close(self):
        # Only close diff — main is shared
        self._diff.close()

    # Everything else: classified, never forwarded by default (ADR-0044 §1).
    #
    # A write through this handle lands in the change set. Before 2026-10-20
    # every method this class does not define went to main, so a change-set
    # write that touched another table (``register_kb`` from every create and
    # update) changed main for every reader. Now a name is forwarded only when
    # it is listed: reads go to main, KB-scoped writes go to the diff index,
    # instance-level writes are refused, and an unlisted name is an error, so a
    # new PyriteDB method is classified before it can be used through here
    # (tests/test_landing_rule.py walks PyriteDB and checks every name is).
    def __getattr__(self, name: str) -> Any:
        if name in _READS_FROM_MAIN or name in _RAW_HANDLES:
            return getattr(self._main, name)
        if name in _READ_SQL_ONLY:
            return self._read_only_sql(self._main, name)
        if name in _WRITES_TO_DIFF:
            return getattr(self._diff, name)
        if name in _RECORDS_REFUSED:
            return _refuse(name, _RECORDS_REFUSED[name])
        if name in _WRITES_REFUSED:
            return _refuse(name, "an instance-level write, which has no place in a change set")
        raise AttributeError(
            f"WorktreeDB does not know whether {name!r} writes: classify it in "
            "overlay_backend.py before a change-set write uses it"
        )

    @staticmethod
    def _read_only_sql(main: Any, name: str) -> Any:
        """`execute_sql` on a change set: one statement that reads main's
        index and creates or changes no file.

        It runs on a read-only connection to main's database (a write fails
        with ``SQLITE_READONLY``), with an authorizer that admits only reading
        (`_READ_ONLY_ACTIONS`, `_READ_PRAGMAS`) and no attached database
        (``SQLITE_LIMIT_ATTACHED`` 0), so no statement form writes the index
        or creates or changes any file. A second statement is refused. It reads what main has committed. Rows come back as
        `execute_sql`'s do: a list of dicts, empty for a statement with none.
        """

        def run_read_only(sql: str, params: Any = None) -> list[dict]:
            import sqlite3

            path = getattr(main, "db_path", None)
            if path is None:  # not a SQLite index: nothing here can tell a read
                return _refuse(
                    name, "SQL on an index that is not SQLite, which a change set cannot check"
                )()
            # Main opened (and checked) this index through `_init_connection`;
            # this second connection only reads what main has committed.
            conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
            try:
                conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
                conn.set_authorizer(_authorize_read_only)
                conn.row_factory = sqlite3.Row
                try:
                    cursor = conn.execute(sql, params or {})
                    return [dict(row) for row in cursor.fetchall()]
                except sqlite3.DatabaseError as e:
                    code = getattr(e, "sqlite_errorcode", None)
                    if isinstance(e, sqlite3.ProgrammingError) and "one statement" in str(e):
                        raise _refusal(name, "more than one SQL statement") from e
                    if code in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_AUTH) or (
                        "too many attached" in str(e)
                    ):
                        raise _refusal(
                            name, "SQL that writes, which a change set cannot carry"
                        ) from e
                    raise
            finally:
                conn.close()

        return run_read_only


def _authorize_read_only(action: int, arg1: Any, arg2: Any, db: Any, trigger: Any) -> int:
    """The SQLite authorizer of a change set's `execute_sql`: reading only.

    Everything not listed is denied, so an action SQLite adds later is denied
    too. A PRAGMA is admitted only by name, and with an argument only where the
    argument names what to read (``table_info(entry)``), never a value to set.
    """
    import sqlite3

    if action in _READ_ONLY_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA:
        pragma = (arg1 or "").lower()
        if pragma in _READ_PRAGMAS and (arg2 is None or pragma in _READ_PRAGMAS_WITH_ARGUMENT):
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _read_only_action_codes() -> frozenset[int]:
    import sqlite3

    return frozenset(
        {
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_READ,
            sqlite3.SQLITE_FUNCTION,
            sqlite3.SQLITE_RECURSIVE,
        }
    )


_READ_ONLY_ACTIONS = _read_only_action_codes()

#: PRAGMAs that only report.
_READ_PRAGMAS = frozenset(
    {"application_id", "collation_list", "compile_options", "data_version", "database_list",
     "encoding", "foreign_key_list", "foreign_keys", "freelist_count", "function_list",
     "index_info", "index_list", "index_xinfo", "integrity_check", "journal_mode",
     "module_list", "page_count", "page_size", "pragma_list", "quick_check", "schema_version",
     "table_info", "table_list", "table_xinfo", "user_version"}
)  # fmt: skip

#: Of those, the ones whose argument names a table or index to report on.
_READ_PRAGMAS_WITH_ARGUMENT = frozenset(
    {"foreign_key_list", "index_info", "index_list", "index_xinfo", "integrity_check",
     "quick_check", "table_info", "table_list", "table_xinfo"}
)  # fmt: skip


def _refusal(name: str, why: str) -> Exception:
    from pyrite.exceptions import ChangeSetRecordRefusedError

    return ChangeSetRecordRefusedError(
        f"{name} is {why}. It is available to the operator, or after the change set merges."
    )


def _refuse(name: str, why: str) -> Callable[..., Any]:
    def refused(*args: Any, **kwargs: Any) -> Any:
        from pyrite.exceptions import ChangeSetRecordRefusedError

        raise ChangeSetRecordRefusedError(
            f"{name} is {why}. It is available to the operator, or after the change set merges."
        )

    return refused


#: Read-only: answered by the main index (the overlay methods above answer
#: the entry reads that must see the change set). Each is scanned for writes
#: by tests/test_landing_rule.py.
_READS_FROM_MAIN = frozenset(
    {
        "_SORT_COLUMNS", "_VALID_FK_REF", "_VALID_SQL_DEFAULT", "_VALID_SQL_IDENTIFIER",
        "_VALID_SQL_TYPE", "_repo_to_dict", "_review_to_dict", "_user_to_dict",
        "_validate_identifier", "_version_to_dict", "count_entries_in_folder",
        "entry_version_exists", "find_by_assignee", "find_by_location",
        "find_by_status", "find_overdue",
        "get_all_settings", "get_contributors", "get_distinct_types",
        "get_entries_for_indexing", "get_entry_version_file_path", "get_entry_versions",
        "get_global_counts", "get_graph_data", "get_kb_stats", "get_kbs_for_repo",
        "get_latest_review", "get_migration_status", "get_most_linked",
        "get_orphans", "get_related", "get_repo", "get_review",
        "get_reviews", "get_schema_version", "get_setting", "get_tag_tree", "get_tags_as_dicts",
        "get_timeline", "get_type_counts", "get_user", "get_workspace_repos",
        "list_entries_in_folder", "list_entry_version_rows", "list_repos", "recorded_version_hashes",
        "search_by_date_range",
        "search_by_tag", "search_by_tag_prefix",
    }
)  # fmt: skip

#: Runs the SQL it is given: forwarded to main for a read, refused otherwise.
_READ_SQL_ONLY = frozenset({"execute_sql"})

#: Handles onto main's connection and session: attributes, not writes. Reads
#: go through them, and so do two known writers: a claim's compare-and-swap
#: (which checks `is_change_set` and stays off main) and plugin side tables
#: (social votes, encyclopedia reviews, software-kb gates), which still reach
#: main -- a tracked follow-up, not covered by this classification.
_RAW_HANDLES = frozenset(
    {"db_path", "engine", "vec_load_error", "_fallback_lock", "_fallback_sessions", "_local",
     "_raw_lock", "_sa_conn", "_session_factory", "conn", "_raw_cursor", "request_handle",
     "session_scope", "_load_extensions", "_version_at_open"}
)  # fmt: skip

#: Writes a change-set write makes whose rows are rebuilt from files and git,
#: so nothing is lost when the diff index is discarded at merge:
#: - `register_kb`, `ensure_kb`, `update_kb_indexed`: the diff index's own row
#:   for the KB (path = the working copy); main's row is not the change set's
#:   to change.
#: - `upsert_entry_version`, `delete_entry_version`: entry history indexed
#:   from git commits, rebuilt from the merged history.
_WRITES_TO_DIFF = frozenset(
    {"register_kb", "ensure_kb", "update_kb_indexed", "upsert_entry_version",
     "delete_entry_version"}
)  # fmt: skip

#: Database-only records: no file behind them, so the merge, which discards the
#: diff index, would lose them, and main is not the change set's to write.
#: Refused from a change-set target (decided 2026-10-20); carrying them
#: through a merge is a follow-up.
_RECORDS_REFUSED = {
    "create_review": "a database-only review record, which a change set cannot carry",
    "delete_review": "a database-only review record, which a change set cannot carry",
    "execute_write_sql": "a database-only SQL write, which a change set cannot carry",
}

#: Instance-level writes (settings, users, repositories, the KB registry's
#: shape, schema and policy): no change-set write has a reason to make one.
_WRITES_REFUSED = frozenset(
    {"set_setting", "delete_setting", "upsert_user", "get_local_user", "insert_new_kb",
     "unregister_kb", "update_kb_default_role", "merge_registered_kbs", "register_repo",
     "insert_new_repo", "add_workspace_repo", "delete_repo", "delete_repo_by_id", "remove_workspace_repo", "link_kb_to_repo",
     "set_repo_upstream", "update_repo_synced", "update_workspace_role", "transaction",
     "_init_connection", "_run_migrations", "_create_plugin_tables",
     "_create_protocol_tables", "_create_table_from_def", "_record_private_policy", "_prepare_schema",
     "_repair_schema", "_dispose_after_failed_open"}
)  # fmt: skip
