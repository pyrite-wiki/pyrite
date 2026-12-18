"""MCP kb_create, kb_update and kb_bulk_create refuse undeclared top-level arguments (#1522).

Maintainer decision (2026-11-22), Option A: on MCP write calls whose top-level
namespace shares tool arguments and entry fields (`kb_create`, `kb_update`,
`kb_bulk_create` items), any top-level key that is neither a tool control key
nor a field declared by the resolved entry type (core, plugin, or `kb.yaml`,
at any declared alias) is refused with `VALIDATION_FAILED`, `#1758`-shaped
`errors` rows (`rule: "unknown_field"`, `did_you_mean` pointing at the nearest
declared field or `metadata`), and a suggestion naming top-level keys when a
caller sends mapping-valued `fields`/`properties`/`frontmatter`. Nothing is
written. Custom fields belong under `metadata`.

Controls: CLI `-f stray=x`, REST `metadata: {stray: x}`, declared fields at top
level, declared aliases (`event` `participants` -> `actors`), `metadata`-wrapped
custom keys, and `kb_get` echo round-trips are unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

KB = "plain"
SW_KB = "sw"
CUSTOM_KB = "custom"
INV_KB = "inv"


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*.md")) if p.is_file()
    }


def _make_world(tmp_path: Path, *, rest: bool = False):
    root = tmp_path / "home"
    kbs_root = tmp_path / "kbs"
    plain_dir = kbs_root / KB
    sw_dir = kbs_root / SW_KB
    custom_dir = kbs_root / CUSTOM_KB
    inv_dir = kbs_root / INV_KB
    for d in (plain_dir, sw_dir, custom_dir, inv_dir):
        d.mkdir(parents=True)

    # Custom KB declaring a custom type with a kb.yaml field (`prep_time`) and alias.
    (custom_dir / "kb.yaml").write_text(
        "name: custom\n"
        "types:\n"
        "  recipe:\n"
        "    subdirectory: recipes\n"
        "    fields:\n"
        "      prep_time:\n"
        "        type: integer\n"
        "    field_aliases:\n"
        "      cook_minutes: prep_time\n"
        "  note:\n"
        "    subdirectory: notes\n",
        encoding="utf-8",
    )
    # Journalism-investigation KB: `event` maps to `investigation_event`.
    (inv_dir / "kb.yaml").write_text(
        "name: inv\n"
        "types:\n"
        "  investigation_event:\n"
        "    subdirectory: events\n"
        "    fields:\n"
        "      verification_status:\n"
        "        type: string\n",
        encoding="utf-8",
    )

    kbs = [
        KBConfig(name=KB, path=plain_dir, kb_type="generic"),
        KBConfig(name=SW_KB, path=sw_dir, kb_type="software"),
        KBConfig(name=CUSTOM_KB, path=custom_dir, kb_type="generic"),
        KBConfig(name=INV_KB, path=inv_dir, kb_type="journalism-investigation"),
    ]
    return build_world(root, kbs=kbs, rest=rest)


def _assert_unknown_refused(
    result: dict,
    key: str,
    *,
    expected_dym: list[str] | None = None,
    expect_top_level_hint: bool = False,
    bulk_item: bool = False,
) -> None:
    assert result.get("error_code") == "VALIDATION_FAILED", result
    if bulk_item:
        assert result.get("created") is False, result
    else:
        assert result.get("retryable") is False, result
    assert key in result.get("error", ""), result
    rows = {r["field"]: r for r in result.get("errors", [])}
    assert key in rows, result
    row = rows[key]
    assert row["rule"] == "unknown_field", row
    if expected_dym is not None:
        assert row.get("did_you_mean") == expected_dym, row
    else:
        assert row.get("did_you_mean"), row
    hint_text = row.get("message", "") if bulk_item else result.get("suggestion", "")
    assert hint_text, result
    if expect_top_level_hint:
        assert "top-level" in hint_text.lower() or "top level" in hint_text.lower(), hint_text
        assert "metadata" in hint_text.lower(), hint_text


@pytest.mark.parametrize(
    ("bad_key", "bad_val", "expect_top_level_hint"),
    [
        ("fields", {"importance": 5, "stray": "x"}, True),
        ("properties", {"stray": "x"}, True),
        ("frontmatter", {"stray": "x"}, True),
        ("stray", "x", False),
        ("favorite_color", "red", False),
    ],
)
def test_kb_create_refuses_undeclared_top_level_keys(
    tmp_path: Path, bad_key: str, bad_val: object, expect_top_level_hint: bool
):
    world = _make_world(tmp_path)
    try:
        before = _snapshot(world.kb_path(KB))
        res = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": KB,
                "entry_type": "note",
                "title": f"Probe {bad_key}",
                bad_key: bad_val,
            },
        )
        _assert_unknown_refused(
            res,
            bad_key,
            expected_dym=["metadata"],
            expect_top_level_hint=expect_top_level_hint,
        )
        assert _snapshot(world.kb_path(KB)) == before
    finally:
        world.close()


def test_kb_create_event_refuses_fields_map(tmp_path: Path):
    """The report's event shape: `fields` on an event is refused and writes nothing."""
    world = _make_world(tmp_path)
    try:
        before = _snapshot(world.kb_path(KB))
        res = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": KB,
                "entry_type": "event",
                "title": "Probe event",
                "date": "2026-11-16",
                "fields": {"importance": 5, "stray": "x"},
            },
        )
        _assert_unknown_refused(
            res, "fields", expected_dym=["metadata"], expect_top_level_hint=True
        )
        assert _snapshot(world.kb_path(KB)) == before
    finally:
        world.close()


