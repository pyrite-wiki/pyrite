"""A key the file does not carry is not among a read's fields; Pyrite's reading goes under derived (#2379).

Covers:
1. Absent keys with a default (`importance`, `lifecycle`, `status`, `priority`,
   `research_status`, `rank`, etc.)
2. Absent timestamps (`created_at`, `updated_at`)
3. Scalar where the type wants a list (`tags: Foo`, `sources`, `aliases`, kb.yaml `list`)
4. kb.yaml-only type
5. Plugin type (`backlog_item`)
6. Type with no defaults (`note` without `importance` / `lifecycle`)
7. Echoing the whole read without `id` leaves the file byte-identical
8. File created by Pyrite reads its written defaults as fields
9. `fields=` projection keeps `derived` limited to the projected keys
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pyrite.cli import app as cli_app
from pyrite.config import KBConfig, KBType, PyriteConfig, Settings, save_config
from pyrite.read_cli import app as read_cli_app
from pyrite.server.api import create_app
from pyrite.server.mcp_server import PyriteMCPServer
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager

KB = "k"

KB_YAML = """name: k
kb_type: generic
types:
  note:
    fields:
      items:
        type: list
  custom_type:
    fields:
      stage:
        type: select
        options: [draft, final]
        default: draft
      labels:
        type: list
