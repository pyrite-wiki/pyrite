"""A plugin's own tables, held to one caller (ADR-0060 decision 10; questions 8 to 10)."""

from __future__ import annotations

import re
import sqlite3

import pytest

from pyrite.exceptions import ConflictError, Forbidden, PyriteError
from pyrite.storage.plugin_state import PluginState, PluginTablesBehindError

VOTE = {
    "name": "demo_vote",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True},
        {"name": "kb_name", "type": "TEXT", "nullable": False},
        {"name": "entry_id", "type": "TEXT", "nullable": False},
        {"name": "who", "type": "TEXT", "nullable": False},
        {"name": "value", "type": "INTEGER", "nullable": False},
    ],
    "indexes": [{"columns": ["kb_name", "entry_id", "who"], "unique": True}],
}
ADD = "INSERT INTO demo_vote (kb_name, entry_id, who, value) VALUES (?, ?, ?, ?)"
ALL = "SELECT kb_name, entry_id, who, value FROM demo_vote ORDER BY kb_name, entry_id, who"


@pytest.fixture
def state(tmp_path):
    with sqlite3.connect(tmp_path / "index.db") as core:
        core.execute("CREATE TABLE entry (id text, kb_name text)")
        core.execute("INSERT INTO entry VALUES ('s1', 'secret')")
    state = PluginState(tmp_path / "index.db", "demo", [VOTE])
    state.ensure()
    with state.bound(None, None) as sql:
        sql.execute(ADD, ("open", "a", "ann", 1))
        sql.execute(ADD, ("secret", "s1", "ann", 1))
        sql.execute(ADD, ("secret", "s1", "bob", 1))
    return state


def rows(handle, sql=ALL, params=()):
    return [tuple(r.values()) for r in handle.execute(sql, params)]


def test_a_read_returns_only_rows_of_kbs_the_caller_reads(state):
    with state.bound({"open"}, set()) as sql:
        assert rows(sql) == [("open", "a", "ann", 1)]
        assert rows(sql, "SELECT count(*) FROM demo_vote") == [(1,)]
        assert rows(sql, "SELECT sum(value) FROM demo_vote WHERE entry_id = 's1'") == [(None,)]
        with_cte = "WITH v AS (SELECT * FROM demo_vote) SELECT count(*) FROM v JOIN demo_vote"
        assert rows(sql, with_cte) == [(1,)]
    with state.bound(set(), set()) as sql:
        assert rows(sql) == []


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM main.demo_vote",
        "SELECT * FROM entry",
        "SELECT * FROM demo_vote UNION SELECT 1, id, kb_name, 1, 1 FROM entry",
        "SELECT * FROM sqlite_master",
        "SELECT * FROM sqlite_temp_master",
        "SELECT sql FROM temp.sqlite_master",
        "SELECT * FROM _reads",
        "INSERT INTO _reads VALUES ('secret')",
        "SELECT * FROM demo_vote__change",
        "SELECT * FROM demo_vote__write",
        "INSERT INTO demo_vote__write (_op, _at) VALUES ('d', 2)",
        "WITH demo_vote__write_d AS (SELECT 'd' AS o, 2 AS a) "
        "INSERT INTO demo_vote__write (_op, _at) SELECT o, a FROM demo_vote__write_d",
        "PRAGMA database_list",
        "SELECT * FROM pragma_database_list",
        "SELECT * FROM plugin_table",
        "ATTACH DATABASE 'x.db' AS x",
        "DROP VIEW demo_vote",
        "CREATE TEMP TABLE mine (x)",
        "WITH demo_vote AS (SELECT * FROM main.demo_vote) SELECT * FROM demo_vote",
        "WITH demo_vote AS (SELECT * FROM entry) SELECT * FROM demo_vote",
        "WITH demo_vote AS (SELECT * FROM demo_vote__change) SELECT * FROM demo_vote",
        "SELECT x.* FROM (SELECT * FROM entry) AS x",
        "SELECT (SELECT count(*) FROM entry)",
        "SELECT count(*) FROM entry",
        "UPDATE demo_vote SET value = (SELECT count(*) FROM entry)",
        "INSERT INTO entry VALUES ('x', 'open')",
    ],
)
def test_no_statement_reaches_round_the_views(state, statement):
    with state.bound({"open"}, {"open"}) as sql, pytest.raises(PyriteError):
        sql.execute(statement)


