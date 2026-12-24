"""Nothing new enters a read-only KB's repository: checked structurally.

Property: every function in ``pyrite/`` and ``extensions/*/src/`` that asks
``GitService`` to add to a repository (a commit, a push, a merge, a new
worktree and branch) asks ``KBConfig.refuse_writes()`` earlier in the same
body, so a KB marked ``read_only`` is refused before git runs and before any
row changes. A call site that adds to no KB's repository is on ``EXEMPT`` with
its reason. A new call site that skips the guard fails here.

Every public ``GitService`` method is classified, so a new method that writes
a repository cannot go unchecked by being left out of ``ADDS``.

The behaviour of each guarded path is driven in
``tests/test_read_only_kb_refuses_every_writer.py`` and the export tests;
this file only keeps the guard from being skipped by a new caller.
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GIT_SERVICE = REPO_ROOT / "pyrite" / "services" / "git_service.py"

# GitService methods that add to a repository: each caller asks refuse_writes()
# first, or is exempt below.
ADDS = frozenset({"commit", "push", "merge_branch", "worktree_add"})

# GitService methods that change a repository without adding caller content to
# a KB's repository.
CHANGES_WITHOUT_ADDING = {
    "clone": "makes a new local copy of a remote; no existing KB repository is written",
    "clone_with_code": "as clone",
    "pull": "the operator's sync of a subscribed repository from its upstream",
    "add_remote": "configures a remote on a clone Pyrite just made (fork)",
    "scrub_remote_credentials": "removes credentials from remote URLs; adds no content",
    "reset_to_main": "discards the user's own change set (the way out of one)",
    "worktree_remove": "discards the user's own change set (the way out of one)",
}

# (module path, function qualname, method) -> why this call adds nothing to a
# KB that could be read-only.
EXEMPT = {
    (
        "pyrite/services/export_service.py",
        "ExportService.export_kb_to_repo",
        "commit",
    ): "commits a temporary clone of the caller's remote; the KB is only read",
    (
        "pyrite/services/export_service.py",
        "ExportService.export_kb_to_repo",
        "push",
    ): "pushes that temporary clone to the caller's remote; the KB is only read",
}


def _git_service_methods() -> set[str]:
    tree = ast.parse(GIT_SERVICE.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "GitService")
    return {
        n.name
        for n in cls.body
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and not n.name.startswith("_")
    }


def _reads_only() -> set[str]:
    """Public GitService methods that only read a repository (or touch none)."""
    return {
        "get_kb_prefix",
        "is_safe_kb_relative_path",
        "show",
        "read_file_at",
        "version_servability",
        "check_remote_allowed",
        "get_remote_url",
        "get_current_branch",
        "get_head_commit",
        "get_file_log",
        "get_commit_info",
        "get_commit_file_changes",
        "get_changed_files",
        "is_git_repo",
        "in_repository",
        "fork_repo",
        "create_pull_request",
        "parse_github_url",
        "is_valid_branch_name",
        "validate_branch_name",
        "list_remotes",
        "validate_remote_name",
        "get_status",
        "repository_top_level",
        "resolve_commit",
        "redact_paths",
        "sanitize_error",
        "classify_git_error",
        "worktree_list",
        "diff_branches",
        # #2571: what a commit would refuse, and which names git ignores,
        # asked before a conversion writes anything.
        "commit_blocker",
        "ignored_paths",
    }


@pytest.mark.control(reason="classifies GitService's methods; the fix adds none")
def test_every_public_git_service_method_is_classified():
    classified = ADDS | set(CHANGES_WITHOUT_ADDING) | _reads_only()
    methods = _git_service_methods()
    assert methods - classified == set(), (
        "classify each new GitService method: ADDS (its callers must ask "
        "refuse_writes() first), CHANGES_WITHOUT_ADDING, or _reads_only()"
    )
    assert classified - methods == set(), "a classified method no longer exists"


class _Receivers(ast.NodeVisitor):
    """Names in a module that stand for GitService: the class, an alias it
    is imported under, or an attribute an instance of it is stored on."""

    def __init__(self) -> None:
        self.names = {"GitService"}
        self.attrs: set[str] = set()

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            if alias.name == "GitService" and alias.asname:
                self.names.add(alias.asname)

    def visit_Assign(self, node: ast.Assign) -> None:
        # self.git = git_service or GitService()
        if any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "GitService"
            for n in ast.walk(node.value)
        ):
            for target in node.targets:
                if isinstance(target, ast.Attribute):
                    self.attrs.add(target.attr)
                elif isinstance(target, ast.Name):
                    self.names.add(target.id)
        self.generic_visit(node)


def _is_git_service(node: ast.expr, receivers: _Receivers) -> bool:
    if isinstance(node, ast.Name):
        return node.id in receivers.names
    if isinstance(node, ast.Attribute):
        return node.attr == "GitService" or node.attr in receivers.attrs
    return False


def _functions(tree: ast.Module):
    """(qualname, node) for every function, methods and nested functions included."""

    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                qual = f"{prefix}{child.name}"
                yield qual, child
                yield from walk(child, f"{qual}.")
            elif isinstance(child, ast.ClassDef):
                yield from walk(child, f"{prefix}{child.name}.")

    yield from walk(tree, "")


def _own_nodes(func):
    """The nodes of `func`'s own body, not those of functions nested in it."""
    stack = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            continue  # its own scope, which may never run
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _position(node) -> tuple[int, int]:
    return (node.lineno, node.col_offset)


