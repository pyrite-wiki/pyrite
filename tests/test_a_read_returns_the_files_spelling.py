"""A single read returns the file's parsed YAML value for a key the file carries (#2376, #1696).

Every shape from docs/json-contracts.md plus the core `importance: high` and
`created_at: ...Z` shapes is tested across CLI (`pyrite get`, `pyrite update -f`),
MCP (`kb_get`, `kb_update` without `id`), and REST (`GET /api/entries/{id}`,
`PATCH /api/entries/{id}`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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
      priority:
        type: number
      done:
        type: checkbox
"""

#: (shape_id, entry_type, yaml_line, field, expected_read_value)
SHAPES: list[tuple[str, str, str, str, Any]] = [
    ("quoted_pos_number", "note", 'priority: "7"', "priority", "7"),
    ("quoted_neg_number", "note", 'priority: "-7"', "priority", "-7"),
    ("task_word_priority", "task", "priority: high", "priority", "high"),
    ("task_p1_priority", "task", "priority: P1", "priority", "P1"),
    ("task_zero_padded", "task", 'priority: "007"', "priority", "007"),
    ("task_plus_sign", "task", 'priority: "+7"', "priority", "+7"),
    ("task_exponent", "task", 'priority: "1e1"', "priority", "1e1"),
    ("quoted_true", "note", 'done: "true"', "done", "true"),
    ("quoted_false", "note", 'done: "false"', "done", "false"),
    ("quoted_one", "note", 'done: "1"', "done", "1"),
    ("quoted_zero", "note", 'done: "0"', "done", "0"),
    ("unquoted_one_checkbox", "note", "done: 1", "done", 1),
    ("unquoted_zero_checkbox", "note", "done: 0", "done", 0),
    ("bool_true_in_number", "note", "priority: true", "priority", True),
    ("bool_false_in_number", "note", "priority: false", "priority", False),
    ("core_importance_word", "note", "importance: high", "importance", "high"),
    (
        "timestamp_z",
        "note",
        "created_at: 2026-01-01T10:00:00Z",
        "created_at",
        "2026-01-01T10:00:00+00:00",
    ),
]


def _setup_kb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry_type: str, yaml_line: str):
    home = tmp_path / "home"
    home.mkdir()
    for var in ("HOME", "PYRITE_CONFIG_DIR", "PYRITE_DATA_DIR"):
        monkeypatch.setenv(var, str(home))
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    (kb_dir / "kb.yaml").write_text(KB_YAML, encoding="utf-8")
    entry_file = kb_dir / "probe.md"
    status_line = "status: open\n" if entry_type == "task" else ""
    original_text = (
        f"---\nid: probe\ntitle: Probe\ntype: {entry_type}\n{status_line}{yaml_line}\n---\nBody.\n"
    )
    entry_file.write_text(original_text, encoding="utf-8")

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
    return cfg, entry_file, original_text.encode("utf-8")


def _cli_field_arg(field: str, value: Any) -> str:
    if isinstance(value, bool):
        return f"{field}={'true' if value else 'false'}"
    if isinstance(value, str):
        if (
            value in ("true", "false")
            or value.lstrip("+-").replace(".", "", 1).isdigit()
            or value == "1e1"
        ):
            return f'{field}="{value}"'
        return f"{field}={value}"
    return f"{field}={value}"


def _entry_val(entry: dict[str, Any], field: str) -> Any:
    if field in entry:
        return entry[field]
    return (entry.get("metadata") or {})[field]


