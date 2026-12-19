"""Batch reads report unloadable files under ``unreadable``, never ``not_found`` (#1854).

ADR-0042 decision 8a point 5: a file whose declared type cannot load it is
never presented as missing on a read of that file. Across REST
(``POST /api/entries/batch``), MCP (``kb_batch_read``), and CLI
(``pyrite batch-read``), any requested ID absent from the index is checked once
through the single-read seam (``KBService._read_entry``):

- An unloadable file moves from ``not_found`` to ``unreadable`` with
  ``{"entry_id", "kb_name", "code": "ENTRY_UNREADABLE", "message"}``.
- A truly absent ID stays in ``not_found``.
- An ID in a KB the caller cannot read stays in ``not_found`` (scoping runs
  before the lookup, so existence and loader errors are never revealed).
- When no entry is unreadable, the ``unreadable`` key is omitted so responses
  remain byte-identical to before.
- CLI ``batch-read`` counts unreadable IDs as failed for ``exit_unless_whole``
  (exit 3 on partial, exit 1 when none loaded) and prints a one-line note per
  unreadable ID in rich mode.
"""

from __future__ import annotations

import contextlib
import json

import pytest

from pyrite.config import AuthConfig, KBConfig
from pyrite.exceptions import OUTSIDE_TEXT_WITHHELD
from pyrite.utils.errors import PARTIAL_EXIT
from tests.auth_seed import SESSION_COOKIE, seed_user, sign_in
from tests.test_loader_failure_keeps_the_type import FILES, UNLOADABLE
from tests.test_unmodellable_frontmatter_grid import (
    ID as UNMODELLABLE_ID,
    SHAPES as UNMODELLABLE_SHAPES,
)

UNLOADABLE_SHAPES: dict[str, tuple[str, str]] = {
    **{name: (FILES[name][0], FILES[name][1]) for name in UNLOADABLE},
    "unisolated": (
        "---\ntype: backlog_item\nid: bad\ntitle: [a, b]\nstatus: open\n---\n\nBody.\n",
        "bad",
    ),
}

GOOD_TEXT = "---\ntype: backlog_item\nid: good\ntitle: Good Item\nstatus: open\n---\n\nGood body.\n"


@pytest.fixture
def make_world(tmp_path):
    from tests._world import build_world

    stack = contextlib.ExitStack()
    count = {"n": 0}

    def make(
        kbs_files: dict[str, dict[str, str]],
        *,
        private_kbs: set[str] = frozenset(),
        auth_enabled: bool = False,
    ):
        count["n"] += 1
        kb_configs = []
        for kb_name, files in kbs_files.items():
            kb_dir = tmp_path / f"kb_{count['n']}_{kb_name}"
            kb_dir.mkdir(parents=True, exist_ok=True)
            for rel, text in files.items():
                target = kb_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            kb_configs.append(
                KBConfig(
                    name=kb_name,
                    path=kb_dir,
                    kb_type="software",
                    default_role="none" if kb_name in private_kbs else None,
                )
            )
        kwargs = (
            {"settings": {"auth": AuthConfig(enabled=True, allow_registration=True)}}
            if auth_enabled
            else {}
        )
        w = build_world(tmp_path / f"w{count['n']}", kbs=kb_configs, **kwargs)
        stack.callback(w.close)
        stack.enter_context(w.pointed())
        return w

    with stack:
        yield make


def _rest_batch(world, specs: list[tuple[str, str]]):
    resp = world.client.post(
        "/api/entries/batch",
        json={"entries": [{"entry_id": eid, "kb_name": kb} for eid, kb in specs]},
    )
    assert resp.status_code == 200, resp.text
    return resp.json(), 0


def _mcp_batch(world, specs: list[tuple[str, str]]):
    res = world.mcp()._dispatch_tool(
        "kb_batch_read",
        {"entries": [{"entry_id": eid, "kb_name": kb} for eid, kb in specs]},
    )
    assert "entries" in res, res
    return res, 0


def _cli_batch(world, specs: list[tuple[str, str]]):
    args = [f"{kb}:{eid}" for eid, kb in specs]
    result = world.cli("batch-read", *args, "--format", "json")
    return json.loads(result.stdout), result.exit_code


SURFACES = {"rest": _rest_batch, "mcp": _mcp_batch, "cli": _cli_batch}


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("shape", sorted(UNLOADABLE_SHAPES))
def test_batch_read_lists_unloadable_file_under_unreadable_not_not_found(
    make_world, shape, surface
):
    bad_text, bad_id = UNLOADABLE_SHAPES[shape]
    world = make_world({"sw": {"items/good.md": GOOD_TEXT, "items/bad.md": bad_text}})

    data, exit_code = SURFACES[surface](world, [("good", "sw"), (bad_id, "sw"), ("missing", "sw")])

    assert [e["id"] for e in data["entries"]] == ["good"]
    assert data["found"] == 1
    assert data["not_found"] == [{"entry_id": "missing", "kb_name": "sw"}]

    assert "unreadable" in data, data
    assert len(data["unreadable"]) == 1, data["unreadable"]
    item = data["unreadable"][0]
    assert item["entry_id"] == bad_id
    assert item["kb_name"] == "sw"
    assert item["code"] == "ENTRY_UNREADABLE"
    assert "items/bad.md" in item["message"]
    assert str(world.kb_path("sw")) not in item["message"]

    if surface == "rest":
        # Network caller receives withheld text for non-PyriteError loader messages.
        assert (
            OUTSIDE_TEXT_WITHHELD in item["message"] or "title must be a string" in item["message"]
        )
    if surface == "cli":
        assert exit_code == PARTIAL_EXIT