@pytest.mark.parametrize(
    ("bad_key", "bad_val", "expect_top_level_hint"),
    [
        ("fields", {"a": 1}, True),
        ("properties", {"a": 1}, True),
        ("frontmatter", {"a": 1}, True),
        ("bogus_arg", 1, False),
    ],
)
def test_kb_update_refuses_undeclared_top_level_keys_leaving_file_unchanged(
    tmp_path: Path, bad_key: str, bad_val: object, expect_top_level_hint: bool
):
    world = _make_world(tmp_path)
    try:
        created = world.mcp()._dispatch_tool(
            "kb_create", {"kb_name": KB, "entry_type": "note", "title": "Update Target"}
        )
        assert created.get("created") is True, created
        before = _snapshot(world.kb_path(KB))

        res = world.mcp()._dispatch_tool(
            "kb_update",
            {"kb_name": KB, "entry_id": created["entry_id"], bad_key: bad_val},
        )
        _assert_unknown_refused(
            res,
            bad_key,
            expected_dym=["metadata"],
            expect_top_level_hint=expect_top_level_hint,
        )
        assert _snapshot(world.kb_path(KB)) == before
    finally:
        world.close()


def test_kb_bulk_create_refuses_bad_item_and_creates_valid_siblings_in_order(tmp_path: Path):
    world = _make_world(tmp_path)
    try:
        res = world.mcp()._dispatch_tool(
            "kb_bulk_create",
            {
                "kb_name": KB,
                "entries": [
                    {"entry_type": "note", "title": "First Valid", "importance": 7},
                    {
                        "entry_type": "note",
                        "title": "Bad Middle",
                        "fields": {"stray": "x"},
                    },
                    {
                        "entry_type": "note",
                        "title": "Third Valid",
                        "metadata": {"stray": "kept"},
                    },
                ],
            },
        )
        assert res["total"] == 3, res
        assert res["created"] == 2, res
        assert res["failed"] == 1, res
        r0, r1, r2 = res["results"]
        assert r0["created"] is True and r0["entry_id"] == "first-valid"
        assert r1["created"] is False
        _assert_unknown_refused(
            r1, "fields", expected_dym=["metadata"], expect_top_level_hint=True, bulk_item=True
        )
        assert r2["created"] is True and r2["entry_id"] == "third-valid"
        assert not (world.kb_path(KB) / "bad-middle.md").exists()
    finally:
        world.close()


