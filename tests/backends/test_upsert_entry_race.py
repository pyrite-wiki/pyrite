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

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from pyrite.exceptions import StorageError
from pyrite.storage.database import PyriteDB
from pyrite.storage.models import Entry

_INSERT_INTO_ENTRY = re.compile(r"^\s*INSERT INTO entry\s*\(", re.IGNORECASE)
_UPDATE_ENTRY = re.compile(r"^\s*UPDATE entry\b", re.IGNORECASE)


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


@pytest.mark.control(reason="an ORM update already refreshed a loaded entry and kept attribution")
def test_an_update_refreshes_a_loaded_entry_without_losing_attribution(backend):
    backend.upsert_entry(dict(_row("old", []), created_by="", modified_by="editor"))
    loaded = backend._session.get(Entry, ("raced-entry", "test"))
    backend.upsert_entry(dict(_row("new", []), created_by="author"))

    assert (loaded.title, loaded.created_by, loaded.modified_by) == ("new", "author", "editor")


@pytest.mark.parametrize(
    "concurrent",
    [
        True,
        pytest.param(
            False, marks=pytest.mark.control(reason="a serial update already writes the whole row")
        ),
    ],
)
def test_last_update_writes_one_version_of_the_entry(backend, concurrent):
    """Indexing a body edit must not leave another version's title or summary (#2948)."""
    backend.upsert_entry(dict(_row("original", []), modified_by="editor"))
    engine = backend._session.get_bind()
    other, close_other = _other_writer(backend)
    competing = dict(
        _row("other", ["other"]),
        summary="other",
        content_hash="other-hash",
        created_by="first",
        modified_by="other",
    )
    mine = dict(
        _row("original", ["mine"]),
        body="new body",
        content_hash="mine-hash",
        created_by="second",
        modified_by="editor",
    )
    raced = []

    def write_other_version():
        other.upsert_entry(competing)
        # Both writers use upsert_entry. If both omit a column, the final
        # value alone can look right even though it never changed.
        between = other.get_entry("raced-entry", "test")
        assert between is not None
        assert other.get_entries_for_indexing("test")[0]["content_hash"] == "other-hash"
        assert (between["title"], between["summary"], between["modified_by"]) == (
            "other",
            "other",
            "other",
        )

    def update_it_first(conn, cursor, statement, parameters, context, executemany):
        if not raced and _UPDATE_ENTRY.match(statement):
            raced.append(statement)
            write_other_version()

    try:
        if concurrent:
            event.listen(engine, "before_cursor_execute", update_it_first)
        else:
            write_other_version()
        backend.upsert_entry(mine)
    finally:
        if concurrent:
            event.remove(engine, "before_cursor_execute", update_it_first)
        close_other()

    if concurrent:
        assert raced, "no UPDATE entry was issued"
    entry = backend.get_entry("raced-entry", "test")
    assert entry is not None
    assert (entry["title"], entry["body"], entry["summary"]) == ("original", "new body", None)
    assert (entry["created_by"], entry["modified_by"]) == ("first", "editor")
    assert entry["tags"] == ["mine"]
    assert backend.get_entries_for_indexing("test")[0]["content_hash"] == "mine-hash"


# ---------------------------------------------------------------------------
# A write is never dropped silently (#2946 round 1). Each way the row can be
# missing when the write is done either writes it after all or raises
# StorageError; none returns as if it had written.
# ---------------------------------------------------------------------------

_SELECT_FROM_ENTRY = re.compile(r"^\s*SELECT\b.*\bFROM entry\b", re.IGNORECASE | re.DOTALL)
_ENTRY_TAG = re.compile(r"\bentry_tag\b", re.IGNORECASE)
_DELETE_IT = "DELETE FROM entry WHERE id = 'raced-entry' AND kb_name = 'test'"


def _stored(engine) -> tuple[list[str], int]:
    """(titles of the raced entry's rows, its tag rows), as committed: read on
    a connection of its own."""
    with engine.connect() as conn:
        titles = [
            row[0] for row in conn.execute(text("SELECT title FROM entry WHERE id = 'raced-entry'"))
        ]
        tags = conn.execute(
            text("SELECT COUNT(*) FROM entry_tag WHERE entry_id = 'raced-entry'")
        ).scalar_one()
    return titles, tags


def _write_with_the_row_gone_at_each_reread(backend, times: int, tags: list[str]) -> dict:
    """Upsert the entry while, ``times`` times over, another writer inserts it
    just before this write's INSERT and it is deleted just before the re-read.

    On Postgres the delete is the other writer's own transaction. SQLite's
    INSERT holds the write lock from then on, so no other writer can delete
    there; the row is removed on this write's own connection, which gives the
    code under test the same answer: nothing inserted, and no row.
    """
    engine = backend._session.get_bind()
    other, close_other = _other_writer(backend)
    seen: dict = {"inserts": 0, "deleted": 0, "tag_statements": [], "busy": False}

    def interleave(conn, cursor, statement, parameters, context, executemany):
        if seen["busy"]:  # the other writer's statements, on a shared engine
            return
        seen["busy"] = True
        try:
            if _INSERT_INTO_ENTRY.match(statement):
                seen["inserts"] += 1
                if seen["inserts"] == 1:
                    other.upsert_entry(_row("written by the sync", []))
                elif seen["inserts"] <= times:
                    if engine.dialect.name == "sqlite":
                        conn.connection.driver_connection.execute(
                            "INSERT INTO entry (id, kb_name, entry_type, title)"
                            " VALUES ('raced-entry', 'test', 'note', 'written by the sync')"
                        )
                    else:
                        other.upsert_entry(_row("written by the sync", []))
            elif seen["deleted"] < min(times, seen["inserts"]) and _SELECT_FROM_ENTRY.match(
                statement
            ):
                seen["deleted"] += 1
                if engine.dialect.name == "sqlite":
                    conn.connection.driver_connection.execute(_DELETE_IT)
                else:
                    other._session.expunge_all()
                    assert other.delete_entry("raced-entry", "test")
            elif _ENTRY_TAG.search(statement):
                seen["tag_statements"].append(statement)
        finally:
            seen["busy"] = False

    event.listen(engine, "before_cursor_execute", interleave)
    try:
        backend.upsert_entry(_row("written by the create", tags))
    except Exception as exc:
        seen["error"] = exc
    finally:
        event.remove(engine, "before_cursor_execute", interleave)
        close_other()
    return seen


