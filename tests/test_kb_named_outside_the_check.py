"""A KB named outside the dispatcher's KB arguments still meets the one
presence check (#2403 core slice, fix round 2).

The MCP dispatcher resolves every KB named under ``KB_ARGUMENT_NAMES``, so a
KB whose folder is gone is refused there with ``KB_UNREADABLE``. A tool that
names its KB another way (``name`` on the ``kb_registry_*`` tools, the
``entries[].kb_name`` pairs of ``kb_batch_read``) is not seen by that check,
and must ask the resolver itself or be a listed opt-out (a report, or a
removal). The scope gate in ``tests/test_mcp_tool_registry_is_scoped.py``
already lists every such tool; ``PRESENCE`` below classifies each one, and
the first test fails when a tool is added there without being classified
here.
"""

from __future__ import annotations

import shutil

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.models import NoteEntry
from pyrite.server.mcp_server import PyriteMCPServer
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository
from tests.test_mcp_tool_registry_is_scoped import (
    ADMIN_TOOLS_NAMING_KB_OUTSIDE_THE_CHECK,
    NESTED_KB_PATHS_FILTERED_BY_THE_HANDLER,
)

GONE_SHAPES = ("missing", "file", "dangling-link")
KB = "gone"
ENTRY = "kept-entry"

#: Each MCP tool that names a KB outside ``KB_ARGUMENT_NAMES``: does it ask
#: the one resolver for the folder ("resolves"), or opt out, and why.
PRESENCE: dict[str, str] = {
    "kb_registry_reindex": "resolves: a reindex reads the KB's files",
    "kb_batch_read": "resolves: each readable pair's KB, before any row is read",
    "kb_registry_health": "opts out: the report a gone folder is for (path_exists false)",
    "kb_registry_remove": "opts out: a removal, which must work for a gone folder",
    "kb_registry_add": "opts out: `name` is a new KB, not a registered one",
}


def _make_gone(path, shape: str) -> None:
    shutil.rmtree(path)
    if shape == "file":
        path.write_text("not a folder\n")
    elif shape == "dangling-link":
        path.symlink_to(path.parent / "nowhere-at-all")


@pytest.fixture
def world(tmp_path):
    """A KB ``gone`` with one indexed entry, and an admin-tier server."""
    folder = tmp_path / KB
    folder.mkdir()
    kb = KBConfig(name=KB, path=folder, kb_type="generic")
    config = PyriteConfig(knowledge_bases=[kb], settings=Settings(index_path=tmp_path / "i.db"))
    KBRepository(kb).save(NoteEntry(id=ENTRY, title="Kept", body="b"))
    db = PyriteDB(config.settings.index_path)
    IndexManager(db, config).sync_kb(kb)
    db.close()
    server = PyriteMCPServer(config=config, tier="admin")
    try:
        yield server, config, folder
    finally:
        server.close()


def _rows(config) -> list[str]:
    db = PyriteDB(config.settings.index_path)
    try:
        return [r["id"] for r in KBService(config, db).list_entries(kb_name=KB)]
    finally:
        db.close()


def test_every_tool_naming_a_kb_outside_the_check_is_classified():
    named_outside = set(ADMIN_TOOLS_NAMING_KB_OUTSIDE_THE_CHECK) | set(
        NESTED_KB_PATHS_FILTERED_BY_THE_HANDLER
    )
    assert set(PRESENCE) == named_outside
    assert all(r.startswith(("resolves: ", "opts out: ")) for r in PRESENCE.values())


@pytest.mark.parametrize("shape", GONE_SHAPES)
def test_kb_registry_reindex_answers_kb_unreadable_and_keeps_the_rows(world, shape):
    server, config, folder = world
    _make_gone(folder, shape)
    out = server._dispatch_tool("kb_registry_reindex", {"name": KB}, client_kind="local")
    assert out.get("error_code") == "KB_UNREADABLE", out
    assert out["retryable"] is False, out
    assert str(folder) not in str(out)
    assert _rows(config) == [ENTRY]


