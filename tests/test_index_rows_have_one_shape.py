"""A field has one JSON type whichever reader returns it (#1503).

The property, from the user's side: "a field has one JSON type whichever
tool I read it with, and what I read I can write back unchanged". An index
row used to have no single projection: the raw-SQL readers handed back the
``metadata`` column as JSON text and ``aliases`` as text, the ORM readers
decoded them, and every reader returned a TEXT column's value (a task's or a
declared number's ``priority: 7``) as ``"7"``, which ``kb_update`` then wrote
back into the file as ``priority: "7"``.

The rule now lives in one place (principle 8): every reader of entry rows
returns them through ``shape_entry_row`` (``pyrite/storage/backends/
base_backend.py``), which decodes ``metadata`` to an object and ``aliases`` to
a list, lifts declared fields, and casts a TEXT column's value by the field's
declared type (``KBSchema.type_fields``; option B (i) of the maintainer's
decision of 2026-11-16). The single-entry read casts with the same function.

Where the code already has the list of readers, the cells here are
parametrised from it, so a new reader cannot be added without one:

- the MCP tool table (``PyriteMCPServer.tools``, iterated as
  ``tests/test_mcp_tool_registry_is_scoped.py`` iterates it): every tool is
  classified, and the row readers are compared with the file;
- the storage backends (``SearchBackend``'s methods), on SQLite and, in the
  ``pg`` job, Postgres;
- a structural scan of ``pyrite/storage`` for SQL that selects entry rows in
  a function that does not return through the shaper (a call whose result is
  dropped does not count: the shaped value must be what the function
  returns, #1698), and a scan of ``pyrite/services`` that keeps every
  services function with entry SQL either returning through the shaper or
  listed with a reason a test keeps from growing.

Expected values are written by hand from the files below, never computed by
the shaper (``tdd.md``: an oracle that restates the code shares its blind
spots).
"""

from __future__ import annotations

import ast
import json
import re
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from pyrite.config import KBConfig
from tests._world import build_world

REPO = Path(__file__).resolve().parent.parent

KB = "emp"
SW = "sw"

#: kb.yaml for the generic KB: `chore` declares `priority` a number and
#: `urgent` a checkbox. The index keeps `priority` in a TEXT column.
KB_YAML = """\
name: emp
types:
  chore:
    fields:
      priority: {type: number}
      urgent: {type: checkbox}
  flag:
    fields:
      priority: {type: number}
      status: {type: checkbox}
  dated:
    fields:
      date: {type: number}
"""

FILES = {
    # A declared number in a TEXT column, a nested undeclared object in the
    # bag, an empty aliases list.
    "chores/c-sweep.md": (
        "---\nid: c-sweep\ntype: chore\ntitle: Sweep the zebra yard\nstatus: open\n"
        "priority: 7\nimportance: 4\nassignee: alice\ndue_date: 2020-01-01\n"
        "location: Paris\ntags:\n- errand\naliases: []\nroom:\n  floor: 2\n"
        "---\nzebra stripes\n"
    ),
    # The issue's case: a task's priority, an undeclared key, an alias.
    "tasks/register-domain.md": (
        "---\nid: register-domain\ntype: task\ntitle: Register the zebra domain\n"
        "status: open\npriority: 7\nimportance: 4\nassignee: alice\n"
        "due_date: 2020-01-01\nlocation: Paris\ntags:\n- errand\naliases:\n- Reg\n"
        "colour: blue\n---\nzebra domain\n"
    ),
    # Nothing but the basics: `metadata` and `aliases` empty (the row's
    # `metadata` is set to NULL below, an old row's shape).
    "notes/n-plain.md": (
        "---\nid: n-plain\ntype: note\ntitle: Plain zebra note\nstatus: open\n"
        "importance: 4\nassignee: alice\ndue_date: 2020-01-01\nlocation: Paris\n"
        "tags:\n- errand\n---\nzebra plain\n"
    ),
}

SW_FILES = {
    # A declared field held in the bag (`rank`), lifted on every reader.
    "backlog/b-one.md": (
        "---\nid: b-one\ntype: backlog_item\ntitle: One zebra item\nkind: bug\n"
        "status: open\npriority: high\nimportance: 4\nassignee: alice\nrank: 3\n"
        "due_date: 2020-01-01\nlocation: Paris\ntags:\n- errand\n---\nzebra item\n"
    ),
}

#: What each entry's row says, by hand from the files above. `metadata`
#: lists the undeclared keys every reader's bag must hold with these values
#: (the ORM row keeps the whole bag; the single read keeps only undeclared
#: keys, #1025 option B), so the check is "holds these", by key.
EXPECTED: dict[str, dict[str, Any]] = {
    "c-sweep": {
        "priority": 7,
        "importance": 4,
        "aliases": [],
        "metadata": {"room": {"floor": 2}},
    },
    "register-domain": {
        "priority": 7,
        "importance": 4,
        "aliases": ["Reg"],
        "metadata": {"colour": "blue"},
    },
    "n-plain": {"importance": 4, "aliases": [], "metadata": {}},
    "b-one": {"priority": "high", "importance": 4, "aliases": [], "rank": 3, "metadata": {}},
}


def _rows_check(rows: list[dict[str, Any]], *, reader: str, skip: set[str] = frozenset()) -> int:
    """Compare every row of a known entry with EXPECTED; return how many."""
    seen = 0
    for row in rows:
        want = EXPECTED.get(row.get("id"))
        if want is None:
            continue
        seen += 1
        # Every row reader here carries `metadata`: a cell whose rows lost it
        # would pass without checking anything.
        assert "metadata" in row, (reader, row["id"], sorted(row))
        for key, value in want.items():
            if key not in row or (row["id"], key) in skip or key in skip:
                continue
            got = row[key]
            if key == "metadata":
                assert isinstance(got, dict), (reader, row["id"], key, got)
                for k, v in value.items():
                    assert got.get(k) == v, (reader, row["id"], k, got)
            else:
                assert got == value and type(got) is type(value), (
                    reader,
                    row["id"],
                    key,
                    got,
                    value,
                )
    return seen


# ---------------------------------------------------------------------------
# The world: real files, the real indexer, the real surfaces
# ---------------------------------------------------------------------------


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


@pytest.fixture(scope="module")
def world() -> Iterator[Any]:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        emp, sw = root / KB, root / SW
        _write(emp, FILES)
        (emp / "kb.yaml").write_text(KB_YAML)
        _write(sw, SW_FILES)
        w = build_world(
            root / "world",
            kbs=[
                KBConfig(name=KB, path=emp, kb_type="generic"),
                KBConfig(name=SW, path=sw, kb_type="software"),
            ],
        )
        # An old row's shape: the `metadata` column NULL.
        w.db.execute_write_sql("UPDATE entry SET metadata = NULL WHERE id = 'n-plain'")
        try:
            yield w
        finally:
            w.close()


def _mcp(world, name: str, args: dict[str, Any]) -> dict[str, Any]:
    # A server per call: a plugin's tool context is process-wide and names
    # the database of the last server built, so a server kept across another
    # world's (closed with it) would answer from a closed database.
    result = world.mcp("admin")._dispatch_tool(name, args)
    assert "error" not in result, (name, result)
    return result


