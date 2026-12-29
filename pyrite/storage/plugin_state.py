"""A plugin's own tables, held to one caller by the engine, not by the plugin.

ADR-0060 decision 10 and its question 10, option (i), built: a plugin writes
plain SQL against the tables it declared, and sees only rows of KBs its caller
reads, writes only rows of KBs its caller writes, and under a change set
neither changes nor sees past it.

How: each call gets a connection of its own whose main database is empty. The
plugin's file is attached under a random name, and each declared table is a
temporary view with ``INSTEAD OF`` triggers. Those write through a view kept
beside the table (``_port_ddl``). SQLite's authorizer refuses every other
table, every schema change and every pragma. The SQL is never parsed
here: only its first word is read, since a plan would print the random name.
It is a scope, not a sandbox: a plugin is Python in this process
(ADR-0040 section 5).
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..exceptions import ConflictError, Forbidden, PluginError, StorageError
from .errors import storage_error_from

_TABLES = "plugin_table"
_SHADOW = "__change"
_PORT = "__write"
#: Authorizer actions a plugin's statement may take on its own views.
_WRITES = (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE)
_FREE = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE)
#: The first word of a statement a plugin may run, after comments and empty statements.
_STATEMENT = re.compile(
    r"(?>[\s;]|--[^\n]*\n|/\*.*?\*/)*+(?:select|insert|update|delete|replace|with|values)\b",
    re.DOTALL | re.IGNORECASE,
)


class PluginTablesBehindError(PluginError):
    """A plugin's tables are older than its declaration; the operator migrates them."""

    error_code = "PLUGIN_TABLES_BEHIND"


class PluginState:
    """The declared tables of one plugin in one file: the index, or a file of
    application state beside it (ADR-0060 question 9)."""

    def __init__(self, path: Path, plugin: str, tables: Sequence[Mapping[str, Any]]):
        self.path = path
        self.plugin = plugin
        self.tables = {str(t["name"]): dict(t) for t in tables}
        prefix = plugin.replace("-", "_") + "_"
        for name, table in self.tables.items():
            if not name.startswith(prefix):
                raise PluginError(f"Table `{name}` of plugin `{plugin}` must start with `{prefix}`")
            if "kb_name" not in _columns(table):
                raise PluginError(f"Table `{name}` needs a `kb_name`: a row belongs to a KB")

    # -- shape ------------------------------------------------------------

    def ensure(self) -> None:
        """Create what is not there. A table behind its declared ``version`` is
        refused: only ``migrate``, the operator's step, changes one."""
        with self._open() as conn:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_TABLES} (name text PRIMARY KEY, version integer)"
            )
            for name, table in self.tables.items():
                held = conn.execute(
                    f"SELECT version FROM {_TABLES} WHERE name = ?", (name,)
                ).fetchone()
                version = int(table.get("version", 1))
                if held is None:
                    there = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE name = ?", (name,)
                    ).fetchone()
                    if not there:
                        for statement in _ddl(name, table):
                            conn.execute(statement)
                    # A table from before versions were kept is at version 1.
                    held = (1 if there else version,)
                    conn.execute(f"INSERT INTO {_TABLES} VALUES (?, ?)", (name, held[0]))
                if held[0] < version:
                    raise PluginTablesBehindError(
                        f"Table `{name}` of plugin `{self.plugin}` is at version {held[0]} and the "
                        f"plugin needs {version}: the operator runs its migration first"
                    )
                conn.execute(_shadow_ddl(name, table))
                for statement in _port_ddl(name, table):
                    conn.execute(statement)

    def migrate(self) -> list[str]:
        """Run the named steps each table is behind by, in one transaction."""
        ran = []
        with self._open() as conn:
            for name, table in self.tables.items():
                row = conn.execute(
                    f"SELECT version FROM {_TABLES} WHERE name = ?", (name,)
                ).fetchone()
                at = row[0] if row else 1
                steps = table.get("migrations") or {}
                for version in range(at + 1, int(table.get("version", 1)) + 1):
                    if version not in steps:
                        raise PluginError(f"Table `{name}` has no step to version {version}")
                    label, statements = steps[version]
                    for statement in statements:
                        conn.execute(statement)
                    conn.execute(f"INSERT OR REPLACE INTO {_TABLES} VALUES (?, ?)", (name, version))
                    ran.append(f"{name} {version}: {label}")
                # Their columns follow the table's: made again, once it is empty.
                conn.execute(f"DROP TABLE IF EXISTS {name}{_SHADOW}")
                conn.execute(f"DROP VIEW IF EXISTS {name}{_PORT}")
        self.ensure()
        return ran

    def land(self, change_set: str) -> None:
        """Make a change set's rows canonical, with its entries, not before."""
        with self._open() as conn:
            for name, table in self.tables.items():
                cols = _columns(table)
                key = _key(table)
                shadow = f"{name}{_SHADOW}"
                rows = conn.execute(
                    f"SELECT * FROM {shadow} WHERE _set = ? ORDER BY _row", (change_set,)
                ).fetchall()
                for row in rows:
                    if row["_base"] is not None:
                        conn.execute(f"DELETE FROM {name} WHERE {key} = ?", (row["_base"],))
                    if not row["_gone"]:
                        # A row made in the change set takes its key at landing.
                        kept = [c for c in cols if c != key or row["_base"] is not None]
                        conn.execute(
                            f"INSERT INTO {name} ({', '.join(kept)}) "
                            f"VALUES ({', '.join('?' * len(kept))})",
                            [row[c] for c in kept],
                        )
                conn.execute(f"DELETE FROM {shadow} WHERE _set = ?", (change_set,))

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    # -- one call ---------------------------------------------------------

    def bound(
        self,
        readable: Iterable[str] | None,
        writable: Iterable[str] | None,
        *,
        change_set: str | None = None,
    ) -> StateHandle:
        """The handle for one call. ``None`` is every KB (the operator)."""
        return StateHandle(self, readable, writable, change_set)


