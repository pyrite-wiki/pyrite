"""`meta_fields: defaults` and the core and plugin defaults (#2569, ADR-0055 3a.1, 3a.11).

The defaults are a menu, not a behaviour: they take effect only through a
``defaults`` the KB author writes, top-level or on a type. Expected values are
ADR-0055's lists, written here by hand.
"""

from __future__ import annotations

import pytest

from pyrite.models.base import Entry
from pyrite.models.core_types import get_entry_class
from pyrite.models.task import TaskEntry
from pyrite.schema.kb_schema import KBSchema

# Only names dev already has at module level: the rest are imported in the
# tests that use them, so the behaviour tests collect without #2569 and fail
# on behaviour (verify-red).
from pyrite.schema.meta_fields import meta_fields_findings, meta_spec_for

#: ADR-0055 3a.1 (recorded decisions 8 to 14), by hand.
TASK_DEFAULTS = {
    "status_change_log",
    "agent_context",
    "evidence",
    "checkpoints",
    "created_at",
    "updated_at",
    "reviews",
    "qa_assessments",
}
EVERY_TYPE_DEFAULTS = {"created_at", "updated_at", "reviews", "qa_assessments"}
#: ADR-0055 3a.1's writer names, by hand.
WRITERS = {"checkpoints", "reviews", "qa_assessments"}


def _schema(data: dict) -> KBSchema:
    return KBSchema.from_dict(data)


# --- the published copy: conformance/meta-lists.json `defaults` --------------
#
# The one machine-readable list every engine expands `meta_fields: defaults`
# to (an interop test found two engines expanding it to different fields).
# Pyrite's models stay the code's home for it; these pin the file to them.

import json
from pathlib import Path

_LISTS = json.loads(
    (Path(__file__).resolve().parents[1] / "conformance" / "meta-lists.json").read_text("utf-8")
)


def _published(entry_type: str) -> set[str]:
    d = _LISTS["defaults"]
    return set(d["every_type"]) | set(d["types"].get(entry_type, ()))


def test_the_published_defaults_are_the_models_core_defaults():
    from pyrite.models.core_types import ENTRY_TYPE_REGISTRY

    d = _LISTS["defaults"]
    assert set(d["every_type"]) == set(Entry.meta_field_defaults)
    # Every core type, and every type the file singles out, expands as published.
    for type_name in sorted(set(ENTRY_TYPE_REGISTRY) | set(d["types"]) | {"task"}):
        cls = get_entry_class(type_name)
        assert _published(type_name) == set(cls.meta_field_defaults), type_name


def test_the_published_writer_names_are_the_code_s():
    from pyrite.schema.meta_fields import WRITER_NAMES

    d = _LISTS["defaults"]
    assert tuple(d["writer_names"]) == WRITER_NAMES
    assert set(d["writer_names"]) <= set(d["every_type"]) | {
        n for names in d["types"].values() for n in names
    }


def test_no_split_sub_key_is_a_default():
    """Core's defaults name whole fields and writers; a `sources[].verified`
    or `claims[].read` is declared by the KB author, never taken by `defaults`."""
    assert _LISTS["defaults"]["sub_keys"] == {}


def test_a_plugin_default_in_tree_adds_nothing_the_published_list_lacks():
    """The published list is core's; a plugin's defaults come from the plugin.
    That is only safe while no in-tree plugin adds a default of its own.

    A plugin that declares a default on a type core does not know passes only
    if the name is on `every_type`: that is intended, since `every_type` is what
    any type takes. The test must not pass vacuously: it asserts software-kb's
    `backlog_item` was seen, and fails with a message if the plugin is not loaded."""
    from pyrite.plugins import get_registry

    registry_defaults = get_registry().get_all_meta_field_defaults()
    assert "backlog_item" in registry_defaults, (
        "software-kb is not loaded in this environment, so no in-tree plugin default "
        "was checked; install the extensions (`pip install -e extensions/software-kb`) "
        f"-- saw only {sorted(registry_defaults)}"
    )
    for type_name, names in registry_defaults.items():
        assert set(names) <= _published(type_name), (type_name, set(names) - _published(type_name))


def test_the_writer_names_are_adr_0055s_three():
    from pyrite.schema.meta_fields import WRITER_NAMES

    assert set(WRITER_NAMES) == {"checkpoints", "reviews", "qa_assessments"}


@pytest.mark.parametrize("cls", [Entry, TaskEntry])
def test_every_core_default_is_a_key_pyrites_automation_writes(cls):
    """3a.11: a managed field, a timestamp, or one of the three writer names."""
    from pyrite.schema.meta_fields import WRITER_NAMES

    automation = set(cls.managed_fields) | {"created_at", "updated_at"} | set(WRITER_NAMES)
    assert cls.meta_field_defaults <= automation
    # Managed and meta are two facts: assigned_at is managed and stays in the file.
    assert "assigned_at" not in cls.meta_field_defaults


