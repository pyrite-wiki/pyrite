"""Read-only proposal of each entry type's ``meta_fields`` (#2610, ADR-0055).

Walks a KB's entry files without writing anything anywhere, folds each key the
way a declaration folds it (ADR-0055 3a.5), classifies each key strictly by
what Pyrite knows (never by frequency), and emits a ``types:`` YAML snippet
that :func:`pyrite.schema.meta_fields.meta_fields_findings` accepts with zero
findings.

Key lists are never duplicated here: :data:`NEVER_META` and :data:`SPLIT_LISTS`
are imported from :mod:`pyrite.schema.meta_fields`, which tests pin against
``conformance/meta-lists.json``.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import KBConfig
from ..exceptions import FrontmatterError, outside_text
from ..schema.kb_schema import KBSchema
from ..schema.meta_fields import (
    NEVER_META,
    SPLIT_LISTS,
    WRITER_NAMES,
    _aliases,
    _known_fields,
    _list_fields,
    _parse,
    _resolve,
    declared_paths,
    merged_defaults,
    meta_spec_for,
)
from ..schema.meta_ledger import META_FORMAT_VERSIONS, meta_format_known
from ..storage.repository import KBRepository
from ..utils.frontmatter import load_frontmatter
from ..utils.kb_files import KBFileOutsideRootError, KBFiles, location_for_caller, placed

GROUP_NAMES: tuple[str, ...] = ("default", "declared", "split", "refused", "undecided")
_DEFAULT_ENTRY_TYPE = "note"


@dataclass
class MetaProposal:
    """Result of scanning a KB to propose ``types.<t>.meta_fields``."""

    kb: str
    meta_format_version: Any = None
    meta_format_known: bool = True
    message: str | None = None
    entry_count: int = 0
    types: dict[str, dict[str, Any]] = field(default_factory=dict)
    undeclared_types: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    yaml_snippet: str = "types: {}\n"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kb": self.kb,
            "meta_format_version": self.meta_format_version,
            "meta_format_known": self.meta_format_known,
            "message": self.message,
            "entry_count": self.entry_count,
            "types": self.types,
            "undeclared_types": self.undeclared_types,
            "skipped": self.skipped,
            "yaml": self.yaml_snippet,
        }


def _read_entry_bytes(root: Path, path: Path) -> bytes | None:
    """Read one KB file inside ``root`` without following links or hard links."""
    return KBFiles(root).read_bytes(path)


def _entry_type_of(meta: Mapping[str, Any]) -> str:
    raw = meta.get("type")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return _DEFAULT_ENTRY_TYPE


def _iter_top_items(meta: Mapping[str, Any]) -> Iterator[tuple[str, Any]]:
    """Give the mapping and dotted spellings the same path before folding."""
    for key, value in meta.items():
        if key == "metadata" and isinstance(value, Mapping):
            for sub, item in value.items():
                if isinstance(sub, str):
                    yield f"metadata.{sub}", item
        elif isinstance(key, str):
            yield key, value


@dataclass(frozen=True)
class _TypeContext:
    aliases: dict[str, str]
    list_fields: set[str]
    known_fields: set[str]
    defaults: set[str]
    declared_set: set[str]


def _type_context(schema: KBSchema, entry_type: str) -> _TypeContext:
    spec = meta_spec_for(schema, entry_type)
    return _TypeContext(
        aliases=_aliases(schema, entry_type),
        list_fields=_list_fields(schema, entry_type),
        known_fields=_known_fields(schema, entry_type),
        defaults=set(merged_defaults(schema, entry_type)),
        declared_set=set(declared_paths(spec)) if spec is not None else set(),
    )


def _extract_keys(meta: Mapping[str, Any], aliases: dict[str, str]) -> set[str]:
    """Count each path once per file, even when its parent is proposed whole."""
    seen: set[str] = set()
    for path, value in _iter_top_items(meta):
        key = path.removeprefix("metadata.")
        # _parse folds one prefix itself. Keep a second bag (and its children)
        # fully qualified so it is refused instead of becoming a real field.
        if key == "metadata" or key.startswith(("metadata.", "metadata[")):
            name = path
        else:
            name = aliases.get(key, key)
        seen.add(name)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, Mapping):
                    for sub in item:
                        if isinstance(sub, str):
                            seen.add(f"{name}[].{sub}")
        elif isinstance(value, Mapping):
            for sub in value:
                if isinstance(sub, str):
                    seen.add(f"{name}.{sub}")
    return seen


def _classify_key(key: str, ctx: _TypeContext) -> tuple[str, str | None]:
    """Classify one canonical key into exactly one group, plus refusal text if refused."""
    if key in ctx.declared_set:
        return "declared", None
    parsed, refusal = _parse(key, ctx.aliases, ctx.list_fields)
    if refusal is not None:
        return "refused", refusal
    assert parsed is not None
    name, kind = parsed
    if kind is None and name in WRITER_NAMES and name in ctx.known_fields:
        return (
            "refused",
            f"`{key}` is ambiguous: `{name}` names a writer's records "
            "(ADR-0055 3a.1) and a field this type declares; rename the field",
        )
    if kind is None and name in ctx.defaults and name not in NEVER_META:
        return "default", None
    if isinstance(kind, tuple) and name in SPLIT_LISTS and kind[1] in SPLIT_LISTS[name]:
        return "split", None
    return "undecided", None


def _render_yaml(schema: KBSchema, types_report: dict[str, dict[str, Any]]) -> str:
    """Render the ``types:`` YAML snippet containing only accepted active declarations
    and commented-out split-list choices."""
    blocks: list[str] = []
    for entry_type in sorted(types_report):
        groups = types_report[entry_type]["groups"]
        active_candidates = sorted(set(groups["default"]) | set(groups["declared"]))
        active = [k for k in active_candidates if not _resolve(schema, entry_type, [k]).findings]
        splits = sorted(groups["split"])
        if not active and not splits:
            continue
        # JSON strings are quoted YAML scalars, including after a choice is uncommented.
        lines = [f"  {json.dumps(entry_type)}:", "    meta_fields:"]
        lines.extend(f"      - {json.dumps(item)}" for item in active)
        lines.extend(f"      # - {json.dumps(item)}" for item in splits)
        blocks.append("\n".join(lines))
    if not blocks:
        return "types: {}\n"
    return "types:\n" + "\n".join(blocks) + "\n"


def propose(kb_config: KBConfig, *, entry_type: str | None = None) -> MetaProposal:
    """Scan ``kb_config`` without writing anything and propose ``meta_fields`` per type."""
    kb_config.require_folder()
    kb_config.check_readable()
    schema = kb_config.kb_schema

    if not meta_format_known(schema):
        supported = ", ".join(str(v) for v in META_FORMAT_VERSIONS)
        return MetaProposal(
            kb=kb_config.name,
            meta_format_version=schema.meta_format_version,
            meta_format_known=False,
            message=(
                f"Unknown meta_format_version {schema.meta_format_version!r} "
                f"(this Pyrite reads: {supported}); nothing proposed."
            ),
        )

    repo = KBRepository(kb_config)
    root = repo.path
    contexts: dict[str, _TypeContext] = {}
    type_entry_counts: dict[str, int] = defaultdict(int)
    type_key_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    skipped: list[dict[str, str]] = []

    def skip(path: Path, reason: str) -> None:
        rel = path.relative_to(root).as_posix()
        skipped.append(
            placed({"path": None, "reason": reason}, "path", location_for_caller(root, rel))
        )

    for path in sorted(repo.list_files()):
        try:
            raw = _read_entry_bytes(root, path)
        except KBFileOutsideRootError as exc:
            skip(path, outside_text(exc))
            continue
        except OSError as exc:
            skip(path, f"not readable: {outside_text(exc)}")
            continue
        if raw is None:
            skip(path, "not a regular file")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            skip(path, f"not readable as UTF-8: {outside_text(exc)}")
            continue
        try:
            parsed = load_frontmatter(text)
        except (FrontmatterError, ValueError, RecursionError) as exc:
            # Invalid timestamps and excessive nesting can raise outside FrontmatterError.
            skip(path, f"invalid frontmatter: {outside_text(exc)}")
            continue
        if parsed is None:
            skip(path, "no YAML frontmatter")
            continue
        meta = parsed[0]

        resolved_type = _entry_type_of(meta)
        if entry_type is not None and resolved_type != entry_type:
            continue

        ctx = contexts.get(resolved_type)
        if ctx is None:
            ctx = _type_context(schema, resolved_type)
            contexts[resolved_type] = ctx

        type_entry_counts[resolved_type] += 1
        for key in _extract_keys(meta, ctx.aliases):
            type_key_counts[resolved_type][key] += 1

    types_report: dict[str, dict[str, Any]] = {}
    undeclared_types: list[str] = []
    total_entries = 0

    for tname in sorted(type_entry_counts):
        entry_count = type_entry_counts[tname]
        total_entries += entry_count
        ctx = contexts[tname]
        declared_in_schema = tname in schema.types
        if not declared_in_schema:
            undeclared_types.append(tname)

        counts = dict(type_key_counts[tname])
        for declared_key in ctx.declared_set:
            counts.setdefault(declared_key, 0)

        keys_report: dict[str, dict[str, Any]] = {}
        groups: dict[str, list[str]] = {name: [] for name in GROUP_NAMES}
        for key in sorted(counts):
            count = counts[key]
            share = round(count / entry_count, 4) if entry_count else 0.0
            group, refusal = _classify_key(key, ctx)
            row: dict[str, Any] = {"group": group, "count": count, "share": share}
            if refusal is not None:
                row["refusal"] = refusal
            keys_report[key] = row
            groups[group].append(key)

        types_report[tname] = {
            "entry_count": entry_count,
            "declared_in_schema": declared_in_schema,
            "keys": keys_report,
            "groups": groups,
        }

    yaml_snippet = _render_yaml(schema, types_report)
    return MetaProposal(
        kb=kb_config.name,
        meta_format_version=schema.meta_format_version,
        meta_format_known=True,
        entry_count=total_entries,
        types=types_report,
        undeclared_types=undeclared_types,
        skipped=skipped,
        yaml_snippet=yaml_snippet,
    )
