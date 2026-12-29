"""The investigation reads on the engine interface, held to the ones on the database.

The two are asked over the same index, the old one with the readable set the
server passes it. Where an answer is meant to differ, a test of its own says
so and shows the entry; its name says what changed.
"""

from __future__ import annotations

import ast
import json
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from pyrite_journalism_investigation import on_engine, slots
from pyrite_journalism_investigation.money_flow import aggregate_flows
from pyrite_journalism_investigation.on_engine import JournalismOnEngine, flows_by_counterparty
from pyrite_journalism_investigation.plugin import JournalismInvestigationPlugin
from pyrite_journalism_investigation.preset import JOURNALISM_INVESTIGATION_PRESET

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.engine import Caller
from pyrite.engine.host import Host
from pyrite.engine.native import NativeEngine
from pyrite.exceptions import EntryNotFoundError, KBNotFoundError, QueryClauseError
from pyrite.plugins.context import PluginContext
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager

KIND = "journalism-investigation"
READ = frozenset({"read"})
#: Types the extension has never heard of, bound in ``kb.yaml`` alone.
STRANGERS = {
    "port_call": {
        "fields": {"docked": {"type": "date"}, "ship": {"type": "text"}},
        "slots": {"temporal": {"at": "docked"}},
    },
    "memo": {"fields": {"date": {"type": "date"}}},
    "invoice": {
        "fields": {
            "billed": {"type": "number"},
            "money": {"type": "text"},
            "payer": {"type": "text"},
            "payee": {"type": "text"},
        },
        "slots": {
            "quantifiable": {"value": "billed", "unit": "money", "kind": {"const": "invoice"}},
            "connective": {
                "from": "payer",
                "to": "payee",
                "relation": {"const": "transacted_with"},
            },
        },
    },
    "stake": {
        "fields": {"holder": {"type": "text"}, "company": {"type": "text"}},
        "slots": {"connective": {"from": "holder", "to": "company", "relation": {"const": "owns"}}},
    },
    "vessel": {
        "fields": {"also": {"type": "list"}},
        "slots": {"identifiable": {"aliases": "also"}},
    },
}


class World:
    """KBs of synthetic files, one index over them, and both extensions."""

    def __init__(self, root: Path, kbs: dict[str, list[tuple]], types: dict | None = None):
        self.root, self.names = root, list(kbs)
        configs = []
        for name, entries in kbs.items():
            (root / name).mkdir(parents=True)
            schema = {
                **JOURNALISM_INVESTIGATION_PRESET,
                "name": name,
                "kb_type": KIND,
                "types": {**JOURNALISM_INVESTIGATION_PRESET["types"], **(types or {})},
            }
            (root / name / "kb.yaml").write_text(yaml.safe_dump(schema))
            for entry_id, kind, fields in entries:
                front = {"id": entry_id, "type": kind, "title": entry_id.title(), **fields}
                text = f"---\n{yaml.safe_dump(front)}---\n\nSynthetic.\n"
                (root / name / f"{entry_id}.md").write_text(text)
            configs.append(KBConfig(name=name, path=root / name, kb_type=KIND))
        self.config = PyriteConfig(
            knowledge_bases=configs,
            settings=Settings(index_path=root / "index.db", auto_embed=False),
        )
        self.db = PyriteDB(root / "index.db")
        IndexManager(self.db, self.config).index_all()
        self._old = JournalismInvestigationPlugin()
        self._old.set_context(PluginContext(config=self.config, db=self.db))
        self.host = Host(NativeEngine(self.config, self.db, plugins=False))

    def old(self, tool: str, reads=None, **arguments):
        handler = getattr(self._old, f"_mcp_{tool}")
        return handler(arguments, readable_kbs=None if reads is None else set(reads))

    def new(self, tool: str, reads=None, **arguments):
        return self.host.tool(
            self._caller(reads), JournalismOnEngine(), f"investigation_{tool}", **arguments
        )

    def by_party(self, reads=None, **arguments):
        return flows_by_counterparty(
            self.host.call(self._caller(reads), JournalismOnEngine()), **arguments
        )

    @staticmethod
    def _caller(reads):
        return Caller(grants=None if reads is None else dict.fromkeys(reads, READ))


