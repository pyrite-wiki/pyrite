"""Regression tests for bulk-create duplicate IDs (#359)."""

import contextlib
import json
from pathlib import Path
from unittest.mock import patch

import jsonschema
import pytest

pytest.importorskip("fastapi", reason="fastapi not installed")
pytest.importorskip("typer", reason="typer not installed")
from typer.testing import CliRunner

from pyrite.cli import app
from pyrite.config import KBConfig, KBType, PyriteConfig, Settings
from pyrite.server.mcp_server import PyriteMCPServer
from pyrite.server.tool_schemas import WRITE_TOOLS
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository


runner = CliRunner()


@pytest.fixture
def bulk_server(tmp_path):
    kb_path = tmp_path / "kb"
    kb_path.mkdir()
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="bulk", path=kb_path, kb_type=KBType.GENERIC)],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    server = PyriteMCPServer(config, tier="write")
    server.index_mgr.index_all()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def cli_env(tmp_path):
    db_path = tmp_path / "index.db"
    kb_path = tmp_path / "test-kb"
    kb_path.mkdir()
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="test-kb", path=kb_path, kb_type=KBType.GENERIC)],
        settings=Settings(index_path=db_path, auto_embed=False),
    )
    db = PyriteDB(db_path)
    IndexManager(db, config).index_all()
    db.close()
    return {"config": config, "kb_path": kb_path}


def call_bulk(server, entries):
    args = {"kb_name": "bulk", "entries": entries}
    jsonschema.validate(args, WRITE_TOOLS["kb_bulk_create"]["inputSchema"])
    return server._dispatch_tool("kb_bulk_create", args)


@contextlib.contextmanager
def patched_cli_config(config):
    with patch("pyrite.cli.load_config", return_value=config):
        with patch("pyrite.cli.context.load_config", return_value=config):
            yield


def test_existing_id_is_rejected_without_overwriting_siblings(bulk_server):
    first = call_bulk(bulk_server, [{"title": "Existing Entry", "body": "ORIGINAL"}])
    assert first["created"] == 1

    entry_id = first["results"][0]["entry_id"]
    entry_path = KBRepository(bulk_server.config.get_kb("bulk")).find_file(entry_id)
    assert entry_path is not None
    original_bytes = entry_path.read_bytes()

    result = call_bulk(
        bulk_server,
        [
            {"title": "Existing Entry", "body": "REPLACED"},
            {"title": "New Sibling", "body": "SIBLING"},
        ],
    )

    assert (result["total"], result["created"], result["failed"]) == (2, 1, 1)
    assert result["results"][0]["created"] is False
    assert "already exists" in result["results"][0]["error"]
    assert result["results"][1]["created"] is True
    assert entry_path.read_bytes() == original_bytes


def test_duplicate_ids_in_one_batch_create_first_only(bulk_server):
    result = call_bulk(
        bulk_server,
        [
            {"title": "Repeated Entry", "body": "FIRST"},
            {"title": "Repeated Entry", "body": "SECOND"},
        ],
    )

    assert (result["total"], result["created"], result["failed"]) == (2, 1, 1)
    assert result["results"][0]["created"] is True
    assert result["results"][1]["created"] is False
    assert "already exists" in result["results"][1]["error"]

    entry_id = result["results"][0]["entry_id"]
    entry_path = KBRepository(bulk_server.config.get_kb("bulk")).find_file(entry_id)
    assert entry_path is not None
    text = entry_path.read_text(encoding="utf-8")
    assert "FIRST" in text
    assert "SECOND" not in text


def test_cli_import_rejects_duplicate_id_without_overwriting(cli_env, tmp_path):
    with patched_cli_config(cli_env["config"]):
        created = runner.invoke(
            app,
            [
                "create",
                "--kb",
                "test-kb",
                "--type",
                "note",
                "--title",
                "Hello world",
                "--body",
                "ORIGINAL",
            ],
        )
        assert created.exit_code == 0, created.output

        entry_path = KBRepository(cli_env["config"].get_kb("test-kb")).find_file("hello-world")
        assert entry_path is not None
        original_bytes = entry_path.read_bytes()

        import_file = tmp_path / "import.json"
        import_file.write_text(
            json.dumps(
                {
                    "entries": [
                        {"title": "Hello world", "entry_type": "note", "body": "REPLACED"},
                        {"title": "CLI sibling", "entry_type": "note", "body": "SIBLING"},
                    ]
                }
            ),
            encoding="utf-8",
        )

        result = runner.invoke(app, ["import", str(import_file), "--kb", "test-kb"])

    # Since #378 `pyrite import` exits non-zero when any record is refused; since
    # #526 that is 3 when other records were written (1 when none were). The
    # refusal itself is this test's point and is unchanged.
    assert result.exit_code == 3, result.output
    assert "Imported 1 entries" in result.output
    assert "(1 failed)" in result.output
    assert "already exists" in result.output
    assert entry_path.read_bytes() == original_bytes

    sibling_path = KBRepository(cli_env["config"].get_kb("test-kb")).find_file("cli-sibling")
    assert sibling_path is not None
    assert "SIBLING" in sibling_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Bulk and import only create, on every surface, a held task file included.
#
# The three surfaces (MCP ``kb_bulk_create``, CLI ``pyrite import``, REST
# ``POST /api/entries/import``) reach files only through
# ``KBService.bulk_create_entries`` -> ``KBRepository.save`` ->
# ``create_entry_text``, which publishes only where no file is. That is why
# none of them consults the holder rule: they never write an existing file.
# These cells pin it from the outside. Each runs as the operator (MCP and CLI
# in-process, REST with auth off), who would pass the holder rule, so a
# refusal here is the create-only property and not the rule. The walk in
# ``tests/test_task_file_writes_pass_the_holder_rule.py`` pins the same thing
# structurally (``KBRepository.save`` is classified as a create).
# ---------------------------------------------------------------------------

