"""
BaseBackend — shared ORM and SQL logic for SQLite and Postgres search backends.

Concrete subclasses must implement:
- ``close()``
- ``_exec(sql, params)`` / ``_exec_one(sql, params)`` / ``_exec_scalar(sql, params)``
- ``_sync_links(entry_id, kb_name, links)``
- ``search(...)``
- ``search_by_tag(...)``, ``search_by_date_range(...)``, ``search_by_tag_prefix(...)``
- All embedding methods (``upsert_embedding``, ``search_semantic``, etc.)
"""

from __future__ import annotations

import json
import math
import re
from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import CursorResult, Table, func, null
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from ...exceptions import StorageError
from ...protocols.tables import link_source
from ...schema.meta_ledger import verified_column
from ...utils.json_utils import SafeEncoder as _SafeEncoder
from ...utils.metadata import parse_metadata as decode_metadata
from ..errors import storage_error_from
from ..models import Block, EdgeEndpoint, Entry, EntryRef, EntryTag, Link, Source, Tag
from .protocol import DEFAULT_MIN_SIMILARITY, EmbeddedRowIds
from .protocol_ops import ProtocolOps

if TYPE_CHECKING:
    from ...protocols.query import ProtocolQuery


def kb_names_clause(
    column: str, kb_names: set[str] | list[str] | None, params: dict[str, Any]
) -> str | None:
    """SQL predicate restricting ``column`` to ``kb_names``, binding params.

    ``None`` means "not scoped" -- no predicate. An *empty* set means
    "this caller may read nothing", which must match no rows, not every
    row: ``IN ()`` is not valid SQLite, so it becomes ``1 = 0``.

    Module-level so the facade's four protocol finders
    (``pyrite/storage/queries.py``) apply the same rule as the backend's own
    SQL -- one copy of it, not two (#223).
    """
    if kb_names is None:
        return None
    names = list(kb_names)
    if not names:
        return "1 = 0"
    keys = []
    for i, name in enumerate(names):
        key = f"kbn_{i}"
        params[key] = name
        keys.append(f":{key}")
    return f"{column} IN ({', '.join(keys)})"


