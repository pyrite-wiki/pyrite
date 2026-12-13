"""Read and write id resolution when a folder cannot be listed (#2374, #1652).

An entry under a folder Pyrite could not list (mode 000) is never read as
absent (``NOT_FOUND``): when no readable file holds the id and the walk could
not list some folder of the KB, every id-resolving command answers
``KB_UNREADABLE``. On the local CLI the message names the folder by its
KB-relative path; over REST and MCP it uses Pyrite's fixed text with no path
(ADR-0052 N3). An id held by a readable file is found as before, and a
scoped caller who cannot read the KB still gets ``KB_NOT_FOUND``.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

import pytest

from pyrite.config import KBConfig, load_config
from tests._world import _create_app_without_static, build_world

FIXED = (
    "Pyrite could not read this knowledge base's files: the operating "
    "system refused (for example, a folder or file Pyrite may not open)."
)


def _note(entry_id: str, title: str) -> str:
    return f"---\nid: {entry_id}\ntype: note\ntitle: {title}\n---\nBody of {entry_id}\n"


def _lock_dir(path: Path) -> None:
    path.chmod(0o000)
    if os.access(path, os.R_OK):
        path.chmod(0o755)
        pytest.skip(
            f"running as a user (uid {os.getuid()}) whom mode 000 does not stop: "
            "the unlistable-folder case is not entered"
        )


@contextlib.contextmanager
def _servers(world):
    from starlette.testclient import TestClient

    with world.pointed():
        config = load_config()
    from pyrite.server.mcp_server import PyriteMCPServer

    mcp = PyriteMCPServer(config=config, tier="admin")
    app = _create_app_without_static(config, world.root)
    client = TestClient(app)
    client.__enter__()
    try:
        yield config, mcp, client
    finally:
        client.__exit__(None, None, None)
        mcp.close()
        state_db = getattr(app.state, "pyrite_db", None)
        if state_db is not None:
            state_db.close()


@pytest.fixture(
    params=[
        ("depth1-named", "sub", "sub/deep.md"),
        ("depth2-named", "a/b", "a/b/deep.md"),
        ("depth1-scanned", "sub", "sub/other.md"),
        ("depth2-scanned", "a/b", "a/b/other.md"),
    ],
    ids=lambda p: p[0],
)
def unlistable_env(request, tmp_path):
    """Two KBs ('main' and 'other'): 'main' has a readable 'open.md' and an
    unlistable folder holding 'deep'; 'other' is readable and holds 'in-other'."""
    _, rel_dir, rel_file = request.param
    main_kb = tmp_path / "main"
    other_kb = tmp_path / "other"
    (main_kb / rel_dir).mkdir(parents=True)
    other_kb.mkdir(parents=True)

    (main_kb / "open.md").write_text(_note("open-entry", "Open Entry"), encoding="utf-8")
    (main_kb / rel_file).write_text(_note("deep", "Deep Entry"), encoding="utf-8")
    (other_kb / "in-other.md").write_text(_note("in-other", "In Other"), encoding="utf-8")

    # Build world before locking so 'open-entry' and 'in-other' are indexed,
    # while 'deep' is unindexed (removed or locked before sync) or locked after.
    # Remove deep's file temporarily? No: build_world indexes, then we remove its
    # row or test both indexed and unindexed! Even simpler: create deep.md AFTER
    # build_world so it's unindexed, then lock rel_dir.
    (main_kb / rel_file).unlink()

    world = build_world(
        tmp_path / "w",
        kbs=[
            KBConfig(name="main", path=main_kb, kb_type="generic"),
            KBConfig(name="other", path=other_kb, kb_type="generic"),
        ],
        rest=False,
    )
    (main_kb / rel_file).write_text(_note("deep", "Deep Entry"), encoding="utf-8")
    locked = main_kb / rel_dir
    _lock_dir(locked)
    try:
        yield world, main_kb, other_kb, rel_dir
    finally:
        locked.chmod(0o755)
        world.close()


def test_cli_id_resolving_commands_answer_kb_unreadable(unlistable_env):
    world, _main_kb, _other_kb, rel_dir = unlistable_env

    # Control: readable entry in same KB is found
    ok = world.cli("get", "open-entry", "-k", "main", "--format", "json")
    assert ok.exit_code == 0, ok.output
    assert json.loads(ok.output)["id"] == "open-entry"

    # Unqualified get (without -k) finds readable entry in 'other' KB
    ok_other = world.cli("get", "in-other", "--format", "json")
    assert ok_other.exit_code == 0, ok_other.output
    assert json.loads(ok_other.output)["id"] == "in-other"

    # Unqualified get (without -k) for 'deep' answers KB_UNREADABLE naming rel_dir
    r_unqual = world.cli("get", "deep", "--format", "json")
    assert r_unqual.exit_code != 0
    err_unqual = json.loads(r_unqual.output)
    assert err_unqual["error_code"] == "KB_UNREADABLE"
    assert rel_dir in err_unqual["error"]

    # Every id-resolving CLI command on 'deep' answers KB_UNREADABLE naming rel_dir
    cases = [
        ("get", "deep", "-k", "main", "--format", "json"),
        ("create", "--title", "Deep", "-k", "main", "--format", "json"),
        ("update", "deep", "-k", "main", "--title", "New", "--format", "json"),
        ("delete", "deep", "-k", "main", "--force", "--format", "json"),
        ("rename", "deep", "deep-renamed", "-k", "main", "--format", "json"),
        ("link", "deep", "open-entry", "-k", "main", "--format", "json"),
        ("link", "open-entry", "deep", "-k", "main", "--format", "json"),
        ("backlinks", "deep", "-k", "main", "--format", "json"),
        ("task", "update", "deep", "-k", "main", "--priority", "1", "--format", "json"),
    ]
    for args in cases:
        res = world.cli(*args)
        assert res.exit_code != 0, f"expected failure for {args}: {res.output}"
        try:
            body = json.loads(res.output)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"{args} did not emit JSON: {res.output!r}") from exc
        assert body["error_code"] == "KB_UNREADABLE", f"{args}: {body}"
        assert rel_dir in body["error"], f"{args}: {body}"


def test_rest_and_mcp_answer_kb_unreadable_without_path(unlistable_env):
    world, _main_kb, _other_kb, rel_dir = unlistable_env

    with _servers(world) as (_config, mcp, client):
        # Control: readable entry in same KB is found
        r_ok = client.get("/api/entries/open-entry", params={"kb": "main"})
        assert r_ok.status_code == 200

        # REST: get, create, update (PUT/PATCH), delete on 'deep' -> 500 KB_UNREADABLE, fixed text
        rest_calls = [
            client.get("/api/entries/deep", params={"kb": "main"}),
            client.get("/api/entries/deep"),
            client.post(
                "/api/entries",
                json={"title": "Deep", "kb": "main", "entry_type": "note"},
            ),
            client.put("/api/entries/deep", json={"kb": "main", "title": "New"}),
            client.patch(
                "/api/entries/deep",
                json={"kb": "main", "op": "set", "field": "title", "value": "New"},
            ),
            client.delete("/api/entries/deep", params={"kb": "main"}),
        ]
        for resp in rest_calls:
            assert resp.status_code == 500, resp.text
            detail = resp.json()["detail"]
            assert detail["code"] == "KB_UNREADABLE", detail
            assert detail["message"] == FIXED, detail
            assert rel_dir not in detail["message"]

        # MCP: kb_get, kb_create, kb_update, kb_delete, kb_link (both ends), kb_task_update
        mcp_calls = [
            ("kb_get", {"entry_id": "deep", "kb_name": "main"}),
            ("kb_get", {"entry_id": "deep"}),
            ("kb_create", {"title": "Deep", "kb_name": "main", "entry_type": "note"}),
            ("kb_update", {"entry_id": "deep", "kb_name": "main", "title": "New"}),
            ("kb_delete", {"entry_id": "deep", "kb_name": "main"}),
            ("kb_link", {"source_id": "deep", "source_kb": "main", "target_id": "open-entry"}),
            ("kb_link", {"source_id": "open-entry", "source_kb": "main", "target_id": "deep"}),
            ("task_update", {"task_id": "deep", "kb_name": "main", "priority": 1}),
        ]
        for tool, args in mcp_calls:
            out = mcp._dispatch_tool(tool, args)
            assert out.get("error_code") == "KB_UNREADABLE", f"{tool}: {out}"
            assert out.get("error") == FIXED, f"{tool}: {out}"
            assert out.get("retryable") is False, f"{tool}: {out}"
            assert rel_dir not in out.get("error", "")

        # Control: scoped network caller who cannot read 'main' gets KB_NOT_FOUND
        scoped = mcp._dispatch_tool(
            "kb_get",
            {"entry_id": "deep", "kb_name": "main"},
            readable_kbs={"other"},
        )
        assert scoped.get("error_code") == "KB_NOT_FOUND", scoped


def test_control_missing_entry_in_readable_kb_is_not_found(tmp_path):
    """An id no file holds, in a KB with no unlistable folder, is still NOT_FOUND."""
    kb = tmp_path / "clean"
    kb.mkdir()
    (kb / "open.md").write_text(_note("open-entry", "Open Entry"), encoding="utf-8")
    world = build_world(
        tmp_path / "w",
        kbs=[KBConfig(name="clean", path=kb, kb_type="generic")],
        rest=False,
    )
    try:
        res = world.cli("get", "nonexistent", "-k", "clean", "--format", "json")
        assert res.exit_code != 0
        assert json.loads(res.output)["error_code"] == "NOT_FOUND"
    finally:
        world.close()
