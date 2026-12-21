"""An incremental ``index sync`` re-derives the meta-derived column of a row
whose file did not change (#2569, ADR-0055 3.3: ``index sync`` rebuilds what
the present files hold).

On a type that declares ``sources[].verified`` split, the index's source
``verified`` column is the rebuilt value: the file's, else a current ledger
record's, else NULL (3a.4). It is computed from the entry file and from three
things outside it, each of which can change while the entry file does not:

- the entry's ledger: edited (a new line, a deletion boundary), added,
  deleted, or renamed out of its exact name;
- the live ids that share its ledger by case: a twin added or removed;
- ``kb.yaml``: the type opting in or out, or ``meta_format_version``.

Each test indexes once, changes one of them and never the entry file, runs
an INCREMENTAL sync (``index sync``, not a rebuild), and reads the column
with SQL. The expected column is what a rebuild from scratch gives, written by
hand from the vector: its one record verifies the first source (``true``).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from tests._kb_meta_inputs import INPUTS
from tests._world import build_world

VECTOR = INPUTS["source-attaches-by-url-and-hash"]
DECLARING = (
    "name: kb\ntypes:\n  source_note:\n    meta_fields:\n"
    "      - sources[].verified\n      - sources[].verified_date\n      - claims[].outcome\n"
)
BOUNDARY = (
    '{"id":"r-9","ts":"2026-03-01T09:00:00Z","author":"checker","kind":"work_log",'
    '"target":"entry","note":"entry deleted","verdict":"deleted"}\n'
)
VERIFIED = [1, None, None]  # the record attaches to the first source only
UNKNOWN = [None, None, None]


def _is_case_insensitive_fs(directory: Path) -> bool:
    """True when `directory` is on a case-insensitive filesystem (macOS APFS
    by default): two spellings of one name are the same file. A probe of the
    filesystem, never of the platform (#2663; the shape of #2673's)."""
    lower = directory / ".case-probe"
    upper = directory / ".CASE-PROBE"
    lower.write_text("", encoding="utf-8")
    try:
        return upper.exists() and os.path.samestat(os.stat(lower), os.stat(upper))
    finally:
        lower.unlink(missing_ok=True)


_TWIN_FILES = (
    "needs a case-sensitive filesystem: `River-Survey.md` beside `river-survey.md` "
    "is one file on a case-insensitive one"
)


def _setup(tmp_path: Path, *, ledger: bool = True, kb_yaml: str = DECLARING):
    kb = tmp_path / "kb"
    (kb / ".kb" / "meta").mkdir(parents=True)
    (kb / "kb.yaml").write_text(kb_yaml)
    (kb / "river-survey.md").write_text(VECTOR["entry"])
    if ledger:
        (kb / ".kb" / "meta" / "river-survey.jsonl").write_text(VECTOR["ledger"])
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=kb)])
    _sync(world)
    return world, kb


def _sync(world) -> dict:
    result = world.cli("index", "sync", "-k", "kb", "--no-embed", "--format", "json")
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _column(world, entry_id: str = "river-survey") -> list:
    rows = world.db._raw_conn.execute(
        "SELECT verified FROM source WHERE entry_id = ? AND kb_name = 'kb' ORDER BY id",
        (entry_id,),
    ).fetchall()
    return [r[0] for r in rows]


def _unchanged_entry_file(kb: Path):
    """The entry file's bytes and stat before the change: asserted equal after
    it, so the column can only have moved because of what lies outside it."""
    path = kb / "river-survey.md"
    return path.read_bytes(), path.stat().st_mtime_ns


def _assert_entry_file_untouched(kb: Path, before) -> None:
    path = kb / "river-survey.md"
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_a_ledger_added_after_the_entry_was_indexed(tmp_path):
    world, kb = _setup(tmp_path, ledger=False)
    try:
        assert _column(world) == UNKNOWN
        before = _unchanged_entry_file(kb)
        (kb / ".kb" / "meta" / "river-survey.jsonl").write_text(VECTOR["ledger"])
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == VERIFIED
    finally:
        world.close()