def unguarded_adds(source: str, module: str) -> list[tuple[str, str, str, int]]:
    """(module, qualname, method, line) for each call that adds to a
    repository through GitService with no ``.refuse_writes()`` call before it
    in the same function body."""
    tree = ast.parse(source)
    receivers = _Receivers()
    receivers.visit(tree)
    found = []
    for qual, func in _functions(tree):
        calls = [n for n in _own_nodes(func) if isinstance(n, ast.Call)]
        guards = [
            _position(c)
            for c in calls
            if isinstance(c.func, ast.Attribute) and c.func.attr == "refuse_writes"
        ]
        for call in calls:
            f = call.func
            if not (
                isinstance(f, ast.Attribute)
                and f.attr in ADDS
                and _is_git_service(f.value, receivers)
            ):
                continue
            if any(g < _position(call) for g in guards):
                continue
            found.append((module, qual, f.attr, call.lineno))
    return found


def _sources():
    roots = [REPO_ROOT / "pyrite", *sorted((REPO_ROOT / "extensions").glob("*/src"))]
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            if path == GIT_SERVICE:
                continue  # GitService's own methods are the writers, not callers
            yield path.relative_to(REPO_ROOT).as_posix(), path.read_text(encoding="utf-8")


def test_every_repository_write_asks_the_read_only_guard_first():
    found = [hit for module, text in _sources() for hit in unguarded_adds(text, module)]
    unguarded = [hit for hit in found if hit[:3] not in EXEMPT]
    assert unguarded == [], (
        "each of these adds to a repository through GitService without asking "
        "KBConfig.refuse_writes() first; ask it before git runs, or add the call "
        "to EXEMPT with the reason it adds nothing to a KB's repository"
    )
    stale = set(EXEMPT) - {hit[:3] for hit in found}
    assert stale == set(), "an EXEMPT entry no longer names an unguarded call"


@pytest.mark.control(reason="the scan reaching known call sites holds with or without the guards")
def test_the_guarded_writers_are_found():
    """The scan reaches the known guarded call sites: an empty scan would pass
    the test above for the wrong reason."""
    seen = set()
    for module, text in _sources():
        tree = ast.parse(text)
        receivers = _Receivers()
        receivers.visit(tree)
        for qual, func in _functions(tree):
            for node in _own_nodes(func):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ADDS
                    and _is_git_service(node.func.value, receivers)
                ):
                    seen.add((module, qual, node.func.attr))
    assert {
        ("pyrite/services/export_service.py", "ExportService.commit_kb", "commit"),
        ("pyrite/services/export_service.py", "ExportService.push_kb", "push"),
        ("pyrite/services/worktree_service.py", "WorktreeService.submit", "commit"),
        ("pyrite/services/worktree_service.py", "WorktreeService.merge", "merge_branch"),
        ("pyrite/services/worktree_service.py", "WorktreeService.ensure_worktree", "worktree_add"),
    } <= seen


# -- the scan itself, on planted callers --------------------------------------


@pytest.mark.control(reason="tests the scan on planted source, not the code it guards")
@pytest.mark.parametrize(
    "source",
    [
        # no guard at all
        """
        def submit(kb):
            GitService.commit(kb.path, message="m")
        """,
        # the guard after the write
        """
        def submit(kb):
            GitService.merge_branch(kb.path, "b", into="main")
            kb.refuse_writes()
        """,
        # the guard in a nested function, which may never run
        """
        def submit(kb):
            def check():
                kb.refuse_writes()
            GitService.worktree_add(kb.path, "p", "b")
        """,
        # an alias of the class
        """
        from pyrite.services.git_service import GitService as G
        def submit(kb):
            G.push(kb.path)
        """,
        # an instance stored on self
        """
        class S:
            def __init__(self):
                self.git = GitService()
            def submit(self, kb):
                self.git.commit(kb.path, message="m")
        """,
    ],
    ids=["no-guard", "guard-after", "guard-nested", "alias", "instance"],
)
def test_a_planted_unguarded_writer_is_found(source):
    assert unguarded_adds(textwrap.dedent(source), "planted.py") != []


@pytest.mark.control(reason="tests the scan on planted source, not the code it guards")
@pytest.mark.parametrize(
    "source",
    [
        """
        def submit(config, name, db):
            config.require_kb(name, db=db).refuse_writes()
            GitService.commit(name, message="m")
        """,
        """
        def commit_kb(kb):
            kb = resolve(kb)
            kb.refuse_writes()
            if not GitService.is_git_repo(kb.path):
                return
            GitService.commit(kb.path, message="m")
        """,
        # a commit of a database connection is not a repository write
        """
        def save(db):
            db._raw_conn.commit()
        """,
    ],
    ids=["guard-first", "guard-on-a-resolved-local", "not-git"],
)
def test_a_guarded_writer_passes(source):
    assert unguarded_adds(textwrap.dedent(source), "planted.py") == []
