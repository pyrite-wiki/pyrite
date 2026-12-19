"""
Tests for IndexManager indexing, staleness, health checks, incremental sync, and timestamps.
"""

import logging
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


class TestIndexManager:
    """Tests for IndexManager."""

    @pytest.fixture
    def setup(self):
        """Create temporary DB and KB for indexing tests."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # resolve(): on macOS the temp dir is under /var, a symlink to /private/var;
            # the index stores the resolved path, so tests that look a file up by
            # the path they built must build it resolved (#893).
            tmpdir = Path(tmpdir).resolve()

            # Create DB
            db_path = tmpdir / "index.db"
            db = PyriteDB(db_path)

            # Create KB directory with some entries
            kb_path = tmpdir / "test-kb"
            kb_path.mkdir()

            kb_config = KBConfig(
                name="test-kb", path=kb_path, kb_type="events", description="Test KB"
            )

            # Create some entries
            repo = KBRepository(kb_config)
            for i in range(5):
                event = EventEntry.create(
                    date=f"2025-01-{10 + i:02d}",
                    title=f"Event {i}",
                    body=f"Body content for event {i}.",
                    importance=5 + i,
                )
                event.tags = ["test", f"tag-{i}"]
                repo.save(event)

            # Create config
            config = PyriteConfig(
                knowledge_bases=[kb_config], settings=Settings(index_path=db_path)
            )

            index_mgr = IndexManager(db, config)

            yield {"db": db, "config": config, "index_mgr": index_mgr, "kb_path": kb_path}

            db.close()

    def test_index_kb(self, setup):
        """Test indexing a KB."""
        count = setup["index_mgr"].index_kb("test-kb")
        assert count == 5

        # Verify in database
        stats = setup["db"].get_kb_stats("test-kb")
        assert stats["entry_count"] == 5

    def test_search_after_index(self, setup):
        """Test searching after indexing."""
        setup["index_mgr"].index_kb("test-kb")

        results = setup["db"].search("Event")
        assert len(results) == 5

        results = setup["db"].search("event 2")
        assert len(results) >= 1

    def test_index_stats(self, setup):
        """Test getting index statistics."""
        setup["index_mgr"].index_kb("test-kb")

        stats = setup["index_mgr"].get_index_stats()
        assert stats["total_entries"] == 5
        assert "test-kb" in stats["kbs"]

    def test_check_staleness_clean_after_index(self, setup):
        """A freshly indexed KB reports no staleness.

        check_staleness() is the cheap (no per-entry parse) probe the search
        path uses to warn when the index is behind the files on disk
        (search-stale-index-silent).
        """
        setup["index_mgr"].index_kb("test-kb")

        stale = setup["index_mgr"].check_staleness()
        assert stale == [], f"freshly indexed KB should be clean, got {stale}"

    def test_check_staleness_detects_modified_file(self, setup):
        """A file modified after indexing makes its KB report stale."""
        import os
        import time

        setup["index_mgr"].index_kb("test-kb")
        assert setup["index_mgr"].check_staleness() == []

        # Touch a file so its mtime is newer than the index timestamp.
        kb_path = setup["kb_path"]
        target = next(kb_path.rglob("*.md"))
        future = time.time() + 60
        os.utime(target, (future, future))

        stale = setup["index_mgr"].check_staleness()
        assert len(stale) == 1
        assert stale[0]["kb"] == "test-kb"

    def test_check_staleness_detects_new_file(self, setup):
        """A brand-new unindexed file makes its KB report stale."""
        setup["index_mgr"].index_kb("test-kb")
        assert setup["index_mgr"].check_staleness() == []

        repo = KBRepository(setup["config"].get_kb("test-kb"))
        repo.save(EventEntry.create(date="2025-02-01", title="Later Event", body="new"))

        stale = setup["index_mgr"].check_staleness()
        assert len(stale) == 1
        assert stale[0]["kb"] == "test-kb"

    def test_sync_verify_reindexes_same_size_edit_with_restored_mtime(self, setup):
        """Verify catches edits whose size and restored mtime both match."""
        import os

        index_mgr = setup["index_mgr"]
        index_mgr.index_kb("test-kb")
        target = sorted(setup["kb_path"].rglob("*.md"))[0]
        before = target.stat()
        original = target.read_bytes()
        marker = b"title: Event "
        offset = original.index(marker) + len(marker)
        changed = original[:offset] + b"X" + original[offset + 1 :]
        assert len(changed) == len(original)

        target.write_bytes(changed)
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = target.stat()
        assert after.st_size == before.st_size
        assert after.st_mtime_ns == before.st_mtime_ns

        ordinary_sync = index_mgr.sync_incremental("test-kb")
        assert ordinary_sync["updated"] == 0

        verified_sync = index_mgr.sync_incremental("test-kb", verify=True)
        assert verified_sync["updated"] == 1

        row = (
            setup["db"]
            ._raw_conn.execute(
                "SELECT title FROM entry WHERE file_path = ?",
                (str(target),),
            )
            .fetchone()
        )
        assert row[0] == "Event X"

    def test_sync_verify_keeps_index_when_file_cannot_be_read(self, setup, monkeypatch):
        """An unavailable verification read must not retire a known index row."""
        from pyrite.storage import index as index_module

        index_mgr = setup["index_mgr"]
        index_mgr.index_kb("test-kb")
        target = sorted(setup["kb_path"].rglob("*.md"))[0]
        original_hash = index_module._hash_file

        def unavailable_hash(path, root):
            if path == target:
                return None
            return original_hash(path, root)

        original_load = KBRepository.load_entry_from_file

        def unavailable_load(repo, path):
            if path == target:
                raise PermissionError("simulated unreadable file")
            return original_load(repo, path)

        monkeypatch.setattr(index_module, "_hash_file", unavailable_hash)
        monkeypatch.setattr(KBRepository, "load_entry_from_file", unavailable_load)

        results = index_mgr.sync_incremental("test-kb", verify=True)
        row = (
            setup["db"]
            ._raw_conn.execute(
                "SELECT id FROM entry WHERE file_path = ?",
                (str(target),),
            )
            .fetchone()
        )

        assert row is not None
        assert results["removed"] == 0
        assert any(
            item["path"] == str(target) and "hash" in item["error"].lower()
            for item in results["malformed"]
        )

    def test_check_health_detects_same_second_content_edit(self, setup):
        """A file edited without its mtime advancing (same-second double
        edit, or a filesystem with coarse mtime resolution) must still show
        up in check_health(). mtime-only comparison (stale_entries) misses
        this; content-hash comparison (content_changed) catches it because
        the on-disk hash no longer matches the hash recorded at index time.

        check_staleness() intentionally stays mtime-only (cheap, safe on
        every search call); hash comparison lives in check_health() instead,
        which already reads every file's bytes per entry."""
        setup["index_mgr"].index_kb("test-kb")
        clean = setup["index_mgr"].check_health()
        assert clean["stale_entries"] == []
        assert clean["content_changed"] == []

        kb_path = setup["kb_path"]
        target = next(kb_path.rglob("*.md"))
        original_mtime = target.stat().st_mtime

        content = target.read_text()
        target.write_text(content + "\nEdited without advancing mtime.\n")
        import os

        os.utime(target, (original_mtime, original_mtime))
        assert target.stat().st_mtime == original_mtime

        health = setup["index_mgr"].check_health()
        # Since ADR-0038 step 2 the stat rule is mtime OR size, so the size
        # change makes this stale too; the hash check stays the backstop for a
        # same-size edit that keeps the mtime.
        assert [e["id"] for e in health["stale_entries"]] == [
            e["id"] for e in health["content_changed"]
        ]
        assert len(health["content_changed"]) == 1, (
            "content changed but mtime did not advance — hash comparison "
            "must still catch it, mtime-only comparison cannot"
        )
        assert health["content_changed"][0]["kb"] == "test-kb"

    def test_check_health_does_not_call_malformed_file_missing(self, setup):
        setup["index_mgr"].index_kb("test-kb")
        target = next(setup["kb_path"].rglob("*.md"))
        target.write_text('---\ntitle: "unterminated\n---\n', encoding="utf-8")

        health = setup["index_mgr"].check_health()

        assert health["missing_files"] == []
        # KBConfig resolves its path, so reported paths are resolved; the
        # fixture's tmp path may sit under a symlink (/var -> /private/var).
        assert [item["path"] for item in health["malformed_frontmatter"]] == [str(target.resolve())]

    def test_check_health_reports_only_deleted_file_as_missing(self, setup):
        setup["index_mgr"].index_kb("test-kb")
        malformed, deleted = list(setup["kb_path"].rglob("*.md"))[:2]
        malformed.write_text('---\ntitle: "unterminated\n---\n', encoding="utf-8")
        deleted.unlink()

        health = setup["index_mgr"].check_health()

        assert [item["path"] for item in health["missing_files"]] == [str(deleted.resolve())]
        assert [item["path"] for item in health["malformed_frontmatter"]] == [
            str(malformed.resolve())
        ]

    def test_check_health_names_the_right_files_under_a_symlinked_kb_path(self, tmp_path):
        """A KB configured through a symlink (as /var -> /private/var on macOS)
        reports each file once, in the right list, by its resolved path."""
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "link"
        link.symlink_to(real, target_is_directory=True)
        kb_config = KBConfig(name="sym-kb", path=link / "kb", kb_type="events", description="")
        kb_config.path.mkdir()
        repo = KBRepository(kb_config)
        for i in range(3):
            repo.save(EventEntry.create(date=f"2025-01-{10 + i:02d}", title=f"E {i}", body="b"))
        db_path = tmp_path / "index.db"
        db = PyriteDB(db_path)
        config = PyriteConfig(knowledge_bases=[kb_config], settings=Settings(index_path=db_path))
        mgr = IndexManager(db, config)
        try:
            mgr.index_kb("sym-kb")
            malformed, deleted, _ = sorted(kb_config.path.rglob("*.md"))
            malformed.write_text('---\ntitle: "unterminated\n---\n', encoding="utf-8")
            deleted.unlink()

            health = mgr.check_health()

            assert [i["path"] for i in health["missing_files"]] == [str(deleted)]
            assert [i["path"] for i in health["malformed_frontmatter"]] == [str(malformed)]
            assert Path(health["missing_files"][0]["path"]).name == deleted.name
            assert Path(health["malformed_frontmatter"][0]["path"]).name == malformed.name
            assert not str(deleted).startswith(str(link))  # the symlink was resolved away
        finally:
            db.close()

    def test_check_health_does_not_call_unreadable_file_missing(self, setup, monkeypatch):
        setup["index_mgr"].index_kb("test-kb")
        target = next(setup["kb_path"].rglob("*.md"))
        load_entry = KBRepository._load_entry

        def fail_to_load(self, file_path):
            if file_path == target:
                raise OSError("test read failure")
            return load_entry(self, file_path)

        monkeypatch.setattr(KBRepository, "_load_entry", fail_to_load)

        health = setup["index_mgr"].check_health()

        assert health["missing_files"] == []

    def test_incremental_sync(self, setup):
        """Test incremental sync."""
        # Initial index
        setup["index_mgr"].index_kb("test-kb")

        # Add a new entry
        repo = KBRepository(setup["config"].get_kb("test-kb"))
        new_event = EventEntry.create(date="2025-01-25", title="New Event", body="New event body.")
        repo.save(new_event)

        # Sync
        results = setup["index_mgr"].sync_incremental("test-kb")
        assert results["added"] == 1
        assert results["updated"] == 0
        assert results["removed"] == 0

    def test_references_field_creates_cross_kb_links(self, setup):
        """References in frontmatter should create cross-KB links during indexing."""
        # Create an entry with references to another KB
        kb_path = setup["kb_path"]
        md = """---
type: note
id: article-1
title: My Article
references:
  - other-kb:target-event-1
  - other-kb:target-event-2
  - same-kb-target
---

Article body referencing events.
"""
        (kb_path / "article-1.md").write_text(md)

        setup["index_mgr"].index_kb("test-kb")

        # Check that links were created
        entry = setup["db"].get_entry("article-1", "test-kb")
        assert entry is not None

        # Get outlinks for this entry
        outlinks = setup["db"].get_outlinks("article-1", "test-kb", readable_kbs=UNSCOPED)
        target_ids = {ol["id"] for ol in outlinks}

        assert "target-event-1" in target_ids, (
            f"Expected target-event-1 in outlinks, got {target_ids}"
        )
        assert "target-event-2" in target_ids, (
            f"Expected target-event-2 in outlinks, got {target_ids}"
        )
        assert "same-kb-target" in target_ids, (
            f"Expected same-kb-target in outlinks, got {target_ids}"
        )

    def test_references_extraction_logs_warning_when_to_frontmatter_raises(self, setup, caplog):
        """fail-open-exception-sweep site #4: `_entry_to_dict` calls
        `to_frontmatter()` a second time (as a fallback to recover the
        `references` frontmatter field, since typed entries like
        EventEntry don't preserve unknown frontmatter keys in
        `.metadata` the way GenericEntry does), wrapped in a bare
        `except Exception: pass`. If THIS SECOND call raises, the
        entry's cross-KB `references` links are silently dropped from
        indexing with zero trace -- the recall-bug class named in the
        ticket. The failure must be logged at warning, not swallowed.

        Note: to_frontmatter() is also called earlier in _entry_to_dict
        for metadata extraction (already correctly logs+falls back on
        failure) -- side_effect lets that first call succeed normally
        and only the second (references-extraction) call fail, so this
        test isolates the specific site the ticket names."""
        kb_path = setup["kb_path"]
        target = next(kb_path.rglob("*.md"))
        entry = KBRepository(setup["config"].get_kb("test-kb"))._load_entry(target)

        real_to_frontmatter = entry.to_frontmatter
        call_count = {"n": 0}

        def _fail_second_call():
            call_count["n"] += 1
            if call_count["n"] == 1:
                return real_to_frontmatter()
            raise RuntimeError("simulated to_frontmatter crash on references lookup")

        entry.to_frontmatter = _fail_second_call

        with caplog.at_level(logging.WARNING, logger="pyrite.storage.index"):
            data = setup["index_mgr"]._entry_to_dict(entry, "test-kb", target)

        assert call_count["n"] == 2, (
            "expected to_frontmatter() called twice (metadata extraction, "
            f"then references fallback); got {call_count['n']} calls"
        )
        # The entry itself must still be indexed (degraded, not blocked) --
        # only the references extraction is affected.
        assert data["id"] == entry.id

        # The first to_frontmatter() call (metadata extraction) succeeded,
        # so its own warning path does not fire -- the only warning
        # expected here is from the second (references-extraction) call.
        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert warnings, (
            "expected a warning-level log when to_frontmatter() raises during "
            f"references extraction; got {[(r.levelname, r.getMessage()) for r in caplog.records]}"
        )

    def test_check_health_no_false_stale(self, setup):
        """Health check should not report entries as stale immediately after indexing.

        Regression test for timezone mismatch: check_health() compared file mtime
        (local time) with indexed_at (UTC), causing false positives in timezones
        with positive UTC offsets.
        """
        setup["index_mgr"].index_kb("test-kb")

        health = setup["index_mgr"].check_health()
        assert health["stale_entries"] == [], (
            f"Expected no stale entries immediately after indexing, got: {health['stale_entries']}"
        )
        assert health["missing_files"] == []
        assert health["unindexed_files"] == []


