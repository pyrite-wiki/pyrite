"""SQLite must keep the old vector when sqlite-vec rejects its replacement."""

import sqlite3

import pytest

from tests.search_verdict_seed import QUERY_VECTOR, add_entry, make_db, vector_at


def test_failed_replacement_keeps_the_old_vector_after_the_next_commit(tmp_path):
    with make_db(tmp_path) as db:
        db.register_kb("t", "generic", str(tmp_path))
        add_entry(db, "a", cosine=1.0, axis=1)
        add_entry(db, "b")
        query = "SELECT rowid, embedding FROM vec_entry"
        (original,) = db._raw_conn.execute(query).fetchall()

        with pytest.raises(sqlite3.OperationalError, match="dimension"):
            db.backend.upsert_embedding("a", "t", QUERY_VECTOR[:-1])

        # A later commit on the shared connection used to commit the deletion of a.
        assert db.backend.upsert_embedding("b", "t", vector_at(0.0, 1))

    with make_db(tmp_path) as reopened:
        rows = reopened._raw_conn.execute(query).fetchall()
        assert len(rows) == 2
        assert original in rows


def test_failed_insert_releases_the_write_transaction(tmp_path):
    with make_db(tmp_path) as db:
        db.register_kb("t", "generic", str(tmp_path))
        add_entry(db, "a")
        with pytest.raises(sqlite3.OperationalError, match="dimension"):
            db.backend.upsert_embedding("a", "t", QUERY_VECTOR[:-1])
        assert not db._raw_conn.in_transaction


def test_failed_replacement_preserves_the_surrounding_transaction(tmp_path):
    with make_db(tmp_path) as db:
        db.register_kb("t", "generic", str(tmp_path))
        add_entry(db, "a", cosine=1.0, axis=1)
        conn = db._raw_conn
        conn.execute("CREATE TEMP TABLE pending (n INTEGER)")
        conn.execute("INSERT INTO pending VALUES (1)")

        with pytest.raises(sqlite3.OperationalError, match="dimension"):
            db.backend.upsert_embedding("a", "t", QUERY_VECTOR[:-1])

        assert conn.in_transaction
        assert conn.execute("SELECT n FROM pending").fetchone()[0] == 1
        assert db.backend.has_embeddings()
        conn.rollback()
        assert conn.execute("SELECT count(*) FROM pending").fetchone()[0] == 0
