"""A single-entry read names what Pyrite derived (#2402 slice 1, #2379's 0.27.1 half).

Every surface that returns one entry (MCP ``kb_get`` and the entry resource,
``pyrite get``, ``pyrite-read get``, REST ``GET /api/entries/{id}``) returns a
flat ``derived`` map beside the fields: Pyrite's reading of each key the file
lacks, and of each key the file spells differently (the maintainer's decision
1a on #2379). In 0.27.1 no field leaves the read (decision 2a: announced now,
changed in 0.27.2), and a timestamp the file lacks has no reading in
``derived``: the index time is never presented as the entry's time (decision
3). A key Pyrite reads no value for (``null``, ``""``, ``[]``, ``{}``) is not
a reading.

Expected values are written by hand from each type's documented defaults,
never computed by the module under test. The files are written to disk in a
real KB and read through each surface's own entry point; nothing in
``pyrite.services`` or ``pyrite.storage`` is mocked.
"""

from __future__ import annotations

import ast
import contextlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from pyrite.config import KBConfig

REPO = Path(__file__).resolve().parents[1]

KB_YAML = """name: k
kb_type: generic
types:
  note:
    fields:
      priority:
        type: number
      topics:
        type: list
  recipe:
    fields:
      servings:
        type: number
  chore:
    fields:
      priority:
        type: number
  flag:
    fields:
      status:
        type: checkbox
"""


@dataclass(frozen=True)
class Shape:
    """One hand-written file and what a read of it must say."""

    text: str
    kb: str = "k"
    #: The whole ``derived`` map, exactly.
    derived: dict[str, Any] = field(default_factory=dict)
    #: Fields that must read so (slice 1 removes and changes none, #2376 aside).
    fields: dict[str, Any] = field(default_factory=dict)
    #: One key to project with ``fields=``, and what ``derived`` is then.
    project: str = "importance"


def _note(*lines: str, entry_type: str = "note", eid: str = "x") -> str:
    return "\n".join(["---", f"id: {eid}", "title: X", f"type: {entry_type}", *lines, "---", ""])


_BASE = {"importance": 5, "lifecycle": "active"}

