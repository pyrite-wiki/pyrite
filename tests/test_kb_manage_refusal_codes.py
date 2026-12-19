"""MCP ``kb_manage`` schema refusals carry their class's error code (#2227).

Before this fix the schema actions answered no ``error_code`` at all
(``remove_type``'s returned dict) or flattened every ``PyriteError`` to
``OPERATION_FAILED``. Each refusal now carries its own code, and the rows
whose released code was ``OPERATION_FAILED`` keep it in
``legacy_error_code`` until 0.28 (the ``_kb_commit`` precedent).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.server.mcp_server import PyriteMCPServer

KB = "w"
KB_YAML = "name: w\ntypes:\n  memo:\n    description: A memo\n"


@pytest.fixture
def server_factory(tmp_path: Path):
    servers: list[PyriteMCPServer] = []

    def make(*, read_only: bool = False, folder_gone: bool = False, shape: str = "missing"):
        kb = tmp_path / KB
        kb.mkdir()
        (kb / "kb.yaml").write_text(KB_YAML)
        if folder_gone:
            shutil.rmtree(kb)
            if shape == "file":
                kb.write_text("not a folder\n")
            elif shape == "dangling-link":
                kb.symlink_to(tmp_path / "nowhere-at-all")
        config = PyriteConfig(
            knowledge_bases=[KBConfig(name=KB, path=kb, kb_type="generic", read_only=read_only)],
            settings=Settings(index_path=tmp_path / "index.db"),
        )
        server = PyriteMCPServer(config=config, tier="admin")
        servers.append(server)
        return server, kb

    yield make
    for server in servers:
        server.close()


def _call(server, args):
    return server._dispatch_tool("kb_manage", {"kb_name": KB, **args}, client_kind="local")


@pytest.mark.parametrize(
    ("args", "code", "legacy"),
    [
        pytest.param(
            {"action": "add_type", "type_name": "memo", "type_def": {}},
            "VALIDATION_FAILED",
            "OPERATION_FAILED",
            id="add_type-existing",
        ),
        pytest.param(
            {"action": "add_type", "type_name": "extra", "type_def": {"fields": {"tags": "x"}}},
            "VALIDATION_FAILED",
            "OPERATION_FAILED",
            id="add_type-reserved",
        ),
        pytest.param(
            {"action": "set_schema", "schema": {"types": {"extra": {"fields": {"tags": "x"}}}}},
            "VALIDATION_FAILED",
            "OPERATION_FAILED",
            id="set_schema-reserved",
        ),
        pytest.param(
            {"action": "remove_type", "type_name": "nope"},
            "VALIDATION_FAILED",
            None,
            id="remove_type-undeclared",
        ),
    ],
)
def test_a_schema_refusal_carries_its_code(server_factory, args, code, legacy):
    server, kb = server_factory()
    before = (kb / "kb.yaml").read_bytes()
    result = _call(server, args)
    assert result["error_code"] == code, result
    assert result["retryable"] is False, result
    if legacy is None:
        assert "legacy_error_code" not in result, result
    else:
        assert result["legacy_error_code"] == legacy, result
    assert (kb / "kb.yaml").read_bytes() == before


GONE_SHAPES = ("missing", "file", "dangling-link")


@pytest.mark.parametrize("shape", GONE_SHAPES)
@pytest.mark.parametrize(
    "args",
    [
        pytest.param({"action": "add_type", "type_name": "extra", "type_def": {}}, id="add_type"),
        pytest.param({"action": "remove_type", "type_name": "memo"}, id="remove_type"),
        pytest.param({"action": "set_schema", "schema": {"types": {}}}, id="set_schema"),
    ],
)
def test_a_registered_kb_whose_folder_is_gone_answers_kb_unreadable(server_factory, args, shape):
    """#2403/#2123: the resolver refuses a KB whose folder is gone with
    KB_UNREADABLE at the dispatcher, before kb_manage's own check. 0.27.0
    answered these schema writes KB_NOT_FOUND and promised (#2227) that a
    caller who used to see OPERATION_FAILED keeps it in legacy_error_code
    until 0.28; the code changes again here, the promise stands."""
    server, kb = server_factory(folder_gone=True, shape=shape)
    result = _call(server, args)
    assert result["error_code"] == "KB_UNREADABLE", result
    assert result["retryable"] is False, result
    assert result["legacy_error_code"] == "OPERATION_FAILED", result
    assert str(kb) not in str(result)
    assert not kb.is_dir()


@pytest.mark.control(reason="show_schema and validate never answered OPERATION_FAILED for it")
@pytest.mark.parametrize("action", ["show_schema", "validate"])
def test_a_gone_folder_read_carries_no_legacy_code(server_factory, action):
    server, _kb = server_factory(folder_gone=True)
    result = _call(server, {"action": action})
    assert result["error_code"] == "KB_UNREADABLE", result
    assert "legacy_error_code" not in result, result


@pytest.mark.control(reason="a KB that is not there keeps the resolver's legacy NOT_FOUND")
def test_an_unknown_kb_keeps_its_own_legacy_code(server_factory):
    server, _kb = server_factory()
    result = server._dispatch_tool(
        "kb_manage",
        {"kb_name": "nope", "action": "add_type", "type_name": "x", "type_def": {}},
        client_kind="local",
    )
    assert result["error_code"] == "KB_NOT_FOUND", result
    assert result["legacy_error_code"] == "NOT_FOUND", result


def test_a_read_only_kb_keeps_its_own_code(server_factory):
    server, kb = server_factory(read_only=True)
    before = (kb / "kb.yaml").read_bytes()
    result = _call(server, {"action": "add_type", "type_name": "extra", "type_def": {}})
    assert result["error_code"] == "KB_READ_ONLY", result
    assert result["retryable"] is False, result
    assert (kb / "kb.yaml").read_bytes() == before


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root searches any folder; the refusal needs a parent the process may not search",
)
@pytest.mark.parametrize(
    "args",
    [
        pytest.param({"action": "add_type", "type_name": "extra", "type_def": {}}, id="add_type"),
        pytest.param({"action": "set_schema", "schema": {"types": {}}}, id="set_schema"),
    ],
)
def test_a_folder_the_os_will_not_stat_carries_no_operation_failed(tmp_path, args):
    """The 0.27.0 promise was for a gone folder only: a KB whose folder the
    OS will not stat (a parent Pyrite may not search) is KB_UNREADABLE too,
    but as `KBFilesUnreadableError`, not `KBFolderMissingError`, and gets no
    legacy OPERATION_FAILED. Guards the class test in the dispatcher's
    kb_manage branch (#2408 round 3), which reads the class, not the code."""
    outer = tmp_path / "outer"
    kb = outer / KB
    kb.mkdir(parents=True)
    (kb / "kb.yaml").write_text(KB_YAML)
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=KB, path=kb, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    server = PyriteMCPServer(config=config, tier="admin")
    outer.chmod(0)
    try:
        result = _call(server, args)
    finally:
        outer.chmod(0o755)
        server.close()
    assert result["error_code"] == "KB_UNREADABLE", result
    assert "legacy_error_code" not in result, result
    assert str(kb) not in str(result)
