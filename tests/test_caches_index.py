"""A copied empty index is the one a fresh open would make (#2695).

`tests/_caches.py` gives each world a copy of an index made once per worker.
These tests pin its key and what the copy must be. They drive no entry point:
they patch what builds a schema, to show that the cache notices.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import stat
import sys
from types import SimpleNamespace

import pytest

from pyrite.storage.database import PyriteDB
from tests import _caches
from tests._world import build_world

pytestmark = pytest.mark.skipif(not _caches.ENABLED, reason="PYRITE_TEST_CACHES=0")


def _schema(path) -> list:
    """Every table, index and trigger SQLite holds, and the migrations recorded."""
    with contextlib.closing(sqlite3.connect(path)) as conn:
        objects = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        applied = conn.execute("SELECT version FROM schema_version ORDER BY version").fetchall()
        pragmas = [conn.execute(f"PRAGMA {p}").fetchone() for p in ("journal_mode", "user_version")]
    return [objects, applied, pragmas]


def _rows(path) -> dict:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {
            name: conn.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            for name in names
            if not name.startswith("vec_entry")  # needs the extension loaded
        }


def test_a_copied_index_is_the_one_a_fresh_open_makes(tmp_path):
    fresh, copied = tmp_path / "fresh.db", tmp_path / "copied.db"
    PyriteDB(fresh).close()
    _caches.place_empty_index(copied)
    assert _schema(copied) == _schema(fresh)
    assert _rows(copied) == _rows(fresh)
    PyriteDB(copied).close()  # and opening it, as a world does, changes nothing
    assert _schema(copied) == _schema(fresh)
    assert _rows(copied) == _rows(fresh)


def test_a_copied_index_is_private(tmp_path):
    path = tmp_path / "new" / "index.db"
    old = os.umask(0)
    try:
        _caches.place_empty_index(path)
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("kind", ["file", "dangling link"])
def test_what_is_already_there_is_left_alone(tmp_path, kind):
    path = tmp_path / "index.db"
    if kind == "file":
        path.write_bytes(b"not an index")
    else:
        path.symlink_to(tmp_path / "gone")
    _caches.place_empty_index(path)
    if kind == "file":
        assert path.read_bytes() == b"not an index"
    else:
        assert path.is_symlink() and not path.exists()


def test_two_worlds_share_a_template_and_no_file(tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    _caches.place_empty_index(a)
    made = len(_caches._templates)
    _caches.place_empty_index(b)
    assert len(_caches._templates) == made
    with contextlib.closing(sqlite3.connect(a)) as conn:
        conn.execute("CREATE TABLE mine (x)")
    c = tmp_path / "c.db"
    _caches.place_empty_index(c)
    assert "mine" not in _rows(b) and "mine" not in _rows(c)


def _plugin_table(mp):
    from pyrite.plugins import get_registry

    registry = get_registry()
    tables = registry.get_all_db_tables()
    planted = {"name": "planted", "columns": [{"name": "x", "type": "TEXT"}]}
    mp.setattr(registry, "get_all_db_tables", lambda: [*tables, planted])


def _virtual_table(mp):
    from pyrite.storage import connection

    make = connection.create_fts_tables

    def create(conn):
        make(conn)
        conn.execute("CREATE TABLE IF NOT EXISTS planted (x)")

    mp.setattr(connection, "create_fts_tables", create)


def _open_step(mp):
    prepare = PyriteDB._prepare_schema

    def prepared(self):
        prepare(self)
        self._raw_conn.execute("CREATE TABLE IF NOT EXISTS planted (x)")

    mp.setattr(PyriteDB, "_prepare_schema", prepared)


def _migration(mp):
    """A migration's SQL edited in place: the list and the entry are the same."""
    from pyrite.storage.migrations import MIGRATIONS

    mp.setattr(MIGRATIONS[0], "up", f"CREATE TABLE planted (x);{MIGRATIONS[0].up}")


@pytest.mark.parametrize("plant", [_plugin_table, _virtual_table, _open_step, _migration])
def test_a_change_to_what_builds_the_schema_gives_a_fresh_template(tmp_path, plant, monkeypatch):
    before, during, after = (tmp_path / f"{n}.db" for n in ("before", "during", "after"))
    _caches.place_empty_index(before)
    with monkeypatch.context() as mp:
        plant(mp)
        _caches.place_empty_index(during)
    _caches.place_empty_index(after)
    assert [("planted" in _rows(p)) for p in (before, during, after)] == [False, True, False]


def test_an_index_made_with_sqlite_vec_blocked_has_no_vector_table(tmp_path, monkeypatch):
    pytest.importorskip("sqlite_vec")
    before, during = tmp_path / "before.db", tmp_path / "during.db"
    _caches.place_empty_index(before)
    monkeypatch.setitem(sys.modules, "sqlite_vec", None)
    _caches.place_empty_index(during)

    def has_vectors(path):
        with contextlib.closing(sqlite3.connect(path)) as conn:
            sql = "SELECT count(*) FROM sqlite_master WHERE name = 'vec_entry'"
            return bool(conn.execute(sql).fetchone()[0])

    assert has_vectors(before) and not has_vectors(during)


def test_a_column_edited_in_place_gives_a_fresh_template(tmp_path, monkeypatch):
    from pyrite.storage import models

    before, during = tmp_path / "before.db", tmp_path / "during.db"
    _caches.place_empty_index(before)
    column = models.Base.metadata.tables["entry"].columns["title"]
    monkeypatch.setattr(column, "nullable", not column.nullable)
    _caches.place_empty_index(during)
    assert _schema(before) != _schema(during)


