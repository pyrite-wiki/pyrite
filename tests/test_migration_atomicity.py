"""A migration applies every statement and records its version, or changes nothing (#2134)."""

import sqlite3
from contextlib import closing

import pytest

from pyrite.storage import migrations
from pyrite.storage.migrations import (
    Migration,
    MigrationError,
    MigrationManager,
    _split_statements,
)

FAKE_VERSION = 1000


class _HandlerManager(MigrationManager):
    """A manager whose fake migration is a ``_apply_vN`` handler, as v7..v30 are."""

    def _apply_v1000(self) -> None:
        self.conn.execute("CREATE TABLE fake_added (x INTEGER)")
        self.conn.execute("CREATE TABLE fake_added (x INTEGER)")  # already exists: fails


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row[0] for row in rows}


@pytest.fixture
def conn(tmp_path):
    connection = sqlite3.connect(str(tmp_path / "index.db"))
    yield connection
    connection.close()


def _install(monkeypatch, migration: Migration) -> None:
    monkeypatch.setattr(migrations, "MIGRATIONS", [*migrations.MIGRATIONS, migration])


@pytest.mark.parametrize("kind", ["plain_sql", "handler"])
def test_failed_migration_leaves_schema_and_version_unchanged(conn, monkeypatch, kind):
    if kind == "plain_sql":
        migration = Migration(
            version=FAKE_VERSION,
            description="second statement fails",
            up="CREATE TABLE fake_added (x INTEGER); CREATE TABLE fake_added (x INTEGER);",
            down="",
        )
        manager_class = MigrationManager
    else:
        migration = Migration(version=FAKE_VERSION, description="handler fails", up="", down="")
        manager_class = _HandlerManager
    _install(monkeypatch, migration)
    manager = manager_class(conn)
    manager.conn.execute("CREATE TABLE keep_me (x INTEGER)")
    manager.conn.commit()
    tables_before = _tables(conn)
    versions_before = manager.get_applied_migrations()

    with pytest.raises(MigrationError) as excinfo:
        manager._apply_migration(migration)

    assert excinfo.value.version == FAKE_VERSION
    assert _tables(conn) == tables_before
    assert "fake_added" not in _tables(conn)
    assert manager.get_applied_migrations() == versions_before
    assert manager.get_current_version() < FAKE_VERSION
    # Another connection to the same file sees the same: nothing was committed.
    other = sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        assert "fake_added" not in _tables(other)
        assert (
            other.execute(
                "SELECT COUNT(*) FROM schema_version WHERE version = ?", (FAKE_VERSION,)
            ).fetchone()[0]
            == 0
        )
    finally:
        other.close()


def test_successful_multi_statement_migration_records_version(conn, monkeypatch):
    migration = Migration(
        version=FAKE_VERSION,
        description="two statements",
        up="""
        -- a comment; with a semicolon
        CREATE TABLE fake_a (x INTEGER);
        CREATE TABLE fake_b (y INTEGER);
        CREATE TRIGGER fake_trg AFTER INSERT ON fake_a
        BEGIN
            INSERT INTO fake_b (y) VALUES (NEW.x);
            INSERT INTO fake_b (y) VALUES (NEW.x + 1);
        END;
        """,
        down="",
    )
    _install(monkeypatch, migration)
    manager = MigrationManager(conn)
    manager._apply_migration(migration)

    assert {"fake_a", "fake_b"} <= _tables(conn)
    assert manager.get_current_version() == FAKE_VERSION
    conn.execute("INSERT INTO fake_a (x) VALUES (1)")
    assert conn.execute("SELECT COUNT(*) FROM fake_b").fetchone()[0] == 2


