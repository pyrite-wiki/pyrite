"""The holder rule holds on every write path.

A held task's holder-governed fields change only through its holder, or
through the operator. Holder-governed: a status moving into a completed
status, any park key set or cleared (top-level or under ``metadata:``), and
the assignee. The rule is judged in one place, ``KBService._update``, on the
bytes being replaced; a refusal is ``FORBIDDEN`` (403 over REST) and leaves the
file's bytes unchanged.

Removing a task file is a write to it, judged in ``KBRepository.delete`` on
every file it would remove, and follows cancel's rule (the ``remove`` change): while the task is held -- an assignee in the bytes being
removed, a done or cancelled task that still names one included -- only its
holder or the operator removes it; a task nothing holds is removed by any
caller who may write the KB. A refused removal leaves the file's bytes and its
index row; an accepted one leaves neither.

"The operator" is ``acting() is OPERATOR``: the local process (here the CLI)
and every operator key (here a write-tier one). A signed-in account is never
the operator, whatever its role (here ``root``, an admin).

Every cell drives a real surface: the CLI through Typer, MCP over real
``/mcp/sse`` sessions and REST through the app, with the credentials
``mcp_routes`` and ``verify_api_key`` resolve. Each cell has its own task file,
seeded once per worker, and is judged by the file's bytes before and after.
The expected outcome is written by hand from the property (``_expected``),
never from the code under test.

Pruned cells, each for a stated reason (``_pruned`` and ``SURFACE_CHANGES``):

- ``assignee`` with no holder: there is no assignee to clear (assigning one
  to an unheld task is the claim, pinned in
  ``tests/test_held_assignee_on_every_write_path.py``);
- ``task_update`` / ``task update`` takes a status and an assignee, never a
  park key;
- ``task_finish`` makes only ``done``; ``task_park`` only sets a park (one
  cell, ``park``); ``task_unpark`` only clears one (one cell, ``unpark``);
- REST ``PUT`` has no unset (``null`` is a value), so no ``clear`` cells;
- REST has no finish, park or unpark route on this base;
- the anonymous visitor exists on REST only: ``/mcp`` refuses a connection
  with no credential (``mcp_routes``, ADR-0043 decision 9);
- ``by`` naming the holder exists only on tools with a ``by`` person argument
  (``task_finish``, ``task_park``, ``task_unpark``); the CLI's caller is always
  the local process;
- a delete expresses only ``remove``, and only a delete expresses it.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pyrite.cli import app as cli_app
from pyrite.config import AuthConfig, KBConfig, PyriteConfig, Settings, save_config
from pyrite.server.api import create_app
from pyrite.services.acting import OPERATOR, acting_as
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from tests._world import pointed
from tests.auth_seed import seed_and_sign_in
from tests.test_mcp_sse_session import _bearer, _cookie, _login, _run, _SSE, _World

TASKS, FLOW = "tasks-kb", "flow-kb"
WRITE_KEY = "write-tier-operator-key"
READ_KEY = "read-tier-operator-key"
LABEL = "agent:w"

#: A KB whose task type declares a strict state machine: `shipped` is a
#: declared state no transition leaves (terminal); `in_progress` is not.
FLOW_YAML = """\
name: flow-kb
kb_type: generic
types:
  task:
    state_machine:
      initial: open
      field: status
      states: [open, in_progress, review, shipped]
      transitions:
        - {from: open, to: in_progress, requires: write}
        - {from: in_progress, to: review, requires: write}
        - {from: review, to: shipped, requires: write}
        - {from: review, to: in_progress, requires: write}
