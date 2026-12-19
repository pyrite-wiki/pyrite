"""No surface turns a None from ``get_entry`` into an answer of its own: a shrink-only guard (#2403).

``kb/design.md`` principle 8. ``KBService.read_entry`` is the one read of an
entry that a surface calls: it returns the entry or raises
``EntryNotFoundError`` (``ENTRY_NOT_FOUND``), and each surface maps the class
through its one mapper. ``get_entry`` is its None-returning wrapper, for code
that only asks "is it there".

This scan finds every ``.get_entry(`` call in the surfaces (``pyrite/cli``,
``pyrite/read_cli.py``, ``pyrite/server``) and keys it by file and function
(never line). Each is in exactly one list:

- ``OWED``: a surface whose answer for a missing entry is its own (a
  hand-written ``NOT_FOUND``, a 404 detail), converted by #610 together with
  the entry code's spelling, with its count;
- ``SAFE``: a call where None means something else by design, with the
  reason.

A surface converted to ``read_entry`` (CLI ``get``, MCP ``kb_get``,
``kb_read_body``, #2403) has no row: it calls ``read_entry``. ``OWED`` may
only shrink (``scripts/check_ratchets_only_shrink.py``). Not followed: a call
through another name (``getattr``, a bound-method alias); review by hand.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SURFACES = [REPO / "pyrite" / "cli", REPO / "pyrite" / "read_cli.py", REPO / "pyrite" / "server"]

#: Surfaces whose missing-entry answer is their own: (count, owner).
#: Shrink-only: delete a row when its surface calls read_entry.
OWED: dict[tuple[str, str], tuple[int, str]] = {
    ("pyrite/read_cli.py", "get_entry"): (1, "#610"),
    ("pyrite/server/endpoints/entries.py", "get_entry"): (2, "#610"),
    ("pyrite/server/endpoints/ai_ep.py", "_get_entry"): (1, "#610"),
    ("pyrite/server/mcp_server.py", "PyriteMCPServer._read_resource_checked"): (1, "#610"),
    # Found by this scan, not in #2403's table: a hand-written NOT_FOUND 404.
    ("pyrite/server/endpoints/blocks.py", "get_entry_blocks"): (1, "#610"),
    ("pyrite/server/endpoints/collections.py", "get_collection"): (1, "#610"),
}

#: Calls where None means something else by design, with the reason.
SAFE: dict[tuple[str, str], str] = {
    ("pyrite/server/endpoints/daily.py", "_load_existing_daily_note"): (
        "None means the daily note does not exist yet: create it"
    ),
    ("pyrite/server/endpoints/daily.py", "_create_daily_note"): (
        "a read-back of the note just written; None falls back to the values written"
    ),
    ("pyrite/server/endpoints/collections.py", "create_collection"): (
        "None means the slug is free"
    ),
    ("pyrite/server/mcp_server.py", "PyriteMCPServer._prompt_summarize_entry"): (
        "a prompt answers in prompt text by design"
    ),
    ("pyrite/server/mcp_server.py", "PyriteMCPServer._prompt_find_connections"): (
        "a prompt answers in prompt text by design"
    ),
    ("pyrite/cli/link_commands.py", "links_suggest"): (
        "raises EntryNotFoundError itself on None; may convert in passing"
    ),
    ("pyrite/cli/link_commands.py", "links_discover"): (
        "raises EntryNotFoundError itself on None; may convert in passing"
    ),
    ("pyrite/cli/entry_commands.py", "register_entry_commands.update_entry"): (
        "a type hint for parsing; the update that follows refuses a missing entry itself"
    ),
    ("pyrite/cli/export_commands.py", "_follow_links"): (
        "a link target that is not there is reported as dangling, by design"
    ),
    ("pyrite/server/endpoints/ai_ep.py", "ai_chat"): (
        "optional context for a chat: a search hit or entry not there adds none"
    ),
    ("pyrite/server/endpoints/entries.py", "export_entries"): (
        "a listing: an index row whose entry is not there is left out of the export"
    ),
}


def _functions(tree: ast.AST):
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
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def get_entry_calls(source: str) -> Counter:
    """Counter of function qualname -> ``.get_entry(`` calls in ``source``."""
    found: Counter = Counter()
    tree = ast.parse(source)
    for qualname, func in _functions(tree):
        for node in _own_nodes(func):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get_entry"
            ):
                found[qualname] += 1
    return found


def _tree_calls() -> Counter:
    found: Counter = Counter()
    for root in SURFACES:
        for path in [root] if root.is_file() else sorted(root.rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            for qualname, n in get_entry_calls(path.read_text()).items():
                found[(rel, qualname)] += n
    return found


@pytest.mark.control(reason="a shrink-only guard: holds on the tree; fails on a new call")
def test_every_surface_call_is_owed_or_safe():
    found = _tree_calls()
    unlisted = {k: n for k, n in found.items() if k not in OWED and k not in SAFE}
    assert not unlisted, (
        "A surface reads None from get_entry and answers for itself. Call "
        f"KBService.read_entry and map EntryNotFoundError: {unlisted}"
    )
    over = {k: (found[k], OWED[k][0]) for k in OWED if found.get(k, 0) > OWED[k][0]}
    assert not over, f"an owed surface gained a call (found, allowed): {over}"


def test_the_converted_surfaces_call_read_entry():
    """#2403's conversions: CLI `get`, MCP `kb_get` and `kb_read_body`."""
    converted = {
        ("pyrite/cli/entry_commands.py", "register_entry_commands.get_entry"),
        ("pyrite/server/mcp_server.py", "PyriteMCPServer._kb_get"),
        ("pyrite/server/mcp_server.py", "PyriteMCPServer._kb_read_body"),
    }
    found = _tree_calls()
    assert not {k for k in converted if k in found}, "a converted surface reads None again"


@pytest.mark.control(reason="a check of the guard's own lists")
def test_no_listed_call_is_stale():
    found = _tree_calls()
    stale = [k for k in (*OWED, *SAFE) if k not in found]
    assert not stale, f"listed but no longer in the tree; delete the row: {stale}"
    slack = {k: (found[k], OWED[k][0]) for k in OWED if found[k] < OWED[k][0]}
    assert not slack, f"an owed count is above the tree's; lower it: {slack}"
    assert not set(OWED) & set(SAFE)
    assert {owner for _, owner in OWED.values()} == {"#610"}
    assert all(reason.strip() for reason in SAFE.values())


@pytest.mark.control(reason="the scanner's own test")
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def f(svc):\n    return svc.get_entry('x', readable_kbs=None)\n", {"f": 1}),
        (
            "class C:\n    def f(self):\n        return self.svc.get_entry('x', readable_kbs=None)\n",
            {"C.f": 1},
        ),
        ("def f(svc):\n    return svc.read_entry('x', readable_kbs=None)\n", {}),
        ("def get_entry(svc):\n    return 1\n", {}),
        ("def f(db):\n    return db.get_entries('x')\n", {}),
    ],
    ids=["call", "method", "read_entry", "a-def-named-get_entry", "another-name"],
)
def test_the_scanner(source, expected):
    assert dict(get_entry_calls(source)) == expected
