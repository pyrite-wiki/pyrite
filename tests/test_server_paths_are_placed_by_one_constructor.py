"""Every server location placed into a result is the constructor's, or classified: a ratchet.

The property (ADR-0052 decisions 3 and 5): only the local process
sees a server filesystem path; a network caller's answer names a file by its
KB-relative path. ``kb_files.location_for_caller`` is the one constructor
that decides it, reading ``is_local_process()`` itself.
``tests/test_no_network_caller_receives_a_server_path.py`` and the canary walk
(``tests/test_network_calls_borrow_nothing.py``) are the sink side; this is
the source side.

This test walks every module the server can load (``pyrite/`` and
``extensions/*/src``, less the CLI's own modules and the migrations) and finds
each place a value is put under a location key (``LOCATION_KEYS``: ``path``,
``file_path``, ``local_path``, ``root``, ``paths``), in these shapes:

- a dict literal's entry, ``{"path": v}``;
- subscript assignment, plain or annotated: ``x["path"] = v``,
  ``x["path"]: str = v``;
- a keyword argument of ``dict(...)``, ``x.update(...)`` or a class (a
  pydantic model, a dataclass, an ORM row: a callee whose name starts with a
  capital), e.g. ``KBInfo(path=v)``;
- a positional argument of a class defined in the scanned modules, placed
  under the parameter at its place (its ``__init__``'s, else its annotated
  fields in order: a dataclass, a ``NamedTuple``), e.g. ``Row(name, v)``;
  the classes in ``NOT_ANSWERS`` take a location-named parameter that is no
  result's field, each with the reason;
- a keyword argument of a function defined in the scanned modules that takes
  ``**kwargs`` and merges them into a result (``{**kw}``, ``dict(**kw)``,
  ``Model(**kw)``, ``x.update(**kw)``), when the function names no parameter
  of that name: ``build(path=v)``;
- ``x.setdefault("path", v)``;
- ``kb_files.placed(x, "path", v)``'s value.

A lowercase function that builds a result from its parameters
(``make_row(path=v)`` or ``make_row(v)`` into ``{"path": path}``) is seen
where it places the parameter under the key: that placement is a site of the
builder, judged there like any other variable.

A value passes by itself when it is a call of the constructor -- a name bound
to ``kb_files.location_for_caller`` or ``kb_path_for_caller`` by an import
from ``kb_files`` (or ``kb_files.<name>(...)``), or one of the two
module-local helpers in the one module that defines it (``LOCAL_HELPERS``) --
or that call ``or ""``, or ``None`` (a place held for ``placed``). A function
merely *named* like one of these, anywhere else, is not exempt. Every other
site -- ``(module, function, key)`` -- is in ``CLASSIFIED`` with its count and
the reason it is not a server path reaching a network caller. A new site
fails, and so does a changed count.

**Stated limits** (shapes this census does not see; the sink-side tests are
the net for them):

- a callee defined outside the scanned modules (the standard library, a
  dependency): its positional parameters and ``**`` merges are not read; a
  class's fields are matched by its name (a callee that shares a scanned
  class's name is read with that class's parameters); a ``*args`` call is
  read only up to the star;
- a ``NOT_ANSWERS`` class is exempt only where the call names it by a bare
  name and every binding Python's lookup from the call may reach is
  ``from <listed module> import <listed name>`` (under any alias), or, in
  the defining module, the class itself. The lookup follows Python's: the
  innermost enclosing function, lambda, comprehension or PEP 695 annotation
  scope (type parameters, a ``type`` alias value) that binds the name, then
  the module, following ``global`` and ``nonlocal``. A class body is
  consulted by code directly in it and by an annotation scope directly in
  it (or in annotation scopes only, inside one there), never across a
  function, lambda or comprehension. Where a class is consulted, its
  bindings count and so do the enclosing scopes' (the name may not be in
  the class namespace when looked up), unless a class statement before the
  one holding the call binds the name on every path. That holds for a call
  directly in the body and for an annotation scope directly in it: a
  generic method's return or parameter annotation, or a generic class's
  bases and keywords, keep the class statement's index, so an earlier class-level
  binding decides the lookup. Type-parameter bounds and defaults and a
  ``type`` alias's value always fall through (fail closed). A ``del`` in a class body is
  itself a binding that makes the call a site. So a function-local import
  shadows a module binding and a module-level call sees only module
  bindings. Any other binding reached (an assignment, a parameter, a type
  parameter, ``import x as Name``, a loop or ``except`` target), and a star
  import where the lookup lands, makes the call a site. A function's or the
  module's bindings are taken all together, not line by line: one that binds
  the name both to the listed import and to anything else is a site even
  where the listed binding is the one in effect (fail closed), and a call
  there before the import is exempt as if after it (at run time that call
  raises: no listed name is a builtin). A call through a module attribute
  (``file_operations.Set(...)``) is never exempt. Not decidable from the
  source, and so not seen: a rebinding through ``globals()``, ``setattr`` on
  the module, another module's assignment to this module's attribute, or
  ``builtins``;
- a key that is not a constant string (``{key: v}``, ``row[name] = v``), and
  keys spelled otherwise (``"folder"``, ``"file"``, ``"dir"``);
- a ``**`` merge of a mapping built elsewhere (``{**row}`` where ``row``
  came from a call): the mapping's own keys are judged where it was built,
  if it was built in the scanned modules; ``setattr``; and values
  serialised into a string (JSON, a message);
- a value's provenance: a variable is judged where it is placed under the
  key, not where it was computed (a constructor's result held in a variable
  is classified, never inferred).
"""

from __future__ import annotations

import ast
import sys
from collections import Counter
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
ROOTS = [REPO / "pyrite", *sorted((REPO / "extensions").glob("*/src"))]
#: The local process's own modules (ADR-0052 decision 5): the CLI keeps the
#: operator's reach. Migrations change the schema and answer no one.
EXEMPT = ("pyrite/cli/", "pyrite/admin_cli.py", "pyrite/read_cli.py", "pyrite/storage/alembic/")
EXEMPT_NAMES = ("cli.py",)  # an extension's CLI module

#: The keys a server location is placed under.
LOCATION_KEYS = frozenset({"path", "file_path", "local_path", "root", "paths"})

Site = tuple[str, str, str]  # (module, enclosing function, key)

# Reasons, by kind.
_INDEX_ROW = "an index row or plan for the indexer and the database, not an answer"
_PLACED_BY_SHAPE = (
    "an index result row; a network surface hands it out only through "
    "index_health.network_shape, which places each path (location_for_caller)"
)
_KB_RELATIVE = "already relative to the KB root (built from a KB-relative name)"
_ENTRY_DATA = "entry data: a plugin type's own declared field (never a key filter)"
_NOT_A_FILE = "not a filesystem path (a graph path, a JSON schema, a status path)"
_ENGINE_RELATIVE = "KB-relative by the engine contract (tests/engine: no absolute path crosses)"
_ROW_OF_A_RECORD = (
    "a surface's row built from an engine record: `root` is given only for the local process"
)
_CLI_ONLY = (
    "id_pin_service is reached only from the CLI "
    "(tests/test_kb_reads_are_one_function.py, CLI_ONLY_MODULES)"
)
_CONFIG = "the operator's configuration or the KB registry, not an answer"
_ORM = "a database model's constructor (a row written to the index or the registry), not an answer"
_EMPTY = 'the literal "" (a create answers no location), never a server path'
_ENTRY_ROW = (
    "an entry row from the index; KBService, SearchService and TaskService hand "
    "it out only through _located / entries_for_caller (enforced, not asserted: "
    "tests/test_service_rows_leave_placed.py)"
)

