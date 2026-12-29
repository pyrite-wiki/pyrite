"""KBSchema - per-KB schema loaded from kb.yaml."""

import collections.abc
import datetime
import logging
import math
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .core_types import CORE_TYPES, SYSTEM_INTENT, resolve_type_metadata
from .enum_check import enum_findings, is_empty
from .field_schema import (
    LIST_FIELD_TYPES,
    EndpointSpec,
    FieldSchema,
    TypeSchema,
    _plain_scalar,
    _validate_field_value,
)
from .provenance import get_all_relationship_types
from .reserved import RESERVED_FIELD_NAMES, reserved_field_error_message
from .validators import validate_date

logger = logging.getLogger(__name__)


def _core_field_type(spelled: str) -> str:
    """A ``CORE_TYPES`` field's Python spelling as a ``FieldSchema`` type:
    ``int`` a number, ``list[...]`` a list, ``dict`` ``object`` (no kb.yaml
    type spells a mapping; its empty value is null), anything else (``str``,
    an enum such as ``EventStatus``) text."""
    if spelled == "int":
        return "number"
    if spelled.startswith("list"):
        return "list"
    if spelled == "dict":
        return "object"
    return "text"


def _agent_fields(
    schema: "KBSchema",
    entry_type: str,
    core_fields: dict[str, Any] | None = None,
    *,
    plugin_fields: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The fields ``to_agent_schema`` publishes for ``entry_type`` (#232).

    Explicitly declared types publish the canonical ``KBSchema.type_fields``
    merge (core < plugin ``get_field_schemas()`` < kb.yaml) as
    ``FieldSchema.to_dict()``. An undeclared (fallback) core type, passed with
    its ``core_fields``, is published unchanged: its ``CORE_TYPES`` spellings,
    with no plugin fields mixed in (the #232 shapes table).
    """
    if core_fields is not None and entry_type not in getattr(schema, "types", {}):
        return dict(core_fields)
    if plugin_fields is None:
        plugin_fields = _plugin_field_schemas()
    merged = schema.type_fields(entry_type, _plugin_fields=plugin_fields)
    # Required fields first, retaining declaration order within each group.
    ordered = sorted(merged.items(), key=lambda item: not item[1].required)
    return {name: fs.to_dict() for name, fs in ordered}


def _plugin_field_schemas() -> dict[str, dict[str, Any]]:
    """Every plugin's ``get_field_schemas()``, or ``{}`` when the registry fails.

    The same guard ``KBSchema.type_fields`` puts around its own registry call:
    a failing registry leaves ``kb.yaml``'s fields, and the schema block still
    answers (#232).
    """
    try:
        from ..plugins import get_registry

        return get_registry().get_all_field_schemas() or {}
    except Exception:
        logger.warning("Failed to load plugin field schemas", exc_info=True)
        return {}


def _merge_sources(value: dict) -> collections.abc.Iterator[dict]:
    """Read merge sources without creating an empty merge attribute on the mapping."""
    from ruamel.yaml.comments import merge_attrib

    for source in getattr(value, merge_attrib, ()):
        # ruamel.yaml 0.18.0 stores (position, mapping) pairs. Newer versions
        # iterate the mappings directly.
        yield source[1] if isinstance(source, tuple) else source


def _authored_value(data: dict[str, Any], key: str, default: Any) -> Any:
    """Keep an empty mapping if a merge list anywhere in its sources is tagged (#1636)."""
    from ..utils.yaml import has_tagged_merge_list

    value = data.get(key)
    if not value and isinstance(value, dict):
        pending = [value]
        while pending:
            source = pending.pop()
            if has_tagged_merge_list(source):
                return value
            pending.extend(_merge_sources(source))
    return value or default


@dataclass
class KBSchema:
    """Schema for a knowledge base, loaded from kb.yaml."""

    name: str = ""
    description: str = ""
    kb_type: str = ""
    types: dict[str, TypeSchema] = field(default_factory=dict)
    policies: dict[str, Any] = field(default_factory=dict)
    validation: dict[str, Any] = field(default_factory=dict)
    schema_version: int = 0
    # Widened from dict[str, str] to support string forms in kb.yaml (#1498);
    # see guidelines_mapping() / goals_mapping() for normalization.
    guidelines: dict[str, Any] | str = field(default_factory=dict)
    goals: dict[str, Any] | str = field(default_factory=dict)
    evaluation_rubric: list[str | dict[str, Any]] = field(default_factory=list)
    rubric_action: str = "fail"
    ignored_declarations: list[dict[str, Any]] = field(default_factory=list)
    #: Top-level ``meta_fields`` as written (#2568): only ``defaults`` means
    #: anything, every type's merged defaults (#2569). ``None`` when absent.
    meta_fields: Any = None
    #: Top-level ``meta_format_version`` as written (ADR-0055 3a.10, #2569):
    #: the ``.kb/meta/`` layout's version, separate from the format's
    #: ``version:``. ``None`` when absent, which means 1. Read only on a KB
    #: that opted in; an unknown one skips meta and never refuses content.
    meta_format_version: Any = None
    #: ``{relation: {inverse, topology, points, description}}`` as written
    #: (ADR-0056 section 6: a type pack declares relations without Python).
    relationship_types: dict[str, Any] = field(default_factory=dict)
    #: ``meta_fields.meta_spec_for``'s answers, keyed by type and the
    #: registered plugins (#2568): runtime state, not kb.yaml.
    _meta_spec_cache: dict[Any, Any] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    @classmethod
    def from_yaml(cls, path: Path) -> "KBSchema":
        """Load schema from kb.yaml file, read only inside the KB's folder (the
        file's own): a link out of it, or a file with more than one hard
        link, raises ``KBFileReadOutsideRootError`` (``OUTSIDE_KB_ROOT``).
        Through the one kb.yaml loader, ``read_kb_yaml``: a file that cannot
        be loaded as a mapping raises ``KBConfigInvalidError`` (#1547), and no
        kb.yaml is an empty schema."""
        from ..utils.yaml import read_kb_yaml

        if path.name != "kb.yaml":
            raise ValueError(f"KBSchema.from_yaml reads a KB's kb.yaml, not {path.name}")
        return cls.from_dict(read_kb_yaml(path.parent))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "KBSchema":
        types = {}
        ignored_declarations: list[dict[str, Any]] = []
        for type_name, type_data in (data.get("types") or {}).items():
            if isinstance(type_data, dict):
                # Parse rich field definitions if present
                fields = {}
                raw_fields = type_data.get("fields") or {}
                if isinstance(raw_fields, dict):
                    for field_name, field_data in raw_fields.items():
                        if isinstance(field_data, dict):
                            fields[field_name] = FieldSchema.from_dict(field_name, field_data)

                    # Strip fields that collide with reserved names and record them
                    collisions = set(raw_fields.keys()) & RESERVED_FIELD_NAMES
                    if collisions:
                        logger.warning(
                            "Type '%s': field names %s collide with reserved names and will be ignored",
                            type_name,
                            collisions,
                        )
                        for col_name in sorted(collisions):
                            ignored_declarations.append(
                                {
                                    "type": type_name,
                                    "field": col_name,
                                    "reason": reserved_field_error_message(type_name, col_name),
                                    "reserved": sorted(RESERVED_FIELD_NAMES),
                                }
                            )
                            if col_name in fields:
                                del fields[col_name]

                endpoints = {}
                for role, ep_data in (type_data.get("endpoints") or {}).items():
                    if isinstance(ep_data, dict):
                        endpoints[role] = EndpointSpec(
                            field=ep_data.get("field", ""),
                            accepts=ep_data.get("accepts", []),
                        )

                # An explicit `required: null` means no required fields; a
                # missing key keeps the default ["title"].
                raw_required = type_data.get("required", ["title"])
                types[type_name] = TypeSchema(
                    name=type_name,
                    description=type_data.get("description") or "",
                    required=[] if raw_required is None else raw_required,
                    optional=type_data.get("optional") or [],
                    subdirectory=type_data.get("subdirectory"),
                    file_pattern=type_data.get("file_pattern") or "",
                    fields=fields,
                    protocols=type_data.get("protocols") or [],
                    layout=type_data.get("layout") or "",
                    ai_instructions=_authored_value(type_data, "ai_instructions", ""),
                    field_descriptions=type_data.get("field_descriptions") or {},
                    display=type_data.get("display") or {},
                    version=type_data.get("version") or 0,
                    guidelines=_authored_value(type_data, "guidelines", ""),
                    goals=_authored_value(type_data, "goals", ""),
                    evaluation_rubric=_authored_value(type_data, "evaluation_rubric", []),
                    settled_statuses=type_data.get("settled_statuses"),
                    edge_type=type_data.get("edge_type", False),
                    endpoints=endpoints,
                    state_machine=type_data.get("state_machine"),
                    field_aliases=type_data.get("field_aliases") or {},
                    meta_fields=type_data.get("meta_fields"),
                    slots=type_data.get("slots") or {},
                )
            else:
                types[type_name] = TypeSchema(name=type_name)

        validation = data.get("validation") or {}
        rubric_action = data.get("rubric_action", "fail")

        return cls(
            name=data.get("name") or "",
            description=data.get("description") or "",
            kb_type=data.get("kb_type") or "",
            types=types,
            policies=data.get("policies") or {},
            validation=validation,
            schema_version=data.get("schema_version") or 0,
            guidelines=_authored_value(data, "guidelines", {}),
            goals=_authored_value(data, "goals", {}),
            evaluation_rubric=_authored_value(data, "evaluation_rubric", []),
            rubric_action=rubric_action,
            ignored_declarations=ignored_declarations,
            meta_fields=data.get("meta_fields"),
            meta_format_version=data.get("meta_format_version"),
            relationship_types=data.get("relationship_types") or {},
        )

    def get_type_schema(self, entry_type: str) -> TypeSchema | None:
        """Get schema for a type, checking KB customizations then core types."""
        if entry_type in self.types:
            return self.types[entry_type]
        if entry_type in CORE_TYPES:
            core = CORE_TYPES[entry_type]
            return TypeSchema(
                name=entry_type,
                description=core["description"],
                subdirectory=core["subdirectory"],
            )
        return None

    def type_fields(
        self,
        entry_type: str,
        *,
        _plugin_fields: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, FieldSchema]:
        """The fields a type's schema declares, ``{name: FieldSchema}``, merged
        core < plugin < kb.yaml (#86, #232).

        The declaration is the schema, never the model class: ``CORE_TYPES``'s
        ``fields`` (a task's from ``TASK_TYPE_METADATA``), the plugins'
        ``get_field_schemas()``, then this KB's
        ``fields``, each layer replacing a name the one below declared. A name
        kb.yaml lists in ``optional`` or ``required`` without a definition adds
        a text field, unless a lower layer already typed it. A required name
        keeps that type and is required in the merged schema. A reserved name
        (a base Entry field: ``title``, ``tags``, ``metadata``...) is left out
        of every layer, as ``from_dict`` leaves it out of ``fields``: it is not
        a field a type declares. A type's managed fields are not removed here;
        the create leaves them out itself (``KBService._with_declared_fields``).
        """
        core = dict(CORE_TYPES.get(entry_type, {}).get("fields", {}))
        if entry_type == "task":
            # A built-in type that is not one of the core types: `task`
            # declares its fields beside its model, as `resolve_type_metadata`
            # reads its settled statuses (lazy import: models import this
            # package). Without it a task's `priority` had no declared type
            # and read as text on every index reader (#1503).
            from ..models.task import TASK_TYPE_METADATA

            core.update(TASK_TYPE_METADATA.get("fields", {}))
        fields: dict[str, FieldSchema] = {
            name: FieldSchema(name=name, field_type=_core_field_type(spelled))
            for name, spelled in core.items()
        }
        if _plugin_fields is None:
            try:
                from ..plugins import get_registry

                plugin_fields = get_registry().get_all_field_schemas().get(entry_type, {})
            except Exception:
                logger.warning(
                    "Failed to load plugin field schemas for %s", entry_type, exc_info=True
                )
                plugin_fields = {}
        else:
            raw_fields = _plugin_fields.get(entry_type, {})
            plugin_fields = raw_fields if isinstance(raw_fields, dict) else {}
        for name, data in plugin_fields.items():
            if isinstance(data, dict):
                fields[name] = FieldSchema.from_dict(name, data)
        kb_type = self.types.get(entry_type)
        if kb_type is not None:
            fields.update(kb_type.fields)
            for name in [*kb_type.optional, *kb_type.required]:
                if isinstance(name, str):
                    fields.setdefault(name, FieldSchema(name=name))
            for name in kb_type.required:
                if isinstance(name, str):
                    # Keep the declaration as written for kb schema show.
                    fields[name] = replace(fields[name], required=True)
        return {name: f for name, f in fields.items() if name not in RESERVED_FIELD_NAMES}

    def declared_types(self) -> list[str]:
        """The types this KB's kb.yaml declares, sorted; empty when it declares none.

        The one rule for "which types does this KB have" (#66, #232). A KB
        that declares any type declares its whole vocabulary: core types it
        does not name are not part of it (#197). A KB that declares none has
        no vocabulary of its own, and every type is allowed -- so an empty
        answer means "not restricted", never "nothing allowed".

        Read by the write path's refusals (`KBService._refuse_undeclared_type`
        and `_refuse_undeclared_mapping_target`), by the type-mapping resolver
        (`schema.type_mapping.resolve_type_mappings`, which offers a pair only
        when its target is declared here, #1526), by `to_agent_schema` -- whose
        output is MCP `kb_schema` and `kb_orient`, REST `GET /kbs/{kb}/schema`
        and `GET /kbs/{kb}/orient`, CLI `pyrite orient --format json`, and
        `pyrite-admin schema` -- and by the web type picker's route. They used
        to hold a copy each, and orient's copy listed all core types for a KB
        whose `create` refused them.
        """
        return sorted(self.types)

    def kb_authored_text(self) -> dict[str, Any]:
        """The free text this KB's own `kb.yaml` carries for an agent to read.

        Only what the KB's authors wrote: `guidelines`, `goals`,
        `evaluation_rubric`, and per type `ai_instructions`, `guidelines`,
        `goals`, `evaluation_rubric`. Pyrite's defaults (`SYSTEM_INTENT`, core
        and plugin type metadata) are not in it; `to_agent_schema` merges both
        and cannot tell them apart (#1369).

        Each value comes back as written, in whatever shape the author gave
        it (a mapping, string, list, number, bool, with null anywhere inside),
        as plain JSON values. It is never coerced to the shape Pyrite
        documents for the key: a string `guidelines` stays a string. A value
        holding any node JSON cannot carry as written is left out whole and
        named under `malformed` with the reason for its first such node: NaN
        or an infinity; a number too large for JSON (`1.0e+400`, which reads
        as infinite); a date or timestamp; binary; a set; ordered pairs
        (`!!pairs`, `!!omap`); a mapping key that is not a string; a mapping
        with two keys that are the same string (`!!str a` beside `a`, which
        would otherwise lose a value); and an explicit YAML tag the loader
        keeps: a local `!note`, a URI tag, `!!python/...`, or `!!str` on a
        mapping or list, and a tagged merge source (`<<: !note {...}`), one
        reason for all of them that never prints the tag. The core tags the
        loader resolves before this sees the value are not withheld: `!!int
        "12"` is `12`, `!!float 12` is `12.0`, `!!bool yes` is `true`, `!!map`
        and `!!seq` are the plain mapping and list, and a `!!str` scalar, in
        its short or long form, as a value or a mapping key, is the string.
        A tag on the list of merge sources (`<<: !note [{a: 1}]`, even
        `<<: !!seq [{a: 1}]`) withholds the whole value with the tag reason.
        A merge key (`<<`) is read through its sources: a source holding any
        value withheld above (a tag, a date, a number too large, a key that is
        not a string) withholds the whole value with that reason, also when an
        own key or an earlier source hides it in the merged result.
        A field whose value is null or empty is omitted. A kb.yaml with a
        recursive alias (`&a {self: *a}`) or a set or pairs used as a mapping
        key fails to load before this method runs.
        tests/test_orient_kb_authored_shapes.py holds every kind in every position.
        """
        out: dict[str, Any] = {}
        malformed: list[dict[str, str]] = []

        def put(target: dict[str, Any], key: str, path: str, value: Any) -> None:
            if value is None or value == "" or value == []:
                return
            plain, problem = _plain_json(value)
            if problem is None:
                if plain == "" or plain == {}:  # check for a tagged merge before omitting {}
                    return
                target[key] = plain
            else:
                malformed.append({"key": path, "reason": _NOT_PLAIN_JSON[problem]})

        for key in ("guidelines", "goals", "evaluation_rubric"):
            put(out, key, key, getattr(self, key))
        types: dict[str, Any] = {}
        for name, ts in self.types.items():
            block: dict[str, Any] = {}
            for key in ("ai_instructions", "guidelines", "goals", "evaluation_rubric"):
                put(block, key, f"types.{name}.{key}", getattr(ts, key))
            if block:
                types[name] = block
        if types:
            out["types"] = types
        if malformed:
            out["malformed"] = malformed
        return out

    def guidelines_mapping(self) -> dict[str, Any]:
        """The KB-level `guidelines` as a normalized mapping.

        `kb.yaml` may hold a string here, the way a type's `guidelines` is
        written (the journalism `known-entities` preset wrote one before
        #1482): it is one guideline, under the key `general`. A mapping is
        used as is. Any other value (a list, a number) is left out of the
        export with a warning naming the key, instead of failing it (#1498).
        `kb_authored_text` still returns the value as written.
        """
        value = self.guidelines
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            return {"general": value} if value.strip() else {}
        if value not in (None, []):
            logger.warning(
                "kb.yaml of %r: `guidelines` is a %s, not a mapping or a string; "
                "left out of the schema export",
                self.name,
                type(value).__name__,
            )
        return {}

    def goals_mapping(self) -> dict[str, Any]:
        """The KB-level `goals` as a normalized mapping for tag extraction."""
        value = self.goals
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            return {"general": value} if value.strip() else {}
        return {}

    def to_agent_schema(self, *, kb_type: str) -> dict[str, Any]:
        """Export schema in agent-friendly format for kb_schema MCP tool.

        Lists the types `create` accepts in this KB: see `declared_types`.
        ``type_mappings`` is ``{core type: stored type}`` from the one
        resolver the write path uses (``schema.type_mapping``, #468), so an
        agent can predict the type a create stores. ``kb_type`` is required
        and is the KB's registered type (``KBConfig.kb_type``), the one the
        write path reads -- never this file's ``kb_type``, which can differ.
        """
        types_dict = {}
        declared = self.declared_types()
        all_plugin_fields = _plugin_field_schemas()

        # Include core types -- all of them when the KB declares no
        # vocabulary, otherwise only the ones it names.
        for type_name, core_def in CORE_TYPES.items():
            if declared and type_name not in declared:
                continue
            type_info: dict[str, Any] = {
                "description": core_def["description"],
                "fields": _agent_fields(
                    self, type_name, core_def["fields"], plugin_fields=all_plugin_fields
                ),
            }
            # Apply KB customizations
            if type_name in self.types:
                declared_type = self.types[type_name]
                if declared_type.required != ["title"]:
                    type_info["required"] = declared_type.required

            # Include resolved type metadata
            metadata = resolve_type_metadata(type_name, self)
            if metadata["ai_instructions"]:
                type_info["ai_instructions"] = metadata["ai_instructions"]
            if metadata["field_descriptions"]:
                type_info["field_descriptions"] = metadata["field_descriptions"]
            if metadata["display"]:
                type_info["display"] = metadata["display"]
            if metadata.get("guidelines"):
                type_info["guidelines"] = metadata["guidelines"]
            if metadata.get("goals"):
                type_info["goals"] = metadata["goals"]
            if metadata.get("evaluation_rubric"):
                type_info["evaluation_rubric"] = metadata["evaluation_rubric"]

            types_dict[type_name] = type_info

        # Include custom types
        for type_name, type_schema in self.types.items():
            if type_name not in CORE_TYPES:
                type_dict = type_schema.to_dict()
                # Also resolve metadata for custom types (plugin metadata may exist)
                metadata = resolve_type_metadata(type_name, self)
                if metadata["ai_instructions"]:
                    type_dict["ai_instructions"] = metadata["ai_instructions"]
                if metadata["field_descriptions"]:
                    type_dict["field_descriptions"] = metadata["field_descriptions"]
                if metadata["display"]:
                    type_dict["display"] = metadata["display"]
                if metadata.get("guidelines"):
                    type_dict["guidelines"] = metadata["guidelines"]
                if metadata.get("goals"):
                    type_dict["goals"] = metadata["goals"]
                if metadata.get("evaluation_rubric"):
                    type_dict["evaluation_rubric"] = metadata["evaluation_rubric"]
                # The #86 merge, not kb.yaml's `fields` alone (#232). An empty
                # merge omits `fields` (prose with no declared field).
                merged_fields = _agent_fields(self, type_name, plugin_fields=all_plugin_fields)
                if merged_fields:
                    type_dict["fields"] = merged_fields
                else:
                    type_dict.pop("fields", None)
                types_dict[type_name] = type_dict

        # Which fields each protocol a type satisfies reads (ADR-0056): what a
        # `where` clause can ask of the type.
        from ..protocols.bindings import bindings_for_type

        for type_name, info in types_dict.items():
            if bindings := bindings_for_type(type_name, self).shown():
                info["bindings"] = bindings

        # A preset can omit fields supplied by core or a plugin (#1962).
        for name in self.types:
            info = types_dict[name]
            optional = [
                key for key, spec in info.get("fields", {}).items() if not spec.get("required")
            ]
            if optional:
                info["optional"] = optional
            else:
                info.pop("optional", None)

        from .type_mapping import resolve_type_mappings

        result: dict[str, Any] = {
            "types": types_dict,
            "type_mappings": resolve_type_mappings(kb_type, self),
        }

        # KB-level intent: merge system defaults with KB overrides
        merged_guidelines = dict(SYSTEM_INTENT.get("guidelines", {}))
        merged_guidelines.update(self.guidelines_mapping())
        if merged_guidelines:
            result["guidelines"] = merged_guidelines

        if self.goals:
            result["goals"] = self.goals

        # Merge rubric items with text-based dedup; dicts override strings
        merged_rubric: list[str | dict[str, Any]] = []
        seen: dict[str, int] = {}  # text -> index in merged_rubric
        for item in list(SYSTEM_INTENT.get("evaluation_rubric", [])) + list(self.evaluation_rubric):
            key = item.get("text", "") if isinstance(item, dict) else item
            if not key:
                continue
            if key in seen:
                # Dict items override string items with same text
                if isinstance(item, dict) and isinstance(merged_rubric[seen[key]], str):
                    merged_rubric[seen[key]] = item
            else:
                seen[key] = len(merged_rubric)
                merged_rubric.append(item)
        if merged_rubric:
            result["evaluation_rubric"] = merged_rubric

        if self.policies:
            result["policies"] = self.policies

        # Include relationship types (core + plugin)
        all_rels = get_all_relationship_types()
        result["relationship_types"] = {
            name: info["description"]
            for name, info in all_rels.items()
            if info["inverse"] != name  # Skip self-inverse duplicates
        }

        return result

    def validate_entry(
        self,
        entry_type: str,
        fields: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Validate an entry against the schema. Returns structured validation result."""
        errors = []
        warnings = []
        entry_sv = (context or {}).get("_schema_version", 0)

        type_schema = self.get_type_schema(entry_type)
        merged = self.type_fields(entry_type)
        # Explicit required names include reserved fields such as title, which
        # are outside the merge. They apply at every schema version.
        listed = type_schema.required if type_schema else []
        required = dict.fromkeys(listed)
        required.update(dict.fromkeys(name for name, spec in merged.items() if spec.required))
        for name in required:
            if name in fields and not is_empty(fields[name]):
                continue
            finding: dict[str, Any] = {
                "field": name,
                "rule": "required",
                "expected": "non-empty value",
                "got": fields.get(name),
            }
            since = None if name in listed else merged[name].since_version
            if since is not None and 0 < entry_sv < since:
                finding["severity"] = "warning"
                finding["note"] = f"Required since version {since}, entry is version {entry_sv}"
                warnings.append(finding)
            else:
                errors.append(finding)

        if not type_schema:
            # Unknown type is OK if validation isn't enforced
            if self.validation.get("enforce", False):
                expected_types = self.declared_types()
                if not expected_types:
                    expected_types = list(CORE_TYPES.keys()) + list(self.types.keys())
                errors.append(
                    {
                        "field": "entry_type",
                        "rule": "known_type",
                        "expected": expected_types,
                        "got": entry_type,
                    }
                )
            # Don't return early -- still run plugin validators below
        else:
            # Validate typed fields from FieldSchema definitions
            enforce = self.validation.get("enforce", False)
            for field_name, field_schema in type_schema.fields.items():
                if field_name in required and (
                    field_name not in fields or is_empty(fields[field_name])
                ):
                    continue
                # Skip validation if field not present (optional). An empty
                # value (None, "", []) is no value, as the enum check reads it
                # (`is_empty`): a create writes a declared field it was not
                # sent empty, at the schema's empty or the model's, and that
                # is not a type error whatever the declared type (#86).
                if field_name not in fields or is_empty(fields[field_name]):
                    continue

                value = fields[field_name]
                field_errors = _validate_field_value(field_name, value, field_schema)
                for item in field_errors:
                    if item.get("severity") == "warning":
                        # allow_other fields always produce warnings, not errors
                        warnings.append(item)
                    elif enforce:
                        errors.append(item)
                    else:
                        item["severity"] = "warning"
                        warnings.append(item)

            # Edge-type endpoint validation
            if getattr(type_schema, "edge_type", False) and getattr(type_schema, "endpoints", {}):
                for _role, endpoint_spec in type_schema.endpoints.items():
                    ep_field = endpoint_spec.field
                    ep_value = fields.get(ep_field)
                    if not ep_value:
                        errors.append(
                            {
                                "field": ep_field,
                                "rule": "edge_endpoint_required",
                                "expected": "non-empty endpoint reference",
                                "got": ep_value,
                            }
                        )

        # A list field declared at any layer (`type_fields`: core < plugin <
        # kb.yaml) holds a list (#1502). The loop above type-checks kb.yaml's
        # own `fields` only; the list-typed fields it did not see (core's
        # `person.affiliations`, a plugin's) get the same check here, with the
        # same `enforce` severity. Widened for list types only: core- and
        # plugin-declared numbers and selects stay unchecked, as before.
        seen = set(type_schema.fields) if type_schema else set()
        list_enforce = self.validation.get("enforce", False)
        for field_name, declared in merged.items():
            if field_name in seen or declared.field_type not in LIST_FIELD_TYPES:
                continue
            if field_name not in fields or is_empty(fields[field_name]):
                continue
            for item in _validate_field_value(field_name, fields[field_name], declared):
                if list_enforce:
                    errors.append(item)
                else:
                    warnings.append({**item, "severity": "warning"})

        # Declared enums (field options/values/items and rule `enum:`), one
        # function for every reader; severity is `validation.enforce_enums`'s,
        # not `enforce`'s (#555).
        for item in enum_findings(self, entry_type, fields):
            (errors if item["severity"] == "error" else warnings).append(item)
        from .conditional_rules import conditional_findings

        for item in conditional_findings(self, entry_type, fields):
            (errors if item["severity"] == "error" else warnings).append(item)

        # Check validation rules
        for rule in self.validation.get("rules", []):
            field_name = rule.get("field")
            if field_name not in fields or is_empty(fields[field_name]):
                continue

            value = fields[field_name]

            if "range" in rule:
                low, high = rule["range"]
                in_range = False
                if not isinstance(value, bool):
                    try:
                        num = int(value) if isinstance(value, int) else float(value)
                    except (ValueError, TypeError):
                        num = None
                    if num is not None and math.isfinite(num):
                        in_range = low <= num <= high
                if not in_range:
                    item = {
                        "field": field_name,
                        "rule": "range",
                        "expected": rule["range"],
                        "got": _plain_scalar(value),
                    }
                    if self.validation.get("enforce", False):
                        errors.append(item)
                    else:
                        item["severity"] = "warning"
                        warnings.append(item)

            if "format" in rule and rule["format"] == "ISO8601":
                valid_iso = (
                    isinstance(value, datetime.date) and not isinstance(value, datetime.datetime)
                ) or (isinstance(value, str) and validate_date(value))
                if not valid_iso:
                    item = {
                        "field": field_name,
                        "rule": "format",
                        "expected": "ISO8601 (YYYY-MM-DD)",
                        "got": value,
                    }
                    if self.validation.get("enforce", False):
                        errors.append(item)
                    else:
                        item["severity"] = "warning"
                        warnings.append(item)

        # Check policies
        min_sources = self.policies.get("minimum_sources", 0)
        if min_sources > 0:
            sources = fields.get("sources", [])
            if len(sources) < min_sources:
                item = {
                    "field": "sources",
                    "rule": "minimum_sources",
                    "expected": min_sources,
                    "got": len(sources),
                    "severity": "warning",
                }
                warnings.append(item)

        # Run plugin validators — one call site, one contract (#379): every
        # validator returned by the registry already binds
        # (entry_type, fields, ctx), checked at registration, so there is no
        # signature fallback here.
        if not _PLUGIN_VALIDATORS.get():
            return {"valid": len(errors) == 0, "errors": errors, "warnings": warnings}
        try:
            from ..plugins import get_registry

            ctx = context or {}
            kb_type = ctx.get("kb_type", "") or self.kb_type
            for item in get_registry().run_validators(kb_type, entry_type, fields, ctx):
                if item.get("severity") == "warning":
                    warnings.append(item)
                else:
                    errors.append(item)
        except Exception:
            logger.warning("Schema validation failed for %s", entry_type, exc_info=True)

        return {"valid": len(errors) == 0, "errors": errors, "warnings": warnings}


#: Off while an engine that never calls up is writing (``pyrite.engine.native``):
#: its host runs the plugins' validators above the line.
_PLUGIN_VALIDATORS: ContextVar[bool] = ContextVar("plugin_validators", default=True)


@contextmanager
def plugin_validators(run: bool) -> Iterator[None]:
    token = _PLUGIN_VALIDATORS.set(run)
    try:
        yield
    finally:
        _PLUGIN_VALIDATORS.reset(token)


#: Why a kb.yaml value is not returned in `kb_authored`: Pyrite's own text.
_NOT_PLAIN_JSON = {
    "nan": "a NaN or infinite number, which JSON cannot carry",
    "too_large": "a number too large for JSON (it reads as infinite)",
    "tag": "a value with a YAML tag, which JSON cannot carry as written",
    "same_key": "a mapping with two keys that are the same string",
    "key": "a mapping with a key that is not a string",
    "date": "a YAML date or timestamp, which JSON cannot carry as written",
    "binary": "a YAML binary value, which JSON cannot carry as written",
    "set": "a YAML set, which JSON cannot carry as written",
    "pairs": "a YAML ordered-pairs node (!!pairs or !!omap), which JSON cannot carry as written",
    "other": "a YAML value of a kind JSON cannot carry as written",
}


_STR_TAG = "tag:yaml.org,2002:str"


def _plain_json(value: Any) -> tuple[Any, str | None]:
    """`(value as plain JSON types, None)`: str, int, float, bool, None, list,
    dict, the same shape and contents; or `(None, problem)`, a key of
    `_NOT_PLAIN_JSON`, for the first node JSON cannot carry as written. The
    YAML loader's round-trip subclasses (a commented mapping, a scalar float)
    become their plain base types; nothing else is converted.

    Withheld: NaN and infinities; an overflowed number (`1.0e+400`: ruamel
    loads it as a `ScalarFloat` equal to infinity, where a written `.inf` is
    a plain float, so the two get different reasons); dates and timestamps;
    binary; sets; ordered pairs (`!!pairs` loads as a list of tuples,
    `!!omap` as an ordered mapping: JSON has neither); any explicit tag other
    than `!!str` on a scalar (`tag`: round-trip mode keeps a tagged scalar as
    a `TaggedScalar` and a tagged collection's tag on its `.tag`, and builds
    nothing from it); a mapping with two keys that are the same
    string (`same_key`: a `!!str` key and a plain one that print alike); and
    any mapping key that is not a string. The core tags the loader resolves
    before this sees the value (`!!int`, `!!float`, `!!bool`, `!!null`,
    `!!map`, `!!seq`, the long form of the string tag) are read as YAML
    defines them and returned. A `!!str` scalar is the string, as a value or a
    key. A null anywhere inside a value is JSON null and comes back as
    written. A merge key (`<<`) is read through its sources: the loaded value
    still holds each source, and every source is converted too, so a source
    holding any value withheld above (a tag, a date, a number too large, a key
    that is not a string) withholds the whole value with that reason, also
    when an own key or an earlier source hides that value in the merged
    result (dev returned such a value without the hidden part). An explicit
    tag on the merge list itself, including `!!seq`, withholds the mapping
    before its sources are read. The loader refuses recursive aliases.
    """
    from ruamel.yaml.comments import CommentedOrderedMap, TaggedScalar

    from ..utils.yaml import has_tagged_merge_list

    def has_tag(node: Any) -> bool:
        # A mapping or list keeps an explicit tag on `.tag.value`; None when
        # untagged (the core `!!map` / `!!seq` leave it None).
        return getattr(getattr(node, "tag", None), "value", None) is not None

    if value is None:
        return None, None
    if isinstance(value, bool) or type(value).__name__ == "ScalarBoolean":
        return bool(value), None
    if isinstance(value, TaggedScalar):
        if value.tag.value == _STR_TAG:
            return str(value.value), None
        return None, "tag"
    if isinstance(value, str):
        return str(value), None
    if isinstance(value, int):
        return int(value), None
    if isinstance(value, float):
        if math.isfinite(value):
            return float(value), None
        # `ScalarFloat` is the loader's class for a number written as a number
        # (`1.0e+400`), where a written `.inf` loads as a plain float. It is a
        # class name, not an API: if ruamel renames it this fails safe, to the
        # "nan" reason, which still withholds the value.
        return None, ("too_large" if type(value).__name__ == "ScalarFloat" else "nan")
    if isinstance(value, CommentedOrderedMap | tuple):
        return None, "pairs"
    if isinstance(value, dict):
        if has_tag(value) or has_tagged_merge_list(value):
            return None, "tag"
        # A merge key (`<<`) is already folded into `items()`. Check each
        # source too, including values hidden by the merge.
        for source in _merge_sources(value):
            _, problem = _plain_json(source)
            if problem is not None:
                return None, problem
        out: dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(k, TaggedScalar):
                if k.tag.value != _STR_TAG:
                    return None, "tag"
                k = str(k.value)
            if not isinstance(k, str):
                return None, "key"
            plain, problem = _plain_json(v)
            if problem is not None:
                return None, problem
            if k in out:  # `!!str a` beside `a`: one value would silently go
                return None, "same_key"
            out[str(k)] = plain
        return out, None
    if isinstance(value, list):
        if has_tag(value):
            return None, "tag"
        items = []
        for v in value:
            plain, problem = _plain_json(v)
            if problem is not None:
                return None, problem
            items.append(plain)
        return items, None
    if isinstance(value, datetime.date):
        return None, "date"
    if isinstance(value, bytes | bytearray):
        return None, "binary"
    if isinstance(value, collections.abc.Set):
        return None, "set"
    return None, "other"
