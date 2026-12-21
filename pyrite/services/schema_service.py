"""Schema provisioning service — programmatic management of kb.yaml type
schemas, and the schema migration of a KB's entry files."""

from pathlib import Path
from typing import Any

from pyrite.config import KBConfig, PyriteConfig
from pyrite.exceptions import KBNotFoundError, ValidationError, outside_text
from pyrite.schema.reserved import RESERVED_FIELD_NAMES, reserved_field_error_message
from pyrite.schema.schema_version import schema_version_problem
from pyrite.utils.yaml import read_kb_yaml


def migration_operations(before: dict[str, Any], after: dict[str, Any]) -> list[Any]:
    """The operations that take the frontmatter values ``before`` to
    ``after``: a ``Set`` per key added or changed (in ``after``'s order), an
    ``Unset`` per key dropped. A key whose value is equal is not named, so
    its bytes stay."""
    from pyrite.storage.file_operations import Set, Unset

    ops: list[Any] = []
    for key, value in after.items():
        if key not in before or before[key] != value:
            ops.append(Set(key, value))
    for key in before:
        if key not in after:
            ops.append(Unset(key))
    return ops


def _kb_relative(file_path: Path, root: Path) -> str:
    """``file_path`` relative to the KB's root, as the report names a file
    (never the machine's absolute path); the path itself if it is outside."""
    try:
        return file_path.relative_to(root).as_posix()
    except ValueError:
        return str(file_path)


