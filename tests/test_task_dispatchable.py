"""`task list --dispatchable`: the tasks a worker can take now, from one derived view (#1686).

The property (the groom of #1686, section 3): a task is dispatchable if and
only if its effective status (ADR-0045 decision 7) is ``open``, its index row
still has a file, it has no children, no assignee, is not parked, and every
dependency exists and is resolved. And the property that ties the list to the
write (cold read of PR #1712): a task the list gives is one ``task claim``
accepts now, so a status the claim's compare-and-swap refuses (``""``) and a
file the claim's loader cannot load are left out too. Each excluded open task
carries exactly one reason from ``DISPATCH_REASONS``. Every surface (CLI,
MCP, REST) returns ``TaskService.task_listing``, so all three return the same
tasks in the same order -- priority highest first, then oldest
``created_at``, then KB, then id -- with the same reason for each excluded
task.

The fixture is the groom's Shapes list, one file per shape, and every
expected value below is written by hand from the property, never computed
by the classifier under test.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from pyrite.config import KBConfig, KBType

sys.path.insert(0, str(Path(__file__).parent))
from _world import build_world  # noqa: E402

WORK = "work"
OTHER = "other"
EMPTY = "empty"
PARKED_ONLY = "parked-only"


def _task(
    tid: str,
    *,
    status: str | None = "open",
    priority: int = 5,
    created: str = "2026-01-02T00:00:00",
    extra: str = "",
    body: str = "Work.",
) -> str:
    status_line = f"status: {status}\n" if status is not None else ""
    return (
        f"---\nid: {tid}\ntitle: Task {tid}\ntype: task\n{status_line}"
        f"priority: {priority}\ncreated_at: '{created}'\n{extra}---\n\n{body}\n"
    )


def _t(minute: int) -> str:
    return f"2026-01-01T00:{minute:02d}:00"


#: KB `work`: the groom's shapes. Comment = the shape it stands for.
WORK_FILES = {
    # -- parked_awaiting (7 shapes, plus the spellings of "empty") --------
    "pk-absent": _task("pk-absent", created=_t(30)),  # absent
    "pk-empty": _task("pk-empty", created=_t(5), extra='parked_awaiting: ""\n'),  # ""
    "pk-ws": _task("pk-ws", created=_t(40), extra="parked_awaiting: '   '\n"),  # whitespace
    # quoted empty: `''` in YAML, and the literal two-apostrophe text a shell
    # can leave behind; neither says why the task waits.
    "pk-quoted": _task("pk-quoted", created=_t(40), extra="parked_awaiting: ''\n"),
    "pk-literal-quotes": _task(
        "pk-literal-quotes", created=_t(41), extra="parked_awaiting: \"''\"\n"
    ),
    "pk-null": _task("pk-null", created=_t(1), extra="parked_awaiting: null\n"),  # non-string
    "pk-emptylist": _task("pk-emptylist", created=_t(42), extra="parked_awaiting: []\n"),
    "pk-list": _task("pk-list", extra="parked_awaiting: [browser-session]\n"),  # a list
    "pk-real": _task("pk-real", extra="parked_awaiting: decision\n"),  # a real reason
    "pk-body": _task(  # the word only in body prose
        "pk-body",
        created=_t(50),
        body="Was once `parked_awaiting: decision`; the word in prose parks nothing.",
    ),
    # -- status: the 8 TASK_STATUSES, unset, and complete by children ------
    "st-open": _task("st-open", created=_t(55)),
    "st-unset": _task("st-unset", status=None, created=_t(56)),
    "st-claimed": _task("st-claimed", status="claimed"),
    "st-in_progress": _task("st-in_progress", status="in_progress"),
    "st-blocked": _task("st-blocked", status="blocked"),
    "st-review": _task("st-review", status="review"),
    "st-done": _task("st-done", status="done"),
    "st-failed": _task("st-failed", status="failed"),
    "st-cancelled": _task("st-cancelled", status="cancelled"),
    "par-done": _task("par-done"),  # file says open, its only child is done
    "par-done-a": _task("par-done-a", status="done", extra="parent: par-done\n"),
    # -- dependencies -----------------------------------------------------
    "dep-list-ok": _task(
        "dep-list-ok", priority=6, created=_t(20), extra="dependencies: [st-done]\n"
    ),
    "dep-list-open": _task("dep-list-open", extra="dependencies: [st-done, st-open]\n"),
    "dep-str": _task("dep-str", extra="dependencies: st-open\n"),  # a bare string
    "dep-missing": _task("dep-missing", extra="dependencies: [no-such-task]\n"),
    "dep-kb-ok": _task("dep-kb-ok", created=_t(57), extra="dependencies: ['other:o-done']\n"),
    "dep-kb-open": _task("dep-kb-open", extra="dependencies: ['other:o-open']\n"),
    "dep-parent-done": _task(  # a dependency complete by its children
        "dep-parent-done", priority=4, created=_t(15), extra="dependencies: [par-done]\n"
    ),
    "dep-cancelled": _task(
        "dep-cancelled", priority=4, created=_t(12), extra="dependencies: [st-cancelled]\n"
    ),
    "cyc-a": _task("cyc-a", extra="dependencies: [cyc-b]\n"),
    "cyc-b": _task("cyc-b", extra="dependencies: [cyc-a]\n"),
    # -- children: via `parent`, via legacy `parent_task` -------------------
    # A high-priority parent with low-priority children: the children are
    # dispatchable, the parent is not.
    "hp-parent": _task("hp-parent", priority=9),
    "hp-c1": _task("hp-c1", priority=2, created=_t(3), extra="parent: hp-parent\n"),
    "hp-c2": _task("hp-c2", priority=1, created=_t(2), extra="parent: hp-parent\n"),
    "lg-parent": _task("lg-parent"),
    "lg-child": _task("lg-child", priority=3, created=_t(0), extra="parent_task: lg-parent\n"),
    # -- assignee ---------------------------------------------------------
    "as-empty": _task("as-empty", priority=8, created=_t(10), extra='assignee: ""\n'),
    "as-agent": _task("as-agent", extra="assignee: agent:x\n"),
    "as-person": _task("as-person", extra="assignee: mark\n"),
    # -- an index row whose file is gone (deleted after indexing) -----------
    "orph": _task("orph", priority=10),
    # -- what the claim refuses although the index reads it as open ----------
    # `status: ""` indexes as '', which derive_completion reads as open but
    # the claim's compare-and-swap (status = 'open' OR NULL) refuses.
    "empty-status": _task("empty-status", status='""', priority=10),
    # Valid when indexed; its YAML breaks afterwards (see BROKEN), so the
    # claim's load finds no entry.
    "breaks-later": _task("breaks-later", priority=10),
}
#: What `breaks-later.md` holds after indexing: YAML that does not parse.
BROKEN = "---\nid: breaks-later\ntitle: [unclosed\ntype: task\nstatus: open\n---\n\nWork.\n"
OTHER_FILES = {
    "o-done": _task("o-done", status="done"),
    "o-open": _task("o-open", priority=1, created=_t(1)),
}
PARKED_FILES = {
    "only-a": _task("only-a", extra="parked_awaiting: decision\n"),
    "only-b": _task("only-b", extra="parked_awaiting: outreach\n"),
}

#: Literal: the dispatchable tasks across `work` and `other`, in order.
#: Priority 8, 6, then the 5s oldest first (pk-quoted/pk-ws share a minute:
#: id decides), then 4, 3, 2, and the two 1s oldest first.
DISPATCHABLE_ORDER = [
    "as-empty",
    "dep-list-ok",
    "pk-null",
    "pk-empty",
    "pk-absent",
    "pk-quoted",
    "pk-ws",
    "pk-literal-quotes",
    "pk-emptylist",
    "pk-body",
    "st-open",
    "st-unset",
    "dep-kb-ok",
    "dep-cancelled",
    "dep-parent-done",
    "lg-child",
    "hp-c1",
    "o-open",
    "hp-c2",
]

#: Literal: each open task that is not dispatchable, and its one reason.
EXCLUDED = {
    "orph": "orphaned",
    "empty-status": "empty_status",
    "breaks-later": "unreadable",
    "hp-parent": "has_children",
    "lg-parent": "has_children",
    "as-agent": "assigned",
    "as-person": "assigned",
    "pk-list": "parked",
    "pk-real": "parked",
    "dep-list-open": "blocked",
    "dep-str": "blocked",
    "dep-missing": "blocked",
    "dep-kb-open": "blocked",
    "cyc-a": "blocked",
    "cyc-b": "blocked",
}

#: Literal: tasks whose effective status is not open (counted, not listed).
NOT_OPEN = {
    "st-claimed",
    "st-in_progress",
    "st-blocked",
    "st-review",
    "st-done",
    "st-failed",
    "st-cancelled",
    "par-done",  # file `open`, done by its child (ADR-0045 decision 7)
    "par-done-a",
    "o-done",
}

#: Literal: what `counts` says over `work` + `other`.
COUNTS = {
    "dispatchable": 19,
    "not_open": 10,
    "orphaned": 1,
    "has_children": 2,
    "assigned": 2,
    "parked": 2,
    "blocked": 6,
    "empty_status": 1,
    "unreadable": 1,
}

#: The reason each shape is expected to produce (None = dispatchable).
EXPECTED_REASON: dict[str, str | None] = {
    **dict.fromkeys(DISPATCHABLE_ORDER),
    **EXCLUDED,
    **dict.fromkeys(NOT_OPEN, "not_open"),
}


def _build_world(root):
    seeds = {WORK: WORK_FILES, OTHER: OTHER_FILES, PARKED_ONLY: PARKED_FILES, EMPTY: {}}
    kbs = []
    for name, files in seeds.items():
        path = root / name
        path.mkdir()
        (path / "kb.yaml").write_text(f"name: {name}\nkb_type: generic\n", encoding="utf-8")
        for tid, text in files.items():
            (path / f"{tid}.md").write_text(text, encoding="utf-8")
        kbs.append(KBConfig(name=name, path=path, kb_type=KBType.GENERIC))
    w = build_world(root, kbs=kbs)
    # The index rows stay; one file is gone, one no longer loads.
    (root / WORK / "orph.md").unlink()
    (root / WORK / "breaks-later.md").write_text(BROKEN, encoding="utf-8")
    return w


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = _build_world(tmp_path_factory.mktemp("dispatch"))
    try:
        yield w
    finally:
        w.close()


@pytest.fixture(scope="module")
def claim_world(tmp_path_factory):
    """A copy of the fixture of its own: the claims below write."""
    w = _build_world(tmp_path_factory.mktemp("claim"))
    try:
        yield w
    finally:
        w.close()


def claim(world, tid, kb):
    result = world.cli(
        "task", "claim", tid, "-k", kb, "--assignee", "agent:probe", "--format", "json"
    )
    return result.exit_code, json.loads(result.stdout)


# -- Surfaces -----------------------------------------------------------------


def cli(world, *args):
    result = world.cli("task", "list", *args, "--format", "json")
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def mcp(world, **args):
    out = world.mcp(tier="read")._dispatch_tool("task_list", args)
    assert "error" not in out, out
    return out


def rest(world, **params):
    response = world.client.get("/api/tasks", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _scoped(out):
    """Drop the two KBs the cross-surface fixture does not name."""
    tasks = [t for t in out["tasks"] if t["kb_name"] in (WORK, OTHER)]
    excluded = [e for e in out.get("excluded", []) if e["kb_name"] in (WORK, OTHER)]
    return tasks, excluded


SURFACES = {
    "cli": lambda w: cli(w, "--dispatchable"),
    "mcp": lambda w: mcp(w, dispatchable=True),
    "rest": lambda w: rest(w, dispatchable="true"),
}


class _Answers(dict):
    """Each surface's answer, asked once, inside the first test that reads it
    (so a surface that refuses fails that test rather than erroring setup)."""

    def __init__(self, world):
        super().__init__()
        self._world = world

    def __missing__(self, name):
        self[name] = SURFACES[name](self._world)
        return self[name]


@pytest.fixture(scope="module")
def answers(world):
    return _Answers(world)


# -- Acceptance -----------------------------------------------------------------


@pytest.mark.parametrize("surface", list(SURFACES))
def test_dispatchable_ids_in_priority_then_age_order(answers, surface):
    tasks, _ = _scoped(answers[surface])
    assert [t["id"] for t in tasks] == DISPATCHABLE_ORDER


@pytest.mark.parametrize("surface", list(SURFACES))
def test_each_excluded_open_task_has_its_one_reason(answers, surface):
    _, excluded = _scoped(answers[surface])
    assert {e["id"]: e["reason"] for e in excluded} == EXCLUDED
    assert len(excluded) == len(EXCLUDED)  # one row per task, never two


def test_the_three_surfaces_agree_row_for_row(answers):
    """Same tasks, same order, same rows, same reasons, same counts."""
    cli_out, mcp_out, rest_out = answers["cli"], answers["mcp"], answers["rest"]
    for key in ("tasks", "excluded", "counts", "count"):
        assert cli_out[key] == mcp_out[key] == rest_out[key], key


def test_every_listed_task_is_one_claim_accepts_now(claim_world):
    """The list and the claim judge "open" and "the file loads" separately;
    this cell keeps them from drifting. Every task the list gives is claimed
    (each claim touches only its own task, so one copy serves them all)."""
    tasks, _ = _scoped(cli(claim_world, "--dispatchable"))
    refused = {}
    for task in tasks:
        code, out = claim(claim_world, task["id"], task["kb_name"])
        if code != 0 or out.get("claimed") is not True:
            refused[task["id"]] = out.get("error")
    assert refused == {}
    assert [t["id"] for t in tasks] == DISPATCHABLE_ORDER


@pytest.mark.control(reason="the claim path is unchanged by #1686; pins what it refuses")
@pytest.mark.parametrize("tid", ["empty-status", "breaks-later"])
def test_the_claim_refuses_what_the_list_leaves_out(claim_world, tid):
    code, out = claim(claim_world, tid, WORK)
    assert code != 0 and out.get("claimed") is False, out


def test_counts_cover_every_task_in_scope(world):
    out = cli(world, "--dispatchable", "-k", WORK)
    # `-k work`: o-open and o-done are not listed. A dependency on `other`
    # still resolves through the caller's read, not the listing's KBs: the
    # local CLI reads every registered KB, so dep-kb-ok (on other's done
    # o-done) stays dispatchable, and dep-kb-open stays blocked.
    want = dict(COUNTS, dispatchable=18, not_open=9)
    assert out["counts"] == want
    assert out["count"] == 18 == len(out["tasks"])
    assert "dep-kb-ok" in {t["id"] for t in out["tasks"]}
    assert {e["id"]: e["reason"] for e in out["excluded"]}["dep-kb-open"] == "blocked"


@pytest.mark.parametrize("shape", sorted(EXPECTED_REASON))
def test_each_shape_gets_its_reason(answers, shape):
    """The groom's Shapes list, one cell per shape, on the CLI's answer."""
    tasks, excluded = _scoped(answers["cli"])
    listed = {t["id"] for t in tasks}
    reasons = {e["id"]: e["reason"] for e in excluded}
    want = EXPECTED_REASON[shape]
    if want is None:
        assert shape in listed and shape not in reasons
    elif want == "not_open":
        assert shape not in listed and shape not in reasons
    else:
        assert shape not in listed and reasons.get(shape) == want


def test_every_reason_has_a_shape():
    """A new reason cannot land without a fixture shape that produces it."""
    from pyrite.models.task_queue import DISPATCH_REASONS

    produced = {r for r in EXPECTED_REASON.values() if r is not None}
    assert produced == set(DISPATCH_REASONS)
    assert set(COUNTS) == {"dispatchable", *DISPATCH_REASONS}


@pytest.mark.parametrize("surface", ["cli", "mcp", "rest"])
def test_fields_projects_each_row(world, surface):
    if surface == "cli":
        out = cli(world, "--dispatchable", "--fields", "id,priority", "-k", WORK)
    elif surface == "mcp":
        out = mcp(world, dispatchable=True, fields=["id", "priority"], kb_name=WORK)
    else:
        out = rest(world, dispatchable="true", fields="id,priority", kb=WORK)
    # The identity pair is always kept (read_shaping.IDENTITY_FIELDS).
    assert {frozenset(t) for t in out["tasks"]} == {frozenset({"id", "kb_name", "priority"})}
    assert out["tasks"][0] == {"id": "as-empty", "kb_name": WORK, "priority": 8}


def test_fields_without_dispatchable_projects_the_plain_listing(world):
    out = cli(world, "--fields", "id,status", "-k", WORK)
    assert {frozenset(t) for t in out["tasks"]} == {frozenset({"id", "kb_name", "status"})}
    assert "counts" not in out and "excluded" not in out


def test_unknown_fields_are_named_on_stderr(world):
    """As search does: a name no task carries is named on stderr, nothing is
    refused, and stdout stays the JSON document."""
    result = world.cli(
        "task", "list", "-k", WORK, "--fields", "id,Priority,nope", "--format", "json"
    )
    assert result.exit_code == 0, result.output
    assert {frozenset(t) for t in json.loads(result.stdout)["tasks"]} == {
        frozenset({"id", "kb_name"})
    }
    assert "Priority" in result.stderr and "nope" in result.stderr
    assert "case-sensitive" in result.stderr
    known = world.cli("task", "list", "-k", WORK, "--fields", "id,priority,parked_awaiting")
    assert known.exit_code == 0 and known.stderr == ""
    # The keys the unknown-name warning knows are the keys a row has.
    from pyrite.services.task_service import TaskService

    assert set(TaskService.TASK_ROW_FIELDS) == TODAYS_ROW_KEYS


def test_rich_fields_table_shows_the_named_columns(world):
    result = world.cli("task", "list", "-k", WORK, "--dispatchable", "--fields", "id,priority",
                       "--format", "rich")  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "as-empty" in result.stdout and "priority" in result.stdout
    assert "Task as-empty" not in result.stdout  # the title was not asked for


# -- Regimes ----------------------------------------------------------------------


def test_empty_kb_is_done_with_count_zero(world):
    out = cli(world, "--dispatchable", "-k", EMPTY)
    assert out["outcome"] == "done"
    assert out["count"] == 0 and out["tasks"] == [] and out["excluded"] == []
    assert out["counts"] == dict.fromkeys(COUNTS, 0)


def test_kb_with_only_parked_tasks(world):
    out = cli(world, "--dispatchable", "-k", PARKED_ONLY)
    assert out["outcome"] == "done" and out["count"] == 0
    assert out["counts"] == dict(dict.fromkeys(COUNTS, 0), parked=2)
    assert {e["id"]: e["reason"] for e in out["excluded"]} == {
        "only-a": "parked",
        "only-b": "parked",
    }


# -- No flag, no change -------------------------------------------------------------

#: Literal: the keys of a `task list` row on dev before #1686.
TODAYS_ROW_KEYS = {
    "id",
    "title",
    "status",
    "assignee",
    "priority",
    "parent",
    "kb_name",
    "parked_awaiting",
    "updated_at",
    "derived",
}


@pytest.mark.control(reason="pins today's listing: no flag must mean no change")
@pytest.mark.parametrize("surface", ["cli", "mcp", "rest"])
def test_without_the_flag_the_listing_is_todays(world, surface):
    if surface == "cli":
        out = cli(world, "-k", WORK)
        assert set(out) == {"count", "tasks", "outcome"}
    elif surface == "mcp":
        out = mcp(world, kb_name=WORK)
        assert set(out) == {"count", "tasks"}
    else:
        out = rest(world, kb=WORK)
        assert set(out) == {"count", "tasks"}
    assert all(set(t) == TODAYS_ROW_KEYS for t in out["tasks"])
    # Every task in the index, newest first, orphan included.
    assert out["count"] == len(WORK_FILES)
    assert out["tasks"][-1]["id"] == "lg-child"  # created 00:00, the oldest


def test_a_write_is_never_made(world):
    """A read: listing changes no file."""
    root = world.kb_path(WORK)
    before = {p.name: p.read_bytes() for p in root.glob("*.md")}
    cli(world, "--dispatchable")
    mcp(world, dispatchable=True)
    rest(world, dispatchable="true")
    assert {p.name: p.read_bytes() for p in root.glob("*.md")} == before


def _park_world(root):
    """Two open tasks, indexed, then edited on disk without ``index sync``.

    ``fresh`` gains ``parked_awaiting: decision``. ``stale-park`` loses the
    park the index still holds. #1743: the file park excludes ``fresh``; the
    stale index park keeps ``stale-park`` out.
    """
    path = root / "work"
    path.mkdir()
    (path / "kb.yaml").write_text("name: work\nkb_type: generic\n", encoding="utf-8")
    (path / "fresh.md").write_text(_task("fresh"), encoding="utf-8")
    (path / "stale-park.md").write_text(
        _task("stale-park", extra="parked_awaiting: decision\n"), encoding="utf-8"
    )
    world = build_world(root, kbs=[KBConfig(name="work", path=path, kb_type=KBType.GENERIC)])
    fresh = path / "fresh.md"
    fresh.write_text(
        fresh.read_text(encoding="utf-8").replace(
            "type: task\n", "type: task\nparked_awaiting: decision\n", 1
        ),
        encoding="utf-8",
    )
    stale = path / "stale-park.md"
    stale.write_text(
        stale.read_text(encoding="utf-8").replace("parked_awaiting: decision\n", "", 1),
        encoding="utf-8",
    )
    return world


@pytest.mark.parametrize("surface", list(SURFACES))
def test_a_file_parked_after_the_index_is_excluded_and_a_stale_index_park_stays(tmp_path, surface):
    world = _park_world(tmp_path)
    try:
        out = SURFACES[surface](world)
    finally:
        world.close()
    listed = [t["id"] for t in out["tasks"]]
    reasons = {e["id"]: e["reason"] for e in out["excluded"]}
    assert "fresh" not in listed
    assert reasons["fresh"] == "parked"
    assert "stale-park" not in listed
    assert reasons["stale-park"] == "parked"


# -- A `kb:id` dependency on another KB: the caller's read, and nothing else ---
#
# The property (`task list --dispatchable` resolves a kb:id dependency in the
# KB it names): dispatchability, its reason, counts, order and
# `due_rechecks` depend on another KB only through a read the caller may make.
# Without that read, every answer equals the answer for an unregistered KB. A
# KB name in a dependency resolves once, through the one resolver, with the
# caller's readable set; a shortname resolves as a link prefix does (ADR-0049
# decision 4).
#
# The world: `home` holds one dependent task per cell. `near` (shortname
# `nr`) and `far` (shortname `fr`) each hold an open, a done and a cancelled
# task, and no `t-missing`. `ghost` (shortname `gh`) is never registered. A
# scoped reader holds read on `home` and `near` only; a wide reader also on
# `far`. The "far unregistered" world is the same files with `far` left out
# of the config: the answer every without-read cell must equal.

HOME, NEAR, FAR, GHOST = "home", "near", "far", "ghost"
SHORT = {NEAR: "nr", FAR: "fr", GHOST: "gh"}
STATES = ("open", "done", "cancelled", "missing")
SPELLINGS = ("full", "short")
FORMS = ("str", "list")
#: Statuses that resolve a dependency (ADR-0045): written from the property.
RESOLVING = {"done", "cancelled"}


def _dep_text(kb: str, state: str, spelling: str, form: str) -> str:
    prefix = kb if spelling == "full" else SHORT[kb]
    target = f"{prefix}:t-{state}"
    return f"dependencies: {target}\n" if form == "str" else f"dependencies: ['{target}']\n"


def _cell_id(kb: str, state: str, spelling: str, form: str) -> str:
    return f"d-{kb}-{state}-{spelling}-{form}"


CELLS = [
    (kb, state, spelling, form)
    for kb in (NEAR, FAR, GHOST)
    for state in STATES
    for spelling in SPELLINGS
    for form in FORMS
]


def _home_files() -> dict[str, str]:
    files = {_cell_id(*cell): _task(_cell_id(*cell), extra=_dep_text(*cell)) for cell in CELLS}
    # A bare id is the task's own KB, whatever other KB holds the same id.
    files["own-done"] = _task("own-done", status="done")
    files["own-open"] = _task("own-open")
    files["d-own-done-str"] = _task("d-own-done-str", extra="dependencies: own-done\n")
    files["d-own-done-list"] = _task("d-own-done-list", extra="dependencies: ['own-done']\n")
    files["d-own-open-list"] = _task("d-own-open-list", extra="dependencies: ['own-open']\n")
    # `t-done` is done in `near` and `far` but open here: a bare id stays home.
    files["t-done"] = _task("t-done")
    files["d-bare-t-done"] = _task("d-bare-t-done", extra="dependencies: t-done\n")
    # A park that has come due, depending on far's done task: listed with
    # `recheck` when far is read, else a due recheck that is blocked.
    files["p-far-done"] = _task(
        "p-far-done",
        priority=9,
        extra="parked_awaiting: a rerun\nretest_after: '2026-01-01'\ndependencies: ['far:t-done']\n",
    )
    return files


def _other_files() -> dict[str, str]:
    return {f"t-{s}": _task(f"t-{s}", status=s) for s in ("open", "done", "cancelled")}


def _cross_world(root, *, far_registered: bool):
    """Auth on, every KB private; `scoped` reads home + near, `wide` home +
    near + far. Returns ``(world, tokens)``."""
    from pyrite.config import AuthConfig
    from pyrite.services.auth_service import AuthService
    from tests.auth_seed import app_db, seed_user

    # far also holds a parked task, so a parked view of far has a row to leak.
    far_files = {**_other_files(), "t-parked": _task("t-parked", extra="parked_awaiting: x\n")}
    seeds = {HOME: _home_files(), NEAR: _other_files(), FAR: far_files}
    kbs = []
    for name, files in seeds.items():
        path = root / name
        path.mkdir(parents=True)
        (path / "kb.yaml").write_text(f"name: {name}\nkb_type: generic\n", encoding="utf-8")
        for tid, text in files.items():
            (path / f"{tid}.md").write_text(text, encoding="utf-8")
        if name == FAR and not far_registered:
            continue
        kbs.append(
            KBConfig(
                name=name,
                path=path,
                kb_type=KBType.GENERIC,
                shortname=SHORT.get(name),
                default_role="none",
            )
        )
    w = build_world(root / "w", kbs=kbs, settings={"auth": AuthConfig(enabled=True)})
    db = app_db(w.client.app)
    admin = seed_user(db, "admin", role="admin")
    auth = AuthService(db, w.config.settings.auth)
    grants = {"scoped": (HOME, NEAR), "wide": (HOME, NEAR, FAR)}
    for who, readable in grants.items():
        user = seed_user(db, who, role="read")
        for kb in readable:
            if kb == FAR and not far_registered:
                continue
            auth.grant_kb_permission(user["id"], kb, "read", granted_by=admin["id"])
    tokens = {who: auth.login(who, "password123")[1] for who in ("admin", *grants)}
    return w, tokens


@pytest.fixture(scope="module")
def cross(tmp_path_factory):
    w, tokens = _cross_world(tmp_path_factory.mktemp("cross"), far_registered=True)
    try:
        yield w, tokens
    finally:
        w.close()


@pytest.fixture(scope="module")
def cross_unregistered(tmp_path_factory):
    w, tokens = _cross_world(tmp_path_factory.mktemp("cross-unreg"), far_registered=False)
    try:
        yield w, tokens
    finally:
        w.close()


@pytest.fixture(autouse=False)
def same_day(monkeypatch):
    import datetime as _dt

    from pyrite.services import task_service

    monkeypatch.setattr(task_service, "_today", lambda: _dt.date(2026, 6, 1))


def _rest_as(w, token, **params):
    w.client.cookies.clear()
    w.client.cookies.set("pyrite_session", token)
    try:
        return rest(w, dispatchable="true", **params)
    finally:
        w.client.cookies.clear()


def _mcp_as(w, readable, **args):
    out = w.mcp(tier="read")._dispatch_tool(
        "task_list", {"dispatchable": True, **args}, readable_kbs=readable
    )
    assert "error" not in out, out
    return out


#: Each caller, on each surface, and the KBs it may read (None: unscoped).
CALLERS = {
    "cli": None,
    "mcp-wide": {HOME, NEAR, FAR},
    "mcp-scoped": {HOME, NEAR},
    "rest-wide": {HOME, NEAR, FAR},
    "rest-scoped": {HOME, NEAR},
    "rest-admin": None,
}


def _ask(world_tokens, caller, **kb):
    w, tokens = world_tokens
    if caller == "cli":
        return cli(w, "--dispatchable", *(["-k", kb["kb"]] if kb else []))
    surface, who = caller.split("-")
    if surface == "mcp":
        return _mcp_as(w, CALLERS[caller], **({"kb_name": kb["kb"]} if kb else {}))
    return _rest_as(w, tokens[who], **kb)


def _expected_resolved(kb: str, state: str, readable: set[str] | None) -> bool:
    """Written from the property: resolved iff the KB is registered, the
    caller may read it, and the target's status resolves."""
    registered = kb in (HOME, NEAR, FAR)
    may_read = readable is None or kb in readable
    return registered and may_read and state in RESOLVING


