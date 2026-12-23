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
import re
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


def _reads(
    world, entry_id: str, *, fields: tuple[str, ...] | list[str] = ("sources", "claims")
) -> dict[str, dict]:
    cli = world.cli("get", entry_id, "-k", "kb", "--format", "json")
    assert cli.exit_code == 0, cli.output
    mcp = world.mcp()._dispatch_tool(
        "kb_get", {"kb_name": "kb", "entry_id": entry_id, "fields": list(fields)}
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
    "entry-records-that-do-not-judge",
    "anchored-records-are-history",
    "file-null-wins",
]


#: Every rebuild vector, found on disk, never a hand list: a vector added
#: with a new rule (supersedes, ``inlined``, ``shape: value``, #2571) is read
#: through every surface the day it lands (PR #2628 round 5).
ALL_VECTORS = sorted(p.stem for p in REBUILD.glob("*.json"))


def test_the_vector_list_is_the_directory():
    # A glob that found nothing would pass every test below vacuously.
    assert len(ALL_VECTORS) >= 31
    assert {"superseded-is-history", "file-null-wins"} <= set(ALL_VECTORS)


@pytest.mark.parametrize("name", ALL_VECTORS)
def test_every_rebuild_vector_reads_as_expected_through_every_surface(tmp_path, name):
    """The single-entry read (CLI ``get``, MCP ``kb_get``, REST) answers each
    vector's ``expected`` under ``kb_meta``: one definition of an entry's meta,
    the one ``conformance/meta/rebuild/`` states."""
    vector = _vector(name)
    kb = _kb(tmp_path, vector)
    # MCP's `kb_get` bounds its read to the fields it names and leaves the
    # rebuilt meta of the others out (the bounded-read test below), so it
    # names every field the vector declares.
    named = sorted({re.split(r"[.\[]", d)[0] for d in vector["input"]["declared"]})
    world = _world(tmp_path, kb)
    try:
        reads = _reads(world, _entry_id(vector["input"]["entry"]), fields=named)
    finally:
        world.close()
    assert set(reads) == {"cli", "mcp", "rest"}
    for surface, read in reads.items():
        assert _as_vector(read["kb_meta"]) == vector["expected"], surface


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


def test_the_undeclared_argument_check_sets_an_echoed_kb_meta_aside(tmp_path):
    """#2482 refuses a top-level key the type does not declare; a whole read
    sent back carries `kb_meta`, which is read transport (#2569), so it is
    named under `ignored`, not refused. One `kb_meta` sent on its own is no
    echo of a read and is refused like any undeclared key."""
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector)
    world = _world(tmp_path, kb)
    try:
        server = world.mcp()
        entry = server._dispatch_tool("kb_get", {"kb_name": "kb", "entry_id": "river-survey"})
        echoed = server._dispatch_tool("kb_update", {**entry["entry"], "entry_id": "river-survey"})
        alone = server._dispatch_tool(
            "kb_update", {"kb_name": "kb", "entry_id": "river-survey", "kb_meta": {"x": 1}}
        )
    finally:
        world.close()
    assert "error" not in echoed and "kb_meta" in echoed["ignored"]
    assert alone["error_code"] == "VALIDATION_FAILED"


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


def _is_case_insensitive_fs(directory: Path) -> bool:
    """True when `directory` resides on a case-insensitive filesystem."""
    lower = directory / ".case-probe"
    upper = directory / ".CASE-PROBE"
    lower.write_text("", encoding="utf-8")
    try:
        return upper.exists() and os.path.samestat(os.stat(lower), os.stat(upper))
    finally:
        lower.unlink(missing_ok=True)


def test_two_entries_whose_ledger_names_fold_equal_read_neither_ledger(tmp_path):
    """ADR-0055 3.2: ids that differ only in letter case share no ledger."""
    if _is_case_insensitive_fs(tmp_path):
        pytest.skip("requires a case-sensitive filesystem to hold two case-twin ledger files")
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