def test_near_miss_points_to_nearest_declared_field_across_all_three_tools(tmp_path: Path):
    """`stauts` on a software KB `backlog_item` points `did_you_mean` at `status`."""
    world = _make_world(tmp_path)
    try:
        # kb_create near miss
        c_res = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": SW_KB,
                "entry_type": "backlog_item",
                "title": "Near Miss Item",
                "kind": "bug",
                "priority": "medium",
                "stauts": "proposed",
            },
        )
        _assert_unknown_refused(c_res, "stauts", expected_dym=["status"])

        # kb_bulk_create near miss
        b_res = world.mcp()._dispatch_tool(
            "kb_bulk_create",
            {
                "kb_name": SW_KB,
                "entries": [
                    {
                        "entry_type": "backlog_item",
                        "title": "Bulk Near Miss",
                        "kind": "bug",
                        "priority": "medium",
                        "stauts": "proposed",
                    }
                ],
            },
        )
        assert b_res["failed"] == 1
        _assert_unknown_refused(
            b_res["results"][0], "stauts", expected_dym=["status"], bulk_item=True
        )

        # Create a valid backlog_item, then send `stauts` via kb_update
        valid = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": SW_KB,
                "entry_type": "backlog_item",
                "title": "Valid Item",
                "kind": "bug",
                "priority": "medium",
            },
        )
        assert valid.get("created") is True, valid
        u_res = world.mcp()._dispatch_tool(
            "kb_update",
            {
                "kb_name": SW_KB,
                "entry_id": valid["entry_id"],
                "stauts": "in_progress",
            },
        )
        _assert_unknown_refused(u_res, "stauts", expected_dym=["status"])
    finally:
        world.close()