def _entries(key: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    return lambda result: list(result.get(key) or [])


#: The MCP tools that return index entry rows, with the call that returns
#: the seeded entries and where the rows are in its result.
MCP_ROW_READERS: dict[str, list[tuple[dict[str, Any], Callable]]] = {
    "kb_get": [
        ({"kb_name": KB, "entry_id": eid}, lambda r: [r["entry"]])
        for eid in ("c-sweep", "register-domain", "n-plain")
    ]
    + [({"kb_name": SW, "entry_id": "b-one"}, lambda r: [r["entry"]])],
    "kb_list_entries": [({"kb_name": k}, _entries("entries")) for k in (KB, SW)],
    "kb_recent": [({"kb_name": k}, _entries("entries")) for k in (KB, SW)],
    "kb_batch_read": [
        (
            {
                "entries": [
                    {"entry_id": "c-sweep", "kb_name": KB},
                    {"entry_id": "register-domain", "kb_name": KB},
                    {"entry_id": "n-plain", "kb_name": KB},
                    {"entry_id": "b-one", "kb_name": SW},
                ]
            },
            _entries("entries"),
        )
    ],
    "kb_find_by_status": [
        ({"kb_name": k, "status": "open"}, _entries("entries")) for k in (KB, SW)
    ],
    "kb_find_by_assignee": [
        ({"kb_name": k, "assignee": "alice"}, _entries("entries")) for k in (KB, SW)
    ],
    "kb_find_overdue": [
        ({"kb_name": k, "as_of": "2030-01-01"}, _entries("entries")) for k in (KB, SW)
    ],
    "kb_find_by_location": [
        ({"kb_name": k, "location": "Paris"}, _entries("entries")) for k in (KB, SW)
    ],
    "kb_search": [
        ({"kb_name": k, "query": "zebra", **extra}, _entries("results"))
        for k in (KB, SW)
        for extra in ({}, {"fields": ["metadata", "aliases", "priority", "importance", "rank"]})
    ],
}

#: Tools that build their own dicts from rows (not the index row shape).
#: Each is called where cheap and every `metadata`/`aliases` it returns,
#: anywhere in the result, must be an object/list; the args are None where
#: the tool needs state these files do not have.
MCP_OWN_DICTS: dict[str, dict[str, Any] | None] = {
    "kb_read_body": {"kb_name": KB, "entry_id": "c-sweep"},
    "kb_orient": {"kb_name": KB},
    "kb_timeline": {},
    "kb_backlinks": {"kb_name": KB, "entry_id": "c-sweep"},
    "kb_discover_neighbors": None,
    "kb_batch_suggest": None,
    "kb_tags": {"kb_name": KB},
    "kb_stats": {},
    "task_list": {"kb_name": KB},
    "task_status": {"kb_name": KB, "task_id": "register-domain"},
    "task_subtree": {"kb_name": KB, "task_id": "register-domain"},
    "task_ancestors": {"kb_name": KB, "task_id": "register-domain"},
    "task_blocked_by": {"kb_name": KB, "task_id": "register-domain"},
    "task_critical_path": {"kb_name": KB, "task_id": "register-domain"},
    "sw_adrs": {"kb_name": SW},
    "sw_backlog": {"kb_name": SW},
    "sw_board": {"kb_name": SW},
    "sw_check_ready": None,
    "sw_component": None,
    "sw_context_for_item": None,
    "sw_conventions": {"kb_name": SW},
    "sw_epic_detail": None,
    "sw_epics": {"kb_name": SW},
    "sw_milestones": {"kb_name": SW},
    "sw_pull_next": {"kb_name": SW},
    "sw_review_queue": {"kb_name": SW},
    "sw_standards": {"kb_name": SW},
    "sw_validations": {"kb_name": SW},
    "wiki_quality_stats": None,
    "wiki_review_queue": None,
    "wiki_stubs": None,
    "social_newest": None,
    "social_top": None,
    "social_reputation": None,
    "zettel_graph": None,
    "zettel_inbox": None,
    "list_edge_types": {},
    "kb_list": {},
    "kb_schema": {"kb_name": KB},
    # A write: needs an open task, and would change the shared world. Its
    # `task` is KBService.get_entry's read, the one kb_get returns (#1685).
    "task_start": None,
}

#: Tools whose result carries no entry rows: writes, registry, QA, admin.
MCP_NO_ENTRY_ROWS = {
    "kb_create": "write: returns the created entry's id and outcome",
    "kb_update": "write: returns the outcome",
    "kb_delete": "write",
    "kb_bulk_create": "write",
    "kb_link": "write",
    "kb_commit": "git: returns the commit",
    "kb_push": "git",
    "kb_manage": "admin",
    "kb_index_sync": "admin: index counts",
    "kb_index_job_status": "admin: job status",
    "kb_registry_add": "registry",
    "kb_registry_health": "registry: health counts",
    "kb_registry_reindex": "registry",
    "kb_registry_remove": "registry",
    "kb_qa_assess": "QA: findings",
    "kb_qa_status": "QA: counts",
    "kb_qa_validate": "QA: findings",
    "task_create": "write",
    "task_update": "write",
    "task_claim": "write",
    "task_finish": "write: returns the status path walked",
    "task_park": "write: returns the park written",
    "task_unpark": "write: returns the keys removed",
    "task_checkpoint": "write",
    "task_decompose": "write",
    "sw_create_adr": "write",
    "sw_create_backlog_item": "write",
    "sw_claim": "write",
    "sw_submit": "write",
    "sw_review": "write",
    "sw_transition": "write",
    "sw_prioritize": "write",
    "sw_refine": "write",
    "sw_log": "write",
    "social_post": "write",
    "social_vote": "write",
    "wiki_assess_quality": "write: a QA assessment",
    "wiki_protect": "write",
    "wiki_submit_review": "write",
}

#: Experimental until 0.28 (#657): out of this theme's scope.
OUT_OF_SCOPE_PREFIXES = ("investigation_",)


def _all_tools() -> set[str]:
    from pyrite.config import PyriteConfig, Settings
    from pyrite.server.mcp_server import PyriteMCPServer

    names: set[str] = set()
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "k").mkdir()
        config = PyriteConfig(
            knowledge_bases=[KBConfig(name="k", path=root / "k", kb_type="generic")],
            settings=Settings(index_path=root / "i.db"),
        )
        for tier in ("read", "write", "admin"):
            server = PyriteMCPServer(config=config, tier=tier)
            try:
                names |= set(server.tools)
            finally:
                server.close()
    return names


@pytest.mark.control(
    reason="a ratchet over the tool table: it holds before the fix too, and fails when a tool is added without a cell"
)
def test_every_mcp_tool_is_classified():
    """A new tool cannot be added without a cell: it is a row reader
    (compared with the file below), an own-dict tool (walked), a tool with no
    entry rows (with a reason), or out of scope."""
    tools = {t for t in _all_tools() if not t.startswith(OUT_OF_SCOPE_PREFIXES)}
    classified = set(MCP_ROW_READERS) | set(MCP_OWN_DICTS) | set(MCP_NO_ENTRY_ROWS)
    assert tools - classified == set(), "unclassified MCP tools"
    assert classified - tools == set(), "classified tools that no longer exist"
    overlap = (
        (set(MCP_ROW_READERS) & set(MCP_OWN_DICTS))
        | (set(MCP_ROW_READERS) & set(MCP_NO_ENTRY_ROWS))
        | (set(MCP_OWN_DICTS) & set(MCP_NO_ENTRY_ROWS))
    )
    assert overlap == set()


def _skips_for(tool: str) -> set:
    skip: set = set()
    if tool == "kb_search":
        # The keyword row's `rank` is bm25 (a projection the search owns);
        # a declared `rank` is never lifted over a key the row already has.
        skip.add(("b-one", "rank"))
    return skip


@pytest.mark.parametrize("tool", sorted(MCP_ROW_READERS))
def test_an_mcp_row_reader_returns_each_field_with_its_files_type(world, tool):
    seen = 0
    for args, rows_of in MCP_ROW_READERS[tool]:
        rows = rows_of(_mcp(world, tool, args))
        seen += _rows_check(rows, reader=tool, skip=_skips_for(tool))
    assert seen, f"{tool} returned none of the seeded entries"


def _task_priorities(world, tool: str) -> list[Any]:
    return [
        row["priority"]
        for args, rows_of in MCP_ROW_READERS[tool]
        for row in rows_of(_mcp(world, tool, args))
        if row.get("id") == "register-domain" and "priority" in row
    ]


#: The row readers whose rows select the `priority` column (the keyword
#: search row does not: its projection is the search's own).
_PRIORITY_READERS = sorted(t for t in MCP_ROW_READERS if t != "kb_search")


@pytest.mark.parametrize("tool", _PRIORITY_READERS)
def test_a_task_priority_reads_as_the_integer_in_the_file_on_every_mcp_row_reader(world, tool):
    """The issue's case: `priority: 7` in a task file reads `7` on every
    index reader, as `task_list` reads it. `task` declares `priority` a
    number (`TASK_TYPE_METADATA["fields"]`, decision (a) of 2026-11-17)."""
    values = _task_priorities(world, tool)
    assert values, f"{tool} returned no task priority to compare"
    assert all(v == 7 and type(v) is int for v in values), (tool, values)


def test_a_task_declares_its_priority_a_number_where_the_schema_reads_declarations():
    from pyrite.schema import KBSchema

    assert KBSchema().type_fields("task")["priority"].field_type == "number"


@pytest.mark.parametrize("surface", ["mcp", "cli", "rest"])
def test_a_task_priority_read_and_written_back_leaves_the_file_byte_identical(rt_world, surface):
    """The issue's round trip on a task: `kb_get` used to read `"7"`, and an
    update with it rewrote `priority: 7` as `priority: "7"`."""
    w, emp = rt_world
    path = emp / "tasks/register-domain.md"
    before = path.read_bytes()
    value = _read_priority(w, surface, "register-domain")
    assert value == 7 and type(value) is int, value
    _write_priority(w, surface, "register-domain", value)
    assert path.read_bytes() == before


@pytest.mark.control(
    reason="a create never wrote more than the type's own defaults; pinned so declaring "
    "task.priority (no default) never adds a key to a created task's file"
)
def test_declaring_a_task_priority_adds_nothing_to_a_created_tasks_file(tmp_path):
    emp = tmp_path / KB
    emp.mkdir()
    w = build_world(
        tmp_path / "world", kbs=[KBConfig(name=KB, path=emp, kb_type="generic")], rest=False
    )
    try:
        _mcp(w, "kb_create", {"kb_name": KB, "entry_type": "task", "title": "Plain task"})
    finally:
        w.close()
    text = (emp / "tasks/plain-task.md").read_text()
    front = text.split("---")[1]
    keys = [
        line.split(":")[0]
        for line in front.strip().splitlines()
        if not line.startswith(" ") and not line.startswith(("created_at", "updated_at"))
    ]
    assert keys == ["id", "title", "type", "importance", "status", "priority"], text
    assert "\npriority: 5\n" in text