@pytest.mark.parametrize("on_disk", ["river-survey", "River-Survey"])
def test_one_ledger_file_for_two_ids_that_differ_by_case_attaches_to_neither(tmp_path, on_disk):
    """ADR-0055 3.2, decided from the LIVE ids, not from the names on disk.

    A case-insensitive disk (the macOS default) holds one file for
    ``River-Survey.jsonl`` and ``river-survey.jsonl``. That disk is simulated
    here on any host: two live entries whose ids differ only in case, and one
    ledger file on disk. Its records were written for neither entry in
    particular, so every read of either entry attaches none of them, and the
    index's ``verified`` column takes none of them either, whichever of the
    two ids an index pass writes first (``River-Survey`` sorts first)."""
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector)  # writes river-survey.md and river-survey.jsonl
    upper = vector["input"]["entry"].replace("id: river-survey", "id: River-Survey")
    (kb / "river-survey-upper.md").write_text(upper)
    meta = kb / ".kb" / "meta"
    (meta / "river-survey.jsonl").rename(meta / f"{on_disk}.jsonl")
    assert os.listdir(meta) == [f"{on_disk}.jsonl"]
    world = _world(tmp_path, kb)
    try:
        sync = world.cli("index", "sync", "-k", "kb", "--no-embed")
        assert sync.exit_code == 0, sync.output
        reads = {eid: _reads(world, eid) for eid in ("river-survey", "River-Survey")}
        # The index's `verified` column (QA, counts): neither entry's.
        column = world.db.execute_sql(
            "SELECT entry_id, verified FROM source WHERE kb_name = 'kb' ORDER BY entry_id, id"
        )
    finally:
        world.close()
    for entry_id, other in (("river-survey", "River-Survey"), ("River-Survey", "river-survey")):
        for surface, read in reads[entry_id].items():
            where = f"{entry_id} on {surface}"
            assert read["kb_meta"]["ledger"] == {
                "name": f"{entry_id}.jsonl",
                "read": False,
                "reason": "shared_by_case",
                "with": [other],
            }, where
            assert read["kb_meta"]["fields"] == {}, where
            assert read["kb_meta"]["records"] == [], where
            # Unknown, never the other entry's value.
            assert "sources[0].verified" in read["kb_meta"]["unknown"], where
    assert sorted((r["entry_id"], r["verified"]) for r in column) == sorted(
        (eid, None) for eid in ("River-Survey", "river-survey") for _ in range(3)
    )


def _simulate_a_case_insensitive_disk(monkeypatch, directory: Path) -> None:
    """``os.stat`` answers as a case-insensitive disk (the macOS default) does
    for ``directory``: any spelling that folds equal to a stored name stats as
    that file, so ``named_exactly`` takes its listing path, the one the review
    of 693ce60b found listing on every read. ``os.listdir`` stays real."""
    real_stat, real_listdir = os.stat, os.listdir

    def stat(path, *a, **k):
        p = Path(path)
        if p.parent == directory:
            stored = {n.casefold(): n for n in real_listdir(directory)}
            if p.name.casefold() in stored:
                p = directory / stored[p.name.casefold()]
        return real_stat(p, *a, **k)

    monkeypatch.setattr(os, "stat", stat)


