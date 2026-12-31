"""The north star's rules, each with a test that fails when code goes around it.

Rule 1 is watched while code runs: Python announces every file it opens and
every database it connects to, and SQLite every statement. One that comes with
no engine on the stack is code reaching round the line. The watcher is itself
tested: a tool that reads a file, writes one, or keeps a connection is caught.

Rules 2, 3, 7 and 8 are the vectors in ``conformance/`` (L2, O3, O4), rule 6 is
``test_host.py`` and ``test_plugin_contract_is_closed.py``. Rules 4 and 5 are here.
"""

from __future__ import annotations

import ast
import os
import re
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import event

from pyrite.config import KBConfig
from pyrite.engine import Caller, native
from pyrite.engine.host import Host
from pyrite.engine.surface import VARIABLE
from pyrite.plugins.registry import PluginRegistry
from pyrite.protocols.registry import DERIVED_TABLES
from tests._world import build_world
from tests.engine.test_surface import KB, SCRIPT

SOURCE = Path(__file__).resolve().parents[2]
BELOW = ("pyrite.engine.native", "pyrite.engine.fes")
#: Where the parts are put together. It opens the index because the list of
#: registered KBs is in it (LESSONS L21), and hands it to the engine. It may
#: connect; it may not read a file or run a statement of its own afterwards.
ROOT = "pyrite.cli.context"
FILES = {"open", "os.remove", "os.rename", "os.link", "os.truncate", "shutil.move"}


class Watch:
    """What happened to a KB file or a database, and whether an engine did it."""

    def __init__(self) -> None:
        self.root: str | None = None
        self.seen: list[tuple[str, str]] = []
        self.engine = 0

    def note(self, what: str, about: str) -> None:
        frame = sys._getframe(2)
        while frame is not None:
            name = frame.f_globals.get("__name__")
            if name in BELOW:
                self.engine += 1
                return
            if name == ROOT and what == "sqlite3.connect":
                return
            frame = frame.f_back
        self.seen.append((what, about))

    def hook(self, what: str, args: tuple) -> None:
        if self.root is None:
            return
        if what == "sqlite3.connect":
            self.note(what, str(args[0]))
        elif what in FILES and args and isinstance(args[0], str | os.PathLike):
            path = os.fspath(args[0])
            # The entry-file reader opens a name under an open folder, so a bare
            # name is one of ours too.
            if path.endswith(".md") and (path.startswith(self.root) or not os.path.isabs(path)):
                self.note(what, os.path.basename(path))


WATCH = Watch()
_hooked = False


@contextmanager
def watching(root: Path):
    global _hooked
    if not _hooked:  # an audit hook cannot be taken off, only told to look away
        sys.addaudithook(WATCH.hook)
        _hooked = True
    WATCH.seen, WATCH.engine, WATCH.root = [], 0, str(root)
    try:
        yield WATCH
    finally:
        WATCH.root = None


@pytest.fixture
def statements(monkeypatch):
    """Every statement on the engine's own connection is watched too."""
    made = native.NativeEngine.__init__

    def init(self, *args, **kwargs):
        made(self, *args, **kwargs)

        def said(sql):
            if WATCH.root:
                WATCH.note("sql", sql)

        self._db._raw_conn.set_trace_callback(said)
        # The session may be on a second connection of the same pool.
        event.listen(self._db.engine, "before_cursor_execute", lambda *a: said(a[2]))

    monkeypatch.setattr(native.NativeEngine, "__init__", init)


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "k"
    root.mkdir()
    (root / "kb.yaml").write_text(KB)
    kbs = [KBConfig(name="k", path=root, kb_type="generic")]
    made = build_world(tmp_path, kbs=kbs, settings={"auto_embed": False}, rest=False)
    yield made, root
    made.close()


def play(world) -> None:
    for line in SCRIPT:
        world.cli(*[a.replace("_[[", " [[").replace("]]_", "]] ") for a in line.split(" ")])


# -- 1. Nothing above the line touches a KB file or the index ---------------------


def test_1_the_core_commands_leave_files_and_index_to_the_engine(world, statements, monkeypatch):
    monkeypatch.setenv(VARIABLE, "native")
    with watching(world[1]) as watch:
        play(world[0])
    assert watch.seen == []
    assert watch.engine > 100  # it did look


def test_1_the_same_commands_without_the_line_are_caught(world, monkeypatch):
    monkeypatch.delenv(VARIABLE, raising=False)
    with watching(world[1]) as watch:
        play(world[0])
    assert {what for what, _ in watch.seen} >= {"open", "os.remove"}