def test_declared_fields_aliases_kb_yaml_mappings_metadata_and_managed_fields(tmp_path: Path):
    """Regimes: declared core/plugin/kb.yaml fields, aliases, type mapping,
    allow_undeclared, metadata-wrapped custom keys, and managed-field refusal."""
    world = _make_world(tmp_path)
    try:
        # 1. Core alias (`participants` -> `actors` on event) works on create & update.
        ev = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": KB,
                "entry_type": "event",
                "title": "Launch Event",
                "date": "2026-12-01",
                "participants": ["Alice"],
                "metadata": {"custom_tag": "ok"},
            },
        )
        assert ev.get("created") is True, ev
        ev_upd = world.mcp()._dispatch_tool(
            "kb_update",
            {
                "kb_name": KB,
                "entry_id": ev["entry_id"],
                "participants": ["Alice", "Bob"],
                "metadata": {"custom_tag": "updated"},
            },
        )
        assert ev_upd.get("updated") is True, ev_upd
        ev_got = world.mcp()._dispatch_tool("kb_get", {"kb_name": KB, "entry_id": ev["entry_id"]})
        assert ev_got["entry"]["actors"] == ["Alice", "Bob"]
        assert ev_got["entry"]["metadata"]["custom_tag"] == "updated"

        # 2. kb.yaml declared field and alias (`prep_time` / `cook_minutes` on `recipe`).
        rec = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": CUSTOM_KB,
                "entry_type": "recipe",
                "title": "Soup",
                "cook_minutes": 15,
            },
        )
        assert rec.get("created") is True, rec
        rec_upd = world.mcp()._dispatch_tool(
            "kb_update",
            {"kb_name": CUSTOM_KB, "entry_id": rec["entry_id"], "prep_time": 20},
        )
        assert rec_upd.get("updated") is True, rec_upd
        rec_bad = world.mcp()._dispatch_tool(
            "kb_update",
            {"kb_name": CUSTOM_KB, "entry_id": rec["entry_id"], "undeclared_spice": "salt"},
        )
        _assert_unknown_refused(rec_bad, "undeclared_spice", expected_dym=["metadata"])

        # 3. Type mapping (`event` -> `investigation_event` accepts target's fields).
        mapped = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": INV_KB,
                "entry_type": "event",
                "title": "Mapped Event",
                "date": "2026-12-02",
                "verification_status": "confirmed",
            },
        )
        assert mapped.get("created") is True, mapped
        mapped_got = world.mcp()._dispatch_tool(
            "kb_get", {"kb_name": INV_KB, "entry_id": mapped["entry_id"]}
        )
        assert mapped_got["entry"]["entry_type"] == "investigation_event", mapped_got
        assert mapped_got["entry"]["verification_status"] == "confirmed", mapped_got

        # 4. allow_undeclared type: base fields & metadata work, undeclared top-level refused.
        undecl_bad = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": CUSTOM_KB,
                "entry_type": "widget",
                "title": "Widget Bad",
                "allow_undeclared": True,
                "cog_count": 4,
            },
        )
        _assert_unknown_refused(undecl_bad, "cog_count", expected_dym=["metadata"])

        undecl_ok = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": CUSTOM_KB,
                "entry_type": "widget",
                "title": "Widget Ok",
                "allow_undeclared": True,
                "metadata": {"cog_count": 4},
            },
        )
        assert undecl_ok.get("created") is True, undecl_ok

        # 5. Managed field (`status_change_log` on task) keeps its #1010 managed refusal, not unknown_field.
        managed_res = world.mcp()._dispatch_tool(
            "kb_create",
            {
                "kb_name": KB,
                "entry_type": "task",
                "title": "Managed Field Test",
                "status_change_log": [{"status": "done"}],
            },
        )
        assert managed_res.get("error_code") == "VALIDATION_FAILED", managed_res
        assert not any(r.get("rule") == "unknown_field" for r in managed_res.get("errors", [])), (
            managed_res
        )
    finally:
        world.close()


@pytest.mark.parametrize("via_bulk", [False, True], ids=["kb_create", "kb_bulk_create"])
def test_create_accepts_top_level_links_and_sources(tmp_path: Path, via_bulk: bool):
    """Top-level `links` and `sources` are a new entry's own content (not managed on create)."""
    world = _make_world(tmp_path)
    try:
        target = world.mcp()._dispatch_tool(
            "kb_create", {"kb_name": KB, "entry_type": "note", "title": "Link Target"}
        )
        assert target.get("created") is True, target

        spec = {
            "entry_type": "note",
            "title": "With Links And Sources",
            "links": [{"target": target["entry_id"], "relation": "related_to"}],
            "sources": [{"title": "Reference Doc", "url": "https://example.com/doc"}],
        }
        if via_bulk:
            res = world.mcp()._dispatch_tool("kb_bulk_create", {"kb_name": KB, "entries": [spec]})
            assert res.get("created") == 1, res
            entry_id = res["results"][0]["entry_id"]
        else:
            res = world.mcp()._dispatch_tool("kb_create", {"kb_name": KB, **spec})
            assert res.get("created") is True, res
            entry_id = res["entry_id"]

        got = world.mcp()._dispatch_tool("kb_get", {"kb_name": KB, "entry_id": entry_id})
        entry = got["entry"]
        assert any(
            lnk.get("target_id") == target["entry_id"] or lnk.get("target") == target["entry_id"]
            for lnk in (entry.get("links") or entry.get("outlinks") or [])
        ), entry
        assert any(
            src.get("title") == "Reference Doc" and src.get("url") == "https://example.com/doc"
            for src in (entry.get("sources") or [])
        ), entry
    finally:
        world.close()