def test_a_write_lands_only_in_kbs_the_caller_writes(state):
    with state.bound({"open", "secret"}, {"open"}) as sql:
        sql.execute(ADD, ("open", "b", "ann", 1))
        for bad, params in (
            (ADD, ("secret", "x", "ann", 1)),
            ("UPDATE demo_vote SET value = 5 WHERE kb_name = ?", ("secret",)),
            ("UPDATE demo_vote SET kb_name = 'secret' WHERE entry_id = ?", ("b",)),
            ("DELETE FROM demo_vote WHERE kb_name = ?", ("secret",)),
        ):
            with pytest.raises(Forbidden):
                sql.execute(bad, params)
    with state.bound(None, None) as sql:
        assert len(rows(sql)) == 4


def test_a_write_to_an_unreadable_row_finds_nothing(state):
    with state.bound({"open"}, {"open", "secret"}) as sql:
        sql.execute("UPDATE demo_vote SET value = 9")
        sql.execute("DELETE FROM demo_vote WHERE entry_id = 's1'")
    with state.bound(None, None) as sql:
        assert [r[3] for r in rows(sql)] == [9, 1, 1]


NEW = "(id, kb_name, entry_id, who, value) VALUES (2, 'open', 'mine', 'eve', 9)"


@pytest.mark.parametrize("readable", [{"open"}, {"open", "secret"}])
@pytest.mark.parametrize(
    "statement",
    [
        f"INSERT OR REPLACE INTO demo_vote {NEW}",
        f"REPLACE INTO demo_vote {NEW}",
        f"INSERT INTO demo_vote {NEW}",
        "UPDATE OR REPLACE demo_vote SET id = 2 WHERE entry_id = 'a'",
        "UPDATE demo_vote SET id = 2 WHERE entry_id = 'a'",
    ],
)
def test_a_conflict_clause_replaces_no_row_of_a_kb_the_caller_does_not_write(
    state, statement, readable
):
    """The clause of the statement outranks the trigger's own INSERT."""
    with state.bound(None, None) as sql:
        before = rows(sql)
    with pytest.raises(ConflictError), state.bound(readable, {"open"}) as sql:
        sql.execute(statement)
    with state.bound(None, None) as sql:
        assert rows(sql) == before


def test_nor_through_a_unique_index(tmp_path):
    once = {**VOTE, "indexes": [{"columns": ["who"], "unique": True}]}
    state = PluginState(tmp_path / "other.db", "demo", [once])
    state.ensure()
    with state.bound(None, None) as sql:
        sql.execute(ADD, ("secret", "s1", "ann", 1))
    replace = ADD.replace("INSERT", "INSERT OR REPLACE")
    with pytest.raises(ConflictError), state.bound({"open"}, {"open"}) as sql:
        sql.execute(replace, ("open", "a", "ann", 2))
    with state.bound(None, None) as sql:
        assert rows(sql) == [("secret", "s1", "ann", 1)]


def test_a_conflict_clause_works_on_rows_the_caller_writes(state):
    with state.bound({"open"}, {"open"}) as sql:
        sql.execute(ADD.replace("INSERT", "INSERT OR REPLACE"), ("open", "a", "ann", 5))
        assert rows(sql) == [("open", "a", "ann", 5)]
        sql.execute(ADD.replace("INSERT", "INSERT OR IGNORE"), ("open", "a", "ann", 6))
        assert rows(sql) == [("open", "a", "ann", 5)]


