"""Structural contract test: every plugin MCP tool refusal carries error, error_code, retryable (#2330)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pyrite.config import KBConfig
from pyrite.server.mcp_server import PyriteMCPServer
from tests._world import build_world

INV = "inv"
SOCIAL = "soc"
SW = "sw"
WIKI = "wiki"
ZETTEL = "zettel"


# Every in-tree plugin MCP tool -> arguments that drive a refusal path through
# the real dispatch. Adding a new plugin tool without adding a case here fails
# test_every_plugin_tool_has_a_refusal_case.
_PLUGIN_TOOL_REFUSAL_ARGS: dict[str, dict[str, Any]] = {
    # journalism-investigation
    "investigation_bulk_edges": {"edges": [], "kb_name": "no-such-kb"},
    "investigation_claims": {"kb_name": "no-such-kb"},
    "investigation_create_claim": {"title": "Claim", "assertion": "A", "kb_name": "no-such-kb"},
    "investigation_create_entity": {
        "entity_type": "invalid-type",
        "title": "X",
        "kb_name": INV,
    },
    "investigation_create_event": {
        "event_type": "invalid-type",
        "title": "X",
        "date": "2026-01-01",
        "kb_name": INV,
    },
    "investigation_entities": {"kb_name": "no-such-kb"},
    "investigation_evidence_chain": {"claim_id": "no-such", "kb_name": INV},
    "investigation_export_pack": {"kb_name": "no-such-kb"},
    "investigation_find_duplicates": {"kb_name": "no-such-kb"},
    "investigation_ftm_export": {"kb_name": "no-such-kb"},
    "investigation_ftm_import": {"entities": [], "kb_name": "no-such-kb"},
    "investigation_log_source": {"title": "S", "kb_name": "no-such-kb"},
    "investigation_money_flow": {"entry_id": "no-such", "kb_name": INV},
    "investigation_network": {"entry_id": "no-such", "kb_name": INV},
    "investigation_ownership_chain": {"entry_id": "no-such", "kb_name": INV},
    "investigation_promote_claim": {
        "claim_id": "no-such",
        "edge_type": "ownership",
        "kb_name": INV,
    },
    "investigation_qa_report": {"kb_name": "no-such-kb"},
    "investigation_search_all": {"query": "", "kb_names": ["no-such-kb"]},
    "investigation_sources": {"kb_name": "no-such-kb"},
    "investigation_start": {"title": "", "kb_name": INV},
    "investigation_status": {"kb_name": "no-such-kb"},
    "investigation_timeline": {"kb_name": "no-such-kb"},
    # social
    "social_newest": {"kb_name": "no-such-kb"},
    "social_post": {"kb_name": "no-such-kb", "title": "Hi", "body": "Body"},
    "social_reputation": {},
    "social_top": {"kb_name": "no-such-kb"},
    "social_vote": {"entry_id": "no-such", "kb_name": "no-such-kb", "value": 1},
    # software-kb
    "sw_adrs": {"kb_name": "no-such-kb"},
    "sw_backlog": {"kb_name": "no-such-kb"},
    "sw_board": {"kb_name": "no-such-kb"},
    "sw_check_ready": {"item_id": "no-such", "kb_name": SW},
    "sw_claim": {"item_id": "no-such", "kb_name": SW},
    "sw_component": {"kb_name": "no-such-kb"},
    "sw_context_for_item": {"item_id": "no-such", "kb_name": SW},
    "sw_conventions": {"kb_name": "no-such-kb"},
    "sw_create_adr": {"title": "ADR", "kb_name": "no-such-kb"},
    "sw_create_backlog_item": {"title": "Item", "kind": "bug", "kb_name": "no-such-kb"},
    "sw_epic_detail": {"epic_id": "no-such", "kb_name": SW},
    "sw_epics": {"kb_name": "no-such-kb"},
    "sw_log": {"item_id": "no-such", "kb_name": SW, "summary": "S"},
    "sw_milestones": {"kb_name": "no-such-kb"},
    "sw_prioritize": {"kb_name": SW},
    "sw_pull_next": {"kb_name": "no-such-kb"},
    "sw_refine": {"kb_name": "no-such-kb"},
    "sw_review": {"item_id": "no-such", "kb_name": SW, "outcome": "approve"},
    "sw_review_queue": {"kb_name": "no-such-kb"},
    "sw_standards": {"kb_name": "no-such-kb"},
    "sw_submit": {"item_id": "no-such", "kb_name": SW},
    "sw_transition": {"item_id": "no-such", "kb_name": SW, "to_status": "in_progress"},
    "sw_validations": {"kb_name": "no-such-kb"},
    # encyclopedia
    "wiki_assess_quality": {"entry_id": "no-such", "kb_name": WIKI, "quality": "stub"},
    "wiki_protect": {"entry_id": "no-such", "kb_name": WIKI, "level": "protected"},
    "wiki_quality_stats": {"kb_name": "no-such-kb"},
    "wiki_review_queue": {"kb_name": "no-such-kb"},
    "wiki_stubs": {"kb_name": "no-such-kb"},
    "wiki_submit_review": {"entry_id": "no-such", "kb_name": WIKI, "action": "approve"},
    # zettelkasten
    "zettel_graph": {"entry_id": "no-such", "kb_name": ZETTEL},
    "zettel_inbox": {"kb_name": "no-such-kb"},
}


@pytest.fixture
def mcp_server(tmp_path: Path):
    world = build_world(
        tmp_path / "world",
        kbs=[
            KBConfig(name=INV, path=tmp_path / INV, kb_type="journalism-investigation"),
            KBConfig(name=SOCIAL, path=tmp_path / SOCIAL, kb_type="social"),
            KBConfig(name=SW, path=tmp_path / SW, kb_type="software"),
            KBConfig(name=WIKI, path=tmp_path / WIKI, kb_type="encyclopedia"),
            KBConfig(name=ZETTEL, path=tmp_path / ZETTEL, kb_type="zettelkasten"),
        ],
        rest=False,
    )
    server = PyriteMCPServer(config=world.config, tier="admin")
    try:
        yield server
    finally:
        server.close()
        world.close()


def _dispatch(server: PyriteMCPServer, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return server._dispatch_tool_contained(
        name,
        args,
        client_id="test",
        client_kind="local",
        readable_kbs=None,
        writable_kbs=None,
        principal=None,
    )


def test_every_plugin_tool_has_a_refusal_case(mcp_server: PyriteMCPServer):
    registered = set(mcp_server._plugin_tool_names)
    covered = set(_PLUGIN_TOOL_REFUSAL_ARGS)
    missing = sorted(registered - covered)
    extra = sorted(covered - registered)
    assert not missing, f"Plugin MCP tools missing refusal test cases: {missing}"
    assert not extra, f"Unknown plugin MCP tools in refusal test table: {extra}"


@pytest.mark.parametrize("tool_name", sorted(_PLUGIN_TOOL_REFUSAL_ARGS))
def test_plugin_tool_refusal_carries_contract_keys(mcp_server: PyriteMCPServer, tool_name: str):
    result = _dispatch(mcp_server, tool_name, _PLUGIN_TOOL_REFUSAL_ARGS[tool_name])
    assert isinstance(result.get("error"), str) and result["error"], result
    assert isinstance(result.get("error_code"), str) and result["error_code"], result
    assert isinstance(result.get("retryable"), bool), result


def test_plugin_handler_refusal_without_code_or_retryable_is_completed(mcp_server: PyriteMCPServer):
    # investigation_create_entity returns {"error": "Invalid entity_type: ..."} without error_code or retryable.
    result = _dispatch(
        mcp_server,
        "investigation_create_entity",
        {"entity_type": "invalid-type", "title": "X", "kb_name": INV},
    )
    assert "Invalid entity_type" in result["error"]
    assert result["error_code"] == "REQUEST_REFUSED"
    assert result["retryable"] is False


def test_plugin_handler_refusal_preserves_existing_error_code(mcp_server: PyriteMCPServer):
    # zettel_graph sets error_code="ENTRY_NOT_FOUND" without retryable.
    result = _dispatch(
        mcp_server,
        "zettel_graph",
        {"entry_id": "no-such", "kb_name": ZETTEL},
    )
    assert "error" in result
    assert result["error_code"] == "ENTRY_NOT_FOUND"
    assert result["retryable"] is False


def test_batch_result_with_nested_item_errors_is_not_treated_as_refusal(
    mcp_server: PyriteMCPServer,
):
    result = _dispatch(
        mcp_server,
        "investigation_bulk_edges",
        {"edges": [{"type": "not-an-edge-type", "fields": {}}], "kb_name": INV},
    )
    assert "error" not in result
    assert "error_code" not in result
    assert "retryable" not in result
    assert result["errors"] == 1