@pytest.mark.control(reason="CLI -f and REST metadata custom fields stay unchanged")
def test_cli_and_rest_custom_fields_unchanged(tmp_path: Path):
    world = _make_world(tmp_path, rest=True)
    try:
        # CLI create -f stray=x
        cli_res = world.cli(
            "create", "-k", KB, "-t", "note", "--title", "CLI Custom", "-f", "stray=x"
        )
        assert cli_res.exit_code == 0, cli_res.output
        cli_data = json.loads(cli_res.stdout)
        cli_id = cli_data.get("id") or cli_data["entry_id"]
        got_cli = world.mcp()._dispatch_tool("kb_get", {"kb_name": KB, "entry_id": cli_id})
        assert got_cli["entry"]["metadata"]["stray"] == "x"

        # REST POST with metadata: {stray: x}
        rest_res = world.client.post(
            "/api/entries",
            json={
                "kb": KB,
                "entry_type": "note",
                "title": "REST Custom",
                "metadata": {"stray": "x"},
            },
        )
        assert rest_res.status_code in (200, 201), rest_res.text
        rest_id = rest_res.json()["id"]
        got_rest = world.mcp()._dispatch_tool("kb_get", {"kb_name": KB, "entry_id": rest_id})
        assert got_rest["entry"]["metadata"]["stray"] == "x"
    finally:
        world.close()


# -- queue-ejection fix: a declared spelling is not undeclared, and the write's
# own refusals answer first (dev pins these in
# tests/test_metadata_is_a_spelling_not_a_field.py and
# tests/test_importance_range_on_every_type.py; these pin the #1522 side) --------


@pytest.mark.control(
    reason="dev has no #1522 refusal, so this passes there; it pins that the refusal does not "
    "pre-empt it, and failed against this PR's previous head (a9ea973 + dev)"
)
@pytest.mark.parametrize("tool", ["kb_create", "kb_update"])
def test_a_dotted_metadata_path_is_a_declared_spelling(tmp_path: Path, tool: str):
    """`metadata.k` at the top level is the envelope's dotted spelling: the
    caller marked `k` custom, so it is written, not refused as unknown."""
    world = _make_world(tmp_path)
    try:
        mcp = world.mcp()
        if tool == "kb_create":
            res = mcp._dispatch_tool(
                "kb_create",
                {"kb_name": KB, "entry_type": "note", "title": "Dotted", "metadata.mood": "calm"},
            )
            assert res.get("created") is True, res
            entry_id = res["entry_id"]
        else:
            made = mcp._dispatch_tool(
                "kb_create", {"kb_name": KB, "entry_type": "note", "title": "Dotted"}
            )
            entry_id = made["entry_id"]
            res = mcp._dispatch_tool(
                "kb_update", {"kb_name": KB, "entry_id": entry_id, "metadata.mood": "calm"}
            )
            assert res.get("updated") is True, res
        text = next(world.kb_path(KB).rglob(f"{entry_id}.md")).read_text(encoding="utf-8")
        assert "mood: calm" in text, text
    finally:
        world.close()


@pytest.mark.control(
    reason="dev has no #1522 refusal, so this passes there; it pins that the refusal does not "
    "pre-empt it, and failed against this PR's previous head (a9ea973 + dev)"
)
@pytest.mark.parametrize("tool", ["kb_create", "kb_update"])
def test_a_top_level_key_also_named_under_metadata_is_one_custom_field(tmp_path: Path, tool: str):
    """`k` beside `metadata: {k: v}` with the same value names one custom
    field the caller marked custom (#720): written once, not refused."""
    world = _make_world(tmp_path)
    try:
        mcp = world.mcp()
        pair = {"mood": "calm", "metadata": {"mood": "calm"}}
        if tool == "kb_create":
            res = mcp._dispatch_tool(
                "kb_create", {"kb_name": KB, "entry_type": "note", "title": "Pair", **pair}
            )
            assert res.get("created") is True, res
            entry_id = res["entry_id"]
        else:
            made = mcp._dispatch_tool(
                "kb_create", {"kb_name": KB, "entry_type": "note", "title": "Pair"}
            )
            entry_id = made["entry_id"]
            res = mcp._dispatch_tool("kb_update", {"kb_name": KB, "entry_id": entry_id, **pair})
            assert res.get("updated") is True, res
        text = next(world.kb_path(KB).rglob(f"{entry_id}.md")).read_text(encoding="utf-8")
        assert text.count("mood: calm") == 1, text
    finally:
        world.close()


