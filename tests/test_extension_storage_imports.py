"""Pin every extension import of `pyrite.storage` and direct repository/index construction (#2042).

ADR-0040 says an extension depends on the plugin contract, not on Pyrite's
storage internals. ``tests/test_extension_boundary.py`` (ratchet 1 of #1042)
pins call sites of ``PyriteDB``, ``load_config``, ``require_kb``, ``Set``,
``Unset`` and ``_raw_conn`` attribute accesses. This sibling ratchet pins
what that test does not cover:

- every ``pyrite.storage`` import statement under ``extensions/*/src`` (module
  level, ``if TYPE_CHECKING:``, function/method bodies, ``from pyrite.storage
  import ...``, ``import pyrite.storage...``, and aliased imports), keyed by
  ``(file, function, module, name)``; and
- every ``KBRepository(...)`` and ``IndexManager(...)`` construction under
  ``extensions/*/src``, keyed by ``(file, function, "<construct>", class_name)``.

#384 tracks removing these reaches behind PluginContext services; this test
measures only so the list can shrink but never grow silently.

The test fails in both directions: a site not in ``ALLOWLIST`` (a new storage
import or construction, including in a new extension) fails naming the site and
ADR-0040, and a listed site that is gone or changed count fails until its
``ALLOWLIST`` entry is updated or removed in the same change.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC_FILES = "extensions/*/src/**/*.py"

_CONSTRUCT_TARGET = "<construct>"
_MODULE_IMPORT_NAME = "<module>"
_CONSTRUCTED_CLASSES = frozenset({"KBRepository", "IndexManager"})

SiteKey = tuple[str, str, str]  # (function, module_or_target, name)
AllowlistKey = tuple[str, str, str, str]  # (file, function, module_or_target, name)


def _is_storage_module(module: str | None) -> bool:
    return bool(module) and (module == "pyrite.storage" or module.startswith("pyrite.storage."))


def _scan_source(source: str) -> Counter[SiteKey]:
    """Count `pyrite.storage` imports and repository/index constructions in one module."""
    tree = ast.parse(source)
    # Local name -> the dotted name it was imported from, so an aliased
    # import (`KBRepository as Repo`, then `Repo(...)`) counts as a construction.
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module or ''}.{alias.name}".strip(".")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name

    sites: Counter[SiteKey] = Counter()

    def visit(node: ast.AST, stack: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            scope = stack
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                scope = stack + [child.name]
            elif isinstance(child, ast.Lambda):
                scope = stack + ["<lambda>"]
            scope_name = ".".join(scope) if scope else "<module>"

            if isinstance(child, ast.ImportFrom) and child.level == 0:
                if _is_storage_module(child.module):
                    assert child.module is not None
                    for alias in child.names:
                        sites[(scope_name, child.module, alias.name)] += 1
                elif child.module == "pyrite":
                    for alias in child.names:
                        if alias.name == "storage":
                            sites[(scope_name, "pyrite", "storage")] += 1
            elif isinstance(child, ast.Import):
                for alias in child.names:
                    if _is_storage_module(alias.name):
                        sites[(scope_name, alias.name, _MODULE_IMPORT_NAME)] += 1
            elif isinstance(child, ast.Call):
                func = child.func
                if isinstance(func, ast.Name):
                    name = aliases.get(func.id, func.id).rsplit(".", 1)[-1]
                elif isinstance(func, ast.Attribute):
                    name = func.attr
                else:
                    name = ""
                if name in _CONSTRUCTED_CLASSES:
                    sites[(scope_name, _CONSTRUCT_TARGET, name)] += 1

            visit(child, scope)

    visit(tree, [])
    return sites


def _scan_repo(repo: Path = REPO) -> dict[AllowlistKey, int]:
    found: dict[AllowlistKey, int] = {}
    for path in sorted(repo.glob(SRC_FILES)):
        rel = path.relative_to(repo).as_posix()
        for (function, target, name), count in _scan_source(path.read_text()).items():
            found[(rel, function, target, name)] = count
    return found


def _describe_site(key: AllowlistKey) -> str:
    file_path, function, target, name = key
    if target == _CONSTRUCT_TARGET:
        return f"{file_path} :: {function} constructs {name}()"
    if name == _MODULE_IMPORT_NAME:
        return f"{file_path} :: {function} imports {target}"
    return f"{file_path} :: {function} imports {name} from {target}"


def _check_sites(
    actual: dict[AllowlistKey, int],
    allowlist: dict[AllowlistKey, tuple[int, str]],
) -> list[str]:
    expected = {key: count for key, (count, _reason) in allowlist.items()}
    problems: list[str] = []
    for key in sorted(set(actual) - set(expected)):
        problems.append(
            f"new site not in the pinned allowlist: {_describe_site(key)} x{actual[key]}. "
            "Depend on the plugin contract instead of pyrite.storage internals (ADR-0040), "
            "or add it to ALLOWLIST in tests/test_extension_storage_imports.py with a reason "
            "and a Ratchet-raise trailer."
        )
    for key in sorted(set(expected) - set(actual)):
        problems.append(
            f"pinned site is gone: {_describe_site(key)} is no longer present. "
            "Remove its ALLOWLIST entry in this change; the ratchet only shrinks."
        )
    for key in sorted(set(actual) & set(expected)):
        if actual[key] != expected[key]:
            problems.append(
                f"site count changed: {_describe_site(key)} x{actual[key]}, "
                f"pinned x{expected[key]}. Update the ALLOWLIST count in this change "
                "so the shrink (or growth) is recorded (ADR-0040)."
            )
    return problems


# (file, function, module_or_target, name) -> (count, reason).
# Measured on dev at e90523cd: 60 imported names across 55 `from pyrite.storage.*`
# statements (PyriteDB 47, KBRepository 6, FileChanged 1, move_entry_text 1,
# publish_entry_text 1, FrontmatterSpan 1, Set 1, Unset 1, apply 1) plus
# 6 `KBRepository(` constructions and 0 `IndexManager(` constructions.
ALLOWLIST: dict[AllowlistKey, tuple[int, str]] = {
    (
        "extensions/encyclopedia/src/pyrite_encyclopedia/cli.py",
        "wiki_quality",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/encyclopedia/src/pyrite_encyclopedia/cli.py",
        "wiki_review",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/encyclopedia/src/pyrite_encyclopedia/cli.py",
        "wiki_stats",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/encyclopedia/src/pyrite_encyclopedia/cli.py",
        "wiki_stubs",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/encyclopedia/src/pyrite_encyclopedia/plugin.py",
        "EncyclopediaPlugin._get_db",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "context fallback constructs PyriteDB; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "<module>",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "type hint only; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "_get_plugin_with_db",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI helper opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "bulk_edges",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "dedup",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "export_pack",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "ftm_export",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "ftm_import",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "investigation_status",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "money_flow",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "ownership_chain",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "promote_claim",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "qa_report",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "search_all",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "start_investigation",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/plugin.py",
        "JournalismInvestigationPlugin._get_db",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "context fallback constructs PyriteDB; #384"),
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/promote.py",
        "<module>",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "module-level type annotation on promote_claim_to_edge; #384"),
    (
        "extensions/social/src/pyrite_social/cli.py",
        "social_newest",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/social/src/pyrite_social/cli.py",
        "social_reputation",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/social/src/pyrite_social/cli.py",
        "social_top",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/social/src/pyrite_social/cli.py",
        "social_vote",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/social/src/pyrite_social/plugin.py",
        "SocialPlugin._get_db",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "context fallback constructs PyriteDB; #384"),
    (
        "extensions/social/src/pyrite_social/plugin.py",
        "SocialPlugin._mcp_post",
        "<construct>",
        "KBRepository",
    ): (1, "resolves the new post's file path; #384"),
    (
        "extensions/social/src/pyrite_social/plugin.py",
        "SocialPlugin._mcp_post",
        "pyrite.storage.repository",
        "KBRepository",
    ): (1, "resolves the new post's file path; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/adr_listing.py",
        "adr_numbers_in_files",
        "<construct>",
        "KBRepository",
    ): (1, "lists KB files to scan ADR numbers on disk; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/adr_listing.py",
        "adr_numbers_in_files",
        "pyrite.storage.repository",
        "KBRepository",
    ): (1, "lists KB files to scan ADR numbers on disk; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "<module>",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "type hint only; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_adrs",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_board_cmd",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_claim",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_components",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_conventions",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "<construct>",
        "KBRepository",
    ): (1, "loads entry from bytes to verify migration; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "pyrite.storage.entry_writer",
        "FileChanged",
    ): (1, "handles concurrent modification during standard migration; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "pyrite.storage.entry_writer",
        "move_entry_text",
    ): (1, "moves migrated standard entry file; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "pyrite.storage.entry_writer",
        "publish_entry_text",
    ): (1, "publishes migrated standard entry file; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "pyrite.storage.file_operations",
        "FrontmatterSpan",
    ): (1, "edits standard entry frontmatter span; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "pyrite.storage.file_operations",
        "Set",
    ): (1, "sets standard entry frontmatter field; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "pyrite.storage.file_operations",
        "Unset",
    ): (1, "unsets legacy standard frontmatter field; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "pyrite.storage.file_operations",
        "apply",
    ): (1, "applies frontmatter edits during standard migration; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "pyrite.storage.repository",
        "KBRepository",
    ): (1, "loads entry from bytes to verify migration; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_milestones",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_new_adr",
        "<construct>",
        "KBRepository",
    ): (1, "resolves the new ADR's file path; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_new_adr",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_new_adr",
        "pyrite.storage.repository",
        "KBRepository",
    ): (1, "resolves the new ADR's file path; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_review_queue",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_standards",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_submit",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_transition",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_validations",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/plugin.py",
        "SoftwareKBPlugin._get_db",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "context fallback constructs PyriteDB; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/plugin.py",
        "_saved_filename",
        "<construct>",
        "KBRepository",
    ): (1, "resolves saved entry relative filename; #384"),
    (
        "extensions/software-kb/src/pyrite_software_kb/plugin.py",
        "_saved_filename",
        "pyrite.storage.repository",
        "KBRepository",
    ): (1, "resolves saved entry relative filename; #384"),
    (
        "extensions/zettelkasten/src/pyrite_zettelkasten/cli.py",
        "<module>",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "type hint only; #384"),
    (
        "extensions/zettelkasten/src/pyrite_zettelkasten/cli.py",
        "zettel_inbox",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/zettelkasten/src/pyrite_zettelkasten/cli.py",
        "zettel_maturity",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/zettelkasten/src/pyrite_zettelkasten/cli.py",
        "zettel_new",
        "<construct>",
        "KBRepository",
    ): (1, "resolves the new zettel's file path; #384"),
    (
        "extensions/zettelkasten/src/pyrite_zettelkasten/cli.py",
        "zettel_new",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/zettelkasten/src/pyrite_zettelkasten/cli.py",
        "zettel_new",
        "pyrite.storage.repository",
        "KBRepository",
    ): (1, "resolves the new zettel's file path; #384"),
    (
        "extensions/zettelkasten/src/pyrite_zettelkasten/cli.py",
        "zettel_orphans",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "CLI command opens PyriteDB directly; #384"),
    (
        "extensions/zettelkasten/src/pyrite_zettelkasten/plugin.py",
        "ZettelkastenPlugin._get_db",
        "pyrite.storage.database",
        "PyriteDB",
    ): (1, "context fallback constructs PyriteDB; #384"),
}


def test_extension_storage_imports_only_shrink():
    problems = _check_sites(_scan_repo(), ALLOWLIST)
    assert not problems, "\n".join(problems)


def test_allowlist_entries_carry_non_empty_reasons():
    blank = [key for key, (_count, reason) in ALLOWLIST.items() if not reason.strip()]
    assert blank == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # Plain module-level from-submodule import.
        (
            "from pyrite.storage.database import PyriteDB\n",
            {("<module>", "pyrite.storage.database", "PyriteDB"): 1},
        ),
        # Import inside a function or method body.
        (
            "class P:\n    def m(self):\n        from pyrite.storage.database import PyriteDB\n",
            {("P.m", "pyrite.storage.database", "PyriteDB"): 1},
        ),
        # Import under `if TYPE_CHECKING:`.
        (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from pyrite.storage.database import PyriteDB\n",
            {("<module>", "pyrite.storage.database", "PyriteDB"): 1},
        ),
        # One statement importing multiple names.
        (
            "def f():\n    from pyrite.storage.file_operations import Set, Unset\n",
            {
                ("f", "pyrite.storage.file_operations", "Set"): 1,
                ("f", "pyrite.storage.file_operations", "Unset"): 1,
            },
        ),
        # Planted shape: `from pyrite.storage import X`.
        (
            "def f():\n    from pyrite.storage import database\n",
            {("f", "pyrite.storage", "database"): 1},
        ),
        # Planted shape: `from pyrite import storage`.
        (
            "from pyrite import storage\n",
            {("<module>", "pyrite", "storage"): 1},
        ),
        # Planted shape: `import pyrite.storage.x`.
        (
            "def f():\n    import pyrite.storage.index\n",
            {("f", "pyrite.storage.index", "<module>"): 1},
        ),
        # Planted shape: `import pyrite.storage` (root package).
        (
            "import pyrite.storage\n",
            {("<module>", "pyrite.storage", "<module>"): 1},
        ),
        # Planted shape: aliased `from ... import ... as Alias` records original name.
        (
            "def f():\n    from pyrite.storage.database import PyriteDB as DB\n",
            {("f", "pyrite.storage.database", "PyriteDB"): 1},
        ),
        # Planted shape: aliased `import pyrite.storage.x as Alias`.
        (
            "def f():\n    import pyrite.storage.repository as repo_mod\n",
            {("f", "pyrite.storage.repository", "<module>"): 1},
        ),
        # Direct KBRepository construction (plus its import).
        (
            "def f(cfg):\n"
            "    from pyrite.storage.repository import KBRepository\n"
            "    return KBRepository(cfg)\n",
            {
                ("f", "pyrite.storage.repository", "KBRepository"): 1,
                ("f", "<construct>", "KBRepository"): 1,
            },
        ),
        # Aliased KBRepository import and construction.
        (
            "def f(cfg):\n"
            "    from pyrite.storage.repository import KBRepository as Repo\n"
            "    return Repo(cfg)\n",
            {
                ("f", "pyrite.storage.repository", "KBRepository"): 1,
                ("f", "<construct>", "KBRepository"): 1,
            },
        ),
        # Qualified IndexManager construction via `import pyrite.storage.index`.
        (
            "def f(cfg):\n"
            "    import pyrite.storage.index as idx\n"
            "    return idx.IndexManager(cfg)\n",
            {
                ("f", "pyrite.storage.index", "<module>"): 1,
                ("f", "<construct>", "IndexManager"): 1,
            },
        ),
        # Nested function and lambda scoping.
        (
            "def outer():\n    return lambda cfg: IndexManager(cfg)\n",
            {("outer.<lambda>", "<construct>", "IndexManager"): 1},
        ),
        # Non-storage imports and look-alike package prefixes are ignored.
        (
            "from pyrite.services.kb_service import KBService\n"
            "from pyrite.storage_extra.foo import Bar\n"
            "from .storage import local_helper\n",
            {},
        ),
    ],
    ids=[
        "module-level-from",
        "method-body-from",
        "type-checking-from",
        "multi-name-from",
        "from-storage-package",
        "from-pyrite-import-storage",
        "import-storage-submodule",
        "import-storage-package",
        "aliased-from-import",
        "aliased-import-submodule",
        "kbrepository-construct",
        "aliased-kbrepository-construct",
        "qualified-indexmanager-construct",
        "lambda-indexmanager-construct",
        "non-storage-ignored",
    ],
)
def test_scan_source_shapes(source, expected):
    assert dict(_scan_source(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected_snippet"),
    [
        (
            "def f():\n    from pyrite.storage.index import IndexManager\n",
            "imports IndexManager from pyrite.storage.index",
        ),
        (
            "def f():\n    from pyrite.storage import database\n",
            "imports database from pyrite.storage",
        ),
        (
            "def f():\n    import pyrite.storage.index\n",
            "imports pyrite.storage.index",
        ),
        (
            "def f():\n    from pyrite.storage.database import PyriteDB as DB\n",
            "imports PyriteDB from pyrite.storage.database",
        ),
        (
            "def f(cfg):\n    return IndexManager(cfg)\n",
            "constructs IndexManager()",
        ),
    ],
    ids=[
        "from-submodule",
        "from-package",
        "import-stmt",
        "aliased-import",
        "indexmanager-construct",
    ],
)
def test_unlisted_site_fails_naming_site_and_adr_0040(source, expected_snippet):
    rel = "extensions/example/src/pyrite_example/mod.py"
    actual = {
        (rel, fn, target, name): count for (fn, target, name), count in _scan_source(source).items()
    }
    problems = _check_sites(actual, {})
    assert len(problems) == 1
    assert rel in problems[0]
    assert " :: f " in problems[0]
    assert expected_snippet in problems[0]
    assert "ADR-0040" in problems[0]


def test_removed_and_changed_count_sites_fail_both_ways():
    key = (
        "extensions/example/src/pyrite_example/mod.py",
        "f",
        "pyrite.storage.index",
        "IndexManager",
    )
    allowlist = {key: (2, "example; #384")}

    removed = _check_sites({}, allowlist)
    assert len(removed) == 1
    assert "pinned site is gone" in removed[0]
    assert key[0] in removed[0]

    shrunk = _check_sites({key: 1}, allowlist)
    assert len(shrunk) == 1
    assert "site count changed" in shrunk[0]
    assert "x1, pinned x2" in shrunk[0]
