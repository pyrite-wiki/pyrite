"""Where an answer was plausible and wrong: found by a review that compared the
queries with plain Python (LESSONS L34). The same on both databases."""

from __future__ import annotations

import time

import pytest

from pyrite.exceptions import QueryClauseError
from pyrite.protocols.query import ProtocolQuery
from pyrite.protocols.relations import Relations
from pyrite.schema import KBSchema
from tests.protocols import world

NOW = "2024-06-15T12:00:00Z"
FIELDS = {
    "when": "datetime",
    "amt": "number",
    "cur": "text",
    "aim": "text",
    "asof": "date",
    "spot": "text",
    "tid": "number",
    "priority": "text",
}
SLOTS = {
    "temporal": {"at": "when"},
    "quantifiable": {"value": "amt", "unit": "cur", "kind": {"const": "fee"}, "as_of": "asof"},
    "locatable": {"point": "spot"},
}


def typed(**more):
    slots = {**SLOTS, "quantifiable": {**SLOTS["quantifiable"], **more}}
    return {"fields": {n: {"type": t} for n, t in FIELDS.items()}, "slots": slots}


SCHEMA = KBSchema.from_dict(
    {"name": "test", "types": {"thing": typed(), "fine": typed(scale=4), "job": {}}}
)


def put(backend, entry_id, entry_type="thing", links=(), **fields):
    entry = {"id": entry_id, "type": entry_type, "fields": fields, "links": list(links)}
    data = world.row(entry, kb_schema=SCHEMA)
    data |= {name: fields.get(name) for name in ("status", "due_date")}
    backend.upsert_entry(data)


def found(backend, where, relations=None):
    query = ProtocolQuery.parse(where, now=NOW, relations=relations)
    return {e["id"] for e in backend.list_entries(where=query, kb_names=["test"], limit=1000)}


def groups(backend, agg, where=None):
    query = ProtocolQuery.parse(where, agg, now=NOW)
    return backend.aggregate(query, kb_names=["test"])["groups"]


def test_a_time_that_ends_at_midnight_is_in_the_day_before(backend):
    put(backend, "last-second", when="2024-03-05T23:59:59")
    put(backend, "last-minute", when="2024-03-05T23:59")
    put(backend, "first", when="2024-03-06T00:00:00")
    late = {"last-second", "last-minute"}
    assert found(backend, "temporal.during(2024-03-05)") == late
    assert found(backend, "temporal.before(2024-03-06)") == late
    assert found(backend, "temporal.overlaps(2024-03-06)") == {"first"}
    assert found(backend, "temporal.start = 2024-03-06") == {"first"}


def test_an_offset_is_not_a_second(backend):
    put(backend, "there", when="2024-03-05T10:30+01:00")
    put(backend, "here", when="2024-03-05T09:30Z")
    assert found(backend, "temporal.overlaps('2024-03-05T09:30:30Z')") == {"there", "here"}


def test_a_clock_word_is_a_time_or_is_refused(backend):
    put(backend, "past", amt=1, cur="USD", asof="2020-01-01", due_date="2020-01-01")
    put(backend, "future", amt=1, cur="USD", asof="2099-01-01", due_date="2099-01-01")
    assert found(backend, "quantifiable.as_of < now") == {"past"}
    assert found(backend, "quantifiable.as_of > today") == {"future"}
    for word in ("now", "today"):
        with pytest.raises(QueryClauseError, match="temporal.due.before"):
            found(backend, f"due_date < {word}")
    assert found(backend, "due_date < 2024-06-15") == {"past"}


def test_a_number_is_exact_or_refused(backend):
    put(backend, "a", tid=1234567890123456789)
    put(backend, "b", tid=1234567890123456788)
    assert found(backend, "tid = 1234567890123456789") == {"a"}
    assert found(backend, "tid > 1234567890123456788") == {"a"}
    for clause in (
        "prioritizable.rank = 99999999999999999999",
        "quantifiable.value > 1e999999999",
        "tid > 1e999999999",  # as text, "1234" would be above it
    ):
        with pytest.raises(QueryClauseError):
            found(backend, clause)


def test_an_amount_past_the_ceiling_compares_as_what_it_is(backend):
    put(backend, "a", amt="92233720368547758.07", cur="USD")
    huge = "99999999999999999999.999"
    assert found(backend, f"quantifiable.value < {huge}") == {"a"}
    assert found(backend, f"quantifiable.value != {huge}") == {"a"}
    assert not found(backend, f"quantifiable.value = {huge}")
    assert not found(backend, f"quantifiable.value > {huge}")
    assert found(backend, f"quantifiable.value > -{huge}") == {"a"}


def test_a_short_number_with_a_long_exponent_costs_nothing(backend):
    started = time.process_time()
    put(backend, "a", amt="1e999999", cur="USD", priority="1e999999")
    put(backend, "b", amt="100.00000000000000000000000000009", cur="USD")
    assert time.process_time() - started < 5
    assert backend.count_entries(kb_name="test") == 2
    assert backend.protocol_reports(["quantifiable"], ["test"]) == {
        ("quantifiable", "amt", "not a number"): 1,
        ("quantifiable", "amt", "USD is kept to 2 decimal places and this has more"): 1,
    }