def _walk_shapes(value: Any, where: str) -> None:
    if isinstance(value, dict):
        if "metadata" in value and value["metadata"] is not None:
            assert isinstance(value["metadata"], dict), (where, value["metadata"])
        if "aliases" in value and value["aliases"] is not None:
            assert isinstance(value["aliases"], list), (where, value["aliases"])
        for k, v in value.items():
            _walk_shapes(v, f"{where}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _walk_shapes(v, f"{where}[{i}]")


@pytest.mark.parametrize("tool", sorted(t for t, a in MCP_OWN_DICTS.items() if a is not None))
@pytest.mark.control(
    reason="own-dict tools build their own dicts and were never string-shaped; pinned so one that starts returning an index row must return it shaped"
)
def test_an_own_dict_tool_returns_no_metadata_or_aliases_as_text(world, tool):
    _walk_shapes(_mcp(world, tool, MCP_OWN_DICTS[tool]), tool)


# ---------------------------------------------------------------------------
# CLI --format json and REST
# ---------------------------------------------------------------------------


def _cli_json(world, *args: str) -> Any:
    result = world.cli(*args, "--format", "json")
    assert result.exit_code == 0, (args, result.output)
    return json.loads(result.output)


CLI_ROW_READERS: dict[str, Callable[[Any], list[dict[str, Any]]]] = {
    "get": lambda w: (
        [_cli_json(w, "get", "c-sweep", "-k", KB)] + [_cli_json(w, "get", "b-one", "-k", SW)]
    ),
    "list-entries": lambda w: (
        _cli_json(w, "list-entries", "-k", KB)["entries"]
        + _cli_json(w, "list-entries", "-k", SW)["entries"]
    ),
    "recent": lambda w: _cli_json(w, "recent", "-k", KB)["entries"],
    "search": lambda w: (
        _cli_json(w, "search", "zebra", "-k", KB, "--fields", "*")["results"]
        + _cli_json(w, "search", "zebra", "-k", SW, "--fields", "*")["results"]
    ),
    "batch-read": lambda w: _cli_json(w, "batch-read", f"{KB}:c-sweep", f"{SW}:b-one")["entries"],
}


@pytest.mark.parametrize("command", sorted(CLI_ROW_READERS))
def test_a_cli_json_row_reader_returns_each_field_with_its_files_type(world, command):
    rows = CLI_ROW_READERS[command](world)
    skip = _skips_for("kb_search" if command == "search" else command)
    assert _rows_check(rows, reader=f"cli {command}", skip=skip)


def _rest(world, method: str, url: str, **kw) -> Any:
    resp = getattr(world.client, method)(url, **kw)
    assert resp.status_code == 200, (url, resp.status_code, resp.text)
    return resp.json()


REST_ROW_READERS: dict[str, Callable[[Any], list[dict[str, Any]]]] = {
    "GET /api/entries": lambda w: (
        _rest(w, "get", "/api/entries", params={"kb": KB})["entries"]
        + _rest(w, "get", "/api/entries", params={"kb": SW})["entries"]
    ),
    "GET /api/entries/{id}": lambda w: [
        _rest(w, "get", "/api/entries/c-sweep", params={"kb": KB}),
        _rest(w, "get", "/api/entries/b-one", params={"kb": SW}),
    ],
    "POST /api/entries/batch": lambda w: _rest(
        w,
        "post",
        "/api/entries/batch",
        json={
            "entries": [
                {"entry_id": "c-sweep", "kb_name": KB},
                {"entry_id": "b-one", "kb_name": SW},
            ]
        },
    )["entries"],
    "GET /api/search?fields=metadata,importance": lambda w: _rest(
        w, "get", "/api/search", params={"q": "zebra", "kb": KB, "fields": "metadata,importance"}
    )["results"],
}


@pytest.mark.parametrize("route", sorted(REST_ROW_READERS))
def test_a_rest_row_reader_returns_each_field_with_its_files_type(world, route):
    rows = REST_ROW_READERS[route](world)
    skip = _skips_for("kb_search" if "search" in route else route)
    assert _rows_check(rows, reader=route, skip=skip)


# ---------------------------------------------------------------------------
# The storage backends, SQLite and Postgres
# ---------------------------------------------------------------------------

#: Every `SearchBackend` method that returns entry rows, called so it returns
#: the seeded entries.
BACKEND_ROW_READERS: dict[str, Callable[[Any], list[dict[str, Any]]]] = {
    "get_entry": lambda be: [be.get_entry("c-sweep", KB), be.get_entry("n-plain", KB)],
    "get_entries": lambda be: be.get_entries([("c-sweep", KB), ("n-plain", KB)]),
    "list_entries": lambda be: be.list_entries(kb_name=KB),
    "search": lambda be: be.search("zebra", kb_name=KB),
    "search_by_tag": lambda be: be.search_by_tag("errand", kb_name=KB),
    "search_by_date_range": lambda be: be.search_by_date_range(
        "2019-01-01", "2021-01-01", kb_name=KB
    ),
    "search_by_tag_prefix": lambda be: be.search_by_tag_prefix("errand", kb_name=KB),
    "list_entries_in_folder": lambda be: (
        be.list_entries_in_folder(KB, "chores") + be.list_entries_in_folder(KB, "notes")
    ),
    "search_semantic": lambda be: be.search_semantic([0.05] * 384, kb_name=KB, limit=10),
}

#: `SearchBackend` methods that return no entry rows, each with why.
BACKEND_NOT_ROWS = {
    "close": "lifecycle",
    "upsert_entry": "write",
    "delete_entry": "write",
    "count_entries": "a count",
    "get_tags_for_entries": "tag names by entry key, no entry rows (#1986)",
    "get_distinct_types": "type names",
    "get_entries_for_indexing": "the indexer's id/path/hash projection, no metadata",
    "upsert_embedding": "write",
    "has_embeddings": "a bool",
    "embedding_stats": "counts",
    "get_embedded_rowids": "row ids",
    "get_entries_for_embedding": "the embedder's id/title/body projection, no metadata",
    "delete_embedding": "write",
    "get_edge_endpoints": "edge rows",
    "get_edges_by_endpoint": "edge rows",
    "get_edges_between": "edge rows",
    "get_backlinks": "link rows (id, title, relation), no metadata",
    "get_outlinks": "link rows, no metadata",
    "get_kbs_holding": "KB names",
    "entry_ids_folding_like": "entry ids that fold equal (ADR-0055 3.2), no metadata",
    "entry_meta_states": "each row's meta_state text by (id, kb) (#2569), no metadata",
    "get_graph_data": "graph nodes and edges",
    "get_most_linked": "id/title/count rows",
    "get_orphans": "id/title rows",
    "get_all_tags": "tag counts",
    "get_tags_as_dicts": "tag counts",
    "get_timeline": "a fixed timeline projection with date and location as stored text",
    "get_refs_from": "ref rows",
    "get_refs_to": "ref rows",
    "count_entries_in_folder": "a count",
    "keyword_searched_parts": "a list of entry part names",
    "get_global_counts": "counts",
    "aggregate": "groups with a count and a value (ADR-0056), no entry rows",
    "protocol_stamp": "slot fingerprints by type name",
    "set_protocol_stamp": "write",
    "stamp_first": "write",
}


def _protocol_methods() -> set[str]:
    from pyrite.storage.backends.protocol import SearchBackend

    return {n for n, v in vars(SearchBackend).items() if callable(v) and not n.startswith("_")}


@pytest.mark.control(
    reason="a ratchet over SearchBackend's methods: it holds before the fix too, and fails when a method is added without a cell"
)
def test_every_backend_method_is_classified():
    methods = _protocol_methods()
    classified = set(BACKEND_ROW_READERS) | set(BACKEND_NOT_ROWS)
    assert methods - classified == set(), "unclassified SearchBackend methods"
    assert classified - methods == set(), "classified methods that no longer exist"


def _seed(be) -> None:
    common = {
        "kb_name": KB,
        "summary": "",
        "status": "open",
        "importance": 4,
        "assignee": "alice",
        "due_date": "2020-01-01",
        "location": "Paris",
        "date": "2020-06-01",
        "tags": ["errand"],
        "sources": [],
        "links": [],
    }
    be.upsert_entry(
        {
            **common,
            "id": "c-sweep",
            "entry_type": "chore",
            "title": "Sweep the zebra yard",
            "body": "zebra stripes",
            "file_path": "chores/c-sweep.md",
            # What the indexer stores: the TEXT column's text, the bag's JSON.
            "priority": "7",
            "metadata": {"priority": 7, "room": {"floor": 2}},
            "aliases": [],
        }
    )
    be.upsert_entry(
        {
            **common,
            "id": "n-plain",
            "entry_type": "note",
            "title": "Plain zebra note",
            "body": "zebra plain",
            "file_path": "notes/n-plain.md",
            "metadata": {},
        }
    )
    from sqlalchemy import text

    session = be._session
    session.execute(text("UPDATE entry SET metadata = NULL WHERE id = 'n-plain'"))
    session.commit()
    if getattr(be, "vec_available", False):
        for eid in ("c-sweep", "n-plain"):
            be.upsert_embedding(eid, KB, [0.05] * 384)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.pg)])
def seeded_backend(request, tmp_path):
    kb_path = tmp_path / KB
    kb_path.mkdir()
    (kb_path / "kb.yaml").write_text(KB_YAML)
    if request.param == "sqlite":
        from pyrite.storage.database import PyriteDB

        db = PyriteDB(tmp_path / "index.db")
        db.register_kb(KB, "generic", str(kb_path), "")
        try:
            _seed(db.backend)
            yield db.backend
        finally:
            db.close()
    else:
        from tests.backends.conftest import _require_pg, _setup_pg_backend, _teardown_postgres

        _require_pg()
        be, engine, session = _setup_pg_backend((KB, "generic", str(kb_path), ""))
        try:
            _seed(be)
            yield be
        finally:
            _teardown_postgres(engine, session)


@pytest.mark.parametrize("method", sorted(BACKEND_ROW_READERS))
def test_a_backend_row_reader_returns_each_field_with_its_files_type(seeded_backend, method):
    if method == "search_semantic" and not getattr(seeded_backend, "vec_available", False):
        pytest.skip("vector search not available on this backend")
    rows = [r for r in BACKEND_ROW_READERS[method](seeded_backend) if r]
    assert _rows_check(rows, reader=method), f"{method} returned none of the seeded entries"


def test_the_find_readers_return_each_field_with_its_files_type(world):
    """`PyriteDB`'s protocol-aware finds (SQLite: `queries.py`)."""
    db = world.db
    readers = {
        "find_by_status": db.find_by_status("open", kb_name=KB),
        "find_by_assignee": db.find_by_assignee("alice", kb_name=KB),
        "find_overdue": db.find_overdue(as_of="2030-01-01", kb_name=KB),
        "find_by_location": db.find_by_location("Paris", kb_name=KB),
    }
    for name, rows in readers.items():
        # A note's `status` is its bag's, not the column's: the finds return
        # the two entries whose type has the column.
        assert {"c-sweep", "register-domain"} <= {r["id"] for r in rows}, name
        _rows_check(rows, reader=name)


