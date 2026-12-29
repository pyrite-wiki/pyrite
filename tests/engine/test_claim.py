"""``entry.claim`` on both engines: judged on the file, and by nobody's name."""

from __future__ import annotations

import subprocess

import pytest

from pyrite.engine import Caller
from pyrite.engine import fes as fes_module
from pyrite.engine.fes import FesEngine
from pyrite.engine.native import NativeEngine
from pyrite.engine.wire import answer
from pyrite.exceptions import EngineUnsupportedError
from pyrite.services.kb_service import KBService
from pyrite.utils.yaml import dump_yaml
from tests.protocols import world

from .conftest import WRITE, write

OPERATOR = Caller.operator()


@pytest.fixture(params=["native", "fes"])
def either(request, kbs, tmp_path):
    if request.param == "native":
        made = NativeEngine.over(kbs, tmp_path / "scratch")
    else:
        try:
            fes_module._binary()
        except EngineUnsupportedError as exc:
            pytest.skip(str(exc))
        made = FesEngine.over(kbs, tmp_path / "scratch")
    yield made
    made.close()


def claim(engine, entry_id, holder="agent:b", caller=OPERATOR, **more):
    given = {"kb": "open", "id": entry_id, "holder": holder}
    params = {**given, "from_status": "open", "to_status": "claimed", **more}
    return answer(engine, {"op": "entry.claim", "params": params, "caller": caller.to_json()})


def person(name):
    return Caller(acting=f"user:{name}", grants={"open": WRITE})


def text(kbs, entry_id):
    return (kbs["open"] / f"{entry_id}.md").read_bytes()


@pytest.mark.parametrize("held_by", ["agent:a", "user:ann"])
@pytest.mark.parametrize("status", ["open", "claimed", None])
def test_what_someone_else_holds_is_a_conflict_whoever_asks(either, kbs, held_by, status):
    write(kbs["open"], "h1", "task", assignee=held_by, **({"status": status} if status else {}))
    before = text(kbs, "h1")
    for holder, caller in (("agent:b", OPERATOR), ("user:bob", person("bob"))):
        said = claim(either, "h1", holder, caller)
        assert (said.get("error_code"), text(kbs, "h1")) == ("CONFLICT", before), said


def test_a_second_claim_by_the_holder_changes_nothing(either, kbs):
    first = claim(either, "t1", "user:bob", person("bob"))
    assert first["ok"] and first["result"]["changed"], first
    before = text(kbs, "t1")
    again = claim(either, "t1", "user:bob", person("bob"))
    assert again["ok"] and again["result"]["changed"] is False, again
    assert again["result"]["entry"]["fields"]["assignee"] == "user:bob"
    assert text(kbs, "t1") == before


def test_nobody_claims_for_an_account(either, kbs):
    before = text(kbs, "t1")
    said = claim(either, "t1", "user:ann", person("bob"))
    assert (said.get("error_code"), text(kbs, "t1")) == ("FORBIDDEN", before)


@pytest.mark.parametrize("kind", ["org", "note"])
def test_the_status_is_the_files_for_a_type_that_declares_none(either, kbs, kind):
    """The index keeps no status of a ``note``: its row says none, which is open."""
    o = kbs["open"]
    for entry_id, status in (("p1", "done"), ("p2", "ready"), ("p3", "open")):
        write(o, entry_id, kind, status=status)
    write(o, "p4", kind)
    write(o, "p5", kind, assignee="agent:a")
    before = text(kbs, "p1"), text(kbs, "p5")
    for entry_id, given in (("p1", {}), ("p2", {}), ("p4", {"from_status": "ready"}), ("p5", {})):
        assert claim(either, entry_id, **given)["error_code"] == "CONFLICT", entry_id
    assert (text(kbs, "p1"), text(kbs, "p5")) == before
    for entry_id, given in (("p2", {"from_status": "ready"}), ("p3", {}), ("p4", {})):
        said = claim(either, entry_id, **given)
        assert said["ok"] and said["result"]["changed"], said
        fields = said["result"]["entry"]["fields"]
        assert (fields["status"], fields["assignee"]) == ("claimed", "agent:b")


def test_a_claim_is_made_on_the_text_it_was_decided_on(either, kbs):
    asked = {"op": "entry.get", "params": {"kb": "open", "id": "t1"}, "caller": OPERATOR.to_json()}
    read = answer(either, asked)["result"]["entry"]["content_hash"]
    before = text(kbs, "t1")
    said = claim(either, "t1", if_hash="0" * 64)
    assert (said["error_code"], text(kbs, "t1")) == ("CONFLICT", before)
    assert claim(either, "t1", if_hash=read)["result"]["changed"] is True
    # The claim made another text: the hash of the old one claims no more.
    assert claim(either, "t1", if_hash=read)["error_code"] == "CONFLICT"


def test_a_dry_run_says_what_a_claim_would_and_writes_nothing(either, kbs):
    write(kbs["open"], "h1", "task", status="open", assignee="agent:a")
    before = text(kbs, "t1"), text(kbs, "h1")
    assert claim(either, "h1", dry_run=True)["error_code"] == "CONFLICT"
    said = claim(either, "t1", dry_run=True)
    if either.name == "native":
        entry = said["result"]["entry"]
        assert said["result"]["changed"] is True
        assert (entry["fields"]["status"], entry["fields"]["assignee"]) == ("claimed", "agent:b")
    else:
        assert said["error_code"] == "ENGINE_UNSUPPORTED"
    assert (text(kbs, "t1"), text(kbs, "h1")) == before


def test_a_claim_the_schema_refuses_says_so(either, kbs):
    """It was CONFLICT, which an agent answers by asking for the next task."""
    write(kbs["open"], "d9", "deal", amount=1, stage="open")
    rule = {"field": "why", "when": {"type": "deal", "status": "claimed"}, "required": True}
    schema = {**world.SCHEMA, "name": "open", "validation": {"enforce": True, "rules": [rule]}}
    (kbs["open"] / "kb.yaml").write_text(dump_yaml(schema))
    before = text(kbs, "d9")
    said = claim(either, "d9")
    assert (said["error_code"], text(kbs, "d9")) == ("SCHEMA_VIOLATION", before), said


@pytest.mark.parametrize("in_git", [True, False])
def test_the_answer_says_whether_it_was_under_a_lock(kbs, tmp_path, in_git):
    if in_git:
        subprocess.run(["git", "init", "-q", str(kbs["open"])], check=True, timeout=30)
    engine = NativeEngine.over(kbs, tmp_path / "scratch")
    ops = [{"op": "set", "field": "title", "value": "New"}]
    asked = {"op": "entry.edit", "params": {"kb": "open", "id": "t1", "ops": ops}}
    edited = answer(engine, {**asked, "caller": OPERATOR.to_json()})
    assert edited["result"]["locked"] is in_git
    assert claim(engine, "t1")["result"]["locked"] is in_git
    engine.close()


def test_a_claim_that_loses_in_the_middle_is_a_conflict(kbs, tmp_path, monkeypatch):
    """Another writer takes the file between the row's swap and the write."""
    engine = NativeEngine.over(kbs, tmp_path / "scratch")
    swap = KBService._swap_claim_row

    def taken(self, *args, **more):
        write(kbs["open"], "t1", "task", status="open", assignee="agent:quick")
        return swap(self, *args, **more)

    monkeypatch.setattr(KBService, "_swap_claim_row", taken)
    said = claim(engine, "t1")
    assert said["error_code"] == "CONFLICT" and "agent:quick" in said["error"], said
    assert b"agent:quick" in text(kbs, "t1")
    engine.close()
