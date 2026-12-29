"""Plugins above the line: hooks, validators and what a plugin is handed.

The same host runs over an engine that never calls up (ADR-0058 decision 4),
so nothing here depends on which engine it is.
"""

from __future__ import annotations

from typing import ClassVar

import pytest

from pyrite.engine import Caller
from pyrite.engine.host import Host
from pyrite.engine.native import NativeEngine
from pyrite.exceptions import (
    ConflictError,
    DroppedHookRefusedError,
    Forbidden,
    KBNotFoundError,
    PyriteError,
    SchemaViolationError,
)
from pyrite.plugins.registry import PluginRegistry
from pyrite.storage.plugin_state import PluginState

from .conftest import READ, WRITE
from .test_plugin_state import ADD, VOTE


def put(field, value):
    return [{"op": "set", "field": field, "value": value}]


class Demo:
    """A plugin written against ``Call`` alone."""

    name = "demo"
    engine_verbs: ClassVar[set[str]] = {"read"}

    def __init__(self):
        self.seen, self.refuse, self.boom, self.kept = [], None, False, []

    def get_db_tables(self):
        return [VOTE]

    def get_hooks(self):
        return {
            "before_save": [self.before_save],
            "after_save": [self.after],
            "before_delete": [self.before_delete],
            "after_delete": [self.after],
        }

    def get_validators(self):
        return [self.check]

    def before_save(self, entry, call):
        self.kept.append(call)
        self.seen.append(("before_save", call.operation, entry.id, call.get("old_status")))
        if self.refuse:
            raise self.refuse
        if call.operation == "create" and entry.entry_type == "org":
            entry.metadata["owner"] = call.acting
        if call.operation == "update":
            entry.title = "a hook does not change an update"
        return entry

    def before_delete(self, entry, call):
        self.seen.append(("before_delete", call.operation, entry.id, None))
        if self.refuse:
            raise self.refuse
        return entry

    def after(self, entry, call):
        self.seen.append(("after", call.operation, entry.id, entry.title))
        if self.boom:
            raise RuntimeError("an after hook failed")
        call.state.execute(ADD, (call.kb, entry.id, call.acting or "?", 1))

    def check(self, entry_type, fields, ctx):
        if fields.get("amount") == 13:
            return [{"field": "amount", "rule": "unlucky", "message": "13 is unlucky"}]
        if fields.get("amount") == 12:
            return [{"field": "amount", "message": "nearly", "severity": "warning"}]
        return []


@pytest.fixture
def plugin():
    return Demo()


@pytest.fixture
def registry(plugin):
    made = PluginRegistry()
    made._discovered = True
    made.register(plugin)
    return made


@pytest.fixture
def state(tmp_path):
    made = PluginState(tmp_path / "state.db", "demo", [VOTE])
    made.ensure()
    return made


@pytest.fixture
def host(engine, registry, state):
    below = NativeEngine(engine._config, engine._db, plugins=False)
    return Host(below, registry, state={"demo": state})


@pytest.fixture
def writer(host):
    return host.session(Caller(acting="user:ann", grants={"open": WRITE, "secret": READ}))


def votes(state):
    with state.bound(None, None) as sql:
        return [
            tuple(r.values()) for r in sql.execute("SELECT kb_name, entry_id, who FROM demo_vote")
        ]


def test_a_create_runs_the_hooks_and_writes_what_they_filled_in(writer, plugin, state, kbs):
    done = writer.call(
        "entry.create", kb="open", type="org", fields={"title": "Acme"}, body="Text."
    )
    new = done["entry"]["id"]
    assert plugin.seen == [
        ("before_save", "create", new, None),
        ("after", "create", new, "Acme"),
    ]
    assert "owner: user:ann" in (kbs["open"] / done["entry"]["path"]).read_text()
    assert votes(state) == [("open", new, "user:ann")]


def test_an_update_is_judged_and_a_hook_cannot_change_it(writer, plugin, kbs):
    before = (kbs["open"] / "t1.md").read_text()
    done = writer.call("entry.edit", kb="open", id="t1", ops=put("priority", "low"))
    assert done["changed"]
    assert plugin.seen == [
        ("before_save", "update", "t1", "open"),
        ("after", "update", "t1", "Title t1"),
    ]
    assert (kbs["open"] / "t1.md").read_text() == before.replace("high", "low")


def test_an_edit_that_changes_nothing_runs_no_hook(writer, plugin):
    done = writer.call("entry.edit", kb="open", id="t1", ops=put("priority", "high"))
    assert not done["changed"]
    assert plugin.seen == []


@pytest.mark.parametrize(
    ("op", "params"),
    [
        ("entry.create", {"type": "org", "fields": {"title": "Acme"}}),
        ("entry.edit", {"id": "o1", "ops": put("importance", 2)}),
        ("entry.delete", {"id": "o1"}),
    ],
)
def test_a_before_hook_that_refuses_leaves_the_kb_as_it_was(writer, plugin, kbs, op, params):
    before = {p.name: p.read_bytes() for p in kbs["open"].rglob("*.md")}
    plugin.refuse = Forbidden("not today")
    with pytest.raises(Forbidden, match="not today"):
        writer.call(op, {"kb": "open", **params})
    assert {p.name: p.read_bytes() for p in kbs["open"].rglob("*.md")} == before


