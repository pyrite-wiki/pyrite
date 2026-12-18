"""Pyrite reads declared meta from `.kb/meta/` on every surface (#2569, ADR-0055 3a.7 phase 1).

The single-entry read (CLI ``get --format json``, MCP ``kb_get``, REST
``GET /api/entries/{id}``) carries the rebuilt meta under ``kb_meta``,
beside the file's fields and ``derived``, on a type the KB has opted in.
Each surface is driven through its own entry point, with the shared
``conformance/meta/rebuild/`` vectors as the expected answers: nothing here
computes an expected value from the code under test.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

REBUILD = Path(__file__).resolve().parent.parent / "conformance" / "meta" / "rebuild"


def _vector(name: str) -> dict:
    return json.loads((REBUILD / f"{name}.json").read_text(encoding="utf-8"))


def _entry_id(text: str) -> str:
    return next(line[4:] for line in text.splitlines() if line.startswith("id: "))


def _entry_type(text: str) -> str:
    return next(line[6:] for line in text.splitlines() if line.startswith("type: "))


def _kb(tmp_path: Path, vector: dict, *, ledger: bool = True, extra_yaml: str = "") -> Path:
    given = vector["input"]
    kb = tmp_path / "kb"
    kb.mkdir(parents=True)
    declared = "".join(f"      - {d}\n" for d in given["declared"])
    (kb / "kb.yaml").write_text(
        f"name: kb\n{extra_yaml}types:\n  {_entry_type(given['entry'])}:\n    meta_fields:\n{declared}"
    )
    entry_id = _entry_id(given["entry"])
    (kb / f"{entry_id}.md").write_text(given["entry"])
    if ledger:
        (kb / ".kb" / "meta").mkdir(parents=True)
        (kb / ".kb" / "meta" / f"{entry_id}.jsonl").write_text(given["ledger"])
    return kb


def _world(tmp_path: Path, kb: Path):
    return build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=kb)])


def _as_vector(kb_meta: dict) -> dict:
    records = kb_meta["records"]
    return {
        "fields": kb_meta["fields"],
        "unknown": kb_meta["unknown"],
        "current": [r["id"] for r in records if r["status"] == "current"],
        "history": [r["id"] for r in records if r["status"] == "history"],
        "stale": [r["id"] for r in kb_meta["stale"]],
        "orphaned": [r["id"] for r in kb_meta["orphaned"]],
        "duplicates": [i for d in kb_meta["duplicates"] for i in d["records"]],
        "both": kb_meta["both"],
    }


def _reads(world, entry_id: str) -> dict[str, dict]:
    cli = world.cli("get", entry_id, "-k", "kb", "--format", "json")
    assert cli.exit_code == 0, cli.output
    mcp = world.mcp()._dispatch_tool(
        "kb_get", {"kb_name": "kb", "entry_id": entry_id, "fields": ["sources", "claims"]}
    )
    rest = world.client.get(f"/api/entries/{entry_id}?kb=kb")
    assert rest.status_code == 200, rest.text
    return {"cli": json.loads(cli.stdout), "mcp": mcp["entry"], "rest": rest.json()}


SURFACE_VECTORS = [
    "source-attaches-by-url-and-hash",
    "one-url-cited-twice",
    "stale-and-current",
    "orphaned-key",
    "duplicates-attach-to-neither",
    "deletion-boundary",
    "merge-after-boundary",
    "entry-records",
    "file-carries-the-sub-key",
]


@pytest.mark.parametrize("name", SURFACE_VECTORS)
def test_every_surface_returns_the_rebuilt_meta_under_kb_meta(tmp_path, name):
    vector = _vector(name)
    kb = _kb(tmp_path, vector)
    world = _world(tmp_path, kb)
    try:
        reads = _reads(world, _entry_id(vector["input"]["entry"]))
    finally:
        world.close()
    for surface, read in reads.items():
        assert "kb_meta" in read, surface
        assert read["kb_meta"]["ledger"]["read"] is True, surface
        assert _as_vector(read["kb_meta"]) == vector["expected"], surface
        # Never merged into the fields: the file's own values stay as written.
        assert "kb_meta" not in (read.get("metadata") or {}), surface


def test_a_whole_field_rebuilt_from_history_is_under_kb_meta_not_the_fields(tmp_path):
    vector = _vector("whole-field-history")
    kb = _kb(tmp_path, vector)
    world = _world(tmp_path, kb)
    try:
        cli = json.loads(world.cli("get", "t1", "-k", "kb", "--format", "json").stdout)
        rest = world.client.get("/api/entries/t1?kb=kb").json()
    finally:
        world.close()
    for read in (cli, rest):
        assert _as_vector(read["kb_meta"]) == vector["expected"]
        assert "status_change_log" not in read and "status_change_log" not in read.get(
            "metadata", {}
        )


def _without_kb_meta(read: dict) -> dict:
    out = {k: v for k, v in read.items() if k not in ("kb_meta", "indexed_at")}
    return json.loads(json.dumps(out, sort_keys=True).replace('"indexed_at"', '"_"'))


def _content(read: dict) -> dict:
    """``read`` less the meta this KB declares on its sources (the vector
    declares ``sources[].verified``): the index reads it from the ledger."""
    out = dict(read)
    out["sources"] = [
        {k: v for k, v in s.items() if k != "verified"} for s in read.get("sources") or []
    ]
    return out


def test_with_kb_meta_absent_every_read_succeeds_and_the_content_is_equal(tmp_path, caplog):
    """ADR-0055 3.3 and the invariant: absent is normal, not lost. Absent meta
    reads as unknown, never as false."""
    vector = _vector("source-attaches-by-url-and-hash")
    present = _kb(tmp_path / "a", vector)
    absent = _kb(tmp_path / "b", vector, ledger=False)
    out = {}
    for label, kb in (("present", present), ("absent", absent)):
        world = _world(tmp_path / label, kb)
        try:
            for args in (("index", "sync", "-k", "kb", "--no-embed"),
                         ("index", "build", "-k", "kb", "--no-embed")):  # fmt: skip
                result = world.cli(*args)
                assert result.exit_code == 0, result.output
            for args in (("list-entries", "-k", "kb"), ("search", "river", "-k", "kb"),
                         ("orient", "-k", "kb")):  # fmt: skip
                result = world.cli(*args, "--format", "json")
                assert result.exit_code == 0, result.output
            out[label] = _reads(world, "river-survey")
        finally:
            world.close()
    for surface in ("cli", "mcp", "rest"):
        with_it, without = out["present"][surface], out["absent"][surface]
        assert without["kb_meta"]["ledger"] == {"name": "river-survey.jsonl", "read": False,
                                                "reason": "absent"}  # fmt: skip
        assert without["kb_meta"]["unknown"] == _vector("no-ledger")["expected"]["unknown"]
        assert without["kb_meta"]["fields"] == {}
        drop = ("kb_meta", "indexed_at", "created_at", "updated_at", "file_path", "derived",
                "backlinks", "outlinks")  # fmt: skip
        # Unknown, never false: with no ledger, no source says `verified`.
        assert [s.get("verified", "absent") for s in without["sources"]] == ["absent"] * 3
        assert {k: v for k, v in _content(with_it).items() if k not in drop} == {
            k: v for k, v in _content(without).items() if k not in drop
        }, surface
    said = [
        r.getMessage()
        for r in caplog.records
        if r.levelname in ("WARNING", "ERROR") and not r.name.endswith("embedding_service")
    ]
    assert not [m for m in said if any(w in m for w in (".kb", "ledger", "kb_meta", "lost"))], said


def test_an_unknown_meta_format_version_reads_content_and_skips_meta(tmp_path):
    """ADR-0055 3a.10: content is never refused because of meta."""
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector, extra_yaml="meta_format_version: 2\n")
    world = _world(tmp_path, kb)
    try:
        reads = _reads(world, "river-survey")
        health = world.cli("index", "health", "-k", "kb", "--format", "json")
    finally:
        world.close()
    for surface, read in reads.items():
        assert read["id"] == "river-survey" and read["sources"], surface
        ledger = read["kb_meta"]["ledger"]
        assert ledger["read"] is False and ledger["reason"] == "unknown_meta_format_version"
        assert read["kb_meta"]["fields"] == {}
    assert "meta_format_version" in health.stdout


@pytest.mark.parametrize("value", ["1", 1.0, True, 0])
def test_only_the_integer_1_is_a_known_meta_format_version(tmp_path, value):
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector, extra_yaml=f"meta_format_version: {json.dumps(value)}\n")
    world = _world(tmp_path, kb)
    try:
        read = json.loads(world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout)
    finally:
        world.close()
    assert read["kb_meta"]["ledger"]["reason"] == "unknown_meta_format_version"


def test_meta_format_version_1_reads_meta(tmp_path):
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector, extra_yaml="meta_format_version: 1\n")
    world = _world(tmp_path, kb)
    try:
        read = json.loads(world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout)
    finally:
        world.close()
    assert read["kb_meta"]["ledger"]["read"] is True
    assert _as_vector(read["kb_meta"]) == vector["expected"]


def test_a_bounded_read_leaves_rebuilt_meta_out_unless_the_field_is_named(tmp_path):
    """#2601's omission holds for rebuilt meta too (ADR-0055 3a.8)."""
    vector = _vector("whole-field-history")
    kb = _kb(tmp_path, vector)
    world = _world(tmp_path, kb)
    try:
        bare = world.mcp()._dispatch_tool("kb_get", {"kb_name": "kb", "entry_id": "t1"})["entry"]
        named = world.mcp()._dispatch_tool(
            "kb_get", {"kb_name": "kb", "entry_id": "t1", "fields": ["status_change_log"]}
        )["entry"]
    finally:
        world.close()
    assert "status_change_log" not in bare["kb_meta"]["fields"]
    assert "status_change_log" in bare["omitted"]
    assert (
        named["kb_meta"]["fields"]["status_change_log"]
        == (vector["expected"]["fields"]["status_change_log"])
    )