class TestIndexedAtOnInsert:
    """Regression: `upsert_entry` INSERT path must write a real timestamp
    into `indexed_at`, never the literal string 'CURRENT_TIMESTAMP'.

    Bug history: `models.py` declared
    `indexed_at = Column(String, server_default="CURRENT_TIMESTAMP")`.
    Under some SQLAlchemy+SQLite combos the string-form server_default is
    stored as the literal `"CURRENT_TIMESTAMP"` instead of being evaluated
    as SQL. Combined with `_parse_indexed_at`'s old fallback (which mapped
    the literal to `datetime.now()`), this broke `sync_incremental`: the
    staleness check always saw `now() > file_mtime` and skipped the row
    forever.

    Fix: the INSERT branch in `_upsert_entry_main` sets `indexed_at`
    explicitly, so the broken default is never reached.
    """

    @pytest.fixture
    def db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db = PyriteDB(Path(tmpdir) / "index.db")
            db.register_kb("test-kb", "generic", "/tmp/test", "")
            yield db
            db.close()

    def test_fresh_insert_sets_real_timestamp(self, db):
        db.upsert_entry(
            {
                "id": "new-entry",
                "kb_name": "test-kb",
                "entry_type": "note",
                "title": "Test",
                "body": "Body",
            }
        )
        row = db._raw_conn.execute(
            "SELECT indexed_at FROM entry WHERE id = ? AND kb_name = ?",
            ("new-entry", "test-kb"),
        ).fetchone()
        assert row is not None
        indexed_at = row[0]
        assert indexed_at != "CURRENT_TIMESTAMP", (
            "indexed_at should be an actual timestamp, not the literal SQL default"
        )
        # Should parse without the fallback branch firing.
        from pyrite.storage.index import _parse_indexed_at

        parsed = _parse_indexed_at(indexed_at)
        assert parsed.year >= 2026


