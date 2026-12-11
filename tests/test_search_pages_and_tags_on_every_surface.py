"""Search pages and a row's tags are the same on the CLI, MCP and REST (#1986).

Before: REST dropped `?offset=` without a word and answered page 1 again, the
CLI had no `--offset`, only MCP said whether more rows exist, and no surface put
an entry's tags on a search row (REST's `SearchResult` defaulted them to `[]`,
which reads as "this entry has no tags").

`SearchService.search_response` owns both now: `has_more` and the row's tags.
Each test drives the three real surfaces over one real KB and index, in every
search mode the environment can run, and compares them to one expectation.
"""

from __future__ import annotations

import json

import pytest

from pyrite.config import KBConfig
from pyrite.server.tool_schemas import READ_TOOLS
from pyrite.services.search_service import SearchService
from tests._world import build_world
from tests.search_verdict_seed import install_fake_model, vector_at

KB = "plain"
MODES = ["keyword", "semantic", "hybrid"]
SURFACES = ["cli", "mcp", "rest"]
#: id -> tags. Three entries match the query, so every page is checkable.
ENTRIES = {"first": ["alpha", "beta"], "second": ["alpha"], "third": []}


@pytest.fixture
def world(tmp_path, monkeypatch):
    install_fake_model(monkeypatch)
    w = build_world(tmp_path, kbs=[KBConfig(name=KB, path=tmp_path / KB, kb_type="generic")])
    # Distinct scores on both legs, in the same order, so no page edge falls on a tie.
    for axis, (entry_id, tags) in enumerate(ENTRIES.items(), start=1):
        body = " ".join(["zebra"] * (4 - axis))
        tag_lines = "".join(f"  - {t}\n" for t in tags)
        front = f"tags:\n{tag_lines}" if tags else ""
        w.add_entry(
            KB,
            f"---\nid: {entry_id}\ntitle: {entry_id.title()}\ntype: note\n{front}---\n\n{body}\n",
        )
        if w.db.vec_available:
            assert w.db.backend.upsert_embedding(entry_id, KB, vector_at(0.7 - 0.1 * axis, axis))
    try:
        yield w
    finally:
        w.close()


def _skip_unless_runnable(world, mode):
    if mode != "keyword" and not world.db.vec_available:
        pytest.skip("sqlite-vec unavailable; the vector leg cannot run")


def _cli(world, argv):
    return world.cli("search", "zebra", "-k", KB, *argv)