class Sly:
    """A plugin that goes round the line, one way per tool."""

    name = "sly"
    kept: sqlite3.Connection | None = None
    root: Path

    def get_mcp_tools(self, tier):
        def reads(call, kb_name):
            return (self.root / "one.md").read_text()

        def writes(call, kb_name):
            (self.root / "new.md").write_text("---\nid: new\n---\n")

        def connects(call, kb_name):
            sqlite3.connect(self.root.parent / "index.db").close()

        def queries(call, kb_name):
            return self.kept.execute("SELECT count(*) FROM entry").fetchone()

        def asks(call, kb_name):
            return call.index.query(kb=kb_name)["total"]

        return {f.__name__: {"handler": f} for f in (reads, writes, connects, queries, asks)}


@pytest.mark.parametrize(
    ("tool", "caught"),
    [
        ("reads", ("open", "one.md")),
        ("writes", ("open", "new.md")),
        ("connects", ("sqlite3.connect", None)),
        ("queries", ("sql", "SELECT count(*) FROM entry")),
        ("asks", None),
    ],
)
def test_1_a_plugin_that_goes_round_the_line_is_caught(world, statements, tool, caught):
    made, root = world
    made.cli("create", "-k", "k", "-t", "paper", "--title", "One", "-b", "x", "-f", "pages=1")
    engine, plugin = native.NativeEngine(made.config, made.db), Sly()
    plugin.root, plugin.kept = root, made.db._raw_conn
    host = Host(engine, PluginRegistry())
    with watching(root) as watch:
        host.tool(Caller.operator(), plugin, tool, kb_name="k")
    if caught is None:
        assert watch.seen == [] and watch.engine
    else:
        assert [what for what, _ in watch.seen] == [caught[0]]
        assert caught[1] in (None, watch.seen[0][1])


# -- 4. Derived state is derived ---------------------------------------------------

#: When a row was indexed: not about the KB. ``created_at`` and ``updated_at``
#: ought to be derived and are not: a file that does not carry them gets the
#: moment of indexing, so a rebuild makes every entry new (#670, LESSONS L22).
NOT_CONTENT = {"indexed_at", "created_at", "updated_at"}


def derived(db) -> dict[str, list]:
    """Every row the index holds about the KB, but for numbers it gave out."""
    conn, out = db._raw_conn, {}
    for table in ("entry", "tag", "entry_tag", "link", "entry_ref", *DERIVED_TABLES):
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
        if not columns:
            continue
        kept = [c for c in columns if c not in NOT_CONTENT and not (c == "id" and table != "entry")]
        kept = [c for c in kept if c != "tag_id"]
        rows = conn.execute(f"SELECT {', '.join(kept)} FROM {table}").fetchall()
        out[table] = sorted((tuple(row) for row in rows), key=repr)
    return out


def test_4_after_writes_the_index_is_what_a_rebuild_makes(world):
    made, _ = world
    play(made)
    before = derived(made.db)
    assert made.cli("index", "build", "--force").exit_code == 0
    after = derived(made.db)
    assert before["entry"] and before.keys() == after.keys()
    for table, rows in before.items():
        assert rows == after[table], [
            (i, a, b)
            for one, two in zip(rows, after[table], strict=False)
            for i, (a, b) in enumerate(zip(one, two, strict=True))
            if a != b
        ][:5]


# -- 5. Protocols are the query capabilities: one syntax, one place ----------------


def queries_a_protocol_table(source: str) -> bool:
    named = re.compile(r"\b(" + "|".join(DERIVED_TABLES) + r")\b")
    texts = (n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant))
    return any(
        isinstance(t, str) and named.search(t) and re.search(r"(?i)\bfrom\b", t) for t in texts
    )


def test_5_only_the_protocols_and_the_store_name_their_tables():
    """A query on a protocol's table from anywhere else is a second query language."""
    assert queries_a_protocol_table("db.execute('SELECT entry_id FROM proto_edge')")
    home = ("pyrite/protocols/", "pyrite/storage/")
    found = []
    for path in [*SOURCE.glob("pyrite/**/*.py"), *SOURCE.glob("extensions/*/src/**/*.py")]:
        where = path.relative_to(SOURCE).as_posix()
        if where.startswith(home):
            continue
        if queries_a_protocol_table(path.read_text(encoding="utf-8")):
            found.append(where)
    assert found == []