@pytest.mark.control(reason="batches without unloadable entries must stay byte-identical on dev")
@pytest.mark.parametrize("surface", SURFACES)
def test_batch_read_omits_unreadable_key_when_none_unreadable(make_world, surface):
    world = make_world({"sw": {"items/good.md": GOOD_TEXT}})

    data, exit_code = SURFACES[surface](world, [("good", "sw"), ("missing", "sw")])

    assert "unreadable" not in data, data
    assert data["found"] == 1
    assert data["not_found"] == [{"entry_id": "missing", "kb_name": "sw"}]
    if surface == "cli":
        assert exit_code == PARTIAL_EXIT


@pytest.mark.control(reason="unreadable-KB entries must stay hidden in not_found")
@pytest.mark.parametrize("shape", sorted(UNLOADABLE_SHAPES))
def test_mcp_batch_read_hides_unloadable_entry_in_unreadable_kb(make_world, shape):
    bad_text, bad_id = UNLOADABLE_SHAPES[shape]
    world = make_world(
        {"pub": {"items/good.md": GOOD_TEXT}, "priv": {"items/bad.md": bad_text}},
        private_kbs={"priv"},
    )

    res = world.mcp()._dispatch_tool(
        "kb_batch_read",
        {
            "entries": [
                {"entry_id": "good", "kb_name": "pub"},
                {"entry_id": bad_id, "kb_name": "priv"},
            ]
        },
        readable_kbs={"pub"},
    )

    assert "unreadable" not in res, res
    assert res["found"] == 1
    assert res["not_found"] == [{"entry_id": bad_id, "kb_name": "priv"}]


@pytest.mark.control(reason="unreadable-KB entries must stay hidden in not_found over REST")
@pytest.mark.parametrize("shape", sorted(UNLOADABLE_SHAPES))
def test_rest_batch_read_hides_unloadable_entry_in_unreadable_kb(make_world, shape):
    bad_text, bad_id = UNLOADABLE_SHAPES[shape]
    world = make_world(
        {"pub": {"items/good.md": GOOD_TEXT}, "priv": {"items/bad.md": bad_text}},
        private_kbs={"priv"},
        auth_enabled=True,
    )

    seed_user(world.db, "reader", role="read")
    token = sign_in(world.app, "reader")

    resp = world.client.post(
        "/api/entries/batch",
        json={
            "entries": [
                {"entry_id": "good", "kb_name": "pub"},
                {"entry_id": bad_id, "kb_name": "priv"},
            ]
        },
        cookies={SESSION_COOKIE: token},
    )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "unreadable" not in data, data
    assert data["found"] == 1
    assert data["not_found"] == [{"entry_id": bad_id, "kb_name": "priv"}]


@pytest.mark.parametrize("fmt", ["json", "rich"])
def test_cli_batch_read_exits_nonzero_when_only_unreadable_requested(make_world, fmt):
    bad_text, bad_id = UNLOADABLE_SHAPES["inf"]
    world = make_world({"sw": {"items/bad.md": bad_text}})

    result = world.cli("batch-read", f"sw:{bad_id}", "--format", fmt)

    assert result.exit_code == 1, result.output
    if fmt == "json":
        data = json.loads(result.stdout)
        assert data["found"] == 0
        assert data["not_found"] == []
        assert [u["entry_id"] for u in data["unreadable"]] == [bad_id]
    else:
        assert "Unreadable" in result.output
        assert f"sw:{bad_id}" in result.output


def test_cli_batch_read_rich_prints_unreadable_note_and_exits_partial(make_world):
    bad_text, bad_id = UNLOADABLE_SHAPES["bad-int"]
    world = make_world({"sw": {"items/good.md": GOOD_TEXT, "items/bad.md": bad_text}})

    result = world.cli("batch-read", "sw:good", f"sw:{bad_id}", "--format", "rich")

    assert result.exit_code == PARTIAL_EXIT, result.output
    assert "Good Item" in result.output
    assert "Unreadable" in result.output
    assert f"sw:{bad_id}" in result.output
    assert "Not found" not in result.output


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("shape", ["duplicate-key", "non-mapping-root"])
def test_batch_read_lists_unmodellable_file_under_unreadable_without_failing_batch(
    make_world, shape, surface
):
    """A #760 unparseable file (`ENTRY_UNREADABLE` since #777 / 2026-10-23 decision)
    never fails the whole batch: good entries still come back and the bad file is
    reported under `unreadable` with `code: 'ENTRY_UNREADABLE'` and its reason."""
    bad_text, _line, reason_words = UNMODELLABLE_SHAPES[shape]
    world = make_world(
        {"sw": {"items/good.md": GOOD_TEXT, f"items/{UNMODELLABLE_ID}.md": bad_text}}
    )

    data, exit_code = SURFACES[surface](
        world, [("good", "sw"), (UNMODELLABLE_ID, "sw"), ("missing", "sw")]
    )

    assert [e["id"] for e in data["entries"]] == ["good"]
    assert data["found"] == 1
    assert data["not_found"] == [{"entry_id": "missing", "kb_name": "sw"}]

    assert "unreadable" in data, data
    assert len(data["unreadable"]) == 1, data["unreadable"]
    item = data["unreadable"][0]
    assert item["entry_id"] == UNMODELLABLE_ID
    assert item["kb_name"] == "sw"
    assert item["code"] == "ENTRY_UNREADABLE"
    assert reason_words in item["message"].lower()
    assert str(world.kb_path("sw")) not in item["message"]
    if surface == "cli":
        assert exit_code == PARTIAL_EXIT
