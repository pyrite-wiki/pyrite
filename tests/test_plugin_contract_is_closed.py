"""The extension contract's method names, pinned while ADR-0056 is open (its decision D20).

A new capability for extensions is a slot a type binds, an attribute, or a name
in ``pyrite.plugin_api``: not a 22nd method. A name leaves this list only with
a release that warned first; today that is ``get_protocols`` alone (D13).
"""

from __future__ import annotations

import inspect
import warnings

import pytest

from pyrite.plugins import get_registry
from pyrite.plugins.protocol import PyritePlugin
from pyrite.plugins.registry import PluginRegistry

SUPPORTED = {
    "get_cli_commands",
    "get_collection_types",
    "get_db_tables",
    "get_entry_types",
    "get_field_schemas",
    "get_hooks",
    "get_kb_presets",
    "get_kb_types",
    "get_mcp_tools",
    "get_meta_field_defaults",
    "get_migrations",
    "get_orient_supplement",
    "get_relationship_types",
    "get_rubric_checkers",
    "get_type_mappings",
    "get_type_metadata",
    "get_validators",
    "get_workflows",
    "set_context",
}
#: Works on the native engine only: it adds columns to that engine's index.
NATIVE_ONLY = {"get_db_columns"}
#: Warns at registration; removed in 0.30.
WITHDRAWN = {"get_protocols"}


def test_the_contract_has_no_method_that_is_not_listed():
    named = {
        name
        for name, _ in inspect.getmembers(PyritePlugin, inspect.isfunction)
        if not name.startswith("_")
    }
    assert named == SUPPORTED | NATIVE_ONLY | WITHDRAWN, (
        "PyritePlugin's methods changed. ADR-0056 (D20) closes the list: give the capability as a "
        "slot, an attribute or a name in pyrite.plugin_api, or take the change to the ADR"
    )


def test_a_plugin_with_get_protocols_is_told_once_what_replaces_it():
    class Old:
        name = "old"

        def get_protocols(self):
            return {}

    registry = PluginRegistry()
    registry._discovered = True
    with pytest.warns(DeprecationWarning, match="removed in 0.30.*slots") as said:
        registry.register(Old())
    assert len(said) == 1


def test_the_extensions_in_this_repository_warn_of_nothing():
    names = get_registry().list_plugins()
    assert names
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        registry = PluginRegistry()
        registry.discover(strict=True)
    assert registry.list_plugins() == names