@pytest.mark.parametrize(
    ("caller_transaction", "fail_on_version_delete"),
    [
        pytest.param(False, False, id="down-statement"),
        pytest.param(True, False, id="down-statement-with-caller-transaction"),
        pytest.param(False, True, id="version-delete"),
    ],
)
def test_failed_rollback_leaves_schema_and_version_unchanged(
    conn, monkeypatch, caller_transaction, fail_on_version_delete
):
    down = "DROP TABLE fake_added;"
    if not fail_on_version_delete:
        down += " DROP TABLE missing_table;"
    migration = Migration(
        version=FAKE_VERSION,
        description="one rollback step fails",
        up="CREATE TABLE fake_added (x INTEGER);",
        down=down,
    )
    _install(monkeypatch, migration)
    manager = MigrationManager(conn)
    manager._apply_migration(migration)
    conn.execute("CREATE TABLE caller_data (value INTEGER)")
    if fail_on_version_delete:
        conn.execute("""
            CREATE TRIGGER reject_version_delete BEFORE DELETE ON schema_version
            BEGIN SELECT RAISE(ABORT, 'version delete rejected'); END;
            """)
    if caller_transaction:
        conn.execute("INSERT INTO caller_data VALUES (42)")
        assert conn.in_transaction

    with pytest.raises(MigrationError, match=f"Failed to rollback migration v{FAKE_VERSION}"):
        manager.rollback(FAKE_VERSION - 1)

    assert not conn.in_transaction
    with closing(sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()[2])) as other:
        assert "fake_added" in _tables(other)
        assert (
            other.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == FAKE_VERSION
        )
        assert other.execute("SELECT value FROM caller_data").fetchall() == (
            [(42,)] if caller_transaction else []
        )


@pytest.mark.skipif(
    not hasattr(sqlite3.Connection, "autocommit"), reason="autocommit modes require Python 3.12"
)
@pytest.mark.parametrize("autocommit", [True, False])
@pytest.mark.control(reason="successful rollbacks worked in both autocommit modes")
def test_rollback_commits_in_explicit_autocommit_modes(conn, monkeypatch, autocommit):
    migration = Migration(
        version=FAKE_VERSION,
        description="drop a table",
        up="CREATE TABLE fake_added (x INTEGER);",
        down="DROP TABLE fake_added;",
    )
    _install(monkeypatch, migration)
    MigrationManager(conn)._apply_migration(migration)
    path = conn.execute("PRAGMA database_list").fetchone()[2]

    with closing(sqlite3.connect(path, autocommit=autocommit)) as direct:  # py311-ok
        MigrationManager(direct).rollback(FAKE_VERSION - 1)
        assert direct.in_transaction is (not autocommit)
        with closing(sqlite3.connect(path)) as other:
            assert "fake_added" not in _tables(other)
            assert other.execute("SELECT version FROM schema_version").fetchall() == []


@pytest.mark.skipif(
    not hasattr(sqlite3.Connection, "autocommit"), reason="autocommit modes require Python 3.12"
)
@pytest.mark.parametrize("autocommit", [True, False])
def test_apply_migration_commits_and_rolls_back_in_explicit_autocommit_modes(
    tmp_path, monkeypatch, autocommit
):
    first = Migration(
        version=FAKE_VERSION,
        description="first table",
        up="CREATE TABLE fake_first (x INTEGER);",
        down="DROP TABLE fake_first;",
    )
    second = Migration(
        version=FAKE_VERSION + 1,
        description="second table",
        up="CREATE TABLE fake_second (y INTEGER);",
        down="DROP TABLE fake_second;",
    )
    failing = Migration(
        version=FAKE_VERSION + 2,
        description="fails mid-migration",
        up="CREATE TABLE fake_partial (z INTEGER); CREATE TABLE fake_partial (z INTEGER);",
        down="",
    )
    monkeypatch.setattr(migrations, "MIGRATIONS", [first, second])
    path = tmp_path / f"autocommit_{autocommit}.db"

    with closing(sqlite3.connect(path, autocommit=autocommit)) as direct:  # py311-ok
        manager = MigrationManager(direct)
        applied = manager.migrate(target_version=FAKE_VERSION + 1)
        assert [m.version for m in applied] == [FAKE_VERSION, FAKE_VERSION + 1]
        assert direct.in_transaction is (not autocommit)

        with closing(sqlite3.connect(path)) as other:
            assert {"fake_first", "fake_second"} <= _tables(other)
            versions = [
                row[0]
                for row in other.execute(
                    "SELECT version FROM schema_version ORDER BY version"
                ).fetchall()
            ]
            assert versions == [FAKE_VERSION, FAKE_VERSION + 1]

        with pytest.raises(MigrationError) as excinfo:
            manager._apply_migration(failing)
        assert excinfo.value.version == FAKE_VERSION + 2
        assert direct.in_transaction is (not autocommit)
        assert "fake_partial" not in _tables(direct)

        with closing(sqlite3.connect(path)) as other:
            assert "fake_partial" not in _tables(other)


