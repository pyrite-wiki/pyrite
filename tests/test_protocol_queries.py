"""Tests for protocol-aware cross-type queries (ADR-0017)."""

import tempfile
from pathlib import Path

import pytest

from pyrite.storage.database import PyriteDB


@pytest.fixture
def db():
    """Create a temporary database with protocol-column entries."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        db = PyriteDB(db_path)
        db.register_kb("kb-a", "generic", "/tmp/a", "KB A")
        db.register_kb("kb-b", "generic", "/tmp/b", "KB B")

        # Task entry: assigned, with due_date, status, priority
        db.upsert_entry(
            {
                "id": "task-1",
                "kb_name": "kb-a",
                "entry_type": "task",
                "title": "Investigate leads",
                "body": "",
                "assignee": "agent:alpha",
                "status": "in_progress",
                "due_date": "2026-02-01",
                "priority": "high",
                "tags": [],
                "sources": [],
                "links": [],
            }
        )
        # Task in different KB, same assignee, done
        db.upsert_entry(
            {
                "id": "task-2",
                "kb_name": "kb-b",
                "entry_type": "task",
                "title": "Write report",
                "body": "",
                "assignee": "agent:alpha",
                "status": "done",
                "due_date": "2026-03-01",
                "tags": [],
                "sources": [],
                "links": [],
            }
        )
        # Event entry: has location, status
        db.upsert_entry(
            {
                "id": "event-1",
                "kb_name": "kb-a",
                "entry_type": "event",
                "title": "Board meeting",
                "body": "",
                "status": "confirmed",
                "location": "New York City Hall",
                "date": "2026-01-15",
                "tags": [],
                "sources": [],
                "links": [],
            }
        )
        # Backlog item: assigned, open, with location
        db.upsert_entry(
            {
                "id": "backlog-1",
                "kb_name": "kb-b",
                "entry_type": "backlog_item",
                "title": "Fix login bug",
                "body": "",
                "assignee": "bob",
                "status": "open",
                "location": "New York office",
                "due_date": "2026-01-15",
                "tags": [],
                "sources": [],
                "links": [],
            }
        )
        # Entry with no due_date (should not appear in overdue)
        db.upsert_entry(
            {
                "id": "note-1",
                "kb_name": "kb-a",
                "entry_type": "note",
                "title": "Random note",
                "body": "",
                "tags": [],
                "sources": [],
                "links": [],
            }
        )

        yield db
        db.close()


class TestFindByAssignee:
    def test_find_all_for_assignee(self, db):
        rows = db.find_by_assignee("agent:alpha")
        assert len(rows) == 2
        titles = {r["title"] for r in rows}
        assert titles == {"Investigate leads", "Write report"}

    def test_filter_by_kb(self, db):
        rows = db.find_by_assignee("agent:alpha", kb_name="kb-a")
        assert len(rows) == 1
        assert rows[0]["title"] == "Investigate leads"

    def test_filter_by_status(self, db):
        rows = db.find_by_assignee("agent:alpha", status="done")
        assert len(rows) == 1
        assert rows[0]["title"] == "Write report"

    def test_no_results(self, db):
        rows = db.find_by_assignee("nobody")
        assert rows == []


class TestFindOverdue:
    def test_find_overdue_default(self, db):
        # as_of defaults to today (2026-03-03), so anything before that is overdue
        rows = db.find_overdue()
        # task-1 (due 2026-02-01, in_progress) and backlog-1 (due 2026-01-15, open)
        titles = {r["title"] for r in rows}
        assert "Investigate leads" in titles
        assert "Fix login bug" in titles
        # task-2 is done, should NOT appear even though due_date < today
        assert "Write report" not in titles

    def test_find_overdue_as_of(self, db):
        # Only things due before 2026-01-20
        rows = db.find_overdue(as_of="2026-01-20")
        assert len(rows) == 1
        assert rows[0]["title"] == "Fix login bug"

    def test_find_overdue_with_kb(self, db):
        rows = db.find_overdue(kb_name="kb-a")
        titles = {r["title"] for r in rows}
        assert "Investigate leads" in titles
        assert "Fix login bug" not in titles


class TestFindByStatus:
    def test_find_by_status(self, db):
        rows = db.find_by_status("confirmed")
        assert len(rows) == 1
        assert rows[0]["title"] == "Board meeting"

    def test_find_by_status_with_type(self, db):
        rows = db.find_by_status("open", entry_type="backlog_item")
        assert len(rows) == 1
        assert rows[0]["title"] == "Fix login bug"

    def test_find_by_status_cross_type(self, db):
        # "in_progress" only task-1
        rows = db.find_by_status("in_progress")
        assert len(rows) == 1
        assert rows[0]["title"] == "Investigate leads"


class TestFindByLocation:
    def test_find_by_location_substring(self, db):
        rows = db.find_by_location("New York")
        assert len(rows) == 2
        titles = {r["title"] for r in rows}
        assert titles == {"Board meeting", "Fix login bug"}

    def test_find_by_location_exact(self, db):
        rows = db.find_by_location("City Hall")
        assert len(rows) == 1
        assert rows[0]["title"] == "Board meeting"

    def test_find_by_location_with_kb(self, db):
        rows = db.find_by_location("New York", kb_name="kb-b")
        assert len(rows) == 1
        assert rows[0]["title"] == "Fix login bug"

    def test_no_results(self, db):
        rows = db.find_by_location("Tokyo")
        assert rows == []


class TestFindersNarrowToKbNames:
    """#223: the four protocol finders narrow in SQL, not after ``LIMIT``.

    Post-filtering a page SQL has already cut can hand a scoped caller a
    short one: unreadable rows fill the limit and are dropped, so readable
    rows below them never arrive. The clause is the shared one -- a readable
    set narrows, an empty set matches nothing, and ``None`` is unchanged
    (the tests above cover that case).
    """

    def test_scope_is_applied_before_pagination(self, db):
        # The earliest overdue entry belongs to kb-b. It must not take the
        # only place on kb-a's first page or count towards its offset.
        page = {"as_of": "2026-04-01", "kb_names": {"kb-a"}, "limit": 1}
        assert [row["id"] for row in db.find_overdue(**page)] == ["task-1"]
        assert db.find_overdue(**page, offset=1) == []
        assert db.find_overdue(**page, kb_name="kb-b") == []

    @pytest.mark.parametrize(
        ("finder", "args"),
        [
            ("find_by_assignee", {"assignee": "agent:alpha"}),
            ("find_overdue", {}),
            ("find_by_status", {"status": "in_progress"}),
            ("find_by_location", {"location": "New York"}),
        ],
    )
    def test_a_readable_set_narrows(self, db, finder, args):
        rows = getattr(db, finder)(**args, kb_names={"kb-a"})
        assert rows, f"{finder} returned nothing; the assertion below would be vacuous"
        assert {r["kb_name"] for r in rows} == {"kb-a"}

    @pytest.mark.parametrize(
        ("finder", "args"),
        [
            ("find_by_assignee", {"assignee": "agent:alpha"}),
            ("find_overdue", {}),
            ("find_by_status", {"status": "in_progress"}),
            ("find_by_location", {"location": "New York"}),
        ],
    )
    def test_an_empty_set_matches_nothing(self, db, finder, args):
        assert getattr(db, finder)(**args, kb_names=set()) == []


class TestProtocolFieldsInGetEntry:
    """Protocol fields must appear as top-level keys in get_entry() results."""

    def test_protocol_fields_returned_by_get_entry(self, db):
        """get_entry() returns protocol columns (assignee, priority, due_date, etc.)."""
        result = db.get_entry("task-1", "kb-a")
        assert result is not None
        # Protocol fields should be top-level keys, not buried in metadata
        assert result["assignee"] == "agent:alpha"
        assert result["priority"] == "high"
        assert result["due_date"] == "2026-02-01"
        assert result["status"] == "in_progress"

    def test_location_and_date_in_get_entry(self, db):
        """get_entry() returns location, coordinates, date fields."""
        result = db.get_entry("event-1", "kb-a")
        assert result is not None
        assert result["location"] == "New York City Hall"
        assert result["date"] == "2026-01-15"
        # coordinates not set — should be None, not missing
        assert "coordinates" in result

    def test_unset_protocol_fields_are_none(self, db):
        """Entries without protocol fields return None, not KeyError."""
        result = db.get_entry("note-1", "kb-a")
        assert result is not None
        assert result.get("assignee") is None
        assert result.get("priority") is None
        assert result.get("due_date") is None
        assert result.get("coordinates") is None


class TestTaskServiceFinders:
    """The finders on TaskService (#380): the MCP tools call these, so REST
    and the CLI can too. They answer exactly what the storage finders do,
    `kb_names` narrowing included."""

    @pytest.mark.parametrize(
        ("finder", "args"),
        [
            ("find_by_assignee", {"assignee": "agent:alpha"}),
            ("find_by_status", {"status": "open"}),
            ("find_by_location", {"location": "New York"}),
            ("find_overdue", {"as_of": "2026-12-31"}),
        ],
    )
    def test_matches_storage(self, db, tmp_path, finder, args):
        import sqlite3

        from pyrite.config import KBConfig, PyriteConfig, Settings
        from pyrite.services.acting import local_process
        from pyrite.services.task_service import TaskService

        # Each KB configured at a folder, and each row's file inside it, so a
        # row's location can leak: a network caller must get it KB-relative.
        roots = {"kb-a": tmp_path / "a", "kb-b": tmp_path / "b"}
        with sqlite3.connect(db.db_path) as conn:
            for kb, root in roots.items():
                conn.execute(
                    "UPDATE entry SET file_path = ? || '/' || id || '.md' WHERE kb_name = ?",
                    (str(root), kb),
                )
            conn.commit()
        config = PyriteConfig(
            knowledge_bases=[KBConfig(name=k, path=r, kb_type="generic") for k, r in roots.items()],
            settings=Settings(index_path=Path("/unused")),
        )
        svc = TaskService(config, db)
        # For the local process the finders are the storage rows, absolute
        # file paths included.
        with local_process(True):
            for extra in (
                {},
                {"kb_name": "kb-a"},
                {"kb_names": {"kb-b"}},
                {"limit": 1, "offset": 1},
            ):
                got = getattr(svc, finder)(**args, **extra)
                assert got == getattr(db, finder)(**args, **extra)
            assert getattr(svc, finder)(**args)  # the fixture has a match for each
        # A network caller gets each row's location KB-relative, never the
        # absolute path storage holds.
        network = getattr(svc, finder)(**args)
        assert network
        for row in network:
            assert row["file_path"] == f"{row['id']}.md", row