def test_an_after_hook_that_fails_does_not_undo_the_write(writer, plugin, state, kbs):
    plugin.boom = True
    writer.call("entry.delete", kb="open", id="o2")
    assert not (kbs["open"] / "o2.md").exists()
    assert votes(state) == []


def test_validators_refuse_and_warn(writer, kbs):
    with pytest.raises(SchemaViolationError, match="13 is unlucky"):
        writer.call("entry.edit", kb="open", id="d1", ops=put("amount", 13))
    assert "13" not in (kbs["open"] / "d1.md").read_text()
    done = writer.call("entry.edit", kb="open", id="d1", ops=put("amount", 12))
    assert "nearly" in done["warnings"]


def test_a_dry_run_is_judged_and_writes_nothing(writer, plugin, state, kbs):
    before = (kbs["open"] / "d1.md").read_bytes()
    with pytest.raises(SchemaViolationError):
        writer.call("entry.edit", kb="open", id="d1", ops=put("amount", 13), dry_run=True)
    would = writer.call("entry.edit", kb="open", id="d1", ops=put("amount", 5), dry_run=True)
    assert would["changed"] and (kbs["open"] / "d1.md").read_bytes() == before
    assert [s[0] for s in plugin.seen] == ["before_save", "before_save"]


def test_a_file_that_moves_while_hooks_run_is_judged_again(writer, plugin, kbs):
    path, judged = kbs["open"] / "t1.md", []

    def meddle(entry, call):
        judged.append(entry.priority)
        if len(judged) == 1:
            path.write_text(path.read_text().replace("high", "critical"))
        return entry

    plugin.before_save = meddle
    writer._HostSession__host._plugins.register(plugin)
    writer.call("entry.edit", kb="open", id="t1", ops=put("assignee", "ann"))
    assert len(judged) == 2 and judged[0] != judged[1]
    assert "critical" in path.read_text() and "assignee: ann" in path.read_text()


def test_a_callers_own_hash_is_never_retried(writer, plugin, kbs):
    held = writer.call("entry.get", kb="open", id="t1")["entry"]["content_hash"]
    path = kbs["open"] / "t1.md"
    path.write_text(path.read_text().replace("high", "critical"))
    with pytest.raises(ConflictError):
        writer.call("entry.edit", kb="open", id="t1", ops=put("assignee", "ann"), if_hash=held)


def test_a_hook_dropped_at_registration_refuses_the_write(host, engine, state):
    class Wrong(Demo):
        def get_hooks(self):
            return {"before_save": [lambda entry: entry]}

    registry = PluginRegistry()
    registry._discovered = True
    registry.register(Wrong())
    session = Host(host.engine, registry, state={"demo": state}).session(Caller.operator())
    with pytest.raises(DroppedHookRefusedError):
        session.call("entry.create", kb="open", type="org", fields={"title": "Acme"})


# -- what a plugin is handed --------------------------------------------------


def test_a_call_carries_no_database_config_or_path(writer, plugin):
    writer.call("entry.edit", kb="open", id="o1", ops=put("importance", 2))
    call = plugin.kept[0]
    for name in ("db", "config", "kb_service", "engine", "host", "kb_path"):
        assert not hasattr(call, name)
        assert call.get(name) is None


def test_a_plugin_gets_the_callers_reach_and_its_own_verbs(writer, plugin):
    writer.call("entry.edit", kb="open", id="o1", ops=put("importance", 2))
    call = plugin.kept[0]
    assert {h["kb"] for h in call.index.query(limit=50)["hits"]} == {"open", "secret"}
    # The caller may write; this plugin did not declare it.
    with pytest.raises(Forbidden):
        call.session.call("entry.edit", kb="open", id="o1", ops=put("importance", 9))


def test_a_plugin_never_sees_past_the_caller(host, plugin):
    call = host.call(Caller(acting="user:peer", grants={"open": READ}), plugin)
    assert {h["kb"] for h in call.index.every()} == {"open"}
    assert call.index.query(agg="sum(quantifiable.value) by quantifiable.unit")["groups"]
    with pytest.raises(KBNotFoundError):
        call.session.call("entry.get", kb="secret", id="s1")
    call.state.close()


def test_the_index_port_answers_types_by_protocol(host, plugin):
    call = host.call(Caller.operator(), plugin)
    assert "deal" in call.index.types_satisfying("quantifiable")
    assert call.index.types_satisfying("quantifiable", "identifiable") == set()
    call.state.close()


def test_cores_own_rules_stay_below_the_line(host, kbs):
    """A task's state machine is not a plugin: the engine refuses it itself."""
    before = (kbs["open"] / "t1.md").read_text()
    with pytest.raises(PyriteError):
        host.engine.execute(
            "entry.edit",
            {"kb": "open", "id": "t1", "ops": put("status", "done"), "if_hash": None}
            | {"dry_run": False},
            Caller.operator(),
        )
    assert (kbs["open"] / "t1.md").read_text() == before