# ---------------------------------------------------------------------------
# What a caller reads it can write back without changing the file
# ---------------------------------------------------------------------------


@pytest.fixture
def rt_world(tmp_path):
    emp = tmp_path / KB
    _write(emp, FILES)
    (emp / "kb.yaml").write_text(KB_YAML)
    w = build_world(tmp_path / "world", kbs=[KBConfig(name=KB, path=emp, kb_type="generic")])
    try:
        yield w, emp
    finally:
        w.close()


def _read_priority(w, surface: str, entry_id: str) -> Any:
    if surface == "mcp":
        return _mcp(w, "kb_get", {"kb_name": KB, "entry_id": entry_id})["entry"]["priority"]
    if surface == "cli":
        return _cli_json(w, "get", entry_id, "-k", KB)["priority"]
    return _rest(w, "get", f"/api/entries/{entry_id}", params={"kb": KB})["priority"]


def _write_priority(w, surface: str, entry_id: str, value: Any) -> None:
    if surface == "mcp":
        _mcp(w, "kb_update", {"kb_name": KB, "entry_id": entry_id, "priority": value})
    elif surface == "cli":
        # The CLI's `-f` takes text; the value read is sent as JSON prints it.
        result = w.cli("update", entry_id, "-k", KB, "-f", f"priority={json.dumps(value)}")
        assert result.exit_code == 0, result.output
    else:
        _rest(
            w,
            "patch",
            f"/api/entries/{entry_id}",
            json={"kb": KB, "field": "priority", "value": value},
        )


SURFACES = ("mcp", "cli", "rest")


@pytest.mark.parametrize("surface", SURFACES)
def test_a_declared_number_read_and_written_back_leaves_the_file_byte_identical(rt_world, surface):
    w, emp = rt_world
    path = emp / "chores/c-sweep.md"
    before = path.read_bytes()
    value = _read_priority(w, surface, "c-sweep")
    assert value == 7 and type(value) is int, value
    _write_priority(w, surface, "c-sweep", value)
    assert path.read_bytes() == before


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.control(
    reason="an update of another field never touched `priority`'s bytes; pinned so the cast on read never leaks into a write"
)
def test_an_update_of_another_field_leaves_a_typed_values_bytes_alone(rt_world, surface):
    w, emp = rt_world
    path = emp / "chores/c-sweep.md"
    before = path.read_text()
    if surface == "mcp":
        _mcp(w, "kb_update", {"kb_name": KB, "entry_id": "c-sweep", "title": "Sweep it"})
    elif surface == "cli":
        assert w.cli("update", "c-sweep", "-k", KB, "--title", "Sweep it").exit_code == 0
    else:
        _rest(
            w,
            "patch",
            "/api/entries/c-sweep",
            json={"kb": KB, "field": "title", "value": "Sweep it"},
        )
    after = path.read_text()
    assert after == before.replace("title: Sweep the zebra yard", "title: Sweep it"), after
    assert "\npriority: 7\n" in after


def test_a_single_read_and_the_list_rows_agree_on_a_declared_number(rt_world):
    w, _emp = rt_world
    read = _mcp(w, "kb_get", {"kb_name": KB, "entry_id": "c-sweep"})["entry"]["priority"]
    listed = {
        r["id"]: r["priority"]
        for r in _mcp(w, "kb_find_by_status", {"kb_name": KB, "status": "open"})["entries"]
    }
    assert read == listed["c-sweep"] == 7
    assert type(read) is type(listed["c-sweep"]) is int


#: A declared number's file spelling -> what a read returns, by hand from
#: the maintainer's rule (#1628, 2026-11-17): only plain ASCII whole numbers
#: and decimals are numbers; every other text stays the file's text.
SPELLINGS = {
    "7": 7,
    "2.5": 2.5,
    '"7"': 7,
    '"007"': "007",
    '"+7"': "+7",
    '" 7 "': " 7 ",
    '"7."': "7.",
    '"1e3"': "1e3",
    '"٧"': "٧",
    '"７"': "７",
    '"7.50"': "7.50",
    # A leading minus is part of a number (the maintainer, 2026-11-17, fix
    # round 2); a leading plus, and "-0" (which would write back as 0), are not.
    "-7": -7,
    "-1.5": -1.5,
    '"-7"': -7,
    '"-1.5"': -1.5,
    '"-0"': "-0",
}


def _spelling_params() -> list[Any]:
    """A spelling that stays text read as text on `dev` too: a control, red
    against a cast looser than the rule (`"007"` read as 7 in a draft of this
    change), never against `dev`."""
    reason = (
        "text the strict rule keeps was text before the change too; pinned so a looser "
        "cast (which read it as a number and let a write-back respell the file) fails"
    )
    return [
        pytest.param(sp, marks=[pytest.mark.control(reason=reason)])
        if isinstance(want, str)
        else sp
        for sp, want in SPELLINGS.items()
    ]


def _chore(spelling: str) -> str:
    return (
        f"---\nid: c-spelt\ntype: chore\ntitle: Spelt\nstatus: open\npriority: {spelling}\n---\nq\n"
    )


@pytest.mark.parametrize("spelling", _spelling_params())
def test_a_declared_numbers_file_spelling_reads_by_the_strict_rule(rt_world, spelling):
    """A read never rewrites the file, whatever it returns. The list row and
    a single read's `derived` hold the rule's reading; the single read's
    field is the file's own value (#2376, #2402), YAML's parse of it."""
    w, emp = rt_world
    path = emp / "chores/c-spelt.md"
    path.write_text(_chore(spelling))
    w.index(KB)
    want = SPELLINGS[spelling]
    entry = _mcp(w, "kb_get", {"kb_name": KB, "entry_id": "c-spelt"})["entry"]
    files = yaml.safe_load(f"v: {spelling}")["v"]
    assert entry["priority"] == files and type(entry["priority"]) is type(files), entry
    for got in (
        entry["derived"].get("priority", entry["priority"]),
        {r["id"]: r["priority"] for r in _mcp(w, "kb_list_entries", {"kb_name": KB})["entries"]}[
            "c-spelt"
        ],
    ):
        # The single read returns the file's own string (a `str` subclass).
        same_type = isinstance(got, str) if isinstance(want, str) else type(got) is type(want)
        assert got == want and same_type, (spelling, got)
    assert path.read_text() == _chore(spelling)


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("spelling", _spelling_params())
def test_a_declared_number_read_and_written_back_leaves_what_the_rule_says(
    rt_world, surface, spelling
):
    """What a caller reads, sent back as one field, leaves the file as it
    was. The stated exception of the decisions on #1628 (a quoted plain
    number read as that number, and written back unquoted) is gone: a single
    read returns the file's own value (#2376), and the number is under
    `derived`."""
    w, emp = rt_world
    path = emp / "chores/c-spelt.md"
    path.write_text(_chore(spelling))
    w.index(KB)
    value = _read_priority(w, surface, "c-spelt")
    _write_priority(w, surface, "c-spelt", value)
    assert path.read_text() == _chore(spelling), (spelling, value)


@pytest.mark.control(
    reason="text that is no number was text before the fix; pinned so the cast never loses a value"
)
def test_a_value_a_declared_number_cannot_read_stays_text(rt_world):
    """No lossy cast: text that is no number stays the file's text."""
    w, emp = rt_world
    path = emp / "chores/c-word.md"
    path.write_text(
        "---\nid: c-word\ntype: chore\ntitle: Word\nstatus: open\npriority: high\n---\nw\n"
    )
    w.index(KB)
    rows = _mcp(w, "kb_list_entries", {"kb_name": KB})["entries"]
    assert {r["id"]: r.get("priority") for r in rows}["c-word"] == "high"
    assert _mcp(w, "kb_get", {"kb_name": KB, "entry_id": "c-word"})["entry"]["priority"] == "high"


# ---------------------------------------------------------------------------
# The rule is structural: no storage reader builds entry rows past the shaper
# ---------------------------------------------------------------------------

#: The columns whose value the shaper decodes or casts: a SELECT from (or
#: joining) `entry` that returns any of them, or `*`, returns entry rows.
_SHAPED_COLUMNS = (
    r"metadata|aliases|date|status|location|lifecycle|assignee|assigned_at|priority"
    r"|due_date|start_date|end_date|coordinates"
)
_ENTRY_SELECT = re.compile(
    r"SELECT\s+(?P<sel>(?:(?!SELECT)[\s\S])*?)\b(?:FROM|JOIN)\s+entry\b", re.IGNORECASE
)
_SHAPED_SELECTION = re.compile(rf"(^|[\s,.])\*|\b({_SHAPED_COLUMNS})\b", re.IGNORECASE)
_AGGREGATE = re.compile(r"\s*(COUNT|MAX|MIN|1\b)", re.IGNORECASE)

#: Functions whose SQL selects such columns and that return no entry row to a
#: caller, or one the shaper cannot read, each with why.
STRUCTURAL_ALLOWLIST = {
    ("pyrite/storage/index.py", "_check_off_list_values"): (
        "index health's enum scan reads the stored column itself; returns findings, not rows"
    ),
    ("pyrite/storage/index.py", "check_health"): (
        "index health compares stored columns with the files; returns findings, not rows"
    ),
    ("pyrite/storage/backends/base_backend.py", "get_timeline"): (
        "the fixed timeline projection returns date and location as stored text "
        "as documented in docs/json-contracts.md"
    ),
    ("pyrite/storage/kb_ops.py", "get_kb_stats"): "`k.*` is the kb table, not entry rows",
}

