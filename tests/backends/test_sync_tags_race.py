"""Two writers adding the same new tag at once both succeed (#2947).

`_sync_tags` read "no row" for the tag and then INSERTed it, so on Postgres
the second writer failed with `UniqueViolation` on `ix_tag_name` and lost its
whole entry write. SQLite cannot interleave here: the entry INSERT earlier in
the same transaction already holds the database write lock.

The interleaving is forced, not timed: just before A's first statement that
inserts into `tag`, a second writer on its own connection adds the same tag to
another entry and commits.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

_INSERT_INTO_TAG = re.compile(r"^\s*INSERT INTO tag\b", re.IGNORECASE)


def _row(entry_id: str) -> dict:
    return {
        "id": entry_id,
        "kb_name": "test",
        "entry_type": "note",
        "title": entry_id,
        "body": "Body.",
        "file_path": f"/tmp/test/{entry_id}.md",
        "tags": ["shared-new-tag"],
    }


@pytest.mark.parametrize("backend", ["postgres"], indirect=True)
def test_a_tag_added_by_another_writer_first_is_reused(backend):
    engine = backend._session.get_bind()
    session = Session(bind=engine)
    other = type(backend)(session, engine)
    raced = []

    def tag_it_first(conn, cursor, statement, parameters, context, executemany):
        # Only A's first insert into `tag`; the other writer shares this
        # engine, and its own insert must not re-enter.
        if raced or not _INSERT_INTO_TAG.match(statement):
            return
        raced.append(statement)
        other.upsert_entry(_row("written-first"))

    event.listen(engine, "before_cursor_execute", tag_it_first)
    try:
        backend.upsert_entry(_row("written-second"))
    finally:
        event.remove(engine, "before_cursor_execute", tag_it_first)
        session.close()

    assert raced, "the race was never forced: no INSERT INTO tag was issued"
    with engine.connect() as conn:
        tags = conn.execute(text("SELECT id FROM tag WHERE name = 'shared-new-tag'")).fetchall()
        tagged = conn.execute(
            text("SELECT entry_id FROM entry_tag WHERE tag_id = :id ORDER BY entry_id"),
            {"id": tags[0][0]},
        ).fetchall()
    assert len(tags) == 1
    assert [r[0] for r in tagged] == ["written-first", "written-second"]