def test_a_ledger_edited_with_a_new_line(tmp_path):
    """`git pull` bringing new ledger lines for an entry whose file did not
    change. The new line verifies the first source `false`; a later line
    wins (3a.4)."""
    world, kb = _setup(tmp_path)
    try:
        assert _column(world) == VERIFIED
        before = _unchanged_entry_file(kb)
        later = (
            VECTOR["ledger"]
            .replace('"r-1"', '"r-2"')
            .replace('"verified":true', '"verified":false')
        )
        assert later != VECTOR["ledger"]
        with open(kb / ".kb" / "meta" / "river-survey.jsonl", "a", encoding="utf-8") as f:
            f.write(later)
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == [0, None, None]
    finally:
        world.close()


def test_a_ledger_deleted(tmp_path):
    world, kb = _setup(tmp_path)
    try:
        assert _column(world) == VERIFIED
        before = _unchanged_entry_file(kb)
        (kb / ".kb" / "meta" / "river-survey.jsonl").unlink()
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == UNKNOWN
    finally:
        world.close()


def test_the_whole_meta_dir_deleted(tmp_path):
    world, kb = _setup(tmp_path)
    try:
        before = _unchanged_entry_file(kb)
        shutil.rmtree(kb / ".kb")
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == UNKNOWN
    finally:
        world.close()


def test_a_deletion_boundary_appended(tmp_path):
    """Only records after the last boundary are read (3a.4): the earlier
    verification no longer gives the column a value."""
    world, kb = _setup(tmp_path)
    try:
        before = _unchanged_entry_file(kb)
        with open(kb / ".kb" / "meta" / "river-survey.jsonl", "a", encoding="utf-8") as f:
            f.write(BOUNDARY)
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == UNKNOWN
    finally:
        world.close()


def test_a_ledger_renamed_to_another_case_is_no_longer_this_ids(tmp_path):
    world, kb = _setup(tmp_path)
    meta = kb / ".kb" / "meta"
    try:
        before = _unchanged_entry_file(kb)
        (meta / "river-survey.jsonl").rename(meta / "tmp.jsonl")
        (meta / "tmp.jsonl").rename(meta / "River-Survey.jsonl")
        assert os.listdir(meta) == ["River-Survey.jsonl"]
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == UNKNOWN
    finally:
        world.close()


def test_a_case_twin_added_later_takes_the_ledger_from_both(tmp_path):
    """The review's example: `river-survey` is indexed with its ledger's `1`;
    then `River-Survey.md` arrives and `index sync` runs. The two share a
    ledger by case (3.2), so neither row takes its records."""
    if _is_case_insensitive_fs(tmp_path):
        pytest.skip(_TWIN_FILES)
    world, kb = _setup(tmp_path)
    try:
        assert _column(world) == VERIFIED
        before = _unchanged_entry_file(kb)
        twin = VECTOR["entry"].replace("id: river-survey", "id: River-Survey")
        (kb / "River-Survey.md").write_text(twin)
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == UNKNOWN
        assert _column(world, "River-Survey") == UNKNOWN
    finally:
        world.close()


def test_a_case_twin_created_through_the_service_then_synced(tmp_path):
    """A twin made through the write path (`KBService.create_entry`, which
    indexes its own row, not a sync): the other id's row is re-derived by the
    next sync, and the new row takes no record either."""
    from pyrite.services.kb_service import KBService

    world, kb = _setup(tmp_path)
    try:
        before = _unchanged_entry_file(kb)
        KBService(world.config, world.db).create_entry(
            "kb", "River-Survey", "River survey", "source_note", "The river rose.",
            sources=[{"url": "https://example.org/report", "title": "Field report"}],
        )  # fmt: skip
        assert _column(world, "River-Survey") == [None]
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == UNKNOWN
    finally:
        world.close()