"""

HOLDERS = ("user", "label", "none")
PARK = ("parked_awaiting", "park_kind", "retest_after")
NEW_VALUE = {
    "parked_awaiting": "a reply from legal",
    "park_kind": "external",
    "retest_after": "2026-12-31",
}
OLD_VALUE = {"parked_awaiting": "a person", "park_kind": "person", "retest_after": "2026-12-01"}

CHANGES = (
    "done",
    "cancelled",
    *(f"set:{k}" for k in PARK),
    *(f"clear:{k}" for k in PARK),
    "meta-set:parked_awaiting",
    "meta-clear:parked_awaiting",
    "assignee",
)

#: surface -> the changes it can express
SURFACE_CHANGES: dict[str, tuple[str, ...]] = {
    "cli_update": CHANGES,
    "cli_task_update": ("done", "cancelled", "assignee"),
    "cli_finish": ("done",),
    "cli_park": ("park",),
    "cli_unpark": ("unpark",),
    "mcp_kb_update": CHANGES,
    "mcp_task_update": ("done", "cancelled", "assignee"),
    "mcp_task_finish": ("done",),
    "mcp_task_park": ("park",),
    "mcp_task_unpark": ("unpark",),
    "rest_patch": CHANGES,
    "rest_put": tuple(c for c in CHANGES if "clear" not in c),
    "cli_delete": ("remove",),
    "mcp_kb_delete": ("remove",),
    "rest_delete": ("remove",),
}
CLI_SURFACES = tuple(s for s in SURFACE_CHANGES if s.startswith("cli_"))
COMMANDS = ("mcp_task_finish", "mcp_task_park", "mcp_task_unpark")

#: The network callers: a signed-in holder (alice, when the holder is her
#: account), a signed-in non-holder (bob), bob naming the holder in `by`, a
#: signed-in admin (root), the anonymous visitor at anonymous_tier write, a
#: write-tier operator key, a read-tier operator key.
CALLERS = ("alice", "bob", "bob_by_holder", "root", "anonymous", "write_key", "read_key")


#: A done or cancelled task held by alice, changed through the generic
#: update by its holder and by the operator: (surface, caller, status, change).
RESOLVED_CELLS = [
    (surface, caller, status, change)
    for surface, callers in (
        ("mcp_kb_update", ("alice", "write_key")),
        ("rest_patch", ("alice", "write_key")),
        ("cli_update", ("local",)),
    )
    for caller in callers
    for status in ("done", "cancelled")
    for change in ("set:parked_awaiting", "meta-set:parked_awaiting", "clear:parked_awaiting")
]

#: Two folders that each hold a file stating one task id: one copy held by
#: alice's account, the other by no one. Each folder takes the held copy once.
TWIN_FOLDERS = ("tasks", "copies")

#: Removals a write interleaves with, landing just after the judgment:
#: (case, the folders holding a file stating the id, the folder written).
INTERLEAVED = (
    ("single", ("tasks",), "tasks"),
    ("single-mcp", ("tasks",), "tasks"),
    ("twin-first", TWIN_FOLDERS, TWIN_FOLDERS[0]),
    ("twin-second", TWIN_FOLDERS, TWIN_FOLDERS[1]),
)

#: A done or cancelled task that still names a holder (alice's account), or
#: names none, removed by a signed-in caller: (surface, caller, status, holder).
RESOLVED_REMOVE_CELLS = [
    (surface, caller, status, holder)
    for surface in ("mcp_kb_delete", "rest_delete")
    for caller in ("alice", "bob")
    for status in ("done", "cancelled")
    for holder in ("user", "none")
]


def _pruned(surface: str, caller: str, change: str, holder: str) -> str | None:
    if change == "assignee" and holder == "none":
        return "an unheld task has no assignee to clear; assigning one is the claim"
    if caller == "anonymous" and surface.startswith("mcp_"):
        return "/mcp has no anonymous principal: no credential is 401 at connect"
    if caller == "bob_by_holder" and surface not in COMMANDS:
        return "only task_finish, task_park and task_unpark take `by`"
    return None


def _expected(caller: str, change: str, holder: str) -> str:
    """The property, by hand: "ok" or "refused"."""
    if caller in ("local", "write_key"):
        return "ok"  # the operator
    if caller == "read_key":
        return "refused"  # a read-tier key writes nothing
    if caller == "bob_by_holder":
        # `by` names the holder (alice's account when nothing holds the
        # task): a person argument names only the caller, so it is refused.
        return "refused"
    if caller == "alice" and holder == "user":
        return "ok"  # the holder
    if holder != "none":
        return "refused"  # held, and the caller does not hold it
    # Unheld: done (and a declared terminal) follows finish -- refused; a
    # cancel, a park change and a removal follow park -- open.
    return "refused" if change in ("done", "shipped") else "ok"


# ---------------------------------------------------------------------------
# The world
# ---------------------------------------------------------------------------


def _task_text(task_id: str, change: str, assignee: str, status: str = "in_progress") -> str:
    lines = ["---", f"id: {task_id}", f"title: {task_id}", "type: task", f"status: {status}"]
    if assignee:
        lines.append(f"assignee: {assignee}")
    if change.startswith("clear:") or change == "unpark":
        lines += [f"{k}: {OLD_VALUE[k]}" for k in PARK]
    if change.startswith("meta-"):
        lines += ["metadata:", f"  parked_awaiting: {OLD_VALUE['parked_awaiting']}"]
    lines += ["---", "", "Work.", ""]
    return "\n".join(lines)


def _tid(*parts: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", "-".join(parts).lower()).strip("-")


class Env:
    def __init__(self, client, app, config, world, tokens, holder_key):
        self.client, self.app, self.config, self.world = client, app, config, world
        self.tokens, self.holder_key = tokens, holder_key

    def holder(self, kind: str) -> str:
        return {"user": self.holder_key, "label": LABEL, "none": ""}[kind]

    def path(self, kb: str, task_id: str) -> Path:
        return next(self.config.get_kb(kb).path.rglob(f"{task_id}.md"))

    def headers(self, caller: str) -> dict[str, str]:
        if caller in ("alice", "bob", "root"):
            return _cookie(self.tokens[caller])
        if caller == "bob_by_holder":
            return _cookie(self.tokens["bob"])
        if caller == "write_key":
            return _bearer(WRITE_KEY)
        if caller == "read_key":
            return _bearer(READ_KEY)
        return {}


@pytest.fixture(scope="module")
def env():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        for name in (TASKS, FLOW):
            (tmp / name).mkdir()
        (tmp / FLOW / "kb.yaml").write_text(FLOW_YAML, encoding="utf-8")
        config = PyriteConfig(
            knowledge_bases=[
                KBConfig(name=TASKS, path=tmp / TASKS, kb_type="generic", default_role="write"),
                KBConfig(name=FLOW, path=tmp / FLOW, kb_type="generic", default_role="write"),
            ],
            settings=Settings(
                index_path=tmp / "index.db",
                auto_embed=False,
                # anonymous_tier: a caller with no credential acts, so the
                # Host rule applies (request_guard); the test client's host.
                allowed_hosts=["testserver"],
                # Hundreds of cells write through one world: no rate limit.
                rate_limit_read="100000/minute",
                rate_limit_write="100000/minute",
                api_keys=[
                    {"key_hash": hashlib.sha256(WRITE_KEY.encode()).hexdigest(), "role": "write"},
                    {"key_hash": hashlib.sha256(READ_KEY.encode()).hexdigest(), "role": "read"},
                ],
                auth=AuthConfig(
                    enabled=True,
                    allow_registration=True,
                    max_sessions_per_user=50,
                    anonymous_tier="write",
                ),
            ),
        )
        # The CLI reads this config from disk, as it does in use.
        config_dir = tmp / "config"
        config_dir.mkdir()
        with pointed(config_dir):
            save_config(config)
        app = create_app(config=config)
        with TestClient(app) as client:
            seed_and_sign_in(client, "root", "password123", role="admin")
            world = _World(app, config)

            def setup(auth):
                root = next(u for u in auth.list_users() if u["username"] == "root")["id"]
                ids = {}
                for n in ("alice", "bob"):
                    ids[n] = auth.create_user(n, "password123", role="write")["id"]
                    for kb in (TASKS, FLOW):
                        auth.grant_kb_permission(ids[n], kb, "write", root)
                return ids

            ids = world.auth(setup)
            tokens = {n: _login(app, n) for n in ("alice", "bob", "root")}
            e = Env(client, app, config, world, tokens, f"user:{ids['alice']}")
            e.config_dir = config_dir
            _seed(e)
            yield e


def _seed(e: Env) -> None:
    kb_path = e.config.get_kb(TASKS).path / "tasks"
    kb_path.mkdir(exist_ok=True)
    for surface, changes in SURFACE_CHANGES.items():
        callers = ("local",) if surface in CLI_SURFACES else CALLERS
        for caller in callers:
            for change in changes:
                for holder in HOLDERS:
                    tid = _tid(surface, caller, change, holder)
                    text = _task_text(tid, change, e.holder(holder))
                    (kb_path / f"{tid}.md").write_text(text, encoding="utf-8")
    flow_path = e.config.get_kb(FLOW).path / "tasks"
    flow_path.mkdir(exist_ok=True)
    for caller in (*CALLERS, "local"):
        for holder in HOLDERS:
            for status in ("shipped", "in_progress"):
                tid = _tid("flow", caller, status, holder)
                text = _task_text(tid, "", e.holder(holder), status="review")
                (flow_path / f"{tid}.md").write_text(text, encoding="utf-8")
    for surface, caller, status, change in RESOLVED_CELLS:
        tid = _tid("resolved", surface, caller, status, change)
        text = _task_text(tid, change, e.holder("user"), status=status)
        (kb_path / f"{tid}.md").write_text(text, encoding="utf-8")
    for held_in in TWIN_FOLDERS:
        tid = _tid("twin", held_in)
        for folder in TWIN_FOLDERS:
            holder = e.holder("user") if folder == held_in else ""
            twin = e.config.get_kb(TASKS).path / folder
            twin.mkdir(exist_ok=True)
            (twin / f"{tid}.md").write_text(_task_text(tid, "", holder), encoding="utf-8")
    for case, folders, _written in INTERLEAVED:
        tid = _tid("interleaved", case)
        for folder in folders:
            here = e.config.get_kb(TASKS).path / folder
            here.mkdir(exist_ok=True)
            (here / f"{tid}.md").write_text(_task_text(tid, "", ""), encoding="utf-8")
    for surface, caller, status, holder in RESOLVED_REMOVE_CELLS:
        tid = _tid("resolved-remove", surface, caller, status, holder)
        text = _task_text(tid, "", e.holder(holder), status=status)
        (kb_path / f"{tid}.md").write_text(text, encoding="utf-8")
    with PyriteDB(e.config.settings.index_path) as db, acting_as(OPERATOR):
        svc = KBService(e.config, db)
        svc.sync_index(TASKS)
        svc.sync_index(FLOW)


# ---------------------------------------------------------------------------
# Driving a surface
# ---------------------------------------------------------------------------


def _mcp(e: Env, caller: str, tool: str, args: dict) -> dict:
    out: dict = {}
    headers = e.headers(caller)

    async def scenario(tg):
        sse = await _SSE(e.app, headers).open(tg)
        await e.world.initialize(sse, headers)
        out.update(await e.world.call(sse, tool, args, headers))

    _run(e.client, scenario)
    return out


class _Outcome(str):
    """ "ok", "refused" or "unexpected", carrying the surface's answer."""

    detail: object

    def __new__(cls, value: str, detail: object) -> _Outcome:
        out = super().__new__(cls, value)
        out.detail = detail
        return out


