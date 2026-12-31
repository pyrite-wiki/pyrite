"""Every write of an entry file's bytes goes through one function: a ratchet (#955).

ADR-0042 decision 12 and ``kb/design.md`` principle 8: a write to an entry
file is an operation applied by ``file_operations.apply`` and published by
``pyrite/storage/entry_writer.py`` (over ``utils/atomic_write.py``). This
test walks every call in ``pyrite/`` and the extensions that can put bytes
into a file (``write_text``, ``write_bytes``, ``os.replace``, ``os.rename``,
``.save(``, ``atomic_write_text``) and sorts each into one of three lists:

- ``THE_WRITE_FUNCTION``: the one path.
- ``ENTRY_FILE_WRITERS_NOT_YET_CONVERTED``: the writers that still emit or
  write a whole entry file, each with the B6 phase that converts it. Its size
  is pinned and only shrinks: a converted writer that is still listed fails
  ``test_the_list_holds_only_what_is_still_owed``, so the room it leaves
  cannot be reused.
- ``NOT_AN_ENTRY_FILE``: writers of something else (an export, a scaffold,
  a config file, a cache), each with the reason.

A call in none of them fails: a new writer of an entry file goes through
``entry_writer``, and anything else is classified here, by hand.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
ROOTS = [REPO / "pyrite", *sorted((REPO / "extensions").glob("*/src"))]

_ATTRIBUTES = {"write_text", "write_bytes", "replace", "rename", "save"}
_NAMES = {"atomic_write_text"}

#: (module path relative to the repo, enclosing function) -> why
THE_WRITE_FUNCTION: dict[tuple[str, str], str] = {
    (
        "pyrite/utils/atomic_write.py",
        "atomic_write_text",
    ): "the crash-safe replace, compare and lock",
    ("pyrite/storage/entry_writer.py", "publish_entry_text"): "the one publish of an update",
    (
        "pyrite/storage/entry_writer.py",
        "create_entry_text",
    ): "the one publish of a create or a templated move",
    (
        "pyrite/utils/kb_files.py",
        "Folder.rename",
    ): "the publish of a replace, through the folder opened beneath the KB root",
    (
        "pyrite/utils/kb_files.py",
        "Folder.link_exclusive",
    ): "the exclusive publish of a create or a move (os.link, else O_EXCL, then rename)",
}

#: Callers of ``KBRepository.save``, whose bytes go through the write function
#: (``create_entry_text`` for a create; ``publish_entry_text`` against the
#: bytes read for the model's whole-file overwrite that test fixtures and
#: ``repo.save(entry)`` callers keep, #955 P4).
DELEGATES_TO_THE_WRITE_FUNCTION: dict[tuple[str, str], str] = {
    (
        "pyrite/storage/document_manager.py",
        "DocumentManager.save_entry",
    ): "a create's call of KBRepository.save",
    (
        "pyrite/services/id_pin_service.py",
        "_write_pin",
    ): "ids pin: KBFiles.write_bytes, the entry writer's own write, with its compare",
}

#: Shrinks with each B6 phase (the spike on #730, §4 and §5).
ENTRY_FILE_WRITERS_NOT_YET_CONVERTED: dict[tuple[str, str], str] = {}

NOT_AN_ENTRY_FILE: dict[tuple[str, str], str] = {
    ("pyrite/engine/fes.py", "Library.__init__"): (
        "the configuration of the other engine's own library, in Pyrite's scratch folder"
    ),
    (
        "pyrite/services/worktree_service.py",
        "WorktreeService.ensure_worktree",
    ): "a .gitignore beside the overlay db",
    (
        "pyrite/services/kb_registry_service.py",
        "_Created.write_new",
    ): "a preset's kb.yaml and templates, through KBFiles.write_bytes (ABSENT)",
    ("pyrite/services/url_checker.py", "URLChecker.save_cache"): "the URL checker's cache",
    ("pyrite/cli/__init__.py", "generate_readme_cmd"): "a generated README, not an entry",
    (
        "pyrite/cli/agent_instructions.py",
        "_install_pi_skill",
    ): "Pi project instructions, created with KBFiles.write_bytes (ABSENT)",
    ("pyrite/cli/extension_commands.py", "extension_init"): "an extension scaffold",
    ("pyrite/cli/mcp_setup_command.py", "_setup_file"): "an MCP client's config file",
    (
        "pyrite/cli/agent_instructions.py",
        "write_agents_md_block",
    ): "a repository's AGENTS.md guest file, not a KB entry",
    ("pyrite/utils/private_files.py", "write_private_text"): "the GitHub token file",
    ("pyrite/utils/yaml.py", "dump_yaml_file"): "config and schema files (kb.yaml, config.yaml)",
    (
        "pyrite/services/schema_service.py",
        "SchemaService._save_kb_yaml",
    ): "a KB's kb.yaml, through KBFiles.write_bytes (inside the root, no link followed)",
}


def _qualname(stack: list[str]) -> str:
    return ".".join(stack) if stack else "<module>"


class _Walker(ast.NodeVisitor):
    def __init__(self) -> None:
        self.stack: list[str] = []
        self.found: list[str] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        func = node.func
        hit = False
        if isinstance(func, ast.Attribute) and func.attr in _ATTRIBUTES:
            if func.attr in ("replace", "rename"):
                hit = isinstance(func.value, ast.Name) and func.value.id == "os"
            else:
                hit = True
        elif isinstance(func, ast.Name) and func.id in _NAMES:
            hit = True
        if hit:
            self.found.append(_qualname(self.stack))
        self.generic_visit(node)


def _writers() -> dict[tuple[str, str], int]:
    """(module, function) -> count of writer calls, over every module."""
    sites: dict[tuple[str, str], int] = {}
    for root in ROOTS:
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts or "tests" in path.parts:
                continue
            walker = _Walker()
            walker.visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
            rel = str(path.relative_to(REPO))
            for function in walker.found:
                sites[(rel, function)] = sites.get((rel, function), 0) + 1
    return sites


def _is_out_of_scope(module: str) -> bool:
    """Renderers and exports write what they generate, never an entry file."""
    return module.startswith(("pyrite/renderers/", "pyrite/services/export_service.py"))


@pytest.mark.control(
    reason="a ratchet over what this PR does not change: it guards the next writer"
)
def test_every_writer_of_bytes_is_classified() -> None:
    sites = _writers()
    assert sites, "the walk found no writer at all; the scan is broken"
    classified = (
        set(THE_WRITE_FUNCTION)
        | set(DELEGATES_TO_THE_WRITE_FUNCTION)
        | set(ENTRY_FILE_WRITERS_NOT_YET_CONVERTED)
        | set(NOT_AN_ENTRY_FILE)
    )
    unclassified = sorted(
        site for site in sites if site not in classified and not _is_out_of_scope(site[0])
    )
    assert not unclassified, (
        "a call that writes bytes to a file is in no list; an entry file is written only "
        "through pyrite/storage/entry_writer.py, anything else is classified here:\n"
        + "\n".join(f"  {m}: {f}" for m, f in unclassified)
    )


@pytest.mark.control(
    reason="a ratchet over what this PR does not change: it guards the next writer"
)
def test_the_list_holds_only_what_is_still_owed() -> None:
    sites = _writers()
    gone = sorted(site for site in ENTRY_FILE_WRITERS_NOT_YET_CONVERTED if site not in sites)
    assert not gone, f"converted, so delete the line: {gone}"


def test_the_write_function_is_present() -> None:
    sites = _writers()
    missing = sorted(site for site in THE_WRITE_FUNCTION if site not in sites)
    assert not missing, missing