@pytest.mark.parametrize("caller", list(CALLERS))
def test_a_cross_kb_dependency_resolves_by_status_through_the_callers_read(cross, caller, same_day):
    out = _ask(cross, caller, kb=HOME)
    listed = {t["id"] for t in out["tasks"]}
    reasons = {e["id"]: e["reason"] for e in out["excluded"]}
    readable = CALLERS[caller]
    wrong = {}
    for cell in CELLS:
        cid = _cell_id(*cell)
        want = _expected_resolved(cell[0], cell[1], readable)
        got = cid in listed and cid not in reasons
        if got != want or (not want and reasons.get(cid) != "blocked"):
            wrong[cid] = (want, reasons.get(cid))
    assert wrong == {}
    # Bare ids are the task's own KB, never another's.
    assert {"d-own-done-str", "d-own-done-list"} <= listed
    assert reasons["d-own-open-list"] == "blocked"
    assert reasons["d-bare-t-done"] == "blocked"
    # The due park: listed with `recheck` when far resolves, else a blocked recheck.
    if _expected_resolved(FAR, "done", readable):
        assert "p-far-done" in listed
        assert [t for t in out["tasks"] if t["id"] == "p-far-done"][0].get("recheck") is True
        assert "p-far-done" not in {r["id"] for r in out["due_rechecks"]}
    else:
        assert reasons["p-far-done"] == "blocked"
        assert "p-far-done" in {r["id"] for r in out["due_rechecks"]}