class StateHandle:
    """SQL over the plugin's tables, for one call. Use as a context manager:
    it commits on the way out and rolls back on an error."""

    def __init__(
        self,
        state: PluginState,
        readable: Iterable[str] | None,
        writable: Iterable[str] | None,
        change_set: str | None,
    ):
        self._real = f"s{secrets.token_hex(8)}"
        conn = sqlite3.connect(":memory:", timeout=30)
        conn.row_factory = sqlite3.Row
        self._conn = conn
        try:
            conn.execute(f"ATTACH DATABASE ? AS {self._real}", (str(state.path),))
            for table, kbs in (("_reads", readable), ("_writes", writable)):
                conn.execute(f"CREATE TEMP TABLE {table} (kb text PRIMARY KEY)")
                conn.executemany(
                    f"INSERT INTO temp.{table} VALUES (?)", [(kb,) for kb in kbs or ()]
                )
            for name, table in state.tables.items():
                for statement in self._views(name, table, readable, writable, change_set):
                    conn.execute(statement)
            conn.commit()
        except sqlite3.Error as exc:
            conn.close()
            raise storage_error_from(exc) from exc
        self._mine = set(state.tables)
        self._ports = {f"{n}{_PORT}_{op}": (n, n + _PORT) for n in state.tables for op in "iud"}
        conn.set_authorizer(self._allow)

    def _views(
        self,
        name: str,
        table: Mapping[str, Any],
        readable: Any,
        writable: Any,
        change_set: str | None,
    ) -> list[str]:
        cols, key, real = _columns(table), _key(table), f"{self._real}.{name}"
        listed = ", ".join(cols)
        seen = "1" if readable is None else "kb_name IN (SELECT kb FROM temp._reads)"
        may = "1" if writable is None else "{}.kb_name IN (SELECT kb FROM temp._writes)"
        # Not `NOT`: a row whose KB is null is in no KB the caller writes.
        refuse = "SELECT RAISE(ABORT, 'PYRITE_FORBIDDEN') WHERE ({}) IS NOT TRUE;"
        new, old = refuse.format(may.format("NEW")), refuse.format(may.format("OLD"))
        # What a trigger writes has a bare name: an older SQLite (3.45) takes no
        # other there, and finds the plugin's own view under the table's name.
        if change_set is None:
            view = f"SELECT {listed} FROM {real} WHERE {seen}"
            # The conflict clause of the plugin's statement outranks these, so
            # `OR REPLACE` would delete the row in the way, whosever it is.
            unique = [i["columns"] for i in table.get("indexes") or () if i.get("unique")]
            same = " OR ".join(
                "(" + " AND ".join(f"held.{c} = NEW.{c}" for c in on) + ")"
                for on in ([key], *unique)
            )
            taken = (
                f"SELECT RAISE(ABORT, 'PYRITE_TAKEN') FROM {real} AS held WHERE ({same}) "
                f"AND (({seen}) AND {may.format('held')}) IS NOT TRUE"
            )
            port = f"INSERT INTO {name}{_PORT} (_op, _at, {listed}) VALUES ({{}}, {{}}, {{}});"
            values = ", ".join("NEW." + c for c in cols)
            insert = f"{taken}; " + port.format("'i'", "NULL", values)
            update = f"{taken} AND held.{key} IS NOT OLD.{key}; " + port.format(
                "'u'", f"OLD.{key}", values
            )
            delete = port.format("'d'", f"OLD.{key}", ", ".join("NULL" for _ in cols))
        else:
            mark = "'" + change_set.replace("'", "''") + "'"
            to = f"{name}{_SHADOW}"
            shadow = f"{self._real}.{to}"
            # A row made in the change set has the key -_row until it lands.
            made = ", ".join(f"coalesce({key}, -_row)" if c == key else c for c in cols)
            view = (
                f"SELECT {listed} FROM {real} WHERE ({seen}) AND {key} NOT IN "
                f"(SELECT _base FROM {shadow} WHERE _set = {mark} AND _base IS NOT NULL) "
                f"UNION ALL SELECT {made} FROM {shadow} WHERE _set = {mark} AND NOT _gone "
                f"AND ({seen})"
            )
            # A key is given by the table alone: a row that named another's here
            # would be that row to the next statement, and at the landing.
            made_of = "INSERT INTO {} (_set, _base, _gone, {}) SELECT {}, {}, 0, {}"
            values = ", ".join("NULL" if c == key else "NEW." + c for c in cols)
            insert = made_of.format(to, listed, mark, "NULL", values) + ";"
            values = ", ".join(f"OLD.{key}" if c == key else "NEW." + c for c in cols)
            sets = ", ".join(f"{c} = NEW.{c}" for c in cols if c != key)
            update = (
                made_of.format(to, listed, mark, f"OLD.{key}", values)
                + f" WHERE OLD.{key} > 0 AND NOT EXISTS "
                f"(SELECT 1 FROM {shadow} WHERE _set = {mark} AND _base = OLD.{key}); "
                f"UPDATE {to} SET {sets} WHERE _set = {mark} "
                f"AND (_base = OLD.{key} OR _row = -OLD.{key});"
            )
            delete = (
                f"INSERT INTO {to} (_set, _base, _gone, {listed}) "
                f"SELECT {mark}, OLD.{key}, 1, {', '.join('OLD.' + c for c in cols)} "
                f"WHERE OLD.{key} > 0 AND NOT EXISTS "
                f"(SELECT 1 FROM {shadow} WHERE _set = {mark} AND _base = OLD.{key}); "
                f"UPDATE {to} SET _gone = 1 WHERE _set = {mark} "
                f"AND (_base = OLD.{key} OR _row = -OLD.{key});"
            )
        # The name SQLite reports for who reads a table can be a CTE's, which a
        # statement chooses. So what may read the real one has a random name,
        # and the plugin's name is a view of that.
        inner, on = f"{self._real}_{name}", f"INSTEAD OF {{}} ON temp.{name} BEGIN {{}} END"
        return [
            f"CREATE TEMP VIEW {inner} AS {view}",
            f"CREATE TEMP VIEW {name} AS SELECT * FROM temp.{inner}",
            f"CREATE TEMP TRIGGER {inner}_i " + on.format("INSERT", new + insert),
            f"CREATE TEMP TRIGGER {inner}_u " + on.format("UPDATE", old + new + update),
            f"CREATE TEMP TRIGGER {inner}_d " + on.format("DELETE", old + delete),
        ]

    def _allow(self, action: int, one: Any, two: Any, db: Any, source: Any) -> int:
        """Reads of the views; writes to them; what a view or trigger does itself."""
        if action in _FREE:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            return sqlite3.SQLITE_DENY if two == "load_extension" else sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_TRANSACTION:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ or action in _WRITES:
            if str(source or "").startswith(self._real):
                return sqlite3.SQLITE_OK
            # A CTE can take this name too. It finds nothing: the port has no
            # rows, and the table behind it is under the random name.
            if db == self._real and one in self._ports.get(str(source), ()):
                return sqlite3.SQLITE_OK
            if db == "temp" and (one in self._mine or str(one).startswith(self._real)):
                return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def execute(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """Run one statement and return its rows."""
        if not _STATEMENT.match(sql) or self._real in sql.lower():
            raise Forbidden("A plugin's SQL reads and writes its own declared tables only")
        try:
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]
        except sqlite3.IntegrityError as exc:
            if "PYRITE_FORBIDDEN" in str(exc):
                raise Forbidden("Not permitted to write a row of that KB") from exc
            # PYRITE_TAKEN too: a row in the way is told alike, whosever it is.
            raise ConflictError("A row with that key is already there") from exc
        except sqlite3.DatabaseError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_AUTH:
                raise Forbidden("A plugin's SQL reaches its own declared tables only") from exc
            raise _said(exc) from exc

    def upsert(self, table: str, key: Mapping[str, Any], values: Mapping[str, Any]) -> None:
        """Set ``values`` on the row ``key`` names, or add it.

        SQLite refuses ``ON CONFLICT`` on a view, so this one statement a
        plugin cannot write as SQL.
        """
        if table not in self._mine:
            raise Forbidden("A plugin's SQL reaches its own declared tables only")
        where = " AND ".join(f"{k} = ?" for k in key)
        if not self._conn.in_transaction:
            self._conn.execute("BEGIN IMMEDIATE")
        if self.execute(f"SELECT 1 FROM {table} WHERE {where}", list(key.values())):
            sets = ", ".join(f"{k} = ?" for k in values)
            self.execute(
                f"UPDATE {table} SET {sets} WHERE {where}", [*values.values(), *key.values()]
            )
        else:
            row = {**key, **values}
            self.execute(
                f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                list(row.values()),
            )

    def __enter__(self) -> StateHandle:
        return self

    def __exit__(self, kind: Any, exc: Any, tb: Any) -> None:
        (self._conn.commit if kind is None else self._conn.rollback)()
        self.close()

    def close(self) -> None:
        self._conn.close()


