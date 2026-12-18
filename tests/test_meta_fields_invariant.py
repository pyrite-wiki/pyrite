"""A KB that declares no `meta_fields` behaves exactly as today (#2568).

ADR-0055 recorded decision 29, the opt-in invariant. This test drives get,
update, list and search on the CLI, MCP and REST, and every other bounded MCP
read (kb_recent, the entry and entries resources, the summarize_entry and
find_connections prompts, task_status), against a KB with no `meta_fields`
(entries that carry `claims`, `sources` with `verified`, and a log field, the
shapes the write-back rule touches on an opted-in KB) and compares every
answer, and the file's bytes after every write, with a golden recorded by this
same file on `dev` before #2568 (`origin/dev` at 8e3f3b89).

Regenerate only on `dev` (never on a branch that changes the behaviour):
`PYRITE_META_INVARIANT_REGENERATE=1 .venv/bin/pytest tests/test_meta_fields_invariant.py`.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

GOLDEN = Path(__file__).parent / "golden_meta_fields_invariant.json"
REGENERATE = os.environ.get("PYRITE_META_INVARIANT_REGENERATE") == "1"

KB_YAML = """\
name: plain
types:
  claim_note:
    fields:
      priority_note: {type: text}
"""

ENTRY = """\
---
id: c1
type: claim_note
title: Claim note
tags: [alpha]
claims:
- id: k1
  type: number
  value: "7"
  outcome: verified
  checked: "2026-12-01"
- id: k2
  value: "3"
sources:
- url: https://example.org/a
  title: A
  verified: true
