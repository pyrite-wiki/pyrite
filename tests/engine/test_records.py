"""A record rebuilds the row a surface prints, and says what it could not carry."""

from __future__ import annotations

from pyrite.engine.records import to_record, to_row


def rows(engine) -> list[dict]:
    svc = engine._svc
    listed = svc.list_entries(limit=100)
    read = [svc._read_entry(r["id"], r["kb_name"]) for r in listed]
    return [*listed, *read]


def test_no_row_loses_anything(engine):
    for row in rows(engine):
        root = str(engine._config.get_kb(row["kb_name"]).path)
        assert to_row(to_record(row, root=root), root=root) == row


#: What a surface's row says that no engine-neutral record can: when the index
#: saw the file, whose account wrote it, and which values Pyrite made up.
NATIVE_ONLY = {"indexed_at", "created_at", "updated_at", "created_by", "modified_by", "derived"}


def test_what_only_the_native_engine_can_say_is_this_and_nothing_more(engine):
    for row in rows(engine):
        extra = to_record(row).get("native", {})
        # A task's model prints "" where every other type prints null.
        blanks = {k for k, v in extra.items() if v == ""}
        # A listing prints the rank Pyrite read (`7`), a read the file's word (`high`).
        ranked = {"priority"} if row["entry_type"] == "task" else set()
        assert set(extra) - blanks - ranked <= NATIVE_ONLY


def test_a_record_carries_no_absolute_path(engine):
    for row in rows(engine):
        root = str(engine._config.get_kb(row["kb_name"]).path)
        assert not to_record(row, root=root)["path"].startswith("/")


def test_a_types_own_fields_are_fields_wherever_a_row_spells_them():
    """A read spells `author_id` beside `status`; a listing keeps it in the bag."""
    row = {
        "id": "a",
        "kb_name": "k",
        "entry_type": "writeup",
        "title": "A",
        "metadata": {"mood": "calm"},
        "author_id": "ann",
        "writeup_type": "essay",
        "derived": {"writeup_type": "essay"},
    }
    record = to_record(row)
    assert record["fields"] == {"mood": "calm", "author_id": "ann"}
    assert to_row(record) == row