SHAPES: dict[str, Shape] = {
    # 1. Keys the file lacks that the type defaults.
    "absent-note": Shape(_note(), derived=_BASE, fields=_BASE),
    "absent-task": Shape(
        _note(entry_type="task"),
        derived={**_BASE, "status": "open", "priority": 5},
        fields={"status": "open", "priority": 5},
        project="priority",
    ),
    "absent-person": Shape(
        _note(entry_type="person"),
        derived={**_BASE, "research_status": "stub"},
        fields={"research_status": "stub"},
        project="research_status",
    ),
    "absent-qa": Shape(
        _note(entry_type="qa_assessment"),
        derived={
            **_BASE,
            "tier": 1,
            "qa_status": "pass",
            "issues_found": 0,
            "issues_resolved": 0,
        },
        fields={"tier": 1},
        project="tier",
    ),
    "absent-investigation-event": Shape(
        _note("date: 2026-01-01", entry_type="investigation_event"),
        derived={**_BASE, "status": "confirmed", "verification_status": "unverified"},
        fields={"verification_status": "unverified"},
        project="verification_status",
    ),
    # 5. A plugin type (software-kb): its own defaults.
    "absent-backlog-item": Shape(
        _note(entry_type="backlog_item"),
        kb="sw",
        derived={**_BASE, "status": "proposed", "priority": "medium", "rank": 0},
        fields={"status": "proposed", "priority": "medium", "rank": 0},
        project="rank",
    ),
    # 2. A timestamp the file lacks, and one the loader cannot parse: no
    # reading in `derived` (decision 3); the field is still there in 0.27.1.
    "absent-timestamps": Shape(_note(), derived=_BASE, project="created_at"),
    "unparsed-timestamp": Shape(
        _note("created_at: not a time"), derived=_BASE, project="created_at"
    ),
    # 3. A scalar where the type wants a list: the field keeps its 0.27.1
    # list; `derived` names the list as Pyrite's reading.
    "scalar-tags": Shape(
        _note("tags: Foo"),
        derived={**_BASE, "tags": ["Foo"]},
        fields={"tags": ["Foo"]},
        project="tags",
    ),
    "scalar-aliases": Shape(
        _note("aliases: Other"),
        derived={**_BASE, "aliases": ["Other"]},
        fields={"aliases": ["Other"]},
        project="aliases",
    ),
    # A kb.yaml list field the core type does not declare is the bag's:
    # the file's own value, under `metadata`, and no reading.
    "scalar-kbyaml-list": Shape(
        _note("topics: one"), derived=_BASE, fields={"metadata": {"topics": "one"}}
    ),
    # 4. A type declared only in kb.yaml: its keys under `metadata`.
    "kbyaml-only-type": Shape(
        _note('servings: "4"', entry_type="recipe"),
        derived=_BASE,
        fields={"entry_type": "recipe", "metadata": {"servings": "4"}},
    ),
    # 6. A file that writes every key the type defaults: nothing derived.
    "nothing-to-derive": Shape(
        _note(
            "importance: 5",
            "lifecycle: active",
            "created_at: 2026-01-01T10:00:00+00:00",
            "updated_at: 2026-01-02T10:00:00+00:00",
            "tags: [a]",
            "aliases: [b]",
        ),
        derived={},
        fields={"importance": 5, "tags": ["a"], "aliases": ["b"]},
    ),
    # A key the file writes under `metadata:` is written, though the type does
    # not declare it: the read shows it at the top level, and it is the file's
    # value, not a reading (so 0.27.2 must not drop it as "lacking").
    "metadata-bag-key": Shape(
        _note("importance: 5", "lifecycle: active", "metadata:", "  status: waiting"),
        derived={},
        fields={"status": "waiting"},
    ),
    # 7. A carried key the type reads differently: the field is the file's
    # value (#2376), `derived` holds the reading.
    "task-priority-word": Shape(
        _note("priority: high", entry_type="task"),
        derived={**_BASE, "status": "open", "priority": 7},
        fields={"priority": "high"},
        project="priority",
    ),
    "importance-word": Shape(
        _note("importance: high"),
        derived={"importance": 5, "lifecycle": "active"},
        fields={"importance": "high"},
    ),
    # A kb.yaml type declaring `priority` a number (#2376 shape 1).
    "quoted-number": Shape(
        _note('priority: "7"', entry_type="chore"),
        derived={**_BASE, "priority": 7},
        fields={"priority": "7"},
        project="priority",
    ),
    "bool-in-number": Shape(
        _note("priority: true", entry_type="chore"),
        derived={**_BASE, "priority": 1},
        fields={"priority": True},
        project="priority",
    ),
    # 8. A file with its own `derived:` key: it is the bag's, under
    # `metadata`; the top-level `derived` is Pyrite's reading.
    "file-owns-derived": Shape(
        _note("derived: mine"), derived=_BASE, fields={"metadata": {"derived": "mine"}}
    ),
}


@pytest.fixture
def world_of(tmp_path):
    from tests._world import build_world

    stack = contextlib.ExitStack()

    def make(shape: Shape):
        k, sw = tmp_path / "k", tmp_path / "sw"
        k.mkdir()
        sw.mkdir()
        (k / "kb.yaml").write_text(KB_YAML, encoding="utf-8")
        target = k if shape.kb == "k" else sw
        path = target / "x.md"
        path.write_text(shape.text, encoding="utf-8")
        w = build_world(
            tmp_path / "w",
            kbs=[
                KBConfig(name="k", path=k, kb_type="generic"),
                KBConfig(name="sw", path=sw, kb_type="software"),
            ],
        )
        stack.callback(w.close)
        stack.enter_context(w.pointed())
        return w, path

    with stack:
        yield make


def _cli(world, kb, fields):
    args = ["get", "x", "-k", kb, "--format", "json"]
    if fields:
        args += ["--fields", ",".join(fields)]
    result = world.cli(*args)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _read_cli(world, kb, fields):
    from pyrite.read_cli import app as read_app

    result = world.cli("get", "x", "-k", kb, "--format", "json", app=read_app)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _mcp(world, kb, fields):
    args: dict[str, Any] = {"entry_id": "x", "kb_name": kb}
    if fields:
        args["fields"] = fields
    got = world.mcp()._dispatch_tool("kb_get", args)
    assert "entry" in got, got
    return got["entry"]


