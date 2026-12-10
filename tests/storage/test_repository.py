"""Tests for KBRepository."""

import logging
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.models import EventEntry
from pyrite.models.core_types import PersonEntry
from pyrite.services.access_policy import UNSCOPED
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository

pytestmark = pytest.mark.core  # the local smoke set; see scripts/test-affected

class TestKBRepository:
    """Tests for KBRepository."""

    @pytest.fixture
    def events_kb(self):
        """Create a temporary events KB."""
        with tempfile.TemporaryDirectory() as tmpdir:
            kb_path = Path(tmpdir)
            config = KBConfig(
                name="test-events",
                path=kb_path,
                kb_type="events",
                description="Test events KB",
            )
            yield KBRepository(config)

    @pytest.fixture
    def research_kb(self):
        """Create a temporary research KB."""
        with tempfile.TemporaryDirectory() as tmpdir:
            kb_path = Path(tmpdir)
            config = KBConfig(
                name="test-research",
                path=kb_path,
                kb_type="generic",
                description="Test research KB",
            )
            yield KBRepository(config)

    def test_save_and_load_event(self, events_kb):
        """Test saving and loading an event."""
        event = EventEntry.create(
            date="2025-01-20", title="Test Event", body="This is a test event.", importance=8
        )

        path = events_kb.save(event)
        assert path.exists()

        loaded = events_kb.load(event.id)
        assert loaded is not None
        assert loaded.title == "Test Event"
        assert loaded.date == "2025-01-20"

    def test_save_and_load_research(self, research_kb):
        """Test saving and loading a research entry."""
        import re

        entry_id = re.sub(r"[^a-z0-9]+", "-", "John Smith".lower()).strip("-")
        entry = PersonEntry(id=entry_id, title="John Smith", role="test role", importance=6)
        entry.body = "Biography of John Smith."

        path = research_kb.save(entry)
        assert path.exists()
        assert "people" in str(path)  # Should be in people subdirectory

        loaded = research_kb.load(entry.id)
        assert loaded is not None
        assert loaded.title == "John Smith"

    def test_find_file_by_frontmatter_id_when_filename_differs(self, events_kb):
        """find_file should locate entries where filename != frontmatter ID."""
        # Write a file with a filename that doesn't match the ID
        (events_kb.config.path / "adrs").mkdir(exist_ok=True)
        md = """---
type: note
id: adr-0099
title: Test ADR
---

Some content.
"""
        (events_kb.config.path / "adrs" / "0099-test-adr.md").write_text(md)

        # find_file should locate it by scanning frontmatter
        found = events_kb.find_file("adr-0099")
        assert found is not None
        assert "0099-test-adr.md" in str(found)

        # load should work too
        entry = events_kb.load("adr-0099")
        assert entry is not None
        assert entry.title == "Test ADR"

    def test_find_file_logs_warning_on_unreadable_file_during_scan(self, events_kb, caplog):
        """A file that raises during the frontmatter scan (bad YAML, bad
        encoding, etc.) should log a warning naming the file, not vanish
        silently -- the scan should still find other matching entries."""
        import logging

        bad_dir = events_kb.config.path / "adrs"
        bad_dir.mkdir(exist_ok=True)
        # Invalid YAML frontmatter (unterminated block collection) raises
        # during load_yaml, exercising the swallowed except.
        (bad_dir / "0100-bad-adr.md").write_text("---\nid: [unterminated\n---\nbody\n")

        with caplog.at_level(logging.WARNING):
            found = events_kb.find_file("nonexistent-id-xyz")

        assert found is None
        assert any("0100-bad-adr.md" in record.message for record in caplog.records)

    def test_load_preserves_frontmatter_looking_body_line(self, events_kb):
        """A body line that resembles a frontmatter field is still user content."""
        # A body line may repeat a frontmatter value without being metadata.
        md = """---
type: event
id: 2025-01-20--test-leak
date: '2025-01-20'
title: Test Leak
importance: 5
status: confirmed
---
type: event

The actual body content starts here.
"""
        (events_kb.config.path / "events").mkdir(exist_ok=True)
        (events_kb.config.path / "events" / "2025-01-20--test-leak.md").write_text(md)

        loaded = events_kb.load("2025-01-20--test-leak")
        assert loaded is not None
        assert loaded.body == "type: event\n\nThe actual body content starts here."

    def test_load_frontmatter_with_triple_dash_in_quoted_value(self, events_kb, caplog):
        """Frontmatter delimiter detection must require `---` at start of line.

        Regression: quoted values containing `---` (e.g. "Rental Property --- Chicago, IL")
        were being matched by text.find("---", 3), truncating frontmatter mid-field.
        This caused a YAML ScannerError that silently fell back to EventEntry.load,
        which uses a different (correct) regex-based parser and re-parses from scratch.
        The symptom: warnings flooded the logs on every index/health run.
        """
        md = """---
type: event
id: 2025-01-20--triple-dash-in-value
date: '2025-01-20'
title: Triple Dash Test
importance: 5
status: confirmed
key_holdings:
- "Rental Property --- Chicago, IL"
- "Another --- thing"
---

The body.
"""
        (events_kb.config.path / "events").mkdir(exist_ok=True)
        (events_kb.config.path / "events" / "2025-01-20--triple-dash-in-value.md").write_text(md)

        # Assert we do NOT hit the exception path — no warning should be logged.
        with caplog.at_level(logging.WARNING, logger="pyrite.storage.repository"):
            loaded = events_kb.load("2025-01-20--triple-dash-in-value")
        assert not any("Entry load failed" in r.message for r in caplog.records), (
            f"Should not have hit EventEntry fallback. Logs: {[r.message for r in caplog.records]}"
        )
        assert loaded is not None
        assert loaded.title == "Triple Dash Test"
        assert loaded.body.strip() == "The body."

    def test_load_preserves_body_with_colon_that_is_not_frontmatter_key(self, events_kb):
        """Body lines with colons that aren't frontmatter keys should be preserved."""
        md = """---
type: event
id: 2025-01-20--colon-body
date: '2025-01-20'
title: Colon Body
importance: 5
status: confirmed
---
Note: this line has a colon but is not a frontmatter key.

More body text.
"""
        (events_kb.config.path / "events").mkdir(exist_ok=True)
        (events_kb.config.path / "events" / "2025-01-20--colon-body.md").write_text(md)

        loaded = events_kb.load("2025-01-20--colon-body")
        assert loaded is not None
        assert loaded.body.startswith("Note:")

    def test_save_plugin_type_uses_schema_subdirectory(self):
        """Test that plugin types use subdirectory from kb.yaml schema."""
        from pyrite.utils.yaml import dump_yaml_file

        with tempfile.TemporaryDirectory() as tmpdir:
            kb_path = Path(tmpdir)
            # Write a kb.yaml with backlog_item type that has subdirectory
            kb_yaml_data = {
                "name": "test-software",
                "description": "Test software KB",
                "types": {
                    "backlog_item": {
                        "description": "Backlog item",
                        "subdirectory": "backlog",
                        "required": ["title"],
                    },
                },
            }
            dump_yaml_file(kb_yaml_data, kb_path / "kb.yaml")

            config = KBConfig(
                name="test-software",
                path=kb_path,
                kb_type="software",
                description="Test software KB",
            )

            repo = KBRepository(config)

            # Create a generic entry with entry_type "backlog_item"
            from pyrite.models.generic import GenericEntry

            entry = GenericEntry(id="test-bug-fix", title="Fix the bug")
            entry._entry_type = "backlog_item"
            entry.body = "Description of the bug fix."

            path = repo.save(entry)
            assert path.exists()
            assert "/backlog/" in str(path), f"Expected /backlog/ in path, got: {path}"

    def test_list_entries(self, events_kb):
        """Test listing all entries."""
        # Create some entries
        for i in range(3):
            event = EventEntry.create(date=f"2025-01-{10 + i:02d}", title=f"Event {i}", body="")
            events_kb.save(event)

        entries = list(events_kb.list_entries())
        assert len(entries) == 3

    def test_delete_entry(self, events_kb):
        """Test deleting an entry."""
        event = EventEntry.create(date="2025-01-20", title="To Delete", body="")
        events_kb.save(event)

        assert events_kb.exists(event.id)
        assert events_kb.delete(event.id)
        assert not events_kb.exists(event.id)