@pytest.fixture
def world(tmp_path):
    made = []

    def build(kbs, types=None):
        made.append(World(tmp_path / f"w{len(made)}", kbs, types))
        return made[-1]

    yield build
    for each in made:
        each.db.close()


def _pays(sender, receiver, amount, currency="USD", date="2024-03-05", **more):
    fields = {"sender": sender, "receiver": receiver, "amount": amount, "date": date, **more}
    return {**fields, "currency": currency} if currency else fields


def _owns(owner, asset, percentage, **more):
    return {"owner": owner, "asset": asset, "percentage": percentage, **more}


CASE = [
    ("ann", "person", {"title": "Ann Lee", "aliases": ["A. Lee"], "importance": 9}),
    ("bob", "person", {"title": "Bob Roe"}),
    (
        "acme",
        "organization",
        {
            "title": "Acme Holdings",
            "jurisdiction": "Isle of Man",
            "links": [
                {"target": "ann", "relation": "owned_by"},
                {"target": "nobody", "relation": "related_to", "note": "not written yet"},
                {"target": "vault", "kb": "hidden", "relation": "owns"},
                {"target": "acme-ltd", "kb": "other", "relation": "same_as"},
            ],
        },
    ),
    ("shell", "organization", {"title": "Shell Co", "jurisdiction": "Panama", "importance": 7}),
    ("villa", "asset", {"title": "Villa", "value": "1200000", "currency": "EUR"}),
    ("nest", "account", {"title": "Nest Egg", "jurisdiction": "Panama"}),
    ("raid", "investigation_event", {"date": "2024-03-05", "importance": 8, "actors": ["Ann Lee"]}),
    ("gala", "investigation_event", {"date": "2023-11-20", "participants": ["Bob Roe", "ann"]}),
    ("rumour", "investigation_event", {"actors": ["Bob Roe"]}),
    ("suit", "legal_action", {"date": "2024-06-30", "jurisdiction": "Panama"}),
    ("filing", "document_source", {"date": "2024-03-04", "links": [{"target": "acme"}]}),
    ("pay-1", "transaction", _pays("[[ann]]", "[[acme]]", "100.10")),
    ("pay-2", "transaction", _pays("ann", "acme", "200.20", date="2024-04-01")),
    ("pay-3", "transaction", _pays("[[acme]]", "[[shell]]", "250", date="2024-04-02")),
    ("pay-4", "transaction", _pays("[[shell]]", "[[ann]]", "40.25", date="2024-05-01")),
    ("pay-5", "transaction", _pays("[[acme]]", "[[bob]]", "75", date="2024-05-02")),
    ("pay-6", "transaction", _pays("[[acme]]", "", "999")),
    ("grant", "funding", {"funder": "[[bob]]", "recipient": "[[acme]]", "amount": "5"}),
    ("own-1", "ownership", _owns("[[acme]]", "[[villa]]", "50%")),
    ("own-2", "ownership", _owns("bob", "[[villa]]", 12.5, beneficial=True)),
    ("own-3", "ownership", _owns("[[shell]]", "[[acme]]", "60")),
    ("own-4", "ownership", _owns("[[ann]]", "[[shell]]", "100")),
    ("own-5", "ownership", _owns("[[ann]]", "[[acme]]", "a little")),
    ("own-6", "ownership", _owns("[[acme]]", "[[shell]]", "1")),
    ("in-1", "membership", {"person": "[[bob]]", "organization": "[[acme]]"}),
]
OTHER = [
    ("acme-ltd", "organization", {"title": "ACME HOLDINGS", "links": [{"target": "lee"}]}),
    ("lee", "person", {"title": "A. Lee"}),
    ("roe", "person", {"title": "Bob Rowe"}),
    ("sail", "investigation_event", {"date": "2024-01-01", "actors": ["Lee"]}),
    ("pay-9", "transaction", _pays("[[lee]]", "[[acme-ltd]]", "7", "GBP")),
    ("own-9", "ownership", _owns("[[lee]]", "[[acme-ltd]]", "80")),
]
HIDDEN = [
    ("vault", "asset", {"title": "SECRET Vault"}),
    ("ann", "person", {"title": "Ann Lee", "aliases": ["SECRET"], "links": []}),
    (
        "tip",
        "investigation_event",
        {
            "title": "SECRET tip",
            "date": "2024-03-05",
            "links": [{"target": "acme", "kb": "case", "relation": "related_to"}],
        },
    ),
    ("pay-h", "transaction", _pays("[[ann]]", "[[vault]]", "3", title="SECRET payment")),
    ("own-h", "ownership", _owns("[[ann]]", "[[vault]]", "3", title="SECRET share")),
]
ALL = ("case", "other", "hidden")
GRANTS = (None, ("case", "other"), ("case", "hidden"), ("other",))