def test_reads_and_index_passes_list_kb_meta_at_most_once(tmp_path, monkeypatch):
    """On a case-insensitive disk the exact case of a ledger's name can only
    be seen in a listing (``named_exactly``). That listing is taken once and
    kept while ``.kb/meta/`` is unchanged, not once per read or per indexed
    entry (O(entries x ledgers) on a large KB). Counted at ``os.listdir`` and
    ``os.scandir`` themselves, for ``.kb/meta/`` only: an index build over
    several entries with ledgers, an incremental sync, and single reads on
    every surface. The case rule still holds: a ledger stored as
    ``River-Survey-X.jsonl`` is not ``river-survey-x``'s, while each exactly
    named ledger is read. ``index health``, a report over every file, lists
    it on its own."""
    import time
    import traceback

    from pyrite.schema import meta_ledger

    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector)
    meta = kb / ".kb" / "meta"
    for n in range(3):
        twin = vector["input"]["entry"].replace("id: river-survey", f"id: river-survey-{n}")
        (kb / f"river-survey-{n}.md").write_text(twin)
        (meta / f"river-survey-{n}.jsonl").write_text(vector["input"]["ledger"])
    other = vector["input"]["entry"].replace("id: river-survey", "id: river-survey-x")
    (kb / "river-survey-x.md").write_text(other)
    (meta / "River-Survey-X.jsonl").write_text(vector["input"]["ledger"])
    # Older than the racily-clean window, as any directory not written this second.
    old = time.time() - 3600
    os.utime(meta, (old, old))
    _simulate_a_case_insensitive_disk(monkeypatch, meta)

    listed: list[str] = []
    real_listdir, real_scandir = os.listdir, os.scandir

    def by_meta_reader(path) -> bool:
        """A listing of ``.kb/meta/`` made by the meta reader. The KB's file
        walk also lists every folder, ``.kb/meta/`` included, once per walk
        whatever the entries: that is not a per-read listing."""
        if isinstance(path, int) or Path(path) != meta:
            return False
        return any(f.filename == meta_ledger.__file__ for f in traceback.extract_stack())

    def listdir(path=".", *a, **k):
        if by_meta_reader(path):
            listed.append("listdir")
        return real_listdir(path, *a, **k)

    def scandir(path=".", *a, **k):
        if by_meta_reader(path):
            listed.append("scandir")
        return real_scandir(path, *a, **k)

    built: list[int] = []
    real_init = meta_ledger.LiveIds.__init__

    def counting_init(self, ids):
        built.append(1)
        real_init(self, ids)

    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(meta_ledger.LiveIds, "__init__", counting_init)
    world = _world(tmp_path, kb)
    try:
        built.clear()
        result = world.cli("index", "build", "-k", "kb", "--no-embed")
        assert result.exit_code == 0, result.output
        assert built == [1], "one LiveIds for the pass, not one per entry"
        assert world.cli("index", "sync", "-k", "kb", "--no-embed").exit_code == 0
        reads = {eid: _reads(world, eid) for eid in ("river-survey", "river-survey-0")}
        stranger = _reads(world, "river-survey-x")
        column = world.db.execute_sql(
            "SELECT entry_id, verified FROM source WHERE kb_name = 'kb' ORDER BY entry_id, id"
        )
    finally:
        world.close()
    # Exactly one: the simulated disk did send `named_exactly` to its listing
    # (none would mean the test never reached the path it guards).
    assert listed == ["listdir"], listed
    for eid, by_surface in reads.items():
        for surface, read in by_surface.items():
            assert _as_vector(read["kb_meta"]) == vector["expected"], (eid, surface)
    for surface, read in stranger.items():
        assert read["kb_meta"]["ledger"] == {
            "name": "river-survey-x.jsonl",
            "read": False,
            "reason": "absent",
        }, surface
    by_id: dict[str, list] = {}
    for r in column:
        by_id.setdefault(r["entry_id"], []).append(r["verified"])
    assert by_id["river-survey-1"] == [1, None, None]
    assert by_id["river-survey-x"] == [None, None, None]


def test_an_index_pass_over_a_kb_that_has_not_opted_in_builds_no_live_ids(tmp_path, monkeypatch):
    """The pass's live ids are built on first use (#2569): a KB with no
    ``meta_fields`` reads no ledger, so its index pass pays nothing for them."""
    from pyrite.schema import meta_ledger

    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector)
    (kb / "kb.yaml").write_text("name: kb\n")
    world = _world(tmp_path, kb)
    built: list[int] = []
    real_init = meta_ledger.LiveIds.__init__

    def counting_init(self, ids):
        built.append(1)
        real_init(self, ids)

    monkeypatch.setattr(meta_ledger.LiveIds, "__init__", counting_init)
    try:
        result = world.cli("index", "build", "-k", "kb", "--no-embed")
        assert result.exit_code == 0, result.output
    finally:
        world.close()
    assert built == []