def _key():
    values, objects = _caches._schema_parts()
    return (*values, *map(id, objects)), objects  # held, so that no id is reused


@pytest.mark.parametrize(
    "attribute", ["type", "nullable", "primary_key", "unique", "server_default"]
)
def test_the_key_holds_what_a_column_says(attribute, monkeypatch):
    from pyrite.storage import models

    before = _key()
    column = models.Base.metadata.tables["entry"].columns["title"]
    monkeypatch.setattr(column, attribute, object())
    assert _key()[0] != before[0]


@pytest.mark.parametrize("swapped", ["table", "column"])
def test_the_key_tells_a_table_or_column_from_its_lookalike(swapped, monkeypatch):
    from pyrite.storage import models

    kind = object()

    def column():
        same = {"nullable": True, "primary_key": False, "unique": None, "server_default": None}
        return SimpleNamespace(type=kind, **same)

    def table(*columns):
        return SimpleNamespace(columns=columns, indexes=(), constraints=())

    first = column()
    one = table(first)
    other = table(first if swapped == "table" else column())
    if swapped == "column":  # the same table, its column replaced
        other, one.columns, columns = one, (first,), other.columns
    monkeypatch.setattr(models.Base, "metadata", SimpleNamespace(tables={"t": one}))
    before = _key()
    models.Base.metadata.tables["t"] = other
    if swapped == "column":
        other.columns = columns
    assert _key()[0] != before[0]


@pytest.mark.parametrize("what", ["table", "column", "index", "constraint"])
def test_the_key_holds_every_part_of_every_table(what):
    import sqlalchemy as sa

    from pyrite.storage.models import Base

    before = _key()
    metadata = Base.metadata
    entry = metadata.tables["entry"]
    if what == "table":
        added = sa.Table("planted", metadata)
        undo = lambda: metadata.remove(added)  # noqa: E731
    elif what == "column":
        # A column like the one it replaces: only its identity differs.
        spare = sa.Table("spare", sa.MetaData(), sa.Column("x", entry.c.title.type))
        added = spare.c.x
        entry._columns.add(added)
        undo = lambda: entry._columns.remove(added)  # noqa: E731
    else:
        holder = entry.indexes if what == "index" else entry.constraints
        added = object()
        holder.add(added)
        undo = lambda: holder.remove(added)  # noqa: E731
    try:
        assert _key()[0] != before[0]
    finally:
        undo()
    assert _key()[0] == before[0]


@pytest.mark.parametrize(
    "module", "connection database migrations models schema_repair virtual_tables".split()
)
def test_the_key_holds_every_name_of_the_modules_that_build_a_schema(module, monkeypatch):
    before = _key()
    monkeypatch.setattr(f"pyrite.storage.{module}.planted", object(), raising=False)
    assert _key()[0] != before[0]


@pytest.mark.parametrize(
    "owner",
    ["database.PyriteDB", "connection.ConnectionMixin", "migrations.MigrationManager"],
)
def test_the_key_holds_every_method_that_builds_a_schema(owner, monkeypatch):
    before = _key()
    monkeypatch.setattr(f"pyrite.storage.{owner}.planted", object(), raising=False)
    assert _key()[0] != before[0]


def test_the_key_holds_how_sqlite_vec_loads(monkeypatch):
    sqlite_vec = pytest.importorskip("sqlite_vec")
    before = _key()
    monkeypatch.setattr(sqlite_vec, "load", object())
    assert _key()[0] != before[0]


#: What SQLite keeps per connection and a schema step could leave changed.
_CONNECTION_PRAGMAS = (
    "foreign_keys busy_timeout synchronous journal_mode locking_mode query_only read_uncommitted "
    "recursive_triggers ignore_check_constraints writable_schema legacy_alter_table "
    "defer_foreign_keys trusted_schema temp_store"
).split()


def test_the_handle_that_creates_an_index_is_like_any_other(tmp_path):
    """Worlds open a copy, so no world holds the connection that created its
    tables. This does: whatever creation and the migrations did to it (a pragma
    turned off for a table rebuild, a transaction or a lock left open) must not
    outlive them."""

    def state(path):
        db = PyriteDB(path)
        try:
            raw = db._raw_conn
            with contextlib.closing(sqlite3.connect(path, timeout=0)) as other:
                other.execute("BEGIN IMMEDIATE")  # no lock is held
                other.rollback()
            with db.engine.connect() as pooled:
                pool = {
                    p: pooled.exec_driver_sql(f"PRAGMA {p}").fetchone() for p in _CONNECTION_PRAGMAS
                }
            own = {p: tuple(raw.execute(f"PRAGMA {p}").fetchone()) for p in _CONNECTION_PRAGMAS}
            return own, {p: tuple(v) for p, v in pool.items()}, raw.in_transaction
        finally:
            db.close()

    path = tmp_path / "index.db"
    created, reopened = state(path), state(path)
    assert created == reopened
    assert created[0]["foreign_keys"] == created[1]["foreign_keys"] == (1,)
    assert not created[2]


def test_a_world_opens_its_copy_through_the_production_path(tmp_path, monkeypatch):
    """The copy saves the table creation, not the open: every step still runs."""
    steps = ("_load_extensions", "_prepare_schema", "_run_migrations", "_repair_schema")
    ran = []
    for name in steps:
        real = getattr(PyriteDB, name)

        def step(self, *args, _name=name, _real=real):
            ran.append((_name, self.db_path))
            return _real(self, *args)

        monkeypatch.setattr(PyriteDB, name, step)
    world = build_world(tmp_path / "w", rest=False)
    world.close()
    path = world.config.settings.index_path
    assert [name for name, where in ran if where == path] == list(steps)
