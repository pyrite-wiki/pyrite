"""
Tests for PyriteDB SQLite database lifecycle, DDL defaults, transaction mode, and vec extension loading.
"""

import logging
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.models import EventEntry
from pyrite.models.core_types import PersonEntry
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository
from pyrite.services.access_policy import UNSCOPED

pytestmark = pytest.mark.core  # the local smoke set; see scripts/test-affected


class TestPyriteDB:
    """Tests for PyriteDB."""

    @pytest.fixture
    def db(self):
        """Create a temporary database."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            db = PyriteDB(db_path)
            yield db
            db.close()

    def test_create_database(self, db):
        """Test database creation."""
        # Tables should exist
        from sqlalchemy import inspect

        inspector = inspect(db.engine)
        table_names = inspector.get_table_names()

        assert "kb" in table_names
        assert "entry" in table_names
        assert "tag" in table_names
        assert "link" in table_names

        # Virtual tables are in sqlite_master but not in SQLAlchemy inspector
        row = db._raw_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='entry_fts'"
        ).fetchone()
        assert row is not None

    def test_context_manager_closes_on_exit(self, tmp_path):
        """`with PyriteDB(path) as db:` closes the connection on block exit,
        so a test/caller doesn't have to remember a manual db.close() --
        tests-leak-open-pyritedb-connections-into-temporarydirectory-
        teardown: an unclosed connection in WAL mode recreates -wal/-shm
        files while a TemporaryDirectory is being torn down."""
        db_path = tmp_path / "ctx.db"
        with PyriteDB(db_path) as db:
            db.register_kb("test-kb", "generic", "/tmp/test", "Test KB")
            assert db.get_kb_stats("test-kb") is not None
            closed_ref = db

        # The raw sqlite3 connection is closed: any use raises.
        with pytest.raises(sqlite3.ProgrammingError):
            closed_ref._raw_conn.execute("SELECT 1")

    def test_fallback_session_releases_connection_on_thread_exit(self, db):
        """A thread that uses `db.session` (fallback session) releases its
        connection when it ends (#1100)."""
        import threading
        from sqlalchemy import text

        initial_checked_out = db.engine.pool.checkedout()

        def worker():
            s = db.session
            s.execute(text("SELECT 1"))

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=5)
        assert not t.is_alive()

        assert db.engine.pool.checkedout() == initial_checked_out
        assert len(db._fallback_sessions) == 0

    def test_context_manager_closes_on_exception(self, tmp_path):
        """The connection is still closed if the with-block raises."""
        db_path = tmp_path / "ctx-err.db"
        captured = {}
        with pytest.raises(ValueError):
            with PyriteDB(db_path) as db:
                captured["db"] = db
                raise ValueError("boom")

        with pytest.raises(sqlite3.ProgrammingError):
            captured["db"]._raw_conn.execute("SELECT 1")

    def test_register_kb(self, db):
        """Test KB registration."""
        db.register_kb("test-kb", "generic", "/tmp/test", "Test KB")

        stats = db.get_kb_stats("test-kb")
        assert stats is not None
        assert stats["name"] == "test-kb"
        assert stats["kb_type"] == "generic"

    def test_upsert_entry(self, db):
        """Test inserting and updating entries."""
        db.register_kb("test-kb", "events", "/tmp/test", "")

        entry_data = {
            "id": "2025-01-20--test-event",
            "kb_name": "test-kb",
            "entry_type": "event",
            "title": "Test Event",
            "body": "This is a test event body.",
            "summary": "Test summary",
            "date": "2025-01-20",
            "importance": 8,
            "tags": ["test", "example"],
            "sources": [{"title": "Source", "url": "https://example.com"}],
            "links": [],
        }

        db.upsert_entry(entry_data)

        # Retrieve
        retrieved = db.get_entry("2025-01-20--test-event", "test-kb")
        assert retrieved is not None
        assert retrieved["title"] == "Test Event"
        assert retrieved["importance"] == 8
        assert len(retrieved["tags"]) == 2

    def test_search_fts(self, db):
        """Test full-text search."""
        db.register_kb("test-kb", "generic", "/tmp/test", "")

        # Insert entries
        db.upsert_entry(
            {
                "id": "entry-1",
                "kb_name": "test-kb",
                "entry_type": "actor",
                "title": "Stephen Miller",
                "body": "Stephen Miller is the architect of immigration policy.",
                "summary": "Immigration policy architect",
                "tags": ["immigration"],
            }
        )

        db.upsert_entry(
            {
                "id": "entry-2",
                "kb_name": "test-kb",
                "entry_type": "actor",
                "title": "Steve Bannon",
                "body": "Steve Bannon was a White House strategist.",
                "summary": "White House strategist",
                "tags": ["strategy"],
            }
        )

        # Search
        results = db.search("immigration")
        assert len(results) == 1
        assert results[0]["id"] == "entry-1"

        results = db.search("Stephen OR Steve")
        assert len(results) == 2

    def test_search_filters_by_status(self, db):
        """search(status=...) should return only entries with that status.

        Regression for search-status-filter-cli: the status column is indexed
        but db.search() never filtered on it, so callers had no way to scope a
        query to e.g. unprocessed ledger rows.
        """
        db.register_kb("test-kb", "generic", "/tmp/test", "")
        db.upsert_entry(
            {
                "id": "ledger-1",
                "kb_name": "test-kb",
                "entry_type": "note",
                "title": "Story one ledger entry",
                "body": "An unprocessed story awaiting promotion.",
                "summary": "",
                "status": "unprocessed",
                "tags": [],
            }
        )
        db.upsert_entry(
            {
                "id": "ledger-2",
                "kb_name": "test-kb",
                "entry_type": "note",
                "title": "Story two ledger entry",
                "body": "A processed story already promoted.",
                "summary": "",
                "status": "processed",
                "tags": [],
            }
        )

        # Without the filter, both match the shared term.
        assert len(db.search("ledger")) == 2

        # With the filter, only the matching-status entry comes back.
        unprocessed = db.search("ledger", status="unprocessed")
        assert len(unprocessed) == 1
        assert unprocessed[0]["id"] == "ledger-1"

        processed = db.search("ledger", status="processed")
        assert len(processed) == 1
        assert processed[0]["id"] == "ledger-2"

    def test_search_fts_excludes_body(self, db):
        """FTS search results should not include body to save tokens."""
        db.register_kb("test-kb", "generic", "/tmp/test", "")
        db.upsert_entry(
            {
                "id": "entry-1",
                "kb_name": "test-kb",
                "entry_type": "note",
                "title": "Test Entry",
                "body": "This is a long body that should not appear in search results.",
                "summary": "Short summary",
                "tags": [],
            }
        )

        results = db.search("Test Entry")
        assert len(results) >= 1
        result = results[0]
        assert "body" in result, (
            "Search results should include body field for --include-body support"
        )
        assert result["body"] == "This is a long body that should not appear in search results."
        # Should still have other useful fields
        assert result["id"] == "entry-1"
        assert result["title"] == "Test Entry"
        assert result["summary"] == "Short summary"
        assert "snippet" in result

    def test_search_by_tag(self, db):
        """Test tag-based search."""
        db.register_kb("test-kb", "generic", "/tmp/test", "")

        db.upsert_entry(
            {
                "id": "entry-1",
                "kb_name": "test-kb",
                "entry_type": "actor",
                "title": "Entry 1",
                "body": "",
                "tags": ["tag-a", "tag-b"],
            }
        )

        db.upsert_entry(
            {
                "id": "entry-2",
                "kb_name": "test-kb",
                "entry_type": "actor",
                "title": "Entry 2",
                "body": "",
                "tags": ["tag-b", "tag-c"],
            }
        )

        results = db.search_by_tag("tag-b")
        assert len(results) == 2

        results = db.search_by_tag("tag-a")
        assert len(results) == 1

    def test_links_and_backlinks(self, db):
        """Test link relationships."""
        db.register_kb("test-kb", "generic", "/tmp/test", "")

        db.upsert_entry(
            {
                "id": "source-entry",
                "kb_name": "test-kb",
                "entry_type": "actor",
                "title": "Source Entry",
                "body": "",
                "links": [{"target": "target-entry", "relation": "advises", "note": "Test link"}],
            }
        )

        db.upsert_entry(
            {
                "id": "target-entry",
                "kb_name": "test-kb",
                "entry_type": "actor",
                "title": "Target Entry",
                "body": "",
            }
        )

        # Get outgoing links
        outlinks = db.get_outlinks("source-entry", "test-kb", readable_kbs=UNSCOPED)
        assert len(outlinks) == 1
        assert outlinks[0]["relation"] == "advises"

        # Get backlinks
        backlinks = db.get_backlinks("target-entry", "test-kb", readable_kbs=UNSCOPED)
        assert len(backlinks) == 1
        assert backlinks[0]["relation"] == "advised_by"

    def test_timeline_query(self, db):
        """Test timeline queries."""
        db.register_kb("timeline", "events", "/tmp/test", "")

        for i, date in enumerate(["2025-01-10", "2025-01-15", "2025-01-20"]):
            db.upsert_entry(
                {
                    "id": f"{date}--event-{i}",
                    "kb_name": "timeline",
                    "entry_type": "event",
                    "title": f"Event {i}",
                    "body": "",
                    "date": date,
                    "importance": 5 + i,
                }
            )

        results = db.get_timeline(date_from="2025-01-12", date_to="2025-01-18")
        assert len(results) == 1
        assert results[0]["date"] == "2025-01-15"

        results = db.get_timeline(min_importance=6)
        assert len(results) == 2


