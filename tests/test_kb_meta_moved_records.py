"""Moved records are marked as moved, and a mapping's sub-key cannot take the
marker's name (#3028, #3029; ADR-0055 3.2, rules 8 and 9).

`kb meta move` changes where a value is kept; it checks nothing. Each record it
writes says so in `data.moved`, a restated record says so only when the record
it restates is a moved one, and a real check never does. Expected values are
written by hand from the entries below.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.schema.kb_schema import KBSchema
from pyrite.schema.meta_fields import (
    SPLIT_LISTS,
    item_match_hash,
    meta_fields_findings,
    meta_spec_for,
    value_hash,
)
from pyrite.services import kb_meta_convert as convert
from tests._world import build_world

ROOT = Path(__file__).resolve().parent.parent
RESERVED = ("source_key", "restore", "moved")
MOVER = "pyrite kb meta"

HEAD = "---\nid: river-survey\ntype: source_note\ntitle: River survey\n"
TAIL = "---\nThe river rose.\n"
#: One of each: a list declared whole, a single value declared whole, an item's
#: sub-keys (a source's and a claim's) and a mapping's.
EVERY_SHAPE = (
    HEAD
    + """review_note: 'checked twice'
status_change_log:
  - to: draft
  - to: done
sources:
  - url: https://example.org/report
    verified: false  # by hand
claims:
  - id: k1
    value: high
    outcome: verified
review:
  by: ana
  agent: glm  # which one
  note: 'fine'