#: (module, function, key) -> (count, reason).
CLASSIFIED: dict[Site, tuple[int, str]] = {
    # -- the engine line and the clause algebra (experimental spike) ----------------
    ("pyrite/engine/native.py", "_entry_scan", "path"): (1, _ENGINE_RELATIVE),
    ("pyrite/engine/native.py", "_index_health", "path"): (1, _ENGINE_RELATIVE),
    ("pyrite/engine/native.py", "over", "path"): (1, _CONFIG),
    ("pyrite/engine/records.py", "to_record", "path"): (1, _ENGINE_RELATIVE),
    ("pyrite/engine/records.py", "to_row", "file_path"): (1, _ROW_OF_A_RECORD),
    ("pyrite/protocols/compile.py", "grouping", "path"): (2, _NOT_A_FILE),
    ("pyrite/protocols/compile.py", "merge_groups", "path"): (1, _NOT_A_FILE),
    ("pyrite/protocols/where.py", "_checked", "path"): (1, _NOT_A_FILE),
    ("pyrite/protocols/where.py", "_clause", "path"): (4, _NOT_A_FILE),
    ("pyrite/protocols/where.py", "parse_agg", "path"): (1, _NOT_A_FILE),
    # -- extensions -----------------------------------------------------------------
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/on_engine.py",
        "_is",
        "path",
    ): (1, _NOT_A_FILE),
    ("pyrite/engine/native.py", "_clauses", "path"): (3, _NOT_A_FILE),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/on_engine.py",
        "_between",
        "path",
    ): (1, _NOT_A_FILE),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/on_engine.py",
        "_one_of",
        "path",
    ): (1, _NOT_A_FILE),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/on_engine.py",
        "entities",
        "path",
    ): (1, _NOT_A_FILE),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/on_engine.py",
        "money_flow.walk",
        "path",
    ): (1, _NOT_A_FILE),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/on_engine.py",
        "ownership_chain",
        "path",
    ): (1, _NOT_A_FILE),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/on_engine.py",
        "timeline",
        "path",
    ): (1, _NOT_A_FILE),
    ("extensions/software-kb/src/pyrite_software_kb/on_engine.py", "<module>", "path"): (
        1,
        _NOT_A_FILE,
    ),
    ("extensions/software-kb/src/pyrite_software_kb/on_engine.py", "_in", "path"): (1, _NOT_A_FILE),
    ("extensions/software-kb/src/pyrite_software_kb/on_engine.py", "_is", "path"): (1, _NOT_A_FILE),
    ("extensions/software-kb/src/pyrite_software_kb/on_engine.py", "_linked", "path"): (
        1,
        _NOT_A_FILE,
    ),
    ("pyrite/engine/fes.py", "__init__", "path"): (1, _CONFIG),
    ("pyrite/engine/fes.py", "_entry_create", "path"): (1, _ENGINE_RELATIVE),
    ("pyrite/engine/fes.py", "_entry_scan", "path"): (2, _ENGINE_RELATIVE),
    ("pyrite/engine/fes.py", "_index_aggregate", "path"): (1, _NOT_A_FILE),
    ("pyrite/engine/fes.py", "_index_health", "path"): (1, _ENGINE_RELATIVE),
    ("pyrite/engine/fes.py", "_record", "path"): (1, _ENGINE_RELATIVE),
    ("pyrite/engine/surface.py", "_filters", "path"): (2, _NOT_A_FILE),
    ("pyrite/engine/surface.py", "get_timeline", "path"): (2, _NOT_A_FILE),
    ("extensions/social/src/pyrite_social/on_engine.py", "post", "path"): (1, _ENGINE_RELATIVE),
    ("extensions/social/src/pyrite_social/on_engine.py", "reputation", "path"): (1, _NOT_A_FILE),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/money_flow.py",
        "trace_money_flow._trace_inbound",
        "path",
    ): (1, _NOT_A_FILE),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/money_flow.py",
        "trace_money_flow._trace_outbound",
        "path",
    ): (1, _NOT_A_FILE),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/ownership.py",
        "trace_ownership_chain",
        "path",
    ): (1, _NOT_A_FILE),
    (
        "extensions/software-kb/src/pyrite_software_kb/entry_types.py",
        "to_frontmatter",
        "path",
    ): (1, _ENTRY_DATA),
    ("extensions/software-kb/src/pyrite_software_kb/plugin.py", "_mcp_component", "path"): (
        1,
        _ENTRY_DATA,
    ),
    ("extensions/software-kb/src/pyrite_software_kb/plugin.py", "get_mcp_tools", "path"): (
        1,
        _NOT_A_FILE,
    ),
    (
        "extensions/software-kb/src/pyrite_software_kb/plugin.py",
        "get_orient_supplement",
        "path",
    ): (1, _ENTRY_DATA),
    # -- configuration and models ---------------------------------------------------
    ("pyrite/config.py", "auto_discover_kbs", "path"): (1, _CONFIG),
    ("pyrite/config.py", "from_dict", "local_path"): (1, _CONFIG),
    ("pyrite/config.py", "from_dict", "path"): (2, _CONFIG),
    ("pyrite/config.py", "kb_config_from_registry_row", "path"): (1, _CONFIG),
    ("pyrite/config.py", "to_dict", "local_path"): (1, _CONFIG),
    ("pyrite/config.py", "to_dict", "path"): (2, _CONFIG),
    ("pyrite/logging.py", "<module>", "root"): (1, "the logging configuration's root logger"),
    ("pyrite/models/base.py", "to_db_dict", "file_path"): (1, _INDEX_ROW),
    # -- server ---------------------------------------------------------------------
    ("pyrite/server/endpoints/daily.py", "_create_daily_note", "file_path"): (1, _EMPTY),
    ("pyrite/server/endpoints/entries.py", "create_entry", "file_path"): (1, _EMPTY),
    ("pyrite/server/endpoints/kbs.py", "_kb_to_info", "path"): (
        1,
        "KBInfo(path=...) from the registry's record, whose root kb_path_for_caller "
        "already placed (absent for a network caller)",
    ),
    ("pyrite/server/endpoints/repos.py", "_repo_dict_to_info", "local_path"): (
        1,
        "relative to the workspace root (_relativize_path, #195), never absolute",
    ),
    ("pyrite/server/endpoints/repos.py", "fork_repo", "path"): (
        1,
        "relative to the workspace root (_relativize_path, #195), never absolute",
    ),
    ("pyrite/server/endpoints/repos.py", "get_repo", "local_path"): (
        1,
        "relative to the workspace root (_relativize_path, #195), never absolute",
    ),
    ("pyrite/server/endpoints/repos.py", "subscribe_to_repo", "path"): (
        1,
        "relative to the workspace root (_relativize_path, #195), never absolute",
    ),
    ("pyrite/server/mcp_server.py", "_kb_list", "path"): (
        2,
        "the registry's record, whose root kb_path_for_caller already placed; "
        "kb_files.placed drops it when absent",
    ),
    ("pyrite/server/tool_schemas.py", "<module>", "path"): (1, _NOT_A_FILE),
    ("pyrite/server/tool_schemas.py", "<module>", "paths"): (1, _NOT_A_FILE),
    # -- services -------------------------------------------------------------------
    ("pyrite/services/git_service.py", "get_file_log", "file_path"): (1, _KB_RELATIVE),
    # skipped[].path of a commit: a name git status reported under the KB's
    # prefix, made KB-relative by _kb_relative_path (the nested-repository
    # folder, the judged file, and a tracked name under a replaced folder),
    # and a caller's own KB-relative name that named no change (absolute
    # names are refused before it).
    ("pyrite/services/git_service.py", "_kb_commit_candidates", "path"): (4, _KB_RELATIVE),
    ("pyrite/services/id_pin_service.py", "_registered_kb", "path"): (1, _CLI_ONLY),
    ("pyrite/services/id_pin_service.py", "apply", "path"): (1, _CLI_ONLY),
    ("pyrite/services/id_pin_service.py", "check", "path"): (1, _CLI_ONLY),
    ("pyrite/services/id_pin_service.py", "plan", "path"): (2, _CLI_ONLY),
    ("pyrite/services/ephemeral_service.py", "_register", "path"): (1, _CONFIG),
    ("pyrite/services/kb_meta_convert.py", "_where", "path"): (1, _KB_RELATIVE),
    ("pyrite/services/kb_meta_convert.py", "_put_back", "path"): (
        2,
        "kb meta inline (#2571): the YAML key path of a value-level edit (Set, AddSubkey)",
    ),
    ("pyrite/services/kb_meta_convert.py", "_unset_with_hint", "path"): (
        1,
        "kb meta move (#2571): the YAML key path of a value-level edit (Unset)",
    ),
    ("pyrite/services/id_pin_service.py", "scan", "path"): (9, _CLI_ONLY),
    ("pyrite/services/id_pin_service.py", "scan", "root"): (1, _CLI_ONLY),
    ("pyrite/services/index_confirm.py", "_confirm_row", "path"): (
        1,
        "a confirm row's claim.rel (KB-relative); network_shape shapes the block",
    ),
    ("pyrite/services/index_confirm.py", "_confirm_row", "paths"): (
        1,
        "a duplicate's claim.rel list (KB-relative); network_shape withholds it",
    ),
    ("pyrite/services/index_health.py", "_placed_row", "path"): (
        1,
        "location_for_caller's result against the innermost root that holds the "
        "path, held in a variable across the loop over roots",
    ),
    ("pyrite/services/kb_registry_service.py", "_health_kb", "path"): (
        2,
        "the raw report the health cache keeps for every caller; health_kb hands "
        "it out only through _health_for_caller (kb_path_for_caller); and a "
        "KBConfig built to count its files",
    ),
    ("pyrite/services/kb_registry_service.py", "add_kb", "path"): (1, _CONFIG),
    ("pyrite/services/kb_registry_service.py", "user_kb_config", "path"): (1, _CONFIG),
    ("pyrite/services/kb_service.py", "_parse_change_entry", "file_path"): (1, _KB_RELATIVE),
    ("pyrite/services/kb_service.py", "_update", "file_path"): (1, _INDEX_ROW),
    ("pyrite/services/qa_fix_service.py", "_fix_double_spelling", "paths"): (
        1,
        "field paths inside the frontmatter (Unset operations), not files",
    ),
    ("pyrite/services/qa_service.py", "_check_double_spellings", "path"): (
        1,
        "str(shown), where every caller computes shown with _shown",
    ),
    ("pyrite/services/qa_service.py", "validate_kb", "path"): (
        1,
        "relative_to the KB root (a malformed-frontmatter row)",
    ),
    ("pyrite/services/repo_service.py", "_clone_and_register", "path"): (
        1,
        "a workspace path; REST relativizes it (_relativize_path, #195)",
    ),
    ("pyrite/services/repo_service.py", "discover_kbs", "path"): (1, _CONFIG),
    ("pyrite/services/schema_service.py", "migrate_entries", "path"): (
        1,
        "a schema migration's error row: reached from the CLI only (pyrite schema migrate)",
    ),
    ("pyrite/services/task_service.py", "finish_task", "path"): (1, _NOT_A_FILE),
    # -- storage --------------------------------------------------------------------
    ("pyrite/storage/backends/base_backend.py", "_entry_to_dict", "file_path"): (1, _ENTRY_ROW),
    ("pyrite/storage/backends/base_backend.py", "_schema", "path"): (1, _CONFIG),
    ("pyrite/storage/backends/base_backend.py", "_upsert_entry_main", "file_path"): (1, _ORM),
    ("pyrite/storage/backends/base_backend.py", "get_entries_for_indexing", "file_path"): (
        1,
        _INDEX_ROW,
    ),
    ("pyrite/storage/document_manager.py", "delete_entry_leaving", "path"): (1, _KB_RELATIVE),
    ("pyrite/storage/index.py", "_entry_to_dict", "file_path"): (1, _INDEX_ROW),
    ("pyrite/storage/index.py", "_entry_to_dict", "path"): (
        1,
        "a markdown link's target, as written in the entry",
    ),
    ("pyrite/storage/index.py", "_folder_rows", "path"): (
        1,
        "an unreadable folder; network_shape counts these, never names them (#1546)",
    ),
    ("pyrite/storage/index.py", "_load_indexed_state", "file_path"): (1, _INDEX_ROW),
    ("pyrite/storage/index.py", "_write_claim", "path"): (1, _KB_RELATIVE),
    ("pyrite/storage/index.py", "check_health", "path"): (
        7,
        "an index health row: REST and MCP health give counts only (#1552, "
        "kb_registry_service._health_kb); the full report is the CLI's",
    ),
    ("pyrite/storage/index.py", "confirm_rows.row_for_id", "path"): (2, _KB_RELATIVE),
    ("pyrite/storage/index.py", "confirm_rows.row_for_id", "paths"): (1, _KB_RELATIVE),
    ("pyrite/storage/index.py", "confirm_rows.unusable", "path"): (1, _KB_RELATIVE),
    ("pyrite/storage/index.py", "plan_reconcile.keep", "path"): (1, _PLACED_BY_SHAPE),
    ("pyrite/storage/index.py", "plan_reconcile", "path"): (9, _PLACED_BY_SHAPE),
    ("pyrite/storage/index.py", "plan_reconcile", "paths"): (1, _KB_RELATIVE),
    ("pyrite/storage/index.py", "read_fields", "file_path"): (1, _ENTRY_ROW),
    ("pyrite/storage/index.py", "reconcile_kb", "path"): (2, _PLACED_BY_SHAPE),
    ("pyrite/storage/index.py", "unmodellable_files", "path"): (
        1,
        "QA places it (_check_unmodellable_frontmatter, location_for_caller); "
        "index health counts it",
    ),
    ("pyrite/storage/kb_ops.py", "get_kbs_for_repo", "path"): (
        1,
        "a registry row read by RepoService, which answers KB names",
    ),
    ("pyrite/storage/kb_ops.py", "insert_new_kb", "path"): (1, _ORM),
    ("pyrite/storage/kb_ops.py", "merge_registered_kbs", "path"): (1, _CONFIG),
    ("pyrite/storage/kb_ops.py", "register_kb", "path"): (1, _ORM),
    ("pyrite/storage/repository.py", "_load_error", "path"): (
        1,
        "EntryLoadError.path, the server's own (its message and rel_path are "
        "KB-relative; no refusal field reads path)",
    ),
    ("pyrite/storage/repository.py", "_rename_result", "path"): (2, _KB_RELATIVE),
    ("pyrite/storage/repository.py", "rename", "file_path"): (1, _KB_RELATIVE),
    ("pyrite/storage/repository.py", "unlisted_entry_rows", "path"): (1, _KB_RELATIVE),
    ("pyrite/storage/user_ops.py", "_repo_to_dict", "local_path"): (
        1,
        "a repository row; REST relativizes local_path (_relativize_path, #195)",
    ),
    ("pyrite/storage/user_ops.py", "register_repo", "local_path"): (1, _ORM),
    ("pyrite/storage/user_ops.py", "insert_new_repo", "local_path"): (1, _ORM),
    ("pyrite/storage/user_ops.py", "upsert_entry_version", "file_path"): (1, _ORM),
    ("pyrite/utils/kb_files.py", "entry_for_caller", "file_path"): (
        1,
        "the constructor's own result (location_for_caller)",
    ),
}

