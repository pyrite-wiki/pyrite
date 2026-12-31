"""A clause costs in proportion to the entries, whatever it asks.

SQLite says how many steps of its own a statement took, so this needs no clock:
four times the entries may cost about four times the steps. A plan that reads
one table again for each row of another costs sixteen (LESSONS L31, L33).
"""

from __future__ import annotations

import pytest

from pyrite.protocols.query import ProtocolQuery
from pyrite.protocols.registry import PROTOCOLS
from pyrite.protocols.tables import DERIVED_TABLES
from pyrite.schema import KBSchema
from pyrite.storage.database import PyriteDB
from tests.protocols import world

NOW = "2022-06-15T12:00:00Z"
CLAUSES = [
    "temporal.overlaps(2021-03, 2021-06)",
    "temporal.before(2021)",
    "temporal.after(2022)",
    "temporal.during(2021)",
    "temporal.due.before(now)",
    "temporal.due.overlaps(2021)",
    "statusable.open",
    "statusable.settled",
    "statusable.status = review",
    "assignable.assignee = ann",
    "assignable.unassigned",
    "prioritizable.rank < 2",
    "quantifiable.value > 1000 and quantifiable.unit = USD",
    "connective.from = org-3",
    "connective.relation = paid",
    "connective.links_to(org-3)",
    "connective.linked_from(job-3)",
    "connective.reachable(job-3, hops=3)",
    "connective.descendants_of(org-1)",
    "connective.ancestors_of(org-9)",
    "connective.blocked",
    "connective.ready",
    'identifiable.resolves("Firm 3")',
    "identifiable.shares_identifier_with(org-3)",
    "locatable.within(40, -10, 60, 20)",
    "locatable.near(50, 4, 200)",
    "locatable.in(NO)",
    "temporal.due.before(now) and statusable.open and quantifiable.value > 0",
    "stage != open",
    "tags = red",
]  # fmt: skip
AGGREGATES = [
    ("sum(quantifiable.value) by quantifiable.kind, temporal.year", None),
    ("count(*) by temporal.month", None),
    ("count(*) by statusable.status", "temporal.before(2022)"),
    ("count(*) by connective.from", None),
    ("count(*) by connective.from, connective.to", "connective.relation = paid"),
    ("count(*) by assignable.assignee", "statusable.open"),
    ("max(quantifiable.value) by connective.from", "statusable.open"),
    ("count(*) by tags", None),
    ("count(*) by identifiable.kind", None),
    ("count(*) by locatable.kind", None),
    ("count(*) by prioritizable.rank", None),
]
JOB = {
    "job": {
        "fields": {
            "status": {"type": "select", "options": ["open", "done"]},
            "assignee": {"type": "text"},
            "priority": {"type": "select", "options": ["high", "low"]},
        }
    }
}
STEP = 50


def entries() -> list[dict]:
    orgs = [
        {
            "id": f"org-{n}",
            "type": "org",
            "fields": {
                "aka": [f"Firm {n}"],
                "ein": f"{n // 2}",
                "at": f"{45 + n % 10}, {n % 9}",
                "parent": f"org-{(n - 1) // 3}" if n else None,
            },
        }
        for n in range(20)
    ]
    jobs = [
        {
            "id": f"job-{n}",
            "type": "job",
            "tags": ["red"] if n % 3 else ["blue"],
            "fields": {"status": "open" if n % 4 else "done", "priority": "low"}
            | ({"assignee": "ann"} if n % 5 == 0 else {}),
            "links": [(f"job-{(n * 7 + 1) % 60}", "depends_on"), (f"org-{n % 20}", "related_to")],
        }
        for n in range(60)
    ]
    return [*world.deals(120), *orgs, *jobs]


def fill(backend) -> None:
    schema = KBSchema.from_dict({**world.SCHEMA, "types": {**world.SCHEMA["types"], **JOB}})
    for entry in entries():
        backend.upsert_entry(world.row(entry, kb_schema=schema))


def copy_rows(execute, columns_of, first: int, last: int) -> None:
    """Copies ``first`` to ``last`` of every row the index made of the entries."""
    copies = (
        f"(WITH RECURSIVE c(n) AS (SELECT {first} UNION ALL SELECT n + 1 FROM c "
        f"WHERE n < {last}) SELECT n FROM c) AS copies"
    )
    names = {"id", "entry_id", "source_id", "target_id"}
    for table in ("entry", "entry_tag", "link", *DERIVED_TABLES):
        columns = [c for c in columns_of(table) if c != "id" or table == "entry"]
        columns = [c for c in columns if c != "search_vector"]
        said = ", ".join(f"{c} || '~' || n" if c in names else c for c in columns)
        key = {"entry": "id", "link": "source_id"}.get(table, "entry_id")
        execute(
            f"INSERT INTO {table} ({', '.join(columns)}) SELECT {said} FROM {table}, {copies} "
            f"WHERE {key} NOT LIKE '%~%'"
        )


def grown(folder, times: int) -> PyriteDB:
    db = PyriteDB(folder / f"{times}.db")
    db.register_kb("test", "generic", str(folder), "")
    fill(db.backend)
    raw = db.session.connection().connection.driver_connection
    raw.execute("PRAGMA foreign_keys = OFF")
    copy_rows(
        raw.execute, lambda t: [r[1] for r in raw.execute(f"PRAGMA table_info({t})")], 1, times
    )
    raw.commit()
    return db


@pytest.fixture(scope="module")
def sizes(tmp_path_factory):
    folder = tmp_path_factory.mktemp("cost")
    made = [grown(folder, times) for times in (4, 19)]
    yield made
    for db in made:
        db.close()


def steps(db: PyriteDB, ask) -> tuple[int, int]:
    """``(steps SQLite took, entries there are)``."""
    raw = db.session.connection().connection.driver_connection
    count = [0]

    def one() -> int:
        count[0] += 1
        return 0

    raw.set_progress_handler(one, STEP)
    try:
        ask(db.backend)
    finally:
        raw.set_progress_handler(None, STEP)
    return count[0] * STEP, raw.execute("SELECT count(*) FROM entry").fetchone()[0]


def grows_with_the_entries(sizes, ask) -> None:
    (few, small), (many, large) = (steps(db, ask) for db in sizes)
    assert large == 4 * small
    # 1.6: a sort is not quite linear.  20,000: what a statement costs with no row.
    assert many <= 1.6 * 4 * few + 20_000, f"{few} steps on {small} entries, {many} on {large}"


@pytest.mark.parametrize("clause", CLAUSES)
def test_a_clause_costs_what_the_entries_cost(sizes, clause):
    query = ProtocolQuery.parse(clause, now=NOW)
    grows_with_the_entries(
        sizes, lambda b: b.list_entries(where=query, limit=50, kb_names=["test"])
    )
    grows_with_the_entries(sizes, lambda b: b.count_entries(where=query, kb_names=["test"]))


@pytest.mark.parametrize(("agg", "clause"), AGGREGATES)
def test_an_aggregate_costs_what_the_entries_cost(sizes, agg, clause):
    query = ProtocolQuery.parse(clause, agg, now=NOW)
    grows_with_the_entries(sizes, lambda b: b.aggregate(query, kb_names=["test"]))


def test_every_operator_is_asked():
    said = " ".join(CLAUSES)
    for name, protocol in PROTOCOLS.items():
        for word in (*protocol.operators, *protocol.predicates):
            assert f"{name}.{word}" in said
