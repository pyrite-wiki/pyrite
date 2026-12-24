"""``conformance/meta/convert/`` and ``inline/``, read by Pyrite (#2571, ADR-0055 8.7).

Each vector is language-neutral JSON: an entry file, its type's
``meta_fields`` and its ledger, to what ``pyrite kb meta move`` or ``inline``
leaves. The expected values were written from the ADR and checked by hand
(the value hashes with the standard library's sorted-key JSON); this file
only maps Pyrite's answer onto them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.schema import meta_ledger
from pyrite.schema.field_aliases import values_identical
from pyrite.schema.meta_fields import meta_spec_for
from pyrite.services import kb_meta_convert as convert
from pyrite.storage.file_operations import values_equal
from pyrite.utils.frontmatter import load_frontmatter

META = Path(__file__).resolve().parent.parent / "conformance" / "meta"
TOOL_OWN = ("id", "ts", "author", "note")


def _vectors(kind: str) -> list[str]:
    return sorted(p.stem for p in (META / kind).glob("*.json"))


def _load(kind: str, name: str) -> dict:
    return json.loads((META / kind / f"{name}.json").read_text(encoding="utf-8"))


def _kb(tmp_path: Path, given: dict) -> tuple[Path, KBConfig]:
    kb = tmp_path / "kb"
    kb.mkdir()
    declared = "".join(f"      - {d}\n" for d in given["declared"])
    (kb / "kb.yaml").write_text(f"name: kb\ntypes:\n  source_note:\n    meta_fields:\n{declared}")
    (kb / "river-survey.md").write_text(given["entry"])
    if given["ledger"]:
        (kb / ".kb" / "meta").mkdir(parents=True)
        (kb / ".kb" / "meta" / "river-survey.jsonl").write_text(given["ledger"])
    return kb, KBConfig(name="kb", path=kb)


def _ledger(kb: Path) -> list[dict]:
    path = kb / ".kb" / "meta" / "river-survey.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _norm(record: dict) -> dict:
    out = {k: v for k, v in record.items() if k not in TOOL_OWN}
    out["data"] = {k: v for k, v in record["data"].items() if k != "restore"}
    return out


@pytest.mark.parametrize("name", _vectors("convert"))
def test_each_convert_vector(name, tmp_path):
    vector = _load("convert", name)
    given, want = vector["input"], vector["expected"]
    kb, config = _kb(tmp_path, given)
    before = len(_ledger(kb))
    report = convert.execute(convert.plan_move(config), dry_run=False, commit=False)
    assert (kb / "river-survey.md").read_text() == want["file"]
    got = [_norm(r) for r in _ledger(kb)[before:]]
    assert got == want["records"]
    # The number kind too (ADR-0055 3.2 rule 5, #2653 N4): Python's `1 == 1.0`.
    assert values_identical(got, want["records"])
    assert [{"field": s["field"], "reason": s["reason"]} for s in report["skipped"]] == want[
        "skipped"
    ]
    assert [k["field"] for k in report["kept"]] == want["kept"]


@pytest.mark.parametrize("name", _vectors("convert"))
def test_after_each_convert_vector_the_read_gives_what_was_moved(name, tmp_path):
    """The property behind every convert vector: what left the file, a read
    of the file and the ledger gives back, at the same paths."""
    vector = _load("convert", name)
    given = vector["input"]
    original, _ = load_frontmatter(given["entry"])
    kb, config = _kb(tmp_path, given)
    report = convert.execute(convert.plan_move(config), dry_run=False, commit=False)
    fields, body = load_frontmatter((kb / "river-survey.md").read_text())
    spec = meta_spec_for(config.kb_schema, "source_note")
    rebuilt = meta_ledger.rebuild(
        fields, body, spec, _ledger(kb), ledger={"name": "x.jsonl", "read": True}
    )
    for row in report["entries"]:
        for path in row["fields"]:
            assert values_equal(_at(rebuilt["fields"], path), _at(original, path)), path


def _number_kinds(value, path: str = "") -> dict[str, str]:
    """Each number's kind by path, int or float (a bool is no number): what
    `values_equal` cannot see (ADR-0055 3.2 rule 5, #2653 N4)."""
    if isinstance(value, dict):
        out: dict[str, str] = {}
        for k, v in value.items():
            out |= _number_kinds(v, f"{path}.{k}")
        return out
    if isinstance(value, list):
        out = {}
        for i, v in enumerate(value):
            out |= _number_kinds(v, f"{path}[{i}]")
        return out
    if isinstance(value, bool) or not isinstance(value, int | float):
        return {}
    # The round-trip loader's ScalarFloat is a float: the kind, not the class.
    return {path: "float" if isinstance(value, float) else "int"}


def _at(value, path: str):
    for part in path.replace("[", ".[").split("."):
        value = value[int(part[1:-1])] if part.startswith("[") else value[part]
    return value


@pytest.mark.parametrize("name", _vectors("inline"))
def test_each_inline_vector(name, tmp_path):
    vector = _load("inline", name)
    given, want = vector["input"], vector["expected"]
    kb, config = _kb(tmp_path, given)
    report = convert.execute(convert.plan_inline(config), dry_run=False, commit=False)
    text = (kb / "river-survey.md").read_text()
    assert text == want["file"]
    fields, body = load_frontmatter(text)
    assert values_equal(fields, want["frontmatter"])
    assert _number_kinds(fields) == _number_kinds(want["frontmatter"])
    assert body == load_frontmatter(given["entry"])[1]
    records = _ledger(kb)
    marker = records[-1] if records[-1]["id"] not in given["ledger"] else None
    assert (marker["data"]["inlined"] if marker else []) == want["inlined"]
    if marker:
        assert (marker["kind"], marker["verdict"], marker["target"]) == (
            "work_log",
            "inlined",
            "entry",
        )
    assert [s["field"] for s in report["skipped"] if s["reason"] == "both"] == want["both"]
    assert [s["id"] for s in report["stale"]] == want["stale"]
    assert [s["id"] for s in report["orphaned"]] == want["orphaned"]


def test_the_round_trip_vector_is_the_convert_vector_run_backwards():
    """move's output, inlined, is move's input: the two vectors agree."""
    moved = _load("convert", "whole-fields-and-sub-keys")
    inlined = _load("inline", "round-trip")
    assert inlined["input"]["entry"] == moved["expected"]["file"]
    assert inlined["expected"]["file"] == moved["input"]["entry"]
    assert [_norm(json.loads(line)) for line in inlined["input"]["ledger"].splitlines()] == moved[
        "expected"
    ]["records"]