#: Pinned: a site is added by classifying it with a reason, never silently.
CLASSIFIED_SIZE = 117

_FRONTMATTER_OP = (
    "a frontmatter edit operation (storage/file_operations.py): its path is a "
    "field path inside the frontmatter, not a file"
)
_EXPECT_WRITE_FAULT = (
    "an expect= write's exception (utils/atomic_write.py); every surface shows "
    "its own public text with no path (kb_service._storage_error, "
    "repository._fault_reason, the rename's ConflictError) and the log keeps it"
)
_FILE_OPS = "pyrite/storage/file_operations.py"
_ATOMIC = "pyrite/utils/atomic_write.py"
#: Classes whose positional parameter named like a location is not a result's
#: field: (the module that defines it, class) -> why. A positional argument
#: to one of these, where every binding the call's name may resolve to is
#: an import of that listed class (``scopes_in``, ``visible_origins``), is no
#: site; one to any other class defined in the scanned modules is placed
#: under its parameter's name.
NOT_ANSWERS: dict[tuple[str, str], str] = {
    ("pyrite/utils/kb_files.py", "KBFiles"): (
        "the file accessor confined to the KB root it is given: it opens and "
        "writes, and is never serialised into an answer"
    ),
    (_FILE_OPS, "Set"): _FRONTMATTER_OP,
    (_FILE_OPS, "Unset"): _FRONTMATTER_OP,
    (_FILE_OPS, "Append"): _FRONTMATTER_OP,
    (_FILE_OPS, "Remove"): _FRONTMATTER_OP,
    (_FILE_OPS, "AddSubkey"): _FRONTMATTER_OP,
    (_ATOMIC, "FileChanged"): _EXPECT_WRITE_FAULT,
    (_ATOMIC, "HardLinked"): _EXPECT_WRITE_FAULT,
}


def _resolved(module: str, source: str | None, level: int) -> str:
    """The repository path of the module ``from <source> import`` names,
    imported from ``module`` (``level`` dots)."""
    parts = module.removesuffix(".py").split("/")[:-1] if level else []
    if level > 1:
        parts = parts[: len(parts) - (level - 1)]
    parts += (source or "").split(".") if source else []
    path = "/".join(parts)
    return f"{path}/__init__.py" if (REPO / path).is_dir() else f"{path}.py"


#: The origin of a binding: (the module, the name it is imported or defined
#: under there). ``from m import A as B`` binds ``B`` to ``(m, "A")``; a class
#: binds its name to ``(its module, its name)``.
Origin = tuple[str, str]
#: The origin of any other binding (an assignment, a parameter, a ``def``,
#: ``import x``, a loop, ``with`` or ``except`` target, a type parameter...):
#: never listed.
OTHER_BINDING: Origin = ("<bound otherwise>", "")


@dataclass(eq=False)
class Scope:
    """One Python scope (the module, a function or lambda, a PEP 695
    annotation scope, a class body, a comprehension) and the origins of every
    binding made in it. An annotation scope directly in a class body sees
    that class's names (``visible_origins``); a function scope does not.

    ``bound``: name -> the origin of each binding of that name anywhere in the
    scope (Python's rule: a name bound anywhere in a function is local to all
    of it). ``star``: a ``from ... import *`` here, which may bind any name.
    For a class body, whose names are looked up at run time and fall through
    to the enclosing scopes when unbound: ``sure`` holds, per name, the index
    of the first statement directly in the body that binds it on every path
    (a ``del`` or ``except ... as`` that may unbind it is itself a binding
    here of ``OTHER_BINDING``, so the call is a site either way)."""

    kind: str  # "module", "function", "annotation", "class", "comprehension"
    parent: Scope | None
    bound: dict[str, set[Origin]] = field(default_factory=dict)
    globals_: set[str] = field(default_factory=set)
    nonlocals: set[str] = field(default_factory=set)
    star: bool = False
    sure: dict[str, int] = field(default_factory=dict)


