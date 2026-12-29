"""The protocol tables in a database: made, never migrated (SPIKE.md S3).

They are derived, so a change of shape is "drop, create, derive again". A stamp
row says which layout the tables have, and one per KB which bindings its rows
were derived under; a KB whose stamp is not today's is derived again on its
next sync, and a query over it says it is behind.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from ..exceptions import InvalidParameterError
from .registry import DERIVED_TABLES, INT, PROTOCOLS, REAL, REPORT_COLUMNS, REPORTS, TEXT

#: Raise when a table, a column or what a projection stores changes.
LAYOUT = 3
STAMP = "proto_stamp"

#: Which types a KB's stamp was computed for are the KB's, not the database's:
#: the layout is stamped under this name, which no KB can have.
_LAYOUT_ROW = ""

Execute = Callable[..., Any]


def _column(name: str, kind: str, dialect: str) -> str:
    if dialect == "postgresql":
        # Bytewise order: an interval's text sorts in time order only there.
        spelled = {TEXT: 'text COLLATE "C"', INT: "bigint", REAL: "double precision"}[kind]
        # As `entry` and `link` spell them: Postgres keeps no statistics through
        # a UNION ALL whose halves differ in type or collation, and loops.
        if name.endswith(("_id", "_kb")) or name == "relation":
            spelled = "varchar"
        elif name == "origin":
            spelled = "text"
    else:
        spelled = {TEXT: "TEXT", INT: "INTEGER", REAL: "REAL"}[kind]
    return f"{name} {spelled}"


#: Every table written with an entry: ``{name: (columns, indexes)}``.
_TABLES = {p.table: (p.columns, p.indexes) for p in PROTOCOLS.values() if p.shares is None}
_TABLES[REPORTS] = (REPORT_COLUMNS, ())


def _create(table: str, dialect: str) -> list[str]:
    names, indexes = _TABLES[table]
    columns = ", ".join(_column(name, kind, dialect) for name, kind in names)
    out = [
        f"CREATE TABLE IF NOT EXISTS {table} (entry_id varchar NOT NULL, "
        f"kb_name varchar NOT NULL, {columns}, FOREIGN KEY (entry_id, kb_name) REFERENCES entry (id, kb_name) "
        "ON DELETE CASCADE)",
        f"CREATE INDEX IF NOT EXISTS ix_{table}_entry ON {table} (entry_id, kb_name)",
    ]
    for keys in indexes:
        name = f"ix_{table}_{'_'.join(keys)}"
        out.append(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({', '.join(keys)})")
    return out


def _spatial(dialect: str, rtree: bool) -> list[str]:
    if dialect == "postgresql":
        return [
            "CREATE INDEX IF NOT EXISTS ix_proto_location_box ON proto_location USING gist "
            "(box(point(west, south), point(east, north))) WHERE south IS NOT NULL"
        ]
    if not rtree:
        return []
    # An R-tree stores 32-bit floats rounded outward: it narrows, and the
    # clause's own comparison on `proto_location` decides. A box across the
    # 180th meridian (west > east) is kept as the whole band of latitude.
    return [
        "CREATE VIRTUAL TABLE IF NOT EXISTS proto_location_rtree USING "
        "rtree(id, south, north, west, east)",
        "CREATE TRIGGER IF NOT EXISTS proto_location_ai AFTER INSERT ON proto_location "
        "WHEN new.south IS NOT NULL BEGIN "
        "INSERT INTO proto_location_rtree VALUES (new.rowid, new.south, new.north, "
        "CASE WHEN new.west > new.east THEN -180 ELSE new.west END, "
        "CASE WHEN new.west > new.east THEN 180 ELSE new.east END); END",
        "CREATE TRIGGER IF NOT EXISTS proto_location_ad AFTER DELETE ON proto_location "
        "WHEN old.south IS NOT NULL BEGIN "
        "DELETE FROM proto_location_rtree WHERE id = old.rowid; END",
    ]


#: Every edge, whichever table holds it (SPIKE.md S6): a table expression, not
#: a view, which would stop SQLite renaming or rebuilding `link`. ``link``'s
#: rows are read where they are: their targets are resolved by path as other
#: entries come and go, which no projection of one entry can do.
EDGES = """(SELECT source_id, source_kb, target_id, target_kb, relation, 'wikilink' AS origin,
source_id AS entry_id, source_kb AS kb_name FROM link WHERE COALESCE(target_resolved, 1) = 1
UNION ALL SELECT source_id, source_kb, target_id, target_kb, relation, origin, entry_id, kb_name
FROM proto_edge)"""


#: What a read of links takes when it is asked for ``origin=all`` (ADR-0056
#: D19): ``link``'s own columns for every edge the index holds.
#: ``asserted_in`` is the KB whose file says so; a caller must read that too.
ALL_LINKS = """(SELECT source_id, source_kb, target_id, target_kb, target_prefix, target_resolved,
relation, inverse_relation, note, 'wikilink' AS origin, source_kb AS asserted_in FROM link
UNION ALL SELECT source_id, source_kb, target_id, target_kb, NULL, 1, relation, NULL, NULL, origin,
kb_name FROM proto_edge)"""

#: The answers of ``origin`` on backlinks, outlinks, the graph and orphans.
LINK_ORIGINS = ("wikilink", "all")


def link_source(origin: str) -> str:
    """The table a link read takes for ``origin``."""
    if origin not in LINK_ORIGINS:
        raise InvalidParameterError(f"`origin` is one of {', '.join(LINK_ORIGINS)}, not {origin!r}")
    return "link" if origin == "wikilink" else ALL_LINKS


def ensure(execute: Execute, dialect: str, *, rtree: bool = False) -> bool:
    """Make the tables, dropping ones of another layout. True when it changed anything.

    ``execute(sql)`` runs one statement and returns its rows.
    """
    stamp = (
        f"CREATE TABLE IF NOT EXISTS {STAMP} "
        "(kb_name text PRIMARY KEY, layout integer NOT NULL, bindings text)"
    )
    execute(stamp)
    rows = list(execute(f"SELECT layout FROM {STAMP} WHERE kb_name = '{_LAYOUT_ROW}'") or [])
    if rows and int(rows[0][0]) == LAYOUT:
        return False
    drop(execute, dialect)
    execute(stamp)
    for table in DERIVED_TABLES:
        for statement in _create(table, dialect):
            execute(statement)
    for statement in _spatial(dialect, rtree):
        execute(statement)
    execute(f"INSERT INTO {STAMP} (kb_name, layout) VALUES ('{_LAYOUT_ROW}', {LAYOUT})")
    return True


def drop(execute: Execute, dialect: str) -> None:
    if dialect != "postgresql":
        for trigger in ("proto_location_ai", "proto_location_ad"):
            execute(f"DROP TRIGGER IF EXISTS {trigger}")
        execute("DROP TABLE IF EXISTS proto_location_rtree")
    for table in (*DERIVED_TABLES, STAMP):
        execute(f"DROP TABLE IF EXISTS {table}")


#: ``INSERT`` with the driver-neutral ``:name`` parameters the backends use.
INSERTS = {
    table: (
        f"INSERT INTO {table} (entry_id, kb_name, {', '.join(c for c, _ in columns)}) "
        f"VALUES (:entry_id, :kb_name, {', '.join(':' + c for c, _ in columns)})"
    )
    for table, (columns, _) in _TABLES.items()
}


DELETES = [
    f"DELETE FROM {t} WHERE entry_id = :entry_id AND kb_name = :kb_name" for t in DERIVED_TABLES
]


def rows_for(
    entry_id: str, kb_name: str, rows: dict[str, list[dict[str, Any]]]
) -> Iterable[tuple[str, list[dict[str, Any]]]]:
    """``(insert statement, parameters)`` for each table with rows."""
    for table, found in rows.items():
        if found:
            yield INSERTS[table], [{"entry_id": entry_id, "kb_name": kb_name, **r} for r in found]