def test_many_amounts_in_many_clauses_are_one_statement(backend):
    put(backend, "a", amt=7, cur="USD")
    many = f"quantifiable.value in ({', '.join(map(str, range(200)))})"
    assert found(backend, [many] * 50) == {"a"}


def test_one_unit_and_kind_is_one_total(backend):
    put(backend, "a", amt="5.10", cur="USD")
    put(backend, "b", "fine", amt="1.0050", cur="USD")
    (one,) = groups(backend, "sum(quantifiable.value)")
    assert (one["count"], one["value"]) == (2, "6.1050")
    (one,) = groups(backend, "max(quantifiable.value)")
    assert one["value"] == "5.1000"


def test_a_point_on_the_date_line_is_on_both_sides_of_it(backend):
    put(backend, "line", spot="10,180")
    put(backend, "west", spot="10,-179")
    assert found(backend, "locatable.within(0, -180, 20, -170)") == {"line", "west"}
    assert found(backend, "locatable.within(0, 170, 20, 180)") == {"line"}
    assert found(backend, "locatable.within(0, -170, 20, 170)") == set()
    assert found(backend, "locatable.within(0, -180, 20, 180)") == {"line", "west"}


@pytest.mark.parametrize(
    "clause",
    [
        "temporal.month = 3",
        "temporal.year > abc",
        "temporal.precision = days",
        "connective.origin = foo",
        "locatable.kind = city",
        "identifiable.kind = alias",
    ],
)
def test_a_value_nothing_can_have_is_refused(backend, clause):
    with pytest.raises(QueryClauseError):
        found(backend, clause)


def test_a_tick_box_groups_as_a_clause_names_it(backend):
    put(backend, "a", done=True)
    put(backend, "b", done=False)
    keys = [g["key"]["done"] for g in groups(backend, "COUNT(*) by done")]
    assert keys == ["false", "true"]
    assert found(backend, "done = true") == {"a"}


def test_an_edges_end_out_of_reach_is_the_files_words_in_a_total(backend):
    """As one that no KB has is named: ``hidden:it`` in ``test``, whoever asks."""
    ends = {"slots": {"connective": {"from": "a", "to": "b"}}}
    ends["fields"] = {"a": {"type": "text"}, "b": {"type": "text"}}
    firm = KBSchema.from_dict({"name": "test", "types": {"firm": ends}})
    for name, kb in (("mine", "test"), ("theirs", "hidden")):
        entry = {"id": name, "type": "firm", "fields": {"a": "x", "b": "it"}}
        data = world.row(entry, kb_schema=firm)
        for row in data["_protocol_rows"]["proto_edge"]:
            row["target_kb"] = kb
        backend.upsert_entry(data)
    query = ProtocolQuery.parse(None, "count(*) by connective.to", now=NOW)
    said = {
        kbs: {
            str(g["key"]["connective.to"]) for g in backend.aggregate(query, kb_names=kbs)["groups"]
        }
        for kbs in (("test",), ("test", "hidden"))
    }
    assert said == {
        ("test",): {"test:it", "test:hidden:it"},
        ("test", "hidden"): {"test:it", "hidden:it"},
    }


# -- relations ----------------------------------------------------------------

RENAMED = Relations({"depends_on": {"inverse": "depended_on_by"}})


def test_a_walk_by_the_inverse_goes_the_other_way(backend):
    put(backend, "top", links=[("mid", "owns")])
    put(backend, "mid", links=[("low", "owns")])
    put(backend, "low")
    relations = Relations({"owns": {"inverse": "owned_by", "topology": "tree"}})
    for name in ("owns", "owned_by"):
        below = f"connective.descendants_of(mid, relation={name})"
        above = f"connective.ancestors_of(mid, relation={name})"
        assert found(backend, below, relations) == {"low"}
        assert found(backend, above, relations) == {"top"}


def test_a_plugins_other_name_for_an_inverse_takes_no_edge_away(backend):
    put(backend, "x", "job", [("y", "dependency_of")], status="open")
    put(backend, "y", "job", status="open")
    put(backend, "z", "job", [("w", "depended_on_by")], status="open")
    put(backend, "w", "job", status="open")
    for relation in ("", "(relation=depends_on)", "(relation=dependency_of)"):
        assert found(backend, f"connective.blocked{relation}", RENAMED) == {"y", "w"}
        assert found(backend, f"connective.ready{relation}", RENAMED) == {"x", "z"}


def test_an_epics_descendants_are_its_subtasks(backend):
    put(backend, "epic")
    put(backend, "part", links=[("epic", "subtask_of")])
    query = ProtocolQuery.parse("connective.descendants_of(epic)", now=NOW)
    assert [e["id"] for e in backend.list_entries(where=query, kb_names=["test"])] == ["part"]
    assert query.notes == []
    query = ProtocolQuery.parse("connective.descendants_of(part)", now=NOW)
    assert backend.list_entries(where=query, kb_names=["test"]) == []
    assert "topology: tree" in query.notes[0]