@pytest.fixture(scope="module")
def three(tmp_path_factory):
    """Only read, so built once."""
    made = World(
        tmp_path_factory.mktemp("three") / "w", {"case": CASE, "other": OTHER, "hidden": HIDDEN}
    )
    yield made
    made.db.close()


def _scopes():
    """Each caller with each KB it reads; the first one with none named too."""
    for reads in GRANTS:
        for kb in reads or ALL:
            yield reads, {"kb_name": kb}
        if reads is None or "case" in reads:
            yield reads, {}


def _by_id(rows):
    return sorted(rows, key=lambda row: row["id"])


def _unseen(answer, reads):
    """Nothing of a KB the caller cannot read is in the answer."""
    if reads is not None and "hidden" not in reads:
        assert "SECRET" not in json.dumps(answer)
    return answer


# -- the same answers -----------------------------------------------------------


@pytest.mark.parametrize(
    "asked",
    [
        {},
        {"from_date": "2024-01-01"},
        {"from_date": "2024-03-05", "to_date": "2024-05-01"},
        {"actor": "ANN"},
        {"actor": "bob", "min_importance": 5},
        {"event_type": "transaction"},
        {"min_importance": 6},
        {"limit": 3},
        {"limit": 0},
    ],
    ids=str,
)
def test_timeline_is_the_same(three, asked):
    for reads, kb in _scopes():
        was, now = (
            three.old("timeline", reads, **asked, **kb),
            three.new("timeline", reads, **asked, **kb),
        )
        _unseen(now, reads)
        if "limit" not in asked:  # which of one day's events come first is not said
            assert _by_id(now["events"]) == _by_id(was["events"])
        assert [e["date"] for e in now["events"]] == [e["date"] for e in was["events"]]
        assert (now["count"], now["summary"]) == (was["count"], was["summary"])


@pytest.mark.parametrize(
    "asked",
    [
        {},
        {"jurisdiction": "panama"},
        {"entity_type": "person"},
        {"min_importance": 7},
        {"limit": 2},
    ],
    ids=str,
)
def test_entities_is_the_same(three, asked):
    for reads, kb in _scopes():
        was, now = (
            three.old("entities", reads, **asked, **kb),
            three.new("entities", reads, **asked, **kb),
        )
        _unseen(now, reads)
        if "limit" not in asked:
            assert _by_id(now["entities"]) == _by_id(was["entities"])
        importances = [[e["importance"] for e in each["entities"]] for each in (was, now)]
        assert importances[0] == importances[1]
        assert (now["count"], now["summary"]) == (was["count"], was["summary"])


@pytest.mark.parametrize("page", [{}, {"limit": 1}, {"limit": 1, "offset": 1}, {"limit": 0}])
def test_network_is_the_same(three, page):
    for reads in GRANTS:
        if reads is not None and "case" not in reads:
            continue
        for entry_id in ("acme", "ann", "raid", "own-1"):
            asked = {"entry_id": entry_id, "kb_name": "case", **page}
            was, now = three.old("network", reads, **asked), three.new("network", reads, **asked)
            for row in now["outlinks"] + now["backlinks"]:
                assert row.pop("origin") == "wikilink"  # the one key it gains
            assert _unseen(now, reads) == was
    everything = three.new("network", ALL, entry_id="acme", kb_name="case")
    assert everything["totals"] == {"outlinks": 4, "backlinks": 2}


