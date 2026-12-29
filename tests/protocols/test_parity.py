"""`find_overdue` and `get_timeline` against the `temporal` table (ADR-0056, first protocol).

On dates written in full the two agree on every window. Each way they differ is
named here, with the entries that show it: a date less precise than a day, one
that does not parse, and a span.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from pyrite.config import KBConfig
from pyrite.engine import Caller, Session
from pyrite.engine.native import NativeEngine
from pyrite.utils.yaml import dump_yaml
from tests._world import build_world

DAYS = [f"2024-{m:02}-{d:02}" for m in (1, 2, 3, 12) for d in (1, 15, 28)] + ["2024-02-29"]
STATES = ["open", "done", "failed", "cancelled"]
WINDOWS = [
    (None, None),
    ("2024-02-01", None),
    (None, "2024-02-15"),
    ("2024-01-15", "2024-02-29"),
    ("2024-02-29", "2024-02-29"),
    ("2025-01-01", None),
]


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "k"
    root.mkdir()
    (root / "kb.yaml").write_text("name: k\n")

    def write(entry_id, entry_type, **fields):
        front = dump_yaml({"id": entry_id, "type": entry_type, "title": entry_id, **fields})
        (root / f"{entry_id}.md").write_text(f"---\n{front.strip()}\n---\nx\n")

    for i, day in enumerate(DAYS):
        write(f"e{i}", "event", date=day)
        write(f"t{i}", "task", due_date=day, status=STATES[i % 4])
    write("month", "event", date="2024-02")
    write("span", "event", start_date="2024-01-20", end_date="2024-02-10")
    write("vague", "event", date="next spring")
    write("tmonth", "task", due_date="2024-02", status="open")
    made = build_world(
        tmp_path,
        kbs=[KBConfig(name="k", path=root, kb_type="generic")],
        settings={"auto_embed": False},
        rest=False,
    )
    yield made
    made.close()


@pytest.fixture
def ask(env):
    session = Session(NativeEngine(env.config, env.db), Caller.operator())
    return lambda where: {
        h["id"] for h in session.call("index.query", where=where, limit=500)["hits"]
    }


ODD = {"month", "span", "vague", "tmonth"}


@pytest.mark.parametrize(("since", "until"), WINDOWS)
def test_the_timeline_window_is_an_overlap(env, ask, since, until):
    """`until` is a day the timeline includes; an interval's end is the first moment after it."""
    today = {r["id"] for r in env.db.get_timeline(since, until, limit=500)}
    after = date.fromisoformat(until) + timedelta(days=1) if until else "9998"
    table = ask([f"temporal.overlaps({since or '0001'}, {after})"])
    assert today - ODD == table - ODD


def test_where_the_timeline_and_the_table_differ(env, ask):
    def both(since, until):
        today = {r["id"] for r in env.db.get_timeline(since, until, limit=500)}
        return today & ODD, ask([f"temporal.overlaps({since}, {until})"]) & ODD

    # A month is compared as text today: "2024-02" sorts before "2024-02-05".
    assert both("2024-02-05", "2024-02-20") == (set(), {"month", "span"})
    # A span has no `date`, so today no window finds it; a word is after every date.
    assert both("2024-01-25", "2024-01-26") == (set(), {"span"})
    assert "vague" in {r["id"] for r in env.db.get_timeline("2024-02-05", None, limit=500)}


@pytest.mark.parametrize("as_of", ["2024-01-01", "2024-02-15", "2024-02-29", "2025-06-01"])
def test_overdue_is_due_before_and_neither_done_nor_failed(env, ask, as_of):
    today = {r["id"] for r in env.db.find_overdue(as_of, limit=500)}
    unfinished = ["statusable.status != done", "statusable.status != failed"]
    assert today - ODD == ask([f"temporal.due.before({as_of})", *unfinished]) - ODD


def test_overdue_and_the_types_settled_statuses_disagree(env, ask):
    """Core says `done` and `cancelled` end a task (`TASK_RESOLVED_STATUSES`);
    `find_overdue` lists a cancelled task as overdue and leaves a failed one out."""
    today = {r["id"] for r in env.db.find_overdue("2025-06-01", limit=500)} - ODD
    table = ask(["temporal.due.before(2025-06-01)", "statusable.open"]) - ODD
    state = {f"t{i}": STATES[i % 4] for i in range(len(DAYS))}
    assert {state[i] for i in today - table} == {"cancelled"}
    assert {state[i] for i in table - today} == {"failed"}


def test_where_overdue_differs(env, ask):
    """Due in February: overdue today from the 1st, by the table from March."""

    def both(as_of):
        today = {r["id"] for r in env.db.find_overdue(as_of, limit=500)}
        return "tmonth" in today, "tmonth" in ask([f"temporal.due.before({as_of})"])

    assert both("2024-02-10") == (True, False)
    assert both("2024-03-01") == (True, True)