HELD_ID = "held-task"

#: A task held by ``alice``, in progress, as the board would have it.
HELD_TASK = (
    "---\n"
    f"id: {HELD_ID}\n"
    "title: Held task\n"
    "type: task\n"
    "status: in_progress\n"
    "assignee: alice\n"
    "---\n"
    "\n"
    "ORIGINAL\n"
)

#: A record with the held task's id that would replace its bytes (and with
#: them its holder and state) if an import could write over it. It carries no
#: status or assignee: a create refuses those on a new task for its own reason
#: (a new task is created open), and that refusal would hide the one pinned
#: here, so the existing id is the only reason left to refuse it.
OVER_HELD = {"id": HELD_ID, "entry_type": "task", "title": "Held task", "body": "REPLACED"}

SIBLING = {"entry_type": "note", "title": "Import sibling", "body": "SIBLING"}


#: The open task a surface creates first, so the held file sits at the very
#: path a create of this id resolves to (a create elsewhere would be caught by
#: the one-file check below, but not as an overwrite).
SEED = {"id": HELD_ID, "entry_type": "task", "title": "Held task", "body": "ORIGINAL"}


def _make_held(config, kb_name: str, db: PyriteDB | None = None) -> Path:
    """Turn the seeded open task into one ``alice`` holds, in place (setup,
    not a surface under test), and index it (into ``db`` when the surface
    owns one)."""
    path = KBRepository(config.get_kb(kb_name)).find_file(HELD_ID)
    assert path is not None, "the seed create wrote no file"
    path.write_text(HELD_TASK, encoding="utf-8")
    if db is not None:
        IndexManager(db, config).index_all()
    else:
        _reindex(config)
    return path


def _assert_held_untouched(path: Path, kb_path: Path) -> None:
    assert path.read_text(encoding="utf-8") == HELD_TASK
    # and no second file for the same id appeared anywhere in the KB
    assert sorted(kb_path.rglob(f"{HELD_ID}*.md")) == [path]


@pytest.fixture
def rest_env(make_client):
    """The production app over a world (auth off: the caller is the operator)."""
    client, config, db = make_client(kb_name="test-kb")
    return {"client": client, "config": config, "db": db, "kb_path": config.get_kb("test-kb").path}


def _rest_import(client, records):
    files = {"file": ("import.json", json.dumps(records).encode(), "application/json")}
    resp = client.post("/api/entries/import?kb=test-kb&format=json", files=files)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _reindex(config) -> None:
    db = PyriteDB(config.settings.index_path)
    try:
        IndexManager(db, config).index_all()
    finally:
        db.close()


def test_rest_import_rejects_an_existing_id_without_overwriting(rest_env):
    client = rest_env["client"]
    first = _rest_import(
        client, [{"entry_type": "note", "title": "Hello world", "body": "ORIGINAL"}]
    )
    assert first["imported"] == 1, first

    entry_path = KBRepository(rest_env["config"].get_kb("test-kb")).find_file("hello-world")
    assert entry_path is not None
    original_bytes = entry_path.read_bytes()

    result = _rest_import(
        client,
        [{"entry_type": "note", "title": "Hello world", "body": "REPLACED"}, SIBLING],
    )

    assert (result["imported"], result["errors"]) == (1, 1), result
    assert "already exists" in result["error_details"][0]["error"]
    assert result["entries"][0]["id"] == "import-sibling"
    assert entry_path.read_bytes() == original_bytes


def test_mcp_bulk_create_refuses_a_held_task_id(bulk_server):
    kb_path = bulk_server.config.get_kb("bulk").path
    assert call_bulk(bulk_server, [dict(SEED)])["created"] == 1
    held = _make_held(bulk_server.config, "bulk")

    result = call_bulk(bulk_server, [dict(OVER_HELD), dict(SIBLING)])

    assert (result["total"], result["created"], result["failed"]) == (2, 1, 1), result
    assert result["results"][0]["created"] is False
    assert "already exists" in result["results"][0]["error"]
    _assert_held_untouched(held, kb_path)


def test_cli_import_refuses_a_held_task_id(cli_env, tmp_path):
    kb_path = cli_env["kb_path"]
    seed_file = tmp_path / "seed.json"
    seed_file.write_text(json.dumps({"entries": [SEED]}), encoding="utf-8")
    import_file = tmp_path / "import.json"
    import_file.write_text(json.dumps({"entries": [OVER_HELD, SIBLING]}), encoding="utf-8")
    with patched_cli_config(cli_env["config"]):
        seeded = runner.invoke(app, ["import", str(seed_file), "--kb", "test-kb"])
        assert seeded.exit_code == 0, seeded.output
        held = _make_held(cli_env["config"], "test-kb")
        result = runner.invoke(app, ["import", str(import_file), "--kb", "test-kb"])

    assert result.exit_code == 3, result.output
    assert "(1 failed)" in result.output
    assert "already exists" in result.output
    _assert_held_untouched(held, kb_path)


def test_rest_import_refuses_a_held_task_id(rest_env):
    kb_path = rest_env["kb_path"]
    assert _rest_import(rest_env["client"], [SEED])["imported"] == 1
    held = _make_held(rest_env["config"], "test-kb", rest_env["db"])

    result = _rest_import(rest_env["client"], [OVER_HELD, SIBLING])

    assert (result["imported"], result["errors"]) == (1, 1), result
    assert "already exists" in result["error_details"][0]["error"]
    _assert_held_untouched(held, kb_path)