#: Where a call is evaluated: its scope, and for a call in a class body the
#: index of the body's class statement that holds it. Return annotations,
#: parameter annotations and generic class bases keep that index; function
#: bodies, lambdas, comprehensions, type-parameter bounds and alias values
#: are walked with -1 (no statement is before them).
Place = tuple[Scope, int]


def _surely_binds(stmt: ast.stmt) -> set[str]:
    """The names a statement directly in a class body binds on every path
    through it (an import, a ``def`` or class, a plain assignment to a name).
    Any other statement may leave a name unbound: none."""
    if isinstance(stmt, ast.ImportFrom):
        return {a.asname or a.name for a in stmt.names if a.name != "*"}
    if isinstance(stmt, ast.Import):
        return {a.asname or a.name.split(".")[0] for a in stmt.names}
    if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return {stmt.name}
    if isinstance(stmt, ast.Assign):
        return {t.id for t in stmt.targets if isinstance(t, ast.Name)}
    if isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
        return {stmt.target.id} if isinstance(stmt.target, ast.Name) else set()
    return set()


def scopes_in(tree: ast.Module, module: str) -> tuple[Scope, dict[ast.Call, Place]]:
    """The module's scope tree, and where each call is evaluated.

    A function's decorators and defaults, a class's decorators and a
    comprehension's first iterable are evaluated in the enclosing scope, as
    Python does; PEP 695 type parameters get a scope of their own around the
    function, class or alias that declares them (annotations and bases are
    evaluated in it), and a ``type`` alias's value one inside that; both are
    annotation scopes; ``global`` and ``nonlocal`` move a binding to the scope
    they name; a walrus in a comprehension binds in the comprehension's
    enclosing scope."""
    top = Scope("module", None)
    calls: dict[ast.Call, Place] = {}
    pending_nonlocal: list[tuple[Scope, str, Origin]] = []

    def bind(scope: Scope, name: str, origin: Origin) -> None:
        if name in scope.globals_:
            scope = top
        elif name in scope.nonlocals:
            pending_nonlocal.append((scope, name, origin))
            return
        scope.bound.setdefault(name, set()).add(origin)

    class Walker(ast.NodeVisitor):
        def __init__(self) -> None:
            self.scope = top
            self.statement = -1  # the class-body statement being walked

        def inside(self, scope: Scope, nodes) -> None:
            outer, self.scope = self.scope, scope
            outer_statement, self.statement = self.statement, -1
            for node in nodes:
                if node is not None:
                    self.visit(node)
            self.scope, self.statement = outer, outer_statement

        def visit_ImportFrom(self, node):
            origin = _resolved(module, node.module, node.level)
            for alias in node.names:
                if alias.name == "*":
                    self.scope.star = True
                else:
                    bind(self.scope, alias.asname or alias.name, (origin, alias.name))

        def visit_Import(self, node):
            for alias in node.names:
                bind(self.scope, alias.asname or alias.name.split(".")[0], OTHER_BINDING)

        def visit_Global(self, node):
            self.scope.globals_.update(node.names)

        def visit_Nonlocal(self, node):
            self.scope.nonlocals.update(node.names)

        def visit_Name(self, node):
            if isinstance(node.ctx, ast.Store | ast.Del):
                bind(self.scope, node.id, OTHER_BINDING)

        def visit_NamedExpr(self, node):
            self.visit(node.value)
            scope = self.scope
            while scope.kind == "comprehension":
                scope = scope.parent
            bind(scope, node.target.id, OTHER_BINDING)

        def visit_ExceptHandler(self, node):
            if node.name:
                bind(self.scope, node.name, OTHER_BINDING)
            self.generic_visit(node)

        def visit_MatchAs(self, node):
            if node.name:
                bind(self.scope, node.name, OTHER_BINDING)
            self.generic_visit(node)

        def visit_MatchStar(self, node):
            if node.name:
                bind(self.scope, node.name, OTHER_BINDING)

        def visit_MatchMapping(self, node):
            if node.rest:
                bind(self.scope, node.rest, OTHER_BINDING)
            self.generic_visit(node)

        def visit_Call(self, node):
            calls[node] = (self.scope, self.statement)
            self.generic_visit(node)

        def _type_scope(self, node) -> Scope:
            """The PEP 695 scope of ``node``'s type parameters (each bound
            there, their bounds and defaults evaluated there), or the current
            scope when it declares none."""
            params = getattr(node, "type_params", None) or []
            if not params:
                return self.scope
            scope = Scope("annotation", self.scope)
            for param in params:
                bind(scope, param.name, OTHER_BINDING)
            extras = [getattr(p, f, None) for p in params for f in ("bound", "default_value")]
            self.inside(scope, extras)
            return scope

        def _arguments_outside(self, args: ast.arguments) -> None:
            for default in (*args.defaults, *args.kw_defaults):
                if default is not None:
                    self.visit(default)

        def visit_FunctionDef(self, node):
            for outside in node.decorator_list:
                self.visit(outside)
            self._arguments_outside(node.args)
            bind(self.scope, node.name, OTHER_BINDING)
            outer, self.scope = self.scope, self._type_scope(node)
            if node.returns is not None:
                self.visit(node.returns)
            self._function_body(node.args, node.body)
            self.scope = outer

        visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor naming

        def visit_Lambda(self, node):
            self._arguments_outside(node.args)
            self._function_body(node.args, [node.body])

        def _function_body(self, args: ast.arguments, body) -> None:
            scope = Scope("function", self.scope)
            a = args
            for param in (*a.posonlyargs, *a.args, a.vararg, *a.kwonlyargs, a.kwarg):
                if param is not None:
                    if param.annotation is not None:
                        self.visit(param.annotation)
                    bind(scope, param.arg, OTHER_BINDING)
            self.inside(scope, body)

        def visit_ClassDef(self, node):
            for outside in node.decorator_list:
                self.visit(outside)
            bind(self.scope, node.name, (module, node.name))
            outer, self.scope = self.scope, self._type_scope(node)
            for outside in (*node.bases, *node.keywords):
                self.visit(outside)
            scope = Scope("class", self.scope)
            outer_statement = self.statement
            self.scope = scope
            for at, stmt in enumerate(node.body):
                self.statement = at
                self.visit(stmt)
                for name in _surely_binds(stmt):
                    scope.sure.setdefault(name, at)
            self.scope, self.statement = outer, outer_statement

        def visit_TypeAlias(self, node):
            bind(self.scope, node.name.id, OTHER_BINDING)
            outer, self.scope = self.scope, self._type_scope(node)
            self.inside(Scope("annotation", self.scope), [node.value])
            self.scope = outer

        def _comprehension(self, node, results) -> None:
            first, *rest = node.generators
            self.visit(first.iter)
            scope = Scope("comprehension", self.scope)
            parts = [first.target, *first.ifs]
            for gen in rest:
                parts += [gen.iter, gen.target, *gen.ifs]
            self.inside(scope, [*parts, *results])

        def visit_ListComp(self, node):
            self._comprehension(node, [node.elt])

        visit_SetComp = visit_GeneratorExp = visit_ListComp  # noqa: N815

        def visit_DictComp(self, node):
            self._comprehension(node, [node.key, node.value])

    Walker().visit(tree)
    for scope, name, origin in pending_nonlocal:
        # Python's rule: the nearest enclosing function scope that binds the
        # name itself; class bodies, comprehensions and functions that do not
        # bind it are passed over. None (a SyntaxError): the module, so it
        # counts against the call rather than vanishing.
        target = scope.parent
        while target is not None and not (
            target.kind == "function" and name in target.bound and name not in target.nonlocals
        ):
            target = target.parent
        (target or top).bound.setdefault(name, set()).add(origin)
    return top, calls


