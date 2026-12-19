"""An update the index cannot store is refused before the file is written (#1584).

``importance`` is the entry row's one INTEGER column and SQLite's INTEGER is 64 bits.
A file that holds a whole number outside ``-2**63 .. 2**63 - 1`` is skipped by
``pyrite index sync`` (named as malformed). Before this change an *update* of it
rewrote the file, then the index upsert raised ``OverflowError`` and the command
answered ``NO_OUTCOME`` ("what the command did is unknown") with the file changed.

The maintainer's decision (2026-11-17) is to refuse before writing: the update answers
``VALIDATION_FAILED`` with a message that names the field, and the file's bytes are
the bytes it held. The same on every surface that goes through ``KBService.update_entry``:
CLI ``pyrite update``, MCP ``kb_update`` and REST ``PUT`` / ``PATCH /api/entries/{id}``.
The bound is ``ROW_COUNT_MAX`` (``pyrite/arguments.py``); the index's column types do not
change, and a value at the bound is still stored.
"""

from __future__ import annotations

import pytest

from pyrite.arguments import ROW_COUNT_MAX
from pyrite.config import KBConfig

KB = "big"
SURFACES = ["cli", "mcp", "rest_put", "rest_patch"]
TOO_BIG = [ROW_COUNT_MAX + 1, -ROW_COUNT_MAX - 2, 123456789012345678901234567890]
AT_THE_BOUND = [ROW_COUNT_MAX, -ROW_COUNT_MAX - 1]


def _file(importance: int) -> str:
    return f"---\nid: seed\ntype: note\ntitle: seed\nimportance: {importance}\n---\n\nBody.\n"


@pytest.fixture
def world(tmp_path):
    from tests._world import build_world

    w = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name=KB, path=tmp_path / "big-kb", kb_type="generic")],
        rest=True,
    )
    try:
        yield w
    finally:
        w.close()


def _update_body(world, surface: str) -> dict:
    """The answer of an update of the body only (the field that is too big is not named)."""
    import json

    if surface == "cli":
        res = world.cli("update", "seed", "-k", KB, "-b", "changed", "--format", "json")
        body = json.loads(res.output)
        body.setdefault("ok", res.exit_code == 0)
        return body
    if surface == "mcp":
        return world.mcp()._dispatch_tool(
            "kb_update", {"kb_name": KB, "entry_id": "seed", "body": "changed"}
        )
    if surface == "rest_put":
        response = world.client.put("/api/entries/seed", json={"kb": KB, "body": "changed"})
    else:
        response = world.client.patch(
            "/api/entries/seed", json={"kb": KB, "field": "body", "value": "changed"}
        )
    if response.status_code == 200:
        return {"ok": True}
    detail = response.json()["detail"]
    return {"error_code": detail["code"], "error": detail.get("message") or str(detail)}


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("value", TOO_BIG, ids=lambda v: f"{v:.3e}")
def test_an_update_of_an_entry_the_index_cannot_store_changes_nothing(world, surface, value):
    path = world.add_entry(KB, _file(value))
    before = path.read_bytes()
    res = _update_body(world, surface)
    assert res.get("error_code") == "VALIDATION_FAILED", res
    assert "importance" in str(res.get("error")), res
    assert path.read_bytes() == before, "the file was written although the update was refused"
    index_row = world.cli("get", "seed", "-k", KB, "--format", "json")
    assert "changed" not in index_row.output


@pytest.mark.parametrize("value", AT_THE_BOUND, ids=lambda v: str(v))
def test_an_integer_at_the_bound_is_still_stored(world, value):
    path = world.add_entry(KB, _file(value))
    res = _update_body(world, "mcp")
    assert res.get("updated"), res
    assert "changed" in path.read_text()
    assert f"importance: {value}" in path.read_text()


def test_the_message_names_the_field_and_the_bound(world):
    world.add_entry(KB, _file(ROW_COUNT_MAX + 1))
    res = _update_body(world, "mcp")
    assert "importance" in res["error"]
    assert str(ROW_COUNT_MAX) in res["error"]
