"""A change set answers a protocol query as main would after it lands.

The oracle: apply the same edits to a copy of main and ask it. Edits that move
an entry between answers, delete one end of an edge, or settle a dependency
are where a merge of two halves goes wrong.
"""

from __future__ import annotations

import random

import pytest

from pyrite.protocols.query import ProtocolQuery
from pyrite.storage.backends.overlay_backend import OverlaySearchBackend
from pyrite.storage.database import PyriteDB
from tests.protocols import world

NOW = "2022-06-15T12:00:00Z"

QUERIES = [
    "temporal.overlaps(2021, 2022)",
    "temporal.due.before(now)",
    "quantifiable.value > 300000000000 and quantifiable.unit = USD",
    "statusable.open",
    "stage != open",
    "connective.reachable(deal-0, relation=depends_on)",
    "connective.links_to(deal-3)",
    "connective.linked_from(deal-3)",
    "connective.blocked",
    "connective.ready",
    "identifiable.shares_identifier_with(o1)",
    "locatable.near(10, 10, 500)",
]
AGGREGATES = [
    "sum(quantifiable.value)",
    "avg(quantifiable.value) by stage",
    "count(*) by temporal.year",
    "max(temporal.end) by currency",
]


def linked(rng: random.Random, count: int) -> list[dict]:
    entries = world.deals(count, seed=rng.randrange(1000))
    for entry in entries:
        entry["links"] = [
            (f"deal-{rng.randrange(count)}", rng.choice(["depends_on", "blocks", "owns"]))
            for _ in range(rng.randrange(3))
        ]
    for n in range(4):
        at = f"{rng.randrange(8, 13)},{rng.randrange(8, 13)}"
        fields = {"ein": str(rng.randrange(2)), "at": at}
        entries.append({"id": f"o{n}", "type": "org", "fields": fields})
    return entries


@pytest.fixture
def halves(tmp_path):
    dbs = [PyriteDB(tmp_path / f"{name}.db") for name in ("main", "diff", "landed")]
    for db in dbs:
        db.register_kb("test", "generic", "/tmp/test", "")
    yield dbs
    for db in dbs:
        db.close()


@pytest.mark.parametrize("seed", range(6))
def test_a_change_set_reads_as_if_it_had_landed(halves, seed):
    main, diff, landed = halves
    rng = random.Random(seed)
    before = linked(rng, 40)
    for entry in before:
        main.upsert_entry(world.row(entry))
        landed.upsert_entry(world.row(entry))
    overlay = OverlaySearchBackend(main.backend, diff)
    for entry in rng.sample(linked(rng, 40), 12):
        overlay.upsert_entry(world.row(entry))
        landed.upsert_entry(world.row(entry))
    for entry in rng.sample(before, 5):
        overlay.delete_entry(entry["id"], "test")
        landed.delete_entry(entry["id"], "test")

    def answer(backend, where):
        query = ProtocolQuery.parse(where, now=NOW)
        return {e["id"] for e in backend.list_entries(kb_name="test", where=query, limit=1000)}

    for where in QUERIES:
        assert answer(overlay, where) == answer(landed.backend, where), where
    for agg in AGGREGATES:
        query = ProtocolQuery.parse("lifecycle != archived", agg, now=NOW)
        assert overlay.aggregate(query, kb_name="test") == landed.backend.aggregate(
            query, kb_name="test"
        ), agg


def test_an_entry_edited_out_of_a_filter_leaves_its_answer(halves):
    """Before: the row main still holds came back, with its old status."""
    main, diff, _ = halves
    entry = {**world.row({"id": "a", "type": "note", "body": "pipelines"}), "status": "open"}
    main.upsert_entry(entry)
    overlay = OverlaySearchBackend(main.backend, diff)
    overlay.upsert_entry({**entry, "status": "closed"})
    assert overlay.list_entries(kb_name="test", status="open") == []
    assert overlay.count_entries(kb_name="test", status="open") == 0
    assert overlay.search("pipelines", kb_name="test", status="open") == []
    assert [e["id"] for e in overlay.search("pipelines", kb_name="test", status="closed")] == ["a"]


def test_a_group_may_hold_numbers_in_one_half_and_words_in_the_other(halves):
    main, diff, _ = halves
    for db, value in ((main, 3), (diff, "three")):
        entry = {"id": f"n-{value}", "type": "deal", "fields": {"stage": "odd", "n": value}}
        db.backend.upsert_entry(world.row(entry))
    both = OverlaySearchBackend(main.backend, diff)
    for agg, value in (("count(n)", 2), ("min(n)", 3), ("max(n)", "three")):
        query = ProtocolQuery.parse("stage = odd", agg, now=NOW)
        (one,) = both.aggregate(query, kb_names=["test"])["groups"]
        assert one["value"] == value
