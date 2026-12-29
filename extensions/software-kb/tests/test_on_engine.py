"""software-kb's reads on the engine interface, held to the ones on the database.

Both are asked about one index over two KBs, for a caller who reads both, one,
the other, or none. Where the answers differ on purpose, ``DIFFERENCES`` says
how and why, and nothing else may differ.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from pyrite_software_kb import on_engine
from pyrite_software_kb.on_engine import VIEWS, SoftwareKBOnEngine
from pyrite_software_kb.plugin import SoftwareKBPlugin

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.engine import Caller
from pyrite.engine.host import Host
from pyrite.engine.native import NativeEngine
from pyrite.exceptions import (
    EntryNotFoundError,
    KBNotFoundError,
    ValidationError,
)
from pyrite.plugins.context import PluginContext
from pyrite.services.rubric_checkers import NAMED_CHECKERS
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager
from pyrite.utils.yaml import dump_yaml

READ = frozenset({"read"})
#: In the title and body of everything in the KB one caller may not read.
HUSH = "Hush"
DATES = {"adr-0001": "2026-01-05", "adr-0002": "2026-02-05", "adr-9": "2026-03-05"}


def _link(target, relation, kb=None):
    return {"target": target, "relation": relation, **({"kb": kb} if kb else {})}


def _item(entry_id, *links, **fields):
    return (entry_id, "backlog_item", {"links": list(links), **fields} if links else fields)


OPEN = [
    (
        "adr-0002",
        "adr",
        {
            "adr_number": 2,
            "status": "accepted",
            "date": DATES["adr-0002"],
            "links": [_link("adr-0001", "supersedes"), _link("i-wip", "tracks")],
        },
    ),
    (
        "adr-0001",
        "adr",
        {
            "adr_number": 1,
            "status": "superseded",
            "date": DATES["adr-0001"],
            "links": [_link("adr-0002", "superseded_by")],
        },
    ),
    ("adr-none", "adr", {"links": [_link("adr-9", "amends", "secret")]}),
    (
        "c-core",
        "component",
        {
            "kind": "module",
            "path": "pyrite/core.py",
            "owner": "core",
            "links": [_link("adr-0001", "implements"), _link("adr-9", "implements", "secret")],
        },
    ),
    ("c-web", "component", {"kind": "service", "path": "web/app.ts"}),
    ("c-bare", "component", {}),
    ("std", "standard", {"category": "coding", "enforced": True}),
    (
        "val",
        "programmatic_validation",
        {"category": "testing", "check_command": "pytest", "pass_criteria": "exit 0"},
    ),
    ("con", "development_convention", {"category": "coding"}),
    ("con-bare", "development_convention", {}),
    ("note", "note", {}),
    (
        "log",
        "work_log",
        {
            "item_id": "i-wip",
            "date": "2026-04-01",
            "decisions": "Kept it.",
            "links": [_link("i-wip", "session_for")],
        },
    ),
    (
        "m-open",
        "milestone",
        {
            "links": [
                _link("i-done", "tracks"),
                _link("i-wip", "tracks"),
                _link("i-wip", "related_to"),
                _link("adr-0001", "tracks"),
                _link("s-done", "tracks", "secret"),
            ]
        },
    ),
    ("m-closed", "milestone", {"status": "closed"}),
    _item(
        "epic",
        _link("i-done", "has_subtask"),
        _link("s-done", "has_subtask", "secret"),
        kind="epic",
        status="in_progress",
        priority="high",
        effort="XL",
    ),
    _item("epic-empty", kind="epic", status="proposed", effort="XL"),
    _item("i-done", kind="bug", status="done", priority="low", effort="S"),
    _item(
        "i-wip",
        _link("epic", "subtask_of"),
        _link("c-core", "affects"),
        _link("val", "related_to"),
        _link("con", "related_to"),
        _link("nowhere", "related_to"),
        _link("s-adr", "tracks", "secret"),
        kind="feature",
        status="in_progress",
        priority="high",
        effort="M",
        assignee="ann",
    ),
    _item("i-old", _link("epic", "subtask_of"), status="done", lifecycle="archived"),
    _item("i-bare"),
    _item("i-odd", kind="bug", priority="urgent"),
    _item("i-planned", kind="chore", status="planned"),
    _item("i-superseded", kind="chore", status="superseded"),
    _item("i-wont", kind="chore", status="wont_do"),
    _item(
        "i-review",
        kind="bug",
        status="review",
        priority="high",
        assignee="bob",
        updated_at="2026-05-02",
    ),
    _item("i-review-first", kind="bug", status="review", updated_at="2026-05-01"),
    _item("i-review-new", kind="bug", status="review", updated_at="2026-05-03"),
    # Accepted, and what each waits for. The first that nothing holds up wins.
    _item("a-open", _link("i-wip", "blocked_by"), status="accepted", priority="critical"),
    _item("a-note", _link("note", "blocked_by"), status="accepted", priority="critical"),
    _item("a-gone", _link("nowhere", "blocked_by"), status="accepted", priority="critical"),
    _item(
        "a-superseded", _link("i-superseded", "blocked_by"), status="accepted", priority="critical"
    ),
    _item(
        "a-secret",
        _link("s-done", "blocked_by", "secret"),
        status="accepted",
        priority="critical",
        rank=3,
        kind="bug",
    ),
    _item("a-held", status="accepted", priority="critical", rank=1),
    _item("a-holder", _link("a-held", "blocks"), status="planned"),
    _item(
        "a-free",
        _link("i-done", "blocked_by"),
        _link("c-core", "affects"),
        _link("adr-0002", "tracks"),
        status="accepted",
        priority="high",
        rank=200,
        effort="S",
    ),
    _item("a-sooner", status="accepted", priority="high", rank=100, effort="XL"),
    _item("a-late", status="accepted", priority="high", effort="XL", tags=["x"]),
]
SECRET = [
    (
        "adr-9",
        "adr",
        {
            "adr_number": 9,
            "status": "accepted",
            "date": DATES["adr-9"],
            "links": [_link("adr-0002", "amends", "open")],
        },
    ),
    ("s-adr", "adr", {}),
    (
        "s-comp",
        "component",
        {
            "path": "pyrite/hidden.py",
            "links": [
                _link("i-wip", "affected_by", "open"),
                _link("adr-none", "implements", "open"),
            ],
        },
    ),
    ("m-secret", "milestone", {"links": [_link("i-done", "tracks", "open")]}),
    _item("s-done", kind="bug", status="done"),
    _item("s-sub", _link("epic", "subtask_of", "open"), kind="bug", status="proposed"),
    _item("s-blocks", _link("a-sooner", "blocks", "open"), status="in_progress"),
    _item("s-review", status="review"),
    _item("s-free", status="accepted", priority="critical", rank=9),
    _item("i-bare", status="accepted"),
]
BOARD = {
    "lanes": [
        {"name": "Now", "statuses": ["in_progress", "review"], "wip_limit": 2},
        {"name": "Later", "statuses": ["planned", "accepted"]},
        {"name": "Nothing", "statuses": []},
    ],
    "wip_policy": "enforce",
    "gates": {
        "in_progress": {
            "policy": "enforce",
            "criteria": [
                {"text": "why", "checker": "body_has_section", "params": {"heading": "Why"}},
                {"text": "tags", "checker": "has_tags", "hint": "Tag it"},
                {"text": "links", "checker": "has_outlinks"},
                {"text": "parent", "checker": "orphan_backlog_item"},
                {"text": "priority", "checker": "priority_present"},
                {"text": "free", "checker": "no_open_blockers", "hint": "Unblock it"},
                {"text": "size", "type": "judgment"},
            ],
        }
    },
}


def _build(root: Path, board=None):
    """Written in the order of ``created_at``: components, standards, validations,
    conventions and lanes come today in the index's own order, which no one
    promised; the views say *created*, and here the two agree."""
    kbs = []
    for hour, (name, entries) in enumerate((("open", OPEN), ("secret", SECRET))):
        path = root / name
        path.mkdir(parents=True)
        (path / "kb.yaml").write_text(f"name: {name}\nkb_type: software\n")
        if board:
            (path / "board.yaml").write_text(dump_yaml(board))
        for number, (entry_id, kind, fields) in enumerate(entries):
            title = f"{HUSH if name == 'secret' else 'Title'} {entry_id}"
            when = f"2026-01-01T{hour:02d}:{number:02d}:00+00:00"
            front = {"id": entry_id, "type": kind, "title": title}
            front |= {"created_at": when, "updated_at": when, **fields}
            body = f"{title}. " + ("## Why\n\n" if number % 2 else "\n") + "word " * (number * 5)
            text = f"---\n{dump_yaml(front).strip()}\n---\n\n{body}\n"
            (path / f"{number:02d}-{entry_id}.md").write_text(text)
        kbs.append(KBConfig(name=name, path=path, kb_type="software"))
    config = PyriteConfig(
        knowledge_bases=kbs, settings=Settings(index_path=root / "index.db", auto_embed=False)
    )
    db = PyriteDB(root / "index.db")
    IndexManager(db, config).index_all()
    return config, db


class Both:
    """The two implementations over one index."""

    def __init__(self, config, db):
        self.config, self.db = config, db
        self.stamps: dict[str, str] = {}  # when the table says, and the ledger
        self.old = SoftwareKBPlugin()
        self.old.set_context(PluginContext(config=config, db=db))
        self.plugin = SoftwareKBOnEngine(self.board, NAMED_CHECKERS)
        self.host = Host(NativeEngine(config, db, plugins=False))

    def board(self, kb):
        asked = {"readable_kbs": None, "unnamed_gives_defaults": True}
        return self.old._board_config(self.db, kb, **asked)

    def was(self, tool, reads, **arguments):
        return getattr(self.old, f"_mcp_{tool.removeprefix('sw_')}")(
            arguments, readable_kbs=set(reads)
        )

    def now(self, tool, reads, **arguments):
        """As ``Host.tool`` runs it, which cannot itself pass the argument
        ``name`` that ``sw_component`` takes: its own parameter has the word."""
        caller = Caller(acting="user:ann", grants=dict.fromkeys(reads, READ))
        kb = arguments.get("kb_name") or ""
        call = self.host.call(caller, self.plugin, kb=kb, operation=tool)
        return self.plugin.get_mcp_tools("read")[tool]["handler"](call, **arguments)

    def review(self, kb, entry_id, result, note):
        """One review where each implementation looks for it."""
        row = self.db.create_review(entry_id, kb, "", "user:cat", "agent", result, note)
        record = {"author": "user:cat", "kind": "review", "target": "entry", "note": note}
        record |= {"value_hash": "sha256:" + "0" * 64, "data": {"result": result}}
        session = self.host.session(Caller.operator())
        session.call("meta.append", kb=kb, id=entry_id, record=record)
        [*_, kept] = session.call("meta.read", kb=kb, id=entry_id)["records"]
        self.stamps[row["created_at"]] = kept["ts"]


@pytest.fixture(scope="module")
def plain(tmp_path_factory):
    config, db = _build(tmp_path_factory.mktemp("plain"))
    both = Both(config, db)
    both.review("open", "i-review", "changes_requested", "Again.")
    both.review("secret", "s-review", "changes_requested", f"{HUSH}.")
    yield both
    db.close()


@pytest.fixture(scope="module")
def custom(tmp_path_factory):
    config, db = _build(tmp_path_factory.mktemp("custom"), BOARD)
    yield Both(config, db)
    db.close()


@pytest.fixture(params=["plain", "custom"])
def both(request):
    return request.getfixturevalue(request.param)


# -- what differs, and why --------------------------------------------------------


def _adr_dates(was, both, reads):
    """``date`` is a column of the index, which today's handler never looks at: always ''."""
    for adr in was["adrs"]:
        assert adr["date"] == ""
        adr["date"] = DATES.get(adr["id"], "")


