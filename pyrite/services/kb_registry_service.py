"""
KB Registry Service — DB-first unified KB lifecycle management.

All surfaces (CLI, REST API, MCP, Web UI) delegate KB CRUD here.
Config.yaml KBs are seeded as source="config"; user-added KBs are source="user".
"""

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from ..config import KBConfig, PyriteConfig
from ..exceptions import (
    ConfigError,
    ConflictError,
    KBAlreadyExistsError,
    KBDefinedInConfigError,
    KBNotFoundError,
    KBPathNotAllowedError,
    KBPresetPathTakenError,
    KBProtectedError,
    ValidationError,
)
from ..storage.database import PyriteDB
from ..storage.index import IndexManager
from ..utils.atomic_write import ABSENT, FileChanged, HardLinked
from ..utils.file_lock import LockTimeout
from ..utils.kb_files import KBFiles, kb_path_for_caller, placed
from .credential_events import announce_kb_policy_change
from .qa_cache import index_fingerprint

logger = logging.getLogger(__name__)

#: How long a read-tier route may reuse a KB's health report (seconds).
HEALTH_CACHE_SECONDS = 60.0
_HEALTH_CACHE_MAX = 256
_HEALTH_CACHE: dict[tuple[str, str], tuple[float, tuple, dict[str, Any]]] = {}
_HEALTH_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_HEALTH_LOCKS_GUARD = threading.Lock()


def _health_lock(key: tuple[str, str]) -> threading.Lock:
    """One lock per (index, KB): a pass for one KB never waits on another's."""
    with _HEALTH_LOCKS_GUARD:
        if len(_HEALTH_LOCKS) >= _HEALTH_CACHE_MAX and key not in _HEALTH_LOCKS:
            _HEALTH_LOCKS.clear()
        return _HEALTH_LOCKS.setdefault(key, threading.Lock())


#: (index path, KB name) pairs whose kept "none" this process has reported:
#: `KBRegistryService._seeded_default_role` says it once, not at every seed.
_KEPT_CLOSED_LOGGED: set[tuple[str, str]] = set()


#: The write faults that mean something changed the KB's folder while a
#: registration wrote into it: a name it creates exclusively appeared
#: (``FileExistsError``), a folder or file was replaced under the lock
#: (``FileChanged``, ``KBFolderChanged``), a file gained a second name
#: (``HardLinked``), or another writer held the lock (``LockTimeout``). After
#: the unwind, ``add_kb`` answers each as ``ConflictError`` (``CONFLICT``,
#: retryable) on every surface. Any other fault is the server's and is
#: re-raised as it is, after the unwind.
_CONCURRENT_CHANGE = (FileExistsError, FileChanged, HardLinked, LockTimeout)


class _Created:
    """What one ``add_kb`` call created, so its unwind removes exactly that.

    Only what this call itself created is ever recorded, and each is
    recorded the moment it is created, before anything after it can fail:

    - ``outer``: the KB's folder and the folders above it, each recorded
      when its own ``mkdir`` returns (one level at a time); a folder found
      there, or made by another writer meanwhile, is not recorded.
    - ``folders``: preset folders inside the KB, reported by
      ``KBFiles.make_dirs`` for each ``mkdir`` it made itself.
    - ``files``: ``kb.yaml`` and templates, reported by ``KBFiles.write_bytes``
      once its exclusive create has published the file; a create refused
      because the name was taken is never reported.

    The undo removes through ``KBFiles`` inside the KB (a folder only while
    empty, a file only while its bytes are the ones written) and with
    ``rmdir`` outside it (empty only).
    """

    def __init__(self, kb_path: Path):
        self.kb_path = kb_path
        self.outer: list[Path] = []  # deepest first
        self.folders: list[Path] = []
        self.files: list[tuple[Path, bytes]] = []

    def make_kb_folder(self) -> None:
        """Make the KB's folder and any missing above it, top down, one
        ``mkdir`` each; record each this call made as it is made."""
        missing = []
        here = self.kb_path
        while not os.path.lexists(here) and here != here.parent:
            missing.append(here)
            here = here.parent
        for folder in reversed(missing):
            try:
                folder.mkdir()
            except FileExistsError:
                continue  # made by another writer meanwhile: not this call's
            self.outer.insert(0, folder)
        if not missing:
            self.kb_path.mkdir(exist_ok=True)  # there: a file at the path is refused

    def _folder_made(self, path: Path, kind: str) -> None:
        self.folders.append(path)

    def make_dirs(self, inside: KBFiles, folder: Path) -> None:
        """Make ``folder`` through ``KBFiles.make_dirs``, recording each
        folder that call itself made, as it makes it."""
        inside.make_dirs(folder, on_create=self._folder_made)

    def write_new(self, inside: KBFiles, path: Path, data: bytes) -> None:
        """Create ``path`` with ``data`` exclusively; record the file once
        this call has published it (and any folder it made on the way)."""

        def made(created: Path, kind: str) -> None:
            if kind == "file":
                self.files.append((created, data))
            else:
                self.folders.append(created)

        inside.write_bytes(path, data, expect=ABSENT, on_create=made)

    def undo(self, name: str) -> None:
        """Remove what was recorded: files whose bytes are unchanged, then
        empty folders deepest first, then the outer folders. Never raises:
        what cannot be removed is logged and left, and the caller's failure
        is the answer."""
        inside = KBFiles(self.kb_path)
        for path, data in reversed(self.files):
            try:
                inside.unlink_unchanged([(path, ("bytes", data))])
            except FileChanged:
                logger.warning("KB '%s': %s changed since it was written; kept", name, path)
            except Exception:
                logger.error("KB '%s': could not remove %s on unwind", name, path, exc_info=True)
        for folder in sorted(self.folders, key=lambda p: len(p.parts), reverse=True):
            try:
                inside.remove_empty_folder(folder)
            except Exception:
                logger.error("KB '%s': could not remove %s on unwind", name, folder, exc_info=True)
        for folder in self.outer:
            try:
                folder.rmdir()
            except FileNotFoundError:
                continue  # removed by someone else meanwhile
            except OSError:
                break  # no longer empty: something else uses it now


