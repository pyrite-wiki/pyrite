"""The session: one table, one check, before either engine is asked."""

from __future__ import annotations

import json

import pytest

from pyrite.config import KBConfig
from pyrite.engine import OPERATIONS, Caller, Session
from pyrite.engine.native import NativeEngine
from pyrite.engine.wire import answer
from pyrite.exceptions import (
    ConflictError,
    EntryNotFoundError,
    Forbidden,
    InvalidParameterError,
    KBNotFoundError,
    PyriteError,
)
from pyrite.services.acting import may_read_kb
from pyrite.utils.kb_files import KBFiles
from tests._world import build_world
from tests.engine.conftest import READ, WRITE, write

#: One valid request per operation, for the walks below.
REQUESTS = {
    "kb.list": {},
    "kb.schema": {"kb": "open"},
    "entry.get": {"kb": "open", "id": "d1", "links": True},
    "entry.scan": {"kb": "open"},
    "entry.create": {"kb": "open", "type": "org", "id": "o9", "fields": {"title": "Nine"}},
    "entry.edit": {"kb": "open", "id": "d1", "ops": [{"op": "set", "field": "amount", "value": 2}]},
    "entry.rename": {"kb": "open", "id": "o2", "to": "o3"},
    "entry.claim": {
        "kb": "open", "id": "t1", "holder": "ann", "from_status": "open", "to_status": "claimed",
    },
    "entry.delete": {"kb": "open", "id": "d2"},
    "index.query": {"text": "falcon", "where": "quantifiable.value > 0"},
    "index.aggregate": {"agg": "sum(quantifiable.value) by quantifiable.unit"},
    "index.links": {"kb": "open", "id": "o1", "origin": "all"},
    "index.tags": {},
    "index.sync": {},
    "index.health": {},
    "meta.read": {"kb": "open", "id": "d1"},
    "meta.append": {
        "kb": "open", "id": "d1",
        "record": {
            "author": "ann", "kind": "work_log", "target": "entry", "note": "seen",
            "data": {"source_key": "status_change_log", "value": {"to": "done"}},
        },
    },
}  # fmt: skip


def test_every_operation_has_a_request_here():
    assert set(REQUESTS) == set(OPERATIONS)


@pytest.mark.parametrize("op", list(OPERATIONS))
def test_every_operation_answers_in_json_with_the_keys_it_declares(op, operator, engine):
    result = operator.call(op, REQUESTS[op])
    assert set(OPERATIONS[op].result) <= set(result)
    assert json.loads(json.dumps(result)) == result
    root = str(engine._config.get_kb("open").path)
    assert root not in json.dumps(result), "an absolute path crossed the line"


@pytest.mark.parametrize("op", [n for n, o in OPERATIONS.items() if o.kb == "one"])
def test_a_kb_out_of_reach_answers_like_one_that_is_not_there(op, engine):
    caller = Caller(grants={"open": WRITE})
    said = []
    for kb in ("secret", "nowhere"):
        params = {**REQUESTS[op], "kb": kb}
        out = answer(engine, {"op": op, "params": params, "caller": caller.to_json()})
        said.append(json.dumps(out).replace(kb, "KB"))
    assert said[0] == said[1]
    assert "KB_NOT_FOUND" in said[0]


@pytest.mark.parametrize("op", [n for n, o in OPERATIONS.items() if o.verb != "read"])
def test_a_reader_is_refused_and_no_byte_changes(op, peer, kbs):
    before = {p: p.read_bytes() for p in kbs["open"].rglob("*") if p.is_file()}
    with pytest.raises(Forbidden):
        peer.call(op, REQUESTS[op])
    assert before == {p: p.read_bytes() for p in kbs["open"].rglob("*") if p.is_file()}


def test_a_spanning_read_covers_what_the_caller_reads(peer, operator):
    ids = lambda s: {h["id"] for h in s.call("index.query", text="falcon")["hits"]}  # noqa: E731
    assert ids(operator) == {"d2", "o2", "s1"}
    assert ids(peer) == {"d2", "o2"}
    groups = peer.call("index.aggregate", agg="sum(quantifiable.value) by quantifiable.unit")
    assert {g["unit"]: g["value"] for g in groups["groups"]} == {"USD": "10.50", "EUR": "1.00"}
    assert [k["name"] for k in peer.call("kb.list")["kbs"]] == ["open"]
    with pytest.raises(KBNotFoundError):
        peer.call("index.query", kb=["open", "secret"])


def test_a_session_narrows_and_never_widens(peer, engine):
    writer = Session(engine, Caller(grants={"open": WRITE}))
    reader = writer.narrowed(verbs=["read"])
    with pytest.raises(Forbidden):
        reader.call("entry.delete", REQUESTS["entry.delete"])
    back = reader.narrowed(verbs=["read", "write"], kbs=["open", "secret"])
    with pytest.raises(Forbidden):
        back.call("entry.delete", REQUESTS["entry.delete"])
    with pytest.raises(KBNotFoundError):
        back.call("entry.get", kb="secret", id="s1")


@pytest.mark.parametrize(
    ("op", "params"),
    [
        ("entry.edit", {"kb": "open", "id": "d1", "ops": [], "ifHash": "x"}),
        ("entry.get", {"kb": "open"}),
        ("entry.get", {"id": "d1"}),
        ("index.query", {"limit": "5"}),
        ("index.query", {"limit": -1}),
        ("index.query", {"mode": "psychic"}),
        ("entry.destroy", {}),
    ],
)
def test_a_malformed_request_is_refused_before_the_engine_sees_it(op, params, operator):
    with pytest.raises(InvalidParameterError):
        operator.call(op, params)


