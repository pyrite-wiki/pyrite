"""Exercise the public SDK listing and the read-only KB boundary."""

import asyncio
import json

import pytest
from mcp.types import ListToolsRequest

from tests._surface_inventory import mcp_server
from tests.test_mcp_schema_snapshots import GOLDENS, schema_registry, _required_arguments


@pytest.mark.parametrize("profile", ["core", "in-tree"])
def test_listed_annotations_match_dispatch(profile, monkeypatch):
    registry = schema_registry(profile)
    monkeypatch.setattr("pyrite.plugins.get_registry", lambda: registry)
    monkeypatch.setattr("pyrite.plugins.registry.get_registry", lambda: registry)
    examples = json.loads(
        (GOLDENS / f"mcp-input-schemas.{profile}.json").read_text(encoding="utf-8")
    )["admin"]
    with mcp_server(read_only=True) as server:
        sdk = server.build_sdk_server()
        result = asyncio.run(
            sdk.request_handlers[ListToolsRequest](ListToolsRequest(method="tools/list"))
        )
        listed = {tool.name: tool for tool in result.root.tools}
        assert listed.keys() == server.tools.keys()
        assert listed["kb_create"].annotations.destructiveHint is False
        assert listed["kb_link"].annotations.idempotentHint is True
        assert listed["kb_delete"].annotations.destructiveHint is True
        for name, tool in listed.items():
            hints = tool.annotations
            assert hints is not None, name
            assert hints.readOnlyHint is (server._tool_tiers.get(name) == "read"), name
            if not hints.readOnlyHint:
                assert isinstance(hints.destructiveHint, bool), name
                assert isinstance(hints.idempotentHint, bool), name
                continue
            args = (
                examples[name]["arguments"]
                if name in examples
                else _required_arguments(tool.inputSchema)
            )
            for key in ("kb_name", "source_kb", "target_kb", "kb"):
                if key in tool.inputSchema.get("properties", {}):
                    args[key] = "inventory-kb"
            response = server._dispatch_tool(name, args)
            assert response.get("error_code") not in {"READ_ONLY", "KB_READ_ONLY"}, (name, response)


def test_missing_tier_does_not_advertise_safe_hints():
    with mcp_server() as server:
        server.tools["unknown"] = {
            "description": "plugin",
            "inputSchema": {"type": "object"},
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
        }
        tool = next(t for t in server.get_tools_list() if t["name"] == "unknown")
        assert tool["annotations"] == {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
        }


@pytest.mark.parametrize(
    ("name", "destructive"),
    [
        ("task_decompose", False),
        ("kb_qa_assess", False),
        ("investigation_start", False),
        ("investigation_promote_claim", False),
        ("investigation_bulk_edges", False),
        ("investigation_ftm_import", False),
        ("wiki_submit_review", False),
        ("task_checkpoint", True),
        ("social_vote", True),
    ],
)
def test_listed_write_annotations_distinguish_additions_from_overwrites(
    name, destructive, monkeypatch
):
    registry = schema_registry("in-tree")
    monkeypatch.setattr("pyrite.plugins.get_registry", lambda: registry)
    monkeypatch.setattr("pyrite.plugins.registry.get_registry", lambda: registry)
    with mcp_server() as server:
        sdk = server.build_sdk_server()
        result = asyncio.run(
            sdk.request_handlers[ListToolsRequest](ListToolsRequest(method="tools/list"))
        )
        tool = next(tool for tool in result.root.tools if tool.name == name)
        assert tool.annotations.readOnlyHint is False
        assert tool.annotations.destructiveHint is destructive
        assert tool.annotations.idempotentHint is False