def _batch_reads(world, entry_id: str) -> dict[str, list[dict]]:
    pair = {"entry_id": entry_id, "kb_name": "kb"}
    mcp = world.mcp()._dispatch_tool("kb_batch_read", {"entries": [pair]})
    mcp_fields = world.mcp()._dispatch_tool(
        "kb_batch_read", {"entries": [pair], "fields": ["id", "kb_name", "sources"]}
    )
    rest = world.client.post("/api/entries/batch", json={"entries": [pair]})
    assert rest.status_code == 200, rest.text
    cli = world.cli("batch-read", f"kb:{entry_id}", "--format", "json")
    assert cli.exit_code == 0, cli.output
    return {
        "mcp": mcp["entries"],
        "mcp_fields": mcp_fields["entries"],
        "rest": rest.json()["entries"],
        "cli": json.loads(cli.stdout)["entries"],
    }


def _batch_content(rows: list[dict]) -> list[dict]:
    drop = ("indexed_at", "created_at", "updated_at", "file_path")
    return [{k: v for k, v in row.items() if k not in drop} for row in rows]


@pytest.mark.parametrize(
    "file_says",
    [
        pytest.param(
            None,
            marks=pytest.mark.control(
                reason="the file says nothing: no verified, before and after"
            ),
        ),
        True,
        False,
    ],
)
def test_a_batch_read_carries_the_files_own_verified_never_the_ledgers(tmp_path, file_says):
    """ADR-0055 3.6: ``sources`` is never meta, so a content answer does not
    change when ``.kb/meta/`` is deleted. The index's column holds the rebuilt
    ``verified`` (3a.4), and a batch read's rows come from the index; on a
    type that declares ``sources[].verified`` split, each batch source carries
    the file's own ``verified`` (kept in the row's ``meta_state``) and leaves
    it out where the file gives none, exactly as the single read's
    ``sources`` do (review nit 7 on 693ce60b: the batch used to drop the
    file's own value too)."""
    vector = _vector("source-attaches-by-url-and-hash")
    kb = _kb(tmp_path, vector)
    if file_says is not None:
        # The file's own `verified` on the third source.
        page = kb / "river-survey.md"
        text = page.read_text()
        assert "  - title: Notebook\n" in text
        page.write_text(
            text.replace(
                "  - title: Notebook\n",
                f"  - title: Notebook\n    verified: {str(file_says).lower()}\n",
            )
        )
    world = _world(tmp_path, kb)
    try:
        assert world.cli("index", "sync", "-k", "kb", "--no-embed").exit_code == 0
        with_meta = _batch_reads(world, "river-survey")
        single = _reads(world, "river-survey")
        import shutil

        shutil.rmtree(kb / ".kb")
        assert world.cli("index", "sync", "-k", "kb", "--no-embed").exit_code == 0
        without_meta = _batch_reads(world, "river-survey")
    finally:
        world.close()
    # The file's own, as the column stores it: absent where the file says
    # nothing, never the ledger's `1` on the first source.
    own = {None: "absent", True: 1, False: 0}[file_says]
    for surface in ("mcp", "mcp_fields", "rest", "cli"):
        rows = with_meta[surface]
        assert len(rows) == 1 and len(rows[0]["sources"]) == 3, surface
        got = [s.get("verified", "absent") for s in rows[0]["sources"]]
        # MCP's bounded batch leaves a declared meta field out unless the
        # call names it (#2568, ADR-0055 3a.8): `mcp_fields` names `sources`.
        expected = ["absent"] * 3 if surface == "mcp" else ["absent", "absent", own]
        assert got == expected, surface
        assert _batch_content(rows) == _batch_content(without_meta[surface]), surface
    for surface, read in single.items():
        assert [s.get("verified", "absent") for s in read["sources"]] == [
            "absent",
            "absent",
            own,
        ], surface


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
    (kb / f"{lower}-twin.md").write_text(entry.replace("id: river-survey", f"id: {other}"))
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
