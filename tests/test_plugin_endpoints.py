"""Tests for plugin API and import/export endpoints."""

import json

import pytest

from pyrite.models import EventEntry
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository


@pytest.fixture
def test_env(make_client):
    """Create test environment with a KB and sample data."""
    client, config, db = make_client(kb_name="test-kb")
    kb_config = config.get_kb("test-kb")
    repo = KBRepository(kb_config)
    event = EventEntry.create(
        date="2025-01-10",
        title="Test Event",
        body="Body for test event.",
        importance=5,
    )
    event.tags = ["test"]
    repo.save(event)
    IndexManager(db, config).index_all()
    return {
        "client": client,
        "config": config,
        "db": db,
        "kb_config": kb_config,
    }


class TestPluginEndpoints:
    def test_list_plugins(self, test_env):
        resp = test_env["client"].get("/api/plugins")
        assert resp.status_code == 200
        data = resp.json()
        assert "plugins" in data
        assert "total" in data
        assert isinstance(data["plugins"], list)

    def test_get_plugin_not_found(self, test_env):
        resp = test_env["client"].get("/api/plugins/nonexistent")
        assert resp.status_code == 404


class _MixedTierPlugin:
    """One read, one write and one admin tool, registered cumulatively."""

    name = "mixed_tiers"

    _TOOLS = (
        ("mixed_read", "read"),
        ("mixed_write", "write"),
        ("mixed_admin", "admin"),
    )

    def get_mcp_tools(self, tier: str) -> dict:
        order = ("read", "write", "admin")
        return {
            name: {"description": f"{name} tool", "handler": lambda **kw: {}}
            for name, lowest in self._TOOLS
            if order.index(lowest) <= order.index(tier)
        }


class _SharedNamePlugin:
    """Offers `mixed_read`, a name `_MixedTierPlugin` registers first."""

    def __init__(self, name: str):
        self.name = name

    def get_mcp_tools(self, tier: str) -> dict:
        return {
            "mixed_read": {"description": f"{self.name} copy", "handler": lambda **kw: {}},
            "late_only": {"description": "only here", "handler": lambda **kw: {}},
        }


class TestPluginToolTiers:
    """Tool counts and tier labels come from the registry, once per tool (#2147)."""

    @pytest.fixture
    def mixed_registry(self, monkeypatch):
        import pyrite.plugins as plugins_pkg
        from pyrite.plugins.registry import PluginRegistry

        registry = PluginRegistry()
        # Don't also load the installed entry-point plugins; this test is about these.
        registry._discovered = True
        registry.register(_MixedTierPlugin())
        monkeypatch.setattr(plugins_pkg, "get_registry", lambda: registry)
        return registry

    def test_list_plugins_names_each_tool_once(self, test_env, mixed_registry):
        resp = test_env["client"].get("/api/plugins")
        assert resp.status_code == 200
        plugin = next(p for p in resp.json()["plugins"] if p["name"] == "mixed_tiers")
        assert sorted(plugin["tools"]) == ["mixed_admin", "mixed_read", "mixed_write"]

    def test_plugin_detail_labels_lowest_tier(self, test_env, mixed_registry):
        resp = test_env["client"].get("/api/plugins/mixed_tiers")
        assert resp.status_code == 200
        tools = resp.json()["tools"]
        assert {n: t["tier"] for n, t in tools.items()} == {
            "mixed_read": "read",
            "mixed_write": "write",
            "mixed_admin": "admin",
        }
        tiers = [t["tier"] for t in tools.values()]
        assert [tiers.count(t) for t in ("read", "write", "admin")] == [1, 1, 1]

    def test_a_refused_duplicate_tool_is_not_attributed_to_the_later_plugin(
        self, test_env, mixed_registry
    ):
        mixed_registry.register(_SharedNamePlugin("late_plugin"))
        client = test_env["client"]
        listed = {p["name"]: p["tools"] for p in client.get("/api/plugins").json()["plugins"]}
        assert sorted(listed["mixed_tiers"]) == ["mixed_admin", "mixed_read", "mixed_write"]
        assert listed["late_plugin"] == ["late_only"]
        detail = client.get("/api/plugins/late_plugin").json()["tools"]
        assert detail == {"late_only": {"tier": "read", "description": "only here"}}
        first = client.get("/api/plugins/mixed_tiers").json()["tools"]
        assert first["mixed_read"] == {"tier": "read", "description": "mixed_read tool"}


