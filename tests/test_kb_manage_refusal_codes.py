"""MCP ``kb_manage`` schema refusals carry their class's error code (#2227).

Before this fix the schema actions answered no ``error_code`` at all
(``remove_type``'s returned dict) or flattened every ``PyriteError`` to
``OPERATION_FAILED``. Each refusal now carries its own code, and the rows
whose released code was ``OPERATION_FAILED`` keep it in
``legacy_error_code`` until 0.28 (the ``_kb_commit`` precedent).
"""

from __future__ import annotations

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

    def make(*, read_only: bool = False, folder_gone: bool = False):
        kb = tmp_path / KB
        kb.mkdir()
        (kb / "kb.yaml").write_text(KB_YAML)
        if folder_gone:
            shutil.rmtree(kb)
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


def test_a_registered_kb_whose_folder_is_gone_answers_kb_not_found(server_factory):
    server, kb = server_factory(folder_gone=True)
    result = _call(server, {"action": "add_type", "type_name": "extra", "type_def": {}})
    assert result["error_code"] == "KB_NOT_FOUND", result
    assert result["retryable"] is False, result
    assert result["legacy_error_code"] == "OPERATION_FAILED", result
    assert not kb.exists()


def test_a_read_only_kb_keeps_its_own_code(server_factory):
    server, kb = server_factory(read_only=True)
    before = (kb / "kb.yaml").read_bytes()
    result = _call(server, {"action": "add_type", "type_name": "extra", "type_def": {}})
    assert result["error_code"] == "KB_READ_ONLY", result
    assert result["retryable"] is False, result
    assert (kb / "kb.yaml").read_bytes() == before