def test_ownership_chain_is_the_same(three):
    for reads, kb in _scopes():
        for entry_id in ("villa", "acme", "acme-ltd", "vault"):
            for depth in ({}, {"max_depth": 1}):
                asked = {"entry_id": entry_id, **depth, **kb}
                was = three.old("ownership_chain", reads, **asked)
                now = _unseen(three.new("ownership_chain", reads, **asked), reads)
                for key in ("chains", "beneficial_owners", "shell_indicators"):
                    assert sorted(map(json.dumps, now[key])) == sorted(map(json.dumps, was[key]))
                assert now["entity"] == was["entity"]
    villa = three.new("ownership_chain", ("case",), entry_id="villa")
    assert len(villa["chains"]) > 3 and villa["shell_indicators"] == [
        {"id": "shell", "title": "Shell Co"}
    ]


def _flows(answer, key):
    """Each path by the payments on it, with its amount as a number."""
    return sorted(
        ([s["id"] for s in f["path"]], [s["amount"] for s in f["path"]], Decimal(f["total_amount"]))
        for f in answer[key]
    )


@pytest.mark.parametrize(
    "asked",
    [
        {},
        {"direction": "outbound"},
        {"direction": "inbound", "max_hops": 1},
        {"max_hops": 5},
        {"from_date": "2024-04-01", "to_date": "2024-05-01"},
    ],
    ids=str,
)
def test_money_flow_is_the_same(three, asked):
    for reads, kb in _scopes():
        for entry_id in ("ann", "acme", "lee", "nobody"):
            wanted = {"entry_id": entry_id, **asked, **kb}
            was = three.old("money_flow", reads, **wanted)
            now = _unseen(three.new("money_flow", reads, **wanted), reads)
            for key in ("flows", "circular_flows"):
                assert _flows(now, key) == _flows(was, key)
            for key in ("entity", "direction", "summary"):
                assert now[key] == was[key]


def _cents(total):
    """To the cent: today's 100.10 and 200.20 are 300.29999999999995."""
    return round(Decimal(total), 2)


def _party(row):
    return row["counterparty"], _cents(row["total"]), row["count"]


def test_flows_by_counterparty_are_the_same(three):
    for entry_id in ("ann", "acme", "shell", "nobody"):
        for when in ({}, {"from_date": "2024-04-01"}, {"to_date": "2024-04-01"}):
            was = aggregate_flows(three.db, "case", entry_id, **when)
            now = three.by_party(("case",), entry_id=entry_id, **when)
            for key in ("inflows", "outflows"):
                assert [_party(row) for row in now[key]] == [_party(row) for row in was[key]]
            assert _cents(now["net_flow"]) == _cents(was["net_flow"])
            assert (now["entity"], now["period"]) == (was["entity"], was["period"])


def _members(answer):
    return sorted(
        sorted((e["kb_name"], e["id"]) for e in (g["canonical"], *g["duplicates"]))
        for g in answer["duplicates"]
    )


def _pairs(answer):
    """How the two of each pair match; in a larger group that depends on which
    one is the canonical (its own test, below)."""
    return sorted(
        (sorted([g["canonical"]["title"], d["title"]]), d["match_type"], d["confidence"])
        for g in answer["duplicates"]
        for d in g["duplicates"]
        if len(g["duplicates"]) == 1
    )


@pytest.mark.parametrize(
    "asked",
    [{}, {"threshold": 0.6}, {"entry_types": ["person"]}, {"kb_names": ["case", "hidden"]}],
    ids=str,
)
def test_find_duplicates_is_the_same(three, asked):
    for reads in (*GRANTS, ("nowhere",)):
        was, now = (
            three.old("find_duplicates", reads, **asked),
            three.new("find_duplicates", reads, **asked),
        )
        assert _members(_unseen(now, reads)) == _members(was)
        assert _pairs(now) == _pairs(was)