@pytest.mark.control(
    reason="dev fails safe (never resolves another KB), so these pass there; they fail "
    "on a change that resolves a dependency outside the caller's read"
)
@pytest.mark.parametrize("named", [True, False], ids=["kb-named", "no-kb"])
@pytest.mark.parametrize("caller", ["mcp-scoped", "rest-scoped"])
def test_without_read_the_whole_answer_is_the_unregistered_kbs(
    cross, cross_unregistered, caller, named, same_day
):
    """Every key -- tasks, count, counts, excluded (reason and order) and
    due_rechecks -- equals the answer of a world where `far` is not a KB at
    all, though `far:t-done` and `far:t-cancelled` are done there."""
    kb = {"kb": HOME} if named else {}
    with_far = _unstamped(_ask(cross, caller, **kb))
    without_far = _unstamped(_ask(cross_unregistered, caller, **kb))
    assert with_far == without_far


def _unstamped(out):
    """The answer without ``updated_at``: when each world indexed its files,
    the only key two worlds built a second apart may differ in."""
    return {
        k: [{f: v for f, v in row.items() if f != "updated_at"} for row in val]
        if isinstance(val, list)
        else val
        for k, val in out.items()
    }


def test_task_listing_requires_the_callers_readable_set(cross):
    """A forgotten scope is a TypeError, never "every KB" (access_policy's
    UNSCOPED convention)."""
    from pyrite.services.task_service import TaskService

    w, _ = cross
    svc = TaskService(w.config, w.db)
    with pytest.raises(TypeError):
        svc.task_listing(kb_name=HOME, dispatchable=True)


