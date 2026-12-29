"""An entry's ledger follows it (ADR-0055 4.3, 3a.4): what a rename and a delete
do under ``.kb/meta/``, cut short anywhere."""

from __future__ import annotations

import fcntl
import threading
import time
from types import SimpleNamespace

import pytest

from pyrite.schema.meta_ledger import after_boundary, parse_ledger
from pyrite.storage.meta_append import (
    MetaWriteRefusedError,
    append_records,
    copy_ledger,
    deleted_record,
    drop_ledger,
)

SCHEMA = SimpleNamespace(meta_format_version=None)


def said(note):
    return {"author": "ann", "kind": "comment", "target": "entry", "note": note}


def record(root, entry_id, *notes):
    append_records(root, SCHEMA, entry_id, [said(note) for note in notes])


def ledger(root, entry_id):
    return root / ".kb" / "meta" / f"{entry_id}.jsonl"


def notes(root, entry_id):
    """What a reader of the entry is shown."""
    records, skipped = parse_ledger(ledger(root, entry_id).read_text())
    return [r["note"] for r in after_boundary(records)], len(skipped)


# -- the two steps ------------------------------------------------------------


def test_a_copy_is_the_bytes_and_a_second_one_adds_nothing(tmp_path):
    record(tmp_path, "old", "one", "two")
    before = ledger(tmp_path, "old").read_bytes()
    copy_ledger(tmp_path, "old", "new")
    assert ledger(tmp_path, "new").read_bytes() == before
    record(tmp_path, "old", "three")
    copy_ledger(tmp_path, "old", "new")
    assert ledger(tmp_path, "new").read_bytes() == ledger(tmp_path, "old").read_bytes()


def test_a_copy_that_was_cut_in_a_line_is_made_whole(tmp_path):
    record(tmp_path, "old", "one", "two")
    whole = ledger(tmp_path, "old").read_bytes()
    ledger(tmp_path, "new").write_bytes(whole[:-9])
    copy_ledger(tmp_path, "old", "new")
    assert notes(tmp_path, "new") == (["one", "two"], 1)


@pytest.mark.parametrize("closed", [True, False])
def test_a_copy_goes_after_what_an_entry_that_is_gone_left(tmp_path, closed):
    """The ADR settles this for a create; a rename does the same."""
    record(tmp_path, "new", "of another entry")
    if closed:
        append_records(tmp_path, SCHEMA, "new", [deleted_record("ann", "gone")])
    before = ledger(tmp_path, "new").read_bytes()
    record(tmp_path, "old", "one")
    for _ in range(2):
        copy_ledger(tmp_path, "old", "new")
        after = ledger(tmp_path, "new").read_bytes()
        assert after.startswith(before)
        assert notes(tmp_path, "new") == (["one"], 0)
        assert len(after.splitlines()) == 3


def test_an_entry_with_no_ledger_inherits_none(tmp_path):
    record(tmp_path, "new", "of another entry")
    copy_ledger(tmp_path, "old", "new")
    assert notes(tmp_path, "new") == ([], 0)


def test_what_was_added_since_the_copy_goes_along(tmp_path):
    record(tmp_path, "old", "one")
    copy_ledger(tmp_path, "old", "new")
    record(tmp_path, "old", "late")
    record(tmp_path, "new", "of the new id")
    drop_ledger(tmp_path, "old", copied_to="new")
    assert not ledger(tmp_path, "old").exists()
    assert notes(tmp_path, "new") == (["one", "of the new id", "late"], 0)
    drop_ledger(tmp_path, "old", copied_to="new")  # there is none


def test_an_append_that_waits_while_the_ledger_goes_is_refused_not_lost(tmp_path):
    record(tmp_path, "old", "one")
    refused = []

    def late():
        try:
            record(tmp_path, "old", "too late")
        except MetaWriteRefusedError as exc:
            refused.append(exc)

    with ledger(tmp_path, "old").open() as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        writer = threading.Thread(target=late)
        writer.start()
        time.sleep(0.3)
        ledger(tmp_path, "old").unlink()
    writer.join()
    assert len(refused) == 1 and not ledger(tmp_path, "old").exists()


def test_a_ledger_that_is_a_link_is_not_moved(tmp_path):
    record(tmp_path, "other", "one")
    outside = tmp_path / "outside.jsonl"
    ledger(tmp_path, "other").rename(outside)
    ledger(tmp_path, "old").symlink_to(outside)
    with pytest.raises(MetaWriteRefusedError):
        copy_ledger(tmp_path, "old", "new")
    with pytest.raises(MetaWriteRefusedError):
        drop_ledger(tmp_path, "old", copied_to="new")
    assert outside.exists() and not ledger(tmp_path, "new").exists()


@pytest.mark.parametrize("new", ["old", "OLD"])
def test_two_ids_of_one_ledger_name_are_refused(tmp_path, new):
    """On a disk that folds case the two are one file, and the last step deletes it."""
    record(tmp_path, "old", "one")
    with pytest.raises(MetaWriteRefusedError):
        copy_ledger(tmp_path, "old", new)
    assert notes(tmp_path, "old") == (["one"], 0)
