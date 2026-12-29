"""The protocol tables and the clause compiler, the same on both databases (ADR-0056)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from pyrite.exceptions import QueryClauseError
from pyrite.protocols.query import ProtocolQuery
from pyrite.protocols.tables import DERIVED_TABLES
from tests.protocols import world

NOW = "2022-06-15T12:00:00Z"


def found(backend, where, **kwargs) -> set[str]:
    query = ProtocolQuery.parse(where, now=NOW)
    kwargs.setdefault("kb_names", ["test"])
    rows = {e["id"] for e in backend.list_entries(where=query, limit=10_000, **kwargs)}
    assert backend.count_entries(where=query, **kwargs) == len(rows)
    return rows


def total(backend, agg, where=None, **kwargs) -> list[dict]:
    kwargs.setdefault("kb_names", ["test"])
    query = ProtocolQuery.parse(where, agg, now=NOW)
    return backend.aggregate(query, **kwargs)["groups"]


@pytest.fixture
def deals(backend):
    entries = world.deals(150)
    for entry in entries:
        backend.upsert_entry(world.row(entry))
    return entries


@pytest.mark.parametrize(
    ("a", "b"), [("2021-03", "2021-04"), ("2020", "2021"), ("2022-02-28", "2022-03-01")]
)
def test_overlaps_is_what_the_dates_say(backend, deals, a, b):
    start, stop = world.span(a)[0], world.span(b)[0]
    expected = world.overlapping(deals, start, stop)
    assert expected and len(expected) < len(deals)
    assert found(backend, f"temporal.overlaps({a}, {b})") == expected


def test_before_after_and_due(backend, deals):
    spans = {e["id"]: world.interval(e["fields"]) for e in deals}
    cut = date(2022, 1, 1)
    before = {k for k, i in spans.items() if i and i[1] <= cut}
    after = {k for k, i in spans.items() if i and i[0] >= date(2023, 1, 1) and i[0] != date.min}
    assert found(backend, "temporal.before(2022-01-01)") == before
    assert found(backend, "temporal.after(2022)") == after
    due = {
        e["id"]
        for e in deals
        if (d := world.span(e["fields"].get("deadline"))) and d[1] <= date(2022, 6, 15)
    }
    assert found(backend, "temporal.due.before(now)") == due


def test_an_amount_is_compared_exactly(backend, deals):
    limit = Decimal("250000000000.005")
    expected = {
        e["id"]
        for e in deals
        if Decimal(e["fields"]["amount"]) >= limit and e["fields"]["currency"].upper() == "USD"
    }
    assert expected
    clause = "quantifiable.value >= 250000000000.005 and quantifiable.unit = usd"
    assert found(backend, clause) == expected


def test_sums_equal_a_decimal_reference(backend, deals):
    groups = total(backend, "sum(quantifiable.value)")
    summed = {(g["unit"], g["kind"]): g for g in groups}
    expected = world.totals(deals)
    assert set(summed) == set(expected)
    for key, amount in expected.items():
        if key[1] == "balance":
            assert summed[key]["value"] is None and "not summable" in summed[key]["refused"]
        else:
            assert Decimal(summed[key]["value"]) == amount


def test_a_sum_larger_than_64_bits_is_exact(backend):
    big = 9_000_000_000_000_000_000
    for n in range(5):
        fields = {"amount": f"{big // 100}.{n:02d}", "currency": "USD", "purpose": "fee"}
        backend.upsert_entry(world.row({"id": f"big-{n}", "type": "deal", "fields": fields}))
    group = total(backend, "sum(quantifiable.value)")[0]
    assert Decimal(group["value"]) == 5 * Decimal(big // 100) + Decimal("0.10")


def test_two_clauses_on_one_protocol_are_about_one_amount(backend):
    """`parties` has a large fee in EUR and a small loan in USD: no single amount
    is large and in dollars."""
    two = world.schema(
        {
            "types": {
                "pair": {
                    "fields": {
                        "fee": {"type": "number"},
                        "loan": {"type": "number"},
                    },
                    "slots": {
                        "quantifiable": [
                            {"value": "fee", "unit": {"const": "EUR"}},
                            {"value": "loan", "unit": {"const": "USD"}},
                        ]
                    },
                }
            }
        }
    )
    entry = {"id": "pair", "type": "pair", "fields": {"fee": 5000, "loan": 10}}
    backend.upsert_entry(world.row(entry, kb_schema=two))
    assert found(backend, "quantifiable.value > 1000 and quantifiable.unit = USD") == set()
    assert found(backend, "quantifiable.value > 1000 and quantifiable.unit = EUR") == {"pair"}
    assert [
        g["value"] for g in total(backend, "sum(quantifiable.value)", "quantifiable.unit = USD")
    ] == ["10.00"]


def test_status_words_are_the_types(backend, deals):
    closed = {e["id"] for e in deals if e["fields"]["stage"] == "closed"}
    assert found(backend, "statusable.settled") == closed
    assert found(backend, "statusable.open") == {e["id"] for e in deals} - closed
    assert (
        found(backend, "statusable.status in (open, review)") == {e["id"] for e in deals} - closed
    )


def test_full_text_and_a_clause_are_one_search(backend, deals):
    query = ProtocolQuery.parse("quantifiable.unit = GBP", now=NOW)
    hits = backend.search("money", kb_name="test", where=query, limit=1000)
    assert {h["id"] for h in hits} == {
        e["id"] for e in deals if e["fields"]["currency"].upper() == "GBP"
    }


def graph(backend, edges: list[tuple[str, str, str]], names: str) -> None:
    by_source: dict[str, list[tuple[str, str]]] = {}
    for source, relation, target in edges:
        by_source.setdefault(source, []).append((target, relation))
    for name in names.split():
        entry = {"id": name, "type": "org", "links": by_source.get(name, [])}
        backend.upsert_entry(world.row(entry))


def test_walks(backend):
    graph(
        backend,
        [
            ("a", "owns", "b"),
            ("b", "owns", "c"),
            ("c", "owns", "a"),
            ("d", "owned_by", "c"),
            ("e", "wikilink", "a"),
        ],
        "a b c d e",
    )
    assert found(backend, "connective.reachable(a, relation=owns)") == {"b", "c", "d"}
    assert found(backend, "connective.reachable(a, relation=owns, hops=1)") == {"b"}
    assert found(backend, "connective.links_to(a)") == {"c", "e"}
    assert found(backend, "connective.links_to(a, origin=reference)") == set()
    assert found(backend, "connective.linked_from(d, relation=owned_by)") == {"c"}


def test_a_group_is_of_the_row_the_clauses_chose(backend):
    """`pair` has an amount in each of two units; `a` asserts two edges. The
    keys of one group come from one row, and from the one the clause is about."""
    two = world.schema(
        {
            "types": {
                "pair": {
                    "fields": {"fee": {"type": "number"}, "loan": {"type": "number"}},
                    "slots": {
                        "quantifiable": [
                            {"value": "fee", "unit": {"const": "EUR"}},
                            {"value": "loan", "unit": {"const": "USD"}, "kind": {"const": "loan"}},
                        ]
                    },
                }
            }
        }
    )
    entry = {"id": "pair", "type": "pair", "fields": {"fee": 5000, "loan": 10}}
    backend.upsert_entry(world.row(entry, kb_schema=two))
    graph(backend, [("a", "owns", "b"), ("a", "funds", "c")], "a b c")

    def keys(agg, where):
        return [tuple(g["key"].values()) for g in total(backend, agg, where)]

    by_amount = "count(*) by quantifiable.unit, quantifiable.slot"
    assert keys(by_amount, "type = pair") == [("EUR", "fee"), ("USD", "loan")]
    assert keys(by_amount, "quantifiable.unit = USD") == [("USD", "loan")]
    ends = "count(*) by connective.from, connective.to"
    assert keys(ends, "connective.relation = owns") == [("test:a", "test:b")]
    assert found(backend, "connective.from = a and connective.to in ('test:c', b)") == {"a"}
    assert found(backend, "connective.to = a") == set()


def test_descendants_follow_every_spelling_of_a_part(backend):
    for name, parent in (("epic", None), ("story", "epic"), ("task", "story")):
        fields = {"parent": parent} if parent else {}
        backend.upsert_entry(world.row({"id": name, "type": "org", "fields": fields}))
    graph(backend, [("task", "contains_part", "step")], "step")
    backend.upsert_entry(
        world.row(
            {
                "id": "task",
                "type": "org",
                "fields": {"parent": "story"},
                "links": [("step", "contains_part")],
            }
        )
    )
    assert found(backend, "connective.descendants_of(epic)") == {"story", "task", "step"}
    assert found(backend, "connective.ancestors_of(step)") == {"task", "story", "epic"}


def test_blocked_and_ready(backend):
    for name, stage, links in (
        ("one", "open", [("two", "depends_on")]),
        ("two", "open", []),
        ("three", "open", [("four", "depends_on")]),
        ("four", "closed", []),
    ):
        entry = {"id": name, "type": "deal", "fields": {"stage": stage}, "links": links}
        backend.upsert_entry(world.row(entry))
    assert found(backend, "connective.blocked") == {"one"}
    assert found(backend, "connective.ready") == {"two", "three"}


def test_names_and_shared_identifiers(backend):
    for name, aka, ein in (
        ("acme", ["ACME  Ltd"], "12-34"),
        ("zed", [], "12-34"),
        ("odd", [], "9"),
    ):
        fields = {"aka": aka, "ein": ein}
        backend.upsert_entry(world.row({"id": name, "type": "org", "fields": fields}))
    assert found(backend, "identifiable.resolves('acme ltd')") == {"acme"}
    assert found(backend, "identifiable.shares_identifier_with(zed)") == {"acme"}
    assert found(backend, "identifiable.shares_identifier_with(zed, scheme=doi)") == set()


def test_boxes_and_distances(backend):
    for name, at in (("fiji", "-17.7,178.0"), ("samoa", "-13.8,-171.8"), ("paris", "48.85,2.35")):
        backend.upsert_entry(world.row({"id": name, "type": "org", "fields": {"at": at}}))
    assert found(backend, "locatable.within(40, 0, 50, 10)") == {"paris"}
    # West of the box is east of its east side: it crosses the 180th meridian.
    assert found(backend, "locatable.within(-20, 170, -10, -170)") == {"fiji", "samoa"}
    assert found(backend, "locatable.near(-17.7, 178.0, 1200km)") == {"fiji", "samoa"}
    assert found(backend, "locatable.near(-17.7, 178.0, 900)") == {"fiji"}
    assert found(backend, "locatable.near(48.0, 2.0, 200)") == {"paris"}


def test_plain_fields_keep_their_type(backend, deals):
    backend.upsert_entry(
        world.row({"id": "n", "type": "note", "fields": {"n": 10, "tags2": ["x", "y"], "ok": True}})
    )
    assert found(backend, "n > 9") == {"n"}  # as numbers: "10" > "9" is false as text
    assert found(backend, 'n = "10"') == {"n"}
    assert found(backend, "tags2 = y") == {"n"}
    assert found(backend, "metadata.ok = true") == {"n"}
    assert found(backend, "stage != open") == {
        e["id"] for e in deals if e["fields"]["stage"] != "open"
    } | {"n"}


def test_a_read_sees_only_its_kbs(backend_with_db):
    """A hidden entry's edges, amounts and statuses change nothing it answers."""
    backend, _ = backend_with_db
    fields = {"amount": 5, "currency": "USD", "purpose": "fee", "stage": "open"}
    graph(backend, [("a", "depends_on", "b")], "a b")
    backend.upsert_entry(world.row({"id": "secret", "type": "deal", "fields": fields}, kb="other"))
    hidden = world.row({"id": "mid", "type": "org"}, kb="other")
    hidden["links"] = [{"target": "b", "kb": "test", "relation": "owns", "note": ""}]
    backend.upsert_entry(hidden)
    mine = world.row({"id": "a", "type": "org"})
    mine["links"] = [
        {"target": "mid", "kb": "other", "relation": "owns", "note": ""},
        {"target": "secret", "kb": "other", "relation": "depends_on", "note": ""},
    ]
    backend.upsert_entry(mine)
    both = {"kb_names": ["test", "other"]}
    assert found(backend, "connective.reachable(test:a, relation=owns)", **both) == {"mid", "b"}
    assert found(backend, "connective.reachable(test:a, relation=owns)") == set()
    assert found(backend, "connective.blocked", **both) == {"a"}
    assert found(backend, "connective.blocked") == set()
    assert total(backend, "sum(quantifiable.value)") == []


