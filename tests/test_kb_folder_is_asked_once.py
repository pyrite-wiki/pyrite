"""Whether a KB's folder is there is asked in one place: a shrink-only guard (#2403).

``kb/design.md`` principle 8 (each rule lives in one place), and principle 2
(a place Pyrite could not look is never read as "absent"). The one presence
check is ``KBConfig.require_folder`` (``pyrite/config.py``), which
``kb_resolver.resolve_kb`` asks after the scope check, so every command, route
and tool that names a KB whose folder is gone answers ``KB_UNREADABLE``.

Before #2403, 19 places outside ``config.py`` asked the question themselves,
and most skipped the KB in silence. This scan finds every such place in
``pyrite/`` and ``extensions/*/src``, in the three spellings #2403 counted:

- ``<kb>.path.exists()`` (``exists``),
- ``<kb>.path.is_dir()`` (``is_dir``),
- a local variable bound to ``<kb>.path`` or ``Path(<kb>.path)``, then asked
  ``.exists()`` or ``.is_dir()`` in the same function (``alias``),

where ``<kb>`` is any expression whose last name has ``kb`` in it (``kb``,
``kb_config``, ``matching_kb``). Each site is keyed by file and function
(never line) and is in exactly one list:

- ``ALLOWED``: the place is the check's own business (#2403's rows 17-19),
  with the reason;
- ``OWED``: a site a child issue converts to the predicate, with its count and
  the issue. It may only shrink (``scripts/check_ratchets_only_shrink.py``);
  a child that converts its sites deletes their rows.

``pyrite/config.py`` is the owner and is not scanned. Not followed: a path
reached by any other name (``root``, ``folder``), ``os.path.exists`` on a
string, a helper that takes the path as an argument. Review those by hand.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
ROOTS = [REPO / "pyrite", *sorted((REPO / "extensions").glob("*/src"))]
OWNER = frozenset({"pyrite/config.py"})
ASKS = frozenset({"exists", "is_dir"})

#: Places where asking is the check's own business, with the reason.
ALLOWED: dict[tuple[str, str, str], str] = {
    ("pyrite/storage/index.py", "IndexManager.reconcile_kb", "exists"): (
        "the reconcile's own guard: returns before planning and keeps the rows (#1542)"
    ),
    ("pyrite/services/kb_registry_service.py", "KBRegistryService._health_kb", "alias"): (
        "the report `kb health` is for: path_exists"
    ),
    ("pyrite/services/ephemeral_service.py", "EphemeralKBService._remove_dir", "exists"): (
        "a removal, not a read: nothing to delete"
    ),
}

#: Sites a child issue converts to ``KBConfig.require_folder``: (count, owner).
#: Shrink-only: delete a row when its sites are converted, never add one.
OWED: dict[tuple[str, str, str], tuple[int, str]] = {
    ("pyrite/cli/index_commands.py", "index_build", "exists"): (2, "#2404"),
    ("pyrite/cli/index_commands.py", "index_sync", "exists"): (1, "#2404"),
    ("pyrite/storage/index.py", "IndexManager.index_all", "exists"): (1, "#2404"),
    ("pyrite/storage/index.py", "IndexManager.sync_incremental", "exists"): (1, "#2404"),
    ("pyrite/storage/index.py", "IndexManager.check_staleness", "exists"): (1, "#2405"),
    ("pyrite/storage/index.py", "IndexManager.check_health", "exists"): (4, "#2405"),
    ("pyrite/services/file_search.py", "search_kb_files", "exists"): (1, "#2406"),
    ("pyrite/services/kb_service.py", "KBService.list_entry_files", "exists"): (1, "#2406"),
    ("pyrite/services/schema_service.py", "SchemaService._require_kb_directory", "is_dir"): (
        1,
        "#2407",
    ),
    # Two calls (`exists`, then `is_dir`) on one alias: #2403 counted the row once.
    ("pyrite/services/qa_service.py", "QAService._kb_folder_problem", "alias"): (2, "#2407"),
    ("pyrite/cli/kb_commands.py", "kb_validate", "is_dir"): (1, "#2407"),
    ("pyrite/cli/kb_commands.py", "kb_validate", "exists"): (1, "#2407"),
}


# ---------------------------------------------------------------------------
# The scanner
# ---------------------------------------------------------------------------


def _last_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_kb_path(node: ast.AST) -> bool:
    """``<kb>.path`` or ``Path(<kb>.path)``."""
    if (
        isinstance(node, ast.Call)
        and _last_name(node.func) == "Path"
        and len(node.args) == 1
        and not node.keywords
    ):
        node = node.args[0]
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "path"
        and "kb" in (_last_name(node.value) or "")
    )


def _asked(node: ast.AST) -> tuple[str, ast.AST] | None:
    """(method, receiver) for ``<receiver>.exists()`` / ``.is_dir()``."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ASKS
        and not node.args
        and not node.keywords
    ):
        return node.func.attr, node.func.value
    return None


def _functions(tree: ast.AST):
    """(qualname, function node) for every function, nested ones included;
    a nested function's sites are its own, not its parent's."""
    out = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                out.append((f"{prefix}{child.name}", child))
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return out