def test_a_row_of_no_kb_is_not_written(tmp_path):
    loose = {**VOTE, "columns": [{**c, "nullable": True} for c in VOTE["columns"][1:]]}
    loose["columns"].insert(0, VOTE["columns"][0])
    state = PluginState(tmp_path / "other.db", "demo", [loose])
    state.ensure()
    with state.bound({"open"}, {"open"}) as sql:
        with pytest.raises(Forbidden):
            sql.execute(ADD, (None, "a", "ann", 1))
        sql.execute(ADD, ("open", "a", "ann", 1))
        with pytest.raises(Forbidden):
            sql.execute("UPDATE demo_vote SET kb_name = NULL")


@pytest.mark.parametrize("before", ["", " ", ";", "/* a */ ", "-- a\n", "\ufeff", "/**/;\n --\n"])
@pytest.mark.parametrize("explain", ["EXPLAIN", "explain query plan"])
def test_no_statement_is_explained(state, before, explain):
    """The plan names what the views stand for, which is what keeps it out of reach."""
    with state.bound({"open"}, {"open"}) as sql:
        with pytest.raises(Forbidden):
            sql.execute(f"{before}{explain} SELECT * FROM demo_vote")
        if before != "\ufeff":
            assert rows(sql, f"{before}SELECT count(*) FROM demo_vote") == [(1,)]


@pytest.mark.parametrize("spell", [str, str.upper, lambda name: f'"{name}"'])
def test_a_name_that_is_kept_for_the_views_is_refused(state, spell):
    with state.bound({"open"}, {"open"}) as sql:
        real, mine = spell(sql._real), spell(f"{sql._real}_x".replace('"', ""))
        for statement in (
            f"WITH {mine} AS (SELECT * FROM {real}.demo_vote) SELECT * FROM {mine}",
            f"SELECT * FROM {real}.demo_vote",
            f"DELETE FROM {real}.demo_vote",
        ):
            with pytest.raises(Forbidden):
                sql.execute(statement)


def test_a_name_of_the_views_that_write_reads_nothing(state):
    for op in "iud":
        port = f"demo_vote__write_{op}"
        with state.bound({"open"}, {"open"}) as sql:
            assert (
                rows(sql, f"WITH {port} AS (SELECT * FROM demo_vote__write) SELECT * FROM {port}")
                == []
            )
            with pytest.raises(Forbidden):
                sql.execute(
                    f"WITH {port} AS (SELECT * FROM demo_vote__change) SELECT * FROM {port}"
                )


@pytest.mark.parametrize("change_set", [None, "draft"])
def test_no_trigger_names_the_database_it_writes_to(state, change_set):
    """SQLite 3.45 refuses `INSERT INTO db.table` in a trigger, and 3.55 takes it."""
    with state.bound(None, None, change_set=change_set) as sql:
        sql._conn.set_authorizer(None)
        said = sql._conn.execute("SELECT sql FROM temp.sqlite_master WHERE type = 'trigger'")
        writes = [
            target
            for (text,) in said
            for target in re.findall(r"(?:INSERT INTO|UPDATE|DELETE FROM) ([\w.]+)", text)
        ]
    assert len(writes) >= 3 and not [target for target in writes if "." in target]


def test_an_error_rolls_the_call_back(state):
    with pytest.raises(ConflictError), state.bound(None, None) as sql:
        sql.execute(ADD, ("open", "c", "ann", 1))
        sql.execute(ADD, ("open", "a", "ann", 1))
    with state.bound(None, None) as sql:
        assert "c" not in {r[1] for r in rows(sql)}