def test_an_edit_changes_only_what_it_names(operator, kbs):
    before = (kbs["open"] / "d1.md").read_text()
    held = operator.call("entry.get", kb="open", id="d1")["entry"]["content_hash"]
    ops = [{"op": "set", "field": "amount", "value": 11}]
    dry = operator.call("entry.edit", kb="open", id="d1", ops=ops, dry_run=True)
    assert (kbs["open"] / "d1.md").read_text() == before
    done = operator.call("entry.edit", kb="open", id="d1", ops=ops, if_hash=held)
    after = (kbs["open"] / "d1.md").read_text()
    assert after == before.replace("amount: 10.5", "amount: 11") == dry["text"]
    assert done["entry"]["content_hash"] == dry["entry"]["content_hash"]
    with pytest.raises(ConflictError):
        operator.call("entry.edit", kb="open", id="d1", ops=ops, if_hash=held)
    again = operator.call("entry.edit", kb="open", id="d1", ops=ops)
    assert again["changed"] is False


def test_a_stale_hash_stops_a_delete(operator, kbs):
    with pytest.raises(ConflictError):
        operator.call("entry.delete", kb="open", id="d2", if_hash="not-the-hash")
    assert (kbs["open"] / "d2.md").exists()


def test_a_scan_pages_and_names_what_it_cannot_read(operator, kbs):
    (kbs["open"] / "broken.md").write_text("---\nid: [\n---\n")
    seen, bad, after = [], [], None
    while True:
        page = operator.call("entry.scan", kb="open", limit=2, after=after)
        seen += [e["id"] for e in page["entries"]]
        bad += page["unreadable"]
        after = page["next"]
        if after is None:
            break
    assert sorted(seen) == ["d1", "d2", "o1", "o2", "t1"]
    assert [b["path"] for b in bad] == ["broken.md"]


def test_a_missing_entry_is_one_error(operator):
    for op in ("entry.get", "index.links", "entry.delete", "meta.read"):
        with pytest.raises(EntryNotFoundError):
            operator.call(op, {**REQUESTS[op], "id": "nothing"})


def test_no_driver_error_crosses(operator, engine):
    engine._db.execute_sql("DROP TABLE entry_tag")
    with pytest.raises(PyriteError):
        operator.call("index.query", tags=["x"])


def test_a_check_beside_the_engines_own_reads_what_the_session_reads(peer, engine, monkeypatch):
    """A check in core or a plugin asks `may_read_kb`: here it answers as the session does."""
    seen = {}

    def listed(params, readable):
        seen.update({kb: may_read_kb(kb) for kb in engine.kb_names()})
        return {"kbs": []}

    monkeypatch.setattr(engine, "_kb_list", listed)
    peer.call("kb.list")
    assert seen["open"] is True
    assert [kb for kb, may in seen.items() if not may] == ["secret"], seen
    assert not may_read_kb("open"), "the grant outlived its request"


def test_a_fault_of_the_engines_own_is_one_failed_request():
    """Before, it ended the process, and every request after it went unanswered."""

    class Broken:
        def kb_names(self):
            return ["k"]

        def __getattr__(self, name):
            raise ZeroDivisionError("a fault of its own")

    said = answer(Broken(), {"op": "kb.list", "params": {}, "caller": {"grants": None}})
    assert (said["ok"], said["exit"], said["error_code"]) == (False, 1, "INTERNAL_ERROR"), said


def test_a_reference_out_of_reach_is_the_text_of_its_field(tmp_path, kbs):
    """One answer whether or not a KB has the name (ADR-0059)."""
    write(kbs["open"], "ref", "deal", buyer="secret:s1", seller="[[secret:s1]]")
    said = []
    for names in (["open", "secret"], ["open"]):
        config = [KBConfig(name=n, path=kbs[n]) for n in names]
        settings = {"auto_embed": False}
        made = build_world(tmp_path / str(len(names)), kbs=config, settings=settings, rest=False)
        peer = Session(NativeEngine(made.config, made.db), Caller(grants={"open": READ}))
        said.append(peer.call("index.links", kb="open", id="ref", origin="all")["out"])
        made.close()
    assert said[0] == said[1]
    assert not any(link["resolved"] for link in said[0])
    assert {(link["kb"], link["id"]) for link in said[0]} == {("open", "secret:s1")}


def _goes_as_it_is_read(monkeypatch, name: str) -> None:
    """Another program takes the file away between its row, or the list, and its bytes."""
    real = KBFiles.read_bytes

    def read_bytes(self, path, **within):
        if path.name == name:
            path.unlink(missing_ok=True)
        return real(self, path, **within)

    monkeypatch.setattr(KBFiles, "read_bytes", read_bytes)


def test_a_file_that_goes_during_a_scan_is_not_listed(operator, monkeypatch):
    _goes_as_it_is_read(monkeypatch, "d2.md")
    scanned = operator.call("entry.scan", kb="open")
    assert "d2" not in {entry["id"] for entry in scanned["entries"]}
    assert scanned["unreadable"] == []


def test_a_file_that_goes_during_a_get_is_not_found(operator, kbs, monkeypatch):
    row = {
        "id": "d2",
        "kb_name": "open",
        "content_hash": "",
        "file_path": str(kbs["open"] / "d2.md"),
    }
    monkeypatch.setattr(NativeEngine, "_get", lambda *_: row)
    _goes_as_it_is_read(monkeypatch, "d2.md")
    with pytest.raises(EntryNotFoundError):
        operator.call("entry.get", kb="open", id="d2")