def visible_origins(name: str, place: Place) -> set[Origin]:
    """The origins of every binding ``name`` may resolve to from ``place``,
    by Python's lookup: the innermost enclosing scope that binds it, then the
    module, following ``global`` and ``nonlocal``.

    A class body is consulted only by code directly in it, or by an
    annotation scope (PEP 695 type parameters, a ``type`` alias value) in it,
    reached from the call through annotation scopes alone: a function,
    lambda or comprehension on the way passes the class over. A class that
    binds the name gives its own origins and also the enclosing scopes',
    since the name may be unbound in its namespace when looked up: for a
    call directly in the body, and for an annotation scope directly in it
    (a generic method's return or parameter annotation, a generic class's
    bases, which keep the class statement's index), unless a class statement
    before the one holding the call binds it on every path; for type-parameter
    bounds and defaults and a ``type`` alias's value, always (their index is
    -1, and some of them run lazily, after the class body).
    A star import where the lookup lands adds ``OTHER_BINDING``; an unbound
    name has no origin."""
    scope, at = place
    found: set[Origin] = set()
    current: Scope | None = scope
    sees_class = True  # only annotation scopes between the call and here
    while current is not None:
        if current.kind == "class" and current is not scope and not sees_class:
            current = current.parent
            continue
        if name in current.globals_:
            while current.parent is not None:
                current = current.parent
        # A scope that declares the name ``nonlocal`` binds nothing under it
        # (``bind`` hands the binding on), so the lookup passes it by.
        if name in current.bound or current.star:
            found |= current.bound.get(name, set())
            if current.star:
                found.add(OTHER_BINDING)
            # A class may not hold the name when it is looked up: fall through
            # unless a class statement before the one holding the call binds it
            # on every path. ``at`` is that statement's index (return and
            # parameter annotations and generic bases keep it); it is -1 only
            # for what ``inside`` walks (bounds, alias values, bodies), where
            # none is before it.
            if not (current.kind == "class" and current.sure.get(name, at) >= at):
                return found
        sees_class = sees_class and current.kind == "annotation"
        current = current.parent
    return found


def _not_an_answer(call: ast.Call, calls: dict[ast.Call, Place]) -> bool:
    """A call of a bare name every binding of which, wherever Python's lookup
    from the call may land, imports or defines a class ``NOT_ANSWERS`` lists,
    by the name it is listed under. A call through an attribute is never
    exempt."""
    if not isinstance(call.func, ast.Name):
        return False
    origins = visible_origins(call.func.id, calls[call])
    return bool(origins) and all(origin in NOT_ANSWERS for origin in origins)


#: The constructor's own module and the names it exports that place a location.
KB_FILES = "pyrite/utils/kb_files.py"
KB_FILES_CONSTRUCTORS = frozenset({"location_for_caller", "kb_path_for_caller"})
#: Module-local helpers that only call the constructor, exempt in their own
#: module alone, and only where that module defines them: (module, call).
#: ``_shown``: qa_service's module function (relative_to, else
#: location_for_caller). ``self._entry_location``: the MCP server's method
#: (location_for_caller for a written entry).
LOCAL_HELPERS = {
    "pyrite/services/qa_service.py": ("name", "_shown"),
    "pyrite/server/mcp_server.py": ("self", "_entry_location"),
}


def constructors_in(tree: ast.Module, module: str) -> tuple[frozenset[str], frozenset[str]]:
    """The callables in ``module`` that are the constructor itself: names
    bound to ``kb_files.location_for_caller`` / ``kb_path_for_caller`` (by
    ``from ... kb_files import``, aliases followed, or defined in kb_files
    itself), and names bound to the ``kb_files`` module (``kb_files.x(...)``).
    A function merely *named* like one is not exempt."""
    names: set[str] = set()
    modules: set[str] = set()
    if module == KB_FILES:
        names |= KB_FILES_CONSTRUCTORS
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = node.module or ""
            for alias in node.names:
                bound = alias.asname or alias.name
                if source.endswith("kb_files") and alias.name in KB_FILES_CONSTRUCTORS:
                    names.add(bound)
                elif source.endswith("utils") and alias.name == "kb_files":
                    modules.add(bound)
    helper = LOCAL_HELPERS.get(module)
    if helper and helper[0] == "name":
        if any(isinstance(n, ast.FunctionDef) and n.name == helper[1] for n in tree.body):
            names.add(helper[1])
    return frozenset(names), frozenset(modules)


def _is_constructor_call(value: ast.AST, module: str, names, modules) -> bool:
    if not isinstance(value, ast.Call):
        return False
    func = value.func
    if isinstance(func, ast.Name):
        return func.id in names
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        if func.value.id in modules and func.attr in KB_FILES_CONSTRUCTORS:
            return True
        helper = LOCAL_HELPERS.get(module)
        return helper == ("self", func.attr) and func.value.id == "self"
    return False


def constructed(value: ast.AST, module: str = "", names=frozenset(), modules=frozenset()) -> bool:
    """A value the constructor made (a call of it, or that call ``or ""``), or
    a place held for ``placed`` (``None``)."""
    if isinstance(value, ast.Constant) and value.value is None:
        return True
    if isinstance(value, ast.BoolOp) and isinstance(value.op, ast.Or):
        first, *rest = value.values
        return constructed(first, module, names, modules) and all(
            isinstance(v, ast.Constant) and v.value == "" for v in rest
        )
    return _is_constructor_call(value, module, names, modules)


def _call_name(node: ast.Call) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "") or ""


def _builds_a_value(node: ast.Call) -> bool:
    """A call whose keyword arguments become a result's keys: ``dict(...)``,
    ``x.update(...)``, or a class (a pydantic model, a dataclass), by the
    convention that a class name starts with a capital."""
    name = _call_name(node)
    return name in ("dict", "update") or name[:1].isupper()


@dataclass
class Shapes:
    """What a call site needs to know about the callee it names.

    ``fields``: class name -> each positional parameter order a class of that
    name takes (its ``__init__``'s parameters after ``self``, else its
    annotated fields in order: a dataclass or a ``NamedTuple``).
    ``builders``: function name -> the parameters it names, for a function
    that takes ``**kwargs`` and merges them into a result (``{**kw}``,
    ``dict(**kw)``, ``Model(**kw)``, ``x.update(**kw)``): a keyword it does
    not name lands in that result under the keyword's name."""

    fields: dict[str, set[tuple[str, ...]]] = field(default_factory=dict)
    builders: dict[str, set[frozenset[str]]] = field(default_factory=dict)

    def merge(self, other: Shapes) -> Shapes:
        out = Shapes()
        for mine, theirs, into in (
            (self.fields, other.fields, out.fields),
            (self.builders, other.builders, out.builders),
        ):
            for name in mine.keys() | theirs.keys():
                into[name] = mine.get(name, set()) | theirs.get(name, set())
        return out


def _params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    a = fn.args
    return [p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)]


def _merges_kwargs(fn: ast.FunctionDef | ast.AsyncFunctionDef, kwarg: str) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Dict) and any(
            key is None and isinstance(value, ast.Name) and value.id == kwarg
            for key, value in zip(node.keys, node.values, strict=True)
        ):
            return True
        if (
            isinstance(node, ast.Call)
            and _builds_a_value(node)
            and any(
                kw.arg is None and isinstance(kw.value, ast.Name) and kw.value.id == kwarg
                for kw in node.keywords
            )
        ):
            return True
    return False


def shapes_in(tree: ast.Module) -> Shapes:
    """The classes and ``**`` builders ``tree`` defines (``Shapes``)."""
    found = Shapes()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            init = next(
                (
                    n
                    for n in node.body
                    if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
                    and n.name == "__init__"
                ),
                None,
            )
            if init is not None:
                a = init.args
                order = tuple(p.arg for p in (*a.posonlyargs, *a.args))[1:]
            else:
                order = tuple(
                    n.target.id
                    for n in node.body
                    if isinstance(n, ast.AnnAssign)
                    and isinstance(n.target, ast.Name)
                    and "ClassVar" not in ast.unparse(n.annotation)
                )
            found.fields.setdefault(node.name, set()).add(order)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.args.kwarg:
            if _merges_kwargs(node, node.args.kwarg.arg):
                found.builders.setdefault(node.name, set()).add(frozenset(_params(node)))
    return found