#: Functions in `pyrite/services` whose SQL selects shaped columns from
#: `entry` and that do not return through the storage shaper, each with why
#: the row-shaper rule does not bind them: the services build their own
#: dicts (the own-dict readers of the MCP classification above), judge the
#: rows as stored (QA), or read a column in order to write. None hands a
#: caller an index row to write back. The test below fails when a services
#: function with entry SQL is missing here, so this list cannot grow
#: without a reason, and when an entry here is no longer found, so it
#: cannot go stale; a listed function that starts returning through the
#: shaper leaves the list and joins the rule.
SERVICES_ENTRY_SQL = {
    ("pyrite/services/kb_service.py", "claim_entry"): (
        "a write: reads the assignee and status columns to arbitrate a claim; "
        "returns the claim outcome, not a row"
    ),
    ("pyrite/services/kb_service.py", "_claim_refused"): (
        "a write: compares the row's status, assignee and content_hash with the "
        "row built from the file, to rebuild a row that has fallen behind (#2074); "
        "returns the claim outcome, not a row"
    ),
    ("pyrite/services/kb_service.py", "_undo_claim_swap"): (
        "a write: reads the row's status and assignee to undo a claim's swap only "
        "while the row is still that swap (#2074); returns nothing"
    ),
    ("pyrite/services/qa_analytics_service.py", "coverage_stats"): (
        "counts and grouped counts (one leg counts links per entry); returns a stats dict, not rows"
    ),
    ("pyrite/services/qa_service.py", "validate_entry"): (
        "QA judges the row as stored and returns findings, not the row; a shaped "
        "row would hide the stored shape it checks"
    ),
    ("pyrite/services/qa_service.py", "_is_recently_assessed"): (
        "returns a bool from one extracted metadata value; no row"
    ),
    ("pyrite/services/qa_service.py", "get_assessments"): (
        "builds the assessment dicts field by field from the parsed metadata; not the index row"
    ),
    ("pyrite/services/qa_service.py", "get_coverage"): (
        "counts only; returns a coverage summary, not rows"
    ),
    ("pyrite/services/qa_service.py", "_check_invalid_dates"): (
        "reads the stored date text to judge it; a cast would change the value "
        "it checks. Returns findings"
    ),
    ("pyrite/services/qa_service.py", "_check_task_references"): (
        "reads stored status and metadata to check task references; returns findings"
    ),
    ("pyrite/services/qa_service.py", "_check_schema_all"): (
        "checks the stored row's fields against the schema; returns findings, and "
        "a cast row would hide the stored values it checks"
    ),
    ("pyrite/services/qa_service.py", "_check_named_rubric_all"): (
        "runs the named rubrics over the rows as stored; returns findings"
    ),
    ("pyrite/services/qa_service.py", "_evaluate_llm_rubric"): (
        "evaluates one row as stored and returns the evaluation, not the row"
    ),
    ("pyrite/services/qa_service.py", "_check_llm_rubric_all"): (
        "runs the LLM rubrics over the rows as stored; returns findings"
    ),
    ("pyrite/services/qa_service.py", "_check_rubric_type_metadata"): (
        "checks the stored metadata bag itself, through json_extract; returns findings"
    ),
    ("pyrite/services/task_service.py", "get_task"): (
        "the task surface's single read, on list_tasks' SQL path: its callers "
        "project the row themselves (metadata by parse_metadata, priority by "
        "the task model's coercion); the task tools are own-dict readers here"
    ),
    ("pyrite/services/task_service.py", "list_tasks"): (
        "builds the task dicts field by field (metadata parsed, priority coerced "
        "by the task model, derived completion attached); not the index row"
    ),
    ("pyrite/services/task_service.py", "derived_completion"): (
        "feeds the KB's task rows to derive_completion and returns its per-task statuses, not rows"
    ),
    # The query moved out of _classify_for_dispatch, which reads its result (#1688).
    ("pyrite/services/task_service.py", "_index_extras"): (
        "reads status, created_at, file_path and dependencies for tasks list_tasks "
        "already shaped, keyed by (kb, id) for the dispatch classifier; not rows"
    ),
    ("pyrite/services/task_service.py", "start_task"): (
        "a write: reads the assignee column to start a task; returns the start outcome, not a row"
    ),
    ("pyrite/services/task_service.py", "get_subtree"): (
        "returns the task tree's node dicts: its query extracts parent and "
        "assignee from the bag in SQL, so there is no index row to shape"
    ),
    ("pyrite/services/task_service.py", "_children"): (
        "get_subtree's query, nested in it: parent and assignee are extracted "
        "from the bag by the SQL itself; the rows are tree nodes"
    ),
    ("pyrite/services/wikilink_service.py", "list_entry_titles"): (
        "a title projection for wikilink autocomplete: aliases is the SQL's own "
        "COALESCE of the column and the bag, read as names; not an entry row"
    ),
}


_SHAPERS = {"shape_entry_row", "shape_entry_rows"}
_SHAPER_HOME = "pyrite/storage/backends/base_backend.py"


def _shapers_in_scope(rel: str, tree: ast.Module) -> dict[str, str]:
    """The shaper names that mean `base_backend`'s functions in this module,
    local name to canonical name: defined there, or imported from it; a
    module that defines its own function by that name (a decoy) has none."""
    defined = {
        n.name: n.name
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name in _SHAPERS
    }
    if rel == _SHAPER_HOME:
        return defined
    imported = {
        (alias.asname or alias.name): alias.name
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and (n.module or "").endswith("base_backend")
        for alias in n.names
        if alias.name in _SHAPERS
    }
    return {local: canon for local, canon in imported.items() if local not in defined}