# -- a type it has never heard of -------------------------------------------------


def test_a_type_bound_to_temporal_in_kb_yaml_is_on_the_timeline(world):
    port = ("arrival", "port_call", {"docked": "2024-03-06", "ship": "Gull"})
    memo = ("note-1", "memo", {"date": "2024-03-07"})
    w = world({"case": [*CASE, port, memo], "other": OTHER}, STRANGERS)
    asked = {"from_date": "2024-03-05", "to_date": "2024-03-31"}
    events = w.new("timeline", ("case",), **asked)["events"]
    assert [(e["id"], e["type"], e["date"]) for e in events if e["type"] == "port_call"] == [
        ("arrival", "port_call", "2024-03-06")
    ]
    assert "arrival" not in json.dumps(w.old("timeline", ("case",), **asked))
    assert "arrival" not in json.dumps(w.new("timeline", ("other",), **asked))
    # A field that is only named `date` binds by default. That makes the memo
    # findable by its date, and is not somebody saying it is an event.
    assert "note-1" not in [e["id"] for e in events]
    asked_for = w.new("timeline", ("case",), event_type="memo")["events"]
    assert [e["id"] for e in asked_for] == ["note-1"]


def test_types_bound_to_the_other_protocols_join_their_reads(world):
    strangers = [
        ("bill", "invoice", {"billed": 12.5, "money": "usd", "payer": "ann", "payee": "bob"}),
        ("cut", "stake", {"holder": "[[bob]]", "company": "nest"}),
        ("gull", "vessel", {"title": "Gull", "also": ["Lady Ann"]}),
    ]
    twin = ("lady", "asset", {"title": "Lady Ann"})
    w = world({"case": [*CASE, *strangers], "other": [*OTHER, twin]}, STRANGERS)
    paid = w.new("money_flow", kb_name="case", entry_id="ann", direction="outbound", max_hops=1)
    assert "bill" in [f["path"][0]["id"] for f in paid["flows"]]
    assert paid["totals"]["outbound"] == [{**paid["totals"]["outbound"][0], "total": "312.80"}]
    owners = w.new("ownership_chain", kb_name="case", entry_id="nest")["beneficial_owners"]
    assert owners == [{"id": "bob", "title": "Bob Roe"}]
    assert "gull" in [e["id"] for e in w.new("entities", kb_name="case")["entities"]]
    assert [("case", "gull"), ("other", "lady")] in _members(w.new("find_duplicates"))


# -- money ------------------------------------------------------------------------


MIXED = [
    ("ann", "person", {}),
    ("bob", "person", {}),
    ("cat", "person", {}),
    ("usd-1", "transaction", _pays("ann", "bob", "0.10")),
    ("usd-2", "transaction", _pays("[[ann]]", "[[bob]]", "0.20")),
    ("usd-3", "transaction", _pays("ann", "bob", "90071992547409.93")),
    ("eur-1", "transaction", _pays("ann", "bob", "1000", "eur")),
    ("jpy-1", "transaction", _pays("bob", "cat", "5000", "JPY")),
    ("back", "transaction", _pays("bob", "ann", "50", "EUR")),
    ("bare", "transaction", _pays("ann", "bob", "7", currency=None)),
    ("vague", "transaction", _pays("ann", "bob", "about 5")),
]