def sites_in(source: str, module: str, known: Shapes | None = None) -> Counter:
    """(module, function, key) -> how many unconstructed locations it places.

    The shapes: a dict literal's entry; ``x[key] = v`` and ``x[key]: T = v``;
    a keyword argument of ``dict(...)``, ``.update(...)`` or a class;
    a class's positional argument whose parameter is a location key; a
    keyword argument a ``**`` builder merges into its result;
    ``x.setdefault(key, v)``; and ``placed(x, key, v)``'s value.

    ``known``: the classes and builders of every scanned module (``census``);
    this source's own are always added."""
    tree = ast.parse(source)
    names, modules = constructors_in(tree, module)
    shapes = shapes_in(tree) if known is None else known.merge(shapes_in(tree))
    _top, call_scopes = scopes_in(tree, module)
    found: Counter = Counter()
    stack: list[str] = []

    def record(key: str, value: ast.AST | None) -> None:
        if value is None or not constructed(value, module, names, modules):
            found[(module, ".".join(stack) or "<module>", key)] += 1

    def subscript_key(target: ast.AST) -> str | None:
        if (
            isinstance(target, ast.Subscript)
            and isinstance(target.slice, ast.Constant)
            and target.slice.value in LOCATION_KEYS
        ):
            return target.slice.value
        return None

    class Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor naming

        def visit_Dict(self, node):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and key.value in LOCATION_KEYS:
                    record(key.value, value)
            self.generic_visit(node)

        def visit_Assign(self, node):
            for target in node.targets:
                key = subscript_key(target)
                if key:
                    record(key, node.value)
            self.generic_visit(node)

        def visit_AnnAssign(self, node):
            key = subscript_key(node.target)
            if key and node.value is not None:
                record(key, node.value)
            self.generic_visit(node)

        def visit_Call(self, node):
            name = _call_name(node)
            if _builds_a_value(node):
                for kw in node.keywords:
                    if kw.arg in LOCATION_KEYS:
                        record(kw.arg, kw.value)
            elif name in shapes.builders:
                # A keyword a ``**`` builder does not name lands in its result.
                for kw in node.keywords:
                    if kw.arg in LOCATION_KEYS and any(
                        kw.arg not in named for named in shapes.builders[name]
                    ):
                        record(kw.arg, kw.value)
            if (
                name[:1].isupper()
                and name in shapes.fields
                and not _not_an_answer(node, call_scopes)
            ):
                # A positional argument lands in the parameter at its place.
                for at, arg in enumerate(node.args):
                    if isinstance(arg, ast.Starred):
                        break
                    keys = {
                        order[at]
                        for order in shapes.fields[name]
                        if at < len(order) and order[at] in LOCATION_KEYS
                    }
                    for key in sorted(keys)[:1]:
                        record(key, arg)
            args = node.args
            if (
                name in ("setdefault", "placed")
                and len(args) >= (2 if name == "setdefault" else 3)
                and isinstance(args[int(name == "placed")], ast.Constant)
                and args[int(name == "placed")].value in LOCATION_KEYS
            ):
                key_at = int(name == "placed")
                record(args[key_at].value, args[key_at + 1])
            self.generic_visit(node)

    Visitor().visit(tree)
    return found


def _modules() -> list[tuple[str, Path]]:
    out = []
    for root in ROOTS:
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if rel.startswith(EXEMPT) or path.name in EXEMPT_NAMES:
                continue
            out.append((rel, path))
    return out


def census() -> Counter:
    sources = [(rel, path.read_text(encoding="utf-8")) for rel, path in _modules()]
    known = Shapes()
    for _rel, source in sources:
        known = known.merge(shapes_in(ast.parse(source)))
    found: Counter = Counter()
    for rel, source in sources:
        found.update(sites_in(source, rel, known))
    return found


def test_every_placed_location_is_the_constructors_or_classified() -> None:
    found = census()
    unclassified = sorted(site for site in found if site not in CLASSIFIED)
    changed = sorted(
        f"{site}: {found[site]} now, {CLASSIFIED[site][0]} classified"
        for site in found
        if site in CLASSIFIED and found[site] != CLASSIFIED[site][0]
    )
    assert not unclassified and not changed, (
        "a server location placed into a result outside kb_files.location_for_caller:\n"
        + "\n".join(f"  {s}" for s in unclassified)
        + ("\ncounts changed:\n" + "\n".join(f"  {c}" for c in changed) if changed else "")
        + "\nbuild it with location_for_caller, or classify it here with the reason"
    )


def test_every_classified_site_still_exists() -> None:
    found = census()
    gone = sorted(site for site in CLASSIFIED if site not in found)
    assert not gone, f"classified sites that no longer exist (delete them): {gone}"


def test_every_class_that_is_not_an_answer_still_takes_a_location_positionally() -> None:
    """Each ``NOT_ANSWERS`` class is defined where it says, with a positional
    parameter named like a location: an entry that no longer is one is
    stale."""
    stale = []
    for module, name in NOT_ANSWERS:
        orders = shapes_in(ast.parse((REPO / module).read_text(encoding="utf-8"))).fields
        if not any(key in LOCATION_KEYS for order in orders.get(name, ()) for key in order):
            stale.append(f"{name} ({module})")
    assert not stale, f"NOT_ANSWERS entries that no longer apply (delete them): {stale}"


@pytest.mark.control(reason="the census's own bookkeeping: pinned size and reasons")
def test_the_classification_is_pinned_and_reasoned() -> None:
    assert len(CLASSIFIED) == CLASSIFIED_SIZE
    assert all(reason.strip() for _count, reason in CLASSIFIED.values())


_IMPORTS = "from pyrite.utils.kb_files import kb_path_for_caller, location_for_caller, placed\n"

#: Sources the census must flag (a module and function no list names), one
#: per shape it reads.
PLANTED = {
    "dict literal": 'def answer(kb):\n    return {"name": kb.name, "path": str(kb.path)}\n',
    "dict literal, entry": 'def answer(entry):\n    return {"file_path": entry.file_path}\n',
    "subscript": 'def answer(row, kb):\n    row["file_path"] = str(kb.path / row["rel"])\n    return row\n',
    "local_path": 'def answer(repo):\n    return {"local_path": repo.local_path}\n',
    "constructor or a path": _IMPORTS
    + 'def answer(kb, p):\n    return {"path": location_for_caller(kb.path, p) or str(p)}\n',
    "model keyword": "def answer(kb):\n    return KBInfo(name=kb.name, path=str(kb.path))\n",
    "dict() keyword": "def answer(kb):\n    return dict(name=kb.name, path=str(kb.path))\n",
    "placed value": _IMPORTS
    + 'def answer(row, kb):\n    return placed(row, "path", str(kb.path))\n',
    "update keyword": "def answer(row, kb):\n    row.update(path=str(kb.path))\n    return row\n",
    "update literal": 'def answer(row, kb):\n    row.update({"file_path": str(kb.path)})\n    return row\n',
    "setdefault": 'def answer(row, kb):\n    row.setdefault("path", str(kb.path))\n    return row\n',
    "annotated subscript": 'def answer(row, kb):\n    row["path"]: str = str(kb.path)\n    return row\n',
    "root key": 'def answer(kb):\n    return {"root": str(kb.path)}\n',
    "paths key": 'def answer(kb):\n    return {"paths": [str(kb.path)]}\n',
    "a lookalike name": (
        "def location_for_caller(root, path):\n    return str(path)\n\n"
        'def answer(kb, p):\n    return {"path": location_for_caller(kb.path, p)}\n'
    ),
    "a lookalike helper": (
        "def _shown(root, path):\n    return str(path)\n\n"
        'def answer(kb, p):\n    return {"path": _shown(kb.path, p)}\n'
    ),
    # The four ways a value reaches a location key without naming it at the
    # call: a constructor's position, a lowercase builder's keyword or
    # position, and a ``**`` merge of a builder's keywords.
    "positional, dataclass": (
        "@dataclass\nclass Row:\n    name: str\n    path: str\n\n"
        "def answer(kb):\n    return Row(kb.name, str(kb.path))\n"
    ),
    "positional, NamedTuple": (
        "class Row(NamedTuple):\n    name: str\n    file_path: str\n\n"
        "def answer(entry):\n    return Row(entry.id, entry.file_path)\n"
    ),
    "positional, __init__": (
        "class Row:\n    def __init__(self, name, root):\n        self.name = name\n\n"
        "def answer(kb):\n    return Row(kb.name, str(kb.path))\n"
    ),
    "positional, a listed name from elsewhere": (
        "class Set:\n    def __init__(self, path, value):\n        self.path = path\n\n"
        "def answer(kb):\n    return Set(str(kb.path), 1)\n"
    ),
    "lowercase builder, keyword": (
        'def make_row(name, path):\n    return {"name": name, "path": path}\n\n'
        "def answer(kb):\n    return make_row(name=kb.name, path=str(kb.path))\n"
    ),
    "lowercase builder, positional": (
        'def make_row(name, path):\n    return {"name": name, "path": path}\n\n'
        "def answer(kb):\n    return make_row(kb.name, str(kb.path))\n"
    ),
    "** merge into a literal": (
        "def build(**fields):\n    return {**fields}\n\n"
        "def answer(kb):\n    return build(path=str(kb.path))\n"
    ),
    "** merge into dict()": (
        "def build(name, **extra):\n    return dict(name=name, **extra)\n\n"
        "def answer(kb):\n    return build(kb.name, local_path=str(kb.path))\n"
    ),
    "** merge into a model": (
        "def build(**fields):\n    return KBInfo(**fields)\n\n"
        "def answer(kb):\n    return build(root=str(kb.path))\n"
    ),
    "** merge by update": (
        "def build(row, **extra):\n    row.update(**extra)\n    return row\n\n"
        "def answer(row, kb):\n    return build(row, file_path=str(kb.path))\n"
    ),
}


@pytest.mark.control(reason="the census's detector on planted source, not the change")
@pytest.mark.parametrize("source", list(PLANTED.values()), ids=list(PLANTED))
def test_a_planted_location_fails_the_census(source) -> None:
    found = sites_in(source, "pyrite/services/planted.py")
    assert found, source
    assert all(site not in CLASSIFIED for site in found)