@pytest.mark.control(
    reason="#1522's refusal before the spelling rule already refused `stray.x`; this pins "
    "that the spelling rule does not open a path under an undeclared root"
)
@pytest.mark.parametrize("tool", ["kb_create", "kb_update"])
def test_a_dotted_path_under_an_undeclared_root_is_still_refused(tmp_path: Path, tool: str):
    """A path is judged by its first segment: `stray.x` is under no declared
    field and not under `metadata`, so it is refused and nothing is written."""
    world = _make_world(tmp_path)
    try:
        mcp = world.mcp()
        if tool == "kb_create":
            before = _snapshot(world.kb_path(KB))
            res = mcp._dispatch_tool(
                "kb_create",
                {"kb_name": KB, "entry_type": "note", "title": "Stray path", "stray.x": 1},
            )
        else:
            made = mcp._dispatch_tool(
                "kb_create", {"kb_name": KB, "entry_type": "note", "title": "Stray path"}
            )
            before = _snapshot(world.kb_path(KB))
            res = mcp._dispatch_tool(
                "kb_update", {"kb_name": KB, "entry_id": made["entry_id"], "stray.x": 1}
            )
        _assert_unknown_refused(res, "stray.x")
        assert _snapshot(world.kb_path(KB)) == before
    finally:
        world.close()


@pytest.mark.control(
    reason="dev has no #1522 refusal, so this passes there; it pins that the refusal does not "
    "pre-empt it, and failed against this PR's previous head (a9ea973 + dev)"
)
def test_kb_update_answers_a_double_spelling_before_an_unknown_argument(tmp_path: Path):
    """A file spelling `rank` twice refuses an update of `rank` as the double
    spelling (dev's answer), not as an unknown argument; a genuinely unknown
    key with no such refusal ahead of it is still refused as unknown."""
    world = _make_world(tmp_path)
    try:
        notes = world.kb_path(KB) / "notes"
        notes.mkdir(exist_ok=True)
        (notes / "twice.md").write_text(
            "---\nid: twice\ntitle: Twice\ntype: note\nrank: 1\nmetadata:\n  rank: 2\n---\n\nT.\n",
            encoding="utf-8",
        )
        world.index(KB)
        mcp = world.mcp()
        before = _snapshot(world.kb_path(KB))
        res = mcp._dispatch_tool("kb_update", {"kb_name": KB, "entry_id": "twice", "rank": 3})
        assert res.get("error_code") == "VALIDATION_FAILED", res
        assert "twice" in res.get("error", ""), res
        assert "Unknown argument" not in res.get("error", ""), res
        assert _snapshot(world.kb_path(KB)) == before
    finally:
        world.close()


# ---------------------------------------------------------------------------
# Round after #2601: what dev's MCP writes accept is not unknown.
# ---------------------------------------------------------------------------

_META_KB_YAML = (
    "name: meta\n"
    "types:\n"
    "  claim_note:\n"
    "    meta_fields:\n"
    "    - claims[].outcome\n"
    "    - review.verdict\n"
)


def _meta_world(tmp_path: Path, kb_yaml: str):
    kb = tmp_path / "meta"
    kb.mkdir(parents=True)
    (kb / "kb.yaml").write_text(kb_yaml, encoding="utf-8")
    (kb / "c1.md").write_text(
        "---\nid: c1\ntype: claim_note\ntitle: C\nmood: calm\n---\nBody.\n", encoding="utf-8"
    )
    world = build_world(tmp_path / "home", kbs=[KBConfig(name="meta", path=kb)])
    world.index("meta")
    return world, kb