def _change_fields(change: str) -> tuple[dict, list[str]]:
    """(fields to set, keys to unset) for a generic update."""
    if change in ("done", "cancelled", "shipped", "in_progress"):
        return {"status": change}, []
    if change == "assignee":
        return {"assignee": ""}, []
    if change in ("park", "unpark", "remove"):
        return {}, []
    verb, key = change.split(":")
    if verb in ("set", "meta-set"):
        return {key: NEW_VALUE[key]}, []
    return {}, [key]


def _drive(e: Env, surface: str, caller: str, change: str, kb: str, tid: str, holder: str):
    """Make the change; return "ok", "refused", or the unexpected answer."""
    sets, unsets = _change_fields(change)
    if surface.startswith("cli_"):
        return _cli(e, surface, kb, tid, sets, unsets)
    if surface.startswith("rest_"):
        return _rest(e, surface, caller, kb, tid, sets, unsets)
    tool = surface.removeprefix("mcp_")
    args: dict = {"kb_name": kb}
    if tool == "kb_delete":
        args["entry_id"] = tid
    elif tool == "kb_update":
        args["entry_id"] = tid
        if sets:
            args["metadata"] = sets
        if unsets:
            args["unset"] = unsets
    else:
        args["task_id"] = tid
        if tool == "task_update":
            args.update(sets)
        elif tool == "task_park":
            args.update(
                reason=NEW_VALUE["parked_awaiting"],
                kind="external",
                retest_after=NEW_VALUE["retest_after"],
            )
        if caller == "bob_by_holder":
            args["by"] = e.holder(holder) or e.holder("user")
        if tool in ("task_finish", "task_park", "task_unpark") and caller == "write_key":
            args["operator_override"] = True
    result = _mcp(e, caller, tool, args)
    if result.get("error_code") == "FORBIDDEN":
        return _Outcome("refused", result)
    if "error" in result or result.get("isError"):
        return _Outcome("unexpected", result)
    return _Outcome("ok", result)