@pytest.mark.control(reason="the constructor's own calls pass, before and after")
def test_the_constructors_calls_pass() -> None:
    source = _IMPORTS + (
        "from pyrite.utils import kb_files\n"
        "def answer(kb, p, row):\n"
        '    a = {"path": location_for_caller(kb.path, p)}\n'
        '    b = {"path": kb_path_for_caller(kb.path), "file_path": None}\n'
        '    c = {"path": location_for_caller(kb.path, p) or ""}\n'
        '    d = placed(row, "path", kb_path_for_caller(kb.path))\n'
        "    e = KBInfo(path=kb_files.kb_path_for_caller(kb.path))\n"
        "    return a, b, c, d, e\n"
    )
    assert not sites_in(source, "pyrite/services/planted.py")


@pytest.mark.control(reason="the module-local helpers pass only in their own module")
def test_a_helper_is_exempt_only_where_it_is_defined() -> None:
    qa = (REPO / "pyrite/services/qa_service.py").read_text(encoding="utf-8")
    assert "\ndef _shown(" in qa
    call = 'def answer(kb, p):\n    return {"path": _shown(kb.path, p)}\n'
    assert not sites_in("def _shown(r, p):\n    pass\n" + call, "pyrite/services/qa_service.py")
    assert sites_in(call, "pyrite/services/qa_service.py"), "no _shown defined there"
    method = 'def answer(self, p):\n    return {"path": self._entry_location("kb", p)}\n'
    assert not sites_in(method, "pyrite/server/mcp_server.py")
    assert sites_in(method, "pyrite/services/planted.py")


_PLANTED_AT = "pyrite/services/planted.py"
_LISTED = "from pyrite.storage.file_operations import Set\n"
_UNLISTED = "from collections.abc import Set\n"
_CLASS_REBINDS = _LISTED + "class Edits:\n    Set = make()\n"
_EDIT = "def edit(op):\n    " + _LISTED + "    return Set('title', op)\n\n"


@cache
def _known() -> Shapes:
    """The classes and builders of every scanned module, as ``census`` reads
    them: a planted ``Set(...)`` is matched by name to file_operations.Set."""
    known = Shapes()
    for _rel, path in _modules():
        known = known.merge(shapes_in(ast.parse(path.read_text(encoding="utf-8"))))
    return known


def _functions(source: str, module: str = _PLANTED_AT) -> set[str]:
    return {function for _m, function, _k in sites_in(source, module, _known())}


def _needs_pep695(source: str) -> bool:
    """Planted source that uses PEP 695 syntax (type parameters, a ``type``
    statement), which Python 3.11 cannot parse. Decided with the 3.11 grammar
    on every interpreter, so the split is the same on 3.11, 3.12 and later."""
    try:
        ast.parse(source, feature_version=(3, 11))
    except SyntaxError:
        return True
    return False


_PEP695_SKIP = pytest.mark.skipif(
    sys.version_info < (3, 12), reason="PEP 695 planted source: Python 3.11 cannot parse it"
)


def _cases(sources: list[str], ids: list[str], *rest: list) -> list:
    """``pytest.param`` per planted case; a PEP 695 case is skipped below
    3.12 only, and runs unchanged on 3.12 and later."""
    out = []
    for at, source in enumerate(sources):
        values = (source, *(column[at] for column in rest))
        marks = [_PEP695_SKIP] if _needs_pep695(source) else []
        out.append(pytest.param(*values, id=ids[at], marks=marks))
    return out