class SchemaService:
    """Manage kb.yaml schemas programmatically.

    Provides show/add/remove/set operations for type definitions
    in a KB's kb.yaml file.
    """

    def __init__(self, config: PyriteConfig):
        self.config = config

    def _get_kb(self, kb_name: str) -> KBConfig:
        """Get KB config or raise."""
        kb = self.config.get_kb(kb_name)
        if not kb:
            raise KBNotFoundError(f"KB '{kb_name}' not found")
        return kb

    def _require_kb_directory(self, kb: KBConfig) -> None:
        """Refuse schema writes when the registered KB directory is gone."""
        if not kb.path.is_dir():
            raise KBNotFoundError(
                f"KB '{kb.name}' directory is missing; re-register or remove the KB"
            )

    def _load_kb_yaml(self, kb: KBConfig) -> dict[str, Any]:
        """Load kb.yaml, returning empty dict if missing. Read only inside the
        KB: a kb.yaml that is a link out of it, or a hard link, raises
        ``KBFileReadOutsideRootError`` (``OUTSIDE_KB_ROOT``), so no schema
        command shows it or writes it back into the KB. One that cannot be
        loaded as a mapping raises ``KBConfigInvalidError`` before any write,
        so ``add``, ``remove`` and ``set`` never rewrite it (#1547)."""
        return read_kb_yaml(kb.path)

    def _save_kb_yaml(self, kb: KBConfig, data: dict[str, Any]) -> None:
        """Save kb.yaml and refresh in-memory config. A kb.yaml that is a link
        to a file outside the KB is refused, not written through
        (``KBFileOutsideRootError``).

        Every kb.yaml write passes here, so a KB marked read_only refuses
        them all, from every surface; `migrate_entries` refuses its entry
        writes itself.
        """
        kb.refuse_writes()
        from pyrite.utils.kb_files import KBFiles
        from pyrite.utils.yaml import dump_yaml_text

        KBFiles(kb.path).write_bytes(kb.kb_yaml_path, dump_yaml_text(data).encode("utf-8"))
        kb.load_kb_yaml()

    def show_schema(self, kb_name: str) -> dict[str, Any]:
        """Show the current schema for a KB."""
        kb = self._get_kb(kb_name)
        data = self._load_kb_yaml(kb)
        return {
            "kb_name": kb_name,
            **({"meta_fields": data["meta_fields"]} if "meta_fields" in data else {}),
            "types": (data.get("types") or {}),
            "policies": data.get("policies", {}),
            "validation": data.get("validation", {}),
        }

    def add_type(self, kb_name: str, type_name: str, type_def: dict[str, Any]) -> dict[str, Any]:
        """Add a type definition to kb.yaml.

        Args:
            kb_name: Knowledge base name.
            type_name: Type name to add.
            type_def: Type definition with description, required, optional, subdirectory.

        Returns:
            Result dict with added status.
        """
        kb = self._get_kb(kb_name)
        self._require_kb_directory(kb)
        data = self._load_kb_yaml(kb)

        types = data.get("types") or {}
        if type_name in types:
            raise ValidationError(f"Type '{type_name}' already exists in KB '{kb_name}'")

        fields = type_def.get("fields", {})
        if isinstance(fields, dict):
            collisions = set(fields.keys()) & RESERVED_FIELD_NAMES
            if collisions:
                first_col = sorted(collisions)[0]
                raise ValidationError(reserved_field_error_message(type_name, first_col))

        types[type_name] = type_def
        data["types"] = types
        self._save_kb_yaml(kb, data)

        return {"added": True, "type_name": type_name, "kb_name": kb_name}

    def remove_type(self, kb_name: str, type_name: str) -> dict[str, Any]:
        """Remove a type definition from kb.yaml.

        Args:
            kb_name: Knowledge base name.
            type_name: Type name to remove.

        Returns:
            Result dict with removed status.
        """
        kb = self._get_kb(kb_name)
        self._require_kb_directory(kb)
        data = self._load_kb_yaml(kb)

        types = data.get("types") or {}
        if type_name not in types:
            raise ValidationError(f"Type '{type_name}' not found in KB '{kb_name}'")

        del types[type_name]
        data["types"] = types
        self._save_kb_yaml(kb, data)

        return {"removed": True, "type_name": type_name, "kb_name": kb_name}

    def set_schema(self, kb_name: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Replace the schema sections (types, policies, validation) in kb.yaml.

        Preserves name, description, and other top-level keys.

        Args:
            kb_name: Knowledge base name.
            schema: Dict with types, policies, validation keys.

        Returns:
            Result dict with set status.
        """
        kb = self._get_kb(kb_name)
        self._require_kb_directory(kb)
        data = self._load_kb_yaml(kb)

        if "types" in schema:
            types_map = schema["types"]
            if isinstance(types_map, dict):
                for type_name, type_def in types_map.items():
                    if isinstance(type_def, dict):
                        fields = type_def.get("fields", {})
                        if isinstance(fields, dict):
                            collisions = set(fields.keys()) & RESERVED_FIELD_NAMES
                            if collisions:
                                first_col = sorted(collisions)[0]
                                raise ValidationError(
                                    reserved_field_error_message(type_name, first_col)
                                )

            data["types"] = schema["types"]
        if "policies" in schema:
            data["policies"] = schema["policies"]
        if "validation" in schema:
            data["validation"] = schema["validation"]

        self._save_kb_yaml(kb, data)

        type_count = len(data.get("types") or {})
        return {"set": True, "kb_name": kb_name, "type_count": type_count}

    def migrate_entries(
        self, kb_name: str, *, entry_type: str | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        """Migrate the KB's entry files to their type's schema version.

        Each entry whose ``_schema_version`` is behind its type's gets the
        registered migration chain applied to its frontmatter values, and
        the difference (a ``Set`` per key the chain added or changed, an
        ``Unset`` per key it dropped, ``_schema_version`` set to the type's
        version) is written onto the file's own bytes with ``apply`` and
        published with compare-and-replace (#955, B6 P4). Every other byte
        stays as written. A migration whose result its type's loader refuses
        is an error for that file, which keeps its bytes (ADR-0042 8a point
        4); ``dry_run`` counts and writes nothing, and reports that refusal
        too, so it predicts the real run.

        Returns ``checked`` (files read and judged), ``migrated`` (files
        behind, written unless ``dry_run``) and ``errors`` (``path`` and
        ``error`` per file that could not be read, judged, migrated or
        written; such a file is neither checked nor migrated, and keeps its
        bytes). The version is stamped only on a result that was written:
        a migration that raises is an error, never a stamp, so the file is
        tried again next time (#978 review, item 2). The written files are
        not re-indexed here; the caller says to run ``pyrite index sync``.
        """
        import copy

        from pyrite.migrations import get_migration_registry, load_plugin_migrations
        from pyrite.storage.entry_writer import publish_entry_text
        from pyrite.storage.file_operations import FrontmatterSpan, apply
        from pyrite.storage.repository import KBRepository
        from pyrite.utils.frontmatter import Frontmatter, describe, split_frontmatter
        from pyrite.utils.yaml import load_yaml

        kb = self._get_kb(kb_name)
        if not dry_run:
            # It rewrites entry files under the KB's root: a read-only KB
            # takes no write, as `_save_kb_yaml` refuses for kb.yaml.
            kb.refuse_writes()
        repo = KBRepository(kb)
        checked = 0
        migrated = 0
        errors: list[dict[str, str]] = []
        load_plugin_migrations()
        registry = get_migration_registry()

        for file_path in repo.list_files():
            try:
                # Inside the KB (``_read_inside``): a link out of it, or a hard
                # link, is an OUTSIDE_KB_ROOT error here, and nothing it holds
                # (a parse error quoting its text) reaches the report.
                raw = repo._read_inside(file_path)
                text = raw.decode("utf-8")
                split = split_frontmatter(text)
                if not isinstance(split, Frontmatter):
                    raise ValidationError(f"no frontmatter ({describe(split)})")
                values = load_yaml(split.text)
                if not isinstance(values, dict):
                    raise ValidationError("the frontmatter is not a mapping")
                type_name = values.get("type", "")
                if entry_type and type_name != entry_type:
                    continue

                type_schema = kb.kb_schema.get_type_schema(type_name)
                target = type_schema.version if type_schema else 0
                raw_sv = values.get("_schema_version", 0)
                problem = schema_version_problem(raw_sv)
                if problem:
                    raise ValidationError(problem)
                entry_sv = raw_sv
                if target > 0 and entry_sv > target:
                    raise ValidationError(
                        f"entry _schema_version ({entry_sv}) is newer than schema version ({target})"
                    )
                needs_save = target > 0 and entry_sv < target

                if needs_save:
                    # The registry's chain runs on a deep copy, so a
                    # migration that changes its input in place cannot
                    # change `before` too (the shallow copy lost such a
                    # change: only the version was stamped); one that
                    # raises reaches the `except` below and nothing is
                    # written. A type with no registered function gets the
                    # version alone, as the load-time chain gives it.
                    before = copy.deepcopy(values)
                    after = copy.deepcopy(values)
                    if registry.has_migrations(type_name):
                        after = registry.apply(type_name, after, entry_sv, target)
                    after["_schema_version"] = target
                    ops = migration_operations(before, after)
                    span = FrontmatterSpan(split.yaml_start, split.close_start, split.close_end)
                    new_text, _report = apply(text, ops, span)
                    # The result must load as its type (ADR-0042 8a point 4),
                    # as `KBService._update` checks before it writes: a
                    # migration that leaves a file its loader refuses is an
                    # error for this file, which keeps its bytes. A dry run
                    # asks the same, so it predicts the real run.
                    repo.load_entry_from_bytes(file_path, new_text.encode("utf-8"))
                    if not dry_run:
                        publish_entry_text(file_path, new_text, expect=raw, root=kb.path)
                # Counted after the write: a file that failed to write was
                # neither checked nor migrated.
                checked += 1
                if needs_save:
                    migrated += 1
            except Exception as e:
                errors.append({"path": _kb_relative(file_path, kb.path), "error": outside_text(e)})

        return {
            "kb_name": kb_name,
            "dry_run": dry_run,
            "checked": checked,
            "migrated": migrated,
            "errors": errors,
        }