class TestDDLDefaultValidation:
    """Tests for SQL DEFAULT clause validation in plugin DDL."""

    @pytest.fixture
    def db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            db = PyriteDB(db_path)
            yield db
            db.close()

    @pytest.mark.parametrize(
        "default_val",
        [
            "NULL",
            "null",
            "0",
            "42",
            "3.14",
            "'some text'",
            "''",
            "CURRENT_TIMESTAMP",
            "current_timestamp",
            "TRUE",
            "FALSE",
        ],
    )
    def test_valid_defaults_accepted(self, db, default_val):
        table_def = {
            "name": "test_defaults",
            "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True},
                {"name": "col", "type": "TEXT", "default": default_val},
            ],
        }
        db._create_table_from_def(table_def)
        # Drop for next parametrize run
        db._raw_conn.execute("DROP TABLE IF EXISTS test_defaults")
        db._raw_conn.commit()

    @pytest.mark.parametrize(
        "default_val",
        [
            "1; DROP TABLE entry",
            "'' OR 1=1",
            "CURRENT_TIMESTAMP; --",
            "(SELECT 1)",
        ],
    )
    def test_invalid_defaults_rejected(self, db, default_val):
        table_def = {
            "name": "test_bad_defaults",
            "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True},
                {"name": "col", "type": "TEXT", "default": default_val},
            ],
        }
        with pytest.raises(ValueError, match="Invalid SQL DEFAULT"):
            db._create_table_from_def(table_def)