@pytest.mark.parametrize("shape", GONE_SHAPES)
def test_kb_batch_read_answers_kb_unreadable(world, shape):
    server, config, folder = world
    _make_gone(folder, shape)
    out = server._dispatch_tool(
        "kb_batch_read", {"entries": [{"entry_id": ENTRY, "kb_name": KB}]}, client_kind="local"
    )
    assert out.get("error_code") == "KB_UNREADABLE", out
    assert out["retryable"] is False, out
    assert str(folder) not in str(out)
    assert _rows(config) == [ENTRY]


@pytest.mark.control(reason="scope before presence: a pair the caller may not read stays a miss")
def test_kb_batch_read_keeps_a_kb_the_caller_may_not_read_a_plain_miss(world):
    server, _config, folder = world
    _make_gone(folder, "missing")
    out = server._dispatch_tool(
        "kb_batch_read",
        {"entries": [{"entry_id": ENTRY, "kb_name": KB}]},
        client_kind="local",
        readable_kbs={"other"},
    )
    assert out == {"entries": [], "found": 0, "not_found": [{"entry_id": ENTRY, "kb_name": KB}]}


@pytest.mark.control(reason="an unknown KB in a batch was a plain miss before, and still is")
def test_kb_batch_read_keeps_an_unknown_kb_a_plain_miss(world):
    server, _config, _folder = world
    out = server._dispatch_tool(
        "kb_batch_read", {"entries": [{"entry_id": ENTRY, "kb_name": "nope"}]}, client_kind="local"
    )
    assert out == {"entries": [], "found": 0, "not_found": [{"entry_id": ENTRY, "kb_name": "nope"}]}


@pytest.mark.control(reason="the registry's own NOT_FOUND for an unknown name is unchanged")
def test_kb_registry_reindex_keeps_its_answer_for_an_unknown_name(world):
    server, _config, _folder = world
    out = server._dispatch_tool("kb_registry_reindex", {"name": "nope"}, client_kind="local")
    assert out == {"error": "KB 'nope' not found", "error_code": "NOT_FOUND", "retryable": False}


@pytest.mark.control(reason="the opt-outs: each answered a gone folder before, and still must")
@pytest.mark.parametrize("shape", GONE_SHAPES)
def test_the_opt_outs_answer_for_a_gone_folder(world, shape):
    server, config, folder = world
    _make_gone(folder, shape)
    health = server._dispatch_tool("kb_registry_health", {"name": KB}, client_kind="local")
    assert health.get("error_code") is None, health
    assert health["healthy"] is False, health
    removed = server._dispatch_tool("kb_registry_remove", {"name": KB}, client_kind="local")
    # A KB from the config file is the operator's, so removal is refused as
    # PROTECTED: a refusal about the registration, never about the folder.
    assert removed.get("error_code") in (None, "PROTECTED"), removed


# ---------------------------------------------------------------------------
# REST: POST /api/entries/batch names its KBs in entries[].kb_name, below the
# top level where `_resolve_kb_names` looks (it reads path, query and
# top-level body keys only), so the read guard never resolved them.
# ---------------------------------------------------------------------------


def _batch(config, kb_name: str):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyrite.server.api import create_app

    with TestClient(create_app(config=config)) as client:
        return client.post(
            "/api/entries/batch", json={"entries": [{"entry_id": ENTRY, "kb_name": kb_name}]}
        )


@pytest.mark.parametrize("shape", GONE_SHAPES)
def test_rest_entries_batch_answers_kb_unreadable(world, shape):
    _server, config, folder = world
    _make_gone(folder, shape)
    response = _batch(config, KB)
    assert response.status_code == 500, response.text
    assert "KB_UNREADABLE" in response.text, response.text
    assert str(folder) not in response.text
    assert _rows(config) == [ENTRY]


@pytest.mark.control(reason="an unknown KB in a REST batch was a plain miss before, and still is")
def test_rest_entries_batch_keeps_an_unknown_kb_a_plain_miss(world):
    _server, config, _folder = world
    response = _batch(config, "nope")
    assert response.status_code == 200, response.text
    assert response.json()["not_found"] == [{"entry_id": ENTRY, "kb_name": "nope"}]