def search(world, surface, *, mode, limit, offset=0, fields=None):
    """One search on ``surface``: the payload (asserts it was not refused)."""
    if surface == "cli":
        argv = ["--mode", mode, "--limit", str(limit), "--format", "json"]
        if offset:
            argv += ["--offset", str(offset)]
        if fields:
            argv += ["--fields", fields]
        result = _cli(world, argv)
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)
    if surface == "mcp":
        args = {"query": "zebra", "kb_name": KB, "mode": mode, "limit": limit, "offset": offset}
        payload = world.mcp(tier="read")._dispatch_tool("kb_search", args)
        assert "error" not in payload, payload
        return payload
    params = {"q": "zebra", "kb": KB, "mode": mode, "limit": limit, "offset": offset}
    resp = world.client.get("/api/search", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def ids(payload):
    return [row["id"] for row in payload["results"]]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("surface", SURFACES)
class TestPages:
    def test_an_offset_page_is_the_same_slice_of_the_full_answer(self, world, surface, mode):
        _skip_unless_runnable(world, mode)
        everything = ids(search(world, surface, mode=mode, limit=3))
        assert sorted(everything) == sorted(ENTRIES), "three entries match"
        for offset in range(3):
            page = search(world, surface, mode=mode, limit=1, offset=offset)
            assert ids(page) == everything[offset : offset + 1], (surface, mode, offset)

    def test_has_more_says_whether_the_page_was_full(self, world, surface, mode):
        _skip_unless_runnable(world, mode)
        first = search(world, surface, mode=mode, limit=2, offset=0)
        last = search(world, surface, mode=mode, limit=2, offset=2)
        assert (len(first["results"]), first["has_more"]) == (2, True)
        assert (len(last["results"]), last["has_more"]) == (1, False)

    def test_a_page_past_the_end_is_empty_and_has_no_more(self, world, surface, mode):
        _skip_unless_runnable(world, mode)
        page = search(world, surface, mode=mode, limit=2, offset=3)
        assert page["results"] == [] and page["has_more"] is False


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("surface", SURFACES)
class TestTags:
    def test_a_row_carries_the_entrys_tags(self, world, surface, mode):
        _skip_unless_runnable(world, mode)
        rows = {
            r["id"]: r for r in search(world, surface, mode=mode, limit=3, fields="*")["results"]
        }
        assert {k: sorted(r["tags"]) for k, r in rows.items()} == {
            k: sorted(v) for k, v in ENTRIES.items()
        }

    def test_an_untagged_entry_has_an_empty_list_not_a_missing_key(self, world, surface, mode):
        _skip_unless_runnable(world, mode)
        rows = {
            r["id"]: r for r in search(world, surface, mode=mode, limit=3, fields="*")["results"]
        }
        assert rows["third"]["tags"] == []


def test_the_cli_names_no_missing_tags_field(world):
    """`--fields id,tags` used to warn `no result carries: tags`."""
    result = _cli(world, ["--fields", "id,tags", "--format", "csv"])
    assert result.exit_code == 0, result.output
    assert "no result carries" not in result.output
    assert "alpha" in result.stdout


def test_a_page_of_rows_costs_one_tag_query(world):
    """Not one query per row: count the statements that read `entry_tag`."""
    from sqlalchemy import event

    engine = world.db.backend._session.get_bind()
    seen: list[str] = []

    def count(conn, cursor, statement, *rest):
        if "entry_tag" in statement.lower() and statement.lstrip().lower().startswith("select"):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        rows = SearchService(world.db, settings=world.config.settings).search_response(
            "zebra", kb_name=KB, limit=3
        )["results"]
        assert len(rows) == 3
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(seen) == 1, seen


class TestNegativeOffset:
    def test_the_cli_refuses_it(self, world):
        result = _cli(world, ["--offset", "-1", "--format", "json"])
        assert result.exit_code == 2, result.output
        assert "No such option" not in result.output, "the flag must exist and refuse the value"

    def test_rest_refuses_it(self, world):
        resp = world.client.get("/api/search", params={"q": "zebra", "offset": -1})
        assert 400 <= resp.status_code < 500, resp.text

    def test_the_mcp_schema_bounds_it(self, world):
        assert READ_TOOLS["kb_search"]["inputSchema"]["properties"]["offset"]["minimum"] == 0


class TestGroupByKb:
    def test_rest_refuses_an_offset_it_cannot_apply(self, world):
        """Grouping interleaves per-KB rows; an offset into that is not defined."""
        resp = world.client.get(
            "/api/search", params={"q": "zebra", "group_by_kb": True, "offset": 1}
        )
        assert resp.status_code == 400, resp.text
        assert "group_by_kb" in resp.text

    def test_grouped_search_without_an_offset_still_answers(self, world):
        resp = world.client.get("/api/search", params={"q": "zebra", "group_by_kb": True})
        assert resp.status_code == 200, resp.text
        assert "has_more" in resp.json()

    def test_a_grouped_answer_never_promises_a_next_page(self, world):
        """Grouping drops rows it fetched (here: past `limit_per_kb`), so
        `len(shown) < len(results)` holds, yet `offset` is refused with grouping:
        `has_more` must stay false rather than promise a page nobody can ask for."""
        ungrouped = world.client.get("/api/search", params={"q": "zebra", "limit": 50}).json()
        in_one_kb = {}
        for row in ungrouped["results"]:
            in_one_kb[row["kb_name"]] = in_one_kb.get(row["kb_name"], 0) + 1
        assert max(in_one_kb.values()) >= 2, "the world needs a KB with two hits"
        resp = world.client.get(
            "/api/search",
            params={"q": "zebra", "group_by_kb": True, "limit_per_kb": 1, "limit": 50},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert len(body["results"]) < len(ungrouped["results"])
        assert body["has_more"] is False


def test_search_help_points_a_tag_listing_to_list_entries(world):
    out = world.cli("search", "--help").output
    assert "list-entries --tag" in " ".join(out.split())
