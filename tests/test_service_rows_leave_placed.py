"""No entry row leaves KBService, SearchService or TaskService unplaced.

The census (``tests/test_server_paths_are_placed_by_one_constructor.py``)
classifies the index's own row builders (``_entry_to_dict`` and the rows read
from the database) as "an entry row from the index; the services hand it out
only through ``_located`` / ``entries_for_caller``". This test enforces that
claim instead of asserting it.

**Static.** Every public method of the three services is read: a ``return``
whose value is a ``self.db.<m>(...)`` result, or a private method's that
itself returns one, or a local variable assigned from either, and that is not
passed through a placing call (``PLACING``), is a *raw return*. The set of raw
returns must equal ``ROW_FREE``: each is a result that carries no file
location (counts, tags, task fields), with the reason.

**Behavioural.** Each ``ROW_FREE`` method is called, as a network caller, in a
world whose KB root has a marker name: no leaf of its result contains the
root. A raw row is never placed, so it would carry the absolute path for this
caller too. So the reason "carries no file location" is checked, not
believed.

**Regimes.** Each method that takes an entry is called on every entry type
of the world (note, task, event), and every method that takes a KB reads a
KB holding all three, whose rows carry the file's absolute path. The
KBService reads are also made through a signed-in user's worktree overlay,
whose rows name files in the worktree, outside the KB root.

The scan reads every way a method reaches a row: ``self.db.m(...)``, a call
through an attribute chain below the handle (``self.db.a.m(...)``), and a
generator's ``yield`` / ``yield from``, as its return.

Stated limit: a row handed out by a method of another service, or by a
module function, is not read here (the sink-side tests are the net).
"""

from __future__ import annotations

import ast
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from pyrite.config import KBConfig

REPO = Path(__file__).resolve().parent.parent
SERVICES = {
    "pyrite/services/kb_service.py": "KBService",
    "pyrite/services/search_service.py": "SearchService",
    "pyrite/services/task_service.py": "TaskService",
}
#: Calls that place each row's location for the caller.
PLACING = frozenset(
    {"_located", "_located_rows", "entries_for_caller", "entry_for_caller", "placed"}
)

_COUNT = "a count, not a row"
_NAMES = "names only (types, tags), no row"
_GROUPS = "groups: values of the fields they are by, a count and a total; `file_path` is no field"
_TASK = "task fields selected by name (no file_path column)"

#: "Class.method" -> why the raw return carries no file location.
ROW_FREE: dict[str, str] = {
    "KBService.aggregate": _GROUPS,
    "SearchService.aggregate": _GROUPS,
    "KBService.claim_entry": "a claim result: the task's id, status and holder",
    "KBService.count_entries": _COUNT,
    "KBService.delete_entry": (
        "a delete result: each backlink's id, kb_name and relation, and the in-KB "
        "file links it left (links_left), KB-relative"
    ),
    "KBService.get_collection_entries": "the folder count beside rows that _located_rows placed",
    "KBService.get_distinct_types": _NAMES,
    "KBService.get_most_linked": "id, kb_name, title, entry_type and a link count",
    "KBService.get_orphans": "id, kb_name, title and entry_type",
    "KBService.get_tag_tree": _NAMES,
    "KBService.get_tags": _NAMES,
    "KBService.list_daily_dates": "dates, no row",
    "KBService.locate": "the name of the KB that holds the id",
    "KBService.get_timeline": "timeline fields selected by name (no file_path column)",
    "KBService.updatable_fields": "a set of field names",
    "TaskService.derived_completion": _TASK,
    "TaskService.get_subtree": _TASK,
    "TaskService.get_task": _TASK,
    "TaskService.list_entries_needing_qa": _TASK,
    "TaskService.list_tasks": _TASK,
    "TaskService.migrate_relaxed_mode": "a migration summary: counts and ids",
    "TaskService.task_listing": _TASK,
}


def _name(func: ast.AST) -> str:
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "") or ""


