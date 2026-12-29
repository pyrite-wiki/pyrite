"""The Postgres half of ``tests/protocols/test_cost.py``: rows its plans touch.

``EXPLAIN (ANALYZE)`` counts them, so this needs no clock either. A planner that
has lost its statistics joins by looping, and nothing in an answer shows it
(LESSONS L37).
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import event

from pyrite.protocols.query import ProtocolQuery
from tests.protocols import test_cost as cost

NEEDS_POSTGRES = "Postgres only: SQLite's half counts its own steps"


def touched(node: dict) -> float:
    own = sum(node.get(k, 0) for k in ("Actual Rows", "Rows Removed by Filter"))
    own += node.get("Rows Removed by Join Filter", 0) + node.get("Rows Removed by Index Recheck", 0)
    return own * node.get("Actual Loops", 1) + sum(touched(n) for n in node.get("Plans", []))


class Postgres:
    def __init__(self, backend):
        self.backend = backend
        self.cursor = backend._session.connection().connection.driver_connection.cursor()
        self.said: list = []
        event.listen(
            backend._session.get_bind(),
            "before_cursor_execute",
            lambda c, cur, statement, params, ctx, many: self.said.append((statement, params)),
        )

    def columns(self, table: str) -> list[str]:
        self.cursor.execute(f"SELECT * FROM {table} LIMIT 0")
        return [c.name for c in self.cursor.description]

    def grow(self, first: int, last: int) -> int:
        cost.copy_rows(self.cursor.execute, self.columns, first, last)
        self.cursor.execute("ANALYZE")
        self.cursor.execute("SELECT count(*) FROM entry")
        return self.cursor.fetchone()[0]

    def rows(self, ask) -> float:
        self.said.clear()
        ask()
        total = 0.0
        for statement, params in list(self.said):
            if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                self.cursor.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", params)
                plan = self.cursor.fetchone()[0]
                total += touched((plan if isinstance(plan, list) else json.loads(plan))[0]["Plan"])
        return total

    def each(self) -> dict[str, float]:
        out = {}
        for clause in cost.CLAUSES:
            query = ProtocolQuery.parse(clause, now=cost.NOW)
            out[clause] = self.rows(
                lambda q=query: self.backend.list_entries(where=q, limit=50, kb_names=["test"])
            )
        for agg, clause in cost.AGGREGATES:
            query = ProtocolQuery.parse(clause, agg, now=cost.NOW)
            out[f"{agg} | {clause}"] = self.rows(
                lambda q=query: self.backend.aggregate(q, kb_names=["test"])
            )
        return out


def test_no_plan_reads_a_table_again_for_each_row_of_another(backend):
    if type(backend).__name__ != "PostgresBackend":
        pytest.skip(NEEDS_POSTGRES)
    cost.fill(backend)
    postgres = Postgres(backend)
    small, few = postgres.grow(1, 4), postgres.each()
    large, many = postgres.grow(5, 19), postgres.each()
    assert large == 4 * small
    over = {k: (few[k], many[k]) for k in few if many[k] > 1.6 * 4 * few[k] + 2_000}
    assert not over