def test_upsert_is_the_one_statement_a_view_cannot_take(state):
    clash = ADD + " ON CONFLICT (kb_name, entry_id, who) DO UPDATE SET value = -1"
    key = {"kb_name": "open", "entry_id": "a", "who": "ann"}
    with state.bound(None, None) as sql:
        with pytest.raises(PyriteError):
            sql.execute(clash, ("open", "a", "ann", 1))
        sql.upsert("demo_vote", key, {"value": -1})
        sql.upsert("demo_vote", {**key, "who": "cat"}, {"value": 1})
        assert rows(sql)[:2] == [("open", "a", "ann", -1), ("open", "a", "cat", 1)]


def test_a_change_set_sees_its_own_rows_and_nobody_else_does(state):
    before = None
    with state.bound(None, None) as sql:
        before = rows(sql)
    with state.bound(None, None, change_set="cs1") as sql:
        sql.execute(ADD, ("open", "new", "ann", 1))
        sql.execute("UPDATE demo_vote SET value = 7 WHERE entry_id = 'a'")
        sql.execute("DELETE FROM demo_vote WHERE who = 'bob'")
        sql.execute("UPDATE demo_vote SET value = 3 WHERE entry_id = 'new'")
    changed = [("open", "a", "ann", 7), ("open", "new", "ann", 3), ("secret", "s1", "ann", 1)]
    with state.bound(None, None, change_set="cs1") as sql:
        assert rows(sql) == changed
    with state.bound(None, None) as sql:
        assert rows(sql) == before
    with state.bound(None, None, change_set="cs2") as sql:
        assert rows(sql) == before
    state.land("cs1")
    with state.bound(None, None) as sql:
        assert rows(sql) == changed


def test_a_change_set_is_scoped_like_everything_else(state):
    with state.bound(None, None, change_set="cs1") as sql:
        sql.execute(ADD, ("secret", "new", "ann", 1))
        sql.execute("UPDATE demo_vote SET value = 7 WHERE entry_id = 's1'")
    with state.bound({"open"}, {"open"}, change_set="cs1") as sql:
        assert rows(sql) == [("open", "a", "ann", 1)]


@pytest.mark.parametrize(
    "borrow",
    [
        f"INSERT INTO demo_vote {NEW}",
        "UPDATE demo_vote SET id = 2 WHERE entry_id = 'a'",
    ],
)
def test_a_change_set_cannot_borrow_the_key_of_a_row_out_of_reach(state, borrow):
    """Row 2 is of ``secret``. A row that took its key in a change set, changed
    there once more, would replace it when the change set lands."""
    with state.bound({"open"}, {"open"}, change_set="cs1") as sql:
        sql.execute(borrow)
        sql.execute("UPDATE demo_vote SET value = 5")
        sql.execute("DELETE FROM demo_vote WHERE id = 2")
    state.land("cs1")
    with state.bound({"secret"}, set()) as sql:
        assert rows(sql) == [("secret", "s1", "ann", 1), ("secret", "s1", "bob", 1)]


def test_a_new_shape_waits_for_the_operator(state, tmp_path):
    grown = {
        **VOTE,
        "columns": [*VOTE["columns"], {"name": "note", "type": "TEXT"}],
        "version": 2,
        "migrations": {2: ("a note on each vote", ["ALTER TABLE demo_vote ADD COLUMN note TEXT"])},
    }
    newer = PluginState(tmp_path / "index.db", "demo", [grown])
    with pytest.raises(PluginTablesBehindError):
        newer.ensure()
    assert newer.migrate() == ["demo_vote 2: a note on each vote"]
    newer.ensure()
    with newer.bound(None, None) as sql:
        assert len(sql.execute("SELECT note FROM demo_vote")) == 3
    assert newer.migrate() == []


def test_a_table_must_say_whose_it_is_and_which_kb_a_row_is_of(tmp_path):
    with pytest.raises(PyriteError):
        PluginState(tmp_path / "x.db", "other", [VOTE])
    with pytest.raises(PyriteError):
        PluginState(tmp_path / "x.db", "demo", [{**VOTE, "columns": VOTE["columns"][:1]}])
