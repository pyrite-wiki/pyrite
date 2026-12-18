"""The MCP tiers share the app's database and one connection pool (#2146).

Each tier used to build its own `PyriteDB`, and every constructor set the
process-wide `PluginRegistry` context, so the last server built owned the
context and the earlier servers' databases were never closed. The routes now
pass the app's database; this test builds the three tiers over one database,
calls a plugin tool through each, and checks the shared database and the
`session_for_call` wrapper.
"""

from __future__ import annotations

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.plugins.registry import PluginRegistry
from pyrite.server import mcp_server as mcp_server_module
from pyrite.server.mcp_server import PyriteMCPServer
from pyrite.storage.database import PyriteDB

TIERS = ("read", "write", "admin")


class RecordingPlugin:
    """A plugin whose tool records the context database it was handed."""

    name = "shared-db-test"

    def __init__(self):
        self.ctx = None
        self.databases = []

    def set_context(self, ctx):
        self.ctx = ctx

    def get_mcp_tools(self, tier):
        return {
            "shared_db_probe": {
                "description": "Record the context database.",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": self.handle,
            }
        }

    def handle(self, args):
        self.databases.append(self.ctx.db)
        return {"ok": True}


@pytest.fixture
def plugin(monkeypatch):
    import pyrite.plugins.registry as registry_module

    registry = PluginRegistry()
    recording = RecordingPlugin()
    registry.register(recording)
    monkeypatch.setattr(registry_module, "_registry", registry)
    return recording


@pytest.fixture
def config(tmp_path):
    kb_path = tmp_path / "test-kb"
    kb_path.mkdir()
    return PyriteConfig(
        knowledge_bases=[KBConfig(name="test-kb", path=kb_path, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db"),
    )


def test_the_three_tiers_share_one_database(config, plugin):
    db = PyriteDB(config.settings.index_path)
    servers = [PyriteMCPServer(config, tier=tier, db=db) for tier in TIERS]
    try:
        assert [server.db for server in servers] == [db, db, db]
    finally:
        for server in servers:
            server.close()
        db.close()


def test_a_plugin_tool_runs_inside_session_for_call_on_the_shared_database(
    config, plugin, monkeypatch
):
    db = PyriteDB(config.settings.index_path)
    seen = []
    original = mcp_server_module.session_for_call

    def recording_session_for_call(canonical_db):
        seen.append(canonical_db)
        return original(canonical_db)

    monkeypatch.setattr(mcp_server_module, "session_for_call", recording_session_for_call)
    servers = [PyriteMCPServer(config, tier=tier, db=db) for tier in TIERS]
    try:
        for server in servers:
            assert server._dispatch_tool("shared_db_probe", {}, client_id="test") == {"ok": True}
        assert seen == [db, db, db]
        assert plugin.databases == [db, db, db]
    finally:
        for server in servers:
            server.close()
        db.close()