def test_a_row_deleted_before_the_reread_is_inserted_on_the_second_try(backend):
    engine = backend._session.get_bind()
    seen = _write_with_the_row_gone_at_each_reread(backend, times=1, tags=["from-create"])

    assert "error" not in seen, seen
    assert (seen["inserts"], seen["deleted"]) == (2, 1)
    assert _stored(engine) == (["written by the create"], 1)


# With no tags nothing else refuses the write, so it used to return as if it had
# written; with tags, `entry_tag`'s foreign key raised an IntegrityError.
@pytest.mark.parametrize("tags", [[], ["from-create"]], ids=["untagged", "tagged"])
def test_a_row_gone_at_every_reread_raises_and_writes_no_tags(backend, tags):
    engine = backend._session.get_bind()
    seen = _write_with_the_row_gone_at_each_reread(backend, times=2, tags=tags)

    assert (seen["inserts"], seen["deleted"]) == (2, 2)
    assert isinstance(seen.get("error"), StorageError), seen
    assert "raced-entry" in str(seen["error"])
    assert "pyrite index sync" in (seen["error"].suggestion or "")
    # `_sync_tags` never ran for a row that does not exist.
    assert seen["tag_statements"] == []
    assert _stored(engine)[1] == 0
    # The session is usable: the same write lands once nobody interferes.
    backend.upsert_entry(_row("written again", ["again"]))
    assert _stored(engine) == (["written again"], 1)


def test_a_row_deleted_before_the_update_raises_a_storage_error(backend):
    """The entry was there when this write read it, and another writer deleted
    it before the UPDATE, which then matches no row."""
    engine = backend._session.get_bind()
    backend.upsert_entry(_row("first", ["first"]))
    backend._session.expunge_all()
    other, close_other = _other_writer(backend)
    deleted = []

    def delete_it_first(conn, cursor, statement, parameters, context, executemany):
        if not deleted and re.match(r"\s*UPDATE entry\b", statement, re.IGNORECASE):
            deleted.append(statement)
            assert other.delete_entry("raced-entry", "test")

    event.listen(engine, "before_cursor_execute", delete_it_first)
    try:
        with pytest.raises(StorageError) as info:
            backend.upsert_entry(_row("second", ["second"]))
    finally:
        event.remove(engine, "before_cursor_execute", delete_it_first)
        close_other()

    assert deleted, "no UPDATE entry was issued"
    assert "raced-entry" in str(info.value)
    assert "pyrite index sync" in (info.value.suggestion or "")
    assert _stored(engine) == ([], 0)


@pytest.mark.control(reason="both snapshot conflicts already raise a storage error on Postgres")
@pytest.mark.parametrize("existing", [False, True], ids=["insert", "update"])
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
@pytest.mark.parametrize("backend", ["postgres"], indirect=True)
def test_a_snapshot_session_that_loses_the_race_raises_a_storage_error(backend, level, existing):
    """Postgres refuses a write to a row that changed after the snapshot (40001)."""
    if existing:
        backend.upsert_entry(_row("original", ["original"]))
    write = _UPDATE_ENTRY if existing else _INSERT_INTO_ENTRY
    engine = backend._session.get_bind()
    session = Session(bind=engine.execution_options(isolation_level=level))
    snapshot = type(backend)(session, engine)
    raced = []

    def index_it_first(conn, cursor, statement, parameters, context, executemany):
        if raced or not write.match(statement):
            return
        raced.append(statement)
        backend.upsert_entry(_row("written by the sync", ["from-sync"]))

    event.listen(engine, "before_cursor_execute", index_it_first)
    try:
        with pytest.raises(StorageError) as info:
            snapshot.upsert_entry(_row("written by the create", ["from-create"]))
    finally:
        event.remove(engine, "before_cursor_execute", index_it_first)
        session.close()

    assert raced
    assert isinstance(info.value.__cause__, OperationalError)
    assert info.value.__cause__.orig.pgcode == "40001"
    assert "raced-entry" in str(info.value)
    assert _stored(engine) == (["written by the sync"], 1)


@pytest.mark.control(
    reason="the database refuses it already: pins that DO NOTHING hides only the key"
)
@pytest.mark.parametrize("missing", ["id", "kb_name", "title", "entry_type"])
def test_a_row_the_schema_refuses_still_raises(backend, missing):
    """ON CONFLICT (id, kb_name) DO NOTHING swallows a taken key and nothing
    else: a NOT NULL violation is not a silent no-op."""
    engine = backend._session.get_bind()
    with pytest.raises(IntegrityError):
        backend.upsert_entry({**_row("incomplete", ["t"]), missing: None})
    assert _stored(engine) == ([], 0)