def _subtasks(was, both, reads):
    """``priority`` has the same slip: 'medium' whatever the file says. And within
    a status they come in the order of the links; the view says oldest first."""
    order = [entry_id for entry_id, _, _ in OPEN + SECRET]
    real = {entry_id: f.get("priority", "medium") for entry_id, _, f in OPEN + SECRET}
    for rows in was.get("by_status", {}).values():
        rows.sort(key=lambda row: order.index(row["id"]))
        for row in rows:
            assert row["priority"] == "medium"
            row["priority"] = real[row["id"]]


def _milestone_counts(was, both, reads):
    """An outlink's status is never read, so nothing is ever complete; and an item
    linked twice (`i-wip`) is two items. The algebra counts entries, once."""
    counts = {
        ("m-open", ("open", "secret")): (3, 2),
        ("m-open", ("open",)): (2, 1),
        ("m-secret", ("open", "secret")): (1, 1),
    }
    for row in was["milestones"]:
        assert row["completed_items"] == row["completion_pct"] == 0
        total, done = counts.get((row["id"], reads), (0, 0))
        row |= {"total_items": total, "completed_items": done}
        row["completion_pct"] = round(done / total * 100) if total else 0


def _review_times(was, both, reads):
    """A review is a ledger record and not a row of ``review``: stamped to the second."""
    for review in was.get("reviews", ()):
        review["created_at"] = both.stamps[review["created_at"]]


