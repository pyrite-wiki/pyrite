"""
Wikilink Service — resolution, autocomplete, and wanted-page queries.

Extracted from KBService to slim it down. All methods are read-only
and use PyriteDB.execute_sql() for queries.
"""

import logging
from typing import Any

from ..config import PyriteConfig
from ..exceptions import AmbiguousEntryError
from ..storage.backends.base_backend import escape_like
from ..storage.database import PyriteDB
from .access_policy import named_kb
from .kb_resolver import readable_kb_named

logger = logging.getLogger(__name__)


def _scope_clause(
    column: str, readable_kbs: set[str] | None, tag: str = "scope"
) -> tuple[str, dict[str, Any]]:
    """An ``AND column IN (...)`` narrowing to the readable set, as named
    params ``:<tag>0``, ``:<tag>1``, ... (a distinct ``tag`` per clause when a
    query has two).

    None is the unscoped caller: no narrowing. An empty set matches nothing.
    """
    if readable_kbs is None:
        return "", {}
    if not readable_kbs:
        return " AND 1 = 0", {}
    names = sorted(readable_kbs)
    params = {f"{tag}{i}": name for i, name in enumerate(names)}
    placeholders = ",".join(f":{tag}{i}" for i in range(len(names)))
    return f" AND {column} IN ({placeholders})", params