def _resource(world, kb, fields):
    got = world.mcp()._read_resource(f"pyrite://kbs/{kb}/entries/x", readable_kbs=None)
    return json.loads(got["contents"][0]["text"])


def _rest(world, kb, fields):
    params = {"kb": kb}
    if fields:
        params["fields"] = ",".join(fields)
    resp = world.client.get("/api/entries/x", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


SURFACES = {
    "cli": _cli,
    "pyrite-read": _read_cli,
    "mcp": _mcp,
    "mcp-resource": _resource,
    "rest": _rest,
}
#: The surfaces that take a field projection (`pyrite-read get` and the
#: resource take none).
PROJECTING = ("cli", "mcp", "rest")


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("shape_id", SHAPES)
def test_every_single_read_names_pyrites_reading_under_derived(world_of, shape_id, surface):
    shape = SHAPES[shape_id]
    world, _path = world_of(shape)

    read = SURFACES[surface](world, shape.kb, None)

    assert read["derived"] == shape.derived, read
    for key, value in shape.fields.items():
        if key == "metadata":
            for sub, sub_value in value.items():
                assert read["metadata"][sub] == sub_value, read
                assert type(read["metadata"][sub]) is type(sub_value)
        else:
            assert read[key] == value, (key, read)
            assert type(read[key]) is type(value), (key, read[key])


@pytest.mark.parametrize("surface", PROJECTING)
@pytest.mark.parametrize("shape_id", SHAPES)
def test_a_projection_keeps_derived_to_the_projected_keys(world_of, shape_id, surface):
    shape = SHAPES[shape_id]
    world, _path = world_of(shape)

    assert "derived" in SURFACES[surface](world, shape.kb, None)
    read = SURFACES[surface](world, shape.kb, [shape.project])

    expected = {k: v for k, v in shape.derived.items() if k == shape.project}
    if expected:
        assert read["derived"] == expected, read
    else:
        assert "derived" not in read, read
    assert set(read) <= {"id", "kb_name", shape.project, "derived", "entry_warnings"}


@pytest.mark.parametrize("surface", PROJECTING)
def test_projecting_derived_itself_returns_the_whole_map(world_of, surface):
    world, _path = world_of(SHAPES["absent-task"])

    read = SURFACES[surface](world, "k", ["derived"])

    assert read["derived"] == SHAPES["absent-task"].derived


def test_slice_one_removes_no_field(world_of):
    """0.27.1 announces the change; the fields a read returned before stay (2a)."""
    world, _path = world_of(SHAPES["absent-note"])

    read = _mcp(world, "k", None)

    for key in ("importance", "lifecycle", "created_at", "updated_at", "tags", "aliases"):
        assert key in read, key
    # The index time stays in the field until 0.27.2, and is never a reading.
    assert read["created_at"]
    assert "created_at" not in read["derived"]


@pytest.mark.control(
    reason="a row with no file had no `derived` before; pinned so the split never reaches it"
)
def test_a_row_with_no_file_is_returned_as_it_is_without_derived(world_of):
    """A row the journalism tools create with no file (#92) has no file to
    derive from: the read is the row, as before."""
    world, _path = world_of(SHAPES["absent-note"])
    from pyrite.services.kb_service import KBService

    world.db.upsert_entry(
        {"id": "row-only", "kb_name": "k", "entry_type": "note", "title": "Row", "body": "b"}
    )

    read = KBService(world.config, world.db).get_entry("row-only", "k", readable_kbs=None)

    assert read["title"] == "Row" and read["content_hash"] is None
    assert "derived" not in read


# --- An echo of the whole read writes nothing (Decision 1: `derived` ignored) --


@pytest.mark.parametrize("with_id", [True, False], ids=["with-id", "without-id"])
@pytest.mark.parametrize("shape_id", SHAPES)
def test_mcp_kb_update_of_the_whole_read_writes_nothing(world_of, shape_id, with_id):
    shape = SHAPES[shape_id]
    world, path = world_of(shape)
    mcp = world.mcp()
    read = mcp._dispatch_tool("kb_get", {"entry_id": "x", "kb_name": shape.kb})["entry"]
    echo = {k: v for k, v in read.items() if with_id or k != "id"}
    before = path.read_bytes()

    got = mcp._dispatch_tool("kb_update", {**echo, "entry_id": "x", "kb_name": shape.kb})

    assert got.get("updated"), got
    assert "derived" in got["ignored"], got
    assert path.read_bytes() == before, path.read_text()


@pytest.mark.parametrize("shape_id", SHAPES)
def test_rest_put_of_the_read_with_derived_writes_nothing(world_of, shape_id):
    shape = SHAPES[shape_id]
    world, path = world_of(shape)
    read = _rest(world, shape.kb, None)
    accepted = ("title", "body", "importance", "tags", "metadata", "derived")
    body = {k: read[k] for k in accepted if k in read}
    before = path.read_bytes()

    resp = world.client.put("/api/entries/x", json={"kb": shape.kb, **body})

    assert resp.status_code == 200, resp.text
    assert "derived" in resp.json()["ignored"], resp.json()
    assert path.read_bytes() == before, path.read_text()


@pytest.mark.parametrize("op", ["set", "append", "remove", "unset"])
def test_rest_patch_of_derived_writes_nothing_and_says_so(world_of, op):
    world, path = world_of(SHAPES["absent-task"])
    before = path.read_bytes()

    resp = world.client.patch(
        "/api/entries/x", json={"kb": "k", "field": "derived", "op": op, "value": {"a": 1}}
    )

    assert resp.status_code == 200, resp.text
    assert path.read_bytes() == before, path.read_text()
    assert resp.json()["changed"] is False
    assert [w["rule"] for w in resp.json()["warnings"]] == ["derived_ignored"]


def test_cli_update_of_derived_writes_nothing_and_says_so(world_of):
    """The groom's reproduction: `pyrite update hand -k k -f derived=x` wrote
    `derived: x` into the file."""
    world, path = world_of(SHAPES["scalar-tags"])
    before = path.read_bytes()

    result = world.cli("update", "x", "-k", "k", "-f", "derived=x", "--format", "json")

    assert result.exit_code == 0, result.output
    assert path.read_bytes() == before, path.read_text()
    out = json.loads(result.stdout)
    assert [w["rule"] for w in out.get("warnings", [])] == ["derived_ignored"], out


# --- A path into `derived` is `derived` too (#2490 cold read, blocking item 1) -
#
# `_set_aside_derived` matched the exact key only, so `derived.importance`
# went on to the write and the file gained a top-level `derived:` block. Each
# test sends the path beside one intended edit (the title) and compares the
# file's bytes with the hand-written result of that edit alone.

#: Paths whose first segment is `derived`: a key below it, an index into it.
DERIVED_PATHS = ("derived.importance", "derived[0]")


def _retitled(before: bytes) -> bytes:
    """The file after the one intended edit, written by hand: `title: X` -> `title: Y`."""
    assert before.count(b"\ntitle: X\n") == 1
    return before.replace(b"\ntitle: X\n", b"\ntitle: Y\n")


@pytest.mark.parametrize("path_", DERIVED_PATHS)
def test_cli_update_of_a_path_into_derived_writes_only_the_intended_edit(world_of, path_):
    """The cold read's probe: `pyrite update x -f derived.importance=5` wrote
    `derived:\\n  importance: 5` into the file."""
    world, path = world_of(SHAPES["absent-note"])
    before = path.read_bytes()

    result = world.cli(
        "update", "x", "-k", "k", "-f", f"{path_}=5", "-f", "title=Y", "--format", "json"
    )

    assert result.exit_code == 0, result.output
    assert path.read_bytes() == _retitled(before), path.read_text()
    out = json.loads(result.stdout)
    assert [w["rule"] for w in out.get("warnings", [])] == ["derived_ignored"], out


@pytest.mark.parametrize("flag", ["--append", "--remove", "--unset"])
def test_cli_item_operation_on_a_path_into_derived_writes_only_the_intended_edit(world_of, flag):
    world, path = world_of(SHAPES["absent-note"])
    before = path.read_bytes()
    operand = "derived.topics" if flag == "--unset" else "derived.topics=a"

    result = world.cli("update", "x", "-k", "k", flag, operand, "-f", "title=Y", "--format", "json")

    assert result.exit_code == 0, result.output
    assert path.read_bytes() == _retitled(before), path.read_text()
    out = json.loads(result.stdout)
    assert [w["rule"] for w in out.get("warnings", [])] == ["derived_ignored"], out


@pytest.mark.parametrize("path_", DERIVED_PATHS)
@pytest.mark.parametrize("op", ["set", "append", "remove", "unset"])
def test_rest_patch_of_a_path_into_derived_writes_nothing_and_says_so(world_of, op, path_):
    """REST PATCH sends `{field: value}` to the service: `field:
    "derived.importance"` took the same route as the CLI's `-f`."""
    world, path = world_of(SHAPES["absent-task"])
    before = path.read_bytes()

    resp = world.client.patch(
        "/api/entries/x", json={"kb": "k", "field": path_, "op": op, "value": 5}
    )

    assert resp.status_code == 200, resp.text
    assert path.read_bytes() == before, path.read_text()
    assert resp.json()["changed"] is False
    assert [w["rule"] for w in resp.json()["warnings"]] == ["derived_ignored"]


@pytest.mark.parametrize("path_", DERIVED_PATHS)
def test_mcp_kb_update_of_a_path_into_derived_writes_only_the_intended_edit(world_of, path_):
    world, path = world_of(SHAPES["absent-note"])
    before = path.read_bytes()

    got = world.mcp()._dispatch_tool(
        "kb_update", {"entry_id": "x", "kb_name": "k", path_: 5, "title": "Y"}
    )

    assert got.get("updated"), got
    assert path.read_bytes() == _retitled(before), path.read_text()
    assert [w["rule"] for w in got.get("warnings", [])] == ["derived_ignored"], got


@pytest.mark.parametrize(
    "ops",
    [
        {"append": {"derived.topics": "a"}},
        {"remove": {"derived.topics": "a"}},
        {"unset": ["derived.topics"]},
    ],
    ids=["append", "remove", "unset"],
)
def test_mcp_item_operation_on_a_path_into_derived_writes_only_the_intended_edit(world_of, ops):
    world, path = world_of(SHAPES["absent-note"])
    before = path.read_bytes()

    got = world.mcp()._dispatch_tool(
        "kb_update", {"entry_id": "x", "kb_name": "k", "title": "Y", **ops}
    )

    assert got.get("updated"), got
    assert path.read_bytes() == _retitled(before), path.read_text()
    assert [w["rule"] for w in got.get("warnings", [])] == ["derived_ignored"], got


@pytest.mark.control(
    reason="a key that only starts with the letters `derived` was written before too; "
    "pinned so the first-segment rule never takes a neighbouring key with it"
)
def test_a_key_that_only_begins_with_derived_is_still_written(world_of):
    world, path = world_of(SHAPES["absent-note"])

    result = world.cli("update", "x", "-k", "k", "-f", "derived_from=y", "--format", "json")

    assert result.exit_code == 0, result.output
    assert "derived_from: y" in path.read_text()
    assert "derived_ignored" not in result.stdout


@pytest.mark.control(
    reason="`metadata.derived` was written before too; pinned so ignoring a top-level "
    "`derived` never takes the file's own key with it"
)
def test_a_files_own_derived_key_is_still_written_through_metadata(world_of):
    """The counter-case for Decision 1: a user whose files use `derived:`
    writes it as `metadata.derived`, the bag's spelling a read shows."""
    world, path = world_of(SHAPES["file-owns-derived"])

    result = world.cli("update", "x", "-k", "k", "-f", "metadata.derived=theirs")

    assert result.exit_code == 0, result.output
    assert "derived: theirs" in path.read_text()
    assert _mcp(world, "k", None)["metadata"]["derived"] == "theirs"


# --- #2376: a carried key reads as the file's value; writing it back is a no-op -


#: (file line, entry type, field, the file's value). Reused, with credit, from
#: PR #2394's `tests/test_a_read_returns_the_files_spelling.py` (sumitkhond111-del).
SPELLINGS: list[Any] = [
    ('priority: "7"', "chore", "priority", "7"),
    ('priority: "-7"', "chore", "priority", "-7"),
    ("priority: high", "task", "priority", "high"),
    ("priority: P1", "task", "priority", "P1"),
    ('priority: "007"', "task", "priority", "007"),
    ('priority: "+7"', "task", "priority", "+7"),
    ('priority: "1e1"', "task", "priority", "1e1"),
    ("priority: true", "chore", "priority", True),
    ("priority: false", "chore", "priority", False),
    ('status: "true"', "flag", "status", "true"),
    ('status: "0"', "flag", "status", "0"),
    ("status: 1", "flag", "status", 1),
    ("status: 0", "flag", "status", 0),
    ("importance: high", "note", "importance", "high"),
    pytest.param(
        "created_at: 2026-01-01T10:00:00Z",
        "note",
        "created_at",
        "2026-01-01T10:00:00+00:00",
        marks=[
            pytest.mark.control(
                reason="a parsed timestamp already read as the loader's spelling; pinned so the "
                "file-value rule keeps it (#951)"
            )
        ],
    ),
]


@pytest.mark.parametrize(
    ("line", "entry_type", "key", "value"),
    SPELLINGS,
    ids=[s.values[0] if hasattr(s, "values") else s[0] for s in SPELLINGS],
)
def test_a_carried_key_reads_as_the_files_value_and_writes_back_unchanged(
    world_of, line, entry_type, key, value
):
    world, path = world_of(Shape(_note(line, entry_type=entry_type)))
    before = path.read_bytes()

    for surface in ("cli", "pyrite-read", "mcp", "rest"):
        read = SURFACES[surface](world, "k", None)
        assert read[key] == value and type(read[key]) is type(value), (surface, read[key])

    mcp = world.mcp()
    got = mcp._dispatch_tool("kb_update", {"entry_id": "x", "kb_name": "k", key: value})
    assert got.get("updated"), got
    assert path.read_bytes() == before, ("mcp", path.read_text())
    resp = world.client.patch(
        "/api/entries/x", json={"kb": "k", "op": "set", "field": key, "value": value}
    )
    assert resp.status_code == 200, resp.text
    assert path.read_bytes() == before, ("rest", path.read_text())


#: A YAML node JSON cannot carry (#1588's `_NO_JSON_FORM`), and Pyrite's
#: reading of it, by hand: `!!str 7` is the text "7", which importance reads
#: as 7; bytes are no number, so importance reads the default 5, as
#: `importance: high` does (the `importance-word` shape).
NO_JSON_FORM = [("importance: !!str 7", 7), ("importance: !!binary NQ==", 5)]


@pytest.mark.parametrize(("line", "reading"), NO_JSON_FORM, ids=["str-tag", "binary"])
@pytest.mark.parametrize("surface", SURFACES)
def test_a_value_with_no_json_form_reads_as_pyrites_reading(world_of, surface, line, reading):
    """A file value the read cannot carry never refuses the read (merge-queue
    ejection of #2490, round 3): the field keeps Pyrite's reading, as dev's
    read did, and `derived` names it, because the file spells it otherwise
    (decision 1a)."""
    world, path = world_of(Shape(_note(line)))
    before = path.read_bytes()

    read = SURFACES[surface](world, "k", None)

    assert read["importance"] == reading and type(read["importance"]) is int, read
    assert read["derived"]["importance"] == reading, read
    assert path.read_bytes() == before


def test_lists_and_task_list_keep_the_types_reading(world_of):
    """Index rows stay derived (ADR-0042 decision 10, #628): only the single
    read changed. From PR #2394's test of the same name."""
    world, _path = world_of(Shape(_note("priority: high", "importance: high", entry_type="task")))
    mcp = world.mcp()

    entry = mcp._dispatch_tool("kb_get", {"entry_id": "x", "kb_name": "k"})["entry"]
    assert (entry["priority"], entry["importance"]) == ("high", "high")
    assert (entry["derived"]["priority"], entry["derived"]["importance"]) == (7, 5)
    assert any("importance" in w for w in entry["entry_warnings"]), entry

    row = mcp._dispatch_tool("kb_list_entries", {"kb_name": "k", "entry_type": "task"})
    assert row["entries"][0]["priority"] == 7
    tasks = mcp._dispatch_tool("task_list", {"kb_name": "k"})
    assert tasks["tasks"][0]["priority"] == 7


# --- QA words its message from the reading, not the field --------------------


def test_number_as_text_says_what_pyrite_reads_from_derived(world_of):
    world, _path = world_of(SHAPES["quoted-number"])
    from pyrite.services.qa_service import QAService

    issues = QAService(world.config, world.db).validate_kb("k", readable_kbs=None)["issues"]

    found = [i for i in issues if i["rule"] == "number_as_text"]
    assert len(found) == 1, issues
    message = found[0]["message"]
    assert "reads it as the number 7" in message, message
    assert "under `derived`" in message, message


# --- One constant, one function ----------------------------------------------


def test_derived_is_reserved_so_a_kb_yaml_cannot_declare_it():
    from pyrite.schema.reserved import RESERVED_FIELD_NAMES

    assert "derived" in RESERVED_FIELD_NAMES


def test_every_key_of_a_read_is_a_field_a_reading_or_named_in_the_one_constant(world_of):
    from pyrite.schema.field_aliases import READ_NOT_FIELDS

    world, _path = world_of(SHAPES["absent-task"])
    read = _mcp(world, "k", None)

    carried = {"id", "title", "entry_type"}  # the file's own keys (`type` reads `entry_type`)
    # The index time a file without timestamps reads in 0.27.1: a field until
    # 0.27.2, and never a reading (decision 3 on #2379).
    index_times = {"created_at", "updated_at"}
    nothing = (None, "", [], {})
    for key, value in read.items():
        assert (
            key in READ_NOT_FIELDS
            or key in read["derived"]
            or key in carried
            or key in index_times
            or value in nothing
        ), (key, value)


def _string_sets(func: ast.AST) -> list[set[str]]:
    found = []
    for node in ast.walk(func):
        if isinstance(node, ast.Set | ast.Tuple | ast.List):
            strs = {
                e.value
                for e in node.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            }
            if len(strs) >= 3:
                found.append(strs)
    return found


#: The functions that build or render a single read. A key list in one of
#: them is a second statement of what is a field (#2402: #2394 and #2395 each
#: wrote one, and they disagreed).
_RENDERERS = [
    ("pyrite/storage/index.py", "read_fields"),
    ("pyrite/server/endpoints/entries.py", "entry_response"),
    ("pyrite/server/endpoints/entries.py", "apply_refused_columns"),
    ("pyrite/server/endpoints/entries.py", "get_entry"),
    ("pyrite/server/endpoints/daily.py", "_load_existing_daily_note"),
    ("pyrite/server/endpoints/daily.py", "_create_daily_note"),
]


@pytest.mark.control(
    reason="a guard: no renderer held a key list on dev either; it fails when one is added"
)
@pytest.mark.parametrize(("path", "name"), _RENDERERS, ids=[n for _p, n in _RENDERERS])
def test_no_single_read_renderer_keeps_its_own_list_of_keys(path, name):
    from pyrite.schema.field_aliases import READ_NOT_FIELDS

    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    funcs = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == name
    ]
    assert funcs, f"{path}:{name} moved; update _RENDERERS"
    for strs in _string_sets(funcs[0]):
        overlap = strs & READ_NOT_FIELDS
        assert len(overlap) < 3, f"{path}:{name} lists read keys itself: {sorted(strs)}"


def test_read_fields_decides_the_split_with_the_one_function():
    tree = ast.parse((REPO / "pyrite/storage/index.py").read_text(encoding="utf-8"))
    func = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "read_fields"
    )
    called = {
        n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", None)
        for n in ast.walk(func)
        if isinstance(n, ast.Call)
    }
    assert "split_derived" in called