DIFFERENCES = {
    "sw_adrs": _adr_dates,
    "sw_epic_detail": _subtasks,
    "sw_milestones": _milestone_counts,
    "sw_context_for_item": _review_times,
}

READERS = [("open", "secret"), ("open",), ("secret",), ("other",)]
CALLS = [
    ("sw_adrs", {}),
    ("sw_adrs", {"status": "accepted"}),
    ("sw_adrs", {"limit": 2, "offset": 1}),
    ("sw_adrs", {"limit": None}),
    ("sw_component", {}),
    ("sw_component", {"path": "pyrite/"}),
    ("sw_component", {"name": "C-WEB"}),
    ("sw_component", {"path": "core", "name": "web", "limit": 1}),
    ("sw_standards", {}),
    ("sw_standards", {"category": "coding", "limit": 1, "offset": 1}),
    ("sw_validations", {}),
    ("sw_validations", {"category": "coding"}),
    ("sw_conventions", {}),
    ("sw_conventions", {"category": "coding"}),
    ("sw_backlog", {}),
    ("sw_backlog", {"sort": "rank"}),
    ("sw_backlog", {"sort": "created", "limit": 5, "offset": 3}),
    ("sw_backlog", {"status": "accepted", "sort": "rank", "limit": None}),
    ("sw_backlog", {"status": "proposed"}),
    ("sw_backlog", {"priority": "medium", "kind": "bug"}),
    ("sw_backlog", {"group_by": "epic"}),
    ("sw_epics", {}),
    ("sw_epics", {"status": "in_progress"}),
    ("sw_milestones", {}),
    ("sw_milestones", {"status": "open"}),
    ("sw_board", {}),
    ("sw_board", {"limit": 2}),
    ("sw_board", {"limit": None}),
    ("sw_review_queue", {}),
    ("sw_pull_next", {}),
]
OF_ONE_KB = [
    ("sw_backlog", {"epic": "epic"}),
    ("sw_epic_detail", {"epic_id": "epic"}),
    ("sw_epic_detail", {"epic_id": "epic-empty"}),
    ("sw_epic_detail", {"epic_id": "i-wip"}),
    ("sw_epic_detail", {"epic_id": "nowhere"}),
    ("sw_refine", {}),
    ("sw_refine", {"status": "accepted"}),
    ("sw_check_ready", {"item_id": "nowhere"}),
    *(("sw_check_ready", {"item_id": i}) for i in ("i-old", "a-held", "a-secret", "epic-empty")),
    ("sw_context_for_item", {"item_id": "nowhere"}),
    *(("sw_context_for_item", {"item_id": i}) for i in ("i-wip", "a-free", "i-review", "a-held")),
]