class TestImportExportEndpoints:
    def test_export_json(self, test_env):
        resp = test_env["client"].get("/api/entries/export?kb=test-kb&format=json")
        assert resp.status_code == 200
        assert "application/json" in resp.headers["content-type"]

    def test_export_csv(self, test_env):
        resp = test_env["client"].get("/api/entries/export?kb=test-kb&format=csv")
        assert resp.status_code == 200

    def test_export_markdown(self, test_env):
        resp = test_env["client"].get("/api/entries/export?kb=test-kb&format=markdown")
        assert resp.status_code == 200

    def test_export_unknown_kb(self, test_env):
        resp = test_env["client"].get("/api/entries/export?kb=nonexistent&format=json")
        assert resp.status_code == 404

    def test_import_json(self, test_env):
        data = json.dumps([{"title": "Imported Entry", "body": "Content"}])
        resp = test_env["client"].post(
            "/api/entries/import?kb=test-kb&format=json",
            files={"file": ("test.json", data, "application/json")},
        )
        assert resp.status_code == 200
        result = resp.json()
        assert result["imported"] >= 1

    def test_import_markdown_is_one_entry_unless_stream_is_asked_for(self, test_env):
        md = "---\ntype: note\ntitle: First\n---\nbody\n---\ntype: note\ntitle: Second\n---\nmore\n"
        client = test_env["client"]
        one = client.post(
            "/api/entries/import?kb=test-kb&format=markdown",
            files={"file": ("s.md", md, "text/markdown")},
        )
        two = client.post(
            "/api/entries/import?kb=test-kb&format=markdown&stream=true",
            files={
                "file": (
                    "s2.md",
                    md.replace("First", "Third").replace("Second", "Fourth"),
                    "text/markdown",
                )
            },
        )
        bad = client.post(
            "/api/entries/import?kb=test-kb&format=json&stream=true",
            files={"file": ("s.json", "[]", "application/json")},
        )
        assert one.status_code == 200 and one.json()["imported"] == 1
        assert two.status_code == 200 and two.json()["imported"] == 2
        assert bad.status_code == 400
        assert bad.json()["detail"]["code"] == "STREAM_NOT_SUPPORTED"

    def test_import_csv(self, test_env):
        csv_data = "title,body,tags\nCSV Entry,Body,tag1;tag2\n"
        resp = test_env["client"].post(
            "/api/entries/import?kb=test-kb&format=csv",
            files={"file": ("test.csv", csv_data, "text/csv")},
        )
        assert resp.status_code == 200
        result = resp.json()
        assert result["imported"] >= 1

    def test_import_unknown_kb(self, test_env):
        resp = test_env["client"].post(
            "/api/entries/import?kb=nonexistent&format=json",
            files={"file": ("test.json", "[]", "application/json")},
        )
        assert resp.status_code == 404

    def test_import_auto_detect_format(self, test_env):
        """Format is auto-detected from file extension when not specified."""
        data = json.dumps([{"title": "Auto Entry", "body": "Content"}])
        resp = test_env["client"].post(
            "/api/entries/import?kb=test-kb",
            files={"file": ("test.json", data, "application/json")},
        )
        assert resp.status_code == 200
        result = resp.json()
        assert result["imported"] >= 1

    def test_import_bad_format(self, test_env):
        resp = test_env["client"].post(
            "/api/entries/import?kb=test-kb&format=xml",
            files={"file": ("test.xml", "<entries/>", "text/xml")},
        )
        assert resp.status_code == 400
