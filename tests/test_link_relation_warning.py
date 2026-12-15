"""The write-time warning for a link with an undeclared relation (#1274, Theme A).

A link written with a relation nobody declared succeeds, and its result
carries a ``warnings`` entry with code ``UNDECLARED_RELATION`` listing the
declared relations -- on every write surface (service, MCP, CLI ``link``,
``create --link``, ``links bulk-create``, task create). A declared relation,
the ``related`` alias, and a relation left out (the ``related_to`` default)
draw no warning. Matching is exact and case-sensitive: ``Implements`` is
not ``implements``.
"""

import json
import tempfile
from pathlib import Path

import pytest
import yaml

from tests._world import mcp_server as _make_mcp_server
from tests.cli_help import plain
from tests.mcp_seed import STANDARD_KB_DEFS as _STANDARD_KB_DEFS
from tests.mcp_seed import populate_events_and_person as _populate_events_and_person

from pyrite.config import KBConfig, KBType, PyriteConfig, Settings
from pyrite.models import NoteEntry
from pyrite.services.kb_service import KBService
from pyrite.services.task_service import TaskService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository


@pytest.fixture
def link_env():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        db_path = tmpdir / "index.db"
        notes_path = tmpdir / "notes"
        notes_path.mkdir()
        notes_kb = KBConfig(name="lk", path=notes_path, kb_type=KBType.GENERIC)
        config = PyriteConfig(knowledge_bases=[notes_kb], settings=Settings(index_path=db_path))
        repo = KBRepository(notes_kb)
        for eid in ("link-a", "link-b"):
            repo.save(NoteEntry(id=eid, title=eid, body=f"Body for {eid}."))
        db = PyriteDB(db_path)
        IndexManager(db, config).index_all()
        db.close()
        yield {"config": config, "tmpdir": tmpdir, "notes_path": notes_path, "db_path": db_path}


@pytest.fixture
def mcp_admin_server():
    """Admin-tier MCP server with 3 events + 1 person, indexed."""
    with _make_mcp_server(
        _STANDARD_KB_DEFS, tier="admin", extra_setup=_populate_events_and_person
    ) as env:
        yield env


@pytest.fixture
def cli_link_env(cli_world, tmp_path):
    """A cli_world with KB lk holding link-a and link-b.

    The CLI tests drive the real ``load_config`` through the world's
    config.yaml (#1077): no ``load_config`` patch, so the production
    wiring guard keeps this file at zero sites.
    """
    world = cli_world(kbs=[KBConfig(name="lk", path=tmp_path / "lk", kb_type=KBType.GENERIC)])
    for eid in ("link-a", "link-b"):
        world.add_entry(
            "lk",
            f"---\nid: {eid}\ntype: note\ntitle: {eid}\n---\nBody for {eid}.\n",
        )
    return world


def _warning_for(result):
    """The UNDECLARED_RELATION warning in a result, or None."""
    for warning in result.get("warnings", []):
        if warning.get("code") == "UNDECLARED_RELATION":
            return warning
    return None


# ---------------------------------------------------------------------------
# The helper: relation_warning
# ---------------------------------------------------------------------------


def test_relation_warning_names_the_relation_and_the_declared_vocabulary():
    from pyrite.schema.provenance import relation_warning

    warning = relation_warning("bogus_rel")
    assert warning is not None
    assert warning["code"] == "UNDECLARED_RELATION"
    assert warning["relation"] == "bogus_rel"
    assert warning["declared"] == sorted(warning["declared"])
    assert "related_to" in warning["declared"]
    assert "bogus_rel" in warning["message"]


@pytest.mark.parametrize("relation", ["related_to", "implements", "related"])
def test_relation_warning_is_none_for_a_declared_relation_or_the_alias(relation):
    from pyrite.schema.provenance import relation_warning

    assert relation_warning(relation) is None


def test_relation_warning_is_case_sensitive_so_Implements_warns():
    """Relations are matched exactly: `Implements` is not `implements` (#1274)."""
    from pyrite.schema.provenance import relation_warning

    warning = relation_warning("Implements")
    assert warning is not None
    assert warning["code"] == "UNDECLARED_RELATION"
    assert warning["relation"] == "Implements"


# ---------------------------------------------------------------------------
# Service: KBService.add_link / add_links
# ---------------------------------------------------------------------------


def test_add_link_created_with_an_undeclared_relation_carries_the_warning(link_env):
    db = PyriteDB(link_env["db_path"])
    try:
        svc = KBService(link_env["config"], db)
        result = svc.add_link("link-a", "lk", "link-b", relation="bogus_rel")
    finally:
        db.close()
    assert result["created"] is True
    warning = _warning_for(result)
    assert warning is not None
    assert warning["relation"] == "bogus_rel"
    assert "related_to" in warning["declared"]


def test_add_link_duplicate_noop_with_an_undeclared_relation_still_warns(link_env):
    db = PyriteDB(link_env["db_path"])
    try:
        svc = KBService(link_env["config"], db)
        svc.add_link("link-a", "lk", "link-b", relation="bogus_rel")
        result = svc.add_link("link-a", "lk", "link-b", relation="bogus_rel")
    finally:
        db.close()
    assert result["created"] is False
    assert _warning_for(result) is not None