def _same(both, tool, reads, arguments):
    was, now = both.was(tool, reads, **arguments), both.now(tool, reads, **arguments)
    if tool in DIFFERENCES:
        DIFFERENCES[tool](was, both, reads)
    assert now == was
    if "secret" not in reads:
        assert HUSH not in json.dumps(now)


@pytest.mark.parametrize("reads", READERS, ids="+".join)
@pytest.mark.parametrize("tool,arguments", CALLS, ids=str)
def test_over_every_kb_the_caller_reads(both, tool, arguments, reads):
    _same(both, tool, reads, arguments)


@pytest.mark.parametrize("reads", READERS[:2], ids="+".join)
@pytest.mark.parametrize("tool,arguments", [*CALLS, *OF_ONE_KB], ids=str)
def test_of_one_kb(both, tool, arguments, reads):
    _same(both, tool, reads, {**arguments, "kb_name": "open"})


@pytest.mark.parametrize(
    "tool,arguments", [CALLS[0], CALLS[14], CALLS[25], *OF_ONE_KB[:6]], ids=str
)
def test_naming_a_kb_the_caller_cannot_read_is_refused(both, tool, arguments):
    """Today a handler answers with an empty result, and the dispatcher refuses
    before it runs. The engine refuses, in the same words as for a KB that is
    not there, whoever calls."""
    said = []
    for kb in ("secret", "nowhere"):
        with pytest.raises(KBNotFoundError) as refused:
            both.now(tool, ("open",), kb_name=kb, **arguments)
        said.append(str(refused.value).replace(kb, "KB"))
    assert said[0] == said[1]


