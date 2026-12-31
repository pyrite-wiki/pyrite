"""A type satisfies a protocol through its slots, and every surface that says so agrees."""

from __future__ import annotations

import json

import pytest

from pyrite.config import KBConfig
from pyrite.protocols.bindings import bindings_for_type
from pyrite.schema import KBSchema
from pyrite.utils.yaml import dump_yaml
from tests._world import build_world
from tests.protocols import world


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "deals"
    root.mkdir()
    schema = {**world.SCHEMA, "name": "deals"}
    schema["types"] = {
        **world.SCHEMA["types"],
        "task": {"protocols": ["statusable", "prioritizable"]},
        "broken": {
            "fields": {"price": {"type": "date"}},
            "slots": {"quantifiable": {"value": "price", "unit": "EUR"}},
        },
    }
    (root / "kb.yaml").write_text(dump_yaml(schema))
    (root / "d1.md").write_text("---\nid: d1\ntype: deal\ntitle: D\namount: 3\n---\nx\n")
    made = build_world(
        tmp_path,
        kbs=[KBConfig(name="deals", path=root, kb_type="generic")],
        settings={"auto_embed": False},
    )
    yield made
    made.close()


def test_a_core_type_satisfies_through_its_class_and_says_so():
    """`task`'s fields come from Python mixins, which no other engine can read."""
    task = bindings_for_type("task", KBSchema.from_dict({"name": "k", "types": {"task": {}}}))
    assert {"statusable", "assignable", "temporal", "parentable"} <= task.satisfied
    assert "statusable" in task.by_class
    assert "prioritizable" not in task.by_class  # core's own field schema has it
    note = bindings_for_type("note", KBSchema.from_dict({"name": "k"}))
    assert note.satisfied == frozenset()


def test_protocol_check_reads_the_slots_first(env):
    done = env.cli("protocol", "check", "-k", "deals")
    said = " ".join(done.stdout.split())
    assert "deal satisfies 'quantifiable' (slots)" in said
    assert "deal satisfies 'temporal' (slots)" in said
    assert "task satisfies 'statusable' (nominal)" in said
    assert "only its Python class says so; declare one of its fields in kb.yaml: status" in said
    assert "slot 'value' cannot read field 'price': its type is 'date'" in said
    assert said.count("cannot read field") == 1
    assert done.exit_code == 1


def test_schema_validate_reports_a_slot_that_binds_nothing(env):
    said = " ".join(env.cli("schema", "validate", "-k", "deals").stdout.split())
    assert "[schema_slots]" in said and "cannot read field 'price'" in said


def test_protocol_show_names_slots_and_clauses(env):
    shown = json.loads(env.cli("protocol", "show", "quantifiable").stdout)
    assert {"slot": "value", "default": None, "satisfies": True, "takes": ["number", "text"]} in (
        shown["slots"]
    )
    assert "quantifiable.value" in shown["clauses"]
    said = " ".join(env.cli("protocol", "show", "temporal", "--format", "rich").stdout.split())
    assert "due: due_date" in said and "temporal.overlaps(FROM, TO)" in said
    assert "temporal" in env.cli("protocol", "list").stdout
    assert env.cli("protocol", "show", "nope").exit_code == 1


def test_the_agent_schema_shows_what_each_type_binds(env):
    shown = env.mcp("read")._dispatch_tool("kb_schema", {"kb_name": "deals"})["types"]
    assert shown["deal"]["bindings"]["quantifiable"] == {
        "value": "amount",
        "unit": "currency",
        "kind": "purpose",
    }
    assert shown["task"]["bindings"]["statusable"] == {"status": "status"}
    assert "bindings" not in shown["broken"]


def test_the_schema_a_reader_gets_is_the_schema_the_index_used(env):
    schema = env.config.get_kb("deals").kb_schema
    for name, info in schema.to_agent_schema(kb_type="generic")["types"].items():
        assert info.get("bindings", {}) == bindings_for_type(name, schema).shown()