def _git(kb: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *args],
        cwd=kb, check=True, capture_output=True, text=True, timeout=60,
    ).stdout  # fmt: skip


def test_opening_is_not_writing_kb_meta_included(tmp_path):
    """ADR-0055 6.3: register, index, read, orient and health leave git clean."""
    vector = _vector("stale-and-current")
    kb = _kb(tmp_path, vector)
    _git(kb, "init", "--quiet")
    _git(kb, "add", "--all")
    _git(kb, "commit", "--quiet", "-m", "kb")
    world = _world(tmp_path, kb)
    try:
        for args in (("index", "sync", "-k", "kb"), ("orient", "-k", "kb"),
                     ("index", "health", "-k", "kb")):  # fmt: skip
            world.cli(*args)
        _reads(world, "river-survey")
    finally:
        world.close()
    assert _git(kb, "status", "--porcelain", "--untracked-files=all", "--ignored") == ""


def test_an_echoed_read_writes_no_kb_meta_into_the_file(tmp_path):
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector)
    before = (kb / "river-survey.md").read_bytes()
    world = _world(tmp_path, kb)
    try:
        server = world.mcp()
        entry = server._dispatch_tool("kb_get", {"kb_name": "kb", "entry_id": "river-survey"})
        server._dispatch_tool("kb_update", {**entry["entry"], "entry_id": "river-survey"})
    finally:
        world.close()
    assert b"kb_meta" not in (kb / "river-survey.md").read_bytes()
    assert (kb / "river-survey.md").read_bytes() == before


