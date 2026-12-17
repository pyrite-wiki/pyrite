"""Real-DB tests for journalism-investigation query sorting and null-column handling (#2494).

Real ``PyriteDB`` rows always carry ``"date"`` and ``"importance"`` keys (with
``None`` or ``""`` values for nullable columns), and ``list_entries`` returns
rows ordered by ``updated_at DESC`` one type at a time. These tests exercise
``query_timeline``, ``query_entities``, ``query_sources``, and ``query_claims``
through the real MCP dispatcher and ``PyriteDB`` rather than fake dicts.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.services.kb_service import KBService
from tests._world import build_world

KB = "inv"


def _make_world(tmp_path: Path):
    kb_path = tmp_path / KB
    kb_path.mkdir(parents=True, exist_ok=True)
    kb = KBConfig(name=KB, path=kb_path, kb_type="journalism-investigation")
    return build_world(tmp_path / "world", kbs=[kb], rest=False)


def _upsert_raw(
    db,
    *,
    entry_id: str,
    entry_type: str,
    title: str,
    date: str | None = None,
    importance: int | None = 5,
    metadata: dict | None = None,
    updated_at: str = "2026-01-01T00:00:00+00:00",
) -> None:
    db.ensure_kb(name=KB, kb_type="journalism-investigation", path="/tmp/inv", description="")
    db.upsert_entry(
        {
            "id": entry_id,
            "kb_name": KB,
            "entry_type": entry_type,
            "title": title,
            "body": "",
            "summary": "",
            "file_path": f"{entry_id}.md",
            "date": date,
            "importance": importance,
            "metadata": metadata or {},
            "tags": [],
            "links": [],
            "sources": [],
            "updated_at": updated_at,
        }
    )


def test_timeline_sorts_across_event_types_before_applying_limit(tmp_path: Path):
    """Earlier transaction and legal_action entries must not be starved by newer
    investigation_event entries when `limit` is smaller than the total count."""
    world = _make_world(tmp_path)
    try:
        svc = KBService(world.config, world.db)
        svc.create_entry(
            KB,
            "evt-late-1",
            "Late Event 1",
            "investigation_event",
            date="2025-06-01",
            importance=5,
        )
        svc.create_entry(
            KB,
            "evt-late-2",
            "Late Event 2",
            "investigation_event",
            date="2025-07-01",
            importance=5,
        )
        svc.create_entry(
            KB,
            "tx-early",
            "Early Wire Transfer",
            "transaction",
            date="2020-01-15",
            importance=8,
            sender="[[alice]]",
            receiver="[[bob]]",
            amount="100000",
        )
        svc.create_entry(
            KB,
            "legal-mid",
            "Early Subpoena",
            "legal_action",
            date="2021-03-10",
            importance=7,
            case_type="subpoena",
            jurisdiction="US",
        )

        res = world.mcp()._dispatch_tool(
            "investigation_timeline",
            {"kb_name": KB, "limit": 2},
        )
        assert "error" not in res, res
        assert res["count"] == 2
        assert [e["id"] for e in res["events"]] == ["tx-early", "legal-mid"]
        assert [e["date"] for e in res["events"]] == ["2020-01-15", "2021-03-10"]
    finally:
        world.close()


def test_timeline_sorts_within_single_type_before_applying_limit(tmp_path: Path):
    """An older-updated but chronologically earlier event must win over more
    recently updated later-dated events of the same type."""
    world = _make_world(tmp_path)
    try:
        _upsert_raw(
            world.db,
            entry_id="evt-earliest",
            entry_type="investigation_event",
            title="Earliest Event",
            date="2019-01-01",
            updated_at="2026-01-01T00:00:00+00:00",
        )
        _upsert_raw(
            world.db,
            entry_id="evt-later-1",
            entry_type="investigation_event",
            title="Later Event 1",
            date="2025-01-01",
            updated_at="2026-02-01T00:00:00+00:00",
        )
        _upsert_raw(
            world.db,
            entry_id="evt-later-2",
            entry_type="investigation_event",
            title="Later Event 2",
            date="2025-02-01",
            updated_at="2026-03-01T00:00:00+00:00",
        )

        res = world.mcp()._dispatch_tool(
            "investigation_timeline",
            {"kb_name": KB, "event_type": "investigation_event", "limit": 1},
        )
        assert "error" not in res, res
        assert res["count"] == 1
        assert res["events"][0]["id"] == "evt-earliest"
        assert res["events"][0]["date"] == "2019-01-01"
    finally:
        world.close()


def _seed_undated_mix(world) -> None:
    # Undated rows are updated most recently, so list_entries yields them first.
    for i, d in enumerate(["2024-03-01", "2024-01-01", "2024-02-01"]):
        _upsert_raw(
            world.db,
            entry_id=f"dated-{i}",
            entry_type="investigation_event",
            title=f"Dated {i}",
            date=d,
            updated_at=f"2026-01-0{i + 1}T00:00:00+00:00",
        )
    _upsert_raw(
        world.db,
        entry_id="undated-null",
        entry_type="transaction",
        title="Undated null",
        date=None,
        updated_at="2026-06-01T00:00:00+00:00",
    )
    _upsert_raw(
        world.db,
        entry_id="undated-empty",
        entry_type="legal_action",
        title="Undated empty",
        date="",
        updated_at="2026-06-02T00:00:00+00:00",
    )


def test_timeline_undated_entries_sort_after_every_dated_entry(tmp_path: Path):
    """Maintainer decision (#2494, 2026-12-17): undated events sort last, so a
    `limit` that cuts into the tail drops undated rows before dated ones. The
    timeline has one order (oldest first); there is no descending option."""
    world = _make_world(tmp_path)
    try:
        _seed_undated_mix(world)
        full = world.mcp()._dispatch_tool("investigation_timeline", {"kb_name": KB})
        ids = [e["id"] for e in full["events"]]
        assert ids[:3] == ["dated-1", "dated-2", "dated-0"]
        assert sorted(ids[3:]) == ["undated-empty", "undated-null"]
        assert all(e["date"] == "" for e in full["events"][3:])

        cut = world.mcp()._dispatch_tool("investigation_timeline", {"kb_name": KB, "limit": 4})
        cut_ids = [e["id"] for e in cut["events"]]
        assert cut_ids[:3] == ["dated-1", "dated-2", "dated-0"]
        assert cut_ids[3] in {"undated-empty", "undated-null"}

        small = world.mcp()._dispatch_tool("investigation_timeline", {"kb_name": KB, "limit": 2})
        assert [e["id"] for e in small["events"]] == ["dated-1", "dated-2"]
    finally:
        world.close()


def test_cli_timeline_undated_entries_sort_last(tmp_path: Path):
    from pyrite_journalism_investigation.cli import investigation_app

    world = _make_world(tmp_path)
    try:
        _seed_undated_mix(world)
        res = world.cli("timeline", "-k", KB, "--limit", "4", "--json", app=investigation_app)
        assert res.exit_code == 0, res.output
        ids = [e["id"] for e in json.loads(res.output)["events"]]
        assert ids[:3] == ["dated-1", "dated-2", "dated-0"]
        assert ids[3] in {"undated-empty", "undated-null"}
    finally:
        world.close()


def test_sources_uses_obtained_date_fallback_and_never_emits_literal_none(tmp_path: Path):
    """Real DB rows carry `date: ""` or `date: None`; `query_sources` must fall
    back to `metadata.obtained_date` and never turn `None` into `"None"`."""
    world = _make_world(tmp_path)
    try:
        svc = KBService(world.config, world.db)
        # Created via DocumentSourceEntry with obtained_date and empty DB date column
        svc.create_entry(
            KB,
            "doc-empty-date",
            "Public Filing",
            "document_source",
            reliability="high",
            classification="public",
            obtained_date="2024-03-15",
        )
        # DB row with SQL NULL date and metadata.obtained_date
        _upsert_raw(
            world.db,
            entry_id="doc-null-date-with-obtained",
            entry_type="document_source",
            title="Filing With Obtained Date",
            date=None,
            metadata={"reliability": "high", "obtained_date": "2024-05-20"},
        )
        # DB row with SQL NULL date and no obtained_date
        _upsert_raw(
            world.db,
            entry_id="doc-undated",
            entry_type="document_source",
            title="Undated Document",
            date=None,
            metadata={"reliability": "low"},
        )

        all_res = world.mcp()._dispatch_tool("investigation_sources", {"kb_name": KB})
        assert "error" not in all_res, all_res
        by_id = {s["id"]: s for s in all_res["sources"]}
        assert by_id["doc-empty-date"]["date"] == "2024-03-15"
        assert by_id["doc-null-date-with-obtained"]["date"] == "2024-05-20"
        assert by_id["doc-undated"]["date"] == ""

        # `from_date` must not match undated rows (`"None" >= "2024-01-01"` bug)
        filtered = world.mcp()._dispatch_tool(
            "investigation_sources",
            {"kb_name": KB, "from_date": "2024-01-01", "to_date": "2024-12-31"},
        )
        assert "error" not in filtered, filtered
        assert [s["id"] for s in filtered["sources"]] == [
            "doc-empty-date",
            "doc-null-date-with-obtained",
        ]
    finally:
        world.close()


def test_timeline_handles_null_date_without_emitting_literal_none(tmp_path: Path):
    """A DB row with `date=None` must yield `""`, not `"None"`, and must not pass `from_date`."""
    world = _make_world(tmp_path)
    try:
        _upsert_raw(
            world.db,
            entry_id="evt-null-date",
            entry_type="investigation_event",
            title="Undated Event",
            date=None,
            importance=6,
        )

        unfiltered = world.mcp()._dispatch_tool("investigation_timeline", {"kb_name": KB})
        assert "error" not in unfiltered, unfiltered
        assert unfiltered["count"] == 1
        assert unfiltered["events"][0]["date"] == ""

        filtered = world.mcp()._dispatch_tool(
            "investigation_timeline",
            {"kb_name": KB, "from_date": "2024-01-01"},
        )
        assert "error" not in filtered, filtered
        assert filtered["count"] == 0
    finally:
        world.close()


def test_queries_handle_null_importance_column_across_timeline_entities_and_claims(
    tmp_path: Path,
):
    """Nullable SQL `importance=None` must default to 5 instead of raising `TypeError`."""
    world = _make_world(tmp_path)
    try:
        _upsert_raw(
            world.db,
            entry_id="evt-null-imp",
            entry_type="investigation_event",
            title="Null Imp Event",
            date="2024-06-01",
            importance=None,
        )
        _upsert_raw(
            world.db,
            entry_id="person-null-imp",
            entry_type="person",
            title="Null Imp Person",
            importance=None,
            metadata={"jurisdiction": "US"},
        )
        _upsert_raw(
            world.db,
            entry_id="claim-null-imp",
            entry_type="claim",
            title="Null Imp Claim",
            importance=None,
            metadata={"assertion": "A happened", "claim_status": "unverified", "confidence": "low"},
        )

        tl = world.mcp()._dispatch_tool("investigation_timeline", {"kb_name": KB})
        assert "error" not in tl, tl
        assert tl["count"] == 1
        assert tl["events"][0]["importance"] == 5

        ents = world.mcp()._dispatch_tool("investigation_entities", {"kb_name": KB})
        assert "error" not in ents, ents
        assert ents["count"] == 1
        assert ents["entities"][0]["importance"] == 5

        claims = world.mcp()._dispatch_tool("investigation_claims", {"kb_name": KB})
        assert "error" not in claims, claims
        assert claims["count"] == 1
        assert claims["claims"][0]["importance"] == 5
    finally:
        world.close()


@pytest.mark.control(reason="dated entries with explicit importance keep existing behavior")
def test_control_dated_event_and_source_with_explicit_fields(tmp_path: Path):
    world = _make_world(tmp_path)
    try:
        svc = KBService(world.config, world.db)
        svc.create_entry(
            KB,
            "ctrl-evt",
            "Control Event",
            "investigation_event",
            date="2024-04-01",
            importance=9,
        )
        svc.create_entry(
            KB,
            "ctrl-doc",
            "Control Source",
            "document_source",
            date="2024-04-02",
            reliability="high",
        )

        tl = world.mcp()._dispatch_tool("investigation_timeline", {"kb_name": KB})
        assert tl["count"] == 1
        assert tl["events"][0]["date"] == "2024-04-01"
        assert tl["events"][0]["importance"] == 9

        src = world.mcp()._dispatch_tool("investigation_sources", {"kb_name": KB})
        assert src["count"] == 1
        assert src["sources"][0]["date"] == "2024-04-02"
    finally:
        world.close()