def _rest(e: Env, surface: str, caller: str, kb: str, tid: str, sets: dict, unsets: list):
    # A fresh client on the running app: no cookie but the caller's (the
    # world's own client holds root's session from seeding).
    client = TestClient(e.app)
    url = f"/api/entries/{tid}"
    headers = e.headers(caller)
    if surface == "rest_delete":
        r = client.delete(url, params={"kb": kb}, headers=headers)
    elif surface == "rest_put":
        r = client.put(url, json={"kb": kb, "metadata": sets}, headers=headers)
    elif unsets:
        r = client.patch(url, json={"kb": kb, "field": unsets[0], "op": "unset"}, headers=headers)
    else:
        ((field, value),) = sets.items()
        r = client.patch(url, json={"kb": kb, "field": field, "value": value}, headers=headers)
    if r.status_code == 403:
        return _Outcome("refused", r.text)
    if r.status_code == 200:
        return _Outcome("ok", r.text)
    return _Outcome("unexpected", (r.status_code, r.text))


def _cli(e: Env, surface: str, kb: str, tid: str, sets: dict, unsets: list):
    fmt = ["--format", "json"]
    if surface == "cli_delete":
        args = ["delete", tid, "-k", kb, "--force", *fmt]
    elif surface == "cli_update":
        args = ["update", tid, "-k", kb, *fmt]
        for key, value in sets.items():
            args += ["-f", f"{key}={value}"]
        for key in unsets:
            args += ["--unset", key]
    elif surface == "cli_task_update":
        args = ["task", "update", tid, "-k", kb, *fmt]
        args += ["--status", sets["status"]] if "status" in sets else ["--assignee", ""]
    elif surface == "cli_finish":
        args = ["task", "finish", tid, "-k", kb, "--operator-override", *fmt]
    elif surface == "cli_park":
        reason = NEW_VALUE["parked_awaiting"]
        args = ["task", "park", tid, "-k", kb, "--reason", reason, "--operator-override", *fmt]
    else:
        args = ["task", "unpark", tid, "-k", kb, "--operator-override", *fmt]
    with pointed(e.config_dir):
        result = CliRunner().invoke(cli_app, args)
    if result.exit_code == 0:
        return _Outcome("ok", result.output)
    if "FORBIDDEN" in result.output:
        return _Outcome("refused", result.output)
    return _Outcome("unexpected", (result.exit_code, result.output))


#: Callers the declared-machine cells (MCP ``kb_update``) cannot have:
#: ``kb_update`` takes no ``by``; ``/mcp`` has no anonymous principal.
_NO_KB_UPDATE = ("bob_by_holder", "anonymous")


