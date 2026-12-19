"""Nothing under `.kb/` is served except a ledger inside its entry's read (#2569).

ADR-0055 3a.7: a ledger is served only as part of its entry's read, rebuilt
under ``kb_meta``, never as a file. A marker string planted in a ledger's note
and in other files under ``.kb/`` (a ``.md`` among them, which a walk that
did not skip ``.kb/`` would index) must not appear in any REST or MCP answer.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

MARKER = "zq-ledger-marker-7731"

ENTRY = "---\nid: river-survey\ntype: note\ntitle: River survey\n---\nThe river rose.\n"
LEDGER = (
    '{"id":"r-1","ts":"2026-02-01T09:00:00Z","author":"a","kind":"note",'
    f'"target":"entry","note":"{MARKER}"}}\n'
)


def _kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    (kb / ".kb" / "meta").mkdir(parents=True)
    (kb / "kb.yaml").write_text("name: kb\ntypes:\n  note:\n    meta_fields: [revision_log]\n")
    (kb / "river-survey.md").write_text(ENTRY)
    (kb / ".kb" / "meta" / "river-survey.jsonl").write_text(LEDGER)
    (kb / ".kb" / "secret.txt").write_text(MARKER)
    (kb / ".kb" / "secret.md").write_text(f"---\nid: secret\ntitle: {MARKER}\n---\n{MARKER}\n")
    return kb


@pytest.mark.control(reason="no route serves .kb/ before this change either; pinned so none does")
def test_no_file_under_dot_kb_is_reachable_over_rest_or_mcp(tmp_path):
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=_kb(tmp_path))])
    answers: list[str] = []
    try:
        world.cli("index", "sync", "-k", "kb", "--no-embed")
        for path in (
            "/.kb/secret.txt",
            "/.kb/meta/river-survey.jsonl",
            "/kb/.kb/secret.txt",
            "/api/entries/secret",
            "/api/entries/.kb%2Fsecret",
            "/api/entries/river-survey.jsonl",
            "/api/entries",
        ):
            answers.append(world.client.get(path, params={"kb": "kb"}).text)
        mcp = world.mcp()
        for tool, args in (
            ("kb_get", {"kb_name": "kb", "entry_id": "secret"}),
            ("kb_get", {"kb_name": "kb", "entry_id": ".kb/meta/river-survey"}),
            ("kb_list_entries", {"kb_name": "kb"}),
        ):
            answers.append(json.dumps(mcp._dispatch_tool(tool, args), default=str))
        for uri in (
            "pyrite://entries/secret",
            "pyrite://kbs/kb/entries/secret",
            "pyrite://kbs/kb/entries/.kb/meta/river-survey",
            "pyrite://kbs/kb/entries",
        ):
            try:
                answers.append(json.dumps(mcp._read_resource_checked(uri, readable_kbs=None)))
            except Exception as exc:  # a refusal is an answer too
                answers.append(str(exc))
        # A search echoes its query, so it is judged by what it found.
        rest_hits = world.client.get("/api/search", params={"q": MARKER, "kb": "kb"}).json()
        mcp_hits = mcp._dispatch_tool("kb_search", {"query": MARKER, "kb_name": "kb"})
    finally:
        world.close()
    assert not [a for a in answers if MARKER in a]
    assert rest_hits.get("results", rest_hits.get("entries")) == []
    assert mcp_hits["results"] == []


def test_the_ledger_is_served_as_its_entrys_rebuilt_meta(tmp_path):
    """The one way out: the entry's own read, rebuilt, its note in
    ``records`` (history) -- never the file's bytes."""
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="kb", path=_kb(tmp_path))])
    try:
        world.cli("index", "sync", "-k", "kb", "--no-embed")
        read = world.client.get("/api/entries/river-survey", params={"kb": "kb"}).json()
    finally:
        world.close()
    assert read["kb_meta"]["ledger"] == {"name": "river-survey.jsonl", "read": True}
    assert LEDGER not in json.dumps(read)