revision_log:
- pass 1
---
Body text.
"""

TASK = """\
---
id: t1
type: task
title: A task
status: open
evidence:
- checked once
---
Task body.
"""

_ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(\+00:00|Z)?")


def _normal(value: Any, root: str) -> Any:
    text = json.dumps(value, sort_keys=True, default=str).replace(root, "<root>")
    text = _ISO.sub(lambda m: m.group(0) if m.group(0).startswith("2026-12-01") else "<now>", text)
    return json.loads(text)


def _cli(world, *args: str) -> dict:
    result = world.cli(*args, "--format", "json")
    return {"exit": result.exit_code, "out": json.loads(result.stdout or result.output)}


def _rest(response) -> dict:
    return {"status": response.status_code, "body": response.json()}


def _run(tmp_path: Path) -> dict[str, Any]:
    kb = tmp_path / "plain"
    kb.mkdir()
    (kb / "kb.yaml").write_text(KB_YAML)
    (kb / "c1.md").write_text(ENTRY)
    (kb / "t1.md").write_text(TASK)
    world = build_world(tmp_path, kbs=[KBConfig(name="plain", path=kb)])
    out: dict[str, Any] = {}
    try:
        server = world.mcp()

        def file() -> str:
            return (kb / "c1.md").read_text()

        def reset() -> None:
            (kb / "c1.md").write_text(ENTRY)
            world.index("plain")

        # Reads.
        out["mcp kb_get"] = server._dispatch_tool("kb_get", {"kb_name": "plain", "entry_id": "c1"})
        out["mcp kb_get fields"] = server._dispatch_tool(
            "kb_get", {"kb_name": "plain", "entry_id": "c1", "fields": ["metadata", "sources"]}
        )
        out["mcp kb_list_entries"] = server._dispatch_tool("kb_list_entries", {"kb_name": "plain"})
        out["mcp kb_batch_read"] = server._dispatch_tool(
            "kb_batch_read", {"entries": [{"entry_id": "c1", "kb_name": "plain"}]}
        )
        out["cli get"] = _cli(world, "get", "c1", "-k", "plain")
        out["cli list-entries"] = _cli(world, "list-entries", "-k", "plain")
        out["rest get"] = _rest(world.client.get("/api/entries/c1?kb=plain"))
        out["rest list"] = _rest(world.client.get("/api/entries?kb=plain"))
        out["mcp kb_search"] = server._dispatch_tool(
            "kb_search", {"query": "Claim", "kb_name": "plain"}
        )
        out["mcp kb_search body"] = server._dispatch_tool(
            "kb_search", {"query": "Claim", "kb_name": "plain", "include_body": True}
        )
        out["cli search"] = _cli(world, "search", "Claim", "-k", "plain")
        out["rest search"] = _rest(world.client.get("/api/search?q=Claim&kb=plain"))
        out["mcp kb_recent"] = server._dispatch_tool("kb_recent", {"kb_name": "plain"})
        out["mcp entry resource"] = server._read_resource_checked(
            "pyrite://kbs/plain/entries/c1", readable_kbs=None
        )
        out["mcp entry resource short"] = server._read_resource_checked(
            "pyrite://entries/c1", readable_kbs=None
        )
        out["mcp entries resource"] = server._read_resource_checked(
            "pyrite://kbs/plain/entries", readable_kbs=None
        )
        out["mcp prompt summarize_entry"] = server._get_prompt(
            "summarize_entry", {"entry_id": "c1", "kb_name": "plain"}
        )
        out["mcp prompt find_connections"] = server._get_prompt(
            "find_connections",
            {"entry_a": "c1", "entry_b": "t1", "kb_a": "plain", "kb_b": "plain"},
        )
        out["mcp task_status"] = server._dispatch_tool(
            "task_status", {"task_id": "t1", "kb_name": "plain"}
        )

        # Writes, each from the same file.
        edited = [
            {"id": "k1", "type": "number", "value": "8"},
            {"id": "k2", "value": "3"},
        ]
        cases: list[tuple[str, Any]] = [
            (
                "mcp whole claims",
                lambda: server._dispatch_tool(
                    "kb_update", {"kb_name": "plain", "entry_id": "c1", "claims": edited}
                ),
            ),
            (
                "cli whole claims",
                lambda: _cli(
                    world, "update", "c1", "-k", "plain", "-f", "claims=" + json.dumps(edited)
                ),  # fmt: skip
            ),
            (
                "rest whole claims",
                lambda: _rest(
                    world.client.patch(
                        "/api/entries/c1",
                        json={"kb": "plain", "field": "claims", "op": "set", "value": edited},
                    )
                ),
            ),
            (
                "mcp remove by key",
                lambda: server._dispatch_tool(
                    "kb_update",
                    {"kb_name": "plain", "entry_id": "c1", "remove": {"claims": {"id": "k1"}}},
                ),
            ),
            (
                "cli remove by key",
                lambda: _cli(
                    world, "update", "c1", "-k", "plain", "--remove", 'claims={"id": "k1"}'
                ),  # fmt: skip
            ),
            (
                "rest remove by key",
                lambda: _rest(
                    world.client.patch(
                        "/api/entries/c1",
                        json={
                            "kb": "plain",
                            "field": "claims",
                            "op": "remove",
                            "value": {"id": "k1"},
                        },
                    )
                ),
            ),  # fmt: skip
            (
                "cli remove whole item",
                lambda: _cli(
                    world,
                    "update",
                    "c1",
                    "-k",
                    "plain",
                    "--remove",
                    'claims={"id": "k2", "value": "3"}',
                ),  # fmt: skip
            ),
            (
                "cli remove source by url",
                lambda: _cli(
                    world,
                    "update",
                    "c1",
                    "-k",
                    "plain",
                    "--remove",
                    'sources={"url": "https://example.org/a"}',
                ),  # fmt: skip
            ),
            (
                "cli set sources",
                lambda: _cli(world, "update", "c1", "-k", "plain", "-f", "sources=[]"),
            ),
            (
                "cli unset a source",
                lambda: _cli(world, "update", "c1", "-k", "plain", "--unset", "sources[0]"),
            ),
            (
                "mcp set sources",
                lambda: server._dispatch_tool(
                    "kb_update", {"kb_name": "plain", "entry_id": "c1", "sources": []}
                ),
            ),
            (
                "mcp unset a source",
                lambda: server._dispatch_tool(
                    "kb_update", {"kb_name": "plain", "entry_id": "c1", "unset": ["sources[0]"]}
                ),
            ),
            (
                "rest set sources",
                lambda: _rest(
                    world.client.patch(
                        "/api/entries/c1",
                        json={"kb": "plain", "field": "sources", "op": "set", "value": []},
                    )
                ),
            ),
            (
                "rest unset a source",
                lambda: _rest(
                    world.client.patch(
                        "/api/entries/c1",
                        json={"kb": "plain", "field": "sources[0]", "op": "unset"},
                    )
                ),
            ),
            (
                "mcp echo of kb_get",
                lambda: server._dispatch_tool(
                    "kb_update", {**out["mcp kb_get"]["entry"], "entry_id": "c1"}
                ),
            ),
            (
                "mcp custom omitted key",
                lambda: server._dispatch_tool(
                    "kb_update", {"kb_name": "plain", "entry_id": "c1", "omitted": ["x"]}
                ),
            ),
        ]
        for name, call in cases:
            reset()
            out[name] = {"answer": call(), "file": file()}
    finally:
        world.close()
    return _normal(out, str(tmp_path))


@pytest.mark.control(reason="the opt-in invariant: its golden was made on dev")
def test_a_kb_with_no_meta_fields_answers_as_dev(tmp_path):
    got = _run(tmp_path)
    if REGENERATE:
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        pytest.skip("golden regenerated")
    want = json.loads(GOLDEN.read_text())
    assert got.keys() == want.keys()
    for key in want:
        assert got[key] == want[key], key