@pytest.mark.parametrize(
    "view",
    [{}, {"dispatchable": True}, {"parked": True}, {"parked": False}],
    ids=["plain", "dispatchable", "parked", "unparked"],
)
def test_the_service_answers_a_named_kb_the_caller_may_not_read_as_an_unregistered_one(
    cross, cross_unregistered, view, same_day
):
    """The readable check is the listing's own, not only each surface's
    pre-check: a caller that reaches the service with a named KB outside its
    readable set gets, key for key, what it gets for a KB that is not
    registered at all. Called on the service directly, so a surface that
    forgets its own refusal still cannot list the KB."""
    from pyrite.services.task_service import TaskService

    def ask(world_tokens, kb_name, **filters):
        w, _ = world_tokens
        return _unstamped(
            TaskService(w.config, w.db).task_listing(
                kb_name=kb_name, readable_kbs={HOME, NEAR}, **filters
            )
        )

    # `far` holds tasks in both worlds' files; only the first registers it.
    assert ask(cross, FAR, **view) == ask(cross_unregistered, FAR, **view)
    assert ask(cross, FAR, **view) == ask(cross, GHOST, **view)
    # A readable named KB still lists every task: the check narrows, never empties.
    assert ask(cross, NEAR)["count"] == len(_other_files())


def _late_home(root) -> Path:
    home = root / HOME
    home.mkdir()
    (home / "kb.yaml").write_text(f"name: {HOME}\nkb_type: generic\n", encoding="utf-8")
    (home / "d-late.md").write_text(
        _task("d-late", extra="dependencies: ['late:t-done']\n"), encoding="utf-8"
    )
    return home