def _decided_elsewhere(surface: str, caller: str, change: str, holder: str) -> str | None:
    """Why a cell's outcome does not depend on the write's holder rule (a
    negative control), or None for a cell that the rule alone decides. By
    hand: an accepted write meets no refusal; a read-tier key is refused by
    its tier; `by` naming someone else by the person argument; finish, park
    and unpark by their own holder check; an account holder's assignee by
    the write's account-assignee check."""
    if _expected(caller, change, holder) == "ok":
        return "accepted: no guard refuses it"
    if caller == "read_key":
        return "refused by the read tier, before any rule"
    if caller == "bob_by_holder":
        return "refused by the person argument: `by` names someone else"
    if surface in COMMANDS:
        return "refused by the task command's own holder check, before the write"
    if change == "assignee" and holder == "user":
        return "refused by the write's account-assignee check"
    return None


def _param(values: tuple, cell_id: str, control: str | None):
    marks = [pytest.mark.control(reason=control)] if control else []
    return pytest.param(*values, id=cell_id, marks=marks)


def _cells():
    """Every cell but the pruned ones (``_pruned`` gives each reason)."""
    for surface, changes in SURFACE_CHANGES.items():
        callers = ("local",) if surface in CLI_SURFACES else CALLERS
        for caller in callers:
            for change in changes:
                for holder in HOLDERS:
                    if _pruned(surface, caller, change, holder):
                        continue
                    yield _param(
                        (surface, caller, change, holder),
                        f"{surface}-{caller}-{change}-{holder}",
                        _decided_elsewhere(surface, caller, change, holder),
                    )


@pytest.mark.parametrize(("surface", "caller", "change", "holder"), list(_cells()))
def test_the_holder_rule_on_every_write_path(env, surface, caller, change, holder):
    tid = _tid(surface, caller, change, holder)
    path = env.path(TASKS, tid)
    before = path.read_bytes()
    got = _drive(env, surface, caller, change, TASKS, tid, holder)
    want = _expected(caller, change, holder)
    assert got == want, (str(got), want, got.detail)
    if change == "remove":
        _assert_removed_or_kept(env, path, tid, before, want)
        return
    after = path.read_bytes()
    if want == "refused":
        assert after == before, "a refused write changed the file"
    else:
        assert after != before, "an accepted write left the file as it was"


def _indexed(e: Env, tid: str) -> bool:
    with PyriteDB(e.config.settings.index_path) as db:
        return db.get_entry(tid, TASKS) is not None


def _assert_removed_or_kept(e: Env, path: Path, tid: str, before: bytes, want: str) -> None:
    """A refused removal keeps the file's bytes and its index row; an
    accepted one leaves neither."""
    if want == "refused":
        assert path.read_bytes() == before, "a refused removal changed the file"
        assert _indexed(e, tid), "a refused removal dropped the index row"
    else:
        assert not path.exists(), "an accepted removal left the file"
        assert not _indexed(e, tid), "an accepted removal left the index row"


# ---------------------------------------------------------------------------
# A KB-declared terminal state follows `done`; a declared non-terminal is free
# ---------------------------------------------------------------------------


def _flow_cells():
    for status in ("shipped", "in_progress"):
        for caller in (c for c in (*CALLERS, "local") if c not in _NO_KB_UPDATE):
            for holder in HOLDERS:
                if status == "in_progress":
                    control = "a move to a non-terminal state is not governed"
                elif _expected(caller, "shipped", holder) == "ok":
                    control = "accepted: no guard refuses it"
                elif caller == "read_key":
                    control = "refused by the read tier, before any rule"
                else:
                    control = None
                yield _param((status, caller, holder), f"{status}-{caller}-{holder}", control)


@pytest.mark.parametrize(("status", "caller", "holder"), list(_flow_cells()))
def test_a_declared_terminal_status_follows_done(env, status, caller, holder):
    tid = _tid("flow", caller, status, holder)
    path = env.path(FLOW, tid)
    before = path.read_bytes()
    surface = "cli_update" if caller == "local" else "mcp_kb_update"
    got = _drive(env, surface, caller, status, FLOW, tid, holder)
    if status == "shipped":
        want = _expected(caller, "shipped", holder)
    else:
        # review -> in_progress is no completion: only the tier decides.
        want = "refused" if caller == "read_key" else "ok"
    assert got == want, (str(got), want, got.detail)
    assert (path.read_bytes() == before) is (want == "refused")


# ---------------------------------------------------------------------------
# `by` is a person argument on finish, park and unpark
# ---------------------------------------------------------------------------