class TestServerDefaultCurrentTimestampIsSql:
    """Regression: `server_default="CURRENT_TIMESTAMP"` (a plain string) is
    emitted by SQLAlchemy as the quoted literal `DEFAULT 'CURRENT_TIMESTAMP'`,
    so a row that omits the column stored the text, not a timestamp (#1304).
    Every such column now wraps the default in `text()`, which emits the SQL
    function; readers still tolerate rows written before the fix."""

    @pytest.fixture
    def indexed_kb(self, tmp_path):
        root = tmp_path / "kb"
        root.mkdir()
        (root / "target.md").write_text(
            """---
id: target
title: Target
type: note
---
""",
            encoding="utf-8",
        )
        (root / "source.md").write_text(
            """---
id: source
title: Source
type: note
---
[[target]]
""",
            encoding="utf-8",
        )
        config = PyriteConfig(
            knowledge_bases=[KBConfig(name="kb", path=root)],
            settings=Settings(index_path=tmp_path / "index.db"),
        )
        db = PyriteDB(config.settings.index_path)
        try:
            IndexManager(db, config).sync_kb(config.knowledge_bases[0])
            yield db
        finally:
            db.close()

    def test_no_table_compiles_a_quoted_current_timestamp_default(self):
        from sqlalchemy.dialects import sqlite
        from sqlalchemy.schema import CreateTable

        import pyrite.storage.models as models

        checked = 0
        for table in models.Base.metadata.sorted_tables:
            ddl = str(CreateTable(table).compile(dialect=sqlite.dialect())).upper()
            assert "DEFAULT 'CURRENT_TIMESTAMP'" not in ddl, (
                f"table {table.name} still carries the quoted literal default"
            )
            if "DEFAULT CURRENT_TIMESTAMP" in ddl:
                checked += 1
        assert checked > 0, "expected at least one CURRENT_TIMESTAMP default"

    def test_link_row_written_by_the_indexer_stores_a_timestamp(self, indexed_kb):
        from datetime import datetime

        rows = indexed_kb.execute_sql("SELECT created_at FROM link WHERE source_id = 'source'")
        assert len(rows) == 1, rows
        created_at = rows[0]["created_at"]
        assert created_at != "CURRENT_TIMESTAMP", (
            "created_at should be evaluated SQL, not the literal default"
        )
        parsed = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S")
        assert parsed.year >= 2024, created_at
