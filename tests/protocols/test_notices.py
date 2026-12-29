"""What an answer says about itself: what it left out, and what it is over."""

from __future__ import annotations

import json

import pytest

from pyrite.config import KBConfig
from pyrite.services.protocol_queries import behind
from tests._world import build_world

KB = """name: money
types:
  payment:
    fields: {amount: {type: number}, currency: {type: text}, booked: {type: number}}
    slots: {quantifiable: {value: amount, unit: currency, kind: {const: fee}}}
"""
FILES = {
    "a": "type: payment\ntitle: garden\namount: 5\nbooked: 50\ncurrency: USD\ndate: 2024-01-02\nstate: TX",
    "b": "type: payment\ntitle: river\namount: 7\nbooked: 70\ndate: 2024-02-02\nstate: FL\nfips: '12086'",
    "c": "type: payment\ntitle: garden wall\namount: 1.005\nbooked: 10\ncurrency: USD\nstatus: open",
}


@pytest.fixture
def money(tmp_path):
    root = tmp_path / "money"
    root.mkdir()
    (root / "kb.yaml").write_text(KB)
    for name, front in FILES.items():
        (root / f"{name}.md").write_text(f"---\nid: {name}\n{front}\n---\nwords\n")
    made = build_world(
        tmp_path,
        kbs=[KBConfig(name="money", path=root, kb_type="generic")],
        settings={"auto_embed": False},
        rest=False,
    )

    def ask(*args):
        done = made.cli(*args, "-k", "money", "--format", "json")
        return json.loads(done.stdout)

    made.ask, made.kb = ask, root
    yield made
    made.close()


def test_a_sum_says_which_amounts_are_not_in_it(money):
    said = money.ask("list-entries", "--agg", "sum(quantifiable.value)")
    assert [g["value"] for g in said["groups"]] == ["5.00"]
    told = " ".join(said["warnings"])
    assert "it has no unit" in told and "2 decimal places" in told
    assert "warnings" not in money.ask("list-entries", "--agg", "count(*)")
    check = " ".join(money.cli("protocol", "check", "-k", "money").stdout.split())
    assert "leaves out `amount` of 1 entry: it has no unit" in check


def test_slots_that_moved_are_said_until_a_sync(money):
    ask = ("list-entries", "--agg", "sum(quantifiable.value)")
    (money.kb / "kb.yaml").write_text(KB.replace("value: amount", "value: booked"))
    before = money.ask(*ask)
    assert before["groups"][0]["value"] == "5.00"
    assert any("index sync" in one for one in before["warnings"])
    assert behind(money.config, money.db) == {"money": ["payment"]}
    money.ask("index", "sync")
    after = money.ask(*ask)
    assert after["groups"][0]["value"] == "60.00"
    assert not any("index sync" in one for one in after["warnings"])


def test_a_first_write_leaves_the_index_not_behind(tmp_path):
    root = tmp_path / "new"
    root.mkdir()
    (root / "kb.yaml").write_text(KB.replace("money", "new"))
    made = build_world(
        tmp_path,
        kbs=[KBConfig(name="new", path=root, kb_type="generic")],
        settings={"auto_embed": False},
        rest=False,
    )
    try:
        for amount in ("1", "2"):
            fields = ("-f", f"amount={amount}", "-f", "currency=USD")
            made.cli("create", "-k", "new", "-t", "payment", "--title", f"p{amount}", *fields)
        assert behind(made.config, made.db) == {}
    finally:
        made.close()


def test_a_status_no_type_declares_is_found_and_said(money):
    said = money.ask("list-entries", "--where", "statusable.open")
    assert [e["id"] for e in said["entries"]] == ["c"]
    assert any("only an entry whose file happens to have" in w for w in said["warnings"])


@pytest.mark.parametrize(
    "filters",
    [
        (),
        ("--from", "2024-02-01"),
        ("--to", "2024-01-31"),
        ("--state", "TX"),
        ("--fips", "12086"),
        ("--from", "2030-01-01", "--state", "TX"),
    ],
)
@pytest.mark.parametrize("text", ["garden", "garden river", "garden zebra", "garden OR river"])
def test_a_search_and_its_count_are_over_the_same_entries(money, text, filters):
    listed = money.ask("search", text, "--mode", "keyword", *filters)
    counted = money.ask("search", text, *filters, "--agg", "count(*)")
    assert sum(g["count"] for g in counted["groups"]) == len(listed["results"])


def test_a_query_that_does_not_parse_is_refused_the_same_way(money):
    listed = money.ask("search", "garden AND", "--mode", "keyword")
    counted = money.ask("search", "garden AND", "--agg", "count(*)")
    assert listed["error_code"] == counted["error_code"] == "QUERY_SYNTAX"