"""
    + TAIL
)
EVERY_DECLARATION = (
    "review_note",
    "status_change_log",
    "sources[].verified",
    "claims[].outcome",
    "review.agent",
    "review.note",
)
MAPPING = HEAD + "review:\n  by: ana\n  agent: glm  # which one\n  note: 'fine'\n" + TAIL


def _kb(tmp_path: Path, declared, entry: str, ledger: list[dict] | None = None) -> Path:
    kb = tmp_path / "kb"
    kb.mkdir()
    _declare(kb, declared)
    (kb / "river-survey.md").write_text(entry)
    if ledger:
        _append(kb, *ledger)
    return kb


def _declare(kb: Path, declared) -> None:
    lines = "".join(f"      - {d}\n" for d in declared)
    (kb / "kb.yaml").write_text(f"name: kb\ntypes:\n  source_note:\n    meta_fields:\n{lines}")


def _text(kb: Path) -> str:
    return (kb / "river-survey.md").read_text()


def _ledger(kb: Path) -> list[dict]:
    path = kb / ".kb" / "meta" / "river-survey.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _append(kb: Path, *records: dict) -> None:
    path = kb / ".kb" / "meta" / "river-survey.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.writelines(json.dumps(r) + "\n" for r in records)


def _run(kb: Path, action: str, *fields: str) -> dict:
    planner = {"move": convert.plan_move, "inline": convert.plan_inline}[action]
    plan = planner(KBConfig(name="kb", path=kb), fields=fields)
    return convert.execute(plan, dry_run=False, commit=False)


def _sha(canonical: str) -> str:
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def _record(rid: str, author: str, canonical: str, data: dict, **extra) -> dict:
    """A record about the mapping `review` as the file holds it (`canonical`,
    its canonical JSON written by hand)."""
    return {
        "id": rid,
        "ts": "2026-02-01T09:00:00Z",
        "author": author,
        "kind": "verification",
        "target": "field:review",
        "note": "n",
        "value_hash": _sha(canonical),
        "data": {"source_key": "review", **data},
        **extra,
    }


def _read(tmp_path: Path, kb: Path) -> dict:
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=kb)])
    try:
        world.cli("index", "sync", "-k", "kb", "--no-embed")
        result = world.cli("get", "river-survey", "-k", "kb", "--format", "json")
        health = world.cli("index", "health", "-k", "kb", "--format", "json")
        validate = world.cli("schema", "validate", "-k", "kb")
    finally:
        world.close()
    return {
        "kb_meta": json.loads(result.stdout).get("kb_meta"),
        "health": json.loads(health.stdout)["checks"].get("kb_meta", []),
        "validate": " ".join(validate.output.split()),
    }


# --- the marker on what `move` writes ----------------------------------------


def test_every_record_a_move_writes_carries_the_marker(tmp_path):
    """List items, a mapping, a whole list and a whole single value."""
    kb = _kb(tmp_path, EVERY_DECLARATION, EVERY_SHAPE)
    report = _run(kb, "move")
    assert report["skipped"] == []
    ledger = _ledger(kb)
    assert sorted((r["kind"], r["target"], r["data"]["source_key"]) for r in ledger) == [
        ("verification", "field:claims", "claims"),
        ("verification", "field:review", "review"),
        ("verification", "field:sources", "sources"),
        ("work_log", "entry", "review_note"),
        ("work_log", "entry", "status_change_log"),
        ("work_log", "entry", "status_change_log"),
    ]
    assert [r["data"].get("moved") for r in ledger] == [True] * 6
    _run(kb, "inline")
    assert _text(kb) == EVERY_SHAPE
    inlined = _ledger(kb)[-1]
    assert inlined["verdict"] == "inlined"
    assert "moved" not in inlined["data"]  # it holds no value


def test_inline_then_move_marks_the_new_records(tmp_path):
    """The values were moved in, back out and in again: still moved values,
    those of a ledger written before the marker too."""
    kb = _kb(tmp_path, EVERY_DECLARATION, EVERY_SHAPE)
    _run(kb, "move")
    path = kb / ".kb" / "meta" / "river-survey.jsonl"
    old = _ledger(kb)
    for record in old:
        record["data"].pop("moved", None)
    path.unlink()
    _append(kb, *old)
    _run(kb, "inline")
    assert _text(kb) == EVERY_SHAPE
    before = len(_ledger(kb))
    _run(kb, "move")
    again = _ledger(kb)[before:]
    assert [r["data"].get("moved") for r in again] == [True] * 6
    _run(kb, "inline")
    assert _text(kb) == EVERY_SHAPE


# --- the marker on what a run restates -----------------------------------------

#: `review` as MAPPING's file holds it once `agent` is out, by hand.
AGENT_OUT = '{"by":"ana","note":"fine"}'
BOTH_OUT = '{"by":"ana"}'
NOTE_ONLY = HEAD + "review:\n  by: ana\n  note: 'fine'\n" + TAIL
BARE = HEAD + "review:\n  by: ana\n" + TAIL

#: Who wrote the record that is restated -> whether the restated one is marked.
WRITERS = [
    pytest.param(MOVER, {}, {"moved": True}, True, id="moved-with-the-marker"),
    pytest.param(MOVER, {}, {}, True, id="moved-before-the-marker"),
    pytest.param(MOVER, {"kind": "work_log"}, {}, True, id="moved-work-log-before-the-marker"),
    pytest.param("another tool", {}, {"moved": True}, True, id="another-tools-conversion"),
    pytest.param("ana", {}, {}, False, id="a-persons-check"),
    pytest.param("qa-bot", {"verdict": "confirmed"}, {}, False, id="a-programs-check"),
    pytest.param(
        MOVER, {"kind": "work_log", "verdict": "noted"}, {}, False, id="work-log-with-a-verdict"
    ),
    pytest.param(MOVER, {"kind": "review"}, {}, False, id="another-kind"),
    pytest.param("Pyrite KB meta", {}, {}, False, id="another-author-spelled-alike"),
    pytest.param("ana", {}, {"moved": False}, False, id="a-check-that-says-not-moved"),
]


@pytest.mark.parametrize(("author", "extra", "data", "marked"), WRITERS)
def test_a_second_move_marks_a_restated_record_only_if_the_old_one_is_moved(
    tmp_path, author, extra, data, marked
):
    old = _record("r-old", author, AGENT_OUT, {"agent": "glm", **data}, **extra)
    kb = _kb(tmp_path, ("review.agent", "review.note"), NOTE_ONLY, [old])
    _run(kb, "move")
    restated, fresh = _ledger(kb)[1:]
    assert restated["supersedes"] == "r-old"
    assert (restated["author"], restated["value_hash"]) == (author, _sha(BOTH_OUT))
    assert restated["data"]["agent"] == "glm"
    assert (restated["data"].get("moved") is True) is marked
    assert fresh["data"] == {**fresh["data"], "note": "fine", "moved": True}


@pytest.mark.parametrize(("author", "extra", "data", "marked"), WRITERS)
def test_a_partial_inline_marks_a_restated_record_only_if_the_old_one_is_moved(
    tmp_path, author, extra, data, marked
):
    """Both ways an inline restates: the rest of a record it writes back in
    part, and a record about the same mapping whose hash it changes."""
    given = {"agent": "glm", "note": "fine", **data}
    split = _record("r-split", author, BOTH_OUT, given, **extra)
    other = _record("r-other", author, BOTH_OUT, {"level": "low", **data}, **extra)
    kb = _kb(tmp_path, ("review.agent", "review.note", "review.level"), BARE, [split, other])
    _run(kb, "inline", "review.note")
    by_old = {r["supersedes"]: r for r in _ledger(kb) if "supersedes" in r}
    assert set(by_old) == {"r-split", "r-other"}
    assert "note" not in by_old["r-split"]["data"]
    assert [(r["data"].get("moved") is True) for r in by_old.values()] == [marked, marked]


def test_a_moved_record_and_a_real_check_of_one_mapping_keep_apart_through_every_restate(tmp_path):
    kb = _kb(tmp_path, ("review.agent", "review.note"), MAPPING)
    _run(kb, "move", "review.agent")
    _append(kb, _record("r-real", "ana", AGENT_OUT, {"agent": "opus"}))

    def marks() -> dict[str, set]:
        """Per author, the marker on the records that still stand."""
        ledger = _ledger(kb)
        gone = {r.get("supersedes") for r in ledger}
        out: dict[str, set] = {}
        for r in ledger:
            if r["id"] not in gone and r.get("verdict") != "inlined":
                out.setdefault(r["author"], set()).add(r["data"].get("moved"))
        return out

    assert marks() == {MOVER: {True}, "ana": {None}}
    _run(kb, "move", "review.note")
    assert marks() == {MOVER: {True}, "ana": {None}}
    _run(kb, "inline", "review.note")
    assert marks() == {MOVER: {True}, "ana": {None}}


# --- the marker in a read ----------------------------------------------------------


def test_a_read_of_a_marked_record_shows_moved(tmp_path):
    """In each list that describes records: `records` and `stale`. An unmarked
    record shows nothing new, a moved one written before the marker included."""
    kb = _kb(tmp_path, ("review.agent", "review.note", "sources[].verified"), MAPPING)
    _run(kb, "move")
    _run(kb, "inline")  # the moved record is history now, so `records` lists it
    current = '{"agent":"glm","by":"ana","note":"fine"}'
    _append(
        kb,
        _record("r-unmarked", MOVER, current, {"agent": "x"}),
        _record("r-real", "ana", current, {"agent": "y"}),
        _record("r-false", "ana", current, {"agent": "y", "moved": False}),
        _record("r-text", "ana", current, {"agent": "y", "moved": "yes"}),
        _record("r-stale-moved", MOVER, "{}", {"agent": "x", "moved": True}),
        _record("r-stale-real", "ana", "{}", {"agent": "x"}),
    )
    meta = _read(tmp_path, kb)["kb_meta"]
    moved_id = _ledger(kb)[0]["id"]
    inline_id = _ledger(kb)[1]["id"]
    assert {r["id"]: r.get("moved") for r in meta["records"]} == {
        moved_id: True,
        inline_id: None,
        "r-unmarked": None,
        "r-real": None,
        "r-false": None,
        "r-text": None,
    }
    assert {r["id"]: r.get("moved") for r in meta["stale"]} == {
        "r-stale-moved": True,
        "r-stale-real": None,
    }
    assert all("moved" not in r for r in meta["records"] if r["id"] != moved_id)


# --- the reserved names ----------------------------------------------------------------


def _schema(*declared: str) -> KBSchema:
    return KBSchema.from_dict(
        {
            "types": {
                "claim_note": {
                    "meta_fields": list(declared),
                    "fields": {"review": {"type": "object"}},
                    "field_aliases": {"assessment": "review"},
                }
            }
        }
    )


@pytest.mark.parametrize("name", RESERVED)
@pytest.mark.parametrize(
    "spelling",
    ["review.{}", " review.{} ", "metadata.review.{}", "assessment.{}", "undeclared.{}"],
)
def test_a_reserved_name_is_refused_as_a_mappings_sub_key(name, spelling):
    path = spelling.format(name)
    schema = _schema(path, "review.agent")
    spec = meta_spec_for(schema, "claim_note")
    assert spec is not None and spec.map_subkeys == {"review": ("agent",)}
    (finding,) = meta_fields_findings(schema)
    assert finding["severity"] == "error"
    message = finding["message"].removeprefix("Type 'claim_note': meta_fields: ")
    assert message.startswith(f"`{path.strip()}` cannot be declared meta: `{name}` is reserved")
    assert all(f"`{n}`" in message for n in RESERVED)


@pytest.mark.parametrize("name", RESERVED)
@pytest.mark.parametrize("spelling", ["review[].{}", "review[0].{}", "review[ -1 ].{}"])
@pytest.mark.control(reason="a list spelling of a reserved name was refused before #3029 too")
def test_a_reserved_name_in_a_list_spelling_stays_refused(name, spelling):
    schema = _schema(spelling.format(name))
    assert meta_spec_for(schema, "claim_note") is None
    assert [f["severity"] for f in meta_fields_findings(schema)] == ["error"]


@pytest.mark.control(reason="only the exact names are reserved, and only for a mapping's sub-key")
def test_names_that_only_look_reserved_stay_declarable():
    """Letter case is not folded, and a whole field keeps its value in
    `data.value`, where its name collides with nothing."""
    near = ("review.Moved", "review.moved_by", "review.value", "review.shape", "review.item_id")
    schema = _schema(*near, "moved", "restore", "source_key")
    assert meta_fields_findings(schema) == []
    spec = meta_spec_for(schema, "claim_note")
    assert spec is not None and spec.whole == set(RESERVED)
    assert spec.map_subkeys == {"review": tuple(p.split(".")[1] for p in near)}


@pytest.mark.parametrize("name", RESERVED)
def test_a_reserved_sub_key_stays_in_the_file_and_the_others_round_trip(tmp_path, name):
    kept = f"  {name}: 'a value'  # mine\n"
    entry = MAPPING.replace("  note:", kept + "  note:")
    kb = _kb(tmp_path, ("review.agent", f"review.{name}", "review.note"), entry)
    report = _run(kb, "move")
    assert report["entries"][0]["fields"] == ["review.agent", "review.note"]
    assert _text(kb) == HEAD + "review:\n  by: ana\n" + kept + TAIL
    (record,) = _ledger(kb)
    data = record["data"]
    assert (data["source_key"], data["agent"], data["note"], data["moved"]) == (
        "review", "glm", "fine", True,
    )  # fmt: skip
    assert [h["key"] for h in data["restore"]] == ["agent", "note"]
    read = _read(tmp_path, kb)
    assert read["kb_meta"]["fields"] == {"review": {"agent": "glm", "note": "fine"}}
    assert read["kb_meta"]["skipped"] == []  # the file has the value: nothing was lost
    assert f"`review.{name}` cannot be declared meta" in read["validate"]
    report = _run(kb, "inline")
    assert report["skipped"] == []
    assert _text(kb) == entry


def test_the_reserved_names_are_one_list_everywhere():
    """The code, the conformance suite, the ADR and the format page."""
    from pyrite.schema import meta_fields

    assert meta_fields.RESERVED_SUB_KEYS == RESERVED
    lists = json.loads((ROOT / "conformance" / "meta-lists.json").read_text())
    assert lists["reserved_sub_keys"] == list(RESERVED)
    stated = ", ".join(f"`{n}`" for n in RESERVED[:-1]) + f" and `{RESERVED[-1]}`"
    (adr,) = (ROOT / "kb" / "adrs").glob("0055-*.md")
    for page in (adr, ROOT / "docs" / "kb-format.md"):
        assert stated in " ".join(page.read_text().split()), page.name


@pytest.mark.control(reason="no split list may hold a name the record needs")
def test_no_split_list_holds_a_reserved_name():
    assert not {k for keys in SPLIT_LISTS.values() for k in keys} & set(RESERVED)


@pytest.mark.control(reason="the hashes are ADR-0055's, whatever a key is named")
def test_a_reserved_name_is_hashed_like_any_other_key():
    mapping = {"moved": True, "restore": 1, "source_key": "s"}
    canonical = '{"moved":true,"restore":1,"source_key":"s"}'
    assert value_hash("review", mapping) == _sha(canonical)
    assert item_match_hash(mapping, ("moved",)) == _sha('{"restore":1,"source_key":"s"}')


# --- a KB that had already moved a value under a reserved name ----------------------
#
# The records below are what `move` wrote on dev at 4536cb2d for the file
# `review: {by, agent, <name>}` (block style; `flow` has no restore hints).


def _hint(key: str, value: str) -> dict:
    return {"key": key, "text": f"  {key}: {value}\n", "before": None, "between": ""}


def _moved_on_dev(name: str) -> dict:
    data: dict = {"source_key": "review", "agent": "glm", name: "mine"}
    data["restore"] = [_hint("agent", "glm"), _hint(name, "mine")]
    return {**_record("r-dev", MOVER, BOTH_OUT, {}), "data": data}


def _held(rows: list[dict]) -> list[tuple]:
    return [(r["field"], r["record"]) for r in rows if r.get("reason") == "reserved_name"]


@pytest.mark.parametrize(
    ("name", "lost"),
    [
        ("moved", ["review.moved"]),
        ("restore", ["review.restore"]),
        # The record names the value as its field, so `agent` is not read either.
        ("source_key", ["review.agent", "review.source_key"]),
    ],
)
@pytest.mark.parametrize("beside", [("review.agent",), ()], ids=["beside-another", "alone"])
def test_a_value_moved_under_a_reserved_name_is_named_until_it_is_back(
    tmp_path, name, lost, beside
):
    """`schema validate` names the declaration; the read, `index health` and
    `inline` name a value the record shows and the file lacks, until the
    key is back in the file."""
    if not beside:
        lost = [f"review.{name}"]
    kb = _kb(tmp_path, (*beside, f"review.{name}"), BARE, [_moved_on_dev(name)])
    want = [(path, "r-dev") for path in lost]
    read = _read(tmp_path, kb)
    assert f"`review.{name}` cannot be declared meta" in read["validate"]
    if beside:
        assert _held(read["kb_meta"]["skipped"]) == want
    else:
        assert read["kb_meta"] is None  # nothing in effect: the type is not opted in
    (row,) = [r for r in read["health"] if r["finding"] == "skipped"]
    assert _held(row["items"]) == want

    report = _run(kb, "inline")
    assert _held(report["skipped"]) == want
    told = report["skipped"][0]
    assert told["id"] == "river-survey" and "r-dev" in told["message"]
    assert ".kb/meta/river-survey.jsonl" in told["message"] and told["suggestion"]
    # Still told once `inline` has retired the record: nothing else holds it.
    assert _held(_run(kb, "inline")["skipped"]) == want

    text = _text(kb)
    for path in lost:
        sub = path.split(".")[1]
        text = text.replace("  by: ana\n", f"  by: ana\n  {sub}: mine\n")
    (kb / "river-survey.md").write_text(text)
    assert _held(_run(kb, "inline")["skipped"]) == []


def test_a_restated_dev_record_still_names_the_value_it_drops(tmp_path):
    """`review.moved: yesterday` was moved on dev; a later move restates the
    record, whose `moved` is the marker now. The old line still holds the
    value, and is the one named."""
    old = _moved_on_dev("moved")
    old["value_hash"] = _sha(AGENT_OUT)
    kb = _kb(tmp_path, ("review.agent", "review.note", "review.moved"), NOTE_ONLY, [old])
    _run(kb, "move")
    restated = _ledger(kb)[1]
    assert restated["supersedes"] == "r-dev" and restated["data"]["moved"] is True
    assert _held(_run(kb, "inline")["skipped"]) == [("review.moved", "r-dev")]


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("moved", {"moved": "mine"}),
        ("restore", {"restore": "mine"}),
        ("source_key", {"source_key": "mine"}),
    ],
)
def test_a_record_with_no_restore_hint_is_named_by_its_value(tmp_path, name, data):
    """A mapping in flow style (`{by: ana, moved: mine}`) gets no hint."""
    old = _record("r-dev", MOVER, BOTH_OUT, data)
    kb = _kb(tmp_path, ("review.agent", f"review.{name}"), BARE, [old])
    assert _held(_run(kb, "inline")["skipped"]) == [(f"review.{name}", "r-dev")]


def test_a_flow_style_restore_whose_key_is_a_list_is_named_and_ends_nothing(tmp_path):
    """The value stands where the hints would: a `key` in it that is not text
    once ended `index health` for the whole KB."""
    old = _record("r-dev", MOVER, BOTH_OUT, {"agent": "glm", "restore": [{"key": ["a"]}]})
    kb = _kb(tmp_path, ("review.agent", "review.restore"), BARE, [old])
    read = _read(tmp_path, kb)
    assert _held(read["kb_meta"]["skipped"]) == [("review.restore", "r-dev")]
    (row,) = [r for r in read["health"] if r["finding"] == "skipped"]
    assert _held(row["items"]) == [("review.restore", "r-dev")]


@pytest.mark.control(reason="a documented limit: the record is the same as a marked one")
def test_a_flow_style_moved_true_cannot_be_told_from_the_marker(tmp_path):
    old = _record("r-dev", MOVER, BOTH_OUT, {"agent": "glm", "moved": True})
    kb = _kb(tmp_path, ("review.agent", "review.moved"), BARE, [old])
    assert _run(kb, "inline")["skipped"] == []


def test_a_sub_key_a_later_record_gives_is_not_named_as_lost(tmp_path):
    """The dev record names another field, so its `agent` is unread; a check
    recorded since gives `agent`, and only `source_key` is still missing."""
    kb = _kb(
        tmp_path,
        ("review.agent", "review.source_key"),
        BARE,
        [_moved_on_dev("source_key"), _record("r-real", "ana", BOTH_OUT, {"agent": "opus"})],
    )
    meta = _read(tmp_path, kb)["kb_meta"]
    assert meta["fields"] == {"review": {"agent": "opus"}}
    assert _held(meta["skipped"]) == [("review.source_key", "r-dev")]


def test_a_field_filter_narrows_what_inline_says_of_a_reserved_name(tmp_path):
    kb = _kb(
        tmp_path, ("review.agent", "review.moved", "other_note"), BARE, [_moved_on_dev("moved")]
    )
    assert _run(kb, "inline", "other_note")["skipped"] == []
    assert _held(_run(kb, "inline", "review")["skipped"]) == [("review.moved", "r-dev")]


def test_a_reserved_name_no_record_holds_is_not_reported(tmp_path):
    """A record this release writes, a real check and another tool's own
    `restore` hold no value under a reserved name."""
    kb = _kb(tmp_path, ("review.agent", "review.moved", "review.restore"), MAPPING)
    _run(kb, "move")
    note_in = '{"by":"ana","note":"fine"}'
    _append(
        kb,
        _record("r-real", "ana", note_in, {"agent": "x"}),
        _record("r-tool", "another tool", note_in, {"agent": "x", "moved": True, "restore": "l. 4"}),
    )  # fmt: skip
    read = _read(tmp_path, kb)
    assert read["kb_meta"]["skipped"] == []
    assert [r for r in read["health"] if r["finding"] == "skipped"] == []
    assert _run(kb, "inline")["skipped"] == []


@pytest.mark.control(reason="a ledger under an accepted declaration reads as before")
def test_nothing_is_reported_without_the_refused_declaration(tmp_path):
    kb = _kb(tmp_path, ("review.agent",), BARE, [_moved_on_dev("moved")])
    read = _read(tmp_path, kb)
    assert read["kb_meta"]["fields"] == {"review": {"agent": "glm"}}
    assert read["kb_meta"]["skipped"] == []
    assert _run(kb, "inline")["skipped"] == []


# --- the same, from records the old writer wrote (#3035) -------------------------------
#
# `fixtures/old_moved_records.json` was written by running `dev`'s own `kb meta
# move` at 4536cb2d, the last commit before the names were reserved, on
# `review: {by, agent, level, <name>, note}` with `review.agent`, `review.level`
# and `review.<name>` declared. `old_moved_records.py` is the script and has the
# command. Nothing in the file is edited by hand.

OLD = json.loads((ROOT / "tests" / "fixtures" / "old_moved_records.json").read_text())
NAMED, LIMIT = "named", "known limit"
#: Whether the record shows the user's value, per reserved name, the value as
#: the file wrote it, and the mapping's style. A known limit is a value nothing
#: names: its record is one `move` also writes for a file without it. The docs
#: do not list these; they send whoever declared a name to the git history.
WHAT_IS_NAMED = {
    ("source_key", "mine"): {"block": NAMED, "flow": NAMED},
    ("source_key", "review"): {"block": NAMED, "flow": LIMIT},  # the field's own name
    ("restore", "mine"): {"block": NAMED, "flow": NAMED},
    ("restore", "[{key: door, n: 1}]"): {"block": NAMED, "flow": NAMED},
    ("restore", "[{key: [a], text: x}]"): {"block": NAMED, "flow": NAMED},
    ("restore", "[{key: door, text: [x]}]"): {"block": NAMED, "flow": NAMED},
    ("restore", "[{key: door, text: x}, {n: 1}]"): {"block": NAMED, "flow": NAMED},
    ("restore", "[door, 1, null]"): {"block": NAMED, "flow": NAMED},
    ("restore", "[]"): {"block": NAMED, "flow": NAMED},
    ("restore", "{key: door, text: x}"): {"block": NAMED, "flow": NAMED},
    ("restore", "[{key: door, text: x}]"): {"block": NAMED, "flow": LIMIT},  # reads as hints
    ("restore", "[{key: agent, text: x}]"): {"block": NAMED, "flow": LIMIT},  # reads as hints
    ("moved", "mine"): {"block": NAMED, "flow": NAMED},
    ("moved", "false"): {"block": NAMED, "flow": NAMED},
    ("moved", "true"): {"block": NAMED, "flow": LIMIT},  # the marker itself
}
each_old_record = pytest.mark.parametrize(
    "old", OLD, ids=[f"{o['name']}-{o['value']}-{o['style']}" for o in OLD]
)


def _old_kb(tmp_path: Path, old: dict) -> Path:
    declared = ("review.agent", "review.level", "review.note", f"review.{old['name']}")
    return _kb(tmp_path, declared, old["after"], [old["record"]])


def _paths_named(old: dict) -> list[str]:
    """The paths a report names for an old record, by the table."""
    if WHAT_IS_NAMED[old["name"], old["value"]][old["style"]] == LIMIT:
        return []
    if (old["name"], old["value"]) == ("source_key", "mine"):
        # The record names another field, so its other sub-keys are unread too.
        return ["review.agent", "review.level", "review.source_key"]
    return [f"review.{old['name']}"]


@pytest.mark.control(reason="the table and the old writer's records are the same cases")
def test_the_table_of_old_records_is_whole():
    cases = {(n, v, s) for (n, v), styles in WHAT_IS_NAMED.items() for s in styles}
    assert sorted(cases) == sorted((o["name"], o["value"], o["style"]) for o in OLD)
    assert {n for n, _v in WHAT_IS_NAMED} == set(RESERVED)
    assert not any("moved" in o["record"]["data"] for o in OLD if o["name"] != "moved")


@each_old_record
def test_an_old_record_is_named_or_is_a_known_limit(tmp_path, old):
    """The read, `index health` and `inline` agree, and none of them raises."""
    kb = _old_kb(tmp_path, old)
    want = [(path, old["record"]["id"]) for path in _paths_named(old)]
    read = _read(tmp_path, kb)
    assert _held(read["kb_meta"]["skipped"]) == want
    assert [_held(r["items"]) for r in read["health"] if r["finding"] == "skipped"] == (
        [want] if want else []
    )
    assert _held(_run(kb, "inline")["skipped"]) == want


#: What `_restate` keeps of `restore`: `move`'s own hints of the sub-keys the new
#: record gives, or the whole of a value that is not `move`'s list of hints.
HINTS = {
    "agent": {"key": "agent", "text": "  agent: glm\n", "between": "  ", "before": "level"},
    "level": {"key": "level", "text": "  level: low\n", "between": "  "},
}
FLOW_RESTORE = {
    "mine": "mine",
    "[{key: door, n: 1}]": [{"key": "door", "n": 1}],
    "[{key: [a], text: x}]": [{"key": ["a"], "text": "x"}],
    "[{key: door, text: [x]}]": [{"key": "door", "text": ["x"]}],
    "[{key: door, text: x}, {n: 1}]": [{"key": "door", "text": "x"}, {"n": 1}],
    "[door, 1, null]": ["door", 1, None],
    "[]": [],
    "{key: door, text: x}": {"key": "door", "text": "x"},
    "[{key: door, text: x}]": None,  # read as a hint of a sub-key it does not give
    "[{key: agent, text: x}]": [{"key": "agent", "text": "x"}],
}


def _restore_after(old: dict, kept: tuple[str, ...]):
    if old["style"] == "block":
        return [{**HINTS[k], "before": HINTS[k].get("before", old["name"])} for k in kept]
    if old["name"] != "restore":
        return None
    if old["value"] == "[{key: agent, text: x}]" and "agent" not in kept:
        return None
    return FLOW_RESTORE[old["value"]]


@each_old_record
@pytest.mark.parametrize(
    ("action", "field", "kept"),
    [("move", "review.note", ("agent", "level")), ("inline", "review.agent", ("level",))],
    ids=["second-move", "partial-inline"],
)
def test_restating_an_old_record_drops_no_value_without_a_word(tmp_path, old, action, field, kept):
    kb = _old_kb(tmp_path, old)
    ledger = kb / ".kb" / "meta" / "river-survey.jsonl"
    before = ledger.read_text()
    _run(kb, action, field)
    assert ledger.read_text().startswith(before)  # the old record stays, whole
    restated = [r for r in _ledger(kb) if r.get("supersedes") == old["record"]["id"]]
    if (old["name"], old["value"]) == ("source_key", "mine"):
        assert restated == []  # it names another field: not read, so not restated
    else:
        (new,) = restated
        assert {k: new["data"].get(k) for k in ("agent", "level")} == {
            "agent": "glm" if "agent" in kept else None,
            "level": "low",
        }
        assert new["data"].get("restore") == _restore_after(old, kept)
    # Still named, with a record that holds the value whole.
    named = _held(_run(kb, "inline")["skipped"])
    assert [path for path, _rid in named] == _paths_named(old)
    by_id = {r["id"]: r for r in _ledger(kb)}
    for path, rid in named:
        sub = path.split(".")[1]
        for data in (by_id[rid]["data"], old["record"]["data"]):
            assert any(h.get("key") == sub for h in _hints_in(data)) or (
                data[sub] == old["record"]["data"][sub]
            )


def _hints_in(data: dict) -> list[dict]:
    restore = data.get("restore")
    return [h for h in restore if isinstance(h, dict)] if isinstance(restore, list) else []


def test_every_statement_of_the_rule_says_what_a_record_may_not_show():
    """The ADR, the format page, the contract page and the refusal: named when the record shows it, else the git history. None gives
    a list of the values that are missed."""
    (adr,) = (ROOT / "kb" / "adrs").glob("0055-*.md")
    pages = {
        adr.name: adr.read_text(),
        "kb-format": (ROOT / "docs" / "kb-format.md").read_text(),
        "json-contracts": (ROOT / "docs" / "json-contracts.md").read_text(),
        "refusal": meta_fields_findings(_schema("review.moved"))[0]["message"],
    }
    for name, page in pages.items():
        text = " ".join(page.split())
        assert "when the record shows it" in text, name
        assert "flow style" in text and "git history" in text, name
        assert "same as a marked one" not in text, name
        assert "cannot be named" not in text, name