def _functions_with_entry_sql_in(
    rel: str, tree: ast.Module
) -> Iterator[tuple[str, ast.AST, dict[str, str]]]:
    shapers = _shapers_in_scope(rel, tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for c in ast.walk(node):
            if not (isinstance(c, ast.Constant) and isinstance(c.value, str)):
                continue
            if any(
                _SHAPED_SELECTION.search(m.group("sel")) and not _AGGREGATE.match(m.group("sel"))
                for m in _ENTRY_SELECT.finditer(c.value)
            ):
                yield node.name, node, shapers
                break


def _functions_with_entry_sql(
    root: str = "pyrite/storage",
) -> Iterator[tuple[str, str, ast.AST, dict[str, str]]]:
    for path in sorted((REPO / root).rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        tree = ast.parse(path.read_text())
        for name, node, shapers in _functions_with_entry_sql_in(rel, tree):
            yield rel, name, node, shapers


def _root_name(node: ast.AST) -> str | None:
    """The local a subscript or attribute chain bottoms out in, if any."""
    while isinstance(node, ast.Subscript | ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _call_shaper(call: ast.AST, shapers: dict[str, str]) -> str | None:
    """The canonical shaper a call invokes by bare name, else None."""
    if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
        return shapers.get(call.func.id)
    return None


def _expr_shaper_calls(expr: ast.AST, shapers: dict[str, str]) -> set[str]:
    return {kind for c in ast.walk(expr) if (kind := _call_shaper(c, shapers)) is not None}


def _expr_names(expr: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)}


def _shaped_names(node: ast.AST, shapers: dict[str, str]) -> set[str]:
    """The locals that hold shaped rows somewhere in a function: assigned a
    shaper call's result (or another shaped local), appended or extended
    with one, or shaped in place. `shape_entry_row` mutates its argument
    and returns it, so its argument's local is shaped from the call on, and
    a loop variable it shapes in place shapes what it iterates over.
    `shape_entry_rows` builds a new list, so a bare call to it shapes
    nothing: its result has to flow somewhere."""
    shaped: set[str] = set()

    def flows(expr: ast.AST) -> bool:
        return bool(_expr_shaper_calls(expr, shapers) or (_expr_names(expr) & shaped))

    changed = True
    while changed:
        changed = False

        def mark(name: str | None) -> None:
            nonlocal changed
            if name is not None and name not in shaped:
                shaped.add(name)
                changed = True

        for n in ast.walk(node):
            if isinstance(n, ast.Assign):
                if flows(n.value):
                    for target in n.targets:
                        mark(_root_name(target))
            elif isinstance(n, ast.AnnAssign) and n.value is not None:
                if flows(n.value):
                    mark(_root_name(n.target))
            elif isinstance(n, ast.AugAssign):
                if flows(n.value):
                    mark(_root_name(n.target))
            elif isinstance(n, ast.Call):
                if _call_shaper(n, shapers) == "shape_entry_row" and n.args:
                    mark(_root_name(n.args[0]))
                func = n.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in ("append", "extend", "add", "update", "insert")
                    and any(flows(arg) for arg in n.args)
                ):
                    mark(_root_name(func.value))
            elif isinstance(n, ast.For):
                targets = {t.id for t in ast.walk(n.target) if isinstance(t, ast.Name)}
                if targets & shaped:
                    mark(_root_name(n.iter))
    return shaped


def _returns_through_the_shaper(node: ast.AST, shapers: dict[str, str]) -> bool:
    """The shaped value is what the function returns: some return (or
    yield) holds a shaper call or a local that holds shaped rows. A call
    whose result is dropped, or a shaped local that is not what is
    returned, does not count (#1698)."""
    if not any(
        _call_shaper(c, shapers) is not None for c in ast.walk(node) if isinstance(c, ast.Call)
    ):
        return False
    shaped = _shaped_names(node, shapers)
    return any(
        n.value is not None
        and (_expr_shaper_calls(n.value, shapers) or (_expr_names(n.value) & shaped))
        for n in ast.walk(node)
        if isinstance(n, ast.Return | ast.Yield | ast.YieldFrom)
    )


def _shaper_problem(node: ast.AST, shapers: dict[str, str]) -> str | None:
    """Why a function with entry SQL fails the row-shaper rule, or None."""
    bare = {
        c.func.id
        for c in ast.walk(node)
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
    }
    if not bare & shapers.keys():
        return "does not call the shaper"
    if not _returns_through_the_shaper(node, shapers):
        return "calls the shaper but does not return its result"
    return None


def test_every_storage_reader_of_entry_rows_returns_through_the_shaper():
    """Any function in `pyrite/storage` whose SQL selects `*` or a shaped
    column from `entry` calls `shape_entry_row(s)` (a call in its AST, not the
    name in its text), and that name is `base_backend`'s function (imported
    from it, not a module's own decoy), and the shaped value is what the
    function returns: a call whose result is dropped, or a shaped local the
    function does not return, fails (#1698). Or the function is allowlisted
    with a reason."""
    offenders = []
    found = set()
    for rel, name, node, shapers in _functions_with_entry_sql():
        found.add((rel, name))
        if (rel, name) in STRUCTURAL_ALLOWLIST:
            continue
        problem = _shaper_problem(node, shapers)
        if problem is not None:
            offenders.append(f"{rel}::{name} {problem}")
    assert offenders == [], "entry rows built without shape_entry_row(s)"
    assert set(STRUCTURAL_ALLOWLIST) <= found, "stale allowlist entries"
    # The scan sees the readers it must: a pattern that matched nothing would
    # pass every function.
    assert {
        ("pyrite/storage/queries.py", "find_by_status"),
        ("pyrite/storage/backends/sqlite_backend.py", "search"),
        ("pyrite/storage/backends/sqlite_backend.py", "search_semantic"),
        ("pyrite/storage/backends/postgres_backend.py", "search"),
    } <= found


#: A planted module for the decoy test below: readers that call the shaper
#: and return something else, beside readers that return what they shaped.
_DECOY_SOURCE = """
from pyrite.storage.backends.base_backend import shape_entry_row, shape_entry_rows


def returns_the_shaped_rows(session):
    rows = session.execute("SELECT * FROM entry WHERE kb_name = :kb_name")
    return shape_entry_rows(rows, session)


def appends_the_shaped_row(session, declared):
    out = []
    for row in session.execute("SELECT * FROM entry WHERE kb_name = :kb_name"):
        out.append(shape_entry_row(row, declared))
    return out


def drops_the_shaped_rows(session):
    rows = session.execute("SELECT * FROM entry WHERE kb_name = :kb_name")
    shape_entry_rows(rows, session)
    return rows


def shapes_a_copy_and_returns_the_raw_row(session, declared):
    row = session.execute("SELECT * FROM entry WHERE kb_name = :kb_name")[0]
    shaped = shape_entry_row(dict(row), declared)
    return row


def never_calls_the_shaper(session):
    return session.execute("SELECT * FROM entry WHERE kb_name = :kb_name")
"""


def test_the_shaper_guard_fails_a_reader_that_returns_something_else():
    """The planted decoys (#1698): the check the storage scan runs fails a
    reader that calls the shaper and returns the unshaped rows, whether the
    shaped result is dropped outright or a shaped copy is set aside, and
    passes the readers that return what they shaped."""
    tree = ast.parse(_DECOY_SOURCE)
    problems = {
        name: _shaper_problem(node, shapers)
        for name, node, shapers in _functions_with_entry_sql_in("pyrite/storage/decoy.py", tree)
    }
    assert problems == {
        "returns_the_shaped_rows": None,
        "appends_the_shaped_row": None,
        "drops_the_shaped_rows": "calls the shaper but does not return its result",
        "shapes_a_copy_and_returns_the_raw_row": (
            "calls the shaper but does not return its result"
        ),
        "never_calls_the_shaper": "does not call the shaper",
    }


def test_every_services_reader_of_entry_rows_is_listed_with_a_reason():
    """The services' own entry SQL (#1698): a function in `pyrite/services`
    whose SQL selects `*` or a shaped column from `entry` either returns
    through the shaper, like a storage reader, or is listed in
    SERVICES_ENTRY_SQL with a reason. A new one fails here until it is one
    or the other, so the list cannot grow silently; a listed function that
    starts returning through the shaper, or is no longer found, fails too,
    so the list cannot go stale."""
    offenders = []
    found = set()
    for rel, name, node, shapers in _functions_with_entry_sql("pyrite/services"):
        found.add((rel, name))
        problem = _shaper_problem(node, shapers)
        if problem is None:
            assert (rel, name) not in SERVICES_ENTRY_SQL, (
                f"{rel}::{name} returns through the shaper; remove its SERVICES_ENTRY_SQL entry"
            )
            continue
        if (rel, name) not in SERVICES_ENTRY_SQL:
            offenders.append(f"{rel}::{name} {problem}")
    assert offenders == [], "services entry SQL neither shaped nor listed with a reason"
    assert set(SERVICES_ENTRY_SQL) <= found, "stale SERVICES_ENTRY_SQL entries"
    # The scan sees the readers it must: a pattern that matched nothing would
    # pass every function.
    assert {
        ("pyrite/services/task_service.py", "get_task"),
        ("pyrite/services/task_service.py", "list_tasks"),
        ("pyrite/services/qa_service.py", "validate_entry"),
    } <= found


@pytest.mark.control(
    reason="raw rows never had lifted keys; pinned because lifting them in the shaper broke 66 search and reader cells during this change"
)
def test_a_raw_readers_row_gains_no_key_its_sql_did_not_select(world):
    """The shaper reads the keys a row has and adds none (#1503): a backlog
    item's `kind` lives in the bag (it has no column), so a keyword search
    hit and a find row, which select columns, carry no `kind` key; the ORM
    row, whose projection has always lifted declared fields, does."""
    db = world.db
    search = [r for r in db.backend.search("zebra", kb_name=SW) if r["id"] == "b-one"]
    found = [r for r in db.find_by_status("open", kb_name=SW) if r["id"] == "b-one"]
    assert search and found
    assert "kind" not in search[0], sorted(search[0])
    assert "kind" not in found[0], sorted(found[0])
    assert db.backend.get_entry("b-one", SW)["kind"] == "bug"


def test_qa_validate_reports_text_in_a_field_declared_a_number(rt_world):
    """The decision on #1628: a quoted `"7"` reads as 7 and a write-back may
    store 7, so `qa validate` names every text value in a declared number
    field (a kb.yaml number, a task's priority), and none that is a number."""
    w, emp = rt_world
    (emp / "chores/c-quoted.md").write_text(_chore('"7"').replace("c-spelt", "c-quoted"))
    (emp / "chores/c-zeros.md").write_text(_chore('"007"').replace("c-spelt", "c-zeros"))
    (emp / "tasks/t-quoted.md").write_text(
        '---\nid: t-quoted\ntype: task\ntitle: Quoted task\nstatus: open\npriority: "7"\n---\nq\n'
    )
    w.index(KB)
    result = _cli_json(w, "qa", "validate", KB)
    found = {
        (i["entry_id"], i["field"]) for i in result["issues"] if i.get("rule") == "number_as_text"
    }
    assert found == {
        ("c-quoted", "priority"),
        ("c-zeros", "priority"),
        ("t-quoted", "priority"),
    }, result["issues"]


@pytest.mark.parametrize("method", ["get_entry", "list_entries", "search_by_date_range"])
def test_typed_values_the_indexer_binds_read_the_same_on_every_backend(seeded_backend, method):
    """Finding 3 of the cold read: the indexer binds a model's int, float and
    bool as they are (`crud.bindable`), and each backend spells them in its
    TEXT column its own way (SQLite `1` for true, Postgres `true`). Whatever
    the spelling, a declared number reads as that number and a declared
    checkbox as that bool, on SQLite and on Postgres.

    A whole-valued float (`7.0`) is the one spelling the backends cannot be
    made to agree on (SQLite keeps `7.0`, Postgres prints `7`); it reads as
    a number on both, not pinned here."""
    from pyrite.storage.crud import bindable

    common = {
        "kb_name": KB,
        "entry_type": "flag",
        "summary": "",
        "date": "2020-06-01",
        "tags": [],
        "sources": [],
        "links": [],
        "metadata": {},
    }
    seeded_backend.upsert_entry(
        bindable(
            {
                **common,
                "id": "f-int",
                "title": "F int",
                "body": "zebra",
                "priority": 7,
                "status": True,
            }
        )
    )
    seeded_backend.upsert_entry(
        bindable(
            {
                **common,
                "id": "f-dec",
                "title": "F dec",
                "body": "zebra",
                "priority": 2.5,
                "status": False,
            }
        )
    )
    if method == "get_entry":
        rows = [seeded_backend.get_entry("f-int", KB), seeded_backend.get_entry("f-dec", KB)]
    elif method == "list_entries":
        rows = seeded_backend.list_entries(kb_name=KB, entry_type="flag")
    else:
        rows = seeded_backend.search_by_date_range("2020-01-01", "2020-12-31", kb_name=KB)
    by_id = {r["id"]: r for r in rows if r["id"].startswith("f-")}
    assert by_id["f-int"]["priority"] == 7 and type(by_id["f-int"]["priority"]) is int
    assert by_id["f-dec"]["priority"] == 2.5 and type(by_id["f-dec"]["priority"]) is float
    assert by_id["f-int"]["status"] is True
    assert by_id["f-dec"]["status"] is False


@pytest.mark.parametrize("entry_id", ["c-sweep", "t-quoted"])
@pytest.mark.control(
    reason="PUT carries no column field and the single read's metadata was already an "
    "object; pinned so the fourth write-back surface stays byte-identical"
)
def test_a_rest_get_put_back_whole_leaves_the_file_byte_identical(rt_world, entry_id):
    """REST PUT is the fourth write-back surface. It takes `title`, `body`,
    `importance`, `tags` and `metadata` (no column field), so the read's
    `metadata` object and `importance` integer are what it sends back; the
    file must be unchanged, a nested bag and a quoted task priority included."""
    w, emp = rt_world
    (emp / "tasks/t-quoted.md").write_text(
        '---\nid: t-quoted\ntype: task\ntitle: Quoted task\nstatus: open\npriority: "7"\n'
        "importance: 4\ntags:\n- errand\nroom:\n  floor: 2\n---\nq\n"
    )
    w.index(KB)
    path = emp / ("chores/c-sweep.md" if entry_id == "c-sweep" else "tasks/t-quoted.md")
    before = path.read_bytes()
    read = _rest(w, "get", f"/api/entries/{entry_id}", params={"kb": KB})
    assert isinstance(read["metadata"], dict) and read["metadata"].get("room") == {"floor": 2}
    body = {k: read[k] for k in ("title", "body", "importance", "tags", "metadata")}
    _rest(w, "put", f"/api/entries/{entry_id}", json={"kb": KB, **body})
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("entry_type", "spelling", "reads"),
    [
        # A task's priority column holds the model's integer
        # (`coerce_task_priority`), so the reader returns a number for
        # spellings the strict rule alone would leave as text.
        ("task", '"007"', 7),
        ("task", '"+7"', 7),
        ("task", '"1e1"', 10),
        ("task", '"7"', 7),
        ("chore", '"007"', "007"),
        ("chore", '"7"', 7),
    ],
)
def test_qa_says_what_the_reader_returns_for_text_in_a_declared_number(
    rt_world, entry_type, spelling, reads
):
    """Round 2 of the cold read: `qa validate`'s message is what Pyrite reads
    for that type and field, taken from the reader (a single read's
    `derived` since #2402; its field is the file's own text, #2376), not a
    parallel description of the rule."""
    w, emp = rt_world
    folder = "tasks" if entry_type == "task" else "chores"
    (emp / f"{folder}/q-one.md").write_text(
        f"---\nid: q-one\ntype: {entry_type}\ntitle: Q\nstatus: open\npriority: {spelling}\n---\nq\n"
    )
    w.index(KB)
    entry = _mcp(w, "kb_get", {"kb_name": KB, "entry_id": "q-one"})["entry"]
    read = entry["derived"].get("priority", entry["priority"])
    assert read == reads, (entry_type, spelling, read)
    assert entry["priority"] == yaml.safe_load(f"v: {spelling}")["v"], entry
    issues = [
        i
        for i in _cli_json(w, "qa", "validate", KB)["issues"]
        if i.get("rule") == "number_as_text" and i["entry_id"] == "q-one"
    ]
    assert len(issues) == 1, issues
    message = issues[0]["message"]
    if isinstance(reads, str):
        assert "reads it as that text" in message, message
    else:
        assert f"reads it as the number {reads} (" in message, message
        assert "under `derived`" in message, message