"""


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]):
    home = tmp_path / "home"
    home.mkdir()
    for var in ("HOME", "PYRITE_CONFIG_DIR", "PYRITE_DATA_DIR"):
        monkeypatch.setenv(var, str(home))
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    (kb_dir / "kb.yaml").write_text(KB_YAML, encoding="utf-8")
    for rel, content in files.items():
        p = kb_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    db_path = home / "index.db"
    cfg = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB, path=kb_dir, kb_type=KBType.GENERIC)],
        settings=Settings(index_path=db_path, auto_embed=False),
    )
    save_config(cfg)
    db = PyriteDB(db_path)
    try:
        db.insert_new_kb(KB, "generic", str(kb_dir), "")
        IndexManager(db, cfg).index_all()
    finally:
        db.close()
    return cfg, kb_dir


@pytest.mark.parametrize(
    ("entry_id", "content", "absent_keys", "expected_derived"),
    [
        (
            "hand-task",
            "---\nid: hand-task\ntitle: Hand Task\ntype: task\n---\nBody.\n",
            {"importance", "lifecycle", "status", "priority", "created_at", "updated_at"},
            {"importance": 5, "lifecycle": "active", "status": "open", "priority": 5},
        ),
        (
            "hand-person",
            "---\nid: hand-person\ntitle: Hand Person\ntype: person\n---\nBody.\n",
            {"importance", "lifecycle", "research_status", "created_at", "updated_at"},
            {"importance": 5, "lifecycle": "active", "research_status": "stub"},
        ),
        (
            "hand-backlog",
            "---\nid: hand-backlog\ntitle: Hand Backlog\ntype: backlog_item\n---\nBody.\n",
            {"importance", "lifecycle", "status", "priority", "rank", "created_at", "updated_at"},
            {
                "importance": 5,
                "lifecycle": "active",
                "status": "proposed",
                "priority": "medium",
                "rank": 0,
            },
        ),
        (
            "hand-note",
            "---\nid: hand-note\ntitle: Hand Note\ntype: note\n---\nBody.\n",
            {"importance", "lifecycle", "created_at", "updated_at", "tags", "sources", "aliases"},
            {"importance": 5, "lifecycle": "active"},
        ),
        (
            "hand-custom",
            "---\nid: hand-custom\ntitle: Hand Custom\ntype: custom_type\nlabels: solo\n---\nBody.\n",
            {"importance", "lifecycle", "created_at", "updated_at"},
            {"importance": 5, "lifecycle": "active", "labels": ["solo"]},
        ),
    ],
)
def test_absent_keys_omitted_and_derived_populated_across_surfaces(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry_id: str,
    content: str,
    absent_keys: set[str],
    expected_derived: dict,
):
    cfg, kb_dir = _setup(tmp_path, monkeypatch, {f"{entry_id}.md": content})
    entry_file = kb_dir / f"{entry_id}.md"
    original_bytes = entry_file.read_bytes()
    runner = CliRunner()

    # CLI `pyrite get`
    cli_res = runner.invoke(cli_app, ["get", entry_id, "-k", KB, "--format", "json"])
    assert cli_res.exit_code == 0, cli_res.output
    cli_entry = json.loads(cli_res.output)
    for k in absent_keys:
        assert k not in cli_entry, (entry_id, k, cli_entry)
    for k, v in expected_derived.items():
        assert cli_entry["derived"][k] == v, (entry_id, k, cli_entry["derived"])

    # CLI `pyrite-read get`
    read_res = runner.invoke(read_cli_app, ["get", entry_id, "-k", KB, "--format", "json"])
    assert read_res.exit_code == 0, read_res.output
    read_entry = json.loads(read_res.output)
    for k in absent_keys:
        assert k not in read_entry, (entry_id, k, read_entry)
    for k, v in expected_derived.items():
        assert read_entry["derived"][k] == v

    # REST `GET /api/entries/{id}`
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.get(f"/api/entries/{entry_id}?kb={KB}")
        assert resp.status_code == 200, resp.text
        rest_entry = resp.json()
        for k in absent_keys:
            assert k not in rest_entry, (entry_id, k, rest_entry)
        for k, v in expected_derived.items():
            assert rest_entry["derived"][k] == v

    # MCP `kb_get` + echo without `id` to `kb_update` leaves bytes identical
    mcp = PyriteMCPServer(cfg, tier="write")
    try:
        mcp_entry = mcp._dispatch_tool("kb_get", {"entry_id": entry_id, "kb": KB})["entry"]
        for k in absent_keys:
            assert k not in mcp_entry, (entry_id, k, mcp_entry)
        for k, v in expected_derived.items():
            assert mcp_entry["derived"][k] == v

        echo = {k: v for k, v in mcp_entry.items() if k != "id"}
        echo["entry_id"] = entry_id
        echo["kb_name"] = KB
        upd = mcp._dispatch_tool("kb_update", echo)
        assert upd.get("updated"), upd
        assert entry_file.read_bytes() == original_bytes, (
            entry_id,
            entry_file.read_text(encoding="utf-8"),
        )
    finally:
        mcp.close()


def test_scalar_list_fields_keep_file_value_and_put_list_in_derived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg, _kb_dir = _setup(
        tmp_path,
        monkeypatch,
        {
            "scalar.md": (
                "---\nid: scalar\ntitle: Scalar\ntype: note\n"
                "tags: Foo\naliases: Bar\nitems: solo\n---\nBody.\n"
            )
        },
    )
    mcp = PyriteMCPServer(cfg, tier="read")
    try:
        entry = mcp._dispatch_tool("kb_get", {"entry_id": "scalar", "kb": KB})["entry"]
        assert entry["tags"] == "Foo"
        assert entry["aliases"] == "Bar"
        assert entry["derived"]["tags"] == ["Foo"]
        assert entry["derived"]["aliases"] == ["Bar"]
        assert entry["derived"]["items"] == ["solo"]
    finally:
        mcp.close()


def test_fields_projection_limits_derived_to_projected_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg, _kb_dir = _setup(
        tmp_path,
        monkeypatch,
        {"hand-task.md": "---\nid: hand-task\ntitle: Hand Task\ntype: task\n---\nBody.\n"},
    )
    mcp = PyriteMCPServer(cfg, tier="read")
    try:
        projected = mcp._dispatch_tool(
            "kb_get", {"entry_id": "hand-task", "kb": KB, "fields": ["title", "importance"]}
        )["entry"]
        assert "importance" not in projected
        assert projected["derived"] == {"importance": 5}

        no_derived = mcp._dispatch_tool(
            "kb_get", {"entry_id": "hand-task", "kb": KB, "fields": ["title"]}
        )["entry"]
        assert "derived" not in no_derived
    finally:
        mcp.close()


def test_created_entry_reads_written_defaults_as_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg, _kb_dir = _setup(tmp_path, monkeypatch, {})
    mcp = PyriteMCPServer(cfg, tier="write")
    try:
        created = mcp._dispatch_tool(
            "kb_create",
            {
                "kb_name": KB,
                "entry_type": "task",
                "title": "Created Task",
                "allow_undeclared": True,
            },
        )
        assert created.get("created"), created
        entry_id = created.get("entry_id") or created["id"]
        got = mcp._dispatch_tool("kb_get", {"entry_id": entry_id, "kb": KB})["entry"]
        # Created task wrote importance, status, priority, lifecycle into the file
        assert got["importance"] == 5
        assert got["status"] == "open"
        assert got["priority"] == 5
        assert "importance" not in got.get("derived", {})
    finally:
        mcp.close()