@pytest.mark.control(reason="refused by the person argument, before the holder rule")
@pytest.mark.parametrize("tool", ["task_finish", "task_park", "task_unpark"])
def test_a_signed_in_caller_naming_the_holder_in_by_is_refused_as_someone_else(env, tool):
    """`by` on finish, park and unpark records a person (CORE_PERSON_ARGUMENTS):
    a signed-in caller who names anyone but themselves is refused for naming
    someone else, before any holder check -- not let through to be judged as
    the person it named. The write's own rule would refuse a held task too,
    so the refusal's reason is what shows the declaration is there."""
    change = {"task_finish": "done", "task_park": "park", "task_unpark": "unpark"}[tool]
    tid = _tid(f"mcp_{tool}", "bob_by_holder", change, "user")
    path = env.path(TASKS, tid)
    before = path.read_bytes()
    got = _drive(env, f"mcp_{tool}", "bob_by_holder", change, TASKS, tid, "user")
    assert got == "refused", got.detail
    assert "this connection is signed in as" in got.detail["error"], got.detail
    assert path.read_bytes() == before


# ---------------------------------------------------------------------------
# A done or cancelled task takes no new park value, on the generic update too
# ---------------------------------------------------------------------------


def _resolved_cells():
    for surface, caller, status, change in RESOLVED_CELLS:
        control = "clearing a stale park meets no refusal" if change.startswith("clear") else None
        yield _param(
            (surface, caller, status, change), f"{surface}-{caller}-{status}-{change}", control
        )


@pytest.mark.parametrize(("surface", "caller", "status", "change"), list(_resolved_cells()))
def test_a_done_or_cancelled_task_takes_no_new_park_value(env, surface, caller, status, change):
    """Set by its holder or by the operator, a new park value on a done or
    cancelled task is refused as invalid (VALIDATION_FAILED, as `task park`
    refuses it) and the file keeps its bytes; clearing a stale one is written."""
    tid = _tid("resolved", surface, caller, status, change)
    path = env.path(TASKS, tid)
    before = path.read_bytes()
    got = _drive(env, surface, caller, change, TASKS, tid, "user")
    if change.startswith("clear"):
        assert got == "ok", got.detail
        assert path.read_bytes() != before
        return
    assert got == "unexpected", got.detail
    assert "is not parked" in str(got.detail), got.detail
    assert path.read_bytes() == before


# ---------------------------------------------------------------------------
# A done or cancelled task that still names its holder is held for removal
# ---------------------------------------------------------------------------


def _resolved_remove_cells():
    for surface, caller, status, holder in RESOLVED_REMOVE_CELLS:
        # By hand: the holder removes it; bob is refused while it names a
        # holder, whatever its status; with no holder named anyone may.
        want = "refused" if (holder == "user" and caller == "bob") else "ok"
        control = None if want == "refused" else "accepted: no guard refuses it"
        yield _param(
            (surface, caller, status, holder, want),
            f"{surface}-{caller}-{status}-{holder}",
            control,
        )


@pytest.mark.parametrize(
    ("surface", "caller", "status", "holder", "want"), list(_resolved_remove_cells())
)
def test_a_done_or_cancelled_task_that_names_a_holder_is_held_for_removal(
    env, surface, caller, status, holder, want
):
    """Removal follows cancel's rule on the bytes being removed: a done or
    cancelled task that still names an assignee is held, so only its holder
    (or the operator) removes it; one that names none is open."""
    tid = _tid("resolved-remove", surface, caller, status, holder)
    path = env.path(TASKS, tid)
    before = path.read_bytes()
    got = _drive(env, surface, caller, "remove", TASKS, tid, holder)
    assert got == want, (str(got), want, got.detail)
    _assert_removed_or_kept(env, path, tid, before, want)


# ---------------------------------------------------------------------------
# Every file a removal would delete is judged, before the first goes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("held_in", TWIN_FOLDERS)
def test_every_file_a_removal_would_delete_is_judged_first(env, held_in):
    """Two files state one task id; the delete removes both. One is held by
    alice and the other by no one: bob's delete is refused whichever copy is
    held, and both files keep their bytes."""
    tid = _tid("twin", held_in)
    paths = [env.config.get_kb(TASKS).path / folder / f"{tid}.md" for folder in TWIN_FOLDERS]
    before = [p.read_bytes() for p in paths]
    got = _drive(env, "rest_delete", "bob", "remove", TASKS, tid, "user")
    assert got == "refused", (str(got), got.detail)
    assert [p.read_bytes() for p in paths] == before, "a refused removal changed a file"