def test_a_case_twin_removed_gives_the_ledger_back(tmp_path):
    if _is_case_insensitive_fs(tmp_path):
        pytest.skip(_TWIN_FILES)
    world, kb = _setup(tmp_path)
    try:
        twin = VECTOR["entry"].replace("id: river-survey", "id: River-Survey")
        (kb / "River-Survey.md").write_text(twin)
        _sync(world)
        assert _column(world) == UNKNOWN
        before = _unchanged_entry_file(kb)
        (kb / "River-Survey.md").unlink()
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == VERIFIED
    finally:
        world.close()


@pytest.mark.parametrize(
    ("kb_yaml", "expected"),
    [
        ("name: kb\n", [0, 0, 0]),  # opted out: today's meaning, 0
        ("meta_format_version: 2\n" + DECLARING, UNKNOWN),  # a version it does not read
    ],
)
def test_a_kb_yaml_change_rederives_the_column(tmp_path, kb_yaml, expected):
    world, kb = _setup(tmp_path)
    try:
        assert _column(world) == VERIFIED
        before = _unchanged_entry_file(kb)
        (kb / "kb.yaml").write_text(kb_yaml)
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == expected
        (kb / "kb.yaml").write_text(DECLARING)
        _sync(world)
        assert _column(world) == VERIFIED
    finally:
        world.close()


def test_a_rederived_row_is_not_reported_as_a_changed_entry(tmp_path):
    """The entry's content did not change: the row is rewritten, as for a
    stat that moved, and not counted under `updated` or `changed`."""
    world, kb = _setup(tmp_path, ledger=False)
    try:
        (kb / ".kb" / "meta" / "river-survey.jsonl").write_text(VECTOR["ledger"])
        result = _sync(world)
        assert _column(world) == VERIFIED
    finally:
        world.close()
    counts = result.get("updated", result.get("results", {}).get("updated"))
    assert "river-survey" not in json.dumps(result.get("changed", []))
    assert counts in (0, None)


@pytest.mark.control(reason="an unchanged ledger and file: a sync reads neither again")
def test_a_sync_with_nothing_changed_reads_no_entry_file(tmp_path, monkeypatch):
    from pyrite.storage.repository import KBRepository

    world, kb = _setup(tmp_path)
    loaded: list[Path] = []
    real = KBRepository.load_entry_from_file

    def counting(self, path, *a, **k):
        loaded.append(Path(path))
        return real(self, path, *a, **k)

    monkeypatch.setattr(KBRepository, "load_entry_from_file", counting)
    try:
        _sync(world)
        assert _column(world) == VERIFIED
    finally:
        world.close()
    assert loaded == []


def test_a_kb_that_has_not_opted_in_stats_no_ledger_on_a_sync(tmp_path, monkeypatch):
    """A KB with no `meta_fields` pays nothing for this: no row carries a
    meta state, and the pass stats no ledger."""
    from pyrite.schema import meta_ledger

    world, kb = _setup(tmp_path, kb_yaml="name: kb\n")

    def no_stat(*_a, **_k):
        raise AssertionError("looked at a ledger")

    monkeypatch.setattr(meta_ledger, "ledger_state", no_stat)
    try:
        (kb / ".kb" / "meta" / "river-survey.jsonl").write_text(VECTOR["ledger"] + BOUNDARY)
        _sync(world)
        assert _column(world) == [0, 0, 0]
        states = [tuple(r) for r in world.db._raw_conn.execute("SELECT meta_state FROM entry")]
    finally:
        world.close()
    assert states == [(None,)]