def _own_nodes(fn: ast.AST):
    """The nodes of ``fn``'s own body, not of a function nested in it."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            stack.extend(ast.iter_child_nodes(node))


def _below_db(func: ast.AST) -> str:
    """``m`` for ``self.db.m``, ``a.m`` for ``self.db.a.m`` (any depth): a
    call reached through the database handle; "" for anything else."""
    names: list[str] = []
    node = func
    while isinstance(node, ast.Attribute):
        if node.attr == "db" and isinstance(node.value, ast.Name) and node.value.id == "self":
            return ".".join(reversed(names))
        names.append(node.attr)
        node = node.value
    return ""


def _sources(
    node: ast.AST, raw_methods: set[str], raw_locals: frozenset[str] = frozenset()
) -> set[str]:
    """``db.m`` / ``self.m`` / nested-function results in ``node`` that no
    placing call wraps."""
    out: set[str] = set()

    def walk(n: ast.AST) -> None:
        if isinstance(n, ast.Call):
            func = n.func
            if _name(func) in PLACING:
                return
            chain = _below_db(func)
            if chain:
                out.add(f"db.{chain}")
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "self"
                and func.attr in raw_methods
            ):
                out.add(f"self.{func.attr}")
            if isinstance(func, ast.Name) and func.id in raw_locals:
                out.add(f"{func.id}()")
        for child in ast.iter_child_nodes(n):
            walk(child)

    walk(node)
    return out


def _unwrapped_names(node: ast.AST) -> set[str]:
    out: set[str] = set()

    def walk(n: ast.AST) -> None:
        if isinstance(n, ast.Call) and _name(n.func) in PLACING:
            return
        if isinstance(n, ast.Name):
            out.add(n.id)
        for child in ast.iter_child_nodes(n):
            walk(child)

    walk(node)
    return out


def raw_returns(fn: ast.AST, raw_methods: set[str]) -> set[str]:
    """What ``fn`` returns raw. A function nested in ``fn`` that returns raw
    rows is a raw source where ``fn`` calls it; a list a raw row is appended
    to, or extended with, is raw."""
    nested = [n for n in _own_nodes(fn) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    raw_locals: set[str] = set()
    while True:
        more = {n.name for n in nested if _raw_in(n, raw_methods, frozenset(raw_locals))}
        if more <= raw_locals:
            break
        raw_locals |= more
    return _raw_in(fn, raw_methods, frozenset(raw_locals))


def _raw_in(fn: ast.AST, raw_methods: set[str], raw_locals: frozenset[str]) -> set[str]:
    raw: dict[str, set[str]] = {}

    def sources(value: ast.AST) -> set[str]:
        srcs = _sources(value, raw_methods, raw_locals)
        for name in _unwrapped_names(value):
            srcs |= raw.get(name, set())
        return srcs

    def mark(target: ast.AST, srcs: set[str]) -> None:
        for leaf in ast.walk(target):
            if isinstance(leaf, ast.Name):
                raw.setdefault(leaf.id, set()).update(srcs)

    nodes = list(_own_nodes(fn))
    for _ in range(3):  # a value can flow through a few names
        for node in nodes:
            if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
                srcs = sources(node.value)
                if srcs:
                    for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                        mark(target, srcs)
            elif isinstance(node, ast.For):
                srcs = sources(node.iter)
                if srcs:
                    mark(node.target, srcs)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("append", "extend")
                and isinstance(node.func.value, ast.Name)
            ):
                srcs = set().union(*(sources(a) for a in node.args)) if node.args else set()
                if srcs:
                    mark(node.func.value, srcs)
    hits: set[str] = set()
    for node in nodes:
        # A generator hands out what it yields as a function what it returns.
        if isinstance(node, ast.Return | ast.Yield | ast.YieldFrom) and node.value is not None:
            hits |= sources(node.value)
    return hits


def scan(source: str, cls: str) -> set[str]:
    """``Class.method`` for every public method with a raw return."""
    tree = ast.parse(source)
    klass = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    fns = [f for f in klass.body if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)]
    raw_methods: set[str] = set()
    while True:
        more = {f.name for f in fns if f.name.startswith("_") and raw_returns(f, raw_methods)}
        if more <= raw_methods:
            break
        raw_methods |= more
    return {
        f"{cls}.{f.name}" for f in fns if not f.name.startswith("_") and raw_returns(f, raw_methods)
    }


def test_every_raw_return_carries_no_file_location() -> None:
    found: set[str] = set()
    for module, cls in SERVICES.items():
        found |= scan((REPO / module).read_text(encoding="utf-8"), cls)
    unlisted = sorted(found - set(ROW_FREE))
    gone = sorted(set(ROW_FREE) - found)
    assert not unlisted, (
        "a service method returns database rows not placed by _located / "
        f"entries_for_caller: {unlisted}. Place them, or list the method in ROW_FREE "
        "with the reason its result carries no file location"
    )
    assert not gone, f"ROW_FREE names methods that no longer return raw rows: {gone}"


@pytest.mark.control(reason="the scan's own check on planted source")
@pytest.mark.parametrize(
    "body",
    [
        "    def get(self, i):\n        return self.db.get_entry(i)\n",
        "    def get(self, i):\n        row = self.db.get_entry(i)\n        return row\n",
        "    def get(self, i):\n        return {'rows': self.db.list_entries()}\n",
        "    def _raw(self):\n        return self.db.list_entries()\n"
        "    def get(self):\n        return self._raw()\n",
        "    def get(self):\n        rows = self.db.list_entries()\n"
        "        rows = [r for r in rows if r]\n        return rows\n",
        # The three ways a row is reached: direct (above), an attribute chain
        # below the database handle, and a generator's yield.
        "    def get(self, i):\n        return self.db.backend.get_entry(i)\n",
        "    def get(self, i):\n        row = self.db.backend.session.get_entry(i)\n"
        "        return row\n",
        "    def get(self):\n        for row in self.db.list_entries():\n            yield row\n",
        "    def get(self):\n        yield from self.db.list_entries()\n",
        "    def get(self):\n        yield {'rows': self.db.backend.list_entries()}\n",
        "    def _raw(self):\n        yield from self.db.backend.list_entries()\n"
        "    def get(self):\n        return list(self._raw())\n",
    ],
    ids=[
        "direct",
        "via a variable",
        "inside a dict",
        "via a private method",
        "filtered",
        "attribute chain",
        "attribute chain via a variable",
        "yield",
        "yield from",
        "yield inside a dict, chained",
        "via a private generator",
    ],
)
def test_the_scan_sees_a_raw_return(body) -> None:
    assert scan(f"class S:\n{body}", "S") == {"S.get"}


@pytest.mark.control(reason="the scan's own check on planted source")
def test_the_scan_passes_a_placed_return() -> None:
    body = (
        "    def a(self, i):\n        return self._located(self.db.get_entry(i))\n"
        "    def b(self):\n        rows = self.db.list_entries()\n"
        "        return entries_for_caller(rows, roots)\n"
    )
    assert scan(f"class S:\n{body}", "S") == set()


# -- behaviour -----------------------------------------------------------------------

MARKER = "rowrootqz8"


#: The entry types of the world, each with one entry id; every ROW_FREE
#: method that takes an entry is called on at least two of them, and every
#: method that takes a KB reads a KB that holds all of them.
TYPED_ENTRIES = {"note": "a", "task": "t1", "event": "ev"}


def _write_kb(kb: Path) -> None:
    (kb / "notes").mkdir(parents=True)
    (kb / "notes" / "a.md").write_text(
        "---\nid: a\ntitle: A\ntype: note\ntags: [x/y]\n---\n\nSee [[b]] and [[ev]].\n"
    )
    (kb / "notes" / "b.md").write_text("---\nid: b\ntitle: B\ntype: note\n---\n\nalone\n")
    (kb / "t1.md").write_text("---\nid: t1\ntitle: T1\ntype: task\nstatus: open\n---\n\nx\n")
    (kb / "t2.md").write_text(
        "---\nid: t2\ntitle: T2\ntype: task\nstatus: open\nparent: t1\n---\n\nSee [[b]].\n"
    )
    (kb / "notes" / "__collection.yaml").write_text("title: Notes\n")
    (kb / "ev.md").write_text(
        "---\nid: ev\ntitle: Ev\ntype: event\ndate: 2020-01-01\nimportance: 5\n---\n\nx\n"
    )
    # So every KB read has something to answer with: a daily note, an open
    # QA task on the note, and a blocked task whose one dependency is done.
    (kb / "daily-2020-01-05.md").write_text(
        "---\nid: daily-2020-01-05\ntitle: 2020-01-05\ntype: note\n---\n\nday\n"
    )
    (kb / "qa1.md").write_text(
        "---\nid: qa1\ntitle: QA a\ntype: task\nstatus: open\n"
        "task_type: qa_validation\ntarget_entry: a\n---\n\nx\n"
    )
    (kb / "t5.md").write_text("---\nid: t5\ntitle: T5\ntype: task\nstatus: done\n---\n\nx\n")
    (kb / "t4.md").write_text(
        "---\nid: t4\ntitle: T4\ntype: task\nstatus: blocked\ndependencies: [t5]\n---\n\nx\n"
    )


@contextmanager
def _built_world(root: Path):
    from tests._world import build_world

    kb = root / MARKER
    _write_kb(kb)
    w = build_world(root / "w", kbs=[KBConfig(name="k", path=kb, kb_type="generic")])
    try:
        yield w
    finally:
        w.close()


def _services_of(world):
    from pyrite.services.kb_service import KBService
    from pyrite.services.search_service import SearchService
    from pyrite.services.task_service import TaskService

    return (
        KBService(world.config, world.db),
        SearchService(world.db, world.config.settings),
        TaskService(world.config, world.db),
    )


@pytest.fixture
def world(tmp_path):
    with _built_world(tmp_path) as w:
        yield w


@pytest.fixture
def services(world):
    return _services_of(world)


def _on_two_types(call, **ids):
    """``call(entry_id)`` on each entry type of the world, a cell each
    (``ids`` names another entry of a type, where the method needs one)."""
    return {kind: (lambda i=i: call(i)) for kind, i in {**TYPED_ENTRIES, **ids}.items()}


def _calls(k, s, t):
    """ "Class.method" -> {cell: a call of it in the world} (for ``ROW_FREE``).
    A method that takes an entry is called on every entry type
    (``TYPED_ENTRIES``); one that takes a KB reads the KB holding them all."""

    def over(by):
        return k.protocol_query(None, f"count(*) by {by}", kb_name="k")

    return {
        "KBService.aggregate": {
            by: (lambda by=by: k.aggregate(over(by), kb_name="k"))
            for by in ("type", "title", "file_path")
        },
        "SearchService.aggregate": {
            by: (lambda by=by: s.aggregate(over(by), "alone", kb_name="k"))
            for by in ("type", "title", "file_path")
        },
        "KBService.claim_entry": _on_two_types(lambda i: k.claim_entry(i, "k", "someone")),
        "KBService.count_entries": {"kb": lambda: k.count_entries("k")},
        "KBService.delete_entry": _on_two_types(
            lambda i: k.delete_entry(i, "k", readable_kbs=None)
        ),
        "KBService.get_collection_entries": {
            "kb": lambda: k.get_collection_entries("collection-notes", "k", readable_kbs=None)
        },
        "KBService.get_distinct_types": {"kb": lambda: k.get_distinct_types("k")},
        "KBService.get_most_linked": {"kb": lambda: k.get_most_linked("k")},
        "KBService.get_orphans": {"kb": lambda: k.get_orphans("k", readable_kbs=None)},
        "KBService.get_tag_tree": {"kb": lambda: k.get_tag_tree("k")},
        "KBService.get_tags": {"kb": lambda: k.get_tags("k")},
        "KBService.get_timeline": {"kb": lambda: k.get_timeline(kb_name="k")},
        "KBService.list_daily_dates": {"kb": lambda: k.list_daily_dates("k", "2020-01")},
        "KBService.locate": _on_two_types(lambda i: k.locate(i, "k", readable_kbs=None)),
        "KBService.updatable_fields": _on_two_types(lambda i: k.updatable_fields(i, "k")),
        "TaskService.derived_completion": {"kb": lambda: t.derived_completion("k")},
        "TaskService.get_subtree": _on_two_types(lambda i: t.get_subtree(i, "k")),
        "TaskService.get_task": _on_two_types(lambda i: t.get_task(i, "k", readable_kbs=None)),
        "TaskService.list_entries_needing_qa": {"kb": lambda: t.list_entries_needing_qa("k")},
        "TaskService.list_tasks": {"kb": lambda: t.list_tasks("k")},
        "TaskService.migrate_relaxed_mode": {
            "kb": lambda: t.migrate_relaxed_mode("k", dry_run=True)
        },
        "TaskService.task_listing": {"kb": lambda: t.task_listing("k", readable_kbs=None)},
    }


#: A cell's call raised one of Pyrite's named refusals instead of answering.
REFUSED = object()


def _answer(call) -> tuple[Any, str]:
    """``(result, text)``: the call's result and its JSON, or ``REFUSED`` and
    the refusal's text when it raised one of Pyrite's named refusals (a
    ``PyriteError``; a refusal that names the root carries it as far as a
    result would). Anything else it raises, a storage fault included,
    propagates and fails the cell: a ``TypeError`` is no refusal."""
    from pyrite.exceptions import PyriteError, StorageError

    try:
        got = call()
    except StorageError:
        raise
    except PyriteError as e:
        return REFUSED, json.dumps({"refused": type(e).__name__, "text": str(e)})
    return got, json.dumps(got, default=lambda v: getattr(v, "__dict__", str(v)))


def _real(result: Any) -> bool:
    """A result with something in it: not a refusal, not empty. An empty
    answer would pass whatever a row in it would carry."""
    return result is not REFUSED and bool(result)


ROW_FREE_CELLS = [
    pytest.param(method, cell, id=f"{method}-{cell}")
    for method in sorted(ROW_FREE)
    for cell in sorted(_calls(None, None, None)[method])
]


@pytest.mark.control(reason="a row-free result names no root before the change and after")
@pytest.mark.parametrize(("method", "cell"), ROW_FREE_CELLS)
def test_a_row_free_result_names_no_kb_root(services, method, cell) -> None:
    from pyrite.services.acting import local_process

    call = _calls(*services)[method][cell]
    with local_process(False):
        _result, got = _answer(call)
    assert MARKER not in got, f"{method} on {cell}: {got[:300]}"


@pytest.mark.control(reason="the world's own check: the regime the row-free cells need")
def test_every_row_free_method_answers_on_two_types_of_a_kb_whose_rows_carry_file_path(
    world, tmp_path
) -> None:
    """The KB's rows carry the file's absolute path (so a raw row in any
    result would name the root) and the KB holds every type. Each ROW_FREE
    method answers, with a result or a named refusal, on at least two entry
    types where it takes an entry (a cell per type), and gives a real,
    non-empty result in at least one cell: a method that only refuses, or
    only answers empty, has shown nothing."""
    from pyrite.services.acting import local_process

    for kind, entry_id in TYPED_ENTRIES.items():
        row = world.db.get_entry(entry_id, "k")
        assert row["entry_type"] == kind, row
        assert MARKER in row["file_path"] and Path(row["file_path"]).is_absolute(), row

    assert set(_calls(None, None, None)) == set(ROW_FREE)
    unshown = []
    for method in sorted(ROW_FREE):
        # A world per method. Its cells name different entries, so they
        # share it: the deletes and claims each touch their own entry.
        with _built_world(tmp_path / method) as own:
            cells = _calls(*_services_of(own))[method]
            with local_process(False):
                results = {cell: _answer(call)[0] for cell, call in cells.items()}
        answered = [c for c in results if c != "kb"]
        if "kb" not in results and len(answered) < 2:
            unshown.append(f"{method}: answered on {answered}")
        if not any(_real(r) for r in results.values()):
            unshown.append(f"{method}: no real result in {sorted(results)}")
    assert not unshown, unshown


def test_a_delete_result_is_the_backlinks_and_the_kb_relative_links_left(services, world):
    """``delete_entry``'s result is what its ROW_FREE reason says: each
    backlink's id, kb_name and relation, and the in-KB file links to the
    removed file, KB-relative; no root, for a network caller."""
    from pyrite.services.acting import local_process

    k, _s, _t = services
    kb_root = Path(world.config.get_kb("k").path)
    (kb_root / "notes" / "b-alias.md").symlink_to("b.md")
    with local_process(False):
        result = k.delete_entry("b", "k", readable_kbs=None)
    assert result.deleted
    assert sorted(result.inbound_links, key=lambda link: link["id"]) == [
        {"id": "a", "kb_name": "k", "relation": "wikilink"},
        {"id": "t2", "kb_name": "k", "relation": "wikilink"},
    ], result.inbound_links
    # The link and the file it points at, each named from the KB root.
    assert result.links_left == [{"path": "notes/b-alias.md", "target": "notes/b.md"}], result
    assert MARKER not in json.dumps(result.as_dict())


#: A segment of the worktree's path only (``WorktreeService``: the user's
#: worktrees live beside the repository, under this folder).
OVERLAY_MARKER = ".pyrite-worktrees"
#: The KBService row-free reads a signed-in user's REST reads make through
#: the overlay (``WorktreeResolver.get_read_service``).
OVERLAY_READS = sorted(
    m
    for m in ROW_FREE
    if m.startswith("KBService.") and m.split(".")[1] not in ("claim_entry", "delete_entry")
)


def test_a_row_free_read_through_a_worktree_overlay_names_no_worktree(tmp_path) -> None:
    """Through a user's worktree overlay, whose rows name files in the
    worktree (outside the KB root), each row-free read's result names no
    part of the worktree's path, for a network caller."""
    import subprocess

    from pyrite.config import PyriteConfig, Settings
    from pyrite.server.worktree_resolver import WorktreeResolver
    from pyrite.services.acting import local_process
    from pyrite.services.kb_service import KBService
    from pyrite.services.write_target import change_set_target
    from pyrite.storage.database import PyriteDB
    from pyrite.storage.index import IndexManager
    from tests.test_worktree_service import _clean_git_env, _init_git_repo

    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    kb_path = repo / "kb"
    _write_kb(kb_path)
    for cmd in (["git", "add", "."], ["git", "commit", "-qm", "kb"]):
        subprocess.run(
            cmd, cwd=repo, env=_clean_git_env(), check=True, capture_output=True, timeout=120
        )
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="k", path=kb_path, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    db = PyriteDB(config.settings.index_path)
    cache: dict = {}
    try:
        IndexManager(db, config).index_all()
        writer = KBService(*change_set_target(config, db, 7, "k", diff_cache=cache, username="ann"))
        for entry_id in ("a", "t1", "ev"):  # three types, each changed in the worktree
            writer.update(entry_id, "k", {"body": f"Ann's {entry_id}, see [[b]]."})
        read = WorktreeResolver(config, db, cache).get_read_service(
            "k", {"id": 7, "username": "ann"}
        )
        rows = [read.db.get_entry(i, "k") for i in ("a", "t1", "ev")]
        assert all(OVERLAY_MARKER in r["file_path"] for r in rows), rows
        cells = _calls(read, None, None)
        leaked, unshown = [], []
        for method in OVERLAY_READS:
            results = []
            for cell, call in cells[method].items():
                with local_process(False):
                    result, got = _answer(call)
                results.append(result)
                if OVERLAY_MARKER in got or str(repo) in got:
                    leaked.append(f"{method} on {cell}: {got[:200]}")
            if not any(_real(r) for r in results):
                unshown.append(method)
    finally:
        db.close()
    assert OVERLAY_READS and not leaked, leaked
    assert not unshown, f"overlay reads with no real result (nothing shown): {unshown}"


def test_search_and_kb_stats_leave_placed(services) -> None:
    """The two service results that carried a server location out raw: a
    search's rows and a KB's stats. A network caller is given the entry's
    KB-relative path and no KB root; the local process keeps both."""
    from pyrite.services.acting import local_process

    k, s, _t = services
    rows = s.search("A", kb_name="k", mode="keyword")
    assert [r["file_path"] for r in rows if r["id"] == "a"] == ["notes/a.md"], rows
    stats = k.get_kb_stats("k")
    assert stats and "path" not in stats, stats
    with local_process(True):
        local_rows = s.search("A", kb_name="k", mode="keyword")
        local_stats = k.get_kb_stats("k")
    assert MARKER in next(r["file_path"] for r in local_rows if r["id"] == "a")
    assert MARKER in local_stats["path"]
