"""Blank search queries get an actionable refusal before any search leg runs."""

import json

import pytest

from pyrite.config import KBConfig
from pyrite.exceptions import QuerySyntaxError
from pyrite.services.search_service import SearchService
from tests._world import build_world

FALCON = "---\nid: falcon\ntitle: Falcon\ntype: note\n---\nA bird.\n"


@pytest.mark.parametrize("query", ["", "   ", "\t\n"], ids=["empty", "space", "tab-newline"])
@pytest.mark.parametrize("scope", [[], ["-k", "test-kb"]], ids=["all-kbs", "one-kb"])
def test_cli_refuses_blank_queries(cli_world, query, scope):
    world = cli_world()
    world.add_entry("test-kb", FALCON)

    good = world.cli("search", "falcon", *scope, "--format", "json")
    assert good.exit_code == 0, good.output
    assert [row["id"] for row in json.loads(good.stdout)["results"]] == ["falcon"]

    result = world.cli("search", query, *scope, "--format", "json")
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["error_code"] == "QUERY_SYNTAX"
    assert payload["retryable"] is False
    assert "query is empty" in payload["error"].lower()
    assert "at least one search term" in payload["suggestion"]
    assert "fts5" not in result.stdout.lower()
    assert "AND/OR/NOT" not in result.stdout


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_service_refuses_blank_queries_before_any_search_leg(cli_world, mode):
    world = cli_world()

    with pytest.raises(QuerySyntaxError, match="query is empty") as refused:
        SearchService(world.db).search(" \t", mode=mode)

    assert refused.value.__cause__ is None


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_cli_refuses_blank_queries_in_vector_modes(cli_world, mode):
    result = cli_world().cli("search", " ", "--mode", mode, "--format", "json")

    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["error_code"] == "QUERY_SYNTAX"
    assert payload["retryable"] is False
    assert "query is empty" in payload["error"].lower()
    assert "at least one search term" in payload["suggestion"]


def test_rest_refuses_whitespace_with_a_hint(tmp_path):
    kb = KBConfig(name="test-kb", path=tmp_path / "kb", kb_type="generic")
    world = build_world(tmp_path / "world", kbs=[kb])
    try:
        world.add_entry("test-kb", FALCON)
        result = world.client.get("/api/search", params={"q": "   ", "kb": "test-kb"})
    finally:
        world.close()

    assert result.status_code == 400, result.text
    detail = result.json()["detail"]
    assert detail["code"] == "QUERY_SYNTAX"
    assert detail["retryable"] is False
    assert "query is empty" in detail["message"].lower()
    assert "at least one search term" in detail["hint"]


def test_mcp_refuses_whitespace_with_a_suggestion(cli_world):
    server = cli_world().mcp()
    result = server._dispatch_tool("kb_search", {"query": "   ", "kb_name": "test-kb"})

    assert result["error_code"] == "QUERY_SYNTAX"
    assert result["retryable"] is False
    assert "query is empty" in result["error"].lower()
    assert "at least one search term" in result["suggestion"]