def _late_kb(root) -> Path:
    late = root / "late"
    late.mkdir()
    (late / "kb.yaml").write_text("name: late\nkb_type: generic\n", encoding="utf-8")
    (late / "t-done.md").write_text(_task("t-done", status="done"), encoding="utf-8")
    return late


@pytest.mark.control(
    reason="the late-registered KB already resolves by full name on dev; this cell "
    "widens the comparison from one field to the whole unstamped answer"
)
def test_a_kb_registered_while_the_server_runs_resolves_for_a_caller_who_reads_it(
    tmp_path, same_day
):
    """`pyrite kb add` in another process: the running server's config never
    loaded the KB, and the one resolver finds it in the live registry.

    Judged on the whole answer (tasks, count, counts, excluded, due_rechecks),
    as the main control is: a caller who reads the KB gets the answer of a
    world whose config listed it from the start; a caller who does not gets
    the answer it got before the KB existed."""

    home = _late_home(tmp_path)
    w = build_world(tmp_path / "w", kbs=[KBConfig(name=HOME, path=home, kb_type=KBType.GENERIC)])
    # The expected world: the same files, `late` in the config from the start.
    ref_root = tmp_path / "ref"
    ref_root.mkdir()
    ref = build_world(
        ref_root / "w",
        kbs=[
            KBConfig(name=HOME, path=_late_home(ref_root), kb_type=KBType.GENERIC),
            KBConfig(name="late", path=_late_kb(ref_root), kb_type=KBType.GENERIC),
        ],
    )
    try:

        def mcp_answer(world, readable):
            return _unstamped(
                world.mcp(tier="read")._dispatch_tool(
                    "task_list", {"dispatchable": True, "kb_name": HOME}, readable_kbs=readable
                )
            )

        def rest_answer(world):
            return _unstamped(rest(world, dispatchable="true", kb=HOME))

        before_scoped = mcp_answer(w, {HOME})
        assert {e["id"]: e["reason"] for e in before_scoped["excluded"]}["d-late"] == "blocked"
        assert "d-late" not in {t["id"] for t in rest_answer(w)["tasks"]}

        late = _late_kb(tmp_path / "w")
        # The operator registers it while the server runs: `pyrite kb add`,
        # then an index of that KB, each a CLI process of its own.
        added = w.cli("kb", "add", str(late), "--name", "late")
        assert added.exit_code == 0, added.output
        synced = w.cli("index", "sync")
        assert synced.exit_code == 0, synced.output
        assert w.config.get_kb("late") is None  # the server never loaded it

        expected = mcp_answer(ref, None)
        # Written from the property, so the reference world is checked too.
        assert [t["id"] for t in expected["tasks"]] == ["d-late"]
        assert expected["excluded"] == [] and expected["due_rechecks"] == []
        assert mcp_answer(w, None) == expected
        assert rest_answer(w) == rest_answer(ref) == expected
        # A caller without read on it: the answer from before it existed.
        assert mcp_answer(w, {HOME}) == before_scoped
    finally:
        ref.close()
        w.close()