# ---------------------------------------------------------------------------
# A removal is judged and performed on the same bytes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "folders", "written"), INTERLEAVED, ids=[c[0] for c in INTERLEAVED]
)
def test_a_write_between_the_judgment_and_the_removal_refuses_it(
    env, monkeypatch, case, folders, written
):
    """Bob may remove a task nothing holds. A claim (alice's account as the
    assignee) lands on one of its files after every file was judged and
    before any is removed: the removal refuses (CONFLICT; 409 over REST,
    retryable over MCP) because the bytes it would remove are not the bytes
    it judged, and every file and the index row are left as they are -- the
    claimed file with the claim, any other file as it was.

    The write is placed by wrapping the file layer's removal
    (``KBFiles.unlink_unchanged``, which the repository calls once the
    judgment is done): the wrapper writes, then calls the real removal."""
    from pyrite.utils.kb_files import KBFiles

    tid = _tid("interleaved", case)
    root = env.config.get_kb(TASKS).path
    paths = {folder: root / folder / f"{tid}.md" for folder in folders}
    claimed = _task_text(tid, "", env.holder("user")).encode()
    removals: list[int] = []
    real_removal = KBFiles.unlink_unchanged

    def a_write_lands_then_the_removal(self, expected, **kwargs):
        removals.append(len(expected))
        paths[written].write_bytes(claimed)
        return real_removal(self, expected, **kwargs)

    monkeypatch.setattr(KBFiles, "unlink_unchanged", a_write_lands_then_the_removal)
    before = {folder: p.read_bytes() for folder, p in paths.items()}
    if case.endswith("-mcp"):
        got = _mcp(env, "bob", "kb_delete", {"kb_name": TASKS, "entry_id": tid})
        assert got.get("error_code") == "CONFLICT", got
        assert got.get("retryable") is True, got
    else:
        r = TestClient(env.app).delete(
            f"/api/entries/{tid}", params={"kb": TASKS}, headers=env.headers("bob")
        )
        assert r.status_code == 409, (r.status_code, r.text)
        assert "CONFLICT" in r.text, r.text
    assert removals == [len(folders)], "every file is removed in one removal, after judging"
    for folder, p in paths.items():
        want = claimed if folder == written else before[folder]
        assert p.read_bytes() == want, f"{folder}: a refused removal changed the file"
    assert _indexed(env, tid), "a refused removal dropped the index row"


def test_the_removal_compares_under_the_momentary_lock(tmp_path, monkeypatch):
    """In a git work tree the removal compares and unlinks under the
    momentary lock writers take. A writer holds the lock; the removal reads
    and judges the file, then waits for the lock; once it is waiting, the
    writer changes the file and releases: the removal sees the new bytes and
    refuses, leaving them. The order is set by events, not by time: the
    writer writes only after the removal has asked for the lock, so a
    removal that took no lock never asks and the cell fails."""
    import subprocess
    import threading

    from pyrite.exceptions import ConflictError
    from pyrite.storage.repository import KBRepository
    from pyrite.utils import kb_files
    from pyrite.utils.file_lock import file_lock

    kb = tmp_path / "kb"
    (kb / "tasks").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(kb)], check=True, timeout=60)
    path = kb / "tasks" / "locked-removal.md"
    path.write_text(_task_text("locked-removal", "", ""), encoding="utf-8")
    claimed = _task_text("locked-removal", "", "user:9").encode()
    repo = KBRepository(KBConfig(name="locked", path=kb, kb_type="generic"))
    asked = threading.Event()

    def file_lock_asked_for(*paths, **kwargs):
        asked.set()  # the removal asks for the lock the writer holds
        return file_lock(*paths, **kwargs)

    monkeypatch.setattr(kb_files, "file_lock", file_lock_asked_for)
    outcome: list[object] = []

    def remove() -> None:
        try:
            outcome.append(repo.delete("locked-removal"))
        except Exception as e:  # noqa: BLE001 - the outcome is the assertion
            outcome.append(e)

    with file_lock(path):
        remover = threading.Thread(target=remove)
        remover.start()
        while not asked.is_set() and remover.is_alive():
            asked.wait(0.05)
        assert asked.is_set(), f"the removal finished without asking for the lock: {outcome}"
        path.write_bytes(claimed)  # the writer's change, under the lock
    remover.join(30)
    assert len(outcome) == 1 and isinstance(outcome[0], ConflictError), outcome
    assert path.read_bytes() == claimed, "the removal removed bytes it did not judge"


# ---------------------------------------------------------------------------
# A delete answers the lock's own failures as an update does
# ---------------------------------------------------------------------------

LOCK_KB = "lock-kb"
LOCK_SURFACES = ("cli_delete", "mcp_kb_delete", "rest_delete")


def _lock_world(tmp_path: Path):
    """A git-backed KB holding one unheld task, indexed, its config saved for
    the CLI: ``(config, config_dir, path)``."""
    import subprocess

    kb = tmp_path / "kb"
    (kb / "tasks").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(kb)], check=True, timeout=60)
    path = kb / "tasks" / "lock-fault.md"
    path.write_text(_task_text("lock-fault", "", ""), encoding="utf-8")
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=LOCK_KB, path=kb, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    with pointed(config_dir):
        save_config(config)
    with PyriteDB(config.settings.index_path) as db, acting_as(OPERATOR):
        KBService(config, db).sync_index(LOCK_KB)
    return config, config_dir, path


