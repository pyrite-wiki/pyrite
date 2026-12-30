"""
SearchBackend protocol — the contract any index backend must satisfy.

Knowledge-index tables (entry, entry_fts, vec_entry, tag, entry_tag,
link, entry_ref, source, block) are managed exclusively through this
protocol.  App-state tables (kb, user, repo, etc.) stay in PyriteDB/ORM.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from ...protocols.query import ProtocolQuery


#: The vector leg returns no row less similar to the query than this (cosine).
#: 0.155 is where the cutoff has always sat on SQLite: it was written as an L2
#: distance of 1.3 between unit vectors, and ``1 - 1.3**2 / 2 = 0.155``. On
#: Postgres the same 1.3 was read as a cosine distance and cut nothing (#668).
DEFAULT_MIN_SIMILARITY = 0.155

# SQLite uses native rowids. Postgres uses the entry's (kb_name, id) key.
EmbeddedRowIds = set[int] | set[tuple[str, str]]


def similarity_from(cosine_distance: float | None) -> float | None:
    """A row's ``similarity``: cosine similarity, 3 places, from cosine distance.

    The one conversion both backends use (pgvector's ``<=>``, sqlite-vec's
    ``vec_distance_cosine``), so the number cannot differ by backend. ``None``
    for a vector with no direction (all zeros), which has no cosine.
    """
    if cosine_distance is None or math.isnan(cosine_distance):
        return None
    return round(1.0 - float(cosine_distance), 3)


class SemanticRows(list):
    """The rows ``search_semantic`` returns, with one fact about how it got them.

    ``capped`` is True when the backend returned fewer rows than ``limit`` and
    could not consider every candidate the filters admit: sqlite-vec looks at
    the 4096 nearest vectors and no further, so when more than that many
    nearer vectors fall outside the filter (another KB, another type), rows
    inside it are never reached. An empty or short result is then not
    evidence that nothing matches, and the search verdict does not read it as
    ``none`` (#668). A plain list means "not capped".
    """

    capped: bool = False


@runtime_checkable
class SearchBackend(Protocol):
    """Protocol for pluggable search/index backends."""

    # ── lifecycle ────────────────────────────────────────────────────

    def close(self) -> None:
        """Release backend resources."""
        ...

    # ── entry CRUD ───────────────────────────────────────────────────

    def upsert_entry(self, entry_data: dict[str, Any]) -> None:
        """Insert or update an entry with all related data (tags, links, etc.)."""
        ...

    def delete_entry(self, entry_id: str, kb_name: str) -> bool:
        """Delete an entry and all related data. Returns True if deleted."""
        ...

    def get_entry(self, entry_id: str, kb_name: str) -> dict[str, Any] | None:
        """Get a single entry with tags, sources, and links."""
        ...

    def get_entries(self, ids: list[tuple[str, str]]) -> list[dict[str, Any]]:
        """Batch-get multiple entries by (entry_id, kb_name) pairs."""
        ...

    def entry_ids_folding_like(self, entry_id: str, kb_name: str) -> list[str]:
        """Live ids of ``kb_name`` equal to ``entry_id`` after Unicode case
        folding, itself included when live (ADR-0055 3.2)."""
        ...

    def entry_meta_states(self, ids: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
        """``{(entry_id, kb_name): meta_state}`` for those of ``ids`` whose row
        has one (#2569): what its meta-derived columns were computed from, and
        the file's own values (``IndexManager._meta_state``)."""
        ...

    def get_tags_for_entries(
        self, entry_ids: list[tuple[str, str]]
    ) -> dict[tuple[str, str], list[str]]:
        """Tags of each ``(entry_id, kb_name)`` in one query; ``[]`` for none (#1986)."""
        ...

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
        """List entries with pagination and optional filters."""
        ...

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
        """Count entries matching filters.

        ``include_archived`` counts archived entries too — for callers that
        ask "is anything indexed?" rather than "what does a listing show?".
        """
        ...

    def get_distinct_types(
        self,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[str]:
        """Get distinct entry types."""
        ...

    def get_entries_for_indexing(self, kb_name: str) -> list[dict[str, Any]]:
        """Get entry id/file_path/indexed_at for incremental sync."""
        ...

    # ── full-text search ─────────────────────────────────────────────

    def keyword_searched_parts(self, query: str) -> list[str]:
        """The entry parts a keyword search for ``query`` reads: what
        ``search_response`` reports as ``searched`` (#1757). Declared field
        values and tags are not among them until they are indexed."""
        ...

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
        """Full-text search across entries."""
        ...

    def search_by_tag(
        self, tag: str, kb_name: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Search entries by exact tag."""
        ...

    def search_by_date_range(
        self,
        date_from: str,
        date_to: str,
        kb_name: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Search entries within a date range."""
        ...

    def search_by_tag_prefix(
        self, prefix: str, kb_name: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Search entries by tag prefix (parent includes children)."""
        ...

    # ── semantic search (embeddings) ─────────────────────────────────

    @property
    def vec_available(self) -> bool:
        """Whether vector storage is available on this backend."""
        ...

    def upsert_embedding(self, entry_id: str, kb_name: str, embedding: list[float]) -> bool:
        """Store/update a vector embedding for an entry. Returns True on success."""
        ...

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
        """KNN search over stored embeddings, honouring the same filters as
        :meth:`search`.

        The filter set here is deliberately the keyword leg's filter set. A
        hybrid search fuses the two legs, so a filter applied on only one of
        them produces a result set that silently violates the caller's filter
        (#56). An implementation that applies every filter it is given declares
        :attr:`~.capabilities.BackendCapability.FILTERED_SEMANTIC`; one that
        does not must leave it undeclared, and ``SearchService`` drops the
        vector leg — naming the filters in ``warnings`` — rather than call it
        with a filter it would ignore. Returning unfiltered rows is never
        acceptable.

        ``kb_names`` is the caller's readable set (``None``: every KB) and is
        applied the same way, inside the query: a search scoped to it returns
        what a search of an index holding only those KBs would (#668).

        Every row carries ``similarity``: the cosine similarity of its vector
        and ``embedding``, rounded to 3 places (`similarity_from`), the same
        number on every backend for the same vectors. Rows come back in
        descending ``similarity``, and a row below ``min_similarity`` is not
        returned. ``distance`` is also on each row and is backend-specific
        (sqlite-vec: L2; pgvector: cosine distance); nothing should read it.

        A backend that cannot consider every candidate the filters admit says
        so by returning a :class:`SemanticRows` with ``capped=True``.
        """
        ...

    def has_embeddings(
        self, kb_name: str | None = None, kb_names: set[str] | list[str] | None = None
    ) -> bool:
        """Do any embeddings exist, in the KBs named?

        With no arguments: anywhere in the index. ``kb_name`` and ``kb_names``
        (a caller's readable set) narrow it as they do for ``search``: what a
        scoped search may say about embeddings depends only on KBs it covers.
        """
        ...

    def embedding_stats(self) -> dict[str, Any]:
        """Get embedding coverage statistics."""
        ...

    def get_embedded_rowids(self) -> EmbeddedRowIds:
        """Keys of embedded entries, matching the rowid in get_entries_for_embedding."""
        ...

    def get_entries_for_embedding(self, kb_name: str | None = None) -> list[dict[str, Any]]:
        """Get entries with a stable, cross-KB unique rowid for batch embedding."""
        ...

    def delete_embedding(self, entry_id: str, kb_name: str) -> None:
        """Delete embedding for an entry."""
        ...

    # ── edge endpoints ──────────────────────────────────────────────

    def get_edge_endpoints(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        """Get edge endpoints for an edge-type entry (what does this edge connect?)."""
        ...

    def get_edges_by_endpoint(self, endpoint_id: str, kb_name: str) -> list[dict[str, Any]]:
        """Get edge entries where this entity is an endpoint."""
        ...

    def get_edges_between(self, id_a: str, id_b: str, kb_name: str) -> list[dict[str, Any]]:
        """Get edge entries that connect two entities."""
        ...

    # ── graph (links) ────────────────────────────────────────────────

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
        """Get entries that link TO this entry; sources outside ``readable_kbs`` dropped."""
        ...

    def get_outlinks(
        self,
        entry_id: str,
        kb_name: str,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> list[dict[str, Any]]:
        """Get entries this entry links TO; a target outside ``readable_kbs`` reads as missing."""
        ...

    def get_kbs_holding(
        self, ids: list[str], *, readable_kbs: set[str] | None
    ) -> dict[str, list[str]]:
        """In which readable KBs does each id exist? ``{id: [kb, ...]}``, one query."""
        ...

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
        """Multi-hop BFS graph traversal returning {nodes, edges}, within ``readable_kbs``."""
        ...

    def get_most_linked(self, kb_name: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """Get entries with most incoming links."""
        ...

    def get_orphans(
        self,
        kb_name: str | None = None,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> list[dict[str, Any]]:
        """Get entries with no links (neither direction); inbound from ``readable_kbs`` only."""
        ...

    # ── tags ─────────────────────────────────────────────────────────

    def get_all_tags(
        self,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[tuple[str, int]]:
        """Get all tags with counts.

        ``kb_names`` restricts the result to a set of KBs -- the caller's
        readable set. ``None`` means unrestricted; an empty set means the
        caller may read nothing and must match no rows.
        """
        ...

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
        """Get tag counts, using literal matching or SQL LIKE for the prefix."""
        ...

    # ── timeline ─────────────────────────────────────────────────────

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
        """Get timeline events ordered by date."""
        ...

    # ── object refs ──────────────────────────────────────────────────

    def get_refs_from(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        """Get entries this entry references via object-ref fields."""
        ...

    def get_refs_to(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        """Get entries that reference this entry."""
        ...

    # ── folder queries ───────────────────────────────────────────────

    def list_entries_in_folder(
        self,
        kb_name: str,
        folder_path: str,
        sort_by: str = "title",
        sort_order: str = "asc",
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """List entries whose file_path is within the given folder."""
        ...

    def count_entries_in_folder(self, kb_name: str, folder_path: str) -> int:
        """Count entries in a folder."""
        ...

    # ── global counts ────────────────────────────────────────────────

    def get_global_counts(self, kb_names: set[str] | list[str] | None = None) -> dict[str, int]:
        """Get tag and link counts, restricted to ``kb_names`` when given."""
        ...

    # ── protocol tables (ADR-0056) ───────────────────────────────────

    def aggregate(self, query: ProtocolQuery, **filters: Any) -> dict[str, Any]:
        """``query.agg`` over the entries ``list_entries(**filters)`` would give."""
        ...

    def protocol_stamp(self, kb_name: str) -> dict[str, str]:
        """``{type: fingerprint}`` of the slots the KB's derived rows were made under."""
        ...

    def set_protocol_stamp(self, kb_name: str, bindings: dict[str, str]) -> None:
        """Record them, when a sync has made the rows again."""
        ...

    def stamp_first(self, kb_name: str, entry_type: str, binding: str) -> None:
        """Record them for a type with the KB's first entry of it."""
        ...