def _said(exc: sqlite3.DatabaseError) -> StorageError:
    return storage_error_from(exc, "A plugin's statement failed")


def _columns(table: Mapping[str, Any]) -> list[str]:
    return [str(c["name"]) for c in table["columns"]]


def _key(table: Mapping[str, Any]) -> str:
    keys = [str(c["name"]) for c in table["columns"] if c.get("primary_key")]
    if len(keys) != 1:
        raise PluginError(f"Table `{table['name']}` needs one integer primary key")
    return keys[0]


def _ddl(name: str, table: Mapping[str, Any]) -> list[str]:
    cols = []
    for col in table["columns"]:
        spelled = f"{col['name']} {col.get('type', 'TEXT')}"
        if col.get("primary_key"):
            spelled += " PRIMARY KEY"
        elif col.get("nullable") is False:
            spelled += " NOT NULL"
        if "default" in col:
            spelled += f" DEFAULT {col['default']}"
        cols.append(spelled)
    out = [f"CREATE TABLE {name} ({', '.join(cols)})"]
    for index in table.get("indexes") or ():
        on = index["columns"]
        unique = "UNIQUE " if index.get("unique") else ""
        out.append(
            f"CREATE {unique}INDEX IF NOT EXISTS idx_{name}_{'_'.join(on)} ON {name} "
            f"({', '.join(on)})"
        )
    return out