def _own_nodes(func: ast.AST):
    """The nodes of ``func``'s body, not those of a function nested in it."""
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def folder_sites(source: str) -> Counter:
    """Counter of ``(qualname, spelling)`` for every place in ``source``
    that asks whether a KB's folder is there."""
    sites: Counter = Counter()
    for qualname, func in _functions(ast.parse(source)):
        nodes = list(_own_nodes(func))
        aliases = {
            target.id
            for node in nodes
            if isinstance(node, ast.Assign) and _is_kb_path(node.value)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in nodes:
            asked = _asked(node)
            if asked is None:
                continue
            method, receiver = asked
            if _is_kb_path(receiver) and not isinstance(receiver, ast.Call):
                sites[(qualname, method)] += 1
            elif isinstance(receiver, ast.Name) and receiver.id in aliases:
                sites[(qualname, "alias")] += 1
    return sites


def _tree_sites() -> Counter:
    found: Counter = Counter()
    for root in ROOTS:
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if rel in OWNER:
                continue
            for (qualname, spelling), n in folder_sites(path.read_text()).items():
                found[(rel, qualname, spelling)] += n
    return found


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------


@pytest.mark.control(reason="a shrink-only guard: holds on the tree; fails on a new site")
def test_every_folder_check_is_allowed_or_owed():
    found = _tree_sites()
    unlisted = {k: n for k, n in found.items() if k not in ALLOWED and k not in OWED}
    assert not unlisted, (
        "A place asks whether a KB's folder is there by itself. Call "
        "KBConfig.require_folder (or resolve the KB through kb_resolver.resolve_kb), "
        f"never .path.exists()/.is_dir(): {unlisted}"
    )
    over = {k: (found[k], OWED[k][0]) for k in OWED if found.get(k, 0) > OWED[k][0]}
    assert not over, f"an owed site gained a check (found, allowed): {over}"


@pytest.mark.control(reason="a check of the guard's own lists")
def test_no_listed_site_is_stale():
    """A row whose site is gone is deleted (the list shrinks), so the lists
    always name the tree as it is."""
    found = _tree_sites()
    stale = [k for k in (*ALLOWED, *OWED) if k not in found]
    assert not stale, f"listed but no longer in the tree; delete the row: {stale}"
    slack = {k: (found[k], OWED[k][0]) for k in OWED if found[k] < OWED[k][0]}
    assert not slack, f"an owed count is above the tree's; lower it: {slack}"


@pytest.mark.control(reason="a check of the guard's own lists")
def test_every_owed_row_names_its_child_issue():
    children = {"#2404", "#2405", "#2406", "#2407"}
    assert {owner for _, owner in OWED.values()} <= children
    assert not set(ALLOWED) & set(OWED)
    assert all(reason.strip() for reason in ALLOWED.values())


@pytest.mark.control(reason="a check of the guard's own lists")
def test_the_owed_total_is_the_groom_count():
    """#2403's table: rows 1-16, 17 calls (row 14 asks twice), before any
    child converts one."""
    assert sum(n for n, _ in OWED.values()) <= 17


# ---------------------------------------------------------------------------
# Planted shapes: the scanner sees each spelling, and nothing else
# ---------------------------------------------------------------------------


@pytest.mark.control(reason="the scanner's own test")
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def f(kb):\n    return kb.path.exists()\n", {("f", "exists"): 1}),
        ("def f(kb_config):\n    return kb_config.path.is_dir()\n", {("f", "is_dir"): 1}),
        (
            "class C:\n    def f(self, matching_kb):\n        if matching_kb.path.exists():\n"
            "            pass\n",
            {("C.f", "exists"): 1},
        ),
        (
            "from pathlib import Path\ndef f(kb):\n    p = Path(kb.path)\n    return p.exists()\n",
            {("f", "alias"): 1},
        ),
        ("def f(kb_config):\n    p = kb_config.path\n    return p.is_dir()\n", {("f", "alias"): 1}),
        (
            "def f(kb):\n    def g():\n        return kb.path.exists()\n    return g\n",
            {("f.g", "exists"): 1},
        ),
    ],
    ids=["exists", "is_dir", "method", "alias-Path", "alias-bare", "nested"],
)
def test_the_scanner_sees_each_spelling(source, expected):
    assert dict(folder_sites(source)) == expected


@pytest.mark.control(reason="the scanner's own test")
@pytest.mark.parametrize(
    "source",
    [
        "def f(repo):\n    return repo.path.exists()\n",  # a repository, not a KB
        "def f(kb):\n    return kb.require_folder()\n",  # the predicate itself
        "def f(kb):\n    return (kb.path / 'kb.yaml').exists()\n",  # a file in it
        "def f(kb):\n    p = kb.path\n    return p.stat()\n",  # neither question
        "def f(kb):\n    # kb.path.exists()\n    return 1\n",  # a comment
    ],
    ids=["repo", "predicate", "file-inside", "other-method", "comment"],
)
def test_the_scanner_sees_nothing_else(source):
    assert not folder_sites(source)