#: The write-back cases docs/json-contracts.md stated beside the quoted "7"
#: until #2376 (delta cold read, round 2): (type, field, file spelling, what
#: the field's line holds after a read written back). A single read now
#: returns the file's own value, so each writes back as the file had it; the
#: type's reading (a task's integer, a checkbox's bool) is under `derived`.
STATED_WRITE_BACKS = [
    # A task's priority reads as the model's integer in lists and `derived`.
    ("task", "priority", "high", "priority: high"),
    ("task", "priority", "P1", "priority: P1"),
    ("task", "priority", '"007"', 'priority: "007"'),
    # A declared checkbox reads its quoted text as a bool in lists and `derived`.
    ("flag", "status", '"true"', 'status: "true"'),
    ("flag", "status", '"false"', 'status: "false"'),
    ("flag", "status", '"1"', 'status: "1"'),
    ("flag", "status", '"0"', 'status: "0"'),
]


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(("entry_type", "field", "spelling", "after"), STATED_WRITE_BACKS)
def test_each_stated_write_back_exception_is_what_the_file_holds(
    rt_world, surface, entry_type, field, spelling, after
):
    w, emp = rt_world
    folder = {"task": "tasks", "chore": "chores", "flag": "flags"}[entry_type]
    path = emp / f"{folder}/s-one.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nid: s-one\ntype: {entry_type}\ntitle: S\n{field}: {spelling}\n---\nq\n")
    w.index(KB)
    if surface == "mcp":
        value = _mcp(w, "kb_get", {"kb_name": KB, "entry_id": "s-one"})["entry"][field]
        _mcp(w, "kb_update", {"kb_name": KB, "entry_id": "s-one", field: value})
    elif surface == "cli":
        value = _cli_json(w, "get", "s-one", "-k", KB)[field]
        result = w.cli("update", "s-one", "-k", KB, "-f", f"{field}={json.dumps(value)}")
        assert result.exit_code == 0, result.output
    else:
        value = _rest(w, "get", "/api/entries/s-one", params={"kb": KB})[field]
        _rest(w, "patch", "/api/entries/s-one", json={"kb": KB, "field": field, "value": value})
    lines = [line for line in path.read_text().splitlines() if line.startswith(f"{field}:")]
    assert lines == [after], (surface, spelling, value, lines)


def test_rest_carries_a_cast_value_in_its_typed_fields(rt_world):
    """REST's response models type `status` and `date` (`EntryResponse`,
    `SearchResult`): a field a kb.yaml declares a checkbox or a number reaches
    them cast, and the route answers with the declared type instead of failing
    its own validation (found by the round-2 write-back cells)."""
    w, emp = rt_world
    (emp / "flags/r-flag.md").parent.mkdir(parents=True, exist_ok=True)
    (emp / "flags/r-flag.md").write_text(
        "---\nid: r-flag\ntype: flag\ntitle: R zebra flag\nstatus: true\n---\nzebra\n"
    )
    (emp / "dated/r-year.md").parent.mkdir(parents=True, exist_ok=True)
    (emp / "dated/r-year.md").write_text(
        "---\nid: r-year\ntype: dated\ntitle: R zebra year\ndate: 2020\n---\nzebra\n"
    )
    w.index(KB)
    assert _rest(w, "get", "/api/entries/r-flag", params={"kb": KB})["status"] is True
    listed = {r["id"]: r for r in _rest(w, "get", "/api/entries", params={"kb": KB})["entries"]}
    assert listed["r-flag"]["status"] is True
    assert listed["r-year"]["date"] == 2020
    hits = {
        r["id"]: r
        for r in _rest(w, "get", "/api/search", params={"q": "zebra", "kb": KB})["results"]
    }
    assert hits["r-year"]["date"] == 2020


@pytest.mark.parametrize(
    ("spelling", "rule"),
    [
        pytest.param(
            spelling,
            "task_priority",
            marks=[
                pytest.mark.control(
                    reason="the task-priority check reported a word before; pinned so the "
                    "docs' sentence that qa reports it stays true"
                )
            ],
        )
        for spelling in ("high", "P1")
    ]
    + [('"007"', "number_as_text")],
)
def test_qa_reports_a_task_priority_written_back_as_the_models_integer(rt_world, spelling, rule):
    """docs/json-contracts.md says a task priority spelled otherwise than as a
    whole number is written back as the model's integer, and that `qa
    validate` reports the file's value: this is the second half."""
    w, emp = rt_world
    (emp / "tasks/q-task.md").write_text(
        f"---\nid: q-task\ntype: task\ntitle: Q\nstatus: open\npriority: {spelling}\n---\nq\n"
    )
    w.index(KB)
    # An error-severity finding (`task_priority`) makes `qa validate` exit 1.
    result = w.cli("qa", "validate", KB, "--format", "json")
    rules = {
        i["rule"]
        for i in json.loads(result.output)["issues"]
        if i["entry_id"] == "q-task" and i.get("field") == "priority"
    }
    assert rule in rules, (spelling, rules)


# ---------------------------------------------------------------------------
# Author-spelled decimals/exponents and 7.0 parity (#1697, option (a))
# ---------------------------------------------------------------------------

AUTHOR_SPELLED_FLOATS = ("0.00001", "1e-05", "1.5e10", "7.50", "-0.00001")


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("spelling", AUTHOR_SPELLED_FLOATS)
def test_author_spelled_floats_match_across_readers_and_write_back_unchanged(
    rt_world, surface, spelling
):
    """#1697 (maintainer decision (a)): for author-spelled decimals and
    exponents whose text Python's ``repr`` does not reproduce, every reader
    (``kb_get``, ``kb_list_entries``, search, REST list, CLI list) returns the
    exact author-written string, and writing that value back leaves the file's
    bytes unchanged."""
    w, emp = rt_world
    chore_path = emp / "chores/c-exp.md"
    chore_path.write_text(
        f"---\nid: c-exp\ntype: chore\ntitle: Exp {spelling}\nstatus: open\n"
        f"priority: {spelling}\n---\nzebra exp\n"
    )
    dated_path = emp / "dated/d-exp.md"
    dated_path.parent.mkdir(parents=True, exist_ok=True)
    dated_path.write_text(
        f"---\nid: d-exp\ntype: dated\ntitle: Dated {spelling}\ndate: {spelling}\n---\nzebra exp\n"
    )
    w.index(KB)
    before = chore_path.read_bytes()

    readers = {
        "kb_get": _mcp(w, "kb_get", {"kb_name": KB, "entry_id": "c-exp"})["entry"]["priority"],
        "kb_list_entries": {
            r["id"]: r["priority"] for r in _mcp(w, "kb_list_entries", {"kb_name": KB})["entries"]
        }["c-exp"],
        "backend_search_date": {
            r["id"]: r["date"] for r in w.db.backend.search("zebra", kb_name=KB)
        }["d-exp"],
        "kb_search_date": {
            r["id"]: r["date"]
            for r in _mcp(w, "kb_search", {"kb_name": KB, "query": "zebra", "fields": ["date"]})[
                "results"
            ]
        }["d-exp"],
        "rest_list": {
            r["id"]: r["priority"]
            for r in _rest(w, "get", "/api/entries", params={"kb": KB})["entries"]
        }["c-exp"],
        "cli_list": {
            r["id"]: r["priority"] for r in _cli_json(w, "list-entries", "-k", KB)["entries"]
        }["c-exp"],
    }
    for reader, got in readers.items():
        assert got == spelling and isinstance(got, str), (reader, spelling, got)

    # Write back the value read from a list row on this surface.
    _write_priority(w, surface, "c-exp", readers["kb_list_entries"])
    assert chore_path.read_bytes() == before, (surface, spelling, chore_path.read_text())


