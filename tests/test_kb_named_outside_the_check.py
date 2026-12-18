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

import json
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
from tests.test_kb_walk_cli import FULL as CLI_FULL
from tests.test_kb_walk_cli import GONE as CLI_GONE
from tests.test_kb_walk_cli import _make_gone as _remake_gone
from tests.test_kb_walk_cli import _run, cli_files, cli_world  # noqa: F401 (fixtures)

GONE_SHAPES = ("missing", "file", "dangling-link")
KB = "gone"
ENTRY = "kept-entry"
ROW_KEYS = {"entry_id", "kb_name", "code", "message"}

#: Each MCP tool that names a KB outside ``KB_ARGUMENT_NAMES``: does it ask
#: the one resolver for the folder ("resolves"), or opt out, and why.
PRESENCE: dict[str, str] = {
    "kb_registry_reindex": "resolves: a reindex reads the KB's files",
    "kb_batch_read": "resolves: each readable pair's KB; a gone KB's pairs answer under `unreadable`",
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


@pytest.mark.control(
    reason="a classification pin: it passes without the fix and fails when a tool is added unclassified"
)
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


DECISION_4 = (
    'Maintainer decision 4 on PR #2408 (2026-12-17): "Batch reads answer per pair. '
    "A gone KB's pairs go in the `unreadable` list from #2458, and the whole call "
    'is not refused."'
)


@pytest.mark.parametrize("shape", GONE_SHAPES)
def test_kb_batch_read_answers_a_gone_kb_per_pair(world, shape):
    """Round 2 asserted a whole-call refusal (error_code KB_UNREADABLE). That
    changed on purpose: DECISION_4 -- the pair is listed under `unreadable`
    with code KB_UNREADABLE, and the call is not refused."""
    server, config, folder = world
    _make_gone(folder, shape)
    out = server._dispatch_tool(
        "kb_batch_read", {"entries": [{"entry_id": ENTRY, "kb_name": KB}]}, client_kind="local"
    )
    assert "error_code" not in out, out
    assert out["entries"] == [] and out["found"] == 0, out
    assert out["not_found"] == [], out
    assert [(u["entry_id"], u["kb_name"], u["code"]) for u in out["unreadable"]] == [
        (ENTRY, KB, "KB_UNREADABLE")
    ], out
    (row,) = out["unreadable"]
    assert set(row) == ROW_KEYS and KB in row["message"], row
    assert str(folder) not in str(out)
    assert _rows(config) == [ENTRY]


def test_kb_batch_read_still_answers_the_other_pairs_when_one_kb_is_gone(world, tmp_path):
    """DECISION_4: a gone KB's pair does not refuse the pairs in healthy KBs;
    an unknown KB and a missing id stay in `not_found`, in request order."""
    server, config, folder = world
    other = tmp_path / "other"
    other.mkdir()
    other_kb = KBConfig(name="other", path=other, kb_type="generic")
    KBRepository(other_kb).save(NoteEntry(id="fine", title="Fine", body="b"))
    config.knowledge_bases.append(other_kb)
    db = PyriteDB(config.settings.index_path)
    IndexManager(db, config).sync_kb(other_kb)
    db.close()
    _make_gone(folder, "missing")
    out = server._dispatch_tool(
        "kb_batch_read",
        {
            "entries": [
                {"entry_id": ENTRY, "kb_name": KB},
                {"entry_id": "fine", "kb_name": "other"},
                {"entry_id": "nope", "kb_name": "other"},
                {"entry_id": ENTRY, "kb_name": "unknown-kb"},
            ]
        },
        client_kind="local",
    )
    assert "error_code" not in out, out
    assert [e["id"] for e in out["entries"]] == ["fine"], out
    assert out["found"] == 1
    assert out["not_found"] == [
        {"entry_id": "nope", "kb_name": "other"},
        {"entry_id": ENTRY, "kb_name": "unknown-kb"},
    ], out
    assert [(u["entry_id"], u["kb_name"], u["code"]) for u in out["unreadable"]] == [
        (ENTRY, KB, "KB_UNREADABLE")
    ], out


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
def test_rest_entries_batch_answers_a_gone_kb_per_pair(world, shape):
    """Round 2 asserted a whole-call 500 KB_UNREADABLE. That changed on
    purpose: DECISION_4 -- 200, with the pair under `unreadable`."""
    _server, config, folder = world
    _make_gone(folder, shape)
    response = _batch(config, KB)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["entries"] == [] and body["found"] == 0 and body["not_found"] == [], body
    assert [(u["entry_id"], u["kb_name"], u["code"]) for u in body["unreadable"]] == [
        (ENTRY, KB, "KB_UNREADABLE")
    ], body
    (row,) = body["unreadable"]
    assert set(row) == ROW_KEYS and KB in row["message"], row
    assert str(folder) not in response.text
    assert _rows(config) == [ENTRY]


def test_rest_entries_batch_still_answers_the_other_pairs_when_one_kb_is_gone(world, tmp_path):
    """DECISION_4: the healthy KB's pair is still served beside the gone one."""
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyrite.server.api import create_app

    _server, config, folder = world
    other = tmp_path / "other"
    other.mkdir()
    other_kb = KBConfig(name="other", path=other, kb_type="generic")
    KBRepository(other_kb).save(NoteEntry(id="fine", title="Fine", body="b"))
    config.knowledge_bases.append(other_kb)
    db = PyriteDB(config.settings.index_path)
    IndexManager(db, config).sync_kb(other_kb)
    db.close()
    _make_gone(folder, "missing")
    pairs = [
        {"entry_id": ENTRY, "kb_name": KB},
        {"entry_id": "fine", "kb_name": "other"},
        {"entry_id": "nope", "kb_name": "other"},
        {"entry_id": ENTRY, "kb_name": "unknown-kb"},
    ]
    with TestClient(create_app(config=config)) as client:
        response = client.post("/api/entries/batch", json={"entries": pairs})
    assert response.status_code == 200, response.text
    body = response.json()
    assert [e["id"] for e in body["entries"]] == ["fine"] and body["found"] == 1, body
    assert body["not_found"] == [pairs[2], pairs[3]], body
    assert [(u["entry_id"], u["kb_name"], u["code"]) for u in body["unreadable"]] == [
        (ENTRY, KB, "KB_UNREADABLE")
    ], body


@pytest.mark.control(reason="an unknown KB in a REST batch was a plain miss before, and still is")
def test_rest_entries_batch_keeps_an_unknown_kb_a_plain_miss(world):
    _server, config, _folder = world
    response = _batch(config, "nope")
    assert response.status_code == 200, response.text
    assert response.json()["not_found"] == [{"entry_id": ENTRY, "kb_name": "nope"}]


# ---------------------------------------------------------------------------
# Round 3: the rest of the entry points that name a KB outside the walks.
#
# Each reaches the one resolver already (round 3's enumeration, in the PR
# body); none had a test with a KB whose folder is gone, so none would have
# failed had it stopped asking. The CLI walk (tests/test_kb_walk_cli.py) reads
# `-k`/`--kb` and the KB parameter names; it never sees a KB inside a `kb:id`
# spec, a `--batch` file's slot or a link spec's `target_kb`. The REST walk
# (tests/test_kb_walk.py) covers the KB-scoped routes and the admin `/kbs/...`
# routes; `POST /api/index/sync?kb=` and the merge-queue routes are neither.
# ---------------------------------------------------------------------------


def _unreadable_cli(result, tmp) -> None:
    assert result.exit_code == 1, (result.exit_code, result.output)
    assert '"error_code": "KB_UNREADABLE"' in result.output, result.output
    assert "Traceback" not in result.output
    assert str(tmp) not in result.output, result.output


CLI_DECISION = (
    "Maintainer decision (2026-12-18) on PR #2408: decision 4 covers the CLI "
    "`pyrite batch-read`. A gone KB's pairs go in its `unreadable` list with "
    "`KB_UNREADABLE`; the other pairs are answered. An unknown KB keeps today's behaviour."
)


@pytest.mark.parametrize("shape", GONE_SHAPES)
def test_cli_batch_read_answers_a_gone_kb_per_pair(
    cli_world,  # noqa: F811 (the fixture imported above)
    shape,
):
    """Round 4 asserted a whole-call refusal (exit 1, error_code KB_UNREADABLE).
    That changed on purpose: CLI_DECISION. Run through the real Typer root."""
    gone = CLI_GONE[shape]
    try:
        result = _run(
            "pyrite", ["batch-read", f"{gone}:hello", f"{CLI_FULL}:hello", "--format", "json"]
        )
        assert result.exit_code == 3, (result.exit_code, result.output)  # part done
        out = json.loads(result.output)
        assert "error_code" not in out, out
        assert [e["id"] for e in out["entries"]] == ["hello"], out
        assert out["found"] == 1 and out["not_found"] == [], out
        (row,) = out["unreadable"]
        assert set(row) == ROW_KEYS, row
        assert (row["entry_id"], row["kb_name"], row["code"]) == ("hello", gone, "KB_UNREADABLE")
        assert gone in row["message"], row
        assert str(cli_world["tmp"]) not in json.dumps(out["unreadable"]), out
    finally:
        _remake_gone(cli_world["tmp"] / gone, shape)


def test_cli_batch_read_of_only_a_gone_kb_exits_1_with_its_pairs_unreadable(
    cli_world,  # noqa: F811
):
    gone = CLI_GONE["missing"]
    result = _run("pyrite", ["batch-read", f"{gone}:hello", "--format", "json"])
    assert result.exit_code == 1, (result.exit_code, result.output)
    out = json.loads(result.output)
    assert out["found"] == 0 and out["entries"] == [], out
    assert [(u["entry_id"], u["kb_name"], u["code"]) for u in out["unreadable"]] == [
        ("hello", gone, "KB_UNREADABLE")
    ], out


@pytest.mark.control(reason="an unknown KB refused the whole CLI call before, and still does")
def test_cli_batch_read_still_refuses_an_unknown_kb_for_the_whole_call(
    cli_world,  # noqa: F811
):
    gone = CLI_GONE["missing"]
    result = _run(
        "pyrite", ["batch-read", f"{gone}:hello", f"{CLI_FULL}:hello", "nokb:x", "--format", "json"]
    )
    assert result.exit_code == 1, (result.exit_code, result.output)
    assert '"error_code": "KB_NOT_FOUND"' in result.output, result.output
    assert "entries" not in json.loads(result.output)


def test_cli_batch_read_lists_gone_kb_rows_before_a_loader_unreadable_row(
    cli_world,  # noqa: F811
):
    """The documented order (docs/json-contracts.md, "Batch reads"): gone-KB
    rows first, then #2458's loader-unreadable rows. The pair order below puts
    the loader-unreadable entry first in the request, so the order is not the
    request's."""
    bad = cli_world["tmp"] / "other" / "broken.md"
    bad.write_text("---\nid: broken\ntype: note\ntitle: [unclosed\n---\nBody\n")
    gone = CLI_GONE["missing"]
    try:
        result = _run("pyrite", ["batch-read", "other:broken", f"{gone}:hello", "--format", "json"])
        out = json.loads(result.output)
        rows = out["unreadable"]
        assert [(u["entry_id"], u["kb_name"]) for u in rows] == [
            ("hello", gone),
            ("broken", "other"),
        ], out
        assert rows[0]["code"] == "KB_UNREADABLE"
        assert rows[1]["code"] != "KB_UNREADABLE"
        assert all(set(u) == ROW_KEYS and u["message"] for u in rows), rows
    finally:
        bad.unlink()


@pytest.mark.parametrize("root", ["pyrite", "pyrite-read"])
@pytest.mark.parametrize("shape", GONE_SHAPES)
def test_cli_search_batch_answers_kb_unreadable_in_the_slot(
    cli_world,  # noqa: F811 (the fixture imported above)
    root,
    shape,
):
    """A `--batch` slot names its KB under `kb`; each slot resolves it with
    `require_kb`. The gone KB's slot is refused with KB_UNREADABLE, the
    other slot is served, and the batch exits 3 (part done)."""
    gone = CLI_GONE[shape]
    batch = cli_world["tmp"] / f"batch-{root}-{shape}.json"
    batch.write_text(
        json.dumps([{"query": "hello", "kb": gone}, {"query": "hello", "kb": CLI_FULL}])
    )
    try:
        result = _run(root, ["search", "--batch", str(batch), "--format", "json"])
        assert result.exit_code == 3, (result.exit_code, result.output)
        slots = json.loads(result.output)["searches"]
        assert slots[0]["error_code"] == "KB_UNREADABLE", slots[0]
        assert slots[0]["results"] == []
        assert str(cli_world["tmp"]) not in json.dumps(slots[0])
        assert slots[1].get("error_code") is None and slots[1]["count"] == 1, slots[1]
    finally:
        _remake_gone(cli_world["tmp"] / gone, shape)


@pytest.mark.parametrize("shape", GONE_SHAPES)
def test_cli_links_bulk_create_answers_kb_unreadable_for_a_gone_target_kb(
    cli_world,  # noqa: F811 (the fixture imported above)
    shape,
):
    """A link spec names its target KB under `target_kb`;
    `KBService._checked_bulk_spec` asks `require_kb` for it. A gone target
    refuses the call before any source is written."""
    gone = CLI_GONE[shape]
    source = cli_world["tmp"] / CLI_FULL
    before = {p: p.read_bytes() for p in source.rglob("*.md")}
    specs = cli_world["tmp"] / f"links-{shape}.yaml"
    specs.write_text(f"- source: hello\n  target: hello\n  target_kb: {gone}\n")
    try:
        result = _run(
            "pyrite", ["links", "bulk-create", str(specs), "-k", CLI_FULL, "--format", "json"]
        )
        _unreadable_cli(result, cli_world["tmp"])
        assert {p: p.read_bytes() for p in source.rglob("*.md")} == before
    finally:
        _remake_gone(cli_world["tmp"] / gone, shape)


def _rest_admin(config, method: str, url: str, **kwargs):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyrite.server.api import create_app

    with TestClient(create_app(config=config)) as client:
        return client.request(method, url, **kwargs)


#: The admin routes that name a KB in the query or body and resolve it inline
#: (`authz.resolve_named_kb`), outside the REST walk's route set.
ADMIN_ROUTES_OUTSIDE_THE_WALK = [
    ("POST", f"/api/index/sync?kb={KB}&wait=true", {}),
    ("POST", f"/api/index/sync?kb={KB}", {}),
    ("GET", f"/api/admin/merge-queue?kb={KB}", {}),
    ("GET", f"/api/admin/merge-queue/someone/diff?kb={KB}", {}),
    ("POST", "/api/admin/merge-queue/someone/merge", {"json": {"kb": KB}}),
    ("POST", "/api/admin/merge-queue/someone/reject", {"json": {"kb": KB}}),
]


@pytest.mark.parametrize("shape", GONE_SHAPES)
@pytest.mark.parametrize(
    ("method", "url", "kwargs"), ADMIN_ROUTES_OUTSIDE_THE_WALK, ids=lambda v: str(v)[:40]
)
def test_rest_admin_routes_outside_the_walk_answer_kb_unreadable(world, shape, method, url, kwargs):
    _server, config, folder = world
    _make_gone(folder, shape)
    response = _rest_admin(config, method, url, **kwargs)
    assert response.status_code == 500, response.text
    assert response.json()["detail"]["code"] == "KB_UNREADABLE", response.text
    assert str(folder) not in response.text
    assert _rows(config) == [ENTRY]


@pytest.mark.control(reason="an unknown KB on these routes was KB_NOT_FOUND before, and still is")
@pytest.mark.parametrize(
    ("method", "url", "kwargs"), ADMIN_ROUTES_OUTSIDE_THE_WALK, ids=lambda v: str(v)[:40]
)
def test_rest_admin_routes_outside_the_walk_keep_kb_not_found(world, method, url, kwargs):
    _server, config, _folder = world
    url = url.replace(f"kb={KB}", "kb=nope")
    kwargs = {"json": {"kb": "nope"}} if kwargs else {}
    response = _rest_admin(config, method, url, **kwargs)
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["code"] == "KB_NOT_FOUND", response.text
