"""An unqualified id lookup whose id is indexed in a gone KB answers KB_UNREADABLE (#2585)."""

from __future__ import annotations

import json
import shutil

import pytest
from typer.testing import CliRunner

from pyrite.cli import app
from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import EntryNotFoundError, KBFolderMissingError
from pyrite.models import NoteEntry
from pyrite.server.mcp_server import PyriteMCPServer
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository

GONE_SHAPES = ("missing", "file", "dangling-link")
GONE_KB = "gone"
HEALTHY_KB = "healthy"
GONE_ENTRY = "alpha"
HEALTHY_ENTRY = "beta"


def _make_gone(path, shape: str) -> None:
    shutil.rmtree(path)
    if shape == "file":
        path.write_text("not a folder\n")
    elif shape == "dangling-link":
        path.symlink_to(path.parent / "nowhere-at-all")


def _setup_kb(tmp_path, name: str, entries: list[str]) -> tuple[KBConfig, object]:
    folder = tmp_path / name
    folder.mkdir()
    kb = KBConfig(name=name, path=folder, kb_type="generic")
    repo = KBRepository(kb)
    for eid in entries:
        repo.save(NoteEntry(id=eid, title=eid.title(), body=f"body of {eid}"))
    return kb, folder


@pytest.fixture
def world(tmp_path):
    """A healthy KB and a gone KB, both indexed, with an admin-tier MCP server."""
    healthy_kb, healthy_folder = _setup_kb(tmp_path, HEALTHY_KB, [HEALTHY_ENTRY])
    gone_kb, gone_folder = _setup_kb(tmp_path, GONE_KB, [GONE_ENTRY])
    config = PyriteConfig(
        knowledge_bases=[healthy_kb, gone_kb],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    db = PyriteDB(config.settings.index_path)
    idx = IndexManager(db, config)
    idx.sync_kb(healthy_kb)
    idx.sync_kb(gone_kb)
    db.close()
    server = PyriteMCPServer(config=config, tier="admin")
    try:
        yield server, config, gone_folder, healthy_folder
    finally:
        server.close()


@pytest.mark.parametrize("shape", GONE_SHAPES)
@pytest.mark.parametrize("tool", ["kb_get", "kb_read_body", "kb_backlinks"])
def test_unqualified_mcp_lookup_answers_kb_unreadable_when_folder_gone(world, shape, tool):
    server, config, gone_folder, _ = world
    _make_gone(gone_folder, shape)
    out = server._dispatch_tool(tool, {"entry_id": GONE_ENTRY}, client_kind="local")
    assert out.get("error_code") == "KB_UNREADABLE", out
    assert str(gone_folder) not in str(out)
    db = PyriteDB(config.settings.index_path)
    try:
        assert [r["id"] for r in KBService(config, db).list_entries(kb_name=GONE_KB)] == [
            GONE_ENTRY
        ]
    finally:
        db.close()


@pytest.mark.parametrize("shape", GONE_SHAPES)
def test_service_locate_and_read_entry_raise_kb_folder_missing(world, shape):
    _, config, gone_folder, _ = world
    _make_gone(gone_folder, shape)
    db = PyriteDB(config.settings.index_path)
    try:
        svc = KBService(config, db)
        with pytest.raises(KBFolderMissingError) as exc_info:
            svc.read_entry(GONE_ENTRY, readable_kbs=None)
        assert exc_info.value.error_code == "KB_UNREADABLE"

        with pytest.raises(KBFolderMissingError) as exc_info:
            svc.locate(GONE_ENTRY, readable_kbs=None)
        assert exc_info.value.error_code == "KB_UNREADABLE"
    finally:
        db.close()


def test_unqualified_lookup_still_serves_healthy_kb_entry(world):
    server, _, gone_folder, _ = world
    _make_gone(gone_folder, "missing")
    out = server._dispatch_tool("kb_get", {"entry_id": HEALTHY_ENTRY}, client_kind="local")
    assert "error_code" not in out, out
    assert out["entry"]["id"] == HEALTHY_ENTRY


def test_unqualified_lookup_does_not_answer_from_healthy_when_duplicate_in_gone_kb(tmp_path):
    healthy_kb, _ = _setup_kb(tmp_path, HEALTHY_KB, [GONE_ENTRY])
    gone_kb, gone_folder = _setup_kb(tmp_path, GONE_KB, [GONE_ENTRY])
    config = PyriteConfig(
        knowledge_bases=[healthy_kb, gone_kb],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    db = PyriteDB(config.settings.index_path)
    idx = IndexManager(db, config)
    idx.sync_kb(healthy_kb)
    idx.sync_kb(gone_kb)
    db.close()
    _make_gone(gone_folder, "missing")
    server = PyriteMCPServer(config=config, tier="admin")
    try:
        out = server._dispatch_tool("kb_get", {"entry_id": GONE_ENTRY}, client_kind="local")
        assert out.get("error_code") == "KB_UNREADABLE", out
    finally:
        server.close()


def test_unqualified_lookup_conceals_gone_kb_outside_readable_kbs(world):
    _, config, gone_folder, _ = world
    _make_gone(gone_folder, "missing")
    db = PyriteDB(config.settings.index_path)
    try:
        svc = KBService(config, db)
        with pytest.raises(EntryNotFoundError):
            svc.read_entry(GONE_ENTRY, readable_kbs={HEALTHY_KB})
        with pytest.raises(EntryNotFoundError):
            svc.locate(GONE_ENTRY, readable_kbs={HEALTHY_KB})
    finally:
        db.close()


def test_cli_get_unqualified_gone_kb_answers_kb_unreadable(world, tmp_path, monkeypatch):
    import pyrite.config as config_module

    _, config, gone_folder, healthy_folder = world
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    cfg_file = cfg_dir / "config.yaml"
    cfg_file.write_text(
        f"settings:\n  index_path: {config.settings.index_path}\n"
        f"knowledge_bases:\n"
        f"  - name: {HEALTHY_KB}\n    path: {healthy_folder}\n"
        f"  - name: {GONE_KB}\n    path: {gone_folder}\n"
    )
    _make_gone(gone_folder, "missing")
    monkeypatch.setenv("PYRITE_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("PYRITE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config_module, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config_module, "CONFIG_FILE", cfg_file)
    result = CliRunner().invoke(app, ["get", GONE_ENTRY, "--format", "json"])
    assert result.exit_code != 0
    payload = json.loads(result.output)
    assert payload.get("error_code") == "KB_UNREADABLE", payload