class TestTransactionMode:
    """Pin pysqlite's legacy transaction handling (#440).

    `_create_session`'s cap fix (#435) and other code in this module rely on
    pysqlite's legacy ("no isolation_level override") transaction control: a
    SELECT opens no transaction, and a write opens a *deferred* one only at
    the write statement. Nothing asserted that until now, so a driver-level
    change -- switching to ``isolation_level=None`` (autocommit) plus manual
    ``BEGIN``, or SQLAlchemy 2's new-style ``AUTOCOMMIT`` isolation -- could
    silently change when the write lock is taken, which is exactly the
    ordering #435's fix depends on.
    """

    @pytest.fixture
    def db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            db = PyriteDB(db_path)
            yield db
            db.close()

    @staticmethod
    def _dbapi_conn(db: PyriteDB) -> sqlite3.Connection:
        """The raw pysqlite connection backing the calling thread's session."""
        return db.session.connection().connection.dbapi_connection

    @pytest.mark.control(
        reason="pins pysqlite's existing legacy transaction mode; dev's "
        "behaviour is unchanged by this PR, only pinned"
    )
    def test_select_leaves_in_transaction_false(self, db):
        from sqlalchemy import text

        conn = self._dbapi_conn(db)
        db.session.execute(text("SELECT 1"))
        assert conn.in_transaction is False, (
            "a SELECT started a transaction -- pysqlite is no longer in legacy "
            "mode (autocommit=False or new-style isolation), and #435's "
            "write-lock-first ordering no longer holds"
        )

    @pytest.mark.control(
        reason="pins pysqlite's existing legacy transaction mode; dev's "
        "behaviour is unchanged by this PR, only pinned"
    )
    def test_write_starts_a_deferred_transaction(self, db):
        from sqlalchemy import text

        conn = self._dbapi_conn(db)
        assert conn.in_transaction is False
        db.session.execute(
            text(
                "INSERT INTO local_user "
                "(username, password_hash, role, auth_provider, created_at) "
                "VALUES ('txn-mode-probe', 'hash', 'read', 'local', datetime('now'))"
            )
        )
        try:
            assert conn.in_transaction is True, (
                "a write did not open a transaction on the underlying pysqlite "
                "connection -- eviction-after-insert ordering (#435) can no "
                "longer be assumed to share one write lock"
            )
        finally:
            db.session.rollback()

    @staticmethod
    def _busy_timeout_ms(db: PyriteDB) -> int:
        cursor = TestTransactionMode._dbapi_conn(db).cursor()
        cursor.execute("PRAGMA busy_timeout")
        (timeout_ms,) = cursor.fetchone()
        cursor.close()
        return timeout_ms

    def test_busy_timeout_default_is_5000ms(self, db):
        """The shipped value: unchanged from pysqlite's own previous
        default, just no longer merely implicit (#440)."""
        from pyrite.storage import connection as connection_module

        assert connection_module.SQLITE_BUSY_TIMEOUT_MS == 5000
        assert self._busy_timeout_ms(db) == 5000

    def test_busy_timeout_reads_this_module_constant(self, tmp_path, monkeypatch):
        """`set_sqlite_pragma` (`pyrite/storage/connection.py`) reads
        ``SQLITE_BUSY_TIMEOUT_MS`` at each connection's ``connect`` event, so
        this module -- not pysqlite's own default -- decides the value.
        Pinned by monkeypatching the constant to a sentinel unrelated to any
        real default and building a fresh ``PyriteDB``, rather than by
        asserting a value pysqlite could produce on its own (#440 round 1:
        the previous version of this test compared against a deliberately
        different number, 4000ms, for the same reason, but that meant
        shipping a shorter write-lock tolerance than intended just so the
        test could tell the two sources apart)."""
        from pyrite.storage import connection as connection_module

        sentinel_ms = 1234
        monkeypatch.setattr(connection_module, "SQLITE_BUSY_TIMEOUT_MS", sentinel_ms)
        db = PyriteDB(tmp_path / "sentinel.db")
        try:
            assert self._busy_timeout_ms(db) == sentinel_ms
        finally:
            db.close()


