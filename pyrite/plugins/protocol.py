"""
Plugin Protocol

Defines the interface that pyrite plugins must implement.
Plugins can provide any subset of these capabilities.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from .context import PluginContext

# The plugin validator contract (checked at registration in PluginRegistry,
# see `_conforms_to` / `register`): a validator binds
# ``(entry_type: str, fields: dict, ctx: dict)`` and returns a list of issue
# dicts, each with a ``message`` (or ``field``) key and an optional
# ``severity`` key (``"warning"``, or omitted/anything else for an error).
# There is exactly one contract; the legacy 2-argument
# ``(entry_type, fields)`` form is not supported (#379, #376, #48).
Validator = Callable[[str, dict, dict], list[dict]]

# Hooks bind ``(entry, ctx)``; see PyritePlugin.get_hooks for the lifecycle
# contract. HookRunner owns before-hook propagation and after-hook logging.
Hook = Callable[[Any, dict], Any]


@runtime_checkable
class PyritePlugin(Protocol):
    """
    Protocol for pyrite plugins.

    Plugins extend pyrite with domain-specific functionality.
    All methods are optional — implement only what you need.

    Example plugin:

        class JournalismPlugin:
            name = "journalism"

            def get_entry_types(self):
                return {"investigation": InvestigationEntry}

            def get_cli_commands(self):
                return [("timeline", timeline_command)]
    """

    name: str

    def get_entry_types(self) -> dict[str, type]:
        """
        Return custom entry types.

        Returns:
            Dict mapping type name to Entry subclass.
            Example: {"investigation": InvestigationEntry}

        A type's loader (``from_frontmatter``) should convert leniently
        (``pyrite.utils.parse.safe_int``) or keep a value as written, and
        leave the judgement to a validator, whose finding on a field a write
        does not touch is a warning (ADR-0042 decision 8). A loader that
        raises makes the file read-only through Pyrite until it is fixed by
        hand: reads return the declared type without the refused fields, and
        every write is refused with ``ENTRY_UNREADABLE`` (decision 8a).

        A loader must accept a mapping of only ``type``, ``id`` and ``title``:
        a partial read probes the loader with those base keys first, and a
        loader that refuses them makes the read answer ``ENTRY_UNREADABLE``
        instead of listing the refused fields (#1855).
        """
        ...

    def get_type_mappings(self) -> dict[str, str]:
        """
        Return the core types this plugin stores as one of its own (#468).

        Optional. Returns:
            Dict mapping a core type name to one of this plugin's entry types.
            Example: {"event": "investigation_event"}

        A create that names the core type in a KB this plugin is active for
        (``get_kb_types``) stores the plugin's type instead -- in a KB whose
        ``kb.yaml`` declares types, only when it declares both. Nothing else
        maps a type: subclassing a core class does NOT (a ``NoteEntry``
        subclass that only reuses its fields leaves ``note`` alone). Checked
        at load: the key must be a core type, the value one of this plugin's
        ``get_entry_types``, the plugin must name at least one KB type, and
        no two plugins active for an overlapping KB type may map the same
        core type (refused, naming both). ``orient`` and ``kb_schema`` show
        the pairs a KB applies as ``type_mappings``.
        Needs the SCHEMA capability.
        """
        ...

    def get_kb_types(self) -> list[str]:
        """
        Return custom KB type identifiers.

        Returns:
            List of KB type strings this plugin supports.
            Example: ["investigative", "osint"]
        """
        ...

    def get_cli_commands(self) -> list[tuple[str, Any]]:
        """
        Return CLI commands to register.

        Returns:
            List of (name, typer_command_or_app) tuples.
            Example: [("timeline", timeline_app)]
        """
        ...

    def get_mcp_tools(self, tier: str) -> dict[str, dict]:
        """
        Return MCP tools for the given tier.

        Declare a tool at its lowest permitted tier by returning it from
        get_mcp_tools(tier) there. The server derives readOnlyHint from that
        tier. For writes, the definition may include an "annotations" dict
        with destructiveHint=False for additive operations or
        idempotentHint=True when repeating the call has no additional effect.

        Args:
            tier: "read", "write", or "admin"

        Returns:
            Dict mapping tool name to tool definition.
            Each tool has "description", "inputSchema", "handler", and,
            for a tool that takes an entry id, "locates_entry"; a write
            tool whose KB may be omitted, "default_kb".

        A tool registered at the read tier that takes a KB argument (any name
        in ``mcp_server.KB_ARGUMENT_NAMES``) also takes ``readable_kbs`` as a
        keyword: the caller's readable set, None for an unscoped caller. The
        dispatcher checks only the KB the call names; what the handler reads
        after that (backlinks, a search, a graph, a report that crosses KBs)
        it filters by this set itself, so nothing from a KB the caller cannot
        read reaches the answer. A read tool that names no KB and does not
        take the set is refused to a scoped caller.
        ``tests/test_plugin_read_tools_take_the_readable_set.py`` holds every
        registered read tool to this rule.

        A tool registered above the read tier works in ``args["kb_name"]``
        and nowhere else: the MCP dispatcher hands its handler a ``kb_name``
        that its read, write, read-only and landing checks ran on, or refuses
        the call. ``default_kb``: ``(args, readable_kbs) -> str
        | None``, the KB the tool works in when the call names none. The
        dispatcher asks it before its checks and sets ``kb_name`` to the
        answer; ``readable_kbs`` is the caller's readable set (None for an
        unscoped caller), and the answer must be one of them, so a refusal
        never names a KB the caller cannot read. None, or no ``default_kb``,
        and a call with no ``kb_name`` is refused ``VALIDATION_FAILED``. A KB
        named under another argument (``kb``, ``source_kb``) is checked but
        never chooses the handler's KB. The handler never falls back to a
        default of its own.

        ``locates_entry`` (#1310): ``{"id_args": [...], "entry_type": ...}``.
        ``id_args`` names every argument that carries an entry id (a string
        or a list of strings); ``entry_type`` is the one type the tool acts
        on, omitted for a tool that takes any type. The MCP dispatcher finds
        the ids through ``KBService.locate`` within the caller's readable
        KBs -- with ``kb_name`` absent or blank, the one KB that holds them,
        ``AMBIGUOUS`` when several do, ``ENTRY_NOT_FOUND`` when none does --
        and sets ``args["kb_name"]`` to that KB before its read, write and
        landing checks, so the handler always works in a checked KB. The
        handler reads ``args["kb_name"]``; it never resolves the id itself,
        never falls back to a default KB, and never works in
        ``kb_name or ""``. A call whose id arguments are all blank (missing,
        empty, whitespace) is refused ``VALIDATION_FAILED`` before any check,
        so the handler always receives a located id. ``kb_name`` is optional
        in the registered schema whatever the plugin's ``required`` says (the
        SDK validates arguments before the dispatcher). With no ``kb_name``
        the lookup reads the canonical index: an id only in the caller's
        pending change set is found only when the call names its KB. Only the
        top-level ``id_args`` are located; an id nested in an object argument
        (``investigation_promote_claim``'s ``endpoint_fields``) is not, and
        must only be written in the located KB, never used to choose one.
        """
        ...

    def get_db_columns(self) -> list[dict]:
        """
        Return additional DB columns for the entry table.

        Returns:
            List of column definitions.
            Example: [{"name": "capture_lane", "type": "TEXT"}]
        """
        ...

    def get_relationship_types(self) -> dict[str, dict]:
        """
        Return custom relationship types.

        Returns:
            Dict mapping relation name to metadata.
            Example: {"investigated_by": {"description": "...", "inverse": "investigates"}}
        """
        ...

    def get_workflows(self) -> dict[str, dict]:
        """
        Return workflow/state machine definitions.

        Returns:
            Dict mapping workflow name to definition:
            {
                "states": ["draft", "under_review", "published"],
                "initial": "draft",
                "transitions": [
                    {"from": "draft", "to": "under_review", "requires": "write"},
                    {"from": "under_review", "to": "published", "requires": "reviewer"},
                    {"from": "under_review", "to": "draft", "requires": "reviewer"},
                    {"from": "published", "to": "under_review", "requires": "write",
                     "requires_reason": True},
                ],
                "field": "review_status",  # entry field this workflow controls
            }
        """
        ...

    def get_db_tables(self) -> list[dict]:
        """
        Return custom DB table definitions.

        Returns:
            List of table definitions. Each dict has:
                name: str - table name
                columns: list[dict] - each with {name, type, nullable?, default?}
                indexes: list[dict] - each with {columns: list[str], unique?: bool}
                foreign_keys: list[dict] - each with {column, references: "table.column"}

            Example:
                [{"name": "vote",
                  "columns": [
                      {"name": "id", "type": "INTEGER", "primary_key": True},
                      {"name": "entry_id", "type": "TEXT"},
                      {"name": "kb_name", "type": "TEXT"},
                      {"name": "user_id", "type": "TEXT"},
                      {"name": "value", "type": "INTEGER"},
                      {"name": "created_at", "type": "TEXT"},
                  ],
                  "indexes": [{"columns": ["entry_id", "kb_name", "user_id"], "unique": True}],
                }]
        """
        ...

    def get_hooks(self) -> dict[str, list[Callable]]:
        """
        Return lifecycle hooks.

        Returns:
            Dict mapping hook name to list of callables.
            Hook names: before_save, after_save, before_delete, after_delete, before_index
            Each callable receives (entry, context) where context contains:
                kb_name, user, kb_schema, operation ("create"|"update"|"delete")
            A before_save hook may raise to refuse a write; do not use it to
            set fields (ADR-0042 decision 4: refuse, never change). Return the
            entry unchanged for compatibility with the current create path.

            Current implementation gaps (kb/design.md): on create the returned
            entry is validated and persisted. On update the return value is
            ignored; in-place changes reach only this write's index row until
            the next sync, never the file. Do not rely on either gap. Computed
            values belong at read/index time under derived, not in frontmatter.

            after_* hooks run after persistence; exceptions are logged and
            swallowed. An after_save hook must not write another entry.
            See tests/test_after_save_hooks_write_no_other_entry.py and the
            KBService hook tests for the existing behavioural coverage.
        """
        ...

    def get_kb_presets(self) -> dict[str, dict]:
        """
        Return KB preset configurations.

        Returns:
            Dict mapping preset name to KB configuration dict.
            Used by `pyrite-admin kb init --preset <name>` to scaffold a new KB.
            Each preset dict should match the structure of kb.yaml:
            {name, description, types, policies, validation, directories}
        """
        ...

    def get_field_schemas(self) -> dict[str, dict[str, dict]]:
        """
        Return rich field schema definitions for plugin entry types.

        Core reads this through ``KBSchema.type_fields`` (core < plugin <
        kb.yaml), which ``orient`` publishes (#232). The fields apply to that
        type name in every KB, as ``resolve_type_metadata`` does, and not to
        any other type. Two plugins that name one type: a warning, and the
        later plugin's declaration of a field replaces the earlier one.

        Returns:
            Dict mapping type name to dict of field definitions.
            Each field definition matches the FieldSchema.from_dict() format.

            Example:
                {
                    "zettel": {
                        "zettel_type": {
                            "type": "select",
                            "options": ["fleeting", "literature", "permanent", "hub"],
                            "default": "fleeting",
                            "description": "Classification of the zettel",
                        },
                        "maturity": {
                            "type": "select",
                            "options": ["seed", "sapling", "evergreen"],
                            "default": "seed",
                        },
                    }
                }
        """
        ...

    def get_meta_field_defaults(self) -> dict[str, list[str]]:
        """
        Return, per type name, the keys this plugin's automation writes that a
        KB's ``meta_fields: defaults`` takes as meta (ADR-0055 3a.1, #2569).

        The same merge as ``get_field_schemas()``: by type name, beside core's
        defaults (``Entry.meta_field_defaults``), the union of every plugin's.
        A menu, not a behaviour: nothing moves until a KB opts in with
        ``defaults``, and a KB's own list replaces the merged one. Never a
        never-meta key (ADR-0055 3a.2): such a name is refused like any
        declaration of it.

        Returns:
            Dict mapping type name to the names, e.g. ``{"backlog_item": ["reviews"]}``.
        """
        ...

    def get_type_metadata(self) -> dict[str, dict]:
        """
        Return type metadata for plugin-provided types.

        Returns:
            Dict mapping type name to metadata dict with keys:
                ai_instructions: str - guidance for AI agents on how to use this type
                field_descriptions: dict[str, str] - per-field human-readable descriptions
                display: dict - display hints (icon, color, layout)
                field_aliases: dict[str, str] - {alias: target} for keys a hand-written
                    file may spell another way, e.g. {"participants": "actors"}.
                    The type's class reads the target; the platform resolves the
                    alias through pyrite.schema.field_aliases.field_aliases().
                settled_statuses: list[str] - the statuses after which an entry of the
                    type is no longer live work (e.g. ["done", "retired"]); `qa
                    duplicates` skips them by default. Omit it and every entry is live.
                protocols, guidelines, goals, evaluation_rubric - as in kb.yaml
        """
        ...

    def get_collection_types(self) -> dict[str, dict]:
        """
        Return custom collection type definitions.

        Returns:
            Dict mapping collection type name to definition:
            {
                "evidence-board": {
                    "description": "Evidence board for investigations",
                    "default_view": "kanban",
                    "fields": {"confidence": {"type": "select", "options": [...]}},
                    "ai_instructions": "Use for organizing evidence in investigations...",
                    "icon": "shield",
                }
            }
        """
        ...

    def set_context(self, ctx: PluginContext) -> None:
        """
        Receive shared dependencies from the plugin infrastructure.

        Called after plugin discovery to inject config, db, and other
        shared resources. Plugins should store the context and use it
        in MCP tool handlers instead of calling load_config()/PyriteDB().

        Default implementation: no-op (backwards compatible).
        """
        ...

    def get_validators(self) -> list[Callable]:
        """
        Return custom validation functions.

        Returns:
            List of callables that accept (entry_type, data, context) and return
            list of validation error dicts.

            For create/update writes, context contains:
                kb_name: str - name of the knowledge base
                kb_schema: KBSchema - the KB's schema
                kb_type: str - the KB's type identifier
                _schema_version: int - the entry's schema version
                existing_entry: Entry | None - the entry before an update,
                    or None for a create

            Creates validate the prepared entry and validate again after the
            hooks. Updates validate the entry parsed from the proposed file
            operations before running hooks (including a no-op update).
            See get_hooks for the lifecycle contract and its current gaps.
            A validator must be cheap and free of side effects: no I/O that
            changes state, no counters it relies on, no assumption that it
            runs once.

            Other validator call sites may provide only a subset. A user
            identity is not available on every write surface and is therefore
            not included.
        """
        ...

    def get_migrations(self) -> list[dict]:
        """
        Return schema migrations for plugin entry types.

        Returns:
            List of migration dicts, each with:
                entry_type: str
                from_version: int
                to_version: int
                fn: Callable[[dict], dict]
                description: str
        """
        ...

    def get_protocols(self) -> dict[str, type]:
        """
        Return additional protocol mixin classes (ADR-0017).

        The core 5 protocols (Assignable, Temporal, Locatable, Statusable,
        Prioritizable) are always available. Plugins can define additional
        protocols for domain-specific field patterns.

        Returns:
            Dict mapping protocol name to mixin dataclass.
            Example: {"claimable": ClaimableMixin}
        """
        ...

    def get_orient_supplement(self, kb_name: str, kb_type: str) -> dict[str, Any] | None:
        """
        Return supplementary orient data for a KB.

        Called during orient() to let plugins enrich the orientation summary
        with domain-specific context. Return None to skip.

        Args:
            kb_name: Name of the knowledge base
            kb_type: The KB's type identifier (e.g. "software", "default")

        Returns:
            Dict of additional keys to merge into the orient response, or None.
        """
        ...

    def get_rubric_checkers(self) -> dict[str, Callable]:
        """
        Return named rubric checker functions for QA evaluation.

        Returns:
            Dict mapping checker name to callable.
            Names should be namespaced: "plugin_name.checker_name"

            Example: {"software_kb.has_adr_number": check_adr_number}
        """
        ...
