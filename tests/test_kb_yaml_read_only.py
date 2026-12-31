"""read_only: true in kb.yaml makes a KB read-only; it can only add to the registry flag (#2577)."""

from __future__ import annotations

import pytest

from pyrite.config import KBConfig
from pyrite.exceptions import KBReadOnlyError
from pyrite.utils.kb_files import KBFileOutsideRootError
from tests._world import build_world

KB = "kb-ro"


def _build(
    tmp_path, *, registry_read_only: bool = False, kb_yaml: str | None = None, rest: bool = False
):
    root = tmp_path / KB
    root.mkdir()
    if kb_yaml is not None:
        (root / "kb.yaml").write_text(kb_yaml)
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name=KB, path=root, kb_type="generic", read_only=registry_read_only)],
        rest=rest,
    )
    return world, root


def test_kb_yaml_read_only_refuses_cli_mcp_and_rest_writes(tmp_path):
    world, root = _build(tmp_path, registry_read_only=False, kb_yaml="read_only: true\n", rest=True)
    try:
        # CLI write refused
        cli_res = world.cli("create", "-t", "note", "--title", "Blocked", "-k", KB)
        assert cli_res.exit_code != 0
        assert "READ_ONLY" in cli_res.output

        # MCP write refused
        mcp_res = world.mcp("write")._dispatch_tool(
            "kb_create",
            {"kb_name": KB, "entry_type": "note", "title": "Blocked", "body": "x"},
            client_kind="local",
        )
        assert mcp_res.get("error_code") == "KB_READ_ONLY", mcp_res

        # REST write refused
        rest_res = world.client.post(
            "/api/entries",
            json={"kb": KB, "entry_type": "note", "title": "Blocked", "body": "x"},
        )
        assert rest_res.status_code == 403, rest_res.text
        detail = rest_res.json().get("detail") or rest_res.json()
        assert detail.get("code") == "KB_READ_ONLY" or detail.get("error_code") == "KB_READ_ONLY", (
            rest_res.json()
        )

        # refuse_writes raises KBReadOnlyError directly
        with pytest.raises(KBReadOnlyError):
            world.config.require_kb(KB).refuse_writes()
    finally:
        world.close()


def test_kb_yaml_read_only_false_never_lifts_registry_true(tmp_path):
    world, _ = _build(tmp_path, registry_read_only=True, kb_yaml="read_only: false\n")
    try:
        with pytest.raises(KBReadOnlyError):
            world.config.require_kb(KB).refuse_writes()
        mcp_res = world.mcp("write")._dispatch_tool(
            "kb_create",
            {"kb_name": KB, "entry_type": "note", "title": "Still blocked", "body": "x"},
            client_kind="local",
        )
        assert mcp_res.get("error_code") == "KB_READ_ONLY", mcp_res
    finally:
        world.close()


def test_kb_yaml_read_only_allows_index_sync_and_reads(tmp_path):
    world, root = _build(tmp_path, registry_read_only=False, kb_yaml="read_only: true\n")
    try:
        (root / "hello.md").write_text("---\nid: hello\ntitle: Hello\ntype: note\n---\nbody\n")
        sync_cli = world.cli("index", "sync", "-k", KB)
        assert sync_cli.exit_code == 0, sync_cli.output

        sync_mcp = world.mcp("admin")._dispatch_tool(
            "kb_index_sync", {"kb_name": KB}, client_kind="local"
        )
        assert "error_code" not in sync_mcp, sync_mcp

        got = world.mcp("read")._dispatch_tool(
            "kb_get", {"kb_name": KB, "entry_id": "hello"}, client_kind="local"
        )
        assert got["entry"]["id"] == "hello"
    finally:
        world.close()


def test_kb_yaml_read_only_uses_read_kb_yaml_containment(tmp_path):
    outside = tmp_path / "outside.yaml"
    outside.write_text("read_only: false\n")
    root = tmp_path / KB
    root.mkdir()
    (root / "kb.yaml").symlink_to(outside)
    kb = KBConfig(name=KB, path=root, kb_type="generic", read_only=False)
    with pytest.raises(KBFileOutsideRootError):
        kb.refuse_writes()