def test_a_total_is_per_currency_and_exact(world):
    """Today: one float over dollars, euros and yen. Now: the index's own sum of
    each, with what it could not read counted apart."""
    w = world({"case": MIXED})
    now = w.new("money_flow", entry_id="ann", max_hops=1)
    assert now["totals"] == {
        "outbound": [
            {"currency": "EUR", "total": "1000.00", "count": 1},
            {"currency": "USD", "total": "90071992547410.23", "count": 3},
        ],
        "inbound": [{"currency": "EUR", "total": "50.00", "count": 1}],
    }
    assert now["unpriced"] == {"outbound": 2, "inbound": 0}

    was, now = aggregate_flows(w.db, "case", "ann"), w.by_party(entry_id="ann")
    assert was["outflows"][0]["total"] == "90071992548417.23"  # dollars plus euros plus 7
    [bob] = now["outflows"]
    assert bob["total"] is None and bob["count"] == was["outflows"][0]["count"] == 6
    assert [(t["currency"], t["total"]) for t in bob["totals"]] == [
        ("EUR", "1000.00"),
        ("USD", "90071992547410.23"),
    ]
    assert bob["unpriced"] == 2
    assert now["net_flow"] is None
    assert now["net"] == [
        {"currency": "EUR", "net": "-950.00"},
        {"currency": "USD", "net": "-90071992547410.23"},
    ]


def test_totals_by_counterparty_say_when_the_index_left_some_out(world, monkeypatch):
    w = world({"case": MIXED})
    assert w.by_party(entry_id="bob")["truncated"] is False
    monkeypatch.setattr("pyrite.protocols.compile.MAX_GROUPS", 1)
    assert w.by_party(entry_id="bob")["truncated"] is True


def test_a_path_that_changes_currency_has_no_least_amount(world):
    """Today: 0.1, the smaller of ten cents and 5,000 yen."""
    w = world({"case": MIXED})
    asked = {"entry_id": "ann", "direction": "outbound", "max_hops": 2}

    def amounts(answer):
        return {tuple(s["id"] for s in f["path"]): f["total_amount"] for f in answer["flows"]}

    was, now = amounts(w.old("money_flow", **asked)), amounts(w.new("money_flow", **asked))
    assert (was["usd-1", "jpy-1"], now["usd-1", "jpy-1"]) == ("0.1", None)
    assert (was["usd-3",], now["usd-3",]) == ("90071992547409.94", "90071992547409.93")


def test_a_total_leaves_out_a_kb_the_caller_cannot_read(three):
    for reads in (("case",), ("case", "other")):
        with pytest.raises(KBNotFoundError):
            three.new("money_flow", reads, kb_name="hidden", entry_id="ann")
        assert three.new("money_flow", reads, entry_id="ann")["totals"]["outbound"] == [
            {"currency": "USD", "total": "300.30", "count": 2}
        ]


# -- answers that are meant to differ ------------------------------------------------


def _ids(answer):
    return [e["id"] for e in answer["events"]]


DATES = [
    ("march", "investigation_event", {"date": "2024-03"}),
    ("noon", "investigation_event", {"date": "2024-03-31T12:00"}),
    ("may", "investigation_event", {"date": "2024-05-05"}),
    ("someday", "investigation_event", {}),
]


@pytest.mark.parametrize(
    "asked, was, now",
    [
        # A month is every day in it: text order puts "2024-03" before the 15th.
        ({"from_date": "2024-03-15"}, ["noon", "may"], ["march", "noon", "may"]),
        # The last day is included to its end, noon and all.
        (
            {"from_date": "2024-03-31", "to_date": "2024-03-31"},
            [],
            ["march", "noon"],
        ),
        # A year ends in December: text order puts every month after "2024".
        ({"from_date": "2024", "to_date": "2024"}, [], ["march", "noon", "may"]),
        # An event with no date did not happen before May.
        ({"to_date": "2024-04-30"}, ["march", "noon", "someday"], ["march", "noon"]),
        # A type that is not there has no events; today the filter is dropped.
        ({"event_type": "meeting"}, ["march", "noon", "may", "someday"], []),
    ],
    ids=["a month", "a last day", "a year", "undated", "unknown type"],
)
def test_the_timeline_reads_dates_as_intervals(world, asked, was, now):
    w = world({"case": DATES})
    assert _ids(w.old("timeline", **asked)) == was
    assert _ids(w.new("timeline", **asked)) == now


def test_a_range_that_ends_before_it_starts_is_refused(three):
    asked = {"kb_name": "case", "from_date": "2024-05-01", "to_date": "2024-01-01"}
    assert three.old("timeline", **asked)["count"] == 0
    with pytest.raises(QueryClauseError):
        three.new("timeline", **asked)