def test_a_second_pass_over_the_same_kb_never_drops_the_first_ones_live_ids(tmp_path, monkeypatch):
    """Two passes over one KB on one `IndexManager` (the server's index
    worker and a request's sync): when the second ends, the first still reads
    "shared by case" from its own pass's live ids, never from the index's
    mid-pass rows (review nit 6 on 693ce60b). The second pass is run inside
    the first, at its first row write, so the interleaving is deterministic."""
    from pyrite.storage.index import IndexManager

    world, kb = _setup(tmp_path)
    manager = IndexManager(world.db, world.config)
    kb_config = world.config.get_kb("kb")
    real_write = IndexManager._write_claim
    second: list[dict] = []

    def fell_back(*_a, **_k):
        raise AssertionError("the first pass asked the index for live ids mid-pass")

    def write(self, kb_name, claim, *a, **k):
        if not second:
            second.append(self.reconcile_kb(kb_config))
            monkeypatch.setattr(self.db.backend, "entry_ids_folding_like", fell_back)
        return real_write(self, kb_name, claim, *a, **k)

    monkeypatch.setattr(IndexManager, "_write_claim", write)
    try:
        manager.reconcile_kb(kb_config, force=True)
        assert second, "the second pass ran"
        assert _column(world) == VERIFIED
    finally:
        world.close()


# --- the stamp: one function, one filter, and what it sees (#2571, #2620 nits 1, 2) ----


def test_a_row_written_through_the_service_stores_the_stamp_a_sync_computes(tmp_path, monkeypatch):
    """A service write (``KBService.update_entry``, which indexes its own row)
    stores the same ``in`` stamp a sync computes, so the next sync reads no
    entry file again. Before #2571 the service path stamped the unfiltered
    folding ids (the entry itself among them), and the next sync re-read it."""
    from pyrite.services.kb_service import KBService
    from pyrite.storage.repository import KBRepository

    world, kb = _setup(tmp_path)
    try:
        KBService(world.config, world.db).update_entry("river-survey", "kb", summary="A survey.")
        stored = json.loads(
            world.db._raw_conn.execute(
                "SELECT meta_state FROM entry WHERE id = 'river-survey'"
            ).fetchone()[0]
        )["in"]
        assert "shared:" not in stored, stored
        loaded: list[Path] = []
        real = KBRepository.load_entry_from_file

        def counting(self, path, *a, **k):
            loaded.append(Path(path))
            return real(self, path, *a, **k)

        monkeypatch.setattr(KBRepository, "load_entry_from_file", counting)
        _sync(world)
        assert loaded == []
        assert _column(world) == VERIFIED
    finally:
        world.close()


def test_a_chmod_of_the_ledger_moves_its_stamp(tmp_path):
    """A ledger made unreadable changes only its mode and ctime: the stamp
    sees it, so an incremental sync reads the ledger again (a fresh build
    would find it unreadable, unknown)."""
    from pyrite.schema.meta_ledger import ledger_state

    kb = tmp_path / "kb"
    (kb / ".kb" / "meta").mkdir(parents=True)
    ledger = kb / ".kb" / "meta" / "river-survey.jsonl"
    ledger.write_text(VECTOR["ledger"])
    before = ledger_state(kb, "river-survey.jsonl")
    stat = ledger.stat()
    os.chmod(ledger, 0o000)
    try:
        os.utime(ledger, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # mtime unchanged
        assert ledger.stat().st_mtime_ns == stat.st_mtime_ns
        assert ledger_state(kb, "river-survey.jsonl") != before
    finally:
        os.chmod(ledger, 0o644)


def test_the_meta_dir_moved_out_and_linked_back_is_unknown_after_a_sync(tmp_path):
    """`.kb/meta/` moved out of the KB and symlinked back: same inodes, same
    mtimes, but the read refuses a ledger dir that leaves the KB. The stamp
    sees the link, so an incremental sync gives the rebuild's answer."""
    world, kb = _setup(tmp_path)
    try:
        assert _column(world) == VERIFIED
        before = _unchanged_entry_file(kb)
        outside = tmp_path / "elsewhere"
        shutil.move(str(kb / ".kb" / "meta"), str(outside))
        os.symlink(outside, kb / ".kb" / "meta")
        _sync(world)
        _assert_entry_file_untouched(kb, before)
        assert _column(world) == UNKNOWN
    finally:
        world.close()
