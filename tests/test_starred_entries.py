"""
Tests for starred/pinned entries feature (backlog item #9).
"""

import pytest

from pyrite.config import KBConfig, KBType
from tests._world import build_world
from pyrite.models import EventEntry
from pyrite.storage.repository import KBRepository


@pytest.fixture
def starred_env(tmp_path):
    """Create test environment for starred entries tests."""
    pytest.importorskip("fastapi", reason="fastapi not installed")
    events_kb = KBConfig(name="test-events", path=tmp_path / "events", kb_type=KBType.EVENTS)
    world = build_world(tmp_path / "world", kbs=[events_kb], rest=True)
    events_repo = KBRepository(world.config.get_kb("test-events"))
    for i in range(3):
        event = EventEntry.create(
            date=f"2025-01-{10 + i:02d}",
            title=f"Test Event {i}",
            body=f"Body for event {i}.",
            importance=5,
        )
        event.tags = ["test"]
        events_repo.save(event)

    world.index("test-events")
    try:
        yield {"client": world.client, "config": world.config, "db": world.db}
    finally:
        world.close()


class TestStarEntry:
    """Test starring an entry."""

    def test_star_entry(self, starred_env):
        client = starred_env["client"]
        response = client.post(
            "/api/starred",
            json={"entry_id": "test-event-0", "kb_name": "test-events"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["starred"] is True
        assert data["entry_id"] == "test-event-0"
        assert data["kb_name"] == "test-events"

    def test_star_duplicate_is_idempotent(self, starred_env):
        client = starred_env["client"]
        # Star once
        client.post(
            "/api/starred",
            json={"entry_id": "test-event-0", "kb_name": "test-events"},
        )
        # Star again — should succeed (idempotent)
        response = client.post(
            "/api/starred",
            json={"entry_id": "test-event-0", "kb_name": "test-events"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["starred"] is True

    def test_star_nonexistent_entry(self, starred_env):
        """Starring a non-existent entry_id is allowed (engagement-tier, no FK to entries)."""
        client = starred_env["client"]
        response = client.post(
            "/api/starred",
            json={"entry_id": "does-not-exist", "kb_name": "test-events"},
        )
        # Engagement data doesn't enforce FK to content entries
        assert response.status_code == 200
        data = response.json()
        assert data["starred"] is True


class TestUnstarEntry:
    """Test unstarring an entry."""

    def test_unstar_entry(self, starred_env):
        client = starred_env["client"]
        # Star first
        client.post(
            "/api/starred",
            json={"entry_id": "test-event-0", "kb_name": "test-events"},
        )
        # Unstar
        response = client.delete("/api/starred/test-event-0?kb=test-events")
        assert response.status_code == 200
        data = response.json()
        assert data["unstarred"] is True
        assert data["entry_id"] == "test-event-0"

    def test_unstar_nonexistent(self, starred_env):
        client = starred_env["client"]
        response = client.delete("/api/starred/nonexistent?kb=test-events")
        assert response.status_code == 404
        data = response.json()
        assert data["detail"]["code"] == "NOT_FOUND"


class TestListStarred:
    """Test listing starred entries."""

    def test_list_empty(self, starred_env):
        client = starred_env["client"]
        response = client.get("/api/starred")
        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 0
        assert data["starred"] == []

    def test_list_starred_entries(self, starred_env):
        client = starred_env["client"]
        # Star two entries
        client.post(
            "/api/starred",
            json={"entry_id": "test-event-0", "kb_name": "test-events"},
        )
        client.post(
            "/api/starred",
            json={"entry_id": "test-event-1", "kb_name": "test-events"},
        )

        response = client.get("/api/starred")
        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 2
        assert len(data["starred"]) == 2

    def test_list_starred_filter_by_kb(self, starred_env):
        client = starred_env["client"]
        client.post(
            "/api/starred",
            json={"entry_id": "test-event-0", "kb_name": "test-events"},
        )
        client.post(
            "/api/starred",
            json={"entry_id": "other-entry", "kb_name": "other-kb"},
        )

        # Filter by kb
        response = client.get("/api/starred?kb=test-events")
        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 1
        assert data["starred"][0]["kb_name"] == "test-events"

    def test_starred_entries_have_sort_order(self, starred_env):
        client = starred_env["client"]
        client.post(
            "/api/starred",
            json={"entry_id": "test-event-0", "kb_name": "test-events"},
        )
        client.post(
            "/api/starred",
            json={"entry_id": "test-event-1", "kb_name": "test-events"},
        )

        response = client.get("/api/starred")
        data = response.json()
        # sort_order should be sequential
        orders = [s["sort_order"] for s in data["starred"]]
        assert orders == sorted(orders)


class TestReorderStarred:
    """Test reordering starred entries."""

    def test_reorder(self, starred_env):
        client = starred_env["client"]
        # Star entries
        client.post(
            "/api/starred",
            json={"entry_id": "test-event-0", "kb_name": "test-events"},
        )
        client.post(
            "/api/starred",
            json={"entry_id": "test-event-1", "kb_name": "test-events"},
        )

        # Reorder: swap positions
        response = client.put(
            "/api/starred/reorder",
            json={
                "entries": [
                    {"entry_id": "test-event-0", "kb_name": "test-events", "sort_order": 2},
                    {"entry_id": "test-event-1", "kb_name": "test-events", "sort_order": 1},
                ]
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["reordered"] is True
        assert data["count"] == 2

        # Verify order
        list_response = client.get("/api/starred")
        starred = list_response.json()["starred"]
        assert starred[0]["entry_id"] == "test-event-1"
        assert starred[1]["entry_id"] == "test-event-0"

    def test_reorder_empty(self, starred_env):
        client = starred_env["client"]
        response = client.put(
            "/api/starred/reorder",
            json={"entries": []},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["reordered"] is True
        assert data["count"] == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