# -- A prefix that is one KB's full name and another's shortname ---------------
#
# `alias` has shortname `far`, which is also KB `far`'s full name (`validate`
# warns; the full name wins). The two KBs hold `t-a` and `t-b` with opposite
# statuses, so the KB a prefix lands in shows in the answer. A caller who
# reads `alias` but not `far` must get the answer of a world with no `far`
# at all: there `far:` is alias's shortname. A caller who reads both gets
# `far`, the full name.

ALIAS = "alias"
#: `far:t-a` is open in far and done in alias; `far:t-b` the other way round.
COLLIDING = {FAR: {"t-a": "open", "t-b": "done"}, ALIAS: {"t-a": "done", "t-b": "open"}}


def _collision_world(root, *, far_registered: bool):
    from pyrite.config import AuthConfig
    from pyrite.services.auth_service import AuthService
    from tests.auth_seed import app_db, seed_user

    seeds = {
        HOME: {
            "c-a": _task("c-a", extra="dependencies: ['far:t-a']\n"),
            "c-b": _task("c-b", extra="dependencies: far:t-b\n"),
            "c-alias-a": _task("c-alias-a", extra="dependencies: ['alias:t-a']\n"),
        },
        **{
            kb: {tid: _task(tid, status=s) for tid, s in tasks.items()}
            for kb, tasks in COLLIDING.items()
        },
    }
    kbs = []
    for name, files in seeds.items():
        path = root / name
        path.mkdir(parents=True)
        (path / "kb.yaml").write_text(f"name: {name}\nkb_type: generic\n", encoding="utf-8")
        for tid, text in files.items():
            (path / f"{tid}.md").write_text(text, encoding="utf-8")
        if name == FAR and not far_registered:
            continue
        kbs.append(
            KBConfig(
                name=name,
                path=path,
                kb_type=KBType.GENERIC,
                shortname=FAR if name == ALIAS else None,
                default_role="none",
            )
        )
    w = build_world(root / "w", kbs=kbs, settings={"auth": AuthConfig(enabled=True)})
    db = app_db(w.client.app)
    admin = seed_user(db, "admin", role="admin")
    auth = AuthService(db, w.config.settings.auth)
    grants = {"scoped": (HOME, ALIAS), "wide": (HOME, ALIAS, FAR)}
    for who, readable in grants.items():
        user = seed_user(db, who, role="read")
        for kb in readable:
            if kb != FAR or far_registered:
                auth.grant_kb_permission(user["id"], kb, "read", granted_by=admin["id"])
    tokens = {who: auth.login(who, "password123")[1] for who in ("admin", *grants)}
    return w, tokens