def _shadow_ddl(name: str, table: Mapping[str, Any]) -> str:
    cols = ", ".join(f"{c['name']} {c.get('type', 'TEXT')}" for c in table["columns"])
    return (
        f"CREATE TABLE IF NOT EXISTS {name}{_SHADOW} (_row integer PRIMARY KEY, "
        f"_set text NOT NULL, _base integer, _gone integer NOT NULL, {cols})"
    )


def _port_ddl(name: str, table: Mapping[str, Any]) -> list[str]:
    """The view a call's triggers write through, and what it does to the table:
    a row put in it is one change. It reads nothing and holds nothing."""
    cols, key, port = _columns(table), _key(table), f"{name}{_PORT}"
    listed = ", ".join(cols)
    does = {
        "i": f"INSERT INTO {name} ({listed}) VALUES ({', '.join('NEW.' + c for c in cols)})",
        "u": f"UPDATE {name} SET {', '.join(f'{c} = NEW.{c}' for c in cols)} "
        f"WHERE {key} IS NEW._at",
        "d": f"DELETE FROM {name} WHERE {key} IS NEW._at",
    }
    empty = ", ".join(f"NULL AS {c}" for c in ("_op", "_at", *cols))
    return [f"CREATE VIEW IF NOT EXISTS {port} AS SELECT {empty} WHERE 0"] + [
        f"CREATE TRIGGER IF NOT EXISTS {port}_{op} INSTEAD OF INSERT ON {port} "
        f"WHEN NEW._op = '{op}' BEGIN {statement}; END"
        for op, statement in does.items()
    ]


Opener = Callable[[], PluginState]