def test_core_declares_adr_0055s_defaults_on_the_model():
    assert set(TaskEntry.meta_field_defaults) == TASK_DEFAULTS
    assert set(get_entry_class("note").meta_field_defaults) == EVERY_TYPE_DEFAULTS


def test_top_level_defaults_opts_every_type_in_to_its_merged_defaults():
    schema = _schema({"meta_fields": "defaults", "types": {"task": {}}})
    task = meta_spec_for(schema, "task")
    note = meta_spec_for(schema, "note")
    # N6 (#2653): the writer names are declared, in `writers`, never `whole`.
    assert task is not None and set(task.whole) == TASK_DEFAULTS - WRITERS
    assert set(task.writers) == WRITERS
    assert note is not None and set(note.whole) == EVERY_TYPE_DEFAULTS - WRITERS
    assert set(note.writers) == {"reviews", "qa_assessments"}
    assert not meta_fields_findings(schema)


def test_a_types_own_defaults_opts_only_that_type_in():
    schema = _schema({"types": {"task": {"meta_fields": "defaults"}, "note": {}}})
    task = meta_spec_for(schema, "task")
    assert task is not None and set(task.whole) | set(task.writers) == TASK_DEFAULTS
    assert meta_spec_for(schema, "note") is None


def test_a_types_list_replaces_the_defaults_and_an_empty_list_takes_it_out():
    from pyrite.schema.meta_fields import defaults_left_out

    schema = _schema(
        {
            "meta_fields": "defaults",
            "types": {
                "task": {"meta_fields": ["status_change_log", "revision_log"]},
                "note": {"meta_fields": []},
            },
        }
    )
    task = meta_spec_for(schema, "task")
    assert task is not None and set(task.whole) == {"status_change_log", "revision_log"}
    assert meta_spec_for(schema, "note") is None
    assert defaults_left_out(schema, "task") == sorted(
        TASK_DEFAULTS - {"status_change_log", "revision_log"}
    )
    assert defaults_left_out(schema, "note") == sorted(EVERY_TYPE_DEFAULTS)


def test_no_meta_fields_anywhere_means_the_defaults_move_nothing():
    from pyrite.schema.meta_fields import defaults_left_out

    schema = _schema({"types": {"task": {}}})
    assert meta_spec_for(schema, "task") is None
    assert defaults_left_out(schema, "task") == []


def test_software_kb_declares_reviews_on_backlog_item():
    from pyrite.schema.meta_fields import merged_defaults

    from pyrite.plugins import get_registry

    declared = get_registry().get_all_meta_field_defaults()
    assert "reviews" in declared.get("backlog_item", ())
    assert "reviews" in merged_defaults(_schema({}), "backlog_item")


@pytest.mark.parametrize("name", ["checkpoints", "reviews", "qa_assessments"])
def test_a_type_with_a_field_of_a_writer_name_that_lists_it_is_refused_as_ambiguous(name):
    schema = _schema(
        {"types": {"note": {"fields": {name: {"type": "list"}}, "meta_fields": [name, "x_log"]}}}
    )
    spec = meta_spec_for(schema, "note")
    assert spec is not None and set(spec.whole) == {"x_log"}
    (finding,) = meta_fields_findings(schema)
    assert finding["severity"] == "error"
    assert f"`{name}`" in finding["message"] and "ambiguous" in finding["message"]


def test_defaults_on_a_type_with_a_field_of_a_writer_name_leave_that_name_out():
    schema = _schema({"meta_fields": "defaults", "types": {"note": {"fields": {"reviews": {}}}}})
    spec = meta_spec_for(schema, "note")
    assert spec is not None and set(spec.whole) == {"created_at", "updated_at"}
    assert spec.writers == {"qa_assessments"}  # N6: `reviews` refused, not a writer either
    assert any("ambiguous" in f["message"] for f in meta_fields_findings(schema))


def test_n6_a_writer_name_is_a_writer_never_a_whole_field():
    """N6 (#2653): a writer name in `meta_fields` goes to `MetaSpec.writers`,
    never `whole`, so no reader takes a file's `reviews:` key as meta. A
    type that declares only writer names is still opted in."""
    schema = _schema({"types": {"note": {"meta_fields": ["reviews", "x_log"]}}})
    spec = meta_spec_for(schema, "note")
    assert spec is not None and spec.whole == {"x_log"} and spec.writers == {"reviews"}
    only = meta_spec_for(_schema({"types": {"note": {"meta_fields": ["checkpoints"]}}}), "note")
    assert only is not None and only.whole == frozenset() and only.writers == {"checkpoints"}