def test_split_statements_keeps_trigger_bodies_and_drops_comment_only_tail():
    script = """
    CREATE TABLE t (x TEXT DEFAULT 'a;b');
    CREATE TRIGGER g AFTER INSERT ON t BEGIN UPDATE t SET x = 'y'; END;
    -- trailing comment
    """
    parts = _split_statements(script)
    assert len(parts) == 2
    assert parts[0].startswith("CREATE TABLE")
    assert parts[1].endswith("END;")
    assert _split_statements("  \n-- nothing here\n") == []


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        pytest.param(
            "-- a line comment;", [], marks=pytest.mark.control(reason="line comments already drop")
        ),
        ("/* a block comment; */", []),
        ("-- a line comment\n/* a block comment; */ -- another line comment", []),
        ("/*\n", []),
        ("SELECT 1 /*\n", ["SELECT 1 /*\n"]),
        pytest.param(
            "/* leading */ SELECT 1 /* trailing */",
            ["/* leading */ SELECT 1 /* trailing */"],
            marks=pytest.mark.control(reason="unterminated-by-semicolon SQL already survives"),
        ),
        pytest.param(
            "/* leading */ /*",
            ["/* leading */ /*"],
            marks=pytest.mark.control(reason="SQLite already rejects a bare trailing opener"),
        ),
    ],
)
def test_split_statements_handles_comment_only_tails(tail, expected):
    assert _split_statements(f"SELECT 0; {tail}") == ["SELECT 0;", *expected]


def test_split_statements_splits_several_statements_on_one_line():
    assert _split_statements("CREATE TABLE a(x); CREATE TABLE b(y);") == [
        "CREATE TABLE a(x);",
        "CREATE TABLE b(y);",
    ]


def test_split_statements_keeps_multi_semicolon_trigger_body_whole():
    trigger = (
        "CREATE TRIGGER g AFTER INSERT ON a BEGIN INSERT INTO b VALUES (1); DELETE FROM c; END;"
    )
    assert _split_statements(f"CREATE TABLE a(x); {trigger} CREATE TABLE d(z);") == [
        "CREATE TABLE a(x);",
        trigger,
        "CREATE TABLE d(z);",
    ]


def test_split_statements_ignores_semicolons_in_strings_and_comments():
    script = "INSERT INTO t VALUES ('a;b'); -- note; more\nSELECT 1; /* x; y */ SELECT 2;"
    parts = _split_statements(script)
    assert parts[0] == "INSERT INTO t VALUES ('a;b');"
    assert len(parts) == 3
    assert parts[1].endswith("SELECT 1;")
    assert parts[2].endswith("SELECT 2;")


def test_every_shipped_migration_reaches_head_on_a_file(tmp_path):
    connection = sqlite3.connect(str(tmp_path / "head.db"))
    try:
        manager = MigrationManager(connection)
        manager.migrate()
        assert manager.get_current_version() == migrations.CURRENT_VERSION
        assert not connection.in_transaction
    finally:
        connection.close()


@pytest.mark.control(reason="the shipped down scripts already reach version zero")
def test_every_shipped_down_migration_reaches_version_zero(conn):
    manager = MigrationManager(conn)
    manager.migrate()
    assert manager.get_current_version() == migrations.CURRENT_VERSION

    rolled_back = manager.rollback(0)
    assert rolled_back == list(reversed(migrations.MIGRATIONS))
    assert manager.get_applied_migrations() == []
    assert manager.get_current_version() == 0
    assert not conn.in_transaction
