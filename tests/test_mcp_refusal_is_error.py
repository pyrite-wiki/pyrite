"""Check the tool error flag and its JSON body together on a real MCP session."""

import asyncio
import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from pyrite.config import KBType
from tests._world import mcp_server


def _call(name, arguments, *, tier="admin"):
    with mcp_server([{"name": "work", "kb_type": KBType.GENERIC}], tier=tier) as env:
        sdk = env["server"].build_sdk_server()

        async def run():
            async with create_connected_server_and_client_session(sdk) as session:
                return await session.call_tool(name, arguments)

        return asyncio.run(run())


@pytest.mark.parametrize(
    ("tier", "name", "arguments", "code"),
    [
        ("read", "kb_get", {"kb_name": "work", "entry_id": "missing"}, "ENTRY_NOT_FOUND"),
        ("read", "kb_get", {"kb_name": "missing", "entry_id": "note"}, "KB_NOT_FOUND"),
        ("read", "kb_batch_read", {"entries": []}, "VALIDATION_FAILED"),
        ("read", "kb_delete", {"kb_name": "work", "entry_id": "note"}, "FORBIDDEN"),
        ("read", "no_such_tool", {}, "UNKNOWN_TOOL"),
        (
            "write",
            "kb_delete",
            {"kb_name": "work", "entry_id": "note", "typo": True},
            "VALIDATION_FAILED",
        ),
    ],
)
def test_refusal_sets_the_protocol_flag(tier, name, arguments, code):
    result = _call(name, arguments, tier=tier)
    body = json.loads(result.content[0].text)
    assert body["error_code"] == code
    assert body["error"]
    assert body["retryable"] is False
    assert result.isError is True


@pytest.mark.parametrize(
    ("name", "arguments", "field"),
    [
        ("kb_get", {"entry_id": 5}, "entry_id"),
        ("kb_get", {}, "entry_id"),
        ("kb_search", {"query": "notes", "mode": "bad"}, "mode"),
        ("kb_tags", {"limit": 0}, "limit"),
        ("kb_orient", {"limit": 101}, "limit"),
        ("kb_batch_read", {"entries": [{"kb_name": "work", "entry_id": "note"}] * 51}, "entries"),
        ("kb_batch_read", {"entries": [{"kb_name": "work", "entry_id": 5}]}, "entries[0].entry_id"),
        ("kb_batch_read", {"entries": [{"entry_id": "note"}]}, "entries[0].kb_name"),
    ],
)
def test_schema_refusal_names_the_field(name, arguments, field):
    result = _call(name, arguments)
    assert result.isError is True
    body = json.loads(result.content[0].text)
    assert body["error_code"] == "VALIDATION_FAILED"
    assert body["error"]
    assert body["retryable"] is False
    (row,) = body["errors"]
    assert row["field"] == field
    assert row["rule"] == "schema"
    assert row["message"] in body["error"]


@pytest.mark.control(reason="A read succeeds even when it reports an ignored argument")
@pytest.mark.parametrize("arguments", [{}, {"typo": True}])
def test_read_success_keeps_a_clear_flag(arguments):
    result = _call("kb_list", arguments, tier="read")
    assert result.isError is False
    body = json.loads(result.content[0].text)
    assert body["knowledge_bases"][0]["name"] == "work"
    assert body.get("ignored_arguments", []) == list(arguments)
