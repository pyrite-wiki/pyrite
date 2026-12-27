"""MCP synchronous sync settles embedding debt without requiring a CLI (#1277)."""

import json
import sqlite3
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.services.embedding_worker import EmbeddingWorker
from tests._world import build_world
from tests.search_verdict_seed import install_fake_model

pytestmark = pytest.mark.embeddings


def test_foreground_sync_paths_use_the_shared_drain():
    """A direct file sync in a front end silently strands queued API writes."""
    package = Path(__file__).resolve().parents[1] / "pyrite"
    bypasses = [
        str(path.relative_to(package))
        for surface in ("cli", "server")
        for path in (package / surface).rglob("*.py")
        if ".sync_incremental(" in path.read_text(encoding="utf-8")
    ]
    assert not bypasses, f"Use sync_and_settle in {bypasses}"


@pytest.fixture
def auto_embed():
    return True


@pytest.fixture
def mcp_world(tmp_path, monkeypatch, auto_embed):
    install_fake_model(monkeypatch)
    monkeypatch.setenv("PYRITE_AUTO_EMBED", "1" if auto_embed else "0")
    world = build_world(
        tmp_path,
        kbs=[KBConfig(name="notes", path=tmp_path / "notes", kb_type="generic")],
        settings={"auto_embed": auto_embed},
        rest=False,
    )
    try:
        server = world.mcp(tier="admin")
        server._dispatch_tool("kb_orient", {"kb_name": "notes"})
        yield world, server
    finally:
        world.close()


def _create(server, title="Kestrel"):
    result = server._dispatch_tool(
        "kb_create",
        {
            "kb_name": "notes",
            "entry_type": "note",
            "title": title,
            "body": "A small falcon hovers while hunting.",
        },
    )
    assert "entry_id" in result, result
    return result["entry_id"]


def _add_file(world):
    (world.kb_path("notes") / "handwritten.md").write_text(
        "---\nid: handwritten\ntitle: Kestrel\ntype: note\n---\n"
        "A small falcon hovers while hunting.\n"
    )


@pytest.mark.parametrize("source", ["mcp", "file"])
def test_mcp_sync_makes_written_entries_semantically_searchable(mcp_world, source):
    world, server = mcp_world
    if not server.db.vec_available:
        pytest.skip("sqlite-vec unavailable; the vector leg cannot run")
    if source == "mcp":
        ids = {_create(server), _create(server, "Falcon")}
        assert EmbeddingWorker(server.db).get_status()["pending"] == 2
    else:
        ids = {"handwritten"}
        _add_file(world)

    result = server._dispatch_tool("kb_index_sync", {"kb_name": "notes"})

    assert result["synced"] is True, result
    assert isinstance(result.get("embedded"), int), result
    assert result["embedded"] >= len(ids)
    assert result["pending"] == 0
    assert "embedding_skipped" not in result
    found = server._dispatch_tool(
        "kb_search", {"kb_name": "notes", "query": "birds of prey", "mode": "semantic"}
    )
    assert ids <= {row["id"] for row in found["results"]}, found
    assert all("similarity" in row for row in found["results"]), found


@pytest.mark.control(reason="CLI sync already drained queued writes even when no file changed")
def test_cli_sync_embeds_a_queued_write_without_a_file_change(mcp_world):
    world, server = mcp_world
    if not server.db.vec_available:
        pytest.skip("sqlite-vec unavailable; the vector leg cannot run")
    entry_id = _create(server)
    queue = EmbeddingWorker(server.db)
    assert queue.get_status()["pending"] == 1

    result = world.cli("index", "sync", "-k", "notes", "--format", "json", "--confirm", entry_id)

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert (report["added"], report["updated"], report["removed"]) == (0, 0, 0)
    assert report["confirm"]["entries"][0]["embedding"] == "embedded"
    assert queue.get_status()["pending"] == 0


@pytest.mark.parametrize("auto_embed", [False])
def test_disabled_auto_embed_reports_skip_without_queueing(mcp_world):
    _, server = mcp_world
    entry_id = _create(server)
    assert EmbeddingWorker(server.db).get_status()["pending"] == 0

    result = server._dispatch_tool("kb_index_sync", {"kb_name": "notes"})

    assert result["synced"] is True, result
    assert result.get("embedding_skipped") == "disabled", result
    assert result["embedded"] == 0
    assert result["pending"] == 0
    assert not server.db.backend.has_embeddings("notes")

    # Work queued before automatic embedding was turned off is still owed.
    EmbeddingWorker(server.db).enqueue(entry_id, "notes")
    again = server._dispatch_tool("kb_index_sync", {"kb_name": "notes"})
    assert again["pending"] == 1
    assert again["embedded"] == 0


@pytest.mark.parametrize("reason", ["dependency_missing", "model_unreachable"])
def test_embedding_failure_keeps_sync_success_and_reports_debt(mcp_world, monkeypatch, reason):
    import pyrite.services.embedding_service as es

    _, server = mcp_world
    if reason == "model_unreachable" and not server.db.vec_available:
        pytest.skip("sqlite-vec unavailable; cannot reach the model leg")
    _create(server)
    if reason == "dependency_missing":
        monkeypatch.setattr(es, "is_available", lambda: False)
    else:

        def unavailable_model(name):
            raise OSError("model is unavailable offline")

        monkeypatch.setattr(es, "_load_model", unavailable_model)

    result = server._dispatch_tool("kb_index_sync", {"kb_name": "notes"})

    assert result["synced"] is True, result
    assert result.get("embedding_skipped") == reason, result
    assert result["embedded"] == 0
    assert result["pending"] == 1
    assert EmbeddingWorker(server.db).has_pending()


@pytest.mark.parametrize("options", [{}, {"mode": "semantic"}], ids=["default-hybrid", "semantic"])
def test_no_embeddings_warning_names_cli_and_mcp_remedies(mcp_world, options):
    _, server = mcp_world
    entry_id = _create(server)

    # Match the note's body so the default hybrid search warns even with a keyword hit.
    result = server._dispatch_tool("kb_search", {"kb_name": "notes", "query": "falcon", **options})
    if not options:
        assert [hit["id"] for hit in result["results"]] == [entry_id], result

    warning = " ".join(result.get("warnings", []))
    assert "pyrite index embed" in warning, result
    assert "kb_index_sync" in warning, result


def test_unreadable_queue_does_not_report_zero_pending(mcp_world):
    _, server = mcp_world
    _create(server)

    def refuse_queue_read(action, table, *args):
        if action == sqlite3.SQLITE_READ and table == "embed_queue":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with server.db._raw_cursor() as cursor:
        cursor.connection.set_authorizer(refuse_queue_read)
        try:
            result = server._dispatch_tool("kb_index_sync", {"kb_name": "notes"})
        finally:
            cursor.connection.set_authorizer(None)

    assert result["synced"] is True, result
    assert result["pending"] is None, result
    assert EmbeddingWorker(server.db).has_pending()


@pytest.mark.control(reason="REST wait=true must keep draining only queued writes")
def test_rest_wait_does_not_embed_files_added_by_hand(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    install_fake_model(monkeypatch)
    world = build_world(
        tmp_path,
        kbs=[KBConfig(name="notes", path=tmp_path / "notes", kb_type="generic")],
        settings={"auto_embed": True},
    )
    try:
        if not world.db.vec_available:
            pytest.skip("sqlite-vec unavailable")
        _add_file(world)
        response = world.client.post("/api/index/sync?wait=true")
        assert response.status_code == 200, response.text
        assert world.db.get_entry("handwritten", "notes")
        assert not world.db.backend.has_embeddings("notes")
    finally:
        world.close()
