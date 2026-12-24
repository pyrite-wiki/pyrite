"""Bounded reads leave out the meta a KB declares, and name it (#2568, ADR-0055 3a.8).

Driven through the real wiring (``build_world``): MCP tools and resources,
the CLI and REST. The bounded reads are MCP's (ADR-0034); ``pyrite get`` and
``GET /api/entries/{id}`` are not bounded (they return whole bodies) and stay
the full read. Nothing here writes: the file is byte-identical afterwards.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

KB_YAML = """\
name: claims
types:
  claim_note:
    meta_fields:
    - revision_log
    - claims[].outcome
    - claims[].checked
"""

ENTRY = """\
---
id: c1
type: claim_note
title: Claim note
claims:
- id: k1
  type: number
  value: "7"
  outcome: verified
  checked: "2026-12-01"
revision_log:
- pass 1
- pass 2
---
Body.
"""

TASK = """\
---
id: t1
type: task
title: A task
status: open
created_at: '2026-12-01T10:00:00+00:00'
updated_at: '2026-12-02T10:00:00+00:00'
agent_context: working notes
---
Task body.
"""


TASK_LOGGED = """\
---
id: t2
type: task
title: A logged task
status: open
evidence:
- reviewed once
---
Task body.
"""


@pytest.fixture
def world(tmp_path: Path):
    kb = tmp_path / "claims"
    kb.mkdir()
    (kb / "kb.yaml").write_text(KB_YAML + "  task:\n    meta_fields:\n    - evidence\n")
    (kb / "c1.md").write_text(ENTRY)
    (kb / "t1.md").write_text(TASK)
    (kb / "t2.md").write_text(TASK_LOGGED)
    w = build_world(tmp_path, kbs=[KBConfig(name="claims", path=kb)])
    yield w
    w.close()


def _bytes(world) -> bytes:
    return (world.kb_path("claims") / "c1.md").read_bytes()


def _claims(record: dict) -> list:
    return record.get("claims") or (record.get("metadata") or {}).get("claims")


def _assert_bounded(record: dict) -> None:
    assert record["omitted"] == ["revision_log", "claims[].outcome", "claims[].checked"]
    assert "revision_log" not in record
    assert "revision_log" not in (record.get("metadata") or {})
    assert _claims(record) == [{"id": "k1", "type": "number", "value": "7"}]


def test_kb_get_leaves_out_declared_meta_and_names_it(world):
    before = _bytes(world)
    entry = world.mcp()._dispatch_tool("kb_get", {"kb_name": "claims", "entry_id": "c1"})["entry"]
    _assert_bounded(entry)
    assert entry["title"] == "Claim note"
    assert _bytes(world) == before


@pytest.mark.control(reason="dev returns the bag whole; this pins that naming it still does")
def test_naming_a_field_returns_it_whole(world):
    # `claims` and `revision_log` are not declared fields of the type, so a
    # read spells them in the `metadata` bag: naming the bag returns them
    # whole, sub-keys included (the full read for those fields).
    got = world.mcp()._dispatch_tool(
        "kb_get", {"kb_name": "claims", "entry_id": "c1", "fields": ["metadata"]}
    )["entry"]
    assert got["metadata"]["claims"][0]["outcome"] == "verified"
    assert got["metadata"]["claims"][0]["checked"] == "2026-12-01"
    assert got["metadata"]["revision_log"] == ["pass 1", "pass 2"]
    assert "omitted" not in got


SOURCES_KB = """\
name: sourced
types:
  note:
    meta_fields:
    - sources[].verified
    - sources[].verified_by
"""

SOURCED = """\
---
id: s1
type: note
title: Sourced
sources:
- url: https://example.org/a
  title: A
  verified: true
  verified_by: checker