def _delete_on(surface: str, config, config_dir: Path) -> tuple[str | None, object, str]:
    """Delete the task through ``surface`` as the operator: ``(code,
    retryable, raw answer)``."""
    import json

    if surface == "cli_delete":
        args = ["delete", "lock-fault", "-k", LOCK_KB, "--force", "--format", "json"]
        with pointed(config_dir):
            result = CliRunner().invoke(cli_app, args)
        if result.exit_code == 0:
            return None, None, result.output
        try:
            body = json.loads(result.output)
        except ValueError:
            return "unparsed", None, result.output
        return body.get("error_code"), body.get("retryable"), result.output
    if surface == "mcp_kb_delete":
        from pyrite.server.mcp_server import PyriteMCPServer

        server = PyriteMCPServer(config, tier="write")
        try:
            got = server._dispatch_tool("kb_delete", {"kb_name": LOCK_KB, "entry_id": "lock-fault"})
        finally:
            server.close()
        return got.get("error_code"), got.get("retryable"), str(got)
    with TestClient(create_app(config=config)) as client:
        r = client.delete("/api/entries/lock-fault", params={"kb": LOCK_KB})
    if r.status_code == 200:
        return None, None, r.text
    detail = (
        r.json().get("detail", {})
        if r.headers.get("content-type", "").startswith("application/json")
        else {}
    )
    detail = detail if isinstance(detail, dict) else {}
    return detail.get("code"), detail.get("retryable"), f"{r.status_code} {r.text}"


def _assert_kept(config, path: Path, before: bytes) -> None:
    assert path.read_bytes() == before, "a refused delete changed the file"
    with PyriteDB(config.settings.index_path) as db:
        assert db.get_entry("lock-fault", LOCK_KB) is not None, "a refused delete dropped the row"


@pytest.mark.parametrize("surface", LOCK_SURFACES)
def test_a_delete_that_cannot_take_the_lock_in_time_is_a_busy_refusal(
    tmp_path, monkeypatch, surface
):
    """Another writer holds the momentary lock past the delete's wait: the
    delete answers the retryable storage refusal (STORAGE_ERROR with
    ``retryable: true``), as an update does, and removes nothing. The lock is
    real, held by another thread; the wait is the service's own bound
    (``kb_service._LOCK_TIMEOUT``), shortened for the test."""
    import threading

    from pyrite.services import kb_service
    from pyrite.utils.file_lock import file_lock

    config, config_dir, path = _lock_world(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(kb_service, "_LOCK_TIMEOUT", 0.2)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with file_lock(path):
            held.set()
            release.wait(30)

    other = threading.Thread(target=hold)
    other.start()
    try:
        assert held.wait(10)
        code, retryable, raw = _delete_on(surface, config, config_dir)
    finally:
        release.set()
        other.join(30)
    assert code == "STORAGE_ERROR", raw
    assert retryable is True, raw
    assert str(tmp_path) not in raw, "a storage refusal named a real path"
    _assert_kept(config, path, before)


@pytest.mark.parametrize("surface", LOCK_SURFACES)
def test_a_delete_whose_lock_directory_cannot_be_made_is_a_storage_error(tmp_path, surface):
    """The lock directory cannot be made (a file stands where its folder
    goes): the delete answers the storage refusal (STORAGE_ERROR, not
    retryable), as an update does, and removes nothing."""
    config, config_dir, path = _lock_world(tmp_path)
    (config.get_kb(LOCK_KB).path / ".git" / "pyrite").write_text("not a folder")
    before = path.read_bytes()
    code, retryable, raw = _delete_on(surface, config, config_dir)
    assert code == "STORAGE_ERROR", raw
    assert retryable is False, raw
    assert str(tmp_path) not in raw, "a storage refusal named a real path"
    _assert_kept(config, path, before)


@pytest.mark.parametrize("git", [True, False], ids=["git", "plain"])
@pytest.mark.parametrize("position", ["file", "dir"])
def test_the_remover_refuses_a_path_that_leaves_the_root(tmp_path, git, position):
    """``entry_file_state`` and ``remove_entry_files`` decide containment
    themselves, against the root they are given: a name that is a link out
    of the root, or sits in a folder that is one, is refused
    (OUTSIDE_KB_ROOT) and nothing outside is touched."""
    import os
    import subprocess

    from pyrite.storage import entry_writer

    root = tmp_path / "kb"
    root.mkdir()
    if git:
        subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=60)
    outside = tmp_path / "outside"
    outside.mkdir()
    text = _task_text("s", "", "")
    (outside / "s.md").write_text(text, encoding="utf-8")
    if position == "file":
        os.symlink(outside / "s.md", root / "s.md")
        src = root / "s.md"
    else:
        os.symlink(outside, root / "d")
        src = root / "d" / "s.md"
    for call in (
        lambda: entry_writer.entry_file_state(src, root=root),
        lambda: entry_writer.remove_entry_files([(src, ("bytes", text.encode()))], root=root),
    ):
        with pytest.raises(Exception) as refused:  # noqa: PT011 - the code decides
            call()
        assert getattr(refused.value, "error_code", None) == "OUTSIDE_KB_ROOT", refused.value
    assert (outside / "s.md").read_text(encoding="utf-8") == text
    assert src.is_symlink() or (root / "d").is_symlink()