@pytest.mark.parametrize(("shape_id", "entry_type", "yaml_line", "field", "expected"), SHAPES)
def test_cli_mcp_rest_read_and_echo_keep_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shape_id: str,
    entry_type: str,
    yaml_line: str,
    field: str,
    expected: Any,
):
    cfg, entry_file, original_bytes = _setup_kb(tmp_path, monkeypatch, entry_type, yaml_line)
    runner = CliRunner()

    # 1. CLI (`pyrite get`, `pyrite-read get`, `pyrite update -f`)
    get_res = runner.invoke(cli_app, ["get", "probe", "-k", KB, "--format", "json"])
    assert get_res.exit_code == 0, get_res.output
    cli_entry = json.loads(get_res.output)
    cli_entry = cli_entry.get("entry", cli_entry)
    got_cli = _entry_val(cli_entry, field)
    assert got_cli == expected and type(got_cli) is type(expected), (
        shape_id,
        got_cli,
    )

    read_res = runner.invoke(read_cli_app, ["get", "probe", "-k", KB, "--format", "json"])
    assert read_res.exit_code == 0, read_res.output
    read_entry = json.loads(read_res.output)
    read_entry = read_entry.get("entry", read_entry)
    got_read = _entry_val(read_entry, field)
    assert got_read == expected and type(got_read) is type(expected)

    if not isinstance(expected, bool) and str(expected) not in ("true", "false"):
        # CLI -f parses "true"/"false" as bool or string depending on type; test
        # CLI -f echo for non-ambiguous values, and MCP/REST for all values.
        upd_res = runner.invoke(
            cli_app, ["update", "probe", "-k", KB, "-f", _cli_field_arg(field, expected)]
        )
        assert upd_res.exit_code == 0, upd_res.output
        assert entry_file.read_bytes() == original_bytes, (
            shape_id,
            entry_file.read_text(encoding="utf-8"),
        )

    # 2. MCP (`kb_get`, `kb_update` without `id`)
    mcp = PyriteMCPServer(cfg, tier="write")
    try:
        got = mcp._dispatch_tool("kb_get", {"entry_id": "probe", "kb": KB})
        mcp_entry = got["entry"]
        got_mcp = _entry_val(mcp_entry, field)
        assert got_mcp == expected and type(got_mcp) is type(expected), (
            shape_id,
            got_mcp,
        )
        upd = mcp._dispatch_tool("kb_update", {"entry_id": "probe", "kb_name": KB, field: got_mcp})
        assert upd.get("updated"), upd
        assert entry_file.read_bytes() == original_bytes, (
            shape_id,
            entry_file.read_text(encoding="utf-8"),
        )
    finally:
        mcp.close()

    # 3. REST (`GET /api/entries/{id}`, `PATCH /api/entries/{id}`)
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.get(f"/api/entries/probe?kb={KB}")
        assert resp.status_code == 200, resp.text
        rest_body = resp.json()
        rest_entry = rest_body.get("entry", rest_body)
        got_rest = _entry_val(rest_entry, field)
        assert got_rest == expected and type(got_rest) is type(expected), (
            shape_id,
            got_rest,
        )
        patch_resp = client.patch(
            "/api/entries/probe",
            json={"kb": KB, "op": "set", "field": field, "value": got_rest},
        )
        assert patch_resp.status_code == 200, patch_resp.text
        assert entry_file.read_bytes() == original_bytes, (
            shape_id,
            entry_file.read_text(encoding="utf-8"),
        )


def test_task_list_and_entry_warnings_keep_derived_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg, _entry_file, _orig = _setup_kb(
        tmp_path, monkeypatch, "task", "priority: high\nimportance: high"
    )
    mcp = PyriteMCPServer(cfg, tier="read")
    try:
        got = mcp._dispatch_tool("kb_get", {"entry_id": "probe", "kb": KB})
        entry = got["entry"]
        assert entry["priority"] == "high"
        assert entry["importance"] == "high"
        assert any("importance" in str(w) for w in entry.get("entry_warnings", [])), entry

        listed = mcp._dispatch_tool("kb_list_entries", {"kb": KB, "entry_type": "task"})
        row = listed["entries"][0]
        assert row["priority"] == 7

        tasks = mcp._dispatch_tool("task_list", {"kb": KB})
        assert tasks["tasks"][0]["priority"] == 7
    finally:
        mcp.close()