#: Calls of a NOT_ANSWERS name where the binding the call itself sees is not
#: the listed module, though some other scope of the same module binds it
#: there: source -> the functions the census must report.
SCOPE_REPORTED = {
    "a module call sees the module's unlisted binding, not a function's import": (
        _UNLISTED + _EDIT + "ROW = Set(str(KB.path), 1)\n",
        {"<module>"},
    ),
    "a function without its own import sees the module's unlisted binding": (
        _UNLISTED + _EDIT + "def answer(kb):\n    return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a sibling function's import does not reach": (
        _EDIT + "def answer(kb):\n    return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a local rebinding shadows the module's listed import": (
        _LISTED + "def answer(kb):\n    Set = make()\n    return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "an import alias shadows the module's listed import": (
        _LISTED + "def answer(kb):\n    import other as Set\n    return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a parameter shadows the module's listed import": (
        _LISTED + "def answer(kb, Set):\n    return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "an exception name shadows the module's listed import": (
        _LISTED
        + "def answer(kb):\n    try:\n        pass\n    except Exception as Set:\n"
        + "        return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a class body's import does not reach its methods": (
        "class Edits:\n    "
        + _LISTED
        + "    def answer(self, kb):\n        return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a global rebinding in another function joins the module's binding": (
        _LISTED
        + "def reset():\n    global Set\n    "
        + _UNLISTED
        + "\ndef answer(kb):\n    return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a nonlocal rebinding joins the enclosing function's binding": (
        "def outer(kb):\n    "
        + _LISTED
        + "    def swap():\n        nonlocal Set\n        Set = make()\n"
        + "    swap()\n    return Set(str(kb.path), 1)\n",
        {"outer"},
    ),
    "a global declaration skips the enclosing function's import": (
        _UNLISTED
        + "def outer():\n    "
        + _LISTED
        + "    def answer(kb):\n        global Set\n        return Set(str(kb.path), 1)\n"
        + "    return answer\n",
        {"outer.answer"},
    ),
    "a comprehension's own target shadows the function's import": (
        "def edit(kb, makers):\n    "
        + _LISTED
        + "    return [Set(str(kb.path), 1) for Set in makers]\n",
        {"edit"},
    ),
    "a nonlocal rebinding skips a middle function that never names it": (
        "def outer(kb):\n    "
        + _LISTED
        + "    def middle():\n"
        + "        def swap():\n            nonlocal Set\n            Set = make()\n"
        + "        swap()\n"
        + "    middle()\n    return Set(str(kb.path), 1)\n",
        {"outer"},
    ),
    "an unlisted name imported from the listed module under a listed alias": (
        "from pyrite.storage.file_operations import FrontmatterSpan as Set\n"
        "def answer(kb):\n    return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a class body call before the class's own import falls through": (
        _UNLISTED + "class Edits:\n    ROW = Set(str(KB.path), 1)\n    " + _LISTED,
        {"<module>"},
    ),
    "a class body call after a del of its own import falls through": (
        _UNLISTED
        + "class Edits:\n    "
        + _LISTED
        + "    del Set\n    ROW = Set(str(KB.path), 1)\n",
        {"<module>"},
    ),
    "a class body call after a conditional import may fall through": (
        _UNLISTED
        + "class Edits:\n    if FLAG:\n        "
        + _LISTED
        + "    ROW = Set(str(KB.path), 1)\n",
        {"<module>"},
    ),
    "a function's type parameter shadows the module's listed import": (
        _LISTED + "def answer[Set](kb):\n    return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a class's type parameter reaches its methods": (
        _LISTED
        + "class Box[Set]:\n    def answer(self, kb):\n        return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a type alias's type parameter shadows the module's listed import": (
        _LISTED + "type Rows[Set] = list[Set(str(KB.path), 1)]\n",
        {"<module>"},
    ),
    # An annotation scope directly in a class body (PEP 695) sees the class's
    # names. A return or parameter annotation and a generic class's base keep
    # the class statement's index, so the lookup stops at the class when an
    # earlier class statement binds the name on every path; a type-parameter
    # bound always falls through. Here the class binds the name to something
    # unlisted, the module to the listed import: a site either way.
    "a generic method's return annotation sees the class's binding": (
        _CLASS_REBINDS + "    def answer[T](self) -> Set(str(KB.path), 1): ...\n",
        {"answer"},
    ),
    "a generic method's parameter annotation sees the class's binding": (
        _CLASS_REBINDS + "    def answer[T](self, kb: Set(str(KB.path), 1)): ...\n",
        {"answer"},
    ),
    "a type parameter's bound sees the class's binding": (
        _CLASS_REBINDS + "    def answer[T: Set(str(KB.path), 1)](self): ...\n",
        {"answer"},
    ),
    "a generic nested class's base sees the class's binding": (
        _CLASS_REBINDS + "    class Inner[T](Set(str(KB.path), 1)): ...\n",
        {"<module>"},
    ),
    "a type alias value sees the class's binding": (
        _CLASS_REBINDS + "    type Rows = list[Set(str(KB.path), 1)]\n",
        {"<module>"},
    ),
    "a generic type alias value sees the class's binding": (
        _CLASS_REBINDS + "    type Rows[T] = list[Set(str(KB.path), 1)]\n",
        {"<module>"},
    ),
    "a star import may rebind the name": (
        _LISTED + "from collections.abc import *\n"
        "def answer(kb):\n    return Set(str(kb.path), 1)\n",
        {"answer"},
    ),
    "a call through a module attribute": (
        "import collections.abc as file_operations\n"
        + _LISTED
        + "def answer(kb):\n    return file_operations.Set(str(kb.path), 1)\n",
        {"answer"},
    ),
}


def _skip_if_newer_syntax(source: str) -> None:
    """Skip a planted source that uses syntax this Python can't parse (PEP 695
    type parameters and ``type`` aliases need 3.12). Such code can't exist in
    the scanned tree on an older interpreter, so the guard loses nothing; the
    3.12+ CI legs run every case."""
    if sys.version_info >= (3, 12):
        return
    try:
        ast.parse(source)
    except SyntaxError:
        pytest.skip("planted source needs Python 3.12 syntax (PEP 695)")


@pytest.mark.parametrize(
    ("source", "expected"),
    _cases(
        [source for source, _ in SCOPE_REPORTED.values()],
        list(SCOPE_REPORTED),
        [expected for _, expected in SCOPE_REPORTED.values()],
    ),
)
def test_a_listed_name_bound_elsewhere_in_the_call_scope_is_reported(source, expected) -> None:
    _skip_if_newer_syntax(source)
    assert _functions(source) == expected, source


#: Calls of a NOT_ANSWERS name whose own scope binds it to the listed module.
SCOPE_EXEMPT = {
    "a function's import shadows the module's unlisted binding": (
        _UNLISTED + "def edit(kb):\n    " + _LISTED + "    return Set(str(kb.path), 1)\n"
    ),
    "a comprehension in the importing function": (
        _UNLISTED
        + "def edit(meta):\n    "
        + _LISTED
        + "    return [Set(k, v) for k, v in meta.items()]\n"
    ),
    "a nested function sees the enclosing function's import": (
        _UNLISTED
        + "def outer():\n    "
        + _LISTED
        + "    def inner(kb):\n        return Set(str(kb.path), 1)\n    return inner\n"
    ),
    "a comprehension's own target does not leak into the function": (
        "def edit(kb, makers):\n    "
        + _LISTED
        + "    names = [str(Set) for Set in makers]\n"
        + "    return names, Set(str(kb.path), 1)\n"
    ),
    "a lambda in the importing function": (
        "def edit():\n    " + _LISTED + "    return lambda kb: Set(str(kb.path), 1)\n"
    ),
    "a function call sees the module's listed import": (
        _LISTED + "def answer(kb):\n    return Set(str(kb.path), 1)\n"
    ),
    "a global declaration reads the module's listed import": (
        _LISTED + "def answer(kb):\n    global Set\n    return Set(str(kb.path), 1)\n"
    ),
    "a class body's call sees its own import": (
        "class Edits:\n    " + _LISTED + "    ROW = Set(str(KB.path), 1)\n"
    ),
    "a class body's call after its own import does not fall through": (
        _UNLISTED + "class Edits:\n    " + _LISTED + "    ROW = Set(str(KB.path), 1)\n"
    ),
    "a listed name imported under another listed name": (
        "from pyrite.storage.file_operations import Unset as Set\n"
        "def answer(kb):\n    return Set(str(kb.path), 1)\n"
    ),
    "a generic function whose type parameters do not name it": (
        _LISTED + "def answer[T](kb: T):\n    return Set(str(kb.path), 1)\n"
    ),
    "an annotation scope in a class that does not bind it sees the module": (
        _LISTED + "class Edits:\n    def answer[T](self) -> Set(str(KB.path), 1): ...\n"
    ),
    "a generic method's body skips the class's binding": (
        _CLASS_REBINDS + "    def answer[T](self, kb):\n        return Set(str(kb.path), 1)\n"
    ),
    "a generic method's return annotation sees the class's earlier listed import": (
        _UNLISTED
        + "class Edits:\n    "
        + _LISTED
        + "    def answer[T](self) -> Set(str(KB.path), 1): ...\n"
    ),
    "a generic class whose type parameters do not name it": (
        _LISTED + "class Box[T]:\n    def answer(self, kb):\n        return Set(str(kb.path), 1)\n"
    ),
}


@pytest.mark.control(reason="calls bound to the listed module stay exempt, before and after")
@pytest.mark.parametrize("source", _cases(list(SCOPE_EXEMPT.values()), list(SCOPE_EXEMPT)))
def test_a_listed_name_bound_to_its_module_in_the_call_scope_is_exempt(source) -> None:
    _skip_if_newer_syntax(source)
    assert _functions(source) == set(), source


_ANNOTATION_SCOPE_SOURCE = (
    "class Edits:\n    " + _LISTED + "    def answer[T](self) -> Set(str(KB.path), 1): ...\n"
)


@_PEP695_SKIP
def test_an_annotation_scope_sees_its_class_listed_import() -> None:
    """An annotation scope directly in a class body resolves the name in the
    class's namespace first: a class that binds the listed import exempts
    the call (round 1's model, which skipped the class, reported it)."""
    source = _ANNOTATION_SCOPE_SOURCE
    _skip_if_newer_syntax(source)
    assert _functions(source) == set(), source


#: How many planted cases use PEP 695 syntax (skipped below 3.12 only).
PEP695_CASES = 15


@pytest.mark.control(reason="the 3.11 skip covers only PEP 695 cases, and all of them parse")
def test_only_pep695_cases_are_skipped_below_312() -> None:
    """The 3.11 skip is decided by the 3.11 grammar alone: the PEP 695 set is
    pinned, and on 3.12 and later every planted source parses (a typo cannot
    hide behind the skip)."""
    sources = [
        *(source for source, _ in SCOPE_REPORTED.values()),
        *SCOPE_EXEMPT.values(),
        _ANNOTATION_SCOPE_SOURCE,
    ]
    assert sum(map(_needs_pep695, sources)) == PEP695_CASES
    if sys.version_info >= (3, 12):
        for source in sources:
            ast.parse(source)


_REPOSITORY = "pyrite/storage/repository.py"


@pytest.mark.control(reason="repository.py's correct Set calls stay exempt, before and after")
def test_repository_set_calls_stay_exempt() -> None:
    """repository.py binds ``Set`` at module level to collections.abc.Set and,
    inside the functions that call it, to file_operations.Set: the census
    sees only its classified sites there."""
    source = (REPO / _REPOSITORY).read_text(encoding="utf-8")
    tree = ast.parse(source)

    def imports_set(node: ast.AST, source_module: str, level: int) -> bool:
        return (
            isinstance(node, ast.ImportFrom)
            and (node.module, node.level) == (source_module, level)
            and any(a.name == "Set" and a.asname is None for a in node.names)
        )

    assert any(imports_set(n, "collections.abc", 0) for n in tree.body)
    assert any(
        imports_set(n, "file_operations", 1)
        for fn in ast.walk(tree)
        if isinstance(fn, ast.FunctionDef)
        for n in fn.body
    )
    classified = {function for module, function, _k in CLASSIFIED if module == _REPOSITORY}
    assert _functions(source, _REPOSITORY) == classified


def test_a_module_level_set_call_in_repository_is_reported() -> None:
    """The same file with a module-level ``Set(...)`` (its module binding is
    collections.abc.Set) gains a census site."""
    source = (REPO / _REPOSITORY).read_text(encoding="utf-8")
    planted = source + "\n\nROW = Set(str(KB_ROOT), 1)\n"
    assert _functions(planted, _REPOSITORY) - _functions(source, _REPOSITORY) == {"<module>"}


#: This theme's own sites, reverted in memory: (module, now, before).
MUTATIONS = [
    (
        "pyrite/services/kb_service.py",
        'kbs.append(placed(info, "path", kb_path_for_caller(kb.path)))',
        'kbs.append(placed(info, "path", str(kb.path)))',
    ),
    (
        "pyrite/services/ephemeral_service.py",
        'result.append(placed(row, "path", kb_path_for_caller(kb.path)))',
        'result.append(placed(row, "path", str(kb.path)))',
    ),
    (
        "pyrite/services/qa_service.py",
        '"path": location_for_caller(kb_config.path, row["path"]) or "",',
        '"path": row["path"],',
    ),
    (
        "pyrite/server/mcp_server.py",
        'placed(result, "file_path", self._entry_location(kb_name, entry.file_path))',
        'placed(result, "file_path", str(entry.file_path))',
    ),
    (
        "pyrite/services/kb_registry_service.py",
        'return placed(info, "path", kb_path_for_caller(kb.path))',
        'return placed(info, "path", str(kb.path))',
    ),
]


@pytest.mark.parametrize(("module", "now", "before"), MUTATIONS)
def test_a_reverted_site_fails_the_census(module, now, before) -> None:
    source = (REPO / module).read_text(encoding="utf-8")
    assert now in source, f"{module} no longer holds {now!r}: update the mutation"
    reverted = sites_in(source.replace(now, before, 1), module)
    current = sites_in(source, module)
    assert reverted - current, f"reverting {module} went unseen"