@pytest.mark.parametrize("relation", ["related_to", "implements", "related"])
def test_add_link_with_a_declared_relation_or_the_alias_has_no_warnings_key(link_env, relation):
    db = PyriteDB(link_env["db_path"])
    try:
        svc = KBService(link_env["config"], db)
        result = svc.add_link("link-a", "lk", "link-b", relation=relation)
    finally:
        db.close()
    assert result["created"] is True
    assert "warnings" not in result


def test_add_link_with_no_relation_defaults_to_related_to_and_does_not_warn(link_env):
    db = PyriteDB(link_env["db_path"])
    try:
        svc = KBService(link_env["config"], db)
        result = svc.add_link("link-a", "lk", "link-b")
    finally:
        db.close()
    assert result["relation"] == "related_to"
    assert "warnings" not in result


def test_add_links_created_and_skipped_rows_carry_the_warning(link_env):
    db = PyriteDB(link_env["db_path"])
    try:
        svc = KBService(link_env["config"], db)
        specs = [
            {"source": "link-a", "target": "link-b", "relation": "bogus_rel"},
            {"source": "link-a", "target": "link-b", "relation": "related_to"},
        ]
        created = svc.add_links("lk", specs)
        skipped = svc.add_links("lk", specs)
    finally:
        db.close()
    assert [r["status"] for r in created] == ["created", "created"]
    assert _warning_for(created[0]) is not None
    assert "warnings" not in created[1]
    assert [r["status"] for r in skipped] == ["skipped", "skipped"]
    assert _warning_for(skipped[0]) is not None
    assert "warnings" not in skipped[1]


def test_add_links_dry_run_carries_the_warning_without_writing(link_env):
    db = PyriteDB(link_env["db_path"])
    try:
        svc = KBService(link_env["config"], db)
        results = svc.add_links(
            "lk",
            [{"source": "link-a", "target": "link-b", "relation": "bogus_rel"}],
            dry_run=True,
        )
    finally:
        db.close()
    assert results[0]["status"] == "created"
    assert _warning_for(results[0]) is not None
    repo = KBRepository(link_env["config"].get_kb("lk"))
    assert repo.load("link-a").links == []


# ---------------------------------------------------------------------------
# MCP: kb_link
# ---------------------------------------------------------------------------


def test_mcp_kb_link_carries_the_warning(mcp_admin_server):
    server = mcp_admin_server["server"]
    source = server._dispatch_tool(
        "kb_create",
        {
            "kb_name": "test-events",
            "entry_type": "event",
            "title": "Link Source",
            "date": "2025-04-01",
            "body": "Source entry.",
        },
    )
    target = server._dispatch_tool(
        "kb_create",
        {
            "kb_name": "test-events",
            "entry_type": "event",
            "title": "Link Target",
            "date": "2025-04-02",
            "body": "Target entry.",
        },
    )
    assert source.get("created") and target.get("created")

    result = server._dispatch_tool(
        "kb_link",
        {
            "source_id": source["entry_id"],
            "source_kb": "test-events",
            "target_id": target["entry_id"],
            "relation": "bogus_rel",
        },
    )
    assert result["linked"] is True
    assert _warning_for(result) is not None


def test_mcp_kb_link_with_a_declared_relation_has_no_warnings_key(mcp_admin_server):
    server = mcp_admin_server["server"]
    source = server._dispatch_tool(
        "kb_create",
        {
            "kb_name": "test-events",
            "entry_type": "event",
            "title": "Link Source",
            "date": "2025-04-01",
            "body": "Source entry.",
        },
    )
    target = server._dispatch_tool(
        "kb_create",
        {
            "kb_name": "test-events",
            "entry_type": "event",
            "title": "Link Target",
            "date": "2025-04-02",
            "body": "Target entry.",
        },
    )
    result = server._dispatch_tool(
        "kb_link",
        {
            "source_id": source["entry_id"],
            "source_kb": "test-events",
            "target_id": target["entry_id"],
            "relation": "related_to",
        },
    )
    assert result["linked"] is True
    assert "warnings" not in result


# ---------------------------------------------------------------------------
# CLI: pyrite link
# ---------------------------------------------------------------------------


def test_cli_link_json_carries_the_warning(cli_link_env):
    result = cli_link_env.cli(
        "link", "link-a", "link-b", "-k", "lk", "-r", "bogus_rel", "--format", "json"
    )
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["outcome"] == "done"
    assert _warning_for(doc) is not None


def test_cli_link_json_with_a_declared_relation_has_no_warnings_key(cli_link_env):
    result = cli_link_env.cli(
        "link", "link-a", "link-b", "-k", "lk", "-r", "implements", "--format", "json"
    )
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert "warnings" not in doc