def test_a_missing_entry_and_an_unreadable_kb_are_refusals_not_answers(three):
    assert three.old("network", entry_id="gone", kb_name="case")["error_code"] == "ENTRY_NOT_FOUND"
    with pytest.raises(EntryNotFoundError):
        three.new("network", entry_id="gone", kb_name="case")
    assert three.old("timeline", ("case",), kb_name="hidden")["count"] == 0
    with pytest.raises(KBNotFoundError):
        three.new("timeline", ("case",), kb_name="hidden")


def test_the_default_kb_is_one_the_caller_reads(three):
    """Today a caller who cannot read the first investigation is answered nothing."""
    assert three.old("timeline", ("other",))["count"] == 0
    assert _ids(three.new("timeline", ("other",))) == ["sail", "pay-9"]


def test_an_old_actor_entry_is_an_entity_only_where_it_is_bound(world):
    """`person` stood for `actor` too, by a table of names in the code."""
    w = world({"case": [("ann", "person", {}), ("old", "actor", {})]})
    asked = {"entity_type": "person"}
    assert {e["id"] for e in w.old("entities", **asked)["entities"]} == {"ann", "old"}
    assert {e["id"] for e in w.new("entities", **asked)["entities"]} == {"ann"}


def test_the_canonical_duplicate_is_the_first_by_kb_and_id(world):
    """Today it is the first listed: by a fixed order of types, then the last edited."""
    kbs = {
        "one": [("gull", "asset", {"title": "Gull"})],
        "two": [("gull-2", "organization", {"title": "Gull"})],
    }
    w = world(kbs)
    canonical = [
        e["duplicates"][0]["canonical"]["id"]
        for e in (w.old("find_duplicates"), w.new("find_duplicates"))
    ]
    assert canonical == ["gull-2", "gull"]


def test_a_network_can_show_what_other_entries_assert(three):
    """`origin="all"`: the edges in the payments and shares, which today are
    seen only as the links a hook wrote beside them."""
    asked = {"entry_id": "acme", "kb_name": "case", "origin": "all"}
    now = _unseen(three.new("network", ("case",), **asked), ("case",))
    edges = {(r["id"], r["relation"], r["origin"]) for r in now["outlinks"]}
    assert ("shell", "transacted_with", "relationship") in edges
    assert ("villa", "owns", "relationship") in edges
    came = {(r["id"], r["relation"]) for r in now["backlinks"] if r["origin"] == "relationship"}
    assert {("ann", "received_transaction_from"), ("bob", "has_member")} <= came


# -- the module ---------------------------------------------------------------------


def _tree(module=on_engine):
    return ast.parse(Path(module.__file__).read_text())


def test_it_imports_nothing_of_pyrite_but_the_plugin_api():
    tree = _tree()
    named = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and not n.level}
    named |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert {n for n in named if n and n.startswith("pyrite")} == {"pyrite.plugin_api"}
    own = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level}
    assert own == {"slots"}


def test_its_slots_are_data_and_import_nothing():
    """Every start of ``pyrite`` loads them with the plugin."""
    imports = [n for n in ast.walk(_tree(slots)) if isinstance(n, ast.Import | ast.ImportFrom)]
    assert {getattr(n, "module", None) for n in imports} == {"__future__", "typing"}


def test_a_type_is_named_only_where_its_slots_are_bound():
    known = {
        *JOURNALISM_INVESTIGATION_PRESET["types"],
        *JournalismInvestigationPlugin().get_entry_types(),
    }
    found = [
        node.value
        for top in _tree().body
        for node in ast.walk(top)
        if isinstance(node, ast.Constant) and node.value in known
    ]
    assert found == []


def test_the_installed_extension_binds_the_same_slots():
    """So a real KB has the tables, and the two read one declaration."""
    held = JournalismInvestigationPlugin().get_type_metadata()
    assert {t: {"slots": m["slots"]} for t, m in held.items()} == on_engine.get_type_metadata()