def test_a_ledger_dir_that_leaves_the_kb_is_not_read(tmp_path):
    """Principle 7: `.kb/meta/` a symlink to a directory outside the KB."""
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector, ledger=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "river-survey.jsonl").write_text(vector["input"]["ledger"])
    (kb / ".kb").mkdir()
    os.symlink(outside, kb / ".kb" / "meta")
    world = _world(tmp_path, kb)
    try:
        read = json.loads(world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout)
    finally:
        world.close()
    assert read["kb_meta"]["ledger"]["read"] is False
    assert read["kb_meta"]["fields"] == {}


def test_a_ledger_file_that_links_out_of_the_kb_is_not_read(tmp_path):
    """Principle 7: `.kb/meta/<name>.jsonl` a link to a file outside the KB.
    Its records would reach a network caller under `kb_meta`; they are not
    the KB's to give, on the read or in `index health`."""
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector, ledger=False)
    outside = tmp_path / "outside.jsonl"
    outside.write_text(vector["input"]["ledger"])
    (kb / ".kb" / "meta").mkdir(parents=True)
    os.symlink(outside, kb / ".kb" / "meta" / "river-survey.jsonl")
    world = _world(tmp_path, kb)
    try:
        read = json.loads(world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout)
        health = world.cli("index", "health", "-k", "kb", "--format", "json").stdout
    finally:
        world.close()
    assert read["kb_meta"]["ledger"] == {
        "name": "river-survey.jsonl",
        "read": False,
        "reason": "unreadable",
    }
    assert read["kb_meta"]["fields"] == {}
    assert '"r-1"' not in health


