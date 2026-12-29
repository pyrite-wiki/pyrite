"""The indexer keeps the protocol tables: derived, pure, and re-derived when the schema moves."""

from __future__ import annotations

import datetime as dt
import sqlite3

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.protocols.query import ProtocolQuery
from pyrite.protocols.tables import DERIVED_TABLES
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.utils.yaml import dump_yaml
from tests.protocols import world


@pytest.fixture
def kb(tmp_path):
    root = tmp_path / "kb"
    root.mkdir()

    def write_schema(**changes):
        (root / "kb.yaml").write_text(dump_yaml({**world.SCHEMA, **changes}))

    def write(entry_id: str, entry_type: str, body: str = "text", **fields):
        front = {"id": entry_id, "type": entry_type, "title": entry_id, **fields}
        (root / f"{entry_id}.md").write_text(f"---\n{dump_yaml(front).strip()}\n---\n{body}\n")

    def manager():
        config = PyriteConfig(
            knowledge_bases=[KBConfig(name="test", path=root, kb_type="generic")],
            settings=Settings(index_path=tmp_path / "index.db"),
        )
        return IndexManager(PyriteDB(tmp_path / "index.db"), config)

    write_schema()
    write("d1", "deal", amount=10.5, currency="USD", signed="2024-03", stage="open", buyer="o1")
    write("d2", "deal", amount=1, currency="EUR", deadline="2024-04-01", stage="closed")
    write("o1", "org", "See [[d1]].", aka=["One"], ein="77")
    kb.write, kb.write_schema, kb.manager, kb.root = write, write_schema, manager, root
    return kb


def rows(manager) -> dict[str, list[tuple]]:
    raw = manager.db._raw_conn
    return {
        t: sorted((tuple(r) for r in raw.execute(f"SELECT * FROM {t}")), key=repr)
        for t in DERIVED_TABLES
    }


def ids(manager, where: str) -> set[str]:
    query = ProtocolQuery.parse(where, now="2024-05-01T00:00:00Z")
    return {e["id"] for e in manager.db.list_entries(kb_name="test", where=query)}


def test_a_rebuild_gives_the_same_rows(kb):
    manager = kb.manager()
    manager.index_kb("test")
    first = rows(manager)
    assert all(first[t] for t in ("proto_temporal", "proto_quantity", "proto_edge", "proto_status"))
    manager.index_kb("test")
    assert rows(manager) == first
    manager.db._raw_conn.execute("DELETE FROM entry")
    manager.db._raw_conn.commit()
    manager.sync_incremental("test")
    assert rows(manager) == first


def test_a_rebound_slot_is_derived_again_without_a_file_change(kb):
    manager = kb.manager()
    manager.index_kb("test")
    assert ids(manager, "temporal.start < 2024-05") == {"d1"}
    deal = {**world.SCHEMA["types"]["deal"]}
    deal["slots"] = {**deal["slots"], "temporal": {"at": "deadline"}}
    kb.write_schema(types={**world.SCHEMA["types"], "deal": deal})
    again = kb.manager()
    result = again.sync_incremental("test")
    assert (result["added"], result["updated"], result["removed"]) == (0, 0, 0)
    assert ids(again, "temporal.start < 2024-05") == {"d2"}
    fresh = rows(again)
    again.index_kb("test")
    assert rows(again) == fresh


def test_an_unchanged_kb_reads_no_file_on_sync(kb, monkeypatch):
    manager = kb.manager()
    manager.index_kb("test")
    calls = []
    monkeypatch.setattr(manager.db, "upsert_entry", lambda data: calls.append(data["id"]))
    manager.sync_incremental("test")
    assert calls == []


def test_a_new_layout_is_filled_by_the_next_sync(kb, monkeypatch):
    manager = kb.manager()
    manager.index_kb("test")
    first = rows(manager)
    manager.db.close()
    monkeypatch.setattr("pyrite.protocols.tables.LAYOUT", 999)
    again = kb.manager()
    assert not any(rows(again).values())
    again.sync_incremental("test")
    assert rows(again) == first


def test_the_projection_reads_no_clock_and_no_database(monkeypatch):
    entry = {**world.deals(1)[0]}
    expected = world.row(entry)["_protocol_rows"]

    class NoClock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            raise AssertionError("the projection read the clock")

    def refuse(*args, **kwargs):
        raise AssertionError("the projection opened a database")

    monkeypatch.setattr("pyrite.protocols.values.datetime", NoClock)
    monkeypatch.setattr(sqlite3, "connect", refuse)
    assert world.row(entry)["_protocol_rows"] == expected


def test_a_value_that_makes_no_row_is_reported(kb):
    entry = {"amount": "lots", "currency": "USD", "signed": "soon", "stage": "open"}
    reports = world.row({"id": "x", "type": "deal", "fields": entry})["_reports"]
    assert {(r["protocol"], r["field"], r["reason"]) for r in reports} == {
        ("quantifiable", "amount", "not a number"),
        ("temporal", "signed", "not a date or time"),
    }
    more = {"amount": "1.005", "currency": "USD"}
    [report] = world.row({"id": "x", "type": "deal", "fields": more})["_reports"]
    assert "2 decimal places" in report["reason"]
    [report] = world.row({"id": "x", "type": "deal", "fields": {"amount": 5}})["_reports"]
    assert report["reason"] == "it has no unit"
