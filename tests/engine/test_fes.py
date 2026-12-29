"""The second engine, held against the native one.

Both get the same bytes and the same requests, and the answers are compared:
the entries, the counts, the error codes, and the files after a write. Where
they differ, the difference is written down here (``DIFFERS``) or fes2 refuses.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pyrite.engine import OPERATIONS, Caller
from pyrite.engine import fes as fes_module
from pyrite.engine.fes import SUPPORTS, FesEngine
from pyrite.engine.native import NativeEngine
from pyrite.engine.wire import answer
from pyrite.exceptions import EngineUnsupportedError
from pyrite.utils.yaml import dump_yaml
from tests.protocols import world

from .conftest import READ, WRITE, write
from .test_session import REQUESTS

try:
    fes_module._binary()
except EngineUnsupportedError as exc:
    pytestmark = pytest.mark.skip(reason=str(exc))

OPERATOR = Caller.operator()
PEER = Caller(acting="user:peer", grants={"open": WRITE})
UNSUPPORTED = "ENGINE_UNSUPPORTED"


def bound(kbs, *without: str) -> None:
    """Have each kb.yaml name its types' protocols: fes2 binds none it does not name,
    and opens no KB whose ``slots:`` hold one that is missing or that it has not."""
    for name, root in kbs.items():
        schema = {**copy.deepcopy(world.SCHEMA), "name": name}
        for spec in schema["types"].values():
            for protocol in without or ("statusable",):
                spec["slots"].pop(protocol, None)
            spec["protocols"] = list(spec["slots"])
        (root / "kb.yaml").write_text(dump_yaml(schema))


@pytest.fixture
def fes(kbs, tmp_path):
    made = FesEngine.over(kbs, tmp_path / "scratch")
    yield made
    made.close()


@pytest.fixture
def pair(kbs, tmp_path):
    """``pair()`` opens native and fes over two copies of the KBs as they now are."""
    opened = []

    def open_both():
        copies = {}
        for engine in ("native", "fes"):
            copies[engine] = {n: tmp_path / engine / n for n in kbs}
            for name, root in kbs.items():
                shutil.copytree(root, copies[engine][name])
            (tmp_path / engine / "scratch").mkdir()
        opened.append(NativeEngine.over(copies["native"], tmp_path / "native" / "scratch"))
        opened.append(FesEngine.over(copies["fes"], tmp_path / "fes" / "scratch"))
        return *opened, copies["native"], copies["fes"]

    yield open_both
    for engine in opened:
        engine.close()


def ask(engine, op, params, caller=OPERATOR):
    return answer(engine, {"op": op, "params": params, "caller": caller.to_json()})


def seen(got):
    """What two engines must agree on in an answer."""
    if not got["ok"]:
        return got["error_code"]
    result = got["result"]
    if "hits" in result:
        return {f"{h['kb']}:{h['id']}" for h in result["hits"]}, result["more"]
    if "groups" in result:
        return [
            (g["key"], g.get("unit"), g.get("kind"), g["count"], g["value"])
            for g in result["groups"]
        ]
    if "out" in result:
        keys = ("kb", "id", "type", "title", "relation", "origin", "resolved")
        return {
            end: sorted([str(e[k]) for k in keys] for e in result[end]) for end in ("out", "in")
        }
    if "entries" in result:
        return [e["path"] for e in result["entries"]], result["next"]
    if "entry" in result:
        return {k: result["entry"][k] for k in ("kb", "id", "type", "title", "path", "body")}
    if "tags" in result:
        return sorted((t["name"], t["count"]) for t in result["tags"])
    if "record" in result:
        own = ("id", "ts", "resolved")
        return {k: v for k, v in result["record"].items() if k not in own}
    return {k: result[k] for k in ("id", "changed", "records") if k in result}


def compared(native, fes, requests, caller):
    """``(differences, how many fes2 refused)``. fes2 may refuse what native answers."""
    different, refused = [], 0
    for op, params in requests:
        mine, theirs = (ask(engine, op, params, caller) for engine in (native, fes))
        if theirs.get("error_code") == UNSUPPORTED:
            refused += 1
        elif seen(mine) != seen(theirs):
            different.append((op, params, seen(mine), seen(theirs)))
    return different, refused


# -- the contract -------------------------------------------------------------

#: The requests of ``test_session`` that ask for what fes2 has not.
WITHIN = {**REQUESTS, "index.links": {"kb": "open", "id": "o1"}}


@pytest.mark.parametrize("op", sorted(SUPPORTS))
def test_a_supported_operation_answers_with_the_keys_of_the_contract(op, kbs, tmp_path):
    bound(kbs)
    fes = FesEngine.over(kbs, tmp_path / "scratch")
    try:
        got = ask(fes, op, WITHIN[op])
    finally:
        fes.close()
    assert got["ok"], got
    assert set(OPERATIONS[op].result) <= set(got["result"])
    assert str(tmp_path) not in json.dumps(got), "an absolute path crossed the line"


def test_what_is_not_offered_is_an_operation_of_the_contract(fes):
    assert set(SUPPORTS) < set(OPERATIONS)
    missing = set(OPERATIONS) - set(SUPPORTS)
    assert missing == {"entry.rename"}
    for op in missing:
        assert ask(fes, op, REQUESTS[op])["error_code"] == UNSUPPORTED


# -- the same answers ---------------------------------------------------------

WHERES = """
type = org | type != org | type in (org, zz) | kb = open | id != d1 | title = "Title d1"
flag = true | code = 012 | code = 12 | nofield = x | a.b = 1 | aka = One | aka = one
tags = x | tags != x | tags in (x, y) | tags > x | status = open | status in (open, x)
amount = 10.50 | amount > 1 | amount in (1, 900) | amount >= 1 and tags = x | buyer = o1
signed > 2024-01 | signed = 2024-06 | importance = 8 | importance > 5 | lifecycle = archived
quantifiable.value > 5 | quantifiable.value >= 10 and quantifiable.unit = USD
quantifiable.unit = usd | quantifiable.unit != USD | quantifiable.unit in (USD, EUR)
quantifiable.unit = Hours | quantifiable.kind = amount | quantifiable.kind = purpose
quantifiable.kind = fee | quantifiable.foo = 1 | quantifiable.value > x
temporal.overlaps(2024-06) | temporal.overlaps(2024-05, 2024-06) | temporal.overlaps(2024, 2023)
temporal.overlaps(2024-06-05, 2024-06-10) | temporal.overlaps(2024-06-05, 2024-06-11)
temporal.before(2024) | temporal.before(2024-07) | temporal.after(2024-05) | temporal.after(2024-06)
temporal.during(2024-06) | temporal.during(2024) | temporal.start > 2024-06-01
temporal.start = 2024-06 | temporal.end <= 2024-06-21 | temporal.end > 2020
connective.links_to(o1, relation=buyer) | connective.links_to(open:o1, relation=buyer)
connective.links_to(secret:s2, relation=buyer) | connective.links_to(o1, relation=nonsense)
connective.linked_from(d1, relation=buyer) | connective.linked_from(d7, relation=buyer)
connective.reachable(d1, relation=buyer) | connective.reachable(d7, relation=buyer)
connective.links_to(o1, hops=2) | connective.reachable(d1, relation=buyer, hops=0) | nope(
"""
AGGS = """
count(*) | count(*) by type | count(*) by status | count(*) by nofield | count(*) by tags
count(*) by kb | count(*) by aka | sum(quantifiable.value) | sum(amount) | sum(nope
sum(quantifiable.value) by quantifiable.unit | avg(quantifiable.value)
min(quantifiable.value) by quantifiable.kind | max(quantifiable.value) | count(quantifiable.value)
"""


def split(text):
    return [part.strip() for line in text.strip().splitlines() for part in line.split("|")]


READS = [
    *(("index.query", {"where": w}) for w in split(WHERES)),
    *(("index.aggregate", {"agg": a}) for a in split(AGGS)),
    *(
        ("index.query", {"text": t})
        for t in ("", "falcon", "falcon missing", "falcon OR text", '"falcon', "text NOT falcon")
    ),
    *(("index.query", {"text": t}) for t in ("falcon zzz", '"See o1"', "zzz", "the falcon")),
    ("index.query", {"text": "text", "tags": ["x", "y"]}),
    ("index.query", {"text": "text", "types": ["deal", "org"]}),
    ("index.query", {"text": "text", "exclude_types": ["org"]}),
    ("index.query", {"text": "falcon see", "where": "type = org"}),
    ("index.query", {"types": ["nope"]}),
    ("index.query", {"limit": 0}),
    ("index.query", {"limit": 2, "offset": 100}),
    ("index.query", {"sort": "title", "order": "asc", "limit": 2, "offset": 1}),
    ("index.query", {"kb": "open"}),
    ("index.query", {"kb": "secret"}),
    ("index.query", {"kb": "nowhere"}),
    ("index.aggregate", {"agg": "count(*) by type", "text": "falcon"}),
    ("index.aggregate", {"agg": "sum(quantifiable.value)", "tags": ["x"]}),
    ("index.aggregate", {"agg": "sum(quantifiable.value)", "where": "quantifiable.value > 5"}),
    *(
        (op, {"kb": "open", "id": i})
        for op in ("entry.get", "index.links", "meta.read")
        for i in ("d1", "d7", "o1", "o2", "n1", "zz", "secret:s1", "D1", "plain", "broken")
    ),
    ("entry.scan", {"kb": "open"}),
    ("entry.scan", {"kb": "open", "limit": 2}),
    ("entry.scan", {"kb": "open", "limit": 2, "after": "broken.md"}),
    ("entry.scan", {"kb": "open", "after": "o1.md"}),
    ("index.tags", {}),
    ("index.tags", {"kb": "secret"}),
]


def more_entries(kbs) -> None:
    """Entries for every way the two are known to read a file differently."""
    o, s = kbs["open"], kbs["secret"]
    write(o, "d3", "deal", amount=5)  # an amount with no unit
    write(o, "d5", "deal", amount=70, currency="jpy", purpose="fee",
          signed="2024-06-10", ends="2024-06-20")  # fmt: skip
    write(o, "d6", "deal", amount=12.5, currency="hours", signed="2023", buyer="o2")
    write(o, "d7", "deal", buyer="secret:s2")
    write(o, "o4", "org", parent="o2")
    write(o, "n1", "org", "See [[o1]] twice [[o1]], [[secret:s1]], [[missing]], [[n1]], [m](o2.md).",
          flag=True, code="012", links=[{"target": "o2", "relation": "cites"}])  # fmt: skip
    write(s, "s2", "deal", buyer="open:o2")
    (o / "sub").mkdir()
    write(o / "sub", "z1", "org")
    (o / "broken.md").write_text("---\nid: [\n---\nx\n")
    (o / "plain.md").write_text("a file with no frontmatter\n")


@pytest.mark.parametrize("caller", [OPERATOR, PEER], ids=["operator", "peer"])
def test_fes_reads_as_native_or_refuses(caller, pair, kbs):
    more_entries(kbs)
    bound(kbs)
    native, fes, _, _ = pair()
    different, refused = compared(native, fes, READS, caller)
    assert different == []
    assert refused <= 6, "it answers fewer of these than it did"


def test_files_that_are_no_entries_are_named_alike(pair, kbs):
    (kbs["open"] / "broken.md").write_text("---\nid: [\n---\nx\n")
    (kbs["open"] / "plain.md").write_text("# Plain\n")
    native, fes, _, _ = pair()
    for op, params in (("entry.scan", {"kb": "open"}), ("index.health", {})):
        mine, theirs = (ask(engine, op, params)["result"] for engine in (native, fes))
        assert mine["unreadable"] == theirs["unreadable"]
        assert len(theirs["unreadable"]) == 2


def test_every_edge_is_native_s_where_no_type_is_a_relationship(pair, kbs):
    more_entries(kbs)
    bound(kbs, "connective", "statusable")
    native, fes, _, _ = pair()
    asked = [
        ("index.links", {"kb": "open", "id": i, "origin": "all"})
        for i in ("d1", "d7", "o1", "o2", "n1")
    ]
    for caller in (OPERATOR, PEER):
        assert compared(native, fes, asked, caller) == ([], 0)


def test_without_a_protocols_list_fes_refuses_each_protocol_query(pair, kbs):
    """``slots:`` alone bind nothing in fes2: an empty answer would look like one."""
    native, fes, _, _ = pair()
    asked = [r for r in READS if any("quantifiable.v" in str(v) for v in r[1].values())]
    asked = [r for r in asked if ask(native, *r)["ok"]]
    assert len(asked) > 5
    for request in asked:
        got = ask(fes, *request)
        assert got["error_code"] == UNSUPPORTED, request
        assert "under `protocols:`" in got["error"]


#: Where fes2 answers and the answer is another one. ``SUPPORTS`` says each.
DIFFERS = {
    "a type's name is not text": ("index.query", {"text": "org"}, {"o1", "o2"}, set()),
    "a tag is text": ("index.query", {"text": "x"}, set(), {"d2", "o1"}),
    "a listing takes two types": ("index.query", {"types": ["deal", "org"]}, UNSUPPORTED,
                                  {"d1", "d2", "o1", "o2", "s1"}),
}  # fmt: skip


@pytest.mark.parametrize("case", DIFFERS)
def test_a_known_difference_is_still_one(case, pair):
    native, fes, _, _ = pair()
    op, params, *expected = DIFFERS[case]
    for engine, wanted in zip((native, fes), expected, strict=True):
        got = ask(engine, op, params)
        ids = {h["id"] for h in got["result"]["hits"]} if got["ok"] else got["error_code"]
        assert ids == wanted


# -- the same writes ----------------------------------------------------------


def edit(entry_id, *ops, **more):
    return "entry.edit", {"kb": "open", "id": entry_id, "ops": list(ops), **more}


def op(kind, field=None, value=None):
    given = {"op": kind, "field": field, "value": value}
    return {k: v for k, v in given.items() if v is not None}


def create(entry_id, kind="org", body="", **fields):
    spec = {"kb": "open", "type": kind, "id": entry_id, "fields": fields, "body": body}
    return "entry.create", spec


def claim(entry_id, holder, **more):
    return "entry.claim", {"kb": "open", "id": entry_id, "holder": holder, **more}


#: Requests after which both leave the same bytes, or refuse with the same code.
SAME_BYTES = [
    edit("e1", op("set", "title", "New")),
    edit("e1", op("set", "title", "New")),
    edit("e1", op("set", "ein", "13"), op("append", "tags", "zebra")),
    edit("e1", op("remove", "tags", "x")),
    edit("e1", op("remove", "tags", "absent")),
    edit("e1", op("unset", "ein")),
    edit("e1", op("unset", "nope")),
    edit("e1", op("set", "flag", True)),
    edit("e1", op("body", value="Changed.\n\nMore.")),
    edit("e1", op("body", value="Changed.\n\nMore.\n")),
    edit("crlf", op("body", value="A\nB")),
    edit("crlf", op("set", "title", "Plain")),
    edit("d1", op("set", "amount", 12.5), op("set", "buyer", "o2")),
    edit("d1", op("set", "currency", "EUR"), op("set", "stage", "nope")),
    edit("e1", op("unset", "title")),
    edit("e1", op("set", "id", "zz")),
    edit("e1", op("set", "links", [])),
    edit("e1", op("append", "title", "x")),
    edit("e1", op("twist")),
    edit("e1", op("set", "importance", 99)),
    edit("e1", op("set", "lifecycle", "gone")),
    edit("zz", op("set", "title", "T")),
    edit("secret:s1", op("set", "title", "T")),
    edit("t1", op("set", "title", "T")),
    create("d1", title="Taken"),
    create("c3", "zz", title="No such type"),
    create("c4"),
    create("../x", title="Elsewhere"),
    create("c5", "deal", title="C", stage="nope"),
    create("c6", title="C", assignee="user:bob"),
    create("c7", title="C", importance=99),
    claim("zz", "bob"),
    claim("held", "bob"),
    claim("done", "bob"),
    claim("o5", "bob"),
    claim("t1", "ann"),
    claim("t1", "bob"),
    ("entry.delete", {"kb": "open", "id": "zz"}),
    ("entry.delete", {"kb": "open", "id": "o1", "if_hash": "nope"}),
    ("entry.delete", {"kb": "open", "id": "o1"}),
    ("entry.delete", {"kb": "open", "id": "o1"}),
    ("index.links", {"kb": "open", "id": "d2"}),
    ("index.tags", {}),
    ("entry.scan", {"kb": "open"}),
    *(
        ("meta.append", {"kb": "open", "id": i, "record": record})
        for i, record in (
            ("d1", {"author": "a", "kind": "comment", "target": "entry", "note": "n"}),
            ("d1", {"author": "a", "kind": "nope", "target": "entry", "note": "n"}),
            ("d1", {"kind": "comment", "target": "entry", "note": "n"}),
            ("d1", {"author": "a", "kind": "comment", "target": "entry"}),
            ("zz", {"author": "a", "kind": "comment", "target": "entry", "note": "n"}),
        )
    ),
]


def held(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*.md")}


def test_fes_writes_the_bytes_native_writes(pair, kbs):
    o = kbs["open"]
    (o / "e1.md").write_text(
        '---\nid: e1\ntype: org\ntitle: One # c\ntags:\n- x\nein: "12"\n---\n\nBody.\n\nTwo.\n\n'
    )
    (o / "crlf.md").write_bytes(b"---\r\nid: crlf\r\ntype: org\r\ntitle: C\r\n---\r\n\r\nBody.\r\n")
    write(o, "held", "task", status="open", assignee="user:ann")
    write(o, "done", "task", status="done")
    write(o, "o5", "org", status="open")
    native, fes, ours, theirs = pair()
    for request in SAME_BYTES:
        mine, other = (ask(engine, *request) for engine in (native, fes))
        assert seen(mine) == seen(other), (request, other)
        assert held(ours["open"]) == held(theirs["open"]), request


def test_a_new_entry_reads_back_as_native_reads_its_own(pair):
    native, fes, _, theirs = pair()
    for request in (
        create("c1", title="Cee"),
        create("c2", title="Cee", body="Hello [[o1]].\n\nworld"),
        create("c6", "deal", title="C", amount=3, buyer="o1", tags=["a"], body="# C\n\nz"),
        create(None, title="No Id Here"),
    ):
        mine, other = (ask(engine, *request) for engine in (native, fes))
        assert seen(mine) == seen(other)
    # The bytes differ: native also writes each field's default.
    text = (theirs["open"] / "c2.md").read_text()
    assert text == "---\nid: c2\ntitle: Cee\ntype: org\n---\nHello [[o1]].\n\nworld\n"


RULED = {
    "name": "open",
    "types": {
        "item": {
            "subdirectory": "items/{phase}/",
            "fields": {
                "phase": {"type": "text", "default": "One"},
                "size": {"type": "number", "min": 1, "max": 5},
                "stage": {"type": "select", "options": ["raw", "hub"], "default": "raw"},
                "due": {"type": "datetime"},
                "why": {"type": "text"},
            },
        },
        "note": {},
        "root": {"subdirectory": ""},
        "bare": {"subdirectory": "in/{colour}"},
        "named": {"file_pattern": "{title}.md"},
    },
    "validation": {
        "enforce": True,
        "rules": [
            {"field": "why", "when": {"type": "item", "stage": "hub"}, "required": True},
            {"field": "why", "when": {"type": "note", "status": "taken"}, "required": True},
            {"field": "many", "when": {"type": "note"}, "min_items": 1, "severity": "warning"},
            {"field": "score", "range": [1, 3]},
            {"field": "colour", "enum": ["red", "blue"]},
        ],
    },
}


def test_a_write_keeps_the_rules_and_the_folders_of_kb_yaml(pair, kbs):
    (kbs["open"] / "kb.yaml").write_text(dump_yaml(RULED))
    write(kbs["open"], "old", "root", score=9)
    native, fes, _, _ = pair()

    def new(kind, title="T", **fields):
        spec = {"kb": "open", "type": kind, "fields": {"title": title, **fields}}
        return "entry.create", spec

    def edit(entry_id, **fields):
        ops = [{"op": "set", "field": k, "value": v} for k, v in fields.items()]
        return "entry.edit", {"kb": "open", "id": entry_id, "ops": ops}

    asked = {
        "a default meets no rule": new("item", "Ünïcode Ça"),
        "a rule with `when`": new("item", stage="hub"),
        "a rule with `when` that is met": new("item", "Hub", stage="hub", why="so"),
        "no Latin letter": new("root", "日本"),
        "a long title": new("root", "word " * 40),
        "a taken title": new("item", "Hub"),
        "a folder of its own": new("item", "Two", phase="Phase Two"),
        "a core type's folder, and a warning": new("note"),
        "a number past the most": new("item", size=6),
        "no time": new("item", due="soon"),
        "a range": new("root", score=9),
        "a list of values": new("root", colour="green"),
        "an edit against `when`": edit("two", stage="hub"),
        "an edit that meets it": edit("two", stage="hub", why="so"),
        "then against it": edit("two", why=""),
        "an edit past the most": edit("two", size=9),
        "a fault that was there": edit("old", why="so"),
        "a fault made worse": edit("old", score=10),
        "no title": edit("two", title=""),
    }
    codes = {}
    for name, (op, params) in asked.items():
        mine, theirs = ask(native, op, params), ask(fes, op, params)
        assert seen(mine) == seen(theirs), (name, theirs)
        codes[name] = theirs.get("error_code")
        if theirs["ok"]:
            rules = [[w["rule"] for w in got["result"]["warnings"]] for got in (mine, theirs)]
            assert rules[0] == rules[1], name
    assert codes["a rule with `when`"] == codes["an edit past the most"] == "SCHEMA_VIOLATION"
    assert "leave the file" in ask(fes, *edit("two", phase="Three"))["error"]
    spec = {"kb": "open", "id": "t", "holder": "agent:x"}
    claim = ask(fes, "entry.claim", {**spec, "from_status": "open", "to_status": "taken"})
    assert claim["error_code"] == "SCHEMA_VIOLATION"
    taken = ask(fes, *new("item", "Hub", stage="raw"))
    assert "'hub'" in taken["error"]


def test_a_new_entry_that_cannot_have_its_place_is_refused(fes, kbs):
    root = kbs["open"]
    (root / "kb.yaml").write_text(dump_yaml(RULED))
    (root / "items/one").mkdir(parents=True)
    (root / "items/one/t.md").write_text("---\nid: other\ntype: item\ntitle: O\n---\nb\n")
    before = held(root)
    for kind, words in (
        ("item", "one name for the file"),
        ("bare", "which the entry has not"),
        ("named", "file_pattern"),
    ):
        got = ask(fes, "entry.create", {"kb": "open", "type": kind, "fields": {"title": "T"}})
        assert (got["error_code"], words in got["error"]) == (UNSUPPORTED, True), got
        assert held(root) == before


def test_a_guarded_edit_is_refused_on_another_file(fes, kbs):
    path = kbs["open"] / "d1.md"
    first = ask(fes, "entry.get", {"kb": "open", "id": "d1"})["result"]["entry"]["content_hash"]
    path.write_text(path.read_text().replace("10.5", "11"))
    by_hand = path.read_bytes()
    for params in ({"if_hash": first}, {"if_hash": first, "dry_run": True}):
        got = ask(fes, *edit("d1", op("set", "amount", 12), **params))
        assert got["error_code"] == "CONFLICT"
    assert path.read_bytes() == by_hand
    now = ask(fes, "entry.get", {"kb": "open", "id": "d1"})["result"]["entry"]
    assert now["fields"]["amount"] == 11
    assert ask(fes, *edit("d1", op("set", "amount", 12), if_hash=now["content_hash"]))["ok"]


# -- what it cannot say, it refuses -------------------------------------------

REFUSED = {
    "a rename": ("entry.rename", REQUESTS["entry.rename"], "does not offer"),
    "semantic": ("index.query", {"text": "falcon", "mode": "semantic"}, "semantic"),
    "a prefix": ("index.query", {"text": "fal*"}, "plain words"),
    "a sort": ("index.query", {"sort": "importance"}, "does not sort"),
    "absent": ("index.query", {"where": "stage != open"}, "no `stage`"),
    "a default": ("index.query", {"where": "importance = 5"}, "as 5"),
    "status": ("index.query", {"where": "statusable.open"}, "`statusable`"),
    "an alias": ("index.query", {"where": "identifiable.resolves(One)"}, "`identifiable`"),
    "any relation": ("index.query", {"where": "connective.reachable(o1)"}, "no relation"),
    "edges": ("index.links", {"kb": "open", "id": "o1", "origin": "all"}, "connective edges"),
    "two groups": ("index.aggregate", {"agg": "count(*) by type, kb"}, "one field"),
    "a nested key": (*edit("d1", op("set", "a.b", 1)), "one key"),
    "a dry edit": (*edit("d1", op("set", "amount", 1), dry_run=True), "dry run"),
    "a second item": (*edit("d2", op("append", "tags", "x")), "second"),
    "a task's status": (*edit("t1", op("set", "status", "done")), "rules of `task`"),
    "a warning": (*edit("d1", op("set", "amount", "abc")), "refuses what Pyrite writes"),
    "a judgement": (
        "meta.append",
        {"kb": "open", "id": "d1", "record": {"author": "a", "kind": "review", "target": "entry",
                                              "note": "n", "verdict": "pass"}},
        "value_hash",
    ),
}  # fmt: skip


def test_what_fes_cannot_say_it_refuses_and_no_byte_changes(fes, kbs):
    before = held(kbs["open"])
    for case, (name, params, words) in REFUSED.items():
        got = ask(fes, name, params)
        assert got.get("error_code") == UNSUPPORTED, (case, got)
        assert words in got["error"], (case, got["error"])
        assert not got["retryable"]
    assert held(kbs["open"]) == before


@pytest.mark.parametrize(
    ("entry", "words"),
    [
        ({"amount": 90071992547409.94, "currency": "USD"}, "exactly"),
        ({"amount": 1.005, "currency": "USD"}, "it counts the amount 1.005 USD"),
        ({"amount": 5, "currency": "USD", "purpose": "balance"}, "do not add up"),
        ({"amount": 5, "currency": "purse", "purpose": "a"}, None),
    ],
)
def test_one_amount_fes_holds_otherwise_refuses_the_sum(entry, words, pair, kbs):
    write(kbs["open"], "odd", "deal", **entry)
    bound(kbs)
    native, fes, _, _ = pair()
    for fn in ("sum", "avg", "min", "max"):
        params = {"agg": f"{fn}(quantifiable.value) by quantifiable.unit"}
        got = ask(fes, "index.aggregate", params)
        if words:
            assert got["error_code"] == UNSUPPORTED and words in got["error"]
        else:
            assert seen(got) == seen(ask(native, "index.aggregate", params))


@pytest.mark.parametrize("dates", [{"ends": "2023"}, {"signed": "2024-05", "ends": "2024-02"}])
def test_a_span_fes_reads_otherwise_refuses_the_question(dates, fes, kbs):
    write(kbs["open"], "odd", "deal", **dates)
    bound(kbs)
    got = ask(fes, "index.query", {"where": "temporal.overlaps(2024)"})
    assert got["error_code"] == UNSUPPORTED and "otherwise" in got["error"]


def test_an_archived_entry_is_no_hit_unless_it_is_asked_for(pair, kbs, monkeypatch):
    write(kbs["open"], "gone", "org", "Falcon alone.", lifecycle="archived", tags=["z"])
    native, fes, _, _ = pair()
    asked = [
        ("index.query", {}),
        ("index.query", {"where": "type = org"}),
        ("index.query", {"text": "falcon"}),
        ("index.query", {"text": "falcon alone"}),
        ("index.query", {"text": "falcon", "archived": True}),
        ("index.query", {"where": "lifecycle = archived"}),
        ("index.aggregate", {"agg": "count(*) by type"}),
        ("index.aggregate", {"agg": "count(*) by type", "archived": True}),
        ("index.tags", {}),
        ("entry.get", {"kb": "open", "id": "gone"}),
        ("entry.scan", {"kb": "open"}),
    ]
    assert compared(native, fes, asked, OPERATOR) == ([], 0)
    counts = [[k["entries"] for k in ask(e, "kb.list", {})["result"]["kbs"]] for e in (native, fes)]
    assert counts[0] == counts[1] == [5, 1]
    write(kbs["secret"], "gone", "org")
    monkeypatch.setattr(fes_module, "MAX_LEFT_OUT", 0)
    assert ask(fes, "index.query", {})["error_code"] == UNSUPPORTED


def test_a_protocol_fes_has_not_closes_the_kb_with_the_reason(kbs, tmp_path):
    bound(kbs, "locatable")
    fes = FesEngine.over(kbs, tmp_path / "scratch")
    got = ask(fes, "entry.get", {"kb": "open", "id": "o1"})
    fes.close()
    assert got["error_code"] == UNSUPPORTED
    assert "unknown protocol 'statusable'" in got["error"]


# -- scope --------------------------------------------------------------------


def test_nothing_a_caller_may_not_read_is_in_an_answer(kbs, tmp_path):
    more_entries(kbs)
    bound(kbs)
    fes = FesEngine.over(kbs, tmp_path / "scratch")
    try:
        everyone = json.dumps(ask(fes, "index.links", {"kb": "open", "id": "o1"}))
        assert "s1" in everyone  # the operator sees the link that hides from the peer
        for name, params in READS:
            if params.get("kb") in ("secret", "nowhere") or "secret" in json.dumps(params):
                continue
            got = json.dumps(ask(fes, name, params, PEER))
            for hidden in ("Title s", '"id": "s1", "type": "deal"', "900"):
                assert hidden not in got, (name, params)
        named = {"kb": "open", "id": "n1"}
        link = ask(fes, "index.links", named, PEER)["result"]["out"]
        hidden = [e for e in link if e["kb"] == "secret"]
        # The file says so itself; that there is such an entry is not said.
        assert [(e["title"], e["type"], e["resolved"]) for e in hidden] == [(None, None, False)]
        # d7 -> secret:s2 -> o2: a walk does not pass through what is not read.
        walk = {"where": "connective.reachable(d7, relation=buyer)"}
        ids = lambda c: {h["id"] for h in ask(fes, "index.query", walk, c)["result"]["hits"]}  # noqa: E731
        assert ids(OPERATOR) == {"s2", "o2"}
        assert ids(PEER) == set()
        total = {"agg": "sum(quantifiable.value) by quantifiable.unit"}
        usd = lambda c: ask(fes, "index.aggregate", total, c)["result"]["groups"][-2]["value"]  # noqa: E731
        assert (usd(OPERATOR), usd(PEER)) == ("910.50", "10.50")
    finally:
        fes.close()


def test_a_caller_who_reads_nothing_is_answered_with_nothing(fes):
    nobody = Caller(grants={})
    assert ask(fes, "index.query", {}, nobody)["result"]["hits"] == []
    assert ask(fes, "index.aggregate", {"agg": "count(*)"}, nobody)["result"]["groups"] == [
        {"key": {}, "count": 0, "value": 0}
    ]
    assert ask(fes, "index.tags", {}, nobody)["result"]["tags"] == []
    assert not fes._open, "fes2 was asked"


def test_one_callers_write_is_in_anothers_next_answer(fes):
    where = {"where": "ein = 77"}
    for caller in (OPERATOR, PEER):
        assert ask(fes, "index.query", where, caller)["result"]["total"] == 0
    assert ask(fes, *edit("o2", op("set", "ein", "77x")), PEER)["ok"]
    where = {"where": "ein = 77x"}
    for caller in (OPERATOR, PEER):
        assert ask(fes, "index.query", where, caller)["result"]["total"] == 1


def test_a_sync_takes_in_what_was_done_by_hand(pair):
    native, fes, *folders = pair()
    for engine in (native, fes):
        assert ask(engine, "index.query", {})["result"]["total"] == 6
    for kbs in folders:
        write(kbs["open"], "new", "org", "By hand.")
        (kbs["open"] / "d2.md").unlink()
    for engine in (native, fes):
        assert ask(engine, "index.sync", {"kb": "open"})["ok"]
    asked = [("index.query", {}), ("index.query", {"text": "hand"}), ("index.tags", {})]
    assert compared(native, fes, asked, OPERATOR) == ([], 0)
    assert ask(fes, "index.query", {"text": "hand"})["result"]["total"] == 1


def test_a_reader_changes_nothing(fes, kbs):
    before = held(kbs["open"])
    reader = Caller(grants={"open": READ})
    for name in (n for n, o in OPERATIONS.items() if o.verb != "read"):
        assert ask(fes, name, REQUESTS[name], reader)["error_code"] == "FORBIDDEN"
    assert held(kbs["open"]) == before


# -- the program --------------------------------------------------------------


def listens(path: str) -> bool:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as link:
        return link.connect_ex(path) == 0


def test_engines_at_once_over_one_scratch_folder_do_not_meet(kbs, tmp_path):
    scratch = tmp_path / "scratch"
    whole = FesEngine.over(kbs, scratch)
    part = FesEngine.over({"open": kbs["open"]}, scratch)
    again = FesEngine.over(kbs, scratch)
    try:
        assert [ask(e, "index.query", {})["result"]["total"] for e in (whole, part, again)] == [
            6,
            5,
            6,
        ]
        assert len(list((scratch / "fes").iterdir())) == 3
    finally:
        for engine in (whole, part, again):
            engine.close()
    later = FesEngine.over(kbs, scratch)
    try:
        assert ask(later, "index.query", {})["result"]["total"] == 6
    finally:
        later.close()
    assert len(list((scratch / "fes").iterdir())) == 3  # and the index is used again


def test_a_program_that_is_not_there_is_named(kbs, tmp_path, monkeypatch):
    monkeypatch.setenv("PYRITE_FES", str(tmp_path / "none"))
    with pytest.raises(EngineUnsupportedError, match="none, where PYRITE_FES says"):
        FesEngine.over(kbs, tmp_path)


def test_closing_the_engine_ends_the_program(kbs, tmp_path):
    fes = FesEngine.over(kbs, tmp_path / "scratch")
    at = [fes._library(caller)._at for caller in (OPERATOR, PEER)]
    assert len(set(at)) == 2 and all(map(listens, at))
    fes.close()
    assert not any(map(listens, at))
    fes.close()  # twice is as good


def test_the_program_ends_with_the_process_that_started_it(kbs, tmp_path):
    script = (
        "import os, signal, sys\n"
        "from pathlib import Path\n"
        "from pyrite.engine import Caller\n"
        "from pyrite.engine.fes import FesEngine\n"
        "fes = FesEngine.over({'open': Path(sys.argv[1])}, Path(sys.argv[2]))\n"
        "print(fes._library(Caller.operator())._at, flush=True)\n"
        "os.kill(os.getpid(), signal.SIGKILL)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, str(kbs["open"]), str(tmp_path / "scratch")],
        capture_output=True, text=True, cwd=Path(__file__).parents[2], timeout=60,
    )  # fmt: skip
    assert done.returncode == -signal.SIGKILL
    ends = time.monotonic() + 10
    while listens(done.stdout.strip()) and time.monotonic() < ends:
        time.sleep(0.02)
    assert not listens(done.stdout.strip())


def test_a_program_that_ended_is_a_storage_error_and_not_a_wait(fes):
    assert ask(fes, "kb.list", {})["ok"]
    fes._library(OPERATOR)._process.stdin.close()
    fes._library(OPERATOR)._process.wait(timeout=10)
    assert ask(fes, "index.query", {})["error_code"] == "STORAGE_ERROR"


def test_everything_fes_keeps_is_in_the_scratch_folder(kbs, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FES2_CACHE_DIR", str(home / "not-here"))
    fes = FesEngine.over(kbs, tmp_path / "scratch")
    assert ask(fes, "index.query", {})["ok"]
    assert ask(fes, *edit("d1", op("set", "amount", 2)))["ok"]
    fes.close()
    assert list(home.iterdir()) == []
    assert (tmp_path / "scratch" / "fes").is_dir()
    # Its lock and its working folders are in the KB; no way to move them was found.
    new = {p.name for p in kbs["open"].iterdir()} - {"kb.yaml"}
    assert {name for name in new if not name.endswith(".md")} == {".kb"}


def test_the_wire_speaks_fes(kbs):
    lines = [
        {"id": 1, "op": "kb.list", "caller": OPERATOR.to_json()},
        {
            "id": 2,
            "op": "entry.get",
            "params": {"kb": "open", "id": "zz"},
            "caller": PEER.to_json(),
        },
    ]
    done = subprocess.run(
        [sys.executable, "-m", "pyrite.engine", "--engine", "fes", str(kbs["open"].parent)],
        input="\n".join(map(json.dumps, lines)) + "\n",
        capture_output=True, text=True, cwd=Path(__file__).parents[2], timeout=60,
        env=dict(os.environ),
    )  # fmt: skip
    one, two = map(json.loads, done.stdout.splitlines())
    assert one["ok"], one
    assert {kb["name"] for kb in one["result"]["kbs"]} >= {"open", "secret"}
    assert two["error_code"] == "ENTRY_NOT_FOUND"