def test_two_entries_whose_ledger_names_fold_equal_read_neither_ledger(tmp_path):
    """ADR-0055 3.2: ids that differ only in letter case share no ledger."""
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector)
    upper = vector["input"]["entry"].replace("id: river-survey", "id: River-Survey")
    (kb / "River-Survey.md").write_text(upper)
    (kb / ".kb" / "meta" / "River-Survey.jsonl").write_text(vector["input"]["ledger"])
    world = _world(tmp_path, kb)
    try:
        read = json.loads(world.cli("get", "river-survey", "-k", "kb", "--format", "json").stdout)
        health = world.cli("index", "health", "-k", "kb", "--format", "json")
    finally:
        world.close()
    ledger = read["kb_meta"]["ledger"]
    assert ledger["read"] is False and ledger["reason"] == "shared_by_case"
    assert ledger["with"] == ["River-Survey"]
    assert "River-Survey" in health.stdout and "river-survey" in health.stdout


@pytest.mark.parametrize(
    ("lower", "other"),
    [
        ("river-survey", "River-Survey"),  # ASCII: lower() already folds them
        ("ärzte", "ÄRZTE"),  # non-ASCII on both sides
        ("kelvin", "\u212aelvin"),  # KELVIN SIGN casefolds to an ASCII "k"
        ("strasse", "STRAßE"),  # casefold lengthens: "ß" is "ss"
    ],
)
def test_ids_that_fold_equal_share_no_ledger_when_only_one_file_exists(tmp_path, lower, other):
    """ADR-0055 3.2 decides "shared" from the live ids, not from the names on
    disk: on a case-insensitive disk (the macOS default) two such ids can only
    ever have one ledger file. Here only `<lower>.jsonl` exists; both reads
    attach nothing and name the other id."""
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector, ledger=False)
    entry = vector["input"]["entry"]
    (kb / "river-survey.md").unlink()
    (kb / f"{lower}.md").write_text(entry.replace("id: river-survey", f"id: {lower}"))
    (kb / f"{other}.md").write_text(entry.replace("id: river-survey", f"id: {other}"))
    (kb / ".kb" / "meta").mkdir(parents=True)
    (kb / ".kb" / "meta" / f"{lower}.jsonl").write_text(vector["input"]["ledger"])
    world = _world(tmp_path, kb)
    try:
        reads = {
            i: json.loads(world.cli("get", i, "-k", "kb", "--format", "json").stdout)
            for i in (lower, other)
        }
    finally:
        world.close()
    for read_id, twin in ((lower, other), (other, lower)):
        ledger = reads[read_id]["kb_meta"]["ledger"]
        assert ledger["read"] is False and ledger["reason"] == "shared_by_case", read_id
        assert ledger["with"] == [twin], read_id
        assert reads[read_id]["kb_meta"]["fields"] == {}, read_id


def test_a_kb_that_has_not_opted_in_has_no_kb_meta_key(tmp_path):
    """Absent, not empty (ADR-0055 3.6), with a ledger present."""
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector)
    (kb / "kb.yaml").write_text("name: kb\n")
    world = _world(tmp_path, kb)
    try:
        reads = _reads(world, "river-survey")
    finally:
        world.close()
    for surface, read in reads.items():
        assert "kb_meta" not in read, surface