def test_bindable_binds_floats_as_text_so_every_backend_keeps_spelling():
    """Binding a float (including ``7.0`` and ruamel ``ScalarFloat``s) in
    indexed TEXT columns as text prevents Postgres from printing ``7.0`` as
    ``"7"`` and SQLite from formatting ``0.00001`` as ``"1.0e-05"`` while
    leaving non-TEXT numeric values untouched (#1697)."""
    from pyrite.storage.crud import bindable
    from pyrite.utils.yaml import load_yaml

    loaded = load_yaml("priority: 0.00001\ndate: 1e-05\nstatus: 1.5e10\nlocation: 7.0\n")
    bound = bindable({"due_date": 7.0, "score": 2.5, **loaded})
    assert bound["due_date"] == "7.0" and isinstance(bound["due_date"], str)
    assert bound["priority"] == "0.00001" and isinstance(bound["priority"], str)
    assert bound["date"] == "1e-05" and isinstance(bound["date"], str)
    assert bound["status"] == "1.5e10" and isinstance(bound["status"], str)
    assert bound["location"] == "7.0" and isinstance(bound["location"], str)
    assert bound["score"] == 2.5 and type(bound["score"]) is float


def test_loader_text_replaces_a_spelling_the_yaml_parser_does_not_round_trip():
    """docs/json-contracts.md: indexed float text is the current YAML loader's
    round-trip, not every source spelling. ``1_000.5`` loads as a finite
    ``ScalarFloat`` and comes back ``01000.5``, including through the declared
    number read. Pinned so the contract cannot claim the file's spelling
    always survives."""
    from pyrite.storage.backends.base_backend import read_declared_number
    from pyrite.storage.crud import float_text
    from pyrite.utils.yaml import load_yaml

    loaded = load_yaml("priority: 1_000.5\n")
    rendered = float_text(loaded["priority"])
    assert rendered == "01000.5"
    assert rendered != "1_000.5"
    assert read_declared_number(rendered) == "01000.5"


@pytest.mark.control(
    reason="plain integers and repr-round-tripping floats already read as numbers on dev; "
    "pinned so author-spelling preservation never turns normal numbers into strings"
)
@pytest.mark.parametrize(("spelling", "expected"), [("7", 7), ("2.5", 2.5), ("7.0", 7.0)])
def test_normal_number_controls_stay_numeric_and_write_back_unchanged(rt_world, spelling, expected):
    w, emp = rt_world
    path = emp / "chores/c-ctrl.md"
    path.write_text(
        f"---\nid: c-ctrl\ntype: chore\ntitle: Ctrl {spelling}\nstatus: open\n"
        f"priority: {spelling}\n---\nzebra ctrl\n"
    )
    w.index(KB)
    before = path.read_bytes()

    got_get = _mcp(w, "kb_get", {"kb_name": KB, "entry_id": "c-ctrl"})["entry"]["priority"]
    got_list = {
        r["id"]: r["priority"] for r in _mcp(w, "kb_list_entries", {"kb_name": KB})["entries"]
    }["c-ctrl"]
    got_rest = {
        r["id"]: r["priority"]
        for r in _rest(w, "get", "/api/entries", params={"kb": KB})["entries"]
    }["c-ctrl"]
    got_cli = {r["id"]: r["priority"] for r in _cli_json(w, "list-entries", "-k", KB)["entries"]}[
        "c-ctrl"
    ]
    for got in (got_get, got_list, got_rest, got_cli):
        assert got == expected and type(got) is type(expected), (spelling, got)

    _write_priority(w, "mcp", "c-ctrl", got_list)
    assert path.read_bytes() == before


@pytest.mark.pg
def test_postgres_reads_and_writes_back_whole_valued_float_7_0(tmp_path):
    """#1697: Postgres stores ``7.0`` as ``"7.0"`` in the indexed TEXT column,
    so every backend reader returns ``7.0`` (float) and a write-back leaves the
    file byte-identical. Skipped when ``PYRITE_TEST_PG_URL`` is not configured."""
    from tests.backends.conftest import _require_pg, _setup_pg_backend, _teardown_postgres

    _require_pg()
    from pyrite.storage.crud import bindable
    from pyrite.storage.file_operations import FrontmatterSpan, Set, apply
    from pyrite.utils.frontmatter import Frontmatter, split_frontmatter
    from pyrite.utils.yaml import load_yaml

    kb_path = tmp_path / KB
    (kb_path / "chores").mkdir(parents=True)
    (kb_path / "kb.yaml").write_text(KB_YAML)
    path = kb_path / "chores/c-seven.md"
    content = (
        "---\nid: c-seven\ntype: chore\ntitle: Seven\nstatus: open\npriority: 7.0\n---\nzebra\n"
    )
    path.write_text(content)
    before = path.read_bytes()
    fm = load_yaml(content.split("---\n")[1])
    be, engine, session = _setup_pg_backend((KB, "generic", str(kb_path), ""))
    try:
        be.upsert_entry(
            bindable(
                {
                    "id": "c-seven",
                    "kb_name": KB,
                    "entry_type": "chore",
                    "title": "Seven",
                    "body": "zebra",
                    "summary": "",
                    "date": "2020-06-01",
                    "priority": fm["priority"],
                    "tags": [],
                    "sources": [],
                    "links": [],
                    "metadata": {},
                }
            )
        )
        for reader, row in (
            ("get_entry", be.get_entry("c-seven", KB)),
            ("list_entries", be.list_entries(kb_name=KB, entry_type="chore")[0]),
            ("search", be.search("zebra", kb_name=KB)[0]),
        ):
            assert row is not None
            if reader == "search" and "priority" not in row:
                # Postgres `search` selects a narrower column list than
                # `get_entry`/`list_entries` and carries no `priority`, the
                # same convention `_rows_check` follows. The two readers that
                # do carry it are still required to (the next assert).
                continue
            assert "priority" in row, (reader, sorted(row))
            got = row["priority"]
            assert got == 7.0 and type(got) is float, (reader, got)
            split = split_frontmatter(path.read_text())
            assert isinstance(split, Frontmatter)
            span = FrontmatterSpan(split.yaml_start, split.close_start, split.close_end)
            new_text, _ = apply(path.read_text(), [Set(("priority",), got)], span)
            assert new_text.encode("utf-8") == before
    finally:
        _teardown_postgres(engine, session)


@pytest.mark.pg
@pytest.mark.parametrize("spelling", ["7.50", "0.00001", "1e-05"])
@pytest.mark.parametrize("surface", SURFACES)
def test_postgres_keeps_author_spelled_float_text_and_writes_back_unchanged(
    rt_world, surface, spelling
):
    """#1697 (decision (a)): a float whose spelling ``repr`` does not
    reproduce is bound as the author's text, so Postgres reads it back as that
    exact string (a raw float binding stores ``7.50`` as ``7.5``, ``1e-05`` as
    ``0.00001``), and sending the value read back through the service leaves
    the file byte-identical. Unlike the ``7.0`` case, this fails when
    ``bindable`` binds the raw float."""
    from tests.backends.conftest import _require_pg, _setup_pg_backend, _teardown_postgres

    _require_pg()
    from pyrite.storage.crud import bindable
    from pyrite.utils.yaml import load_yaml

    w, emp = rt_world
    path = emp / "chores/c-spelled.md"
    content = (
        "---\nid: c-spelled\ntype: chore\ntitle: Spelled\nstatus: open\n"
        f"priority: {spelling}\n---\nzebra\n"
    )
    path.write_text(content)
    w.index(KB)
    before = path.read_bytes()
    fm = load_yaml(content.split("---\n")[1])
    be, engine, session = _setup_pg_backend((KB, "generic", str(emp), ""))
    try:
        be.upsert_entry(
            bindable(
                {
                    "id": "c-spelled",
                    "kb_name": KB,
                    "entry_type": "chore",
                    "title": "Spelled",
                    "body": "zebra",
                    "summary": "",
                    "date": "2020-06-01",
                    "priority": fm["priority"],
                    "tags": [],
                    "sources": [],
                    "links": [],
                    "metadata": {},
                }
            )
        )
        rows = {
            "get_entry": be.get_entry("c-spelled", KB),
            "list_entries": next(
                r for r in be.list_entries(kb_name=KB, entry_type="chore") if r["id"] == "c-spelled"
            ),
        }
        for reader, row in rows.items():
            assert row is not None
            got = row["priority"]
            assert got == spelling and type(got) is str, (reader, spelling, got)
        _write_priority(w, surface, "c-spelled", rows["list_entries"]["priority"])
        assert path.read_bytes() == before, (surface, spelling, path.read_text())
    finally:
        _teardown_postgres(engine, session)