class TestIntegrationWithExistingKBs:
    """Integration tests with actual CascadeSeries KBs."""

    @pytest.fixture
    def cascade_series_path(self):
        """Path to CascadeSeries if available."""
        path = Path.home() / "CascadeSeries"
        if path.exists():
            return path
        pytest.skip("CascadeSeries not found")

    @pytest.mark.slow
    def test_index_timeline(self, cascade_series_path):
        """Test indexing the actual timeline KB."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            db = PyriteDB(db_path)

            timeline_path = cascade_series_path / "timeline" / "hugo-site" / "content" / "events"
            if not timeline_path.exists():
                pytest.skip("Timeline KB not found")

            kb_config = KBConfig(name="timeline", path=timeline_path, kb_type="events")

            config = PyriteConfig(
                knowledge_bases=[kb_config], settings=Settings(index_path=db_path)
            )

            index_mgr = IndexManager(db, config)

            # Index (may take a moment)
            count = index_mgr.index_kb("timeline")
            assert count > 0

            # Search
            results = db.search("Miller")
            assert len(results) > 0

            db.close()



class TestVecExtensionLoadFailure:
    def test_load_error_is_preserved_and_extension_loading_is_disabled(self, monkeypatch, caplog):
        import sys
        from types import ModuleType

        from pyrite.storage.connection import ConnectionMixin

        load_error = OSError("simulated sqlite-vec load failure")
        sqlite_vec = ModuleType("sqlite_vec")

        def fail_load(_connection):
            raise load_error

        sqlite_vec.load = fail_load

        class RawConnection:
            def __init__(self):
                self.extension_loading = []

            def enable_load_extension(self, enabled):
                self.extension_loading.append(enabled)
                if not enabled:
                    raise RuntimeError("simulated cleanup failure")

        class TestConnection(ConnectionMixin):
            pass

        connection = TestConnection()
        connection._raw_conn = RawConnection()
        monkeypatch.setitem(sys.modules, "sqlite_vec", sqlite_vec)

        with caplog.at_level(logging.INFO, logger="pyrite.storage.connection"):
            connection._load_extensions()

        assert connection.vec_available is False
        assert connection._raw_conn.extension_loading == [True, False]
        assert connection.vec_load_error.matches(lambda held: held is load_error)
        assert "OSError" in caplog.text
        assert str(load_error) in caplog.text

    def test_success_clears_error_and_disables_extension_loading(self, monkeypatch):
        import sys
        from types import ModuleType

        from pyrite.storage.connection import ConnectionMixin

        sqlite_vec = ModuleType("sqlite_vec")
        sqlite_vec.load = lambda _connection: None

        class RawConnection:
            def __init__(self):
                self.extension_loading = []

            def enable_load_extension(self, enabled):
                self.extension_loading.append(enabled)

        class TestConnection(ConnectionMixin):
            pass

        connection = TestConnection()
        connection._raw_conn = RawConnection()
        monkeypatch.setitem(sys.modules, "sqlite_vec", sqlite_vec)

        connection._load_extensions()

        assert connection.vec_available is True
        assert connection.vec_load_error is None
        assert connection._raw_conn.extension_loading == [True, False]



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


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

