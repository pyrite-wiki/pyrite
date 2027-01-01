"""No write path changes or removes an existing entry file around the holder rule.

The holder rule (``pyrite/services/task_holder_rule.py``) is judged in one
place per kind of write: ``KBService._update``, on the bytes each update
replaces, and ``KBRepository.delete``, on the bytes of each file a removal
deletes (with the judge ``KBService.delete_entry`` passes it). That holds only
if every publish of an existing entry file's bytes is ``_update``, every
removal is ``KBRepository.delete``, or the write touches nothing the rule
governs. This walks every module in ``pyrite/`` and the extensions for calls
of the entry publishers and removers and sorts each caller:

- ``publish_entry_text`` replaces an existing file's bytes: ``_update`` is the
  guarded one; every other caller is classified here, by hand, with the reason
  it cannot complete, park or reassign a held task;
- ``create_entry_text`` publishes only where nothing is (a create refuses an
  existing id) or the bytes ``_update`` already judged (its templated move);
- ``move_entry_text`` moves a file to a new path with new bytes, classified
  like ``publish_entry_text``;
- ``remove_entry_files`` removes judged entry files, compared and removed
  under the momentary lock: ``KBRepository.delete`` is the guarded caller;
  every other caller is classified here, by hand.

The followed names are every writer the module has:
``test_every_writer_in_the_entry_writer_is_followed`` reads
``pyrite/storage/entry_writer.py`` and fails on any function in it that
writes, moves or removes a file (a ``KBFiles`` call other than a read, or an
``os``/``shutil`` removal or rename) and is not followed here, so a new
remover or publisher added there is seen without anyone listing it first.

Every name the walk follows is imported from ``pyrite.storage.entry_writer``
and nowhere else (``test_every_followed_name_is_imported_from_the_writer``),
so a name re-exported through another module is refused rather than followed;
a call through a module attribute (``entry_writer.remove_entry_files``, or the
same name on any module) is seen by its name.

Limit: a removal that calls neither remover is not followed. The
one known is ``DocumentManager._remove_old_file`` (``KBFiles.unlink`` or
``git rm``): the old name of a templated move, called from
``KBService._templated_move`` only after ``_update`` has judged and published
the moved text at its new path. It retires no task (the judged bytes go on
at the target), so the holder rule does not apply; it has no compare, so a
write landing on the old name between the publish and the unlink is lost (a
lost update, not a removal around the rule).
Raw unlinks of other files are classified by
``tests/test_kb_writes_stay_inside_the_root.py``, not here.

Every other writer of bytes is classified by
``tests/test_entry_file_writers_are_one_function.py``; of those, only the id
pin writes an existing entry file, and it adds the ``id:`` line alone.

A new caller in neither list fails ``test_every_entry_publisher_is_classified``;
``test_a_planted_publisher_is_found`` shows the walk finds one, and
``test_a_planted_publisher_under_another_name_is_found`` one called through an
import alias or an assigned name.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
ROOTS = [REPO / "pyrite", *sorted((REPO / "extensions").glob("*/src"))]

#: The publishers of an entry file's bytes (``pyrite/storage/entry_writer.py``).
PUBLISHERS = ("publish_entry_text", "create_entry_text", "move_entry_text")

#: The removers of an entry file (``pyrite/storage/entry_writer.py``).
REMOVERS = ("remove_entry_files",)

#: Every name the walk follows.
FOLLOWED = (*PUBLISHERS, *REMOVERS)

#: The one module the followed names are imported from.
WRITER_MODULE = "pyrite.storage.entry_writer"

#: The one guarded update: the holder rule is judged here, on every attempt.
GUARDED: dict[tuple[str, str, str], str] = {
    (
        "pyrite/services/kb_service.py",
        "KBService._update",
        "publish_entry_text",
    ): "the one update; judges the holder rule on the bytes it replaces",
    (
        "pyrite/storage/repository.py",
        "KBRepository.delete",
        "remove_entry_files",
    ): "the one removal; judges every file it would remove with the judge "
    "KBService.delete_entry passes (the holder rule's removal check), before the first goes, "
    "then removes them only if each still holds the bytes judged, under one momentary lock",
}

#: Every other publisher call, with why it cannot change what the rule governs.
CLASSIFIED: dict[tuple[str, str, str], str] = {
    (
        "pyrite/services/kb_meta_convert.py",
        "execute",
        "publish_entry_text",
    ): "operator only (no network route: `pyrite kb meta move` / `inline`, #2571); moves "
    "declared meta, which never includes status, assignee, assigned_at or lifecycle "
    "(ADR-0055 never-meta keys), so it cannot complete, park or reassign a task",
    (
        "pyrite/services/link_qualify_service.py",
        "apply",
        "publish_entry_text",
    ): "operator only (no network route: `pyrite links qualify`, #2607); inserts a KB "
    "prefix or a `kb:` key into links, and touches no other field",
    (
        "pyrite/storage/repository.py",
        "KBRepository.rename",
        "publish_entry_text",
    ): "operator only (no network route: `pyrite rename`); sets the renamed entry's "
    "`id` (and `updated_at`) only",
    (
        "pyrite/storage/repository.py",
        "KBRepository._publish_rewrite",
        "publish_entry_text",
    ): "operator only (no network route: reached from `pyrite rename` alone); a link "
    "rewrite, `[[old]]` becomes `[[new]]` in a linking file",
    (
        "pyrite/services/schema_service.py",
        "SchemaService.migrate_entries",
        "publish_entry_text",
    ): "operator only (no network route: `pyrite schema migrate`); the schema-version migration",
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "publish_entry_text",
    ): "local only (`pyrite sw migrate-standards`): rewrites `type: standard` entries, "
    "never a task",
    (
        "extensions/software-kb/src/pyrite_software_kb/cli.py",
        "sw_migrate_standards",
        "move_entry_text",
    ): "local only (`pyrite sw migrate-standards`): moves `type: standard` entries, never a task",
    (
        "pyrite/services/kb_service.py",
        "KBService._templated_move",
        "create_entry_text",
    ): "moves the text `_update` has just judged and published to its templated path",
    (
        "pyrite/storage/repository.py",
        "KBRepository.save",
        "create_entry_text",
    ): (
        "a create: publishes only where no file is (EntryExistsError otherwise); "
        "bulk create and import (MCP kb_bulk_create, CLI import, REST "
        "POST /api/entries/import, all through KBService.bulk_create_entries) "
        "reach files only here, so they never write an existing task file "
        "(tests/test_bulk_create_no_overwrite.py, a held task's id on each surface)"
    ),
}


class _Walker(ast.NodeVisitor):
    def __init__(self, aliases: dict[str, str]) -> None:
        self.stack: list[str] = []
        self.found: list[tuple[str, str]] = []
        self.aliases = aliases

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
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else None
        )
        name = self.aliases.get(name, name) if isinstance(func, ast.Name) else name
        if name in FOLLOWED:
            self.found.append((".".join(self.stack) or "<module>", name))
        self.generic_visit(node)


def _aliases(tree: ast.AST) -> dict[str, str]:
    """Other names a module gives a publisher: ``from ... import
    publish_entry_text as pub`` and ``pub = publish_entry_text``, anywhere in
    the module. (A module alias, ``entry_writer.publish_entry_text``, is an
    attribute call the walk already sees by its name.)"""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in FOLLOWED and alias.asname:
                    aliases[alias.asname] = alias.name
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Name | ast.Attribute):
            value = node.value
            target = value.id if isinstance(value, ast.Name) else value.attr
            if target in FOLLOWED:
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        aliases[t.id] = target
    return aliases


def _callers_in(source: str, rel: str) -> set[tuple[str, str, str]]:
    tree = ast.parse(source, filename=rel)
    walker = _Walker(_aliases(tree))
    walker.visit(tree)
    return {(rel, function, name) for function, name in walker.found}


def _modules():
    """(source, repo-relative path) of every module the walk reads."""
    for root in ROOTS:
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts or "tests" in path.parts:
                continue
            rel = str(path.relative_to(REPO))
            if rel == "pyrite/storage/entry_writer.py":
                continue  # the publishers and removers themselves
            yield path.read_text(encoding="utf-8"), rel


def _callers() -> set[tuple[str, str, str]]:
    sites: set[tuple[str, str, str]] = set()
    for source, rel in _modules():
        sites |= _callers_in(source, rel)
    return sites


def _package_of(rel: str) -> list[str]:
    """The dotted package a repo-relative module path is in: ``pyrite/...``
    from the repo root, an extension's from its ``src/``."""
    parts = Path(rel).with_suffix("").parts
    if parts[0] == "extensions":
        parts = parts[parts.index("src") + 1 :]
    return list(parts[:-1])  # a module's package; an __init__'s is its own folder