KB_TYPE_REQUIRED = (
    "kb_type cannot be cleared: a KB always has a type. "
    "Omit kb_type to keep it, or send the type to change it to."
)


def _health_for_caller(report: dict[str, Any]) -> dict[str, Any]:
    """A KB health report as the current caller may see it (a copy): the
    root is the local process's to see, left out for a network caller.
    ``path_exists`` stays: it says whether the root the operator
    configured exists, and names no path."""
    shaped = dict(report)
    return placed(shaped, "path", kb_path_for_caller(report.get("path")))


class KBRegistryService:
    """Unified KB registry backed by the DB kb table."""

    #: The row fields `update_kb` changes.
    UPDATABLE_FIELDS = frozenset({"description", "kb_type", "default_role"})

    def __init__(self, config: PyriteConfig, db: PyriteDB, index_mgr: IndexManager | None = None):
        # `index_mgr` is needed only by the operations that index (add, reindex,
        # health); the access policy reads registrations without one.
        self.config = config
        self.db = db
        self.index_mgr = index_mgr

    def is_registered(self, name: str) -> bool:
        """Does the index registry hold a KB called `name`?

        A plain read of the `kb` table through this service's session, never
        the ORM identity map: committed rows are seen at once; a row written but
        not yet committed on another connection is not.
        """
        return bool(self.db.execute_sql("SELECT 1 FROM kb WHERE name = :name", {"name": name}))

    def registered_default_role(self, name: str) -> str | None:
        """The `default_role` the registry row stores, as stored -- unconfined.

        None when the row has none or there is no row. Whether an untrusted
        config may honour it is the access policy's question
        (`PyriteConfig.confined_default_role`), not the registry's.
        """
        rows = self.db.execute_sql("SELECT default_role FROM kb WHERE name = :name", {"name": name})
        return rows[0]["default_role"] if rows else None

    def seed_from_config(self) -> int:
        """Reconcile config.yaml KB ownership in the DB. Idempotent.

        KBs removed from config.yaml become user-managed without losing data.
        Returns the number of KBs seeded from the current config.
        """
        import sqlite3

        from sqlalchemy import update
        from sqlalchemy.exc import SQLAlchemyError

        from ..storage.errors import storage_error_from
        from ..storage.models import KB

        try:
            count = 0
            for kb in self.config.knowledge_bases:
                self.db.register_kb(
                    name=kb.name,
                    kb_type=kb.kb_type,
                    path=str(kb.path),
                    description=kb.description,
                    source="config",
                    default_role=self._seeded_default_role(kb),
                )
                count += 1

            config_names = [kb.name for kb in self.config.knowledge_bases]
            self.db.session.execute(
                update(KB)
                .where(KB.source == "config", KB.name.not_in(config_names))
                .values(source="user")
            )
            self.db.session.commit()
            self.db.merge_registered_kbs(self.config)
            return count
        except (sqlite3.Error, SQLAlchemyError) as exc:
            try:
                self.db.session.rollback()
            except (sqlite3.Error, SQLAlchemyError):
                logger.debug("Session rollback failed after registry seed error", exc_info=True)
            raise storage_error_from(exc, "Syncing KB registry with index failed") from exc

    def _seeded_default_role(self, kb: KBConfig) -> str | None:
        """The ``default_role`` the seed stores for config.yaml KB `kb`: the
        file's value, except that an upgrade never opens a KB that was closed.

        A KB with no ``default_role`` line whose row already says "none" (an
        earlier version stored it, or the line was removed) keeps "none"
        until config.yaml itself sets a ``default_role``; it is said once per
        process, naming the line to add. The in-memory entry is left as the
        file has it, so a later save never writes a line the operator did
        not. The access policy holds the same rule when no seed has run
        (`AccessPolicy.kb_default_role`).
        """
        if kb.default_role is not None or self.registered_default_role(kb.name) != "none":
            return kb.default_role
        key = (str(self.config.settings.index_path), kb.name)
        if key not in _KEPT_CLOSED_LOGGED:
            _KEPT_CLOSED_LOGGED.add(key)
            from ..config import current_config_file

            logger.warning(
                "KB %r has no default_role in %s; keeping the stored 'none' (closed). "
                "Add 'default_role: none' under that KB in %s to keep it closed, or "
                "'default_role: read' (or write) to open it.",
                kb.name,
                current_config_file().name,
                current_config_file().name,
            )
        return "none"

    def list_kbs(
        self,
        type_filter: str | None = None,
        *,
        limit: int | None = None,
        offset: int = 0,
        kb_names: set[str] | None = None,
        include_yaml_origin: bool = True,
    ) -> list[dict[str, Any]]:
        """List KBs from the registry, optionally filtering and paging in SQL."""
        from sqlalchemy import bindparam, text

        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise ValueError("limit must be a positive integer")
        if (
            isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
            or (offset and limit is None)
        ):
            raise ValueError("offset requires a non-negative offset and a limit")
        if kb_names is not None and not kb_names:
            return []

        clauses = []
        params: dict[str, Any] = {}
        if type_filter:
            clauses.append("kb.kb_type = :type_filter")
            params["type_filter"] = type_filter
        if kb_names is not None:
            clauses.append("kb.name IN :kb_names")
            params["kb_names"] = sorted(kb_names)

        query = (
            "SELECT kb.*, COALESCE(entry_counts.entry_count, 0) AS live_entry_count "
            "FROM kb LEFT JOIN ("
            "SELECT kb_name, COUNT(DISTINCT id) AS entry_count "
            "FROM entry GROUP BY kb_name"
            ") AS entry_counts ON entry_counts.kb_name = kb.name"
        )
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY name"
        if limit is not None:
            query += " LIMIT :limit"
            params["limit"] = limit
            if offset:
                query += " OFFSET :offset"
                params["offset"] = offset

        statement = text(query)
        if kb_names is not None:
            statement = statement.bindparams(bindparam("kb_names", expanding=True))
        rows = self.db.session.execute(statement, params).fetchall()

        result = []
        for row in rows:
            r = dict(row._mapping)
            # Enrich with config metadata (read_only, shortname, etc.)
            cfg = self.config.get_kb(r["name"])
            kb_info = {
                "name": r["name"],
                "type": r.get("kb_type", "generic"),
                "path": None,  # placed below: the local process's to see
                "description": r.get("description", ""),
                "source": r.get("source", "user"),
                "read_only": cfg.read_only if cfg else False,
                "shortname": cfg.shortname if cfg else None,
                "entries": r.get("live_entry_count", 0) or 0,
                "indexed": bool(r.get("last_indexed")),
                "last_indexed": r.get("last_indexed"),
                "default_role": r.get("default_role"),
            }
            if include_yaml_origin:
                kb_info["default_role_editable"] = (
                    self._yaml_origin(r["name"], r.get("repo_id")) != "hand"
                )
            result.append(placed(kb_info, "path", kb_path_for_caller(r.get("path", ""))))
        return result

    def get_kb(self, name: str) -> dict[str, Any] | None:
        """Get a single KB from DB."""
        from ..storage.models import KB

        kb = self.db.session.get(KB, name)
        if not kb:
            return None
        cfg = self.config.get_kb(name)
        stats = self.db.get_kb_stats(name) or {}
        info = {
            "name": kb.name,
            "type": kb.kb_type,
            "path": None,  # placed below: the local process's to see
            "description": kb.description or "",
            "source": kb.source or "user",
            "read_only": cfg.read_only if cfg else False,
            "shortname": cfg.shortname if cfg else None,
            "entries": stats.get("entry_count", 0),
            "indexed": bool(kb.last_indexed),
            "last_indexed": kb.last_indexed,
            "default_role": kb.default_role,
            "default_role_editable": self._yaml_origin(name, kb.repo_id) != "hand",
        }
        return placed(info, "path", kb_path_for_caller(kb.path))

    def add_kb(
        self,
        name: str,
        path: str,
        kb_type: str = "generic",
        description: str = "",
    ) -> dict[str, Any]:
        """Register a new user KB in the DB (not config.yaml).

        If ``kb_type`` matches a registered plugin preset, the preset is
        materialized into the KB directory (kb.yaml, subdirectories, templates).
        A directory that already has a kb.yaml is registered as it stands and
        nothing is written inside it (#945).

        All or nothing: a refusal or failure at any step after the checks
        removes what this call created (``_Created``) and its registry row
        before it is raised, so the folder is as it was. A write that met a
        change made meanwhile is raised as ``ConflictError``.

        Raises KBAlreadyExistsError (a ConfigError) if a KB with the same
        name already exists, and InvalidKBNameError (also a ConfigError) if
        the name is not a plain one; both are checked before anything is
        written. A KB already written by hand in config.yaml is not
        re-validated: only a new registration is checked.
        """
        from ..storage.models import KB
        from .kb_names import refuse_non_plain_kb_name, refuse_reserved_kb_name

        refuse_reserved_kb_name(name)
        refuse_non_plain_kb_name(name)
        existing = self.db.session.get(KB, name)
        if existing:
            raise KBAlreadyExistsError(f"KB '{name}' already exists")

        # Checked before anything is created: no directory, no preset, no row.
        self.config.refuse_outside_tree(path, f"adding KB '{name}'")
        resolved = Path(path).expanduser().resolve()
        self._refuse_outside_kb_roots(resolved)
        if resolved.exists() and not resolved.is_dir():
            # A file at the KB's path is refused with a typed error before
            # anything is created; the folder itself is made inside the unit
            # below (``_Created.make_kb_folder``), so a refusal writes nothing.
            raise ValidationError(
                f"'{path}' is a file, not a directory; adding KB '{name}' needs a directory"
            )

        # One unit from the first folder made to the registry row: when any
        # step fails, what this call created is removed before it answers
        # (``_Created.undo``), so the folder is as it was and the next attempt
        # applies the preset in full. ADR-0042: only what this call wrote, and
        # a file only if its bytes are still the ones written.
        created = _Created(resolved)
        folder_made = row_written = False
        try:
            created.make_kb_folder()
            folder_made = True
            self._apply_preset(resolved, name, kb_type, description, created)
            self.db.register_kb(
                name=name,
                kb_type=kb_type,
                path=str(resolved),
                description=description,
                source="user",
            )
            row_written = True

            # config._db_kb_cache is only populated once, on first DB access
            # (create_app()'s _app_get_db() calls db.merge_registered_kbs()
            # lazily and then never again). Without this, a KB registered here
            # is invisible to config.get_kb()/all_kbs() -- and therefore to
            # KBService.get_kb() and entry creation -- for the rest of this
            # process's life, even though it's already committed to the DB.
            # Update the in-memory cache immediately so it's usable in the same
            # request/process, not just after a restart.
            self.config.register_db_kbs(
                [
                    {
                        "name": name,
                        "path": str(resolved),
                        "kb_type": kb_type,
                        "description": description,
                        "default_role": None,
                    }
                ]
            )
        except BaseException as exc:
            if row_written:
                # The name was refused above if it existed, so the row is ours.
                self._forget_new_row(name)
            created.undo(name)
            # Making the KB's folder itself is not a write into it: a file at
            # the path is the caller's to fix, not a change made meanwhile.
            if folder_made and isinstance(exc, _CONCURRENT_CHANGE):
                raise ConflictError(
                    f"Registering KB '{name}' met a change in its folder made meanwhile "
                    "(a file or folder created or replaced while it wrote); what it had "
                    "written was removed. Retry."
                ) from exc
            raise

        return self.get_kb(name)  # type: ignore[return-value]

    def _refuse_outside_kb_roots(self, resolved: Path) -> None:
        """A network caller registers a KB only in a folder under one of
        ``settings.kb_roots`` (``KBPathNotAllowedError`` otherwise); the local
        operator (``is_local_process``) registers any path.

        The refusal is raised to a network caller only, so its text names no
        root: a server path reaches no network caller, an admin's refusal
        included (the operator tells an admin where KBs may go).

        ``resolved`` is the requested path fully resolved (symbolic links and
        ``..`` followed, as far as the path exists), and each root is resolved
        when the configuration loads, so neither a link nor ``..`` reaches
        outside a root. A root itself is not a KB path: a KB goes in a folder
        under it."""
        from .acting import is_local_process

        if is_local_process():
            return
        roots = list(self.config.settings.kb_roots)
        if any(root in resolved.parents for root in roots):
            return
        if not roots:
            raise KBPathNotAllowedError(
                "Registering a KB path over the network is off: no kb_roots are configured. "
                "The operator can register it with `pyrite kb add`, or list the folders "
                "network callers may use in settings.kb_roots."
            )
        raise KBPathNotAllowedError(
            "A KB registered over the network must be in a folder under one of the "
            "configured kb_roots. The operator can tell you which folders those are, "
            "or register this path with `pyrite kb add`."
        )

    def _forget_new_row(self, name: str) -> None:
        """Remove the registry row ``add_kb`` wrote, on its unwind."""
        try:
            self.db.unregister_kb(name)
        except Exception:
            logger.error(
                "KB '%s': could not remove its registry row on unwind", name, exc_info=True
            )
        try:
            self.config.forget_db_kb(name)
        except Exception:
            logger.error("KB '%s': could not forget it in memory on unwind", name, exc_info=True)

    def _apply_preset(
        self,
        kb_path: Path,
        name: str,
        kb_type: str,
        description: str,
        created: "_Created | None" = None,
    ) -> None:
        """Materialize a plugin preset into the KB directory.

        Creates subdirectories, generates entry templates for each type, and
        writes kb.yaml with type definitions last: a kb.yaml means "already a
        KB" to the next registration (#945), so it is written only once
        everything else is there. Each folder and file this call creates is
        recorded in ``created``, for ``add_kb``'s unwind.
        """
        from ..utils.kb_files import KBFileOutsideRootError
        from ..utils.yaml import dump_yaml_text

        try:
            from ..plugins import get_registry

            presets = get_registry().get_all_kb_presets()
        except Exception:
            logger.debug("No plugin registry available, skipping preset", exc_info=True)
            return

        preset = presets.get(kb_type)
        if not preset:
            return

        # A kb.yaml means this directory is already a KB (#945), so it is being
        # registered, not created. Registering must not write inside it: Pyrite
        # is additive to hand maintenance, and a scaffold belongs to `init` or
        # to an explicit request, not to registering what is already there.
        # ``KBFiles.present``: a kb.yaml that is a link out of the folder is
        # there whatever it points at, so nothing is written through it.
        inside = KBFiles(kb_path)
        if inside.present(kb_path / "kb.yaml"):
            logger.info("KB '%s' already has a kb.yaml, leaving its files alone", name)
            return

        logger.info("Applying preset '%s' to KB '%s'", kb_type, name)

        # Build kb.yaml content
        kb_yaml: dict[str, Any] = {
            "name": name,
            "kb_type": kb_type,
            "description": description or preset.get("description", ""),
        }
        if preset.get("guidelines"):
            kb_yaml["guidelines"] = preset["guidelines"]
        if preset.get("policies"):
            kb_yaml["policies"] = preset["policies"]

        # Types section
        types_section: dict[str, Any] = {}
        for type_name, type_info in preset.get("types", {}).items():
            td: dict[str, Any] = {}
            if type_info.get("description"):
                td["description"] = type_info["description"]
            if type_info.get("required"):
                td["required"] = type_info["required"]
            if type_info.get("optional"):
                td["optional"] = type_info["optional"]
            if type_info.get("subdirectory"):
                td["subdirectory"] = type_info["subdirectory"]
            if type_info.get("edge_type"):
                td["edge_type"] = True
            if type_info.get("endpoints"):
                td["endpoints"] = type_info["endpoints"]
            types_section[type_name] = td
        if types_section:
            kb_yaml["types"] = types_section

        # Every path the preset makes, and its kind, is decided before
        # anything is written, so a refused preset leaves the folder as it
        # was. A path that resolves outside the folder (a link out, dangling
        # or not, or a folder on the way that is one) refuses the whole
        # preset with KBFiles' refusal (OUTSIDE_KB_ROOT), whatever lies
        # outside. A file (or a link that is not to a folder) where the
        # preset makes a folder refuses it with PATH_EXISTS, naming the
        # KB-relative path. A template path that is taken (by anything) is
        # left as it is, below. A failure after the first write (a change
        # made meanwhile, a write fault, the registry write) is undone by
        # add_kb from what ``created`` recorded.
        kb_yaml_path = kb_path / "kb.yaml"
        templates_dir = kb_path / "_templates"
        folders = [kb_path / d for d in preset.get("directories", [])] + [templates_dir]
        templates = [
            (templates_dir / f"{type_name}.md", type_name, type_info)
            for type_name, type_info in preset.get("types", {}).items()
        ]
        for planned in [kb_yaml_path, *folders, *(t[0] for t in templates)]:
            if not inside.contains(planned):
                logger.warning("KB '%s': %s leads outside its folder", name, planned)
                raise KBFileOutsideRootError()
        for folder in folders:
            taken = inside.not_a_folder(folder)
            if taken is not None:
                logger.warning("KB '%s': %s is not a folder; preset not applied", name, taken)
                raise KBPresetPathTakenError(kb_type, taken)

        if created is None:
            created = _Created(kb_path)

        # Create subdirectories, beneath the folder, no link followed.
        for folder in folders:
            created.make_dirs(inside, folder)

        # Generate entry templates; one already there is left as it is.
        for template_path, type_name, type_info in templates:
            if inside.present(template_path):
                continue
            template_content = self._generate_template(type_name, type_info)
            created.write_new(inside, template_path, template_content.encode("utf-8"))

        # kb.yaml last, created exclusively: it was absent (the early return
        # above), and one that appeared meanwhile refuses the write.
        created.write_new(inside, kb_yaml_path, dump_yaml_text(kb_yaml).encode("utf-8"))
        logger.info("Wrote kb.yaml for KB '%s'", name)

        logger.info(
            "Preset '%s' applied: %d types, %d directories, %d templates",
            kb_type,
            len(types_section),
            len(preset.get("directories", [])),
            len(preset.get("types", {})),
        )

    @staticmethod
    def _generate_template(type_name: str, type_info: dict[str, Any]) -> str:
        """Generate an entry template markdown file for a type."""
        lines = ["---"]
        lines.append(f"template_name: {type_name}")
        lines.append(
            f"template_description: Create a new {type_info.get('description', type_name)}"
        )
        lines.append(f"entry_type: {type_name}")
        # Add optional fields as empty frontmatter values
        for field_name in type_info.get("optional", []):
            if field_name in ("importance", "tags"):
                continue
            lines.append(f"{field_name}: ")
        lines.append("---")
        lines.append("")
        # Body with guidance
        desc = type_info.get("description", type_name)
        lines.append(f"<!-- {desc} -->")
        lines.append("")
        return "\n".join(lines)

    def remove_kb(self, name: str) -> bool:
        """Remove a user-added KB. Raises KBProtectedError for config KBs."""
        from ..storage.models import KB

        kb = self.db.session.get(KB, name)
        if not kb:
            raise KBNotFoundError(f"KB '{name}' not found")

        if (kb.source or "user") == "config":
            raise KBProtectedError(
                f"KB '{name}' is defined in config.yaml and cannot be removed via the registry. "
                "Edit config.yaml to remove it."
            )

        self.db.unregister_kb(name)
        self.config.forget_db_kb(name)
        announce_kb_policy_change(name)
        return True

    def update_kb(self, name: str, **updates: Any) -> dict[str, Any]:
        """Update KB metadata (description, kb_type, default_role).

        The change is visible to this process's config -- and so to the
        access policy and every anonymous surface -- when this returns.

        ``default_role`` has one source of truth per KB. A registry KB's is
        its row. A KB the server itself wrote into config.yaml (ephemeral,
        repo-subscribed) has its entry there, which the server rewrites with
        the row. A KB an operator wrote into config.yaml by hand is theirs:
        any metadata edit is refused (`KBDefinedInConfigError`, naming the
        file) rather than reported as done and overridden by the file. Every
        entry save and sync rewrites such a row from that file, so accepting
        the edit would only make the value vanish on the next reindex (#1116).
        """
        from ..config import CONFIG_WRITE_LOCK, current_config_file, save_config
        from ..storage.models import KB

        # Refuse before anything is written, so none of the request is applied.
        # A key outside `UPDATABLE_FIELDS` is a caller's typo, never dropped
        # silently; a KB always has a type, so `kb_type` is never null or blank.
        unknown = sorted(set(updates) - self.UPDATABLE_FIELDS)
        if unknown:
            raise ValidationError(
                f"Unknown KB field(s) {', '.join(repr(k) for k in unknown)}: "
                f"accepted fields are {', '.join(sorted(self.UPDATABLE_FIELDS))}"
            )
        if "kb_type" in updates and not (
            isinstance(updates["kb_type"], str) and updates["kb_type"].strip()
        ):
            raise ValidationError(KB_TYPE_REQUIRED)

        if "default_role" in updates:
            from ..config import validate_kb_default_role

            try:
                validate_kb_default_role(updates["default_role"], f"KB '{name}'")
            except ConfigError:
                raise ValidationError(
                    "default_role must be 'none', 'read' or 'write', or null for the "
                    "instance default"
                ) from None

        kb = self.db.session.get(KB, name)
        if not kb:
            raise KBNotFoundError(f"KB '{name}' not found")

        origin = self._yaml_origin(name, kb.repo_id)
        if origin == "hand" and updates:
            raise KBDefinedInConfigError(
                f"KB '{name}' is defined by hand in {current_config_file().name}, which is "
                f"the source of truth for its metadata. Change {', '.join(sorted(updates))} "
                "there and restart the server."
            )
        if "default_role" in updates and (
            self.config.confined_default_role(updates["default_role"]) != updates["default_role"]
        ):
            raise ConfigError(
                f"Refusing to set default_role '{updates['default_role']}' on '{name}': this "
                "server runs on an untrusted repo-local config, where a KB can only be closed. "
                "Publish KBs from a trusted config (~/.pyrite or PYRITE_CONFIG_DIR)."
            )
        current = self.config.get_kb(name)
        role_before = current.default_role if current is not None else kb.default_role
        written = self.config.yaml_kb(name) if origin == "server" else None
        # Mutate -> save -> commit as one step: no other save can write this
        # change to the file while it may still be rolled back.
        with CONFIG_WRITE_LOCK:
            for key, value in updates.items():
                setattr(kb, key, value)
            if "default_role" in updates and written is not None:
                # The server's own config.yaml entry is this KB's policy:
                # rewrite it first, so a refused save leaves neither changed.
                previous = written.default_role
                written.default_role = updates["default_role"]
                try:
                    save_config(self.config)
                except BaseException:
                    written.default_role = previous
                    self.db.session.rollback()
                    raise
            self.db.session.commit()
        self._refresh_config_view()
        if "default_role" in updates and updates["default_role"] != role_before:
            announce_kb_policy_change(name)
        return self.get_kb(name)  # type: ignore[return-value]

    def _yaml_origin(self, name: str, repo_id: int | None) -> str:
        """Who wrote KB `name`'s config.yaml entry: "none" (a registry KB,
        no entry), "server" or "hand".

        "server" only on evidence the server alone writes, never on a key
        an operator could type: an ephemeral KB's directory inside the
        server's ephemeral root, or a repo-subscribed KB whose registry row
        is linked to the index's repository record of the same name.
        Anything else in config.yaml is the operator's.
        """
        from ..storage.kb_ops import ephemeral_root, is_ephemeral_kb_path

        kb = self.config.yaml_kb(name)
        if kb is None:
            return "none"
        if kb.ephemeral:
            try:
                if is_ephemeral_kb_path(ephemeral_root(self.config), str(kb.path)):
                    return "server"
            except (OSError, RuntimeError, ValueError):
                return "hand"
        if kb.repo and repo_id is not None:
            repo = self.db.get_repo(repo_id=repo_id)
            if repo and repo.get("name") == kb.repo:
                return "server"
        return "hand"

    def _refresh_config_view(self) -> None:
        """Make the config's view of the registry KBs equal the rows.

        Re-read through `merge_registered_kbs`, the one loader of registry
        rows (it applies the untrusted-config confinement and the orphaned
        ephemeral rule), which builds the new lookup aside and swaps it in:
        a row the loader now refuses leaves it, and no reader sees the KB
        missing while it is rebuilt.
        """
        self.db.merge_registered_kbs(self.config)

    @classmethod
    def count_entry_files(cls, kb: KBConfig) -> int:
        """Count real markdown entry files in a KB, matching the walk's rules."""
        from ..storage.repository import KBRepository

        return sum(1 for _ in KBRepository(kb).list_files())

    def reindex_kb(self, name: str) -> dict[str, Any]:
        """Reindex a specific KB. Works for both config and user KBs.

        The one reconcile (``IndexManager.sync_kb``): ``added``, ``updated``,
        ``removed``, ``malformed``, non-regular ``skipped`` files and
        ``duplicates``.
        """
        # Try config first
        kb_config = self.config.get_kb(name)
        if kb_config:
            return self.index_mgr.sync_kb(kb_config)

        # Fall back to DB-only KB
        kb_config = self.get_kb_config(name)
        if not kb_config:
            raise KBNotFoundError(f"KB '{name}' not found")
        return self.index_mgr.sync_kb(kb_config)

    def health_kb(self, name: str, *, max_age: float = 0.0) -> dict[str, Any]:
        """Report the live entry count and the shared index-health verdict.

        The report parses every file of the KB. ``max_age`` is how many seconds old a report
        for this KB may be: 0, the default, always computes it (the CLI and
        the admin tools); a read-tier route passes ``HEALTH_CACHE_SECONDS``,
        so any number of callers cost one pass per window. Concurrent callers
        wait for the one pass instead of each starting their own.

        Reading changes nothing: a KB registered in the database (``kb add``)
        is checked through a config holding just that KB, never merged into
        the shared config or written back.
        """
        if max_age <= 0:
            return _health_for_caller(self._health_kb(name))
        key = (str(self.db.db_path), name)
        with _health_lock(key):
            # Reused only while the index of this KB is unchanged, so an
            # entry written, removed or re-indexed shows at once.
            fingerprint = index_fingerprint(self.db, [name])
            hit = _HEALTH_CACHE.get(key)
            if hit is not None and hit[1] == fingerprint and time.monotonic() - hit[0] < max_age:
                return _health_for_caller(hit[2])
            result = self._health_kb(name)
            if len(_HEALTH_CACHE) >= _HEALTH_CACHE_MAX:
                _HEALTH_CACHE.clear()
            _HEALTH_CACHE[key] = (time.monotonic(), fingerprint, result)
            return _health_for_caller(result)

    def _health_kb(self, name: str) -> dict[str, Any]:
        from ..storage.models import KB

        kb = self.db.session.get(KB, name)
        if not kb:
            raise KBNotFoundError(f"KB '{name}' not found")

        kb_path = Path(kb.path)
        path_exists = kb_path.exists()

        kb_config = self.get_kb_config(name)
        file_count = (
            self.count_entry_files(kb_config or KBConfig(name=name, path=kb_path))
            if path_exists
            else 0
        )

        from .index_health import health_verdict, network_shape

        stats = self.db.get_kb_stats(name) or {}
        entry_count = stats.get("entry_count", 0)
        scoped = PyriteConfig(
            knowledge_bases=[kb_config] if kb_config else [], settings=self.config.settings
        )
        health = IndexManager(self.db, scoped).check_health(name)
        healthy = path_exists and not health_verdict(health)["is_unhealthy"]
        drift = {
            key: health[key]
            for key in (
                "type_name_drift",
                "type_name_drift_total",
                "type_name_drift_has_more",
                "schema_errors",
            )
        }
        # The one place a network answer about index health is shaped: REST
        # and MCP `kb health` reach the report only through here. Files an
        # earlier version left where the walk does not list them are a count,
        # never their paths (maintainer, 2026-11-17, #1552); the local CLI's
        # `pyrite index health` names them.
        drift["unlisted_entry_files"] = len(health["unlisted_entry_files"])
        # Folders the walk could not list (#1546): as the sync and reindex
        # results give them to a network caller, through the one function.
        drift["unreadable_folders"] = network_shape(health)["unreadable_folders"]

        # The report as computed, the root included: ``health_kb`` caches it
        # for every caller and places the root per caller on the way out.
        return {
            "name": name,
            "healthy": healthy,
            "path_exists": path_exists,
            "path": kb.path,
            "file_count": file_count,
            "entry_count": entry_count,
            "last_indexed": kb.last_indexed,
            "source": kb.source or "user",
            **drift,
        }

    def get_kb_config(self, name: str) -> KBConfig | None:
        """Build a KBConfig from a DB row (for DB-only KBs)."""
        # Try config first
        cfg = self.config.get_kb(name)
        if cfg:
            return cfg
        return self.user_kb_config(name)

    def user_kb_config(self, name: str) -> KBConfig | None:
        """The KB `name` as ``pyrite kb add`` registered it: built from its
        ``kb`` row, or None.

        Only a row whose ``source`` is not ``config``. The server seeds a
        ``config`` row for every config.yaml KB (`seed_from_config`), and
        that row carries none of the entry's attributes -- no ``read_only``,
        no ``shortname`` -- so it never stands in for the entry: a config
        that does not define the KB does not find it here either (#952
        review, blocking 1). The resolver (`services/kb_resolver.py`) asks
        this after the config it was given.
        """
        from ..storage.models import KB

        kb = self.db.session.get(KB, name)
        if not kb or (kb.source or "user") == "config":
            return None

        # The same confinement as loading the registry: a row refused there
        # (outside an untrusted config's tree) is not found here either.
        return self.config.kb_config_from_registry_row(
            {
                "name": kb.name,
                "path": kb.path,
                "kb_type": kb.kb_type,
                "description": kb.description,
                "default_role": kb.default_role,
            }
        )