def test_an_epic_is_found_in_the_one_kb_that_has_it(both):
    """Two KBs with the id are refused as today; the type of that refusal,
    ``AmbiguousEntryError``, is not in ``plugin_api``."""
    _same(both, "sw_backlog", ("open", "secret"), {"epic": "epic"})
    with pytest.raises(EntryNotFoundError, match="'nowhere' not found in any KB"):
        both.now("sw_backlog", ("open",), epic="nowhere")
    with pytest.raises(ValidationError, match="more than one KB: open, secret"):
        both.now("sw_backlog", ("open", "secret"), epic="i-bare")
    _same(both, "sw_backlog", ("open",), {"epic": "i-bare"})


def test_a_board_names_a_checker_that_must_be_there(custom):
    """A check nobody gave us never reads as passed."""
    boards = SoftwareKBOnEngine(lambda _: BOARD)
    with pytest.raises(ValidationError, match="body_has_section"):
        custom.host.tool(Caller.operator(), boards, "sw_refine", kb_name="open")


def test_the_algebras_blocked_is_not_todays(plain):
    """Why ``waits`` is code: to ``connective.blocked`` three of these are free."""
    ask = plain.host.session(Caller.operator()).call
    items = {"types": ["backlog_item"], "where": "connective.blocked"}
    algebra = {hit["id"] for hit in ask("index.query", **items)["hits"]}
    blocked = plain.was("sw_pull_next", ("open", "secret"))["blocked_items"]
    today = {row["id"] for row in blocked}
    assert algebra == {"a-open", "a-held", "a-sooner"}
    assert today - algebra == {"a-note", "a-gone", "a-superseded"}
    # And `kb` narrows the edges with the rows: who holds `a-sooner` is in `secret`.
    named = {hit["id"] for hit in ask("index.query", kb="open", **items)["hits"]}
    assert named == algebra - {"a-sooner"}


def test_a_table_longer_than_an_aggregate_is_read_in_halves(plain, monkeypatch):
    whole = plain.now("sw_backlog", ("open", "secret"), limit=None)
    monkeypatch.setattr("pyrite.protocols.compile.MAX_GROUPS", 7)
    assert plain.now("sw_backlog", ("open", "secret"), limit=None) == whole


def test_the_views_are_data_and_the_rest_imports_only_the_plugin_api():
    assert json.loads(json.dumps(VIEWS)) == VIEWS
    seen, todo = set(), [Path(on_engine.__file__)]
    while todo:
        path = todo.pop()
        tree = ast.parse(path.read_text())
        froms = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        seen |= {n.module for n in froms if not n.level}
        seen |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        todo += [path.parent / f"{n.module}.py" for n in froms if n.level]
    assert {name for name in seen if name.startswith("pyrite")} == {"pyrite.plugin_api"}


def test_the_slots_put_what_only_a_class_knew_in_the_tables(plain):
    """A log is found from its item by ``item_id`` alone, with no link written."""
    ask = plain.host.session(Caller.operator()).call
    logs = ask(
        "index.query",
        types=["work_log"],
        where="connective.links_to(open:i-wip, relation=parent) AND temporal.during(2026-04)",
    )
    assert [hit["id"] for hit in logs["hits"]] == ["log"]
    types = ask("kb.schema", kb="open")["types"]
    bound = {
        name: {s["protocol"] for s in t["slots"] if s["origin"] == "declared"}
        for name, t in types.items()
    }
    assert bound["backlog_item"] == {"statusable", "prioritizable", "assignable"}
    assert bound["adr"] == {"statusable", "temporal"}
    assert not any(t["findings"] for t in types.values())