def test_cli_link_rich_warns_on_stderr_not_stdout(cli_link_env):
    result = cli_link_env.cli(
        "link", "link-a", "link-b", "-k", "lk", "-r", "bogus_rel", "--format", "rich"
    )
    assert result.exit_code == 0, result.output
    stdout = plain(result.stdout)
    stderr = plain(result.stderr)
    assert "Linked: link-a --[bogus_rel]--> link-b (in lk)" in stdout
    assert "UNDECLARED_RELATION" not in stdout
    assert "UNDECLARED_RELATION" in stderr
    assert "bogus_rel" in stderr


# ---------------------------------------------------------------------------
# CLI: create --link, links bulk-create, task create
# ---------------------------------------------------------------------------


def test_cli_create_with_link_carries_the_warning(cli_link_env):
    result = cli_link_env.cli(
        "create",
        "-k",
        "lk",
        "-t",
        "note",
        "--title",
        "Linked note",
        "--link",
        "link-b:bogus_rel",
        "--format",
        "json",
    )
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["created"] is True
    assert doc["linked"] == [{"target": "link-b", "relation": "bogus_rel"}]
    assert _warning_for(doc) is not None


def test_cli_bulk_create_json_carries_the_warning_per_item(cli_link_env):
    specs = [
        {"source": "link-a", "target": "link-b", "relation": "bogus_rel"},
        {"source": "link-a", "target": "link-b", "relation": "related_to"},
    ]
    yaml_file = cli_link_env.root / "links.yaml"
    yaml_file.write_text(yaml.dump(specs), encoding="utf-8")
    created = cli_link_env.cli(
        "links", "bulk-create", str(yaml_file), "--kb", "lk", "--format", "json"
    )
    assert created.exit_code == 0, created.output
    doc = json.loads(created.output)
    assert [item["status"] for item in doc["results"]] == ["created", "created"]
    assert _warning_for(doc["results"][0]) is not None
    assert "warnings" not in doc["results"][1]

    # A second run skips both: the warning rides the skipped row too.
    skipped = cli_link_env.cli(
        "links", "bulk-create", str(yaml_file), "--kb", "lk", "--format", "json"
    )
    assert skipped.exit_code == 0, skipped.output
    doc = json.loads(skipped.output)
    assert [item["status"] for item in doc["results"]] == ["skipped", "skipped"]
    assert _warning_for(doc["results"][0]) is not None
    assert "warnings" not in doc["results"][1]


def test_cli_create_with_link_rich_warns_on_stderr_not_stdout(cli_link_env):
    result = cli_link_env.cli(
        "create",
        "-k",
        "lk",
        "-t",
        "note",
        "--title",
        "Linked note rich",
        "--link",
        "link-b:bogus_rel",
        "--format",
        "rich",
    )
    assert result.exit_code == 0, result.output
    assert "UNDECLARED_RELATION" not in plain(result.stdout)
    assert "UNDECLARED_RELATION" in plain(result.stderr)
    assert "bogus_rel" in plain(result.stderr)


def test_cli_bulk_create_rich_warns_on_stderr_not_stdout(cli_link_env):
    specs = [{"source": "link-a", "target": "link-b", "relation": "bogus_rel"}]
    yaml_file = cli_link_env.root / "links-rich.yaml"
    yaml_file.write_text(yaml.dump(specs), encoding="utf-8")
    result = cli_link_env.cli(
        "links", "bulk-create", str(yaml_file), "--kb", "lk", "--format", "rich"
    )
    assert result.exit_code == 0, result.output
    assert "UNDECLARED_RELATION" not in plain(result.stdout)
    assert "UNDECLARED_RELATION" in plain(result.stderr)


def test_cli_task_create_with_link_rich_warns_on_stderr_not_stdout(cli_link_env):
    result = cli_link_env.cli(
        "task",
        "create",
        "Do the rich thing",
        "-k",
        "lk",
        "--link",
        "link-b:bogus_rel",
        "--format",
        "rich",
    )
    assert result.exit_code == 0, result.output
    assert "UNDECLARED_RELATION" not in plain(result.stdout)
    assert "UNDECLARED_RELATION" in plain(result.stderr)


def test_task_create_with_link_carries_the_warning(link_env):
    db = PyriteDB(link_env["db_path"])
    try:
        svc = TaskService(link_env["config"], db)
        result = svc.create_task(
            "lk", "Do the thing", links=[{"target": "link-b", "relation": "bogus_rel"}]
        )
    finally:
        db.close()
    assert result["created"] is True
    assert result["linked"] == [{"target": "link-b", "relation": "bogus_rel"}]
    assert _warning_for(result) is not None


def test_link_with_an_undeclared_relation_still_writes_the_link(link_env):
    """Principle 2: the write succeeds; only the warning reports it (#1274)."""
    db = PyriteDB(link_env["db_path"])
    try:
        svc = KBService(link_env["config"], db)
        result = svc.add_link("link-a", "lk", "link-b", relation="bogus_rel")
    finally:
        db.close()
    assert result["created"] is True
    repo = KBRepository(link_env["config"].get_kb("lk"))
    entry = repo.load("link-a")
    assert {(lnk.target, lnk.relation) for lnk in entry.links} == {("link-b", "bogus_rel")}