---
Body.
"""


def test_a_sources_sub_key_is_left_out_and_naming_sources_returns_it(tmp_path):
    kb = tmp_path / "sourced"
    kb.mkdir()
    (kb / "kb.yaml").write_text(SOURCES_KB)
    (kb / "s1.md").write_text(SOURCED)
    world = build_world(tmp_path, kbs=[KBConfig(name="sourced", path=kb)])
    try:
        server = world.mcp()
        bounded = server._dispatch_tool("kb_get", {"kb_name": "sourced", "entry_id": "s1"})["entry"]
        # `omitted` names what the read would have carried: this read's
        # sources show `verified`, not `verified_by`.
        assert bounded["omitted"] == ["sources[].verified"]
        assert all("verified" not in s and "verified_by" not in s for s in bounded["sources"])
        assert bounded["sources"][0]["url"] == "https://example.org/a"
        got = server._dispatch_tool(
            "kb_get", {"kb_name": "sourced", "entry_id": "s1", "fields": ["sources"]}
        )["entry"]
        assert got["sources"][0]["verified"]
        assert "omitted" not in got
    finally:
        world.close()


@pytest.mark.control(reason="a projection that drops metadata reads the same on dev")
def test_a_projection_without_the_fields_names_nothing(world):
    got = world.mcp()._dispatch_tool(
        "kb_get", {"kb_name": "claims", "entry_id": "c1", "fields": ["title"]}
    )["entry"]
    assert "omitted" not in got and "revision_log" not in got


def test_kb_batch_read_leaves_out_declared_meta(world):
    out = world.mcp()._dispatch_tool(
        "kb_batch_read", {"entries": [{"entry_id": "c1", "kb_name": "claims"}]}
    )
    _assert_bounded(out["entries"][0])


@pytest.mark.parametrize("tool", ["kb_list_entries", "kb_recent"])
def test_list_rows_leave_out_declared_meta(world, tool):
    rows = world.mcp()._dispatch_tool(tool, {"kb_name": "claims"})["entries"]
    (row,) = [r for r in rows if r["id"] == "c1"]
    shown = json.dumps({k: v for k, v in row.items() if k != "omitted"})
    assert "revision_log" not in shown and "outcome" not in shown
    assert "revision_log" in row["omitted"]


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"include_body": True},
        pytest.param(
            {"fields": ["title", "body"]},
            marks=pytest.mark.control(reason="this projection drops metadata on dev too"),
        ),
    ],
)
def test_search_rows_leave_out_declared_meta(world, args):
    rows = world.mcp()._dispatch_tool("kb_search", {"query": "Claim", "kb_name": "claims", **args})[
        "results"
    ]
    (row,) = [r for r in rows if r["id"] == "c1"]
    shown = json.dumps({k: v for k, v in row.items() if k != "omitted"})
    assert "revision_log" not in shown and "outcome" not in shown


@pytest.mark.parametrize("uri", ["pyrite://entries/c1", "pyrite://kbs/claims/entries/c1"])
def test_the_entry_resource_leaves_out_declared_meta(world, uri):
    out = world.mcp()._read_resource_checked(uri, readable_kbs=None)
    _assert_bounded(json.loads(out["contents"][0]["text"]))


def test_the_entries_resource_leaves_out_declared_meta(world):
    out = world.mcp()._read_resource_checked("pyrite://kbs/claims/entries", readable_kbs=None)
    rows = json.loads(out["contents"][0]["text"])
    (row,) = [r for r in rows if r["id"] == "c1"]
    shown = json.dumps({k: v for k, v in row.items() if k != "omitted"})
    assert "revision_log" not in shown and "outcome" not in shown


@pytest.mark.control(
    reason="core defaults read the same on dev; pins that the omission leaves them"
)
@pytest.mark.parametrize("key", ["created_at", "updated_at", "agent_context"])
def test_core_defaults_do_not_change_a_read(world, key):
    # The task type declares no meta_fields: core's defaults (a task's
    # agent_context, the timestamps) are a menu, not a behaviour (3a.8).
    entry = world.mcp()._dispatch_tool("kb_get", {"kb_name": "claims", "entry_id": "t1"})["entry"]
    assert key in entry or key in entry.get("metadata", {})
    assert "omitted" not in entry


@pytest.mark.control(reason="CLI get is the full read on dev and stays so")
def test_cli_get_is_the_full_read(world):
    result = world.cli("get", "c1", "-k", "claims", "--format", "json")
    assert result.exit_code == 0, result.output
    entry = json.loads(result.stdout)
    assert "omitted" not in entry
    assert _claims(entry)[0]["outcome"] == "verified"


@pytest.mark.control(reason="REST GET is the full read on dev and stays so")
def test_rest_get_is_the_full_read(world):
    entry = world.client.get("/api/entries/c1?kb=claims").json()
    assert "omitted" not in entry
    assert _claims(entry)[0]["outcome"] == "verified"


@pytest.mark.parametrize(
    "surface",
    [
        "mcp",
        pytest.param(
            "rest",
            marks=pytest.mark.control(
                reason="dev's read is whole, so the echo is a no-op there; the red case is "
                "test_unchanged_item_keeps_its_sub_keys_byte_for_byte[rest]"
            ),
        ),
    ],
)
def test_a_bounded_read_sent_back_writes_nothing(world, surface):
    """The echo rule (#569): an omitted field is absent from the request, and
    absence is not "unset"; `omitted` itself is set aside, never written."""
    before = _bytes(world)
    entry = world.mcp()._dispatch_tool("kb_get", {"kb_name": "claims", "entry_id": "c1"})["entry"]
    if surface == "mcp":
        out = world.mcp()._dispatch_tool("kb_update", {**entry, "entry_id": "c1"})
        assert out.get("updated"), out
        assert "omitted" in out.get("ignored", [])
    else:
        body = {"kb": "claims", "title": entry["title"], "metadata": entry["metadata"]}
        resp = world.client.put("/api/entries/c1", json=body)
        assert resp.status_code == 200, resp.text
    assert _bytes(world) == before


@pytest.mark.control(
    reason="dev writes omitted as a custom field on every type; red against 6ebf76f (N3)"
)
def test_an_omitted_value_no_read_could_write_is_the_callers_content(world):
    """N3 (#2601): on an opted-in type, only an `omitted` that names the type's
    own declarations is read transport; any other value is a field the caller
    writes, as on every other type."""
    out = world.mcp()._dispatch_tool(
        "kb_update", {"kb_name": "claims", "entry_id": "c1", "omitted": ["the appendix"]}
    )
    assert out.get("updated"), out
    assert "omitted" not in out.get("ignored", [])
    assert "omitted:\n- the appendix" in _bytes(world).decode()


def _prompt_text(world, name: str, args: dict) -> str:
    out = world.mcp()._get_prompt(name, args)
    return " ".join(m["content"]["text"] for m in out["messages"])


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("summarize_entry", {"entry_id": "c1", "kb_name": "claims"}),
        (
            "find_connections",
            {"entry_a": "c1", "entry_b": "t1", "kb_a": "claims", "kb_b": "claims"},
        ),
    ],
)
def test_the_prompts_leave_out_declared_meta(world, name, args):
    text = _prompt_text(world, name, args)
    assert '"omitted":["revision_log","claims[].outcome","claims[].checked"]' in text
    assert "pass 1" not in text and "verified" not in text


def test_task_status_leaves_out_declared_meta(world):
    out = world.mcp()._dispatch_tool("task_status", {"task_id": "t2", "kb_name": "claims"})
    assert "error_code" not in out, out
    assert out["omitted"] == ["evidence"]
    assert "reviewed once" not in json.dumps({k: v for k, v in out.items() if k != "omitted"})