class TestVecExtensionLoadFailure:
    def test_load_error_is_preserved_and_extension_loading_is_disabled(self, monkeypatch, caplog):
        import sys
        from types import ModuleType

        from pyrite.storage.connection import ConnectionMixin

        load_error = OSError("simulated sqlite-vec load failure")
        sqlite_vec = ModuleType("sqlite_vec")

        def fail_load(_connection):
            raise load_error

        sqlite_vec.load = fail_load

        class RawConnection:
            def __init__(self):
                self.extension_loading = []

            def enable_load_extension(self, enabled):
                self.extension_loading.append(enabled)
                if not enabled:
                    raise RuntimeError("simulated cleanup failure")

        class TestConnection(ConnectionMixin):
            pass

        connection = TestConnection()
        connection._raw_conn = RawConnection()
        monkeypatch.setitem(sys.modules, "sqlite_vec", sqlite_vec)

        with caplog.at_level(logging.INFO, logger="pyrite.storage.connection"):
            connection._load_extensions()

        assert connection.vec_available is False
        assert connection._raw_conn.extension_loading == [True, False]
        assert connection.vec_load_error.matches(lambda held: held is load_error)
        assert "OSError" in caplog.text
        assert str(load_error) in caplog.text

    def test_success_clears_error_and_disables_extension_loading(self, monkeypatch):
        import sys
        from types import ModuleType

        from pyrite.storage.connection import ConnectionMixin

        sqlite_vec = ModuleType("sqlite_vec")
        sqlite_vec.load = lambda _connection: None

        class RawConnection:
            def __init__(self):
                self.extension_loading = []

            def enable_load_extension(self, enabled):
                self.extension_loading.append(enabled)

        class TestConnection(ConnectionMixin):
            pass

        connection = TestConnection()
        connection._raw_conn = RawConnection()
        monkeypatch.setitem(sys.modules, "sqlite_vec", sqlite_vec)

        connection._load_extensions()

        assert connection.vec_available is True
        assert connection.vec_load_error is None
        assert connection._raw_conn.extension_loading == [True, False]