class WikilinkService:
    """Wikilink resolution, autocomplete titles, and wanted-page queries.

    Every method takes ``readable_kbs``, the caller's readable set (None:
    unscoped), and pushes it into its SQL. A KB named inside a target's
    ``kb:`` or shortname prefix is authorized against the same set: one the
    caller cannot read is treated as an unknown prefix, which is how a KB
    that does not exist is treated (P-R2, P-R5).
    """

    def __init__(self, config: PyriteConfig, db: PyriteDB):
        self.config = config
        self.db = db

    def list_entry_titles(
        self,
        kb_name: str | None = None,
        query: str | None = None,
        limit: int = 500,
        *,
        readable_kbs: set[str] | None,
    ) -> list[dict[str, Any]]:
        """Lightweight listing of entry IDs and titles for wikilink autocomplete."""
        # `aliases` is the row's own column (#1001, decision 5); a file that
        # spells it under `metadata:` is still read there.
        sql = (
            "SELECT id, kb_name, entry_type, title, "
            "COALESCE(aliases, json_extract(metadata, '$.aliases')) as aliases "
            "FROM entry WHERE 1=1"
        )
        params: dict[str, Any] = {}

        if kb_name:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = kb_name
        scope_sql, scope_params = _scope_clause("kb_name", readable_kbs)
        sql += scope_sql
        params.update(scope_params)
        if query:
            sql += (
                " AND (title LIKE :q1 OR aliases LIKE :q2"
                " OR json_extract(metadata, '$.aliases') LIKE :q2)"
            )
            params["q1"] = f"%{query}%"
            params["q2"] = f"%{query}%"

        sql += " ORDER BY title COLLATE NOCASE LIMIT :limit"
        params["limit"] = limit

        return self.db.execute_sql(sql, params)

    def _prefixed_kb(self, prefix: str, readable_kbs: set[str] | None) -> str | None:
        """The KB a ``prefix:`` names -- a KB name or a shortname -- if the
        caller may read it. An unreadable KB is answered as an unknown
        prefix, which is what a KB that does not exist gets.

        The lookup is among the caller's readable KBs only, by full name and
        then by shortname (`kb_resolver.readable_kb_named`): a readable full
        name wins over another KB's shortname; a shortname is the readable
        KB that has it. A KB the caller cannot read is never consulted, so
        it never changes the answer -- neither one sharing the shortname nor
        one whose full name is the readable KB's shortname (#952, #965
        rounds 2 and 3)."""
        kb = readable_kb_named(self.config, prefix, readable_kbs)
        return kb.name if kb is not None else None

    def _one_or_ambiguous(self, rows: list[dict[str, Any]], target: str) -> dict[str, Any] | None:
        """The one row a pass found, or None; rows from more than one KB are
        refused (``AMBIGUOUS``), never picked by order (#528, #912). Several
        rows in one KB are that KB's own and keep the first, by id."""
        held = {r["kb_name"] for r in rows}
        if len(held) > 1:
            # Candidates in config order, as every other surface lists them.
            raise AmbiguousEntryError(
                target, [k.name for k in self.config.all_kbs() if k.name in held]
            )
        return rows[0] if rows else None

    def resolve_entry(
        self,
        target: str,
        kb_name: str | None = None,
        *,
        readable_kbs: set[str] | None,
    ) -> dict[str, Any] | None:
        """Resolve a wikilink target to an entry. Supports kb:id format for cross-KB links.

        ``kb_name`` is a full name (a shortname is link syntax, the
        ``prefix:`` form). An id, title or alias held by more than one
        readable KB (with none named) is refused, in every pass."""
        # Parse cross-KB format
        actual_target = target
        actual_kb = kb_name
        if ":" in target and not target.startswith("http"):
            prefix, rest = target.split(":", 1)
            prefixed = self._prefixed_kb(prefix, readable_kbs)
            if prefixed:
                actual_target = rest
                actual_kb = prefixed
        actual_kb = named_kb(actual_kb)  # a blank names no KB
        scope_sql, scope_params = _scope_clause("kb_name", readable_kbs)

        # First pass: exact ID match. Without a KB, an id held by more than
        # one readable KB is refused, never picked (#528, #912): the caller
        # embedding ![[kb-b:dup]] must not get kb-a's body. The title and
        # alias passes below apply the same rule (`_one_or_ambiguous`).
        sql = "SELECT id, kb_name, entry_type, title FROM entry WHERE id = :target"
        params: dict[str, Any] = {"target": actual_target, **scope_params}
        if actual_kb:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = actual_kb
        sql += scope_sql + " ORDER BY kb_name"

        rows = self.db.execute_sql(sql, params)
        picked = self._one_or_ambiguous(rows, actual_target)
        if picked:
            return picked

        # Second pass: title match
        sql = (
            "SELECT id, kb_name, entry_type, title FROM entry WHERE title LIKE :target ESCAPE '\\'"
        )
        literal_title = escape_like(actual_target)
        params = {"target": literal_title, **scope_params}
        if actual_kb:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = actual_kb
        sql += scope_sql + " ORDER BY kb_name, id"

        rows = self.db.execute_sql(sql, params)
        picked = self._one_or_ambiguous(rows, actual_target)
        if picked:
            return picked

        # Third pass: exact alias elements -- the row's own `aliases` column (a
        # file's top-level `aliases:`, #1001 decision 5) or, for a file that
        # spells it under `metadata:`, the bag.
        sql = """
            SELECT id, kb_name, entry_type, title FROM entry
            WHERE (
                EXISTS (
                    SELECT 1 FROM json_each(
                        CASE WHEN json_valid(aliases) THEN aliases ELSE '[]' END
                    ) AS alias
                    WHERE alias.type = 'text' AND alias.value = :alias_target COLLATE NOCASE
                )
                OR EXISTS (
                    SELECT 1 FROM json_each(
                        CASE WHEN json_valid(metadata) THEN metadata ELSE '{}' END, '$.aliases'
                    ) AS legacy_alias
                    WHERE legacy_alias.type = 'text'
                        AND legacy_alias.value = :alias_target COLLATE NOCASE
                )
            )
        """
        params = {"alias_target": actual_target, **scope_params}
        if actual_kb:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = actual_kb
        sql += scope_sql + " ORDER BY kb_name, id"

        rows = self.db.execute_sql(sql, params)
        return self._one_or_ambiguous(rows, actual_target)

    def resolve_batch(
        self,
        targets: list[str],
        kb_name: str | None = None,
        *,
        readable_kbs: set[str] | None,
    ) -> dict[str, bool]:
        """Batch-resolve wikilink targets. Supports kb:id format."""
        if not targets:
            return {}
        result: dict[str, bool] = {}

        # Separate cross-KB targets from same-KB targets
        simple_targets = []
        for t in targets:
            if ":" in t and not t.startswith("http"):
                # Resolve cross-KB targets individually
                try:
                    resolved = self.resolve_entry(t, kb_name, readable_kbs=readable_kbs)
                except AmbiguousEntryError:
                    resolved = {}  # held by several KBs: it exists
                result[t] = resolved is not None
            else:
                simple_targets.append(t)

        if simple_targets:
            placeholders = ",".join([f":t{i}" for i in range(len(simple_targets))])
            sql = f"SELECT id FROM entry WHERE id IN ({placeholders})"
            params: dict[str, Any] = {f"t{i}": t for i, t in enumerate(simple_targets)}
            if kb_name:
                sql += " AND kb_name = :kb_name"
                params["kb_name"] = kb_name
            scope_sql, scope_params = _scope_clause("kb_name", readable_kbs)
            sql += scope_sql
            params.update(scope_params)
            rows = self.db.execute_sql(sql, params)
            existing_ids = {r["id"] for r in rows}
            for t in simple_targets:
                result[t] = t in existing_ids

        return result

    def get_wanted_pages(
        self,
        kb_name: str | None = None,
        limit: int = 100,
        *,
        readable_kbs: set[str] | None,
    ) -> list[dict[str, Any]]:
        """Get link targets that don't exist as entries (wanted pages).

        Scoped: only links from readable sources count, and an entry the
        caller cannot read does not count as existing -- a link into an
        unreadable KB is wanted exactly as a link into a missing KB is. The
        target's KB and id are the readable source's own text.
        """
        source_scope, source_params = _scope_clause("l.source_kb", readable_kbs, "src")
        target_scope, target_params = _scope_clause("e.kb_name", readable_kbs, "tgt")
        sql = f"""
            SELECT l.target_id, l.target_kb, COUNT(*) as ref_count,
                   GROUP_CONCAT(DISTINCT l.source_id) as referenced_by
            FROM link l
            LEFT JOIN entry e ON l.target_id = e.id AND l.target_kb = e.kb_name
                AND COALESCE(l.target_resolved, 1) = 1{target_scope}
            WHERE e.id IS NULL{source_scope}
        """
        params: dict[str, Any] = {**source_params, **target_params}
        if kb_name:
            sql += " AND l.target_kb = :kb_name"
            params["kb_name"] = kb_name
        sql += " GROUP BY l.target_id, l.target_kb ORDER BY ref_count DESC LIMIT :limit"
        params["limit"] = limit
        return self.db.execute_sql(sql, params)

    def check_links(
        self,
        kb_name: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Check for broken links, grouped by missing target.

        Returns missing targets sorted by reference count (most-referenced
        first). Each result includes the list of entries that reference it.

        Args:
            kb_name: Filter to links originating from this KB.
            limit: Max missing targets to return.

        Returns list of dicts:
            target_id, target_kb, ref_count, references (list of
            {source_id, source_kb, relation})
        """
        # A KB that does not exist is refused, not reported as clean (#846).
        if kb_name is not None:
            self.config.require_kb(kb_name)
        # Get per-link rows, then group in Python for nested structure
        sql = """
            SELECT l.source_id, l.source_kb, l.target_id, l.target_kb, l.relation
            FROM link l
            LEFT JOIN entry e ON l.target_id = e.id AND l.target_kb = e.kb_name
                AND COALESCE(l.target_resolved, 1) = 1
            WHERE e.id IS NULL
        """
        params: dict[str, Any] = {}
        if kb_name:
            sql += " AND l.source_kb = :kb_name"
            params["kb_name"] = kb_name
        sql += " ORDER BY l.target_kb, l.target_id"
        rows = self.db.execute_sql(sql, params)

        # Group by target
        targets: dict[tuple[str, str], list[dict[str, str]]] = {}
        for row in rows:
            key = (row["target_id"], row["target_kb"])
            targets.setdefault(key, []).append(
                {
                    "source_id": row["source_id"],
                    "source_kb": row["source_kb"],
                    "relation": row["relation"],
                }
            )

        # Build result sorted by ref_count desc, apply limit
        result = []
        for (target_id, target_kb), refs in sorted(targets.items(), key=lambda x: -len(x[1])):
            result.append(
                {
                    "target_id": target_id,
                    "target_kb": target_kb,
                    "ref_count": len(refs),
                    "references": refs,
                }
            )
        return result[:limit]
