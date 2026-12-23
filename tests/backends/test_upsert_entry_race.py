"""An index write of a new entry survives another process indexing it first (#2729).

Two research workers write one KB at once (the conductor dispatches them in
parallel). Worker A writes its entry's file and then indexes it; worker B's
`pyrite index sync -k <kb>` can find that new file and index it in between.
`_upsert_entry_main` read "no row" and then INSERTed, so A's write failed with
`IntegrityError: UNIQUE constraint failed: entry.id, entry.kb_name`, reported
as NO_OUTCOME, and A's ticket stayed in_progress: the `assert 5 == 6` flake in
`tests/test_research_loop_smoke.py`.

The interleaving is forced, not timed: just before A's first statement that
inserts into `entry`, a second writer on its own connection indexes the same
entry and commits. A's write must then land as an update, not raise.
"""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from pyrite.storage.database import PyriteDB

_INSERT_INTO_ENTRY = re.compile(r"^\s*INSERT INTO entry\s*\(", re.IGNORECASE)


def _row(title: str, tags: list[str]) -> dict:
    return {
        "id": "raced-entry",
        "kb_name": "test",
        "entry_type": "note",
        "title": title,
        "body": f"Body written by {title}.",
        "file_path": "/tmp/test/raced-entry.md",
        "tags": tags,
    }


def _other_writer(backend):
    """A second writer on its own connection to the same database: another
    process, as far as the database can tell. Returns (backend, close)."""
    engine = backend._session.get_bind()
    if engine.dialect.name == "sqlite":
        db = PyriteDB(Path(engine.url.database))
        return db.backend, db.close
    from pyrite.storage.backends.postgres_backend import PostgresBackend

    session = Session(bind=engine)
    return PostgresBackend(session, engine), session.close


def test_a_new_entry_indexed_by_another_writer_first_is_updated_not_refused(backend):
    engine = backend._session.get_bind()
    other, close_other = _other_writer(backend)
    raced = []

    def index_it_first(conn, cursor, statement, parameters, context, executemany):
        # Only A's first insert into `entry`; on Postgres the other writer
        # shares this engine, and its own insert must not re-enter.
        if raced or not _INSERT_INTO_ENTRY.match(statement):
            return
        raced.append(statement)
        other.upsert_entry(_row("written by the sync", ["from-sync"]))

    event.listen(engine, "before_cursor_execute", index_it_first)
    try:
        backend.upsert_entry(_row("written by the create", ["from-create"]))
    finally:
        event.remove(engine, "before_cursor_execute", index_it_first)
        close_other()

    assert raced, "the race was never forced: no INSERT INTO entry was issued"
    rows = backend._session.execute(
        text("SELECT title, body FROM entry WHERE id = 'raced-entry' AND kb_name = 'test'")
    ).fetchall()
    # One row, holding the last write: both writers read the same file, so
    # either is the file's content; the one that wrote last is what stays.
    assert [tuple(r) for r in rows] == [
        ("written by the create", "Body written by written by the create.")
    ]
    entry = backend.get_entry("raced-entry", "test")
    assert entry is not None
    assert sorted(entry.get("tags") or []) == ["from-create"]
