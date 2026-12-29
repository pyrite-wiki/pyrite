"""What crosses the engine line: a request that is not one is refused before the
engine sees it, and an answer is JSON, whatever a file or a request holds."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pyrite.engine import Caller
from pyrite.engine.contract import MAX_COUNT, MAX_DEPTH, MAX_ID
from pyrite.engine.wire import answer
from tests.engine.conftest import write

ROOT = Path(__file__).resolve().parents[2]
OPERATOR = {"grants": None}
LONE = "\ud800"  # half of a pair: JSON can spell it, UTF-8 cannot


def ask(engine, op, params, **beside):
    return answer(engine, {"op": op, "params": params, "caller": OPERATOR, **beside})


def nested(levels):
    value = "x"
    for _ in range(levels):
        value = [value]
    return value


def files(root):
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


def edit(**op):
    return "entry.edit", {"kb": "open", "id": "d1", "ops": [op]}


def create(**fields):
    return "entry.create", {"kb": "open", "type": "org", "fields": {"title": "New", **fields}}


WRONG = [
    edit(op="body", value=None),
    edit(op="body", value={"a": 1}),
    edit(op="body", value=["x"]),
    edit(op="body", value=True),
    edit(op="set", field="amount", value=float("nan")),
    edit(op="set", field="amount", value=[1, {"x": float("-inf")}]),
    edit(op="set", field="amount", value=1, if_hash="stale"),
    edit(op="unset", field="amount", value=10.5),
    edit(op="body", value="x", dry_run=True),
    edit(op="set", field="title", value=LONE),
    edit(op="body", value=LONE),
    create(amount=float("inf")),
    create(note=LONE),
    create(note=nested(MAX_DEPTH + 1)),
    create(note=nested(5000)),
    ("entry.create", {**create()[1], "id": "x" * (MAX_ID + 1)}),
    ("entry.rename", {"kb": "open", "id": "o1", "to": "x" * (MAX_ID + 1)}),
    ("entry.get", {"kb": "open", "id": LONE}),
    ("entry.get", {"kb": "open", "id": " "}),
    ("entry.claim", {"kb": "open", "id": "t1", "holder": "", "from_status": "open"}
     | {"to_status": "claimed"}),
    ("entry.scan", {"kb": "open", "limit": 0}),
    ("index.query", {"limit": 2**70}),
    ("index.query", {"offset": 2**70}),
    ("index.query", {"where": 5}),
    ("index.query", {"where": f"title = '{LONE}'"}),
    ("index.query", {"text": LONE}),
    ("index.tags", {"limit": MAX_COUNT + 1}),
    ("index.aggregate", {"agg": ""}),
]  # fmt: skip


@pytest.mark.parametrize(
    ("op", "params"), WRONG, ids=[f"{i}-{op}" for i, (op, _) in enumerate(WRONG)]
)
def test_what_json_or_the_operation_cannot_mean_is_a_wrong_request(engine, kbs, op, params):
    before = files(kbs["open"])
    said = ask(engine, op, params)
    assert (said.get("error_code"), said["exit"]) == ("INVALID_PARAMETER", 2), said
    assert files(kbs["open"]) == before


@pytest.mark.control(reason="the largest that is let through, so that no limit is too tight")
def test_what_is_within_the_limits_is_written_and_read_back(engine):
    made = ask(engine, *create(note=nested(MAX_DEPTH - 2)))["result"]["entry"]
    assert made["fields"]["note"] == nested(MAX_DEPTH - 2)
    named = ask(engine, "entry.create", {**create()[1], "id": "x" * MAX_ID})
    assert named["result"]["entry"]["id"] == "x" * MAX_ID


@pytest.mark.parametrize(
    "beside", [{"if_hash": "stale"}, {"dry_run": True}, {"parms": {}}, {"landing": "cs1"}]
)
def test_a_key_beside_params_is_refused_and_not_ignored(engine, kbs, beside):
    """A guard put one level too high was a write without its guard."""
    before = files(kbs["open"])
    said = ask(engine, *edit(op="set", field="amount", value=2), **beside)
    assert (said["error_code"], said["exit"]) == ("INVALID_PARAMETER", 2)
    assert next(iter(beside)) in said["error"]
    assert files(kbs["open"]) == before


@pytest.mark.parametrize(
    "caller", [{"grants": None, "landing": "cs1"}, {"grants": None, "acting": 5}, {"grants": 1}]
)
def test_a_caller_of_the_wrong_shape_is_refused(engine, caller):
    said = answer(engine, {"op": "kb.list", "params": {}, "caller": caller})
    assert (said["error_code"], said["exit"]) == ("INVALID_PARAMETER", 2)


def test_an_answer_is_json_whatever_a_file_holds(engine, kbs):
    """YAML has numbers that JSON has not: they leave as text, as they do elsewhere."""
    write(kbs["open"], "odd", "deal", amount=float("nan"), least=float("-inf"))
    ask(engine, "index.sync", {})
    for op, params in (
        ("entry.get", {"kb": "open", "id": "odd"}),
        ("entry.scan", {"kb": "open"}),
        ("index.query", {"where": "id = odd", "include": ["fields", "native"]}),
    ):
        said = json.dumps(ask(engine, op, params), allow_nan=False)
        assert '"amount": "nan"' in said and '"least": "-inf"' in said


# -- the process ---------------------------------------------------------------


def spoken(tmp_path, lines, **env):
    done = subprocess.run(
        [sys.executable, "-m", "pyrite.engine", "--engine", "native", str(tmp_path)],
        input=b"\n".join(lines) + b"\n",
        capture_output=True,
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT), **env},
        timeout=60,
        check=True,
    )
    return [json.loads(line) for line in done.stdout.splitlines()], done.stderr.decode()


LIST = json.dumps({"op": "kb.list", "params": {}, "caller": OPERATOR}).encode()


def test_a_line_nobody_can_read_is_one_refused_request(tmp_path, kbs):
    said, _ = spoken(
        tmp_path,
        [b"[" * 100_000, b"[" * 100_000 + b"]" * 100_000, b'{"op": "kb.list\xff"}', b"{", LIST],
        LC_ALL="C.UTF-8",
        PYTHONIOENCODING="utf-8:strict",
    )
    assert [one["ok"] for one in said] == [False] * 4 + [True]
    assert {one.get("error_code") for one in said[:4]} == {"INVALID_PARAMETER"}


def test_a_fault_of_the_engines_own_is_told_to_the_operator(tmp_path, kbs, monkeypatch):
    """The answer says "the log has the details", and there was no log."""
    (tmp_path / "sitecustomize.py").write_text(
        "import pyrite.engine.native as n\n"
        "def broken(self, p, _): raise ZeroDivisionError('a fault of its own')\n"
        "n.NativeEngine._index_tags = broken\n"
    )
    tags = json.dumps({"op": "index.tags", "params": {}, "caller": OPERATOR}).encode()
    said, errors = spoken(tmp_path, [tags], PYTHONPATH=f"{tmp_path}{os.pathsep}{ROOT}")
    assert said[0]["error_code"] == "INTERNAL_ERROR" and "own" not in json.dumps(said)
    assert "ZeroDivisionError: a fault of its own" in errors


def test_one_unreadable_kb_yaml_does_not_stop_the_other_kbs(tmp_path, kbs):
    (kbs["secret"] / "kb.yaml").write_text("name: [oops\n")
    asked = [
        ("kb.list", {}),
        ("entry.get", {"kb": "open", "id": "d1"}),
        ("index.query", {"where": "quantifiable.value > 5"}),
        ("index.sync", {}),
        ("entry.get", {"kb": "secret", "id": "s1"}),
        ("index.query", {"kb": ["open", "secret"]}),
        ("index.health", {}),
    ]
    lines = [{"op": op, "params": params, "caller": OPERATOR} for op, params in asked]
    said, _ = spoken(tmp_path, [json.dumps(line).encode() for line in lines])
    assert [kb["name"] for kb in said[0]["result"]["kbs"]] == ["open", "secret"]
    assert said[1]["result"]["entry"]["id"] == "d1"
    # What spans the KBs covers the others and says what it leaves out; what
    # names the KB is refused.
    assert [hit["id"] for hit in said[2]["result"]["hits"]] == ["d1"]
    for spans in said[2:4]:
        assert any("'secret'" in note for note in spans["result"]["notes"])
    assert {one["error_code"] for one in said[4:6]} == {"KB_CONFIG_INVALID"}
    health = said[6]["result"]
    assert (health["ok"], health["unreadable"]) == (False, [{"kb": "secret", "path": "kb.yaml"}])


def test_a_fault_in_a_kb_out_of_reach_is_not_told(engine, kbs):
    (kbs["secret"] / "kb.yaml").write_text("name: [oops\n")
    who = Caller(grants={"open": frozenset({"read"})}).to_json()
    for op, params in (("index.query", {}), ("index.health", {}), ("kb.list", {})):
        said = answer(engine, {"op": op, "params": params, "caller": who})
        assert said["ok"] and "secret" not in json.dumps(said)
    said = answer(engine, {"op": "entry.scan", "params": {"kb": "secret"}, "caller": who})
    assert said["error_code"] == "KB_NOT_FOUND"


def test_health_names_the_types_derived_under_other_slots(engine, kbs):
    assert ask(engine, "index.health", {})["result"]["ok"]
    path = kbs["open"] / "kb.yaml"
    said = path.read_text()
    path.write_text(said.replace("value: amount", "value: importance", 1))
    assert path.read_text() != said
    health = ask(engine, "index.health", {})["result"]
    assert (health["ok"], health["stale"]) == (False, ["open: other_slots: deal"])
    ask(engine, "index.sync", {})
    assert ask(engine, "index.health", {})["result"]["ok"]


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("value", [{"a": 1}, [1, {"b": 2}]], ids=["map", "list"])
@pytest.mark.parametrize("field", ["date", "status", "summary", "coordinates", "priority"])
@pytest.mark.parametrize("kind", ["deal", "org"])
def test_what_the_index_cannot_hold_is_refused_before_a_file(
    engine, kbs, kind, field, value, dry_run
):
    op, params = create(**{field: value})
    before = files(kbs["open"])
    said = ask(engine, op, {**params, "type": kind, "dry_run": dry_run})
    assert (said.get("error_code"), files(kbs["open"])) == ("VALIDATION_FAILED", before), said


@pytest.mark.parametrize("field", ["date", "status", "summary", "importance"])
def test_a_whole_number_past_64_bits_is_refused_before_a_file(engine, kbs, field):
    before = files(kbs["open"])
    said = ask(engine, *edit(op="set", field=field, value=2**70))
    assert (said.get("error_code"), files(kbs["open"])) == ("VALIDATION_FAILED", before), said


def test_the_callers_own_words_are_the_only_ones_in_a_syntax_error(engine):
    for text in ('"', "a AND", "a OR OR b"):
        said = ask(engine, "index.query", {"text": text})
        assert said["error_code"] == "QUERY_SYNTAX", said
        for word in ("fts5", "unterminated", "near", "sqlite", "special query"):
            assert word not in said["error"].lower(), said["error"]


def test_a_reader_is_told_no_more_than_that(engine):
    who = Caller(grants={"open": frozenset({"read"})}).to_json()
    said = answer(engine, {"op": "index.query", "params": {"text": '"'}, "caller": who})
    assert said["error_code"] == "QUERY_SYNTAX" and "unterminated" not in said["error"]