def _foreign_imports(source: str, rel: str) -> list[tuple[str, str, str]]:
    """``from X import <followed name>`` where X is not the writer module:
    (module path, X as written, name). A relative X is resolved against the
    module's own package."""
    out: list[tuple[str, str, str]] = []
    for node in ast.walk(ast.parse(source, filename=rel)):
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.level:
            package = _package_of(rel)
            base = package[: len(package) - (node.level - 1)] if node.level > 1 else package
            origin = ".".join([*base, *([node.module] if node.module else [])])
        else:
            origin = node.module or ""
        for alias in node.names:
            if alias.name in FOLLOWED and origin != WRITER_MODULE:
                written = "." * node.level + (node.module or "")
                out.append((rel, written, alias.name))
    return out


def _unclassified(sites: set[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    return sorted(sites - set(GUARDED) - set(CLASSIFIED))


@pytest.mark.control(reason="a ratchet over the publishers: it guards the next one added")
def test_every_entry_publisher_is_classified() -> None:
    sites = _callers()
    assert set(GUARDED) <= sites, "the guarded update no longer publishes; the walk is broken"
    unclassified = _unclassified(sites)
    assert not unclassified, (
        "an entry file is published around KBService._update, where the holder rule is "
        "judged; route it through the update or classify it here with the reason it "
        "cannot complete, park or reassign a held task:\n"
        + "\n".join(f"  {m}: {f} -> {n}" for m, f, n in unclassified)
    )


@pytest.mark.control(reason="a ratchet over the publishers: it guards the next one added")
def test_no_classified_publisher_is_stale() -> None:
    gone = sorted(set(CLASSIFIED) - _callers())
    assert not gone, f"no longer a caller; delete its line: {gone}"


@pytest.mark.control(reason="a ratchet over the publishers: it guards the next one added")
@pytest.mark.parametrize(
    ("planted", "name"),
    [
        (
            "from pyrite.storage.entry_writer import publish_entry_text\n"
            "class TaskService:\n"
            "    def finish_quietly(self, path, text, raw, root):\n"
            "        publish_entry_text(path, text, expect=raw, root=root)\n",
            "publish_entry_text",
        ),
        (
            "from pyrite.storage.entry_writer import remove_entry_files\n"
            "class TaskService:\n"
            "    def finish_quietly(self, path, state, root):\n"
            "        remove_entry_files([(path, state)], root=root)\n",
            "remove_entry_files",
        ),
    ],
    ids=["publisher", "remover"],
)
def test_a_planted_publisher_is_found(planted, name) -> None:
    """A violation planted in a module's source is reported, so the walk
    above can fail: a service that publishes or removes a task's file on its
    own."""
    sites = _callers_in(planted, "pyrite/services/task_service.py")
    assert _unclassified(sites) == [
        ("pyrite/services/task_service.py", "TaskService.finish_quietly", name)
    ]


@pytest.mark.control(reason="a ratchet over the imports: it guards the next one added")
def test_every_followed_name_is_imported_from_the_writer() -> None:
    """A publisher or remover is imported from ``pyrite.storage.entry_writer``
    only. A name re-exported through another module would be called under a
    name the walk follows but from a module it does not check; refusing the
    import replaces following the re-export."""
    foreign = [f for source, rel in _modules() for f in _foreign_imports(source, rel)]
    assert not foreign, (
        f"import these from {WRITER_MODULE}, never through another module:\n"
        + "\n".join(f"  {m}: from {x} import {n}" for m, x, n in foreign)
    )


@pytest.mark.control(reason="a ratchet over the imports: it guards the next one added")
@pytest.mark.parametrize(
    ("planted", "rel", "want"),
    [
        (
            "from pyrite.storage.repository import remove_entry_files\n",
            "pyrite/services/task_service.py",
            [
                (
                    "pyrite/services/task_service.py",
                    "pyrite.storage.repository",
                    "remove_entry_files",
                )
            ],
        ),
        (
            "from .repository import remove_entry_files as rm\n",
            "pyrite/storage/document_manager.py",
            [("pyrite/storage/document_manager.py", ".repository", "remove_entry_files")],
        ),
        (
            "from ..storage.document_manager import publish_entry_text\n",
            "pyrite/services/task_service.py",
            [
                (
                    "pyrite/services/task_service.py",
                    "..storage.document_manager",
                    "publish_entry_text",
                )
            ],
        ),
        ("from .entry_writer import remove_entry_files\n", "pyrite/storage/repository.py", []),
        (
            "from ..storage.entry_writer import remove_entry_files\n",
            "pyrite/services/kb_service.py",
            [],
        ),
        (
            "from pyrite.storage.entry_writer import remove_entry_files\n",
            "extensions/software-kb/src/pyrite_software_kb/cli.py",
            [],
        ),
    ],
    ids=[
        "remover-re-exported",
        "remover-relative-re-export",
        "publisher-re-exported",
        "relative-writer",
        "parent-relative-writer",
        "extension-writer",
    ],
)
def test_a_followed_name_imported_from_elsewhere_is_found(planted, rel, want) -> None:
    assert _foreign_imports(planted, rel) == want


#: ``KBFiles`` methods that only read: a call of any other is a write, a move
#: or a removal.
KBFILES_READS = frozenset({"read_bytes", "removal_state", "present"})
#: ``os`` and ``shutil`` calls that remove, rename or replace a file.
OS_WRITES = frozenset({"unlink", "remove", "rename", "replace", "rmdir", "rmtree", "move"})


def _writers_in_the_entry_writer(source: str) -> set[str]:
    """The top-level functions of the entry writer's source that write, move
    or remove a file: a call of a ``KBFiles`` method other than a read, on
    ``KBFiles(...)`` or on a name assigned from it, or an ``os``/``shutil``
    removal or rename."""
    writers: set[str] = set()
    for fn in ast.parse(source).body:
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue

        def is_kbfiles(node: ast.expr, names: set[str]) -> bool:
            return (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "KBFiles"
            ) or (isinstance(node, ast.Name) and node.id in names)

        names: set[str] = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and is_kbfiles(node.value, set()):
                names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        for node in ast.walk(fn):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            func = node.func
            if is_kbfiles(func.value, names) and func.attr not in KBFILES_READS:
                writers.add(fn.name)
            elif (
                isinstance(func.value, ast.Name)
                and func.value.id in ("os", "shutil")
                and func.attr in OS_WRITES
            ):
                writers.add(fn.name)
    return writers


@pytest.mark.control(reason="a ratchet over the writer module: it guards the next writer added")
def test_every_writer_in_the_entry_writer_is_followed() -> None:
    """Every function in ``pyrite/storage/entry_writer.py`` that writes,
    moves or removes a file is a name this walk follows, and every followed
    name is still such a function there: a remover or publisher added to the
    module is seen without being listed by hand first."""
    source = (REPO / "pyrite" / "storage" / "entry_writer.py").read_text(encoding="utf-8")
    writers = _writers_in_the_entry_writer(source)
    assert writers == set(FOLLOWED), (
        f"not followed: {sorted(writers - set(FOLLOWED))}; "
        f"followed but no longer a writer: {sorted(set(FOLLOWED) - writers)}"
    )


@pytest.mark.control(reason="a ratchet over the writer module: it guards the next writer added")
@pytest.mark.parametrize(
    ("planted", "name"),
    [
        (
            "def drop_entry_file(path, *, root):\n    KBFiles(root).unlink(path)\n",
            "drop_entry_file",
        ),
        (
            "def drop_entry_file(path, *, root):\n"
            "    files = KBFiles(root)\n"
            "    files.unlink(path, missing_ok=True)\n",
            "drop_entry_file",
        ),
        ("def drop_entry_file(path):\n    os.unlink(path)\n", "drop_entry_file"),
        (
            "def put_entry_text(path, text, *, root):\n"
            "    return KBFiles(root).write_bytes(path, text.encode())\n",
            "put_entry_text",
        ),
    ],
    ids=["kbfiles-unlink", "kbfiles-through-a-name", "os-unlink", "kbfiles-write"],
)
def test_a_writer_planted_in_the_entry_writer_is_found(planted, name) -> None:
    """A new remover or publisher in the writer module, however it reaches
    the file, is found and is not followed until it is listed; a reader is
    not a writer."""
    source = planted + "def peek(path, *, root):\n    return KBFiles(root).read_bytes(path)\n"
    writers = _writers_in_the_entry_writer(source)
    assert writers == {name}, writers
    assert name not in FOLLOWED


@pytest.mark.control(reason="a ratchet over the publishers: it guards the next one added")
@pytest.mark.parametrize(
    "planted",
    [
        "from pyrite.storage.entry_writer import publish_entry_text as pub\n"
        "class TaskService:\n"
        "    def finish_quietly(self, path, text, raw, root):\n"
        "        pub(path, text, expect=raw, root=root)\n",
        "from pyrite.storage import entry_writer\n"
        "class TaskService:\n"
        "    def finish_quietly(self, path, text, raw, root):\n"
        "        pub = entry_writer.publish_entry_text\n"
        "        pub(path, text, expect=raw, root=root)\n",
        "import pyrite.storage.entry_writer as ew\n"
        "class TaskService:\n"
        "    def finish_quietly(self, path, text, raw, root):\n"
        "        ew.publish_entry_text(path, text, expect=raw, root=root)\n",
    ],
    ids=["import-as", "assigned-name", "module-alias"],
)
def test_a_planted_publisher_under_another_name_is_found(planted) -> None:
    sites = _callers_in(planted, "pyrite/services/task_service.py")
    assert _unclassified(sites) == [
        ("pyrite/services/task_service.py", "TaskService.finish_quietly", "publish_entry_text")
    ]