def test_rows_go_with_their_entry(backend):
    row = world.row(world.deals(1)[0])
    backend.upsert_entry(row)
    backend.upsert_entry({**row, "_protocol_rows": {}})
    left = {t: backend._exec(f"SELECT * FROM {t}") for t in DERIVED_TABLES}
    assert not any(left.values())
    backend.upsert_entry(row)
    backend.delete_entry("deal-0", "test")
    assert not any(backend._exec(f"SELECT * FROM {t}") for t in DERIVED_TABLES)


def test_groups(backend, deals):
    by_year: dict[tuple, Decimal] = {}
    for e in deals:
        i = world.interval(e["fields"])
        year = None if i is None or i[0] == date.min else str(i[0].year)
        if e["fields"]["purpose"] == "fee":
            key = (e["fields"]["currency"].upper(), year)
            by_year[key] = by_year.get(key, Decimal(0)) + Decimal(e["fields"]["amount"])
    groups = total(backend, "sum(quantifiable.value) by temporal.year", "quantifiable.kind = fee")
    assert {(g["unit"], g["key"]["temporal.year"]): Decimal(g["value"]) for g in groups} == by_year
    counts = total(backend, "count(*) by stage")
    assert sum(g["value"] for g in counts) == len(deals)


@pytest.mark.parametrize(
    "where",
    [
        "temporal.sometime = 2024",
        "temporal.overlaps(yesterday)",
        "temporal.overlaps(2024, 2023)",
        "quantifiable.value > lots",
        "quantifiable > 5",
        "locatable.near(1, 2)",
        "connective.reachable(a, hops=99)",
        "connective.links_to(a, hops=2)",
        "statusable.done",
        "a.b.c = 1",
        "importance = high",
    ],
)
def test_a_clause_it_cannot_answer_is_refused(backend, where):
    with pytest.raises(QueryClauseError) as caught:
        found(backend, where)
    assert caught.value.error_code == "QUERY_CLAUSE"