@pytest.fixture(scope="module")
def colliding(tmp_path_factory):
    w, tokens = _collision_world(tmp_path_factory.mktemp("collide"), far_registered=True)
    try:
        yield w, tokens
    finally:
        w.close()


@pytest.fixture(scope="module")
def colliding_unregistered(tmp_path_factory):
    w, tokens = _collision_world(tmp_path_factory.mktemp("collide-unreg"), far_registered=False)
    try:
        yield w, tokens
    finally:
        w.close()


#: The KBs each collision caller may read (None: unscoped).
COLLISION_CALLERS = {
    "mcp-scoped": {HOME, ALIAS},
    "rest-scoped": {HOME, ALIAS},
    "mcp-wide": {HOME, ALIAS, FAR},
    "rest-wide": {HOME, ALIAS, FAR},
    "cli": None,
}


def _ask_collision(world_tokens, caller, **kb):
    w, tokens = world_tokens
    if caller == "cli":
        return cli(w, "--dispatchable", *(["-k", kb["kb"]] if kb else []))
    surface, who = caller.split("-")
    if surface == "mcp":
        return _mcp_as(w, COLLISION_CALLERS[caller], **({"kb_name": kb["kb"]} if kb else {}))
    return _rest_as(w, tokens[who], **kb)


def _dispatchable_cells(out) -> set[str]:
    return {t["id"] for t in out["tasks"] if t["id"].startswith("c-")}


