"""Admin plugin listings report each tool once, at the lowest tier that serves it.

`ROLES` is ("read", "write", "admin") and the tiers are cumulative, so a read
tool is offered at all three and a write tool at the last two. The admin
endpoints walked every tier and appended or overwrote, which listed a read tool
three times in the summary and labelled every tool `admin` in the detail.
"""

from __future__ import annotations

import pytest

from pyrite.server.endpoints import admin


class _MixedPlugin:
    """One tool per tier, offered the way a real plugin offers them."""

    name = "mixed"

    def get_mcp_tools(self, tier: str) -> dict:
        tools = {"read_tool": {"description": "read only"}}
        if tier in ("write", "admin"):
            tools["write_tool"] = {"description": "needs write"}
        if tier == "admin":
            tools["admin_tool"] = {"description": "needs admin"}
        return tools


class _Registry:
    def list_plugins(self):
        return ["mixed"]

    def get_plugin(self, name):
        return _MixedPlugin() if name == "mixed" else None


def _call(local, *args):
    """Call the endpoint body without slowapi's Request check."""
    return getattr(local, "__wrapped__", local)(*args)


@pytest.fixture(autouse=True)
def _registry(monkeypatch):
    monkeypatch.setattr("pyrite.plugins.get_registry", lambda: _Registry())


def test_the_summary_lists_each_tool_once():
    listing = _call(admin.list_plugins, None)
    entry = next(p for p in listing["plugins"] if p["name"] == "mixed")
    assert sorted(entry["tools"]) == ["admin_tool", "read_tool", "write_tool"]


def test_the_detail_labels_each_tool_with_its_lowest_tier():
    detail = _call(admin.get_plugin_detail, None, "mixed")
    tiers = {name: tool["tier"] for name, tool in detail["tools"].items()}
    assert tiers == {"read_tool": "read", "write_tool": "write", "admin_tool": "admin"}


def test_the_detail_keeps_the_description():
    detail = _call(admin.get_plugin_detail, None, "mixed")
    assert detail["tools"]["write_tool"]["description"] == "needs write"