def test_a_field_the_file_holds_is_writable_and_a_new_key_beside_it_is_refused(tmp_path: Path):
    """A key the entry's file already holds is a field a read shows at the top
    level (ADR-0051), so sending it is an edit, as on dev (#2568's invariant).
    The refusal still names a key neither the type nor the file has, and only
    that key."""
    world, kb = _meta_world(tmp_path, "name: meta\ntypes:\n  claim_note: {}\n")
    try:
        mcp = world.mcp()
        before = _snapshot(kb)
        res = mcp._dispatch_tool(
            "kb_update", {"kb_name": "meta", "entry_id": "c1", "mood": "wry", "stray": 1}
        )
        _assert_unknown_refused(res, "stray")
        assert [r["field"] for r in res["errors"]] == ["stray"], res
        assert _snapshot(kb) == before

        res = mcp._dispatch_tool("kb_update", {"kb_name": "meta", "entry_id": "c1", "mood": "wry"})
        assert res.get("updated") is True, res
        assert "mood: wry" in (kb / "c1.md").read_text(encoding="utf-8")
    finally:
        world.close()


@pytest.mark.parametrize("root", ["claims", "review"])
def test_a_meta_fields_root_is_a_declared_field(tmp_path: Path, root: str):
    """`claims[].outcome` and `review.verdict` in a type's `meta_fields`
    (#2568) name `claims` and `review` as fields of the type: kb_create takes
    them at the top level. A type with no such declaration still refuses them."""
    value = [{"id": "k1"}] if root == "claims" else {"score": 1}
    world, kb = _meta_world(tmp_path, _META_KB_YAML)
    try:
        res = world.mcp()._dispatch_tool(
            "kb_create",
            {"kb_name": "meta", "entry_type": "claim_note", "title": "New", root: value},
        )
        assert res.get("created") is True, res
    finally:
        world.close()

    world, kb = _meta_world(tmp_path / "plain", "name: meta\ntypes:\n  claim_note: {}\n")
    try:
        before = _snapshot(kb)
        res = world.mcp()._dispatch_tool(
            "kb_create",
            {"kb_name": "meta", "entry_type": "claim_note", "title": "New", root: value},
        )
        _assert_unknown_refused(res, root)
        assert _snapshot(kb) == before
    finally:
        world.close()


@pytest.mark.parametrize("key", ["omitted", "derived"])
def test_a_read_shape_key_is_not_an_unknown_argument(tmp_path: Path, key: str):
    """`omitted` (#2568) and `derived` (#2402) are keys a kb_get result
    carries; the update decides what each is. Sent beside a stray key, the
    refusal names only the stray key."""
    world, kb = _meta_world(tmp_path, "name: meta\ntypes:\n  claim_note: {}\n")
    try:
        before = _snapshot(kb)
        res = world.mcp()._dispatch_tool(
            "kb_update", {"kb_name": "meta", "entry_id": "c1", key: ["x"], "stray": 1}
        )
        _assert_unknown_refused(res, "stray")
        assert [r["field"] for r in res["errors"]] == ["stray"], res
        assert _snapshot(kb) == before
    finally:
        world.close()


def test_the_arguments_the_check_exempts_are_read_from_the_tool_schema():
    """The #1522 check exempts a write tool's own arguments, read from the
    input schema the client sees: every property that is not an entry field.
    Expected sets are written out by hand from the two tools' descriptions."""
    from pyrite.server.mcp_server import _own_arguments
    from pyrite.server.tool_schemas import MARKER_SCHEMAS

    markers = set(MARKER_SCHEMAS)
    assert _own_arguments("kb_update") == {
        "entry_id",
        "validate",
        "append",
        "remove",
        "unset",
        "content_hash",
        *markers,
    }
    assert _own_arguments("kb_create") == {
        "entry_type",
        "validate",
        "allow_undeclared",
        *markers,
    }
