"""An entry's ledger follows it (ADR-0055 4.3, 3a.4): what a rename and a delete
do under ``.kb/meta/``, cut short anywhere."""

from __future__ import annotations

import fcntl
import json
import threading
import time
from types import SimpleNamespace

import pytest

from pyrite.engine import native
from pyrite.engine.contract import MAX_ID
from pyrite.exceptions import ValidationError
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
    writer.join(timeout=30)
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


# -- the engine's verbs -------------------------------------------------------


class Cut(BaseException):
    """The process dies here."""


@pytest.fixture
def root(operator, kbs):
    for note in ("one", "two"):
        operator.call("meta.append", kb="open", id="o1", record=said(note))
    return kbs["open"]


def opt_in(root):
    with (root / "kb.yaml").open("a") as f:
        f.write("\nmeta_format_version: 1\nmeta_fields: defaults\n")


def shown(operator, entry_id):
    return [r["note"] for r in operator.call("meta.read", kb="open", id=entry_id)["records"]]


def test_a_rename_takes_the_ledger_along(operator, root):
    before = ledger(root, "o1").read_bytes()
    operator.call("entry.rename", kb="open", id="o1", to="acme")
    assert shown(operator, "acme") == ["one", "two"]
    assert ledger(root, "acme").read_bytes() == before
    assert not ledger(root, "o1").exists()


def test_a_rename_cut_after_the_copy_is_done_again_and_doubles_nothing(
    operator, engine, root, monkeypatch
):
    rename = engine._svc.rename_entry

    def dies(*args, dry_run=False, **more):
        if not dry_run:
            raise Cut
        return rename(*args, dry_run=dry_run, **more)

    monkeypatch.setattr(engine._svc, "rename_entry", dies)
    with pytest.raises(Cut):
        operator.call("entry.rename", kb="open", id="o1", to="acme")
    assert shown(operator, "o1") == ["one", "two"]
    assert ledger(root, "acme").read_bytes() == ledger(root, "o1").read_bytes()
    monkeypatch.undo()
    operator.call("entry.rename", kb="open", id="o1", to="acme")
    assert shown(operator, "acme") == ["one", "two"]
    assert not ledger(root, "o1").exists()


def test_a_rename_cut_before_the_old_ledger_goes_leaves_both(operator, root, monkeypatch):
    def dies(*args, **more):
        raise Cut

    monkeypatch.setattr(native, "drop_ledger", dies)
    with pytest.raises(Cut):
        operator.call("entry.rename", kb="open", id="o1", to="acme")
    assert shown(operator, "acme") == ["one", "two"]
    assert ledger(root, "o1").read_bytes() == ledger(root, "acme").read_bytes()


def test_a_rename_says_when_the_old_ledger_would_not_go(operator, root, monkeypatch):
    def denied(*args, **more):
        raise PermissionError(13, "Permission denied", str(root))

    monkeypatch.setattr(native, "drop_ledger", denied)
    said = operator.call("entry.rename", kb="open", id="o1", to="acme")
    assert said["changed"] and shown(operator, "acme") == ["one", "two"]
    for told in (said["warnings"], said["native"]["warnings"]):
        assert "ledger of 'o1'" in str(told) and str(root) not in str(told)


def test_health_names_a_ledger_that_no_entry_has(operator, root):
    opt_in(root)
    operator.call("meta.append", kb="open", id="o2", record=said("three"))
    operator.call("entry.delete", kb="open", id="o2")  # closed: nothing to say
    ledger(root, "o1").rename(ledger(root, "gone"))
    health = operator.call("index.health", kb="open")
    assert health["ok"] and health["stale"] == ["open: ledger_without_entry: gone.jsonl"]


def test_a_rename_that_is_refused_copies_nothing(operator, root):
    for to in ("o2", "../x", "O1"):
        with pytest.raises(ValidationError):
            operator.call("entry.rename", kb="open", id="o1", to=to)
    assert [p.name for p in ledger(root, "o1").parent.iterdir()] == ["o1.jsonl"]
    assert shown(operator, "o1") == ["one", "two"]
    long = "x" * MAX_ID
    operator.call("entry.rename", kb="open", id="o1", to=long)
    assert shown(operator, long) == ["one", "two"]


def test_a_delete_closes_the_ledger_and_keeps_it(operator, root):
    before = ledger(root, "o1").read_bytes()
    operator.call("entry.delete", kb="open", id="o1")
    after = ledger(root, "o1").read_bytes()
    assert after.startswith(before)
    [end] = [json.loads(line) for line in after[len(before) :].splitlines()]
    assert (end["kind"], end["verdict"], end["target"]) == ("work_log", "deleted", "entry")
    assert operator.call("index.health", kb="open")["ok"]
    operator.call("entry.create", kb="open", type="org", id="o1", fields={"title": "Another"})
    assert shown(operator, "o1") == []
    operator.call("meta.append", kb="open", id="o1", record=said("of the new one"))
    assert shown(operator, "o1") == ["of the new one"]


def test_a_delete_makes_a_ledger_only_where_the_kb_keeps_meta(operator, kbs):
    """Decision 1: a KB that has not opted in gets no file it had not before."""
    root = kbs["open"]
    operator.call("entry.delete", kb="open", id="o1")
    assert not (root / ".kb" / "meta").exists()
    opt_in(root)
    operator.call("entry.delete", kb="open", id="o2")
    [end] = [json.loads(line) for line in ledger(root, "o2").read_text().splitlines()]
    assert end["verdict"] == "deleted"


def test_who_takes_the_id_of_a_file_removed_by_hand_inherits_nothing(operator, root):
    (root / "o1.md").unlink()
    operator.call("index.sync")
    new = {"type": "org", "id": "o1", "fields": {"title": "Another"}}
    before = ledger(root, "o1").read_bytes()
    operator.call("entry.create", kb="open", **new, dry_run=True)
    assert ledger(root, "o1").read_bytes() == before
    made = operator.call("entry.create", kb="open", **new)
    assert made["warnings"] == [] and shown(operator, "o1") == []
    end = json.loads(ledger(root, "o1").read_bytes()[len(before) :])
    assert (end["verdict"], end["note"]) == ("deleted", "entry absent when re-created")


def test_a_create_that_is_refused_closes_nothing(operator, root):
    before = ledger(root, "o1").read_bytes()
    with pytest.raises(ValidationError):
        operator.call("entry.create", kb="open", type="org", id="o1", fields={"title": "Taken"})
    assert ledger(root, "o1").read_bytes() == before


def test_a_renamed_entry_does_not_inherit_from_a_deleted_one(operator, root):
    operator.call("entry.delete", kb="open", id="o1")
    operator.call("meta.append", kb="open", id="o2", record=said("three"))
    operator.call("entry.rename", kb="open", id="o2", to="o1")
    assert shown(operator, "o1") == ["three"]