@pytest.mark.parametrize("caller", ["mcp-scoped", "rest-scoped"])
def test_without_read_a_colliding_prefix_is_the_shortname_of_a_readable_kb(
    colliding, colliding_unregistered, caller, same_day
):
    """`far:` lands in alias, as in a world with no KB `far`, and the whole
    answer is that world's: far's existence changes nothing."""
    out = _ask_collision(colliding, caller, kb=HOME)
    # alias: t-a done, t-b open.
    assert _dispatchable_cells(out) == {"c-a", "c-alias-a"}
    assert {e["id"]: e["reason"] for e in out["excluded"]}["c-b"] == "blocked"
    unregistered = _ask_collision(colliding_unregistered, caller, kb=HOME)
    assert _unstamped(out) == _unstamped(unregistered)


@pytest.mark.parametrize("caller", ["mcp-wide", "rest-wide", "cli"])
def test_a_full_name_wins_over_another_kbs_shortname_when_both_are_readable(
    colliding, caller, same_day
):
    out = _ask_collision(colliding, caller, kb=HOME)
    # far: t-a open, t-b done; `alias:` is alias's own full name.
    assert _dispatchable_cells(out) == {"c-b", "c-alias-a"}
    assert {e["id"]: e["reason"] for e in out["excluded"]}["c-a"] == "blocked"


HELD_BACK = {
    "plain-name": "assigned",
    "agent-name": "assigned",
    "account-name": "assigned",
    "some-children-open": "has_children",
}


@pytest.mark.parametrize(
    ("shape", "assignee", "children", "listed", "claimable", "reason"),
    [
        ("absent", None, (), True, True, None),
        ("empty", "", (), True, True, None),
        ("whitespace", "   ", (), True, True, None),
        ("plain-name", "mark", (), False, True, "assigned"),
        ("agent-name", "agent:x", (), False, True, "assigned"),
        ("account-name", "user:holder", (), False, True, "assigned"),
        ("all-children-resolved", None, ("done", "cancelled"), False, False, "not_open"),
        ("some-children-open", None, ("done", "open"), False, True, "has_children"),
    ],
)
def test_assignee_and_parent_shapes_tie_dispatch_to_claim(
    tmp_path, shape, assignee, children, listed, claimable, reason
):
    """The local operator can claim held-back shapes; dispatch still names why it excludes them."""
    path = tmp_path / WORK
    path.mkdir()
    extra = "" if assignee is None else f"assignee: {json.dumps(assignee)}\n"
    (path / "target.md").write_text(_task("target", extra=extra), encoding="utf-8")
    for i, status in enumerate(children):
        (path / f"child-{i}.md").write_text(
            _task(f"child-{i}", status=status, extra="parent: target\n"), encoding="utf-8"
        )
    w = build_world(tmp_path, kbs=[KBConfig(name=WORK, path=path)], rest=False)
    try:
        report = cli(w, "--dispatchable", "-k", WORK)
        assert ("target" in {row["id"] for row in report["tasks"]}) is listed
        excluded = {row["id"]: row["reason"] for row in report["excluded"]}
        if reason == "not_open":
            assert "target" not in excluded
            assert report["counts"]["not_open"] == 3
        elif not listed:
            assert excluded["target"] == reason
        code, result = claim(w, "target", WORK)
        assert result.get("claimed") is claimable, result
        assert (code == 0) is claimable, result
        if not listed and claimable:
            assert reason == HELD_BACK[shape]
    finally:
        w.close()
