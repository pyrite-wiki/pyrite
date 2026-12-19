"""Reads of nullable index columns (`importance`, `date`) in export, setup, cross-KB search and money flow.

A real `PyriteDB` row carries `importance: None` and `date: None` for an entry that
never set them. `row.get("importance", 5)` only defaults a *missing* key, so the
None went to `int()` and raised `TypeError`, and `str(row.get("date", ""))` wrote the
text "None" into dates (#2584, the same pattern #2494 fixed in `queries.py`).
"""

import pytest
from pyrite_journalism_investigation.cross_kb_search import correlate_results
from pyrite_journalism_investigation.export import build_investigation_pack
from pyrite_journalism_investigation.investigation_setup import build_investigation_status
from pyrite_journalism_investigation.money_flow import trace_money_flow
from pyrite_journalism_investigation.utils import date_of, importance_of

from pyrite.storage.database import PyriteDB

KB = "test"


@pytest.fixture
def db(tmp_path):
    kb_path = tmp_path / "test-kb"
    kb_path.mkdir()
    db = PyriteDB(tmp_path / "index.db")
    db.register_kb(KB, "journalism-investigation", str(kb_path))
    yield db
    db.close()


def _put(db, entry_id, entry_type, *, importance=None, date=None, metadata=None):
    db.upsert_entry(
        {
            "id": entry_id,
            "kb_name": KB,
            "title": entry_id,
            "entry_type": entry_type,
            "importance": importance,
            "date": date,
            "metadata": metadata or {},
        }
    )


def test_the_index_hands_back_none_for_unset_columns(db):
    """The premise of the fix: the row has the keys, and they hold None."""
    _put(db, "p1", "person")
    row = db.list_entries(kb_name=KB, entry_type="person", limit=5)[0]
    assert "importance" in row and row["importance"] is None
    assert "date" in row and row["date"] is None


def test_helpers_default_only_a_null_value():
    assert importance_of({}) == 5
    assert importance_of({"importance": None}) == 5
    assert importance_of({"importance": ""}) == 5
    assert importance_of({"importance": 0}) == 0
    assert importance_of({"importance": "7"}) == 7
    assert importance_of({"importance": None}, default=3) == 3
    assert date_of({}) == ""
    assert date_of({"date": None}) == ""
    assert date_of({"date": "2024-03-01"}) == "2024-03-01"


def test_export_pack_reads_null_importance_and_date(db):
    _put(db, "person-1", "person")
    _put(db, "event-1", "investigation_event")
    _put(db, "own-1", "ownership")
    _put(db, "claim-1", "claim", metadata={"assertion": "A", "claim_status": "unverified"})
    _put(db, "src-1", "document_source")

    pack = build_investigation_pack(db, KB)

    assert pack["entities"]["person"][0]["importance"] == 5
    assert pack["timeline"][0]["importance"] == 5
    assert pack["timeline"][0]["date"] == ""
    assert pack["connections"][0]["importance"] == 5
    assert pack["claims"][0]["importance"] == 5
    assert "None" not in repr(pack["timeline"])


def test_export_pack_min_importance_treats_null_as_the_default(db):
    _put(db, "person-1", "person")
    _put(db, "person-2", "person", importance=9)

    at_five = build_investigation_pack(db, KB, min_importance=5)
    assert {e["id"] for e in at_five["entities"]["person"]} == {"person-1", "person-2"}

    at_six = build_investigation_pack(db, KB, min_importance=6)
    assert {e["id"] for e in at_six["entities"]["person"]} == {"person-2"}


def test_status_reports_an_unverified_claim_with_null_importance(db):
    _put(db, "claim-1", "claim", metadata={"assertion": "A", "claim_status": "unverified"})

    status = build_investigation_status(db, KB)

    assert status["unverified_claims"] == [{"id": "claim-1", "title": "claim-1", "importance": 5}]


def test_correlate_results_reads_null_importance():
    flat = [
        {"id": "x", "title": "X", "kb_name": "a", "entry_type": "person", "importance": None},
        {"id": "x", "title": "X", "kb_name": "b", "entry_type": "person", "importance": 8},
    ]

    groups = correlate_results(flat)

    assert len(groups) == 1
    assert groups[0]["max_importance"] == 8
    assert sorted(a["importance"] for a in groups[0]["appearances"]) == [5, 8]


def _undated_transaction(db):
    _put(
        db,
        "txn-undated",
        "transaction",
        metadata={"sender": "[[alice]]", "receiver": "[[bob]]", "amount": "100", "currency": "USD"},
    )
    return "alice"


def test_money_flow_gives_an_undated_transaction_an_empty_date(db):
    origin = _undated_transaction(db)

    flows = trace_money_flow(db, KB, origin, direction="outbound")["flows"]

    assert len(flows) == 1
    assert flows[0]["path"][0]["date"] == ""


def test_money_flow_date_filters_treat_an_undated_transaction_as_undated(db):
    """Not as the text "None", which sorts after every digit and failed `to_date`."""
    origin = _undated_transaction(db)

    until = trace_money_flow(db, KB, origin, direction="outbound", to_date="2024-12-31")
    assert len(until["flows"]) == 1

    since = trace_money_flow(db, KB, origin, direction="outbound", from_date="2024-01-01")
    assert since["flows"] == []


@pytest.mark.control(reason="values that are set read exactly as before")
def test_set_importance_and_date_read_unchanged(db):
    _put(db, "person-1", "person", importance=8)
    _put(db, "event-1", "investigation_event", importance=3, date="2024-03-01")
    _put(
        db,
        "txn-1",
        "transaction",
        importance=4,
        date="2024-02-01",
        metadata={"sender": "[[alice]]", "receiver": "[[bob]]", "amount": "5", "currency": "USD"},
    )

    pack = build_investigation_pack(db, KB)
    assert pack["entities"]["person"][0]["importance"] == 8
    event = next(e for e in pack["timeline"] if e["id"] == "event-1")
    assert (event["importance"], event["date"]) == (3, "2024-03-01")

    flows = trace_money_flow(db, KB, "alice", direction="outbound", from_date="2024-01-01")["flows"]
    assert flows[0]["path"][0]["date"] == "2024-02-01"