def escape_like(value: str) -> str:
    """Escape SQL ``LIKE`` metacharacters (``\\``, ``%``, ``_``) for ``ESCAPE '\\'``."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


#: Postgres' ``serialization_failure``: a REPEATABLE READ or SERIALIZABLE
#: session wrote a row that another transaction changed after its snapshot.
_PG_SERIALIZATION_FAILURE = "40001"

_LOST_WRITE_SUGGESTION = (
    "Another process may have been writing or deleting this entry's index row at the "
    "same time. Run `pyrite index sync` to index the entry's file again."
)


def _lost_write(entry_id: str, kb_name: str) -> str:
    return f"Entry '{entry_id}' in KB '{kb_name}' was not written to the index"


#: A link row's identity: (target, target_kb, relation, target_prefix,
#: target_path). For a link that names an id, ``target`` is that id and
#: ``target_path`` is None; for a Markdown link to an entry file (#1723) both
#: are the path, so resolving the row's ``target_id`` never changes its key.
LinkKey = tuple[Any, Any, Any, Any, Any]


def _row_key(row: Link) -> LinkKey:
    """The key of a stored link row: what ``_link_rows`` would key it by."""
    target = row.target_path if row.target_path is not None else row.target_id
    return (target, row.target_kb, row.relation, row.target_prefix, row.target_path)


def _link_rows(kb_name: str, links: list[dict[str, Any]]) -> dict[LinkKey, dict[str, Any]]:
    """The link rows an entry's ``links`` make: one per written link (#1009).

    Two links are one row when they have the same key: the target, KB and
    relation as the TEXT their columns hold (``as_stored_text``, the one
    conversion the write path's duplicate check uses too, #1022), and the
    prefix as written. The prefix is part of the key, not a value: ``[[ops:x]]``
    and ``[[ops-kb:x]]`` resolve to one KB but are two links, and each is
    checked for a stale prefix on its own (``links_stale_kb``). The first link
    with a key gives the row its note (``[[x]]`` before ``[[x#Part]]``).

    Every value is converted here, so the row an insert writes is the key the
    next sync compares. An explicit null stays None, so the refusals the index
    already gave it are unchanged; a *missing* key is "" and stays storable.
    """
    from ...models.core_types import as_stored_text
    from ...schema import get_inverse_relation

    rows: dict[LinkKey, dict[str, Any]] = {}
    for link in links:
        relation = as_stored_text(link.get("relation", "related_to"))
        key = (
            as_stored_text(link.get("target", "")),
            as_stored_text(link.get("kb", kb_name)),
            relation,
            as_stored_text(link.get("prefix")),
            as_stored_text(link.get("path")),
        )
        rows.setdefault(
            key,
            {
                "note": as_stored_text(link.get("note", "")),
                "inverse_relation": get_inverse_relation(relation),
            },
        )
    return rows


def _kb_relative(file_path: str | None, root: str) -> str | None:
    """``file_path`` as KB-relative POSIX text under ``root``, or None."""
    if not file_path:
        return None
    try:
        return Path(file_path).relative_to(root).as_posix()
    except ValueError:
        return None


def _with_inverse_relation(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``inverse_relation`` to backlink rows: the declared inverse of
    ``forward_relation``, or None when it is not a declared relationship type.
    """
    from ...schema.provenance import known_inverse_relation

    out = []
    for row in rows:
        d = dict(row)
        d["inverse_relation"] = known_inverse_relation(d["forward_relation"])
        out.append(d)
    return out


def _with_resolved(
    rows: list[dict[str, Any]],
    lookup: Callable[[list[str]], dict[str, list[str]]],
) -> list[dict[str, Any]]:
    """Add ``resolved`` -- and ``resolved_in_kbs`` on the unresolved -- to outlink rows (#64).

    The outlink LEFT JOIN answers ``resolved`` itself: the joined target row is
    there, or the target is missing-or-unreadable and ``title`` comes back null
    (``entry.title`` is NOT NULL; P-R5). ``resolved_in_kbs`` needs one batched
    existence lookup for the unresolved ids, over the KBs this caller can read:
    an id that lives in two other KBs names both, and an id in a KB the caller
    cannot read is never named -- it reads exactly as a missing one does
    (concealment, ADR-0037 section 4).

    ``lookup(ids)`` answers ``{id: [kb, ...]}`` in one query and is called only
    when a row is unresolved. Every surface (MCP ``kb_get``, REST entry reads,
    CLI ``get``, plugin network tools) carries the same fields from this one
    implementation. A backlink row needs none of it: it is ``resolved: true`` by
    construction (``get_backlinks``).
    """
    out = [{**row, "resolved": row.get("title") is not None} for row in rows]
    unresolved = [row for row in out if not row["resolved"]]
    if not unresolved:
        return out
    hits = lookup(sorted({str(row["id"]) for row in unresolved}))
    for row in unresolved:
        row["resolved_in_kbs"] = sorted(hits.get(str(row["id"]), []))
    return out


# =========================================================================
# The one shape of an entry row (#1503)
# =========================================================================
#
# Every reader of entry rows -- the ORM readers (`_entry_to_dict`), the raw
# SQL readers (search, the finds, folders), on SQLite and Postgres -- returns
# its rows through `shape_entry_row`, so a field has one JSON type whichever
# reader a caller used: `metadata` an object, `aliases` a list, a declared
# field lifted from the bag, and a TEXT column's value read by the field's
# declared type. The single-entry read (`IndexManager.read_fields`) casts with
# `cast_declared_columns` too, so it and the rows agree, and a value read and
# written back leaves the file as it was.
# `tests/test_index_rows_have_one_shape.py` fails on a reader that goes round.

#: The entry columns the index keeps as TEXT (`storage/models.py`) whose
#: value a type may declare typed. `importance` is an INTEGER column, already
#: an int on every reader.
TEXT_FIELD_COLUMNS = (
    "date",
    "status",
    "location",
    "lifecycle",
    "assignee",
    "assigned_at",
    "priority",
    "due_date",
    "start_date",
    "end_date",
    "coordinates",
)

#: `decode_metadata` (imported above) is `utils.metadata.parse_metadata`: the
#: one decoder of the `metadata` column, for the shaper and every consumer.

#: The only text a ``number`` field's column is read as a number from: plain
#: ASCII digits with an optional leading minus, no plus, no surrounding
#: whitespace, no leading zero, no exponent, no digit from another script; a
#: decimal has digits on both sides of its point. The maintainer's decisions
#: on #1628 (2026-11-17: the strictness of the importance rule, #1588; a
#: leading minus allowed in fix round 2): anything else (``"007"``, ``"+7"``,
#: ``" 7 "``, ``"1e3"``, ``"٧"``, ``"-0"``) stays the text the file wrote,
#: so a value read and written back cannot respell it.
_WHOLE_TEXT = re.compile(r"-?(0|[1-9][0-9]*)", re.ASCII)
_DECIMAL_TEXT = re.compile(r"-?(0|[1-9][0-9]*)\.[0-9]+", re.ASCII)

#: How each backend spells a bool in a TEXT column: SQLite binds a bool as an
#: integer (``"1"``/``"0"``); Postgres casts it on assignment (``"true"``/
#: ``"false"``). Exactly these four, nothing folded or stripped.
_CHECKBOX_TEXT = {"1": True, "0": False, "true": True, "false": False}


def decode_aliases(raw: Any) -> list[Any]:
    """The ``aliases`` column (a JSON list) as a list; empty when unset."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def read_declared_number(text: str) -> Any:
    """A TEXT column's value as the number a ``number`` field holds: plain
    ASCII whole-number text an int, plain decimal text a float (either with a
    leading minus), and only when the number's own spelling is that text
    (``"7.50"`` and ``"-0"`` stay text: they would write back as ``7.5`` and
    ``0``). Any other text is returned as it is: the cast
    never loses or respells a value (a file's ``priority: high`` reads
    ``"high"``, and ``qa validate`` reports it)."""
    if _WHOLE_TEXT.fullmatch(text) and text != "-0":
        return int(text)
    if _DECIMAL_TEXT.fullmatch(text):
        value = float(text)
        if math.isfinite(value) and repr(value) == text:
            return value
    return text


def _castable(value: Any) -> bool:
    """Whether a column's value is text some declared type reads differently
    (``read_declared_number``, ``_CHECKBOX_TEXT``): the gate in front of the
    schema lookup."""
    if not isinstance(value, str):
        return False
    return value in _CHECKBOX_TEXT or read_declared_number(value) is not value


def cast_declared_columns(row: dict[str, Any], field_types: Mapping[str, str]) -> None:
    """Read each TEXT column's value in ``row`` by its field's declared type
    (``field_types``: ``{field: FieldSchema.field_type}``, from
    ``KBSchema.type_fields``), in place. A ``number`` reads as an int or a
    float, a ``checkbox`` as a bool; every other type, and a field the type
    does not declare, keeps the column's text.

    Option (i) of the maintainer's decision on #1503 (2026-11-16): the cast
    reads the index's text, which cannot tell the file's ``7`` from its
    ``"7"``, so a quoted ``"7"`` in a field declared a number reads as 7, and
    a write of the value read stores 7 (the decision on #1628, 2026-11-17;
    ``qa validate`` reports the text). A read writes nothing."""
    for key in TEXT_FIELD_COLUMNS:
        value = row.get(key)
        if not isinstance(value, str):
            continue
        kind = field_types.get(key)
        if kind == "number":
            row[key] = read_declared_number(value)
        elif kind == "checkbox":
            row[key] = _CHECKBOX_TEXT.get(value, value)


#: One `KBConfig` per (name, path) the index's `kb` table names, so its
#: `kb_schema` cache (stamp-checked against kb.yaml, #1547) outlives a call.
_KB_CONFIGS: dict[tuple[str, str], Any] = {}


class DeclaredFieldTypes:
    """The declared type of each field, by (KB, entry type), for one batch of
    rows: ``KBSchema.type_fields`` of the KB's own schema, and nothing else.

    The KB's folder comes from the index's own ``kb`` table, so storage needs
    no service (the layer rule, `tests/test_layer_boundaries.py`) and both
    backends answer alike; its schema is the config loader's
    (``KBConfig.kb_schema``). A kb.yaml that does not load is read as
    declaring nothing beyond the core and plugin layers: a listing does not
    fail on one KB's broken kb.yaml (a single read of that KB refuses it,
    #1547)."""

    def __init__(self, session: Any):
        self._session = session
        self._paths: dict[str, str | None] = {}
        self._types: dict[tuple[str, str], dict[str, str]] = {}

    def _schema(self, kb_name: str) -> Any:
        from ...schema import KBSchema

        if kb_name not in self._paths:
            self._paths[kb_name] = self._kb_path(kb_name)
        path = self._paths[kb_name]
        if not path:
            return KBSchema()
        key = (kb_name, path)
        config = _KB_CONFIGS.get(key)
        if config is None:
            from ...config import KBConfig

            try:
                config = KBConfig(name=kb_name, path=Path(path))
            except Exception:
                return KBSchema()
            _KB_CONFIGS[key] = config
        try:
            return config.kb_schema
        except Exception:
            return KBSchema()

    def _kb_path(self, kb_name: str) -> str | None:
        if self._session is None:
            return None
        from sqlalchemy import text

        try:
            row = self._session.execute(
                text("SELECT path FROM kb WHERE name = :name"), {"name": kb_name}
            ).fetchone()
        except Exception:
            return None
        return str(row[0]) if row and row[0] else None

    def __call__(self, kb_name: Any, entry_type: Any) -> dict[str, str]:
        if not kb_name or not entry_type:
            return {}
        key = (str(kb_name), str(entry_type))
        cached = self._types.get(key)
        if cached is None:
            fields = self._schema(key[0]).type_fields(key[1])
            cached = self._types[key] = {name: f.field_type for name, f in fields.items()}
        return cached


def shape_entry_row(row: dict[str, Any], declared: DeclaredFieldTypes) -> dict[str, Any]:
    """An index entry row in its one shape, in place; returns ``row``.

    Only the keys the row already has are read: ``metadata`` decoded to an
    object (NULL reads ``{}``), ``aliases`` to a list, and each TEXT column's
    value cast by its field's declared type (``cast_declared_columns``). No
    key is added or removed: a reader's projection is its own, so a search
    hit gains no ``priority`` and a ``*`` row no ``actors`` (#1503). The
    lift of declared bag fields to their own names stays with the two
    projections that have always carried them, the ORM row
    (``_entry_to_dict``) and the single read (``read_fields``)."""
    if "metadata" in row:
        row["metadata"] = decode_metadata(row["metadata"])
    if "aliases" in row:
        row["aliases"] = decode_aliases(row["aliases"])
    # The declared types are looked up (once per KB and type, for a batch)
    # only when a column holds text a cast could change: a row of words and
    # NULLs needs no schema, and a listing stays one statement for the rows.
    if any(_castable(row.get(key)) for key in TEXT_FIELD_COLUMNS):
        cast_declared_columns(row, declared(row.get("kb_name"), row.get("entry_type")))
    return row


def shape_entry_rows(rows: Iterable[Any], session: Any) -> list[dict[str, Any]]:
    """``rows`` (mappings: a SQL row's ``dict``) in their one shape, as dicts;
    the declared types are looked up once per (KB, type) for the batch."""
    declared = DeclaredFieldTypes(session)
    return [shape_entry_row(dict(row), declared) for row in rows]


def _links_of(origin: str) -> tuple[str, Callable[[str | None], str], str]:
    """For a link read: its table; the extra condition of a scoped caller, who
    must read the KB whose file asserts an edge; and the column that tells one
    origin from another. ``wikilink`` is today's read, unchanged."""
    table = link_source(origin)
    if origin == "wikilink":
        return table, lambda scope: "", ""

    def said(scope: str | None) -> str:
        return " AND " + re.sub(r"^\S+ IN", "l.asserted_in IN", scope) if scope else ""

    return table, said, ", l.origin"


class BaseBackend(ProtocolOps, ABC):
    """Shared ORM and raw-SQL logic for search backends."""

    _session: Session

    #: What a surface offers to sort by.
    _SORT_COLUMNS = {"title", "updated_at", "created_at", "entry_type"}
    #: What the engine interface may ask for as well.
    _ENGINE_SORTS = {"date", "importance", "id"}

    # =====================================================================
    # Raw SQL helpers — subclasses must provide these
    # =====================================================================

    @abstractmethod
    def _exec(self, sql: str, params: dict | None = None) -> list[dict[str, Any]]:
        """Execute raw SQL and return all rows as list of dicts."""
        ...

    @abstractmethod
    def _exec_one(self, sql: str, params: dict | None = None) -> dict | None:
        """Execute raw SQL and return first row as dict, or None."""
        ...

    @abstractmethod
    def _exec_scalar(self, sql: str, params: dict | None = None):
        """Execute raw SQL and return scalar value."""
        ...

    @abstractmethod
    def close(self) -> None:
        """Release backend resources."""
        ...

    # =====================================================================
    # Entry CRUD (ORM-based — shared)
    # =====================================================================

    def upsert_entry(self, entry_data: dict[str, Any]) -> None:
        """Insert or update an entry with tags, sources, links, refs, blocks.

        Returns only when the row was written. A write that loses a race with
        another process and leaves no row of its own raises ``StorageError``;
        nothing of it is kept (#2729).
        """
        # Read from an untyped row dict; a missing key reaches the ORM as None
        # and is refused there, as before.
        entry_id: Any = entry_data.get("id")
        kb_name: Any = entry_data.get("kb_name")
        try:
            new = self._upsert_entry_main(entry_id, kb_name, entry_data)
            self._sync_tags(entry_id, kb_name, entry_data.get("tags", []))
            self._sync_sources(entry_id, kb_name, entry_data.get("sources", []))
            if entry_data.get("_kb_root"):
                self._sync_links(entry_id, kb_name, entry_data.get("links", []))
                self._resolve_path_links(entry_id, kb_name, entry_data)
            else:
                # A row not made from its file (written back from a read,
                # `dedup`) cannot name paths: its Markdown link rows stay as
                # they are until a write from the file re-derives them (#1723).
                links = [
                    link
                    for link in entry_data.get("links", [])
                    if link.get("relation") != "markdown_link"
                ]
                self._sync_links(entry_id, kb_name, links, keep_path_rows=True)
            # Derived rows (refs, blocks, edge endpoints) are replaced only
            # by a write that can name them: one made from the entry's file
            # (it carries ``_kb_root``; ``_entry_to_dict`` sets each key only
            # when non-empty, so an absent key there means "none now") or one
            # that carries the key itself. A write back from a read (dedup)
            # names none of them, and dropping them would lose the rows
            # until the next index -- the rule links follow above (#1723,
            # #1733).
            if entry_data.get("_kb_root") or "_refs" in entry_data:
                self._sync_entry_refs(entry_id, kb_name, entry_data)
            if entry_data.get("_kb_root") or "_blocks" in entry_data:
                self._sync_blocks(entry_id, kb_name, entry_data)
            if entry_data.get("_kb_root") or "_edge_endpoints" in entry_data:
                self._sync_edge_endpoints(entry_id, kb_name, entry_data)
            if entry_data.get("_kb_root") or "_protocol_rows" in entry_data:
                rows = entry_data.get("_protocol_rows") or {}
                self._sync_protocol_rows(entry_id, kb_name, rows, new=new)
            self._session.commit()
        except Exception as exc:
            self._session.rollback()
            # StaleDataError: an UPDATE matched no row, because another process
            # deleted it after this write read it.
            if isinstance(exc, StaleDataError) or (
                isinstance(exc, OperationalError)
                and getattr(exc.orig, "pgcode", None) == _PG_SERIALIZATION_FAILURE
            ):
                raise storage_error_from(
                    exc,
                    _lost_write(entry_id, kb_name),
                    with_detail=False,
                    suggestion=_LOST_WRITE_SUGGESTION,
                ) from exc
            raise

    def _upsert_entry_main(self, entry_id: str, kb_name: str, entry_data: dict[str, Any]) -> bool:
        """Write the entry's own row. True when there was none."""
        metadata = entry_data.get("metadata", {})
        metadata_json = json.dumps(metadata, cls=_SafeEncoder) if metadata is not None else "{}"
        # `aliases` has its own column (#1001, decision 5): a read spells a
        # field where the file does, so a top-level `aliases:` is never put
        # under the row's `metadata`; the wikilink alias pass reads this.
        aliases = entry_data.get("aliases") or []
        aliases_json = json.dumps(list(aliases), cls=_SafeEncoder) if aliases else None

        # Keyed by column name (`metadata` is the `extra_data` attribute).
        values = {
            "entry_type": entry_data.get("entry_type"),
            "title": entry_data.get("title"),
            "body": entry_data.get("body"),
            "summary": entry_data.get("summary"),
            "file_path": entry_data.get("file_path"),
            "content_hash": entry_data.get("content_hash"),
            "file_mtime_ns": entry_data.get("file_mtime_ns"),
            "file_size": entry_data.get("file_size"),
            "meta_state": entry_data.get("meta_state"),
            "date": entry_data.get("date"),
            "importance": entry_data.get("importance"),
            "status": entry_data.get("status"),
            "location": entry_data.get("location"),
            # Protocol columns (ADR-0017)
            "assignee": entry_data.get("assignee"),
            "assigned_at": entry_data.get("assigned_at"),
            "priority": entry_data.get("priority"),
            "due_date": entry_data.get("due_date"),
            "start_date": entry_data.get("start_date"),
            "end_date": entry_data.get("end_date"),
            "coordinates": entry_data.get("coordinates"),
            "fips": entry_data.get("fips"),
            "state": entry_data.get("state"),
            "lifecycle": entry_data.get("lifecycle", "active"),
            "metadata": metadata_json,
            "aliases": aliases_json,
            "updated_at": entry_data.get("updated_at"),
            # Always set indexed_at explicitly — the Column's
            # server_default="CURRENT_TIMESTAMP" stores the literal
            # string under some SQLAlchemy/SQLite combinations, which
            # breaks `_is_stale` on every subsequent sync.
            # Microsecond precision + explicit UTC offset so
            # `_is_stale` comparisons against sub-second file mtimes
            # don't produce false positives immediately after index.
            "indexed_at": datetime.now(UTC).isoformat(timespec="microseconds"),
        }
        key = (entry_id, kb_name)
        existing = self._session.get(Entry, key)
        if existing is None:
            row = {
                "id": entry_id,
                "kb_name": kb_name,
                **values,
                "created_at": entry_data.get("created_at"),
                "created_by": entry_data.get("created_by"),
                "modified_by": entry_data.get("modified_by"),
            }
            existing = self._insert_or_reread(row, key)
        if existing is not None:
            # ORM dirty tracking omits fields equal to our earlier read. A
            # concurrent indexer can have changed those too (#2948). Write
            # one whole version and test first authorship at UPDATE time.
            if creator := entry_data.get("created_by"):
                values["created_by"] = func.coalesce(func.nullif(Entry.created_by, ""), creator)
            if modifier := entry_data.get("modified_by"):
                values["modified_by"] = modifier
            table = cast(Table, Entry.__table__)
            stmt = (
                table.update().where(Entry.id == entry_id, Entry.kb_name == kb_name).values(values)
            )
            result = self._session.connection().execute(stmt)
            if result.rowcount != 1:
                raise StaleDataError(_lost_write(*key))
            # The table-level UPDATE bypassed the session's cached Entry.
            self._session.expire(existing)
        self._session.flush()
        return existing is None

    def _insert_or_reread(self, row: dict[str, Any], key: tuple[str, str]) -> Entry | None:
        """Insert ``row``; None if it was inserted, else the row to update.

        Another process can index this entry between the caller's read and the
        insert (a second worker's `index sync` finding the file this write just
        made, #2729): that row is returned, and this write lands as the update
        it would have been a moment later. If that row is gone again before it
        is read (Postgres, where an insert that did nothing holds no lock), the
        insert is tried once more. A write that still has no row raises: it is
        never dropped silently.
        """
        for _attempt in range(2):
            if self._insert_entry_if_absent(row):
                return None
            existing = self._session.get(Entry, key, populate_existing=True)
            if existing is not None:
                return existing
        error = StorageError(_lost_write(*key))
        error.suggestion = _LOST_WRITE_SUGGESTION
        raise error

    def _insert_entry_if_absent(self, row: dict[str, Any]) -> bool:
        """Insert the ``entry`` row unless one with its key exists; True if it did.

        One statement, ``INSERT ... ON CONFLICT (id, kb_name) DO NOTHING``, so
        a row another process committed after this write read "no row" is a
        no-op here, not an ``IntegrityError`` (#2729). ``row`` is keyed by
        column name.
        """
        # Only the dialect in use: importing the other costs every command
        # its modules (tests/test_cli_startup_budget.py).
        if self._session.get_bind().dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert  # type: ignore[assignment]
        stmt = insert(Entry.__table__).values(row)  # type: ignore[arg-type]
        stmt = stmt.on_conflict_do_nothing(index_elements=["id", "kb_name"])
        result: CursorResult[Any] = self._session.execute(stmt)  # type: ignore[assignment]
        return bool(result.rowcount == 1)

    def _sync_tags(self, entry_id: str, kb_name: str, tags: list[str]) -> None:
        self._session.query(EntryTag).filter_by(entry_id=entry_id, kb_name=kb_name).delete()
        self._session.flush()
        seen: set[str] = set()
        for tag_name in tags:
            if not tag_name or tag_name in seen:
                continue
            seen.add(tag_name)
            tag = self._session.query(Tag).filter_by(name=tag_name).first()
            if not tag:
                self._insert_tag_if_absent(tag_name)
                tag = self._session.query(Tag).filter_by(name=tag_name).one()
            self._session.add(EntryTag(entry_id=entry_id, kb_name=kb_name, tag_id=tag.id))

    def _insert_tag_if_absent(self, name: str) -> None:
        """Insert the ``tag`` row unless one with this name exists.

        One statement, ``INSERT ... ON CONFLICT (name) DO NOTHING``: on
        Postgres another writer can commit the same new tag after this one
        read "no row", which is a no-op here, not a ``UniqueViolation``
        (#2947).
        """
        if self._session.get_bind().dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert  # type: ignore[assignment]
        stmt = insert(Tag.__table__).values(name=name)  # type: ignore[arg-type]
        self._session.execute(stmt.on_conflict_do_nothing(index_elements=["name"]))

    def _sync_sources(self, entry_id: str, kb_name: str, sources: list[dict[str, Any]]) -> None:
        self._session.query(Source).filter_by(entry_id=entry_id, kb_name=kb_name).delete()
        for src in sources:
            column = verified_column(src)
            self._session.add(
                Source(
                    entry_id=entry_id,
                    kb_name=kb_name,
                    title=src.get("title", ""),
                    url=src.get("url", ""),
                    outlet=src.get("outlet", ""),
                    date=src.get("date", ""),
                    # NULL is unknown (#2569); a bare None would take the
                    # column's default, 0, at insert.
                    verified=null() if column is None else column,
                )
            )

    @abstractmethod
    def _sync_links(
        self,
        entry_id: str,
        kb_name: str,
        links: list[dict[str, Any]],
        *,
        keep_path_rows: bool = False,
    ) -> None:
        """Sync links — implementation differs between SQLite and Postgres.

        ``keep_path_rows``: leave the source's Markdown link rows (a
        ``target_path``) untouched, for a write that cannot name paths (#1723).
        """
        ...

    def _sync_entry_refs(self, entry_id: str, kb_name: str, entry_data: dict) -> None:
        self._session.query(EntryRef).filter_by(source_id=entry_id, source_kb=kb_name).delete()
        for ref in entry_data.get("_refs", []):
            self._session.add(
                EntryRef(
                    source_id=entry_id,
                    source_kb=kb_name,
                    target_id=ref["target_id"],
                    target_kb=ref.get("target_kb", kb_name),
                    field_name=ref["field_name"],
                    target_type=ref.get("target_type"),
                )
            )

    def _sync_blocks(self, entry_id: str, kb_name: str, entry_data: dict) -> None:
        self._session.query(Block).filter_by(entry_id=entry_id, kb_name=kb_name).delete()
        for blk in entry_data.get("_blocks", []):
            self._session.add(
                Block(
                    entry_id=entry_id,
                    kb_name=kb_name,
                    block_id=blk["block_id"],
                    heading=blk.get("heading"),
                    content=blk["content"],
                    position=blk["position"],
                    block_type=blk["block_type"],
                )
            )

    def _sync_edge_endpoints(self, entry_id: str, kb_name: str, entry_data: dict) -> None:
        self._session.query(EdgeEndpoint).filter_by(
            edge_entry_id=entry_id, edge_entry_kb=kb_name
        ).delete()
        for ep in entry_data.get("_edge_endpoints", []):
            self._session.add(
                EdgeEndpoint(
                    edge_entry_id=entry_id,
                    edge_entry_kb=kb_name,
                    role=ep["role"],
                    field_name=ep["field_name"],
                    endpoint_id=ep["endpoint_id"],
                    endpoint_kb=ep.get("endpoint_kb", kb_name),
                    edge_type=ep["edge_type"],
                )
            )

    def _resolve_path_links(self, entry_id: str, kb_name: str, entry_data: dict) -> None:
        """Keep every Markdown link row that this write touches pointing at
        the entry indexed at its path now (#1723).

        A row of a Markdown link keeps the path it was written with
        (``target_path``); its ``target_id`` is the id of the entry whose
        file is at that path, or the path text when none is (a broken link,
        decision D1). Three sets of rows can change when ``entry_id`` is
        written: its own path rows (just synced), rows elsewhere in the KB
        that name its path (it appeared there, or its id changed), and rows
        that named it under another path (it moved). Each is re-derived from
        the entry table as it is now, so the result does not depend on the
        order of writes; a delete re-derives the rows that named the gone id
        (``delete_entry``). Called only for a write that carries ``_kb_root``
        (a row made from its file).
        """
        root = entry_data["_kb_root"]
        self._session.flush()
        own_path = _kb_relative(entry_data.get("file_path"), root)
        # One query per set, each naming only the columns of its own index
        # (`idx_link_source`, `idx_link_target`, `idx_link_target_path`), and
        # the path-row test made here: an OR of the three, or a
        # `target_path IS NOT NULL` in SQL, lets SQLite range over every path
        # row in the KB, and a write must cost its own links, not the KB.
        queries = [
            self._session.query(Link).filter(Link.source_id == entry_id, Link.source_kb == kb_name),
            self._session.query(Link).filter(Link.target_id == entry_id, Link.target_kb == kb_name),
        ]
        if own_path is not None:
            queries.append(
                self._session.query(Link).filter(
                    Link.target_kb == kb_name, Link.target_path == own_path
                )
            )
        with self._session.no_autoflush:  # flushed once, above
            rows = list(
                {
                    row.id: row
                    for query in queries
                    for row in query.all()
                    if row.target_path is not None and row.target_kb == kb_name
                }.values()
            )
            self._resolve_rows(rows, kb_name, lambda path: str(Path(root) / path))

    def _resolve_rows(self, rows: list, kb_name: str, file_of: Callable[[str], str]) -> None:
        """Set each path row's ``target_id`` to the entry at ``file_of(path)``
        and ``target_resolved`` to 1, or to the path text and 0 (broken). Two entries at one file (a duplicate id's winner
        and a row a rename has not removed yet) resolve to the smaller id; the
        write that removes the other resolves the row again."""
        if not rows:
            return
        files = {row.target_path: file_of(row.target_path) for row in rows}
        # One lookup for every file, on `idx_entry_kb_file_path`.
        at_file: dict[str, str] = {}
        for entry_id, file_path in (
            self._session.query(Entry.id, Entry.file_path)
            .filter(Entry.kb_name == kb_name, Entry.file_path.in_(set(files.values())))
            .all()
        ):
            if file_path not in at_file or entry_id < at_file[file_path]:
                at_file[file_path] = entry_id
        for row in rows:
            hit = at_file.get(files[row.target_path])
            target, resolved = (hit, 1) if hit is not None else (row.target_path, 0)
            if row.target_id != target:
                row.target_id = target
            if row.target_resolved != resolved:
                row.target_resolved = resolved

    def delete_entry(self, entry_id: str, kb_name: str) -> bool:
        gone = self._session.get(Entry, (entry_id, kb_name))
        file_path = gone.file_path if gone is not None else None
        count = self._session.query(Entry).filter_by(id=entry_id, kb_name=kb_name).delete()
        if count and file_path:
            # Rows that named the gone entry by its path: another entry may
            # still be at that file (a rename writes the new id first), else
            # the row is broken and holds its path again (#1723). Only a
            # resolved row named the gone entry by its file; a broken row whose
            # path text equals the gone id names a path, not this entry, and
            # stays broken.
            self._session.flush()
            rows = [
                row
                for row in self._session.query(Link)
                .filter(Link.target_id == entry_id, Link.target_kb == kb_name)
                .all()
                if row.target_path is not None and row.target_resolved == 1
            ]
            self._resolve_rows(rows, kb_name, lambda _path: file_path)
        self._session.commit()
        return count > 0

    def get_entry(self, entry_id: str, kb_name: str) -> dict[str, Any] | None:
        entry = self._session.get(Entry, (entry_id, kb_name))
        if not entry:
            return None
        result = self._entry_to_dict(entry)
        result["tags"] = self._get_entry_tags(entry_id, kb_name)
        result["sources"] = self._get_entry_sources(entry_id, kb_name)
        result["links"] = self._get_entry_links(entry_id, kb_name)
        return result

    def entry_ids_folding_like(self, entry_id: str, kb_name: str) -> list[str]:
        """The live ids of ``kb_name`` equal to ``entry_id`` after Unicode case
        folding, ``entry_id`` itself included when live (ADR-0055 3.2, #2569).

        SQL narrows the rows to ASCII ids whose ASCII ``lower()`` is the id's
        lower or casefold form, plus every id with a non-ASCII character (the
        databases' ``lower()`` cannot fold those); Python's ``casefold``
        decides. So "kelvin" finds "\u212aelvin" and "strasse" finds "STRAßE"."""
        from sqlalchemy import LargeBinary, cast, func, or_

        if self._session.get_bind().dialect.name == "postgresql":
            non_ascii = func.octet_length(Entry.id) != func.char_length(Entry.id)
        else:
            non_ascii = func.length(cast(Entry.id, LargeBinary)) != func.length(Entry.id)
        rows: list[tuple[str]] = (
            self._session.query(Entry.id)
            .filter(
                Entry.kb_name == kb_name,
                or_(
                    func.lower(Entry.id).in_({entry_id.lower(), entry_id.casefold()}),
                    non_ascii,
                ),
            )
            .all()
        )
        folded = entry_id.casefold()
        return sorted(row_id for (row_id,) in rows if row_id.casefold() == folded)

    def entry_meta_states(self, ids: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
        """``{(entry_id, kb_name): meta_state}`` for those of ``ids`` whose row
        has one (#2569). One query per KB named."""
        out: dict[tuple[str, str], str] = {}
        by_kb: dict[str, set[str]] = {}
        for entry_id, kb_name in ids:
            by_kb.setdefault(kb_name, set()).add(entry_id)
        for kb_name, entry_ids in by_kb.items():
            rows: list[Any] = (
                self._session.query(Entry.id, Entry.meta_state)
                .filter(
                    Entry.kb_name == kb_name,
                    Entry.id.in_(sorted(entry_ids)),
                    Entry.meta_state.isnot(None),
                )
                .all()
            )
            out.update({(row_id, kb_name): state for row_id, state in rows})
        return out

    def get_entries(self, ids: list[tuple[str, str]]) -> list[dict[str, Any]]:
        """Batch-get multiple entries by (entry_id, kb_name) pairs."""
        if not ids:
            return []
        from sqlalchemy import tuple_

        entries = self._session.query(Entry).filter(tuple_(Entry.id, Entry.kb_name).in_(ids)).all()
        tag_map = self._get_tags_for_entries(ids)
        declared = DeclaredFieldTypes(self._session)
        results = []
        for entry in entries:
            d = self._entry_to_dict(entry, declared)
            d["tags"] = tag_map.get((entry.id, entry.kb_name), [])
            d["sources"] = self._get_entry_sources(entry.id, entry.kb_name)
            d["links"] = self._get_entry_links(entry.id, entry.kb_name)
            results.append(d)
        return results

    #: The column decoders, kept under their old names: the shaper's own.
    _parse_aliases = staticmethod(decode_aliases)
    _parse_metadata = staticmethod(decode_metadata)

    def _entry_to_dict(
        self, entry: Entry, declared: DeclaredFieldTypes | None = None
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": entry.id,
            "kb_name": entry.kb_name,
            "entry_type": entry.entry_type,
            "title": entry.title,
            "body": entry.body,
            "summary": entry.summary,
            "file_path": entry.file_path,
            "date": entry.date,
            "importance": entry.importance,
            "status": entry.status,
            "location": entry.location,
            "lifecycle": entry.lifecycle or "active",
            # Protocol fields (ADR-0017)
            "assignee": entry.assignee,
            "assigned_at": entry.assigned_at,
            "priority": entry.priority,
            "due_date": entry.due_date,
            "start_date": entry.start_date,
            "end_date": entry.end_date,
            "coordinates": entry.coordinates,
            "metadata": entry.extra_data,
            "aliases": entry.aliases,
            "created_at": entry.created_at,
            "updated_at": entry.updated_at,
            "indexed_at": entry.indexed_at,
            "created_by": entry.created_by,
            "modified_by": entry.modified_by,
        }
        # A field the type declares but the row has no column for (a backlog
        # item's `rank`/`effort`/`kind`, a task's `status_reason`) lives in the
        # `metadata` bag; a read spells it at its own name too, so `pyrite
        # get`, REST `/entries/{id}` and MCP `kb_get` see the file's shape
        # (Tier A 1200, r1175). The rule is `lift_declared_fields` (#1025),
        # shared with `IndexManager.read_fields`; a key the type does not
        # declare stays the bag's. The bag itself is kept whole here: this
        # is the storage dict the plugins read declared fields from; only
        # the single-entry read drops them from its `metadata`.
        from ...models.core_types import get_entry_class
        from ...schema.field_aliases import lift_declared_fields

        # The row's one shape (#1503): `metadata` an object, `aliases` a
        # list, a column read by its declared type, as every reader returns it.
        shape_entry_row(
            result, declared if declared is not None else DeclaredFieldTypes(self._session)
        )
        entry_type = str(entry.entry_type)
        metadata: dict[str, Any] = result["metadata"]
        lift_declared_fields(result, metadata, get_entry_class(entry_type), entry_type)
        return result

    def _get_entry_tags(self, entry_id: str, kb_name: str) -> list[str]:
        results = (
            self._session.query(Tag.name)
            .join(EntryTag, Tag.id == EntryTag.tag_id)
            .filter(EntryTag.entry_id == entry_id, EntryTag.kb_name == kb_name)
            .all()
        )
        return [r[0] for r in results]

    def _get_tags_for_entries(
        self, entry_ids: list[tuple[str, str]]
    ) -> dict[tuple[str, str], list[str]]:
        """Batch-fetch tags for multiple entries. Returns {(entry_id, kb_name): [tag_names]}."""
        if not entry_ids:
            return {}
        from sqlalchemy import tuple_

        result: dict[tuple[str, str], list[str]] = {k: [] for k in entry_ids}
        rows = (
            self._session.query(EntryTag.entry_id, EntryTag.kb_name, Tag.name)
            .join(Tag, Tag.id == EntryTag.tag_id)
            .filter(tuple_(EntryTag.entry_id, EntryTag.kb_name).in_(entry_ids))
            .all()
        )
        for entry_id, kb_name, tag_name in rows:
            result[(entry_id, kb_name)].append(tag_name)
        return result

    def get_tags_for_entries(
        self, entry_ids: list[tuple[str, str]]
    ) -> dict[tuple[str, str], list[str]]:
        """The tags of each ``(entry_id, kb_name)``, in one query (#1986).

        Every key is in the answer; an entry with no tags maps to ``[]``, so a
        caller never reads a missing key as "no tags". A key no entry holds also
        maps to ``[]``: this reads the tag index and decides nothing about
        visibility, which is the caller's (its rows are already the caller's).
        """
        return self._get_tags_for_entries(entry_ids)

    def _get_entry_sources(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        sources = self._session.query(Source).filter_by(entry_id=entry_id, kb_name=kb_name).all()
        return [
            {
                "id": s.id,
                "entry_id": s.entry_id,
                "kb_name": s.kb_name,
                "title": s.title,
                "url": s.url,
                "outlet": s.outlet,
                "date": s.date,
                **({} if s.verified is None else {"verified": s.verified}),
            }
            for s in sources
        ]

    def _get_entry_links(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        links = (
            self._session.query(
                Link.target_id,
                Link.target_kb,
                Link.relation,
                Link.note,
                Link.target_path,
                Link.target_resolved,
            )
            .filter_by(source_id=entry_id, source_kb=kb_name)
            .all()
        )
        items = []
        for target_id, target_kb, relation, note, target_path, target_resolved in links:
            item: dict[str, Any] = {
                "target_id": target_id,
                "target_kb": target_kb,
                "relation": relation,
                "note": note,
            }
            if target_path is not None:
                # A Markdown link row (#1723): name the path it names and
                # whether an entry file is there. A broken row's target_id
                # is its path text, which a hand-set id may equal, so the
                # flag is the only way to tell it from a link to that entry
                # (#1765).
                item["target_path"] = target_path
                item["broken"] = target_resolved != 1
            items.append(item)
        return items

    # =====================================================================
    # List / count / types (ORM-based — shared)
    # =====================================================================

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
        from sqlalchemy import func as sa_func

        query = self._session.query(Entry)
        if not include_archived:
            query = query.filter(sa_func.coalesce(Entry.lifecycle, "active") != "archived")
        if tag:
            query = (
                query.join(
                    EntryTag, (Entry.id == EntryTag.entry_id) & (Entry.kb_name == EntryTag.kb_name)
                )
                .join(Tag, EntryTag.tag_id == Tag.id)
                .filter(Tag.name == tag)
            )
        if kb_names is not None:
            query = query.filter(Entry.kb_name.in_(list(kb_names)))
        if kb_name:
            query = query.filter(Entry.kb_name == kb_name)
        if entry_type:
            query = query.filter(Entry.entry_type == entry_type)
        if status:
            from .. import effective_status

            keys = effective_status.derived_done_keys(self._session, kb_name, kb_names)
            query = query.filter(effective_status.status_orm(keys) == status)
        if min_importance is not None:
            query = query.filter(Entry.importance >= min_importance)
        query = self._with_protocols(query, where, kb_name, kb_names)
        query = query.distinct()

        known = sort_by in self._SORT_COLUMNS or sort_by in self._ENGINE_SORTS
        col = sort_by if known else "updated_at"
        sort_col = getattr(Entry, col)
        if sort_order.lower() == "asc":
            query = query.order_by(sort_col.asc())
        else:
            query = query.order_by(sort_col.desc())
        if col != "updated_at":
            query = query.order_by(Entry.updated_at.desc())
        # Ties broken by the primary key, so offset-paged reads (recent's
        # since-filtered pages, list_entries) never repeat or skip a row that
        # shares its sort value with a page boundary (#1859).
        query = query.order_by(Entry.id.asc(), Entry.kb_name.asc())

        query = query.limit(limit).offset(offset)
        rows = query.all()
        entry_keys = [(entry.id, entry.kb_name) for entry in rows]
        tags_by_entry = self._get_tags_for_entries(entry_keys)
        declared = DeclaredFieldTypes(self._session)
        entries = []
        for entry in rows:
            e = self._entry_to_dict(entry, declared)
            e["tags"] = tags_by_entry.get((entry.id, entry.kb_name), [])
            entries.append(e)
        return entries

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
        from sqlalchemy import func

        # Count the same set `list_entries` returns by default: archived
        # entries are dropped there, and the entry key is (id, kb_name), so
        # one id in two KBs is two entries — not one merged row.
        # `include_archived=True` is for "is anything indexed?" callers,
        # which must not report an archived-only index as empty.
        query = self._session.query(Entry.id, Entry.kb_name)
        if not include_archived:
            query = query.filter(func.coalesce(Entry.lifecycle, "active") != "archived")
        if tag:
            query = (
                query.join(
                    EntryTag, (Entry.id == EntryTag.entry_id) & (Entry.kb_name == EntryTag.kb_name)
                )
                .join(Tag, EntryTag.tag_id == Tag.id)
                .filter(Tag.name == tag)
            )
        if kb_names is not None:
            query = query.filter(Entry.kb_name.in_(list(kb_names)))
        if kb_name:
            query = query.filter(Entry.kb_name == kb_name)
        if entry_type:
            query = query.filter(Entry.entry_type == entry_type)
        if status:
            from .. import effective_status

            keys = effective_status.derived_done_keys(self._session, kb_name, kb_names)
            query = query.filter(effective_status.status_orm(keys) == status)
        if min_importance is not None:
            query = query.filter(Entry.importance >= min_importance)
        query = self._with_protocols(query, where, kb_name, kb_names)
        return int(query.distinct().count())

    def _with_protocols(
        self,
        query: Any,
        where: ProtocolQuery | None,
        kb_name: str | None,
        kb_names: set[str] | list[str] | None,
    ) -> Any:
        sql, params = self.protocol_condition(where, kb_name, kb_names, alias="entry")
        if not sql:
            return query
        from sqlalchemy import text

        return query.filter(text(sql.removeprefix(" AND ")).bindparams(**params))

    def get_distinct_types(
        self,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[str]:
        query = (
            self._session.query(Entry.entry_type).filter(Entry.entry_type.isnot(None)).distinct()
        )
        if kb_names is not None:
            query = query.filter(Entry.kb_name.in_(list(kb_names)))
        if kb_name:
            query = query.filter(Entry.kb_name == kb_name)
        query = query.order_by(Entry.entry_type)
        return [r[0] for r in query.all()]

    def get_entries_for_indexing(self, kb_name: str) -> list[dict[str, Any]]:
        rows = (
            self._session.query(
                Entry.id,
                Entry.file_path,
                Entry.indexed_at,
                Entry.content_hash,
                Entry.file_mtime_ns,
                Entry.file_size,
                Entry.entry_type,
                Entry.meta_state,
            )
            .filter_by(kb_name=kb_name)
            .all()
        )
        return [
            {
                "id": r[0],
                "file_path": r[1],
                "indexed_at": r[2],
                "content_hash": r[3],
                "file_mtime_ns": r[4],
                "file_size": r[5],
                "entry_type": r[6],
                "meta_state": r[7],
            }
            for r in rows
        ]

    # =====================================================================
    # Full-text search — subclasses must override
    # =====================================================================

    @abstractmethod
    def keyword_searched_parts(self, query: str) -> list[str]:
        """The entry parts a keyword search for ``query`` reads (#1757)."""

    @abstractmethod
    def search(
        self,
        query: str,
        kb_name: str | None = None,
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
    ) -> list[dict[str, Any]]:
        """Full-text search — FTS5 (SQLite) or tsvector (Postgres)."""
        ...

    @abstractmethod
    def search_by_tag(
        self, tag: str, kb_name: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def search_by_date_range(
        self,
        date_from: str,
        date_to: str,
        kb_name: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def search_by_tag_prefix(
        self, prefix: str, kb_name: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]: ...

    # =====================================================================
    # Semantic search — subclasses must override
    # =====================================================================

    @abstractmethod
    def upsert_embedding(self, entry_id: str, kb_name: str, embedding: list[float]) -> bool: ...

    @abstractmethod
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
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def has_embeddings(
        self, kb_name: str | None = None, kb_names: set[str] | list[str] | None = None
    ) -> bool: ...

    @abstractmethod
    def embedding_stats(self) -> dict[str, Any]: ...

    @abstractmethod
    def get_embedded_rowids(self) -> EmbeddedRowIds: ...

    @abstractmethod
    def get_entries_for_embedding(self, kb_name: str | None = None) -> list[dict[str, Any]]: ...

    @abstractmethod
    def delete_embedding(self, entry_id: str, kb_name: str) -> None: ...

    # =====================================================================
    # Graph queries (links) — shared via _exec helpers
    # =====================================================================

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
        """Entries linking TO this one.

        Each row reads from this entry's side, with three relation fields:

        - ``relation``: how this entry relates to the source (the stored
          inverse; ``related_to`` when the relation is not a declared type).
        - ``forward_relation``: what the source's file says, source -> this
          entry, exactly as written (``informs`` stays ``informs``).
        - ``inverse_relation``: the declared inverse of ``forward_relation``,
          ``None`` when it is not a declared type. Computed at query time, so
          an index built before a plugin registered the type still answers.
        - ``prefix``: the KB prefix the source wrote for this link, exactly
          as written (``None`` for a row indexed before #980). It is part of
          the link's identity: ``[[ops:x]]`` and ``[[ops-kb:x]]`` are two
          rows, and a reader that merges rows must keep them apart (#1062).

        ``readable_kbs`` (the caller's ``ReadScope`` set; ``None`` unscoped)
        drops a source the caller cannot read -- the same answer as a source
        that does not exist, which never has a row here (P-R4, P-R5).
        """
        links, said, tells = _links_of(link_origin)
        sql = f"""
            SELECT e.id, e.kb_name, e.title, e.entry_type,
                   l.inverse_relation as relation, l.relation as forward_relation,
                   l.target_prefix as prefix, l.note{tells}
            FROM {links} l
            JOIN entry e ON l.source_id = e.id AND l.source_kb = e.kb_name
            WHERE l.target_id = :entry_id AND l.target_kb = :kb_name
              AND COALESCE(l.target_resolved, 1) = 1
        """
        params: dict[str, Any] = {"entry_id": entry_id, "kb_name": kb_name}
        scope = kb_names_clause("e.kb_name", readable_kbs, params)
        if scope:
            sql += f" AND {scope}" + said(scope)
        if limit > 0:
            sql += " LIMIT :limit OFFSET :offset"
            params["limit"] = limit
            params["offset"] = offset
        # The row exists because both ends do: `resolved` is true by construction.
        return [
            {**row, "resolved": True} for row in _with_inverse_relation(self._exec(sql, params))
        ]

    def get_outlinks(
        self,
        entry_id: str,
        kb_name: str,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> list[dict[str, Any]]:
        """Entries this one links TO.

        The row itself comes from the source's own body, so it is kept; with
        ``readable_kbs`` set the join to the target only matches a readable
        KB, and a target the caller cannot read comes back exactly as a
        missing one does -- ``title`` and ``entry_type`` null (P-R5).

        Every row carries ``resolved`` (#64): whether the target exists *for
        this caller*. An unresolved row whose id exists in other readable KBs
        names them in ``resolved_in_kbs``; an id that exists only in KBs the
        caller cannot read is named nowhere. The existence check is one
        batched query, not one per link.
        """
        params: dict[str, Any] = {"entry_id": entry_id, "kb_name": kb_name}
        scope = kb_names_clause("e.kb_name", readable_kbs, params)
        links, said, tells = _links_of(link_origin)
        rows = self._exec(
            f"""
            SELECT l.target_id as id, l.target_kb as kb_name,
                   e.title, e.entry_type, l.relation, l.target_prefix as prefix, l.note{tells}
            FROM {links} l
            LEFT JOIN entry e ON l.target_id = e.id AND l.target_kb = e.kb_name
                AND COALESCE(l.target_resolved, 1) = 1
                {f"AND {scope}" if scope else ""}
            WHERE l.source_id = :entry_id AND l.source_kb = :kb_name{said(scope)}
            """,
            params,
        )

        return _with_resolved(
            rows, lambda ids: self.get_kbs_holding(ids, readable_kbs=readable_kbs)
        )

    def get_kbs_holding(
        self, ids: list[str], *, readable_kbs: set[str] | None
    ) -> dict[str, list[str]]:
        """In which readable KBs does each id exist? One query for all ids (#64).

        A KB outside ``readable_kbs`` is never in the answer, so an unreadable
        KB stays indistinguishable from a missing target (P-R5, ADR-0037
        section 4). An empty scope matches nothing.
        """
        params: dict[str, Any] = {}
        keys = [f"lid_{i}" for i, _ in enumerate(ids)]
        for key, value in zip(keys, ids, strict=True):
            params[key] = value
        sql = "SELECT e.id, e.kb_name FROM entry e WHERE e.id IN ({})".format(
            ", ".join(f":{key}" for key in keys)
        )
        scope = kb_names_clause("e.kb_name", readable_kbs, params)
        if scope:
            sql += f" AND {scope}"
        hits: dict[str, list[str]] = defaultdict(list)
        for hit in self._exec(sql, params):
            hits[str(hit["id"])].append(str(hit["kb_name"]))
        return hits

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
        """Nodes and edges around ``center``, or across the index without one.

        ``readable_kbs`` (the caller's ``ReadScope`` set; ``None`` unscoped)
        bounds the walk (P-R4, P-R5): an unreadable centre answers like a
        missing one, a link from an unreadable source is not followed, and a
        link to an unreadable target reads as a link to a missing one (a
        bare node, title = id, type "unknown"). ``link_count`` is taken over
        the edges returned, so it counts nothing the caller cannot read.
        """
        depth = max(1, min(3, depth))
        # One binding of the set, shared by the three predicates below.
        scope: dict[str, Any] = {}
        center_clause = kb_names_clause("kb_name", readable_kbs, scope)
        entry_clause = kb_names_clause("e.kb_name", readable_kbs, scope)
        source_clause = kb_names_clause("l.source_kb", readable_kbs, scope)
        links, said, _ = _links_of(link_origin)
        nodes: dict[tuple[str, str], dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        edge_set: set[tuple[str, str, str, str]] = set()
        link_counts: dict[tuple[str, str], int] = defaultdict(int)

        def _add_edge(src: tuple[str, str], tgt: tuple[str, str], relation: str) -> None:
            # One edge per directed pair, even for multiple written links (#1009)
            # or when the walk encounters the same edge from both endpoints.
            key = (*src, *tgt)
            if key in edge_set:
                return
            edge_set.add(key)
            edges.append(
                {
                    "source_id": src[0],
                    "source_kb": src[1],
                    "target_id": tgt[0],
                    "target_kb": tgt[1],
                    "relation": relation,
                }
            )
            link_counts[src] += 1
            if tgt != src:  # A self-loop touches only one node.
                link_counts[tgt] += 1

        def _add_node(
            key: tuple[str, str], row: dict[str, Any], frontier: list[tuple[str, str]]
        ) -> None:
            if key in nodes:
                return
            eid, ekb = key
            nodes[key] = {
                "id": eid,
                "kb_name": ekb,
                "title": row["title"] or eid,
                "entry_type": row["entry_type"] or "unknown",
            }
            frontier.append(key)

        if center and center_kb:
            row = self._exec_one(
                "SELECT id, kb_name, title, entry_type FROM entry "
                "WHERE id = :center AND kb_name = :center_kb"
                + (f" AND {center_clause}" if center_clause else ""),
                {"center": center, "center_kb": center_kb, **scope},
            )
            if not row:
                return {"nodes": [], "edges": []}
            nodes[(row["id"], row["kb_name"])] = row

            frontier = [(center, center_kb)]
            for _hop in range(depth):
                if not frontier or len(nodes) >= limit:
                    break
                next_frontier: list[tuple[str, str]] = []
                for eid, ekb in frontier:
                    if len(nodes) >= limit:
                        break
                    out_rows = self._exec(
                        f"""SELECT l.target_id, l.target_kb, l.relation,
                                  e.title, e.entry_type
                           FROM {links} l
                           LEFT JOIN entry e ON l.target_id = e.id AND l.target_kb = e.kb_name
                               AND COALESCE(l.target_resolved, 1) = 1
                               {f"AND {entry_clause}" if entry_clause else ""}
                           WHERE l.source_id = :eid AND l.source_kb = :ekb
                               {f"AND {source_clause}" if source_clause else ""}
                               {said(source_clause)}""",
                        {"eid": eid, "ekb": ekb, **scope},
                    )
                    for r in out_rows:
                        if len(nodes) >= limit:
                            break
                        tid, tkb = r["target_id"], r["target_kb"]
                        if kb_name and tkb != kb_name:
                            continue
                        if entry_type and r["entry_type"] and r["entry_type"] != entry_type:
                            continue
                        _add_edge((eid, ekb), (tid, tkb), r["relation"])
                        _add_node((tid, tkb), r, next_frontier)

                    in_rows = self._exec(
                        f"""SELECT l.source_id, l.source_kb, l.relation,
                                  e.title, e.entry_type
                           FROM {links} l
                           JOIN entry e ON l.source_id = e.id AND l.source_kb = e.kb_name
                           WHERE l.target_id = :eid AND l.target_kb = :ekb
                               AND COALESCE(l.target_resolved, 1) = 1
                               {f"AND {entry_clause}" if entry_clause else ""}
                               {said(entry_clause)}""",
                        {"eid": eid, "ekb": ekb, **scope},
                    )
                    for r in in_rows:
                        if len(nodes) >= limit:
                            break
                        sid, skb = r["source_id"], r["source_kb"]
                        if kb_name and skb != kb_name:
                            continue
                        if entry_type and r["entry_type"] != entry_type:
                            continue
                        _add_edge((sid, skb), (eid, ekb), r["relation"])
                        _add_node((sid, skb), r, next_frontier)

                frontier = next_frontier
        else:
            params: dict[str, Any] = {}
            # A node earns its place by a link that names it by id *and* KB:
            # one it makes itself, or one made to it from a readable source
            # (when the caller is scoped). The id alone pulled in `kb:x`
            # because `ka:x` was linked (#1058), and a readable entry linked
            # only from a private KB would appear, and take a slot of
            # `limit`, because of it.
            inbound = kb_names_clause("l.source_kb", readable_kbs, params)
            entry_scope = kb_names_clause("e.kb_name", readable_kbs, params)
            sql = f"""
                SELECT e.id, e.kb_name, e.title, e.entry_type
                FROM entry e
                WHERE (EXISTS (SELECT 1 FROM {links} l
                               WHERE l.source_id = e.id AND l.source_kb = e.kb_name{said(inbound)})
                   OR EXISTS (SELECT 1 FROM {links} l
                              WHERE l.target_id = e.id AND l.target_kb = e.kb_name
                                AND COALESCE(l.target_resolved, 1) = 1
                                {f"AND {inbound}" if inbound else ""}{said(inbound)}))
                  {f"AND {entry_scope}" if entry_scope else ""}
            """
            if kb_name:
                sql += " AND e.kb_name = :kb_name"
                params["kb_name"] = kb_name
            if entry_type:
                sql += " AND e.entry_type = :entry_type"
                params["entry_type"] = entry_type
            sql += " LIMIT :limit"
            params["limit"] = limit
            for r in self._exec(sql, params):
                nodes[(r["id"], r["kb_name"])] = r
            if nodes:
                seen: dict[str, Any] = {}
                asserted = said(kb_names_clause("l.source_kb", readable_kbs, seen))
                link_rows = self._exec(
                    "SELECT source_id, source_kb, target_id, target_kb, relation "
                    f"FROM {links} l WHERE COALESCE(target_resolved, 1) = 1{asserted}",
                    seen if asserted else {},
                )
                for r in link_rows:
                    src = (r["source_id"], r["source_kb"])
                    tgt = (r["target_id"], r["target_kb"])
                    if src in nodes and tgt in nodes:
                        _add_edge(src, tgt, r["relation"])

        for key, node in nodes.items():
            node["link_count"] = link_counts[key]
        return {"nodes": list(nodes.values()), "edges": edges}

    def get_most_linked(self, kb_name: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        sql = """
            SELECT e.id, e.kb_name, e.title, e.entry_type,
                   COUNT(l.id) as link_count
            FROM entry e
            LEFT JOIN link l ON e.id = l.target_id AND e.kb_name = l.target_kb
                AND COALESCE(l.target_resolved, 1) = 1
        """
        params: dict[str, Any] = {}
        if kb_name:
            sql += " WHERE e.kb_name = :kb_name"
            params["kb_name"] = kb_name
        sql += (
            " GROUP BY e.id, e.kb_name, e.title, e.entry_type ORDER BY link_count DESC LIMIT :limit"
        )
        params["limit"] = limit
        return self._exec(sql, params)

    def get_orphans(
        self,
        kb_name: str | None = None,
        *,
        readable_kbs: set[str] | None,
        link_origin: str = "wikilink",
    ) -> list[dict[str, Any]]:
        """Entries with no links in either direction.

        With ``readable_kbs`` (the caller's ``ReadScope`` set) an inbound
        link counts only from a readable source: whether a private entry
        links here is not the caller's to learn (P-R4).
        """
        params: dict[str, Any] = {}
        inbound = kb_names_clause("source_kb", readable_kbs, params)
        links, said, _ = _links_of(link_origin)
        sql = f"""
            SELECT e.id, e.kb_name, e.title, e.entry_type
            FROM entry e
            WHERE e.id NOT IN (
                SELECT source_id FROM {links} l WHERE source_kb = e.kb_name{said(inbound)}
            )
            AND e.id NOT IN (
                SELECT target_id FROM {links} l WHERE target_kb = e.kb_name
                AND COALESCE(target_resolved, 1) = 1
                {f"AND {inbound}" if inbound else ""}{said(inbound)}
            )
        """
        if kb_name:
            sql += " AND e.kb_name = :kb_name"
            params["kb_name"] = kb_name
        return self._exec(sql, params)

    # =====================================================================
    # Tags (raw SQL — shared via _exec)
    # =====================================================================

    def get_all_tags(
        self,
        kb_name: str | None = None,
        kb_names: set[str] | list[str] | None = None,
    ) -> list[tuple[str, int]]:
        conditions: list[str] = []
        params: dict[str, Any] = {}
        if kb_name:
            conditions.append("et.kb_name = :kb_name")
            params["kb_name"] = kb_name
        scope = kb_names_clause("et.kb_name", kb_names, params)
        if scope:
            conditions.append(scope)
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        rows = self._exec(
            f"""SELECT t.name, COUNT(*) as count
                FROM tag t JOIN entry_tag et ON t.id = et.tag_id
                {where}
                GROUP BY t.name ORDER BY count DESC""",
            params,
        )
        return [(r["name"], r["count"]) for r in rows]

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
        conditions: list[str] = []
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if kb_name:
            conditions.append("et.kb_name = :kb_name")
            params["kb_name"] = kb_name
        scope = kb_names_clause("et.kb_name", kb_names, params)
        if scope:
            conditions.append(scope)
        if prefix and literal_prefix:
            if self._session.get_bind().dialect.name == "postgresql":
                # PostgreSQL text cannot contain NUL, so no tag can match it.
                if "\x00" in prefix:
                    return []
                conditions.append('starts_with(t.name COLLATE "C", :prefix)')
            else:
                conditions.append("instr(t.name, :prefix) = 1")
            params["prefix"] = prefix
        elif prefix:
            conditions.append("t.name LIKE :prefix")
            params["prefix"] = f"{prefix}%"
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        sql = f"""
            SELECT t.name, COUNT(*) as count
            FROM tag t JOIN entry_tag et ON t.id = et.tag_id
            {where}
            GROUP BY t.name ORDER BY count DESC
            LIMIT :limit OFFSET :offset
        """
        rows = self._exec(sql, params)
        return [{"name": r["name"], "count": r["count"]} for r in rows]

    # =====================================================================
    # Timeline (raw SQL — shared via _exec)
    # =====================================================================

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
        """Get dated entries with their type and effective status, in date order.

        The returned status and status filters use the same expression (#62).
        A task whose children are all resolved counts as ``done`` though its
        file says ``open``. ``exclude_status`` keeps rows with no status.
        """
        from .. import effective_status

        params: dict[str, Any] = {"min_importance": min_importance}
        keys = effective_status.derived_done_keys(self._session, kb_name, kb_names)
        expr = effective_status.status_sql("", keys, params)
        # Keep the SELECT literal visible to the entry-row shape guard.
        sql = """
            SELECT id, kb_name, title, date, importance, location, summary,
                   entry_type, {status_expr} AS status
            FROM entry
            WHERE date IS NOT NULL AND date <> '' AND importance >= :min_importance
        """
        sql = sql.format(status_expr=expr)
        if kb_name:
            sql += " AND kb_name = :kb_name"
            params["kb_name"] = kb_name
        scope = kb_names_clause("kb_name", kb_names, params)
        if scope:
            sql += f" AND {scope}"
        if date_from:
            sql += " AND date >= :date_from"
            params["date_from"] = date_from
        if date_to:
            sql += " AND date <= :date_to"
            params["date_to"] = date_to
        if status:
            sql += f" AND {expr} = :status"
            params["status"] = status
        if exclude_status:
            binds = ", ".join(f":eks_{i}" for i in range(len(exclude_status)))
            for i, value in enumerate(exclude_status):
                params[f"eks_{i}"] = value
            # Keep NULL statuses when excluding only named statuses.
            sql += f" AND ({expr} IS NULL OR {expr} NOT IN ({binds}))"
        order = "DESC" if sort_order.lower() == "desc" else "ASC"
        sql += f" ORDER BY date {order} LIMIT :limit OFFSET :offset"
        params["limit"] = limit
        params["offset"] = offset
        return self._exec(sql, params)

    # =====================================================================
    # Object refs (raw SQL — shared via _exec)
    # =====================================================================

    def get_refs_from(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        return self._exec(
            """SELECT r.target_id as id, r.target_kb as kb_name, r.field_name, r.target_type,
                      e.title, e.entry_type
               FROM entry_ref r
               LEFT JOIN entry e ON r.target_id = e.id AND r.target_kb = e.kb_name
               WHERE r.source_id = :entry_id AND r.source_kb = :kb_name""",
            {"entry_id": entry_id, "kb_name": kb_name},
        )

    def get_refs_to(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        return self._exec(
            """SELECT r.source_id as id, r.source_kb as kb_name, r.field_name, r.target_type,
                      e.title, e.entry_type
               FROM entry_ref r
               JOIN entry e ON r.source_id = e.id AND r.source_kb = e.kb_name
               WHERE r.target_id = :entry_id AND r.target_kb = :kb_name""",
            {"entry_id": entry_id, "kb_name": kb_name},
        )

    # =====================================================================
    # Folder queries (raw SQL — shared via _exec)
    # =====================================================================

    def list_entries_in_folder(
        self,
        kb_name: str,
        folder_path: str,
        sort_by: str = "title",
        sort_order: str = "asc",
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        allowed_sorts = {"title", "entry_type", "updated_at", "created_at", "date"}
        if sort_by not in allowed_sorts:
            sort_by = "title"
        if sort_order not in ("asc", "desc"):
            sort_order = "asc"
        folder_prefix = escape_like(folder_path.rstrip("/") + "/")
        sql = f"""
            SELECT * FROM entry
            WHERE kb_name = :kb_name AND file_path LIKE :folder_prefix ESCAPE '\\'
              AND entry_type != 'collection'
            ORDER BY {sort_by} {sort_order}
            LIMIT :limit OFFSET :offset
        """
        rows = self._exec(
            sql,
            {
                "kb_name": kb_name,
                "folder_prefix": folder_prefix + "%",
                "limit": limit,
                "offset": offset,
            },
        )
        return shape_entry_rows(rows, self._session)

    def count_entries_in_folder(self, kb_name: str, folder_path: str) -> int:
        folder_prefix = escape_like(folder_path.rstrip("/") + "/")
        return (
            self._exec_scalar(
                """SELECT COUNT(*) FROM entry
               WHERE kb_name = :kb_name AND file_path LIKE :folder_prefix ESCAPE '\\'
                 AND entry_type != 'collection'""",
                {"kb_name": kb_name, "folder_prefix": folder_prefix + "%"},
            )
            or 0
        )

    # =====================================================================
    # Global counts (raw SQL — shared via _exec)
    # =====================================================================

    def get_global_counts(self, kb_names: set[str] | list[str] | None = None) -> dict[str, int]:
        if kb_names is None:
            tag_count = self._exec_scalar("SELECT COUNT(*) FROM tag") or 0
            link_count = self._exec_scalar("SELECT COUNT(*) FROM link") or 0
        else:
            # Scoped: a tag counts when an entry in a readable KB carries it,
            # and a link counts when both of its ends are in readable KBs --
            # the same rule /api/graph applies to edges.
            params: dict[str, Any] = {}
            tag_scope = kb_names_clause("et.kb_name", kb_names, params)
            tag_count = (
                self._exec_scalar(
                    f"SELECT COUNT(DISTINCT et.tag_id) FROM entry_tag et WHERE {tag_scope}",
                    params,
                )
                or 0
            )
            params = {}
            source_scope = kb_names_clause("source_kb", kb_names, params)
            target_scope = kb_names_clause("target_kb", kb_names, params)
            link_count = (
                self._exec_scalar(
                    f"SELECT COUNT(*) FROM link WHERE {source_scope} AND {target_scope}",
                    params,
                )
                or 0
            )
        return {
            "total_tags": tag_count,
            "total_links": link_count,
        }

    # =====================================================================
    # Edge endpoint queries (raw SQL — shared via _exec)
    # =====================================================================

    def get_edge_endpoints(self, entry_id: str, kb_name: str) -> list[dict[str, Any]]:
        """Get edge endpoints for an edge-type entry (what does this edge connect?)."""
        return self._exec(
            """
            SELECT ep.role, ep.field_name, ep.endpoint_id, ep.endpoint_kb,
                   ep.edge_type, e.title, e.entry_type
            FROM edge_endpoint ep
            LEFT JOIN entry e ON ep.endpoint_id = e.id AND ep.endpoint_kb = e.kb_name
            WHERE ep.edge_entry_id = :entry_id AND ep.edge_entry_kb = :kb_name
            """,
            {"entry_id": entry_id, "kb_name": kb_name},
        )

    def get_edges_by_endpoint(self, endpoint_id: str, kb_name: str) -> list[dict[str, Any]]:
        """Get edge entries where this entity is an endpoint (what edges connect TO this entity?)."""
        return self._exec(
            """
            SELECT ep.edge_entry_id as id, ep.edge_entry_kb as kb_name,
                   ep.role, ep.field_name, ep.edge_type,
                   e.title, e.entry_type
            FROM edge_endpoint ep
            JOIN entry e ON ep.edge_entry_id = e.id AND ep.edge_entry_kb = e.kb_name
            WHERE ep.endpoint_id = :endpoint_id AND ep.endpoint_kb = :kb_name
            """,
            {"endpoint_id": endpoint_id, "kb_name": kb_name},
        )

    def get_edges_between(self, id_a: str, id_b: str, kb_name: str) -> list[dict[str, Any]]:
        """Get edge entries that connect two entities (both are endpoints of the same edge)."""
        return self._exec(
            """
            SELECT DISTINCT e.id, e.kb_name, e.title, e.entry_type,
                   ep1.edge_type, ep1.role as role_a, ep2.role as role_b
            FROM edge_endpoint ep1
            JOIN edge_endpoint ep2 ON ep1.edge_entry_id = ep2.edge_entry_id
                                   AND ep1.edge_entry_kb = ep2.edge_entry_kb
            JOIN entry e ON ep1.edge_entry_id = e.id AND ep1.edge_entry_kb = e.kb_name
            WHERE ep1.endpoint_id = :id_a AND ep2.endpoint_id = :id_b
                  AND ep1.edge_entry_kb = :kb_name
            """,
            {"id_a": id_a, "id_b": id_b, "kb_name": kb_name},
        )
