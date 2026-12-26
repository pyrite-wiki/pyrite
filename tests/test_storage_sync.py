"""
Tests for index sync: malformed files, file-change rules, timestamp recovery, and rename retirement.
"""

import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.models import EventEntry
from pyrite.models.core_types import PersonEntry
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository
from pyrite.services.access_policy import UNSCOPED

pytestmark = pytest.mark.core  # the local smoke set; see scripts/test-affected


class TestSyncMalformedFileSummary:
    """`sync_incremental` must collect malformed-file parse failures and
    return them in a `malformed` key — not spew per-file ScannerError
    tracebacks to the log. Regression for Tier A 1080
    (bug-index-sync-scannererror-output-pollution-no-skip-for-malformed-
    or-hidden-scratch-files). The cascade-research drafts KB has ~13
    scratch files with intentionally-broken frontmatter; the noise from
    those was masking legitimate sync output.
    """

    @pytest.fixture
    def setup_with_malformed(self):
        """KB with 2 valid entries + 2 files with broken frontmatter."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            db_path = tmpdir / "index.db"
            db = PyriteDB(db_path)
            kb_path = tmpdir / "test-kb"
            kb_path.mkdir()
            kb_config = KBConfig(
                name="test-kb", path=kb_path, kb_type="events", description="Test KB"
            )
            repo = KBRepository(kb_config)
            # Two valid events
            for i in range(2):
                event = EventEntry.create(
                    date=f"2025-01-{10 + i:02d}",
                    title=f"Event {i}",
                    body=f"Body {i}.",
                )
                repo.save(event)
            # Two files with malformed frontmatter (the kind the conductor
            # was hitting in cascade-research drafts — undefined YAML
            # aliases from unquoted markdown body content).
            (kb_path / "bad-1.md").write_text(
                "---\ntitle: Bad One\n*undefined-alias\n---\n\nBody\n"
            )
            (kb_path / "bad-2.md").write_text("---\ntitle: Bad Two\n*another-undef\n---\n\nBody\n")

            config = PyriteConfig(
                knowledge_bases=[kb_config], settings=Settings(index_path=db_path)
            )
            index_mgr = IndexManager(db, config)
            yield {"db": db, "config": config, "index_mgr": index_mgr, "kb_path": kb_path}
            db.close()

    def test_sync_returns_malformed_files_in_result(self, setup_with_malformed):
        """sync_incremental's result dict carries the list of malformed
        files so the caller can render a summary instead of relying on log
        spew."""
        results = setup_with_malformed["index_mgr"].sync_incremental("test-kb")
        assert "malformed" in results, (
            f"expected 'malformed' key in sync result; got keys {list(results.keys())}"
        )
        malformed = results["malformed"]
        # Two bad files seeded.
        assert len(malformed) == 2, f"expected 2 malformed files, got {malformed}"
        # Each entry should at least name the path.
        paths = [m.get("path") if isinstance(m, dict) else str(m) for m in malformed]
        assert any("bad-1.md" in p for p in paths)
        assert any("bad-2.md" in p for p in paths)
        # Valid files still indexed.
        assert results.get("added", 0) == 2, results

    def test_sync_does_not_log_tracebacks_for_malformed_files(self, setup_with_malformed, caplog):
        """The per-file `exc_info=True` traceback spew is the bug. Logging
        a one-line warning is fine; emitting full stack traces for each
        bad file is what was polluting stderr."""
        import logging

        with caplog.at_level(logging.WARNING, logger="pyrite.storage.index"):
            setup_with_malformed["index_mgr"].sync_incremental("test-kb")

        # Look for any log record carrying exception info — that's the
        # `exc_info=True` spew we want gone for the malformed-frontmatter
        # case.
        records_with_traceback = [
            r
            for r in caplog.records
            if r.exc_info is not None
            and any(name in str(r.getMessage()) for name in ("bad-1.md", "bad-2.md"))
        ]
        assert records_with_traceback == [], (
            f"sync_incremental must not log tracebacks for malformed files; got "
            f"{[r.getMessage() for r in records_with_traceback]}"
        )


class TestSyncKbMalformedFileSummary:
    """`sync_kb` (the DB-only-KB sibling of `sync_incremental`, used by
    KBRegistryService) goes through `repo.list_entries()`, which silently
    skips unparseable files with only a log warning and no result-level
    signal at all — unlike `sync_incremental`, which already tracks a
    `malformed` list. This is the verify-after-write-on-the-index-path gap:
    a file dropped from index coverage here is invisible to any caller
    inspecting the sync result.
    """

    @pytest.fixture
    def setup_with_malformed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            db_path = tmpdir / "index.db"
            db = PyriteDB(db_path)
            kb_path = tmpdir / "test-kb"
            kb_path.mkdir()
            kb_config = KBConfig(
                name="test-kb", path=kb_path, kb_type="events", description="Test KB"
            )
            repo = KBRepository(kb_config)
            event = EventEntry.create(date="2025-01-10", title="Event 0", body="Body 0.")
            repo.save(event)
            (kb_path / "bad-1.md").write_text(
                "---\ntitle: Bad One\n*undefined-alias\n---\n\nBody\n"
            )

            config = PyriteConfig(
                knowledge_bases=[kb_config], settings=Settings(index_path=db_path)
            )
            index_mgr = IndexManager(db, config)
            yield {"db": db, "config": config, "index_mgr": index_mgr, "kb_config": kb_config}
            db.close()

    def test_sync_kb_returns_malformed_files_in_result(self, setup_with_malformed):
        results = setup_with_malformed["index_mgr"].sync_kb(setup_with_malformed["kb_config"])
        assert "malformed" in results, (
            f"expected 'malformed' key in sync_kb result; got keys {list(results.keys())}"
        )
        malformed = results["malformed"]
        assert len(malformed) == 1, f"expected 1 malformed file, got {malformed}"
        paths = [m.get("path") if isinstance(m, dict) else str(m) for m in malformed]
        assert any("bad-1.md" in p for p in paths)
        assert results.get("added", 0) == 1, results


class TestParseIndexedAt:
    """Tests for _parse_indexed_at() helper in index.py."""

    def test_parse_naive_utc(self):
        """Naive datetime (from SQLite CURRENT_TIMESTAMP) → UTC-aware."""
        from datetime import UTC

        from pyrite.storage.index import _parse_indexed_at

        result = _parse_indexed_at("2026-02-25 12:00:00")
        assert result.tzinfo is not None
        assert result.tzinfo == UTC
        assert result.hour == 12

    def test_parse_with_z_suffix(self):
        """ISO format with Z suffix → UTC-aware."""
        from datetime import UTC

        from pyrite.storage.index import _parse_indexed_at

        result = _parse_indexed_at("2026-02-25T12:00:00Z")
        assert result.tzinfo is not None
        assert result.year == 2026
        assert result.month == 2

    def test_parse_with_offset(self):
        """ISO format with +00:00 offset → UTC-aware."""
        from pyrite.storage.index import _parse_indexed_at

        result = _parse_indexed_at("2026-02-25T12:00:00+00:00")
        assert result.tzinfo is not None
        assert result.hour == 12


class TestFileChangedRule:
    """The reconcile's staleness rule, `_file_changed` (ADR-0038 decision 4):
    the recorded mtime or size differs. It replaced `_is_stale` (file mtime
    newer than `indexed_at`), which missed an edit that kept the mtime (#495)."""

    def test_unchanged_stat_is_not_changed(self, tmp_path):
        from pyrite.storage.index import _file_changed

        f = tmp_path / "test.md"
        f.write_text("hello")
        st = f.stat()
        assert (
            _file_changed({"file_mtime_ns": st.st_mtime_ns, "file_size": st.st_size}, st) is False
        )

    def test_a_different_mtime_or_size_is_changed(self, tmp_path):
        from pyrite.storage.index import _file_changed

        f = tmp_path / "test.md"
        f.write_text("hello")
        st = f.stat()
        assert _file_changed({"file_mtime_ns": st.st_mtime_ns - 1, "file_size": st.st_size}, st)
        assert _file_changed({"file_mtime_ns": st.st_mtime_ns, "file_size": st.st_size + 1}, st)

    def test_a_row_without_a_recorded_stat_is_changed(self, tmp_path):
        """Rows indexed before v27 are read once, then recorded."""
        from pyrite.storage.index import _file_changed

        f = tmp_path / "test.md"
        f.write_text("hello")
        assert _file_changed({"file_mtime_ns": None, "file_size": None}, f.stat())


class TestSyncRecoversFromBrokenTimestamp:
    """Regression: sync_incremental must reindex entries whose stored
    `indexed_at` is the literal 'CURRENT_TIMESTAMP' string.

    Without the fix, `_parse_indexed_at('CURRENT_TIMESTAMP')` returned
    `datetime.now(UTC)`, which made `_is_stale` always return False for
    those rows. They were permanently skipped by sync, which is exactly
    the user-visible bug: edit-frontmatter + sync reported Updated:0.
    """

    def test_sync_reindexes_broken_timestamp_row(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            db_path = tmpdir / "index.db"
            kb_path = tmpdir / "kb"
            kb_path.mkdir()

            db = PyriteDB(db_path)
            kb_config = KBConfig(
                name="test-kb", path=kb_path, kb_type="generic", description="Test KB"
            )
            config = PyriteConfig(
                knowledge_bases=[kb_config], settings=Settings(index_path=db_path)
            )

            # Create a markdown file on disk.
            md_file = kb_path / "entry-a.md"
            md_file.write_text(
                "---\nid: entry-a\ntype: note\ntitle: Initial Title\n---\n\nOriginal body.\n"
            )

            # First index pass — the row gets inserted normally.
            index_mgr = IndexManager(db, config)
            index_mgr.index_all()

            # Simulate the corrupt state: rewrite indexed_at to the literal
            # 'CURRENT_TIMESTAMP' string, as the historical buggy INSERT path
            # did. This mirrors what `select * from entry` shows for the 78
            # affected rows on the live pyrite DB.
            db._raw_conn.execute(
                "UPDATE entry SET indexed_at = 'CURRENT_TIMESTAMP' WHERE id = ?",
                ("entry-a",),
            )
            db._raw_conn.commit()

            # Modify the file on disk (simulating a direct editor/script edit).
            md_file.write_text(
                "---\nid: entry-a\ntype: note\ntitle: Updated Title\n---\n\nNew body.\n"
            )

            # Sync. The corrupt row must be detected as stale and reindexed.
            results = index_mgr.sync_incremental("test-kb")
            assert results["updated"] >= 1, (
                f"Expected sync to reindex the broken-timestamp row, got {results}"
            )

            # Title should now reflect the on-disk change.
            row = db._raw_conn.execute(
                "SELECT title, indexed_at FROM entry WHERE id = ?",
                ("entry-a",),
            ).fetchone()
            assert row[0] == "Updated Title", (
                "Expected reindex to pick up 'Updated Title' from the modified file"
            )
            assert row[1] != "CURRENT_TIMESTAMP", (
                "After reindex, indexed_at must be a real timestamp, not the literal"
            )

            db.close()


class TestSyncIncrementalRetiresTheOldIdWhenAFileIsRenamedInPlace:
    """#391 cold read round 2: a rename that keeps the file's PATH fixed
    (a `file_pattern` type with no `{id}`/`{slug}` placeholder, e.g. the
    software-kb `adr` type's `{adr_number:04d}-{title}.md`) changes the
    frontmatter `id:` without moving the file. `sync_incremental`'s
    "known file" branch keyed its `seen_ids` bookkeeping off the file's
    PATH, so the id it read from the index at that path (the OLD, stale
    id) was marked "seen" regardless of what the file's frontmatter says
    now -- the old id survived forever as a duplicate row pointing at the
    same, now-renamed file, alongside the file's real, current id.
    """

    def test_sync_removes_the_stale_id_and_keeps_only_the_current_one(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            db_path = tmpdir / "index.db"
            kb_path = tmpdir / "kb"
            kb_path.mkdir()

            db = PyriteDB(db_path)
            kb_config = KBConfig(
                name="test-kb", path=kb_path, kb_type="generic", description="Test KB"
            )
            config = PyriteConfig(
                knowledge_bases=[kb_config], settings=Settings(index_path=db_path)
            )

            md_file = kb_path / "entry-a.md"
            md_file.write_text("---\nid: entry-a\ntype: note\ntitle: Original\n---\n\nBody.\n")

            index_mgr = IndexManager(db, config)
            index_mgr.index_all()
            assert db.get_entry("entry-a", "test-kb") is not None

            # Simulate a rename that keeps the SAME file path (the `adr`
            # file_pattern scenario): only the frontmatter id changes.
            md_file.write_text("---\nid: entry-b\ntype: note\ntitle: Original\n---\n\nBody.\n")

            results = index_mgr.sync_incremental("test-kb")

            assert db.get_entry("entry-b", "test-kb") is not None, (
                f"the renamed id must be indexed: {results}"
            )
            assert db.get_entry("entry-a", "test-kb") is None, (
                "the stale old id must not survive as a duplicate row "
                f"pointing at the same file: {results}"
            )
            assert results["removed"] >= 1, results

            db.close()


class TestSyncIncrementalRetireIsPerFile:
    """#391 cold read round 3 item 2(a): round 2's fix retired the old id
    unconditionally (`self.remove_entry(entry_id, kb.name)`) without checking
    that its row still pointed at the file being processed. Two files that
    SWAP ids in one sync pass exposed this: by the time the second file is
    processed, the first file's own re-index may already have re-claimed the
    id the second file used to hold, and the unconditional remove deleted
    that fresh, correct row instead of a genuinely stale one -- ending with
    `{x: None, y: a.md}` where dev ends with `{x: b.md, y: a.md}`. The fix
    reads the old id's row live and only retires it if it still points at
    THIS file; if some other file already reclaimed it this pass, that
    write wins.
    """

    def _env(self, tmp_path):
        db_path = tmp_path / "index.db"
        kb_path = tmp_path / "kb"
        kb_path.mkdir()
        db = PyriteDB(db_path)
        kb_config = KBConfig(name="test-kb", path=kb_path, kb_type="generic")
        config = PyriteConfig(knowledge_bases=[kb_config], settings=Settings(index_path=db_path))
        return db, kb_path, IndexManager(db, config)

    @pytest.mark.control(
        reason="dev never attempts to remove an id-changed row at all (no "
        "such branch exists there) -- in a swap, BOTH ids stay in use by "
        "some file, so plain index_entry rewrites naturally land each id at "
        "its new path with nothing to remove. Round 2's own unconditional "
        "remove_entry was the novel bug this scenario exposes; dev was "
        "already correct here by construction, not by having solved this."
    )
    def test_two_files_swapping_ids_end_up_like_dev(self, tmp_path):
        db, kb_path, index_mgr = self._env(tmp_path)
        try:
            a_file = kb_path / "a.md"
            b_file = kb_path / "b.md"
            a_file.write_text("---\nid: x\ntype: note\ntitle: A\n---\n\nBody A.\n")
            b_file.write_text("---\nid: y\ntype: note\ntitle: B\n---\n\nBody B.\n")
            index_mgr.index_all()

            # Swap: a.md takes y, b.md takes x.
            a_file.write_text("---\nid: y\ntype: note\ntitle: A\n---\n\nBody A.\n")
            b_file.write_text("---\nid: x\ntype: note\ntitle: B\n---\n\nBody B.\n")

            results = index_mgr.sync_incremental("test-kb")

            x_row = db.get_entry("x", "test-kb")
            y_row = db.get_entry("y", "test-kb")
            assert x_row is not None and x_row["file_path"] == str(b_file), (
                f"x must resolve to b.md, like dev: {results}"
            )
            assert y_row is not None and y_row["file_path"] == str(a_file), (
                f"y must resolve to a.md, like dev: {results}"
            )
        finally:
            db.close()

    @pytest.mark.control(
        reason="same as test_two_files_swapping_ids_end_up_like_dev: both x "
        "and z stay claimed by some file, so dev's plain index_entry writes "
        "already land the right rows without ever attempting a removal"
    )
    def test_a_new_file_takes_an_id_while_the_old_file_changes_to_another(self, tmp_path):
        """a.md (id x) changes to id z; a brand-new c.md takes id x. Neither
        the new claim on x nor a's fresh row for z may be lost, whichever
        order the sync happens to visit the two files in."""
        db, kb_path, index_mgr = self._env(tmp_path)
        try:
            a_file = kb_path / "a.md"
            a_file.write_text("---\nid: x\ntype: note\ntitle: A\n---\n\nBody A.\n")
            index_mgr.index_all()

            a_file.write_text("---\nid: z\ntype: note\ntitle: A\n---\n\nBody A.\n")
            c_file = kb_path / "c.md"
            c_file.write_text("---\nid: x\ntype: note\ntitle: C\n---\n\nBody C.\n")

            results = index_mgr.sync_incremental("test-kb")

            x_row = db.get_entry("x", "test-kb")
            z_row = db.get_entry("z", "test-kb")
            assert x_row is not None and x_row["file_path"] == str(c_file), (
                f"x must resolve to the new file c.md, like dev: {results}"
            )
            assert z_row is not None and z_row["file_path"] == str(a_file), (
                f"z must resolve to a.md, like dev: {results}"
            )
        finally:
            db.close()
