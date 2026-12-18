"""No network caller receives a server filesystem path.

The property (ADR-0052 decisions 3 and 5, ``kb/design.md`` principle 7, the
maintainer decision of 2026-10-02): only the local process -- the CLI and stdio MCP
under it -- sees a server filesystem path. An answer to a network caller
(REST, MCP over HTTP), at every tier and role, an operator key and an admin
user included, names a file by its KB-relative path and never by an absolute
server path or the KB root; a KB's own path is left out; a path that resolves
outside its KB root is absent, never absolute.

**The world.** The KB is registered through a symbolic link whose name and
whose target's name are both markers (``ROOT_MARKERS``): a network answer that
carries either spelling of the root, or the world's own folder, fails. The KB
holds an entry at ``notes/one.md``, a file whose frontmatter Pyrite cannot
model (``tagged.md``), a file that spells one field twice (``double.md``) and a
link to a file outside the KB (skipped by the index). A software KB holds a
component whose own ``path:`` field is a code path: it is entry data and comes
back byte-identical (the control: a key filter once removed it).

**The callers.** The local CLI and stdio MCP must see the absolute path (the
property's other half: the local process keeps its reach). The network
callers: auth disabled, an operator key, an admin user, a write user, a read
user and an anonymous visitor under ``anonymous_tier: read``; each over REST
and over MCP's HTTP transport (``/mcp/sse``), so the principal is the one the
transport resolves from the credential.

**What is checked.** Every JSON leaf of every answer: no leaf contains a
spelling of the KB root or the world's folder; a leaf under a location key
(``path``, ``file_path``, ``local_path``) never starts with ``/`` or a drive
letter. Where the answer names the entry, its ``file_path`` is exactly
``notes/one.md``. Refusals are answers too.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from pyrite.config import AuthConfig, KBConfig

KB = "loc-kb"
SW = "loc-sw"
ENTRY_ID = "one"
ENTRY_REL = "notes/one.md"
COMPONENT_PATH = "pyrite/some/module.py"

#: Folder names that appear in no answer except as a server path.
REAL_MARKER = "kbrealqz7"
LINK_MARKER = "kblinkqz7"
WORLD_MARKER = "srvworldqz7"
ROOT_MARKERS = (REAL_MARKER, LINK_MARKER, WORLD_MARKER)

OPERATOR_KEY = "operator-key-for-the-location-test"
LOCATION_KEYS = {"path", "file_path", "local_path"}
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")

NETWORK_CALLERS = ("auth-off", "operator-key", "admin", "write", "read", "anonymous")
SURFACES = ("rest", "mcp")
#: (caller, surface) pairs that read KBs: ``/mcp`` has no anonymous branch,
#: so an anonymous visitor reads nothing over it (its refusal is checked).
READERS = [(c, s) for c in NETWORK_CALLERS for s in SURFACES if (c, s) != ("anonymous", "mcp")]


def _note(entry_id: str, title: str, body: str = "body") -> str:
    return f"---\nid: {entry_id}\ntitle: {title}\ntype: note\n---\n\n{body}\n"


def _plant(base: Path) -> tuple[Path, Path, Path]:
    """The KB's real folder, the link it is registered through, the software KB."""
    real = base / REAL_MARKER
    (real / "notes").mkdir(parents=True)
    (real / ENTRY_REL).write_text(_note(ENTRY_ID, "One"), encoding="utf-8")
    (real / "notes" / "two.md").write_text(_note("two", "Two"), encoding="utf-8")
    (real / "tasks").mkdir()
    (real / "tasks" / "t1.md").write_text(
        "---\nid: t1\ntitle: Task one\ntype: task\nstatus: open\n"
        "due_date: 2020-01-01\nlocation: Lisbon\nassignee: someone\n---\n\nA task.\n",
        encoding="utf-8",
    )
    (real / "tagged.md").write_text(
        "---\nid: tagged\ntitle: Tagged\ntype: note\n!!str flag: 1\n---\n", encoding="utf-8"
    )
    (real / "double.md").write_text(
        "---\nid: double\ntitle: Double\ntype: note\nimportance: 7\n"
        "metadata:\n  importance: 8\n---\n",
        encoding="utf-8",
    )
    outside = base / "outside"
    outside.mkdir()
    (outside / "elsewhere.md").write_text(_note("elsewhere", "Elsewhere"), encoding="utf-8")
    (real / "linked.md").symlink_to(outside / "elsewhere.md")
    link = base / LINK_MARKER
    link.symlink_to(real, target_is_directory=True)
    sw = base / "swkb"
    (sw / "components").mkdir(parents=True)
    (sw / "components" / "comp.md").write_text(
        "---\nid: comp\ntitle: Comp\ntype: component\nkind: module\n"
        f"path: {COMPONENT_PATH}\nowner: core\n---\n\nA component.\n",
        encoding="utf-8",
    )
    return real, link, sw


@dataclass
class Located:
    world: Any
    real: Path
    link: Path
    base: Path
    headers: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def spellings(self) -> tuple[str, ...]:
        return (
            str(self.real),
            str(self.link),
            str(self.base),
            os.path.realpath(self.base),
            *ROOT_MARKERS,
        )


@contextmanager
def located_world(tmp: Path, *, auth: bool) -> Iterator[Located]:
    from tests._world import build_world
    from tests.auth_seed import SESSION_COOKIE, app_db, seed_user, sign_in

    base = tmp / WORLD_MARKER
    base.mkdir()
    real, link, sw = _plant(base)
    roots = base / "kb-roots"
    (roots / "found-kb").mkdir(parents=True)
    (roots / "found-kb" / "kb.yaml").write_text("name: found-kb\nkb_type: generic\n")
    settings: dict[str, Any] = {"allowed_hosts": ["testserver"], "kb_roots": [roots]}
    if auth:
        settings["api_key"] = OPERATOR_KEY
        settings["auth"] = AuthConfig(enabled=True, allow_registration=True, anonymous_tier="read")
    kbs = [
        KBConfig(name=KB, path=link, kb_type="generic", default_role="read"),
        KBConfig(name=SW, path=sw, kb_type="software", default_role="read"),
    ]
    w = build_world(base / "world", kbs=kbs, settings=settings)
    try:
        located = Located(w, real, link, base)
        if auth:
            db = app_db(w.app)
            for user, role in (
                ("loc-admin", "admin"),
                ("loc-write", "write"),
                ("loc-read", "read"),
            ):
                seed_user(db, user, role=role)
            from pyrite.services.auth_service import AuthService

            auth_svc = AuthService(db, w.config.settings.auth)
            admin_id = next(u for u in auth_svc.list_users() if u["username"] == "loc-admin")["id"]
            write_id = next(u for u in auth_svc.list_users() if u["username"] == "loc-write")["id"]
            for kb in (KB, SW):
                auth_svc.grant_kb_permission(write_id, kb, "write", admin_id)
            for caller, user in (
                ("admin", "loc-admin"),
                ("write", "loc-write"),
                ("read", "loc-read"),
            ):
                token = sign_in(w.app, user)
                located.headers[caller] = {"cookie": f"{SESSION_COOKIE}={token}"}
            located.headers["operator-key"] = {"authorization": f"Bearer {OPERATOR_KEY}"}
            located.headers["anonymous"] = {}
        else:
            located.headers["auth-off"] = {}
        yield located
    finally:
        w.close()


# -- the detector ---------------------------------------------------------------------


def leaves(value: Any, where: str = "$") -> Iterator[tuple[str, str, Any]]:
    """(path, last key, leaf) for every leaf of a JSON value."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves_under(v, f"{where}.{k}", str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from leaves(v, f"{where}[{i}]")
    else:
        yield where, "", value


def _leaves_under(value: Any, where: str, key: str) -> Iterator[tuple[str, str, Any]]:
    if isinstance(value, (dict, list)):
        yield from leaves(value, where)
    else:
        yield where, key, value


def violations(answer: Any, spellings: tuple[str, ...]) -> list[str]:
    """Every leaf that names a server path."""
    found = []
    for where, key, leaf in leaves(answer):
        if not isinstance(leaf, str):
            continue
        if any(s in leaf for s in spellings):
            found.append(f"{where}: {leaf[:200]!r}")
        elif key in LOCATION_KEYS and (leaf.startswith("/") or _DRIVE.match(leaf)):
            found.append(f"{where}: {leaf[:200]!r}")
    return found


@pytest.mark.control(reason="the detector's own check: it must see a planted absolute path")
def test_the_detector_sees_every_shape():
    spellings = ("/srv/kbrealqz7",)
    assert violations({"path": "/srv/kbrealqz7"}, spellings)
    assert violations({"rows": [{"file_path": "C:\\kbs\\x.md"}]}, spellings)
    assert violations({"text": "see /srv/kbrealqz7/notes/one.md"}, spellings)
    assert violations({"path": "/elsewhere/x.md"}, spellings)
    assert not violations({"file_path": "notes/one.md", "url": "/api/x"}, spellings)


# -- the network answers ------------------------------------------------------------------

#: name -> (method, path, query, body). The KB-wide reads, the entry reads,
#: the writes, QA and the index, and refusals.
REST_ANSWERS: dict[str, tuple[str, str, dict, Any]] = {
    "kb list": ("GET", "/api/kbs", {}, None),
    "kb get": ("GET", f"/api/kbs/{KB}", {}, None),
    "kb health": ("GET", f"/api/kbs/{KB}/health", {}, None),
    "stats": ("GET", "/api/stats", {}, None),
    "entry get": ("GET", f"/api/entries/{ENTRY_ID}", {"kb": KB}, None),
    "search": ("GET", "/api/search", {"q": "One", "kb": KB, "mode": "keyword"}, None),
    "list": ("GET", "/api/entries", {"kb": KB}, None),
    "recent": ("GET", "/api/entries", {"kb": KB, "sort_by": "updated_at"}, None),
    "batch read": (
        "POST",
        "/api/entries/batch",
        {},
        {"entries": [{"entry_id": ENTRY_ID, "kb_name": KB}]},
    ),
    "export": ("GET", "/api/entries/export", {"kb": KB}, None),
    "query-preview": (
        "POST",
        "/api/collections/query-preview",
        {},
        {"query": f"kb:{KB} type:note", "kb": KB},
    ),
    "create": (
        "POST",
        "/api/entries",
        {},
        {"kb": KB, "title": "Fresh", "entry_type": "note", "body": "b"},
    ),
    "update": ("PUT", f"/api/entries/{ENTRY_ID}", {}, {"kb": KB, "body": "updated"}),
    "qa validate": ("GET", "/api/qa/validate", {"kb": KB}, None),
    "qa validate entry": ("GET", "/api/qa/validate/tagged", {"kb": KB}, None),
    "ephemeral create": ("POST", "/api/kbs/ephemeral", {}, {"name": None}),
    "ephemeral create (admin)": (
        "POST",
        "/api/kbs",
        {},
        {"name": "eph-admin", "path": "", "ephemeral": True},
    ),
    "ephemeral list": ("GET", "/api/kbs/ephemeral", {}, None),
    "reindex": ("POST", f"/api/kbs/{KB}/reindex", {}, None),
    "sync wait": ("POST", "/api/index/sync", {"wait": "true", "kb": KB}, None),
    "refusal: entry not found": ("GET", "/api/entries/missing-entry", {"kb": KB}, None),
    "refusal: kb not found": ("GET", "/api/kbs/no-such-kb/health", {}, None),
    # A path outside every kb_root (filled in per world, ``_outside``): the
    # refusal is raised to network callers only and names no root.
    "refusal: register outside the roots": (
        "POST",
        "/api/kbs",
        {},
        {"name": "outside-reg", "path": None},
    ),
    "sw component": ("GET", "/api/entries/comp", {"kb": SW}, None),
}

#: name -> (tool, arguments).
MCP_ANSWERS: dict[str, tuple[str, str, dict]] = {
    "kb list": ("tool", "kb_list", {}),
    "kb health": ("tool", "kb_registry_health", {"name": KB}),
    "stats": ("tool", "kb_stats", {}),
    "entry get": ("tool", "kb_get", {"entry_id": ENTRY_ID, "kb_name": KB}),
    "search": ("tool", "kb_search", {"query": "One", "kb_name": KB, "mode": "keyword"}),
    "list": ("tool", "kb_list_entries", {"kb_name": KB}),
    "recent": ("tool", "kb_recent", {"kb_name": KB}),
    "batch read": ("tool", "kb_batch_read", {"entries": [{"entry_id": ENTRY_ID, "kb_name": KB}]}),
    "create": (
        "tool",
        "kb_create",
        {"kb_name": KB, "entry_type": "note", "title": "Fresh mcp", "body": "b"},
    ),
    "update": (
        "tool",
        "kb_update",
        {"kb_name": KB, "entry_id": ENTRY_ID, "body": "updated by mcp"},
    ),
    "qa validate": ("tool", "kb_qa_validate", {"kb_name": KB}),
    "reindex": ("tool", "kb_registry_reindex", {"name": KB}),
    "index sync": ("tool", "kb_index_sync", {"kb_name": KB}),
    "kb discover": ("tool", "kb_manage", {"action": "discover"}),
    "find overdue": ("tool", "kb_find_overdue", {"kb_name": KB}),
    "find by status": ("tool", "kb_find_by_status", {"status": "open", "kb_name": KB}),
    "find by location": ("tool", "kb_find_by_location", {"location": "Lisbon", "kb_name": KB}),
    "find by assignee": ("tool", "kb_find_by_assignee", {"assignee": "someone", "kb_name": KB}),
    "task list": ("tool", "task_list", {"kb_name": KB}),
    "task status": ("tool", "task_status", {"task_id": "t1", "kb_name": KB}),
    "task subtree": ("tool", "task_subtree", {"task_id": "t1", "kb_name": KB}),
    "task ancestors": ("tool", "task_ancestors", {"task_id": "t1", "kb_name": KB}),
    "task blocked by": ("tool", "task_blocked_by", {"task_id": "t1", "kb_name": KB}),
    "timeline": ("tool", "kb_timeline", {"kb_name": KB}),
    "refusal: entry not found": ("tool", "kb_get", {"entry_id": "missing-entry", "kb_name": KB}),
    "refusal: register outside the roots": (
        "tool",
        "kb_registry_add",
        {"name": "outside-reg", "path": None},
    ),
    "sw component": ("tool", "kb_get", {"entry_id": "comp", "kb_name": SW}),
    "resource kbs": ("resource", "pyrite://kbs", {}),
    "resource entries": ("resource", f"pyrite://kbs/{KB}/entries", {}),
    "resource entry": ("resource", f"pyrite://kbs/{KB}/entries/{ENTRY_ID}", {}),
    "prompt summarize": ("prompt", "summarize_entry", {"entry_id": ENTRY_ID, "kb_name": KB}),
}

#: Answers that name the entry ``one``, and where its location sits.
ENTRY_LOCATION = {
    ("rest", "entry get"): lambda a: a["file_path"],
    ("rest", "list"): lambda a: next(e for e in a["entries"] if e["id"] == ENTRY_ID)["file_path"],
    ("rest", "batch read"): lambda a: next(e for e in a["entries"] if e["id"] == ENTRY_ID)[
        "file_path"
    ],
    ("mcp", "entry get"): lambda a: a["entry"]["file_path"],
    ("mcp", "list"): lambda a: next(e for e in a["entries"] if e["id"] == ENTRY_ID)["file_path"],
    ("mcp", "batch read"): lambda a: next(e for e in a["entries"] if e["id"] == ENTRY_ID)[
        "file_path"
    ],
}


def _outside(located: Located) -> str:
    """A folder under no kb_root, named by no root marker: a refusal that
    echoes it names nothing of the server's own."""
    return str(located.base.parent / "elsewhere-reg")


def _rest(located: Located, caller: str, name: str) -> tuple[int, Any]:
    method, path, query, body = REST_ANSWERS[name]
    if name == "create":
        body = {**body, "title": f"{body['title']} {caller}"}
    if name == "ephemeral create (admin)":
        body = {**body, "name": f"{body['name']}-{caller}"}
    if name == "refusal: register outside the roots":
        body = {**body, "path": _outside(located)}
    client = located.world.client
    client.cookies.clear()
    r = client.request(method, path, params=query, json=body, headers=located.headers[caller])
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, r.text


def _mcp(located: Located, caller: str, names: list[str]) -> dict[str, Any]:
    """Every MCP answer, over one ``/mcp/sse`` session opened with the
    caller's credential."""
    from tests.test_mcp_sse_session import _run, _World

    headers = located.headers[caller]
    world = _World(located.world.app, located.world.config)
    out: dict[str, Any] = {}

    async def scenario(tg):
        sse = _Refusable(located.world.app, headers)
        tg.start_soon(sse.run)
        first = await sse.first_event()
        if first is None:
            # Refused at the transport (an anonymous visitor: `/mcp` has no
            # anonymous branch): the refusal is every answer.
            refusal = {"status": sse.status, "body": sse.raw.decode(errors="replace")}
            out.update(dict.fromkeys(names, refusal))
            return
        sse.session_url = first
        await world.initialize(sse, headers)
        for name in names:
            out[name] = await _mcp_answer(world, sse, headers, caller, name, _outside(located))

    _run(located.world.client, scenario)
    return out


def _arguments(caller: str, name: str, args: dict, outside: str) -> dict:
    if name == "create":
        return {**args, "title": f"{args['title']} {caller}"}
    if name == "refusal: register outside the roots":
        return {**args, "path": outside}
    return args


async def _mcp_answer(world, sse, headers, caller: str, name: str, outside: str) -> Any:
    kind, target, args = MCP_ANSWERS[name]
    if kind == "tool":
        params = {"name": target, "arguments": _arguments(caller, name, args, outside)}
        msg = await world.rpc(sse, "tools/call", params, headers)
        text = msg.get("result", {}).get("content", [{}])[0].get("text", "")
        try:
            return json.loads(text)
        except ValueError:
            return text or msg
    if kind == "resource":
        return await world.rpc(sse, "resources/read", {"uri": target}, headers)
    return await world.rpc(sse, "prompts/get", {"name": target, "arguments": args}, headers)


class _Refusable:
    """``/mcp/sse`` opened at the ASGI level, keeping a refusal's bytes."""

    def __new__(cls, app, headers):
        from tests.test_mcp_sse_session import _SSE

        class Refusable(_SSE):
            raw = b""

            async def _send(self, message):
                if message["type"] == "http.response.body":
                    self.raw += message.get("body", b"")
                await super()._send(message)

            async def first_event(self):
                try:
                    event, data = await self.next_event()
                except Exception:  # noqa: BLE001 - the stream ended: a refusal
                    return None
                return data if event == "endpoint" else None

        return Refusable(app, headers)


@pytest.fixture(scope="module")
def network_answers(tmp_path_factory) -> dict[tuple[str, str], dict[str, Any]]:
    """(caller, surface) -> answer name -> (status, JSON); the world is built
    once per auth regime, every caller asked in it."""
    answers: dict[tuple[str, str], dict[str, Any]] = {}
    for auth in (False, True):
        tmp = tmp_path_factory.mktemp("auth-on" if auth else "auth-off")
        # Each world's requests save to its own config file: one shared file
        # would hold the first world's ephemeral KB, and the second world's
        # saves would be refused as "the file changed" (409), reaching none
        # of the ephemeral producers.
        with located_world(tmp, auth=auth) as located, located.world.pointed():
            callers = [c for c in NETWORK_CALLERS if c in located.headers]
            for caller in callers:
                rest = {name: _rest(located, caller, name) for name in REST_ANSWERS}
                answers[(caller, "rest")] = {"_spellings": located.spellings, **rest}
            for caller in callers:
                mcp = _mcp(located, caller, list(MCP_ANSWERS))
                answers[(caller, "mcp")] = {"_spellings": located.spellings, **mcp}
    return answers


#: Answers that need the admin tier, and those that need write.
ADMIN_ONLY = {
    "rest": {"ephemeral create (admin)", "ephemeral list", "reindex", "sync wait"},
    "mcp": {"index sync", "kb discover", "kb health", "reindex"},
}
WRITE_ONLY = {"rest": {"ephemeral create", "create", "update"}, "mcp": {"create", "update"}}
NO_PATH_COLUMN = {"task list", "task status", "task subtree", "task ancestors", "task blocked by"}


def control_reason(caller: str, surface: str, name: str) -> str | None:
    """Why a cell's answer carries no server path before the change too, or
    None for a cell that reaches a producer (red without the change).

    A cell that passes on dev is a negative control, not evidence: it is
    marked so (``@pytest.mark.control``) and kept, because the property says
    *every* answer, refusals included. Written from what each answer is, by
    hand; ``test_every_location_was_reached`` proves the other cells reach
    their producers."""
    if (caller, surface) == ("anonymous", "mcp"):
        return "refused at the transport (401): /mcp has no anonymous branch"
    if name in ("refusal: entry not found", "refusal: kb not found"):
        return "a not-found refusal names only the id asked for"
    if name in NO_PATH_COLUMN or name == "timeline":
        return "task and timeline rows carry no file location"
    if surface == "rest" and name == "search":
        return "REST search rows carry no file_path"
    if surface == "rest" and name in ("create", "update") and caller not in ("read", "anonymous"):
        return 'a REST create or update answers file_path ""'
    admin_only = ADMIN_ONLY[surface] | {"refusal: register outside the roots"}
    if caller in ("write", "read", "anonymous") and name in admin_only:
        return "refused for the tier (403): the answer is the refusal"
    if caller in ("read", "anonymous") and name in WRITE_ONLY[surface]:
        return "refused for the tier (403): the answer is the refusal"
    if surface == "rest" and name == "ephemeral create" and caller in ("auth-off", "operator-key"):
        return "a signed-in user's route: no user, refused (401)"
    return None


def _cells():
    for caller in NETWORK_CALLERS:
        for surface, answers in (("rest", REST_ANSWERS), ("mcp", MCP_ANSWERS)):
            for name in answers:
                reason = control_reason(caller, surface, name)
                marks = [pytest.mark.control(reason=reason)] if reason else []
                yield pytest.param(
                    caller, surface, name, id=f"{caller}-{surface}-{name}", marks=marks
                )


@pytest.mark.parametrize(("caller", "surface", "name"), list(_cells()))
def test_no_network_answer_names_a_server_path(network_answers, caller, surface, name):
    got = network_answers[(caller, surface)]
    answer = got[name][1] if surface == "rest" else got[name]
    found = violations(answer, got["_spellings"])
    assert not found, f"{caller} over {surface}, {name}: {found}"


@pytest.mark.parametrize(
    ("caller", "surface", "name"),
    [
        pytest.param(c, s, n, id=f"{c}-{s}-{n}")
        for c in NETWORK_CALLERS
        for (s, n) in ENTRY_LOCATION
        if (c, s) in READERS
    ],
)
def test_a_network_caller_sees_the_entry_at_its_kb_relative_path(
    network_answers, caller, surface, name
):
    answer = network_answers[(caller, surface)][name]
    if surface == "rest":
        status, answer = answer
        if status != 200:
            pytest.fail(f"{caller}: {name} answered {status}: {answer}")
    assert ENTRY_LOCATION[(surface, name)](answer) == ENTRY_REL


@pytest.mark.control(reason="entry data: a component's own path field is not a server location")
@pytest.mark.parametrize(("caller", "surface"), READERS)
def test_a_components_declared_path_comes_back_byte_identical(network_answers, caller, surface):
    answer = network_answers[(caller, surface)]["sw component"]
    if surface == "rest":
        status, answer = answer
        assert status == 200, answer
        entry = answer
    else:
        entry = answer["entry"]
    # A plugin type's declared field is a top-level key of the entry, here
    # named ``path``: a filter by key name would remove it.
    assert entry.get("path") == COMPONENT_PATH, json.dumps(entry)


# -- the one constructor --------------------------------------------------------------


class TestLocationForCaller:
    """``kb_files.location_for_caller``: the shapes of groom section 3 that a
    single value can take, written by hand from the property."""

    @pytest.fixture
    def kb(self, tmp_path):
        real = tmp_path / REAL_MARKER
        (real / "notes").mkdir(parents=True)
        (real / "notes" / "one.md").write_text("x")
        link = tmp_path / LINK_MARKER
        link.symlink_to(real, target_is_directory=True)
        return tmp_path, real, link

    def _network(self, root, path):
        from pyrite.services.acting import local_process
        from pyrite.utils.kb_files import location_for_caller

        with local_process(False):
            return location_for_caller(root, path)

    def test_an_entry_is_named_by_its_kb_relative_path(self, kb):
        _, real, link = kb
        for root in (real, link, str(real)):
            assert self._network(root, real / "notes" / "one.md") == ENTRY_REL
            assert self._network(root, link / "notes" / "one.md") == ENTRY_REL
            assert self._network(root, str(real / "notes" / "one.md")) == ENTRY_REL

    def test_a_kb_relative_path_stays_kb_relative(self, kb):
        _, real, _ = kb
        assert self._network(real, ENTRY_REL) == ENTRY_REL

    def test_the_kb_root_itself_is_absent(self, kb):
        _, real, link = kb
        assert self._network(real, real) is None
        assert self._network(link, real) is None
        assert self._network(real, link) is None

    def test_a_path_outside_the_root_is_absent_never_absolute(self, kb):
        base, real, _ = kb
        (base / "outside.md").write_text("x")
        (real / "out.md").symlink_to(base / "outside.md")
        assert self._network(real, base / "outside.md") is None
        assert self._network(real, real / ".." / "outside.md") is None
        assert self._network(real, "../outside.md") is None
        assert self._network(real, real / "out.md") is None  # resolves outside
        assert self._network(None, real / "notes" / "one.md") is None

    def test_no_path_is_no_location(self, kb):
        _, real, _ = kb
        assert self._network(real, None) is None
        assert self._network(real, "") is None

    @pytest.mark.control(reason="the local process keeps the operator's reach, before and after")
    def test_the_local_process_sees_the_path_as_given(self, kb):
        from pyrite.services.acting import local_process
        from pyrite.utils.kb_files import location_for_caller

        _, real, link = kb
        with local_process(True):
            assert location_for_caller(link, real / ENTRY_REL) == str(real / ENTRY_REL)
            assert location_for_caller(real, real) == str(real)


#: (caller, surface, answer) -> what the answer must hold: the paths that
#: would leak were reached, so a cell passes because the path is absent.
ADMINS = ("auth-off", "operator-key", "admin")


def _body(answer):
    return answer[1] if isinstance(answer, tuple) else answer


@pytest.mark.parametrize("caller", ADMINS)
@pytest.mark.parametrize("surface", SURFACES)
def test_every_location_was_reached(network_answers, caller, surface):
    got = network_answers[(caller, surface)]
    # The KB list names the KB (its root was there to leak).
    kb_list = _body(got["kb list"])
    names = [k["name"] for k in kb_list.get("kbs", kb_list.get("knowledge_bases", []))]
    assert KB in names, kb_list
    # The reindex walked the KB: the link out is skipped (no path), the file
    # Pyrite cannot model is named inside the KB.
    reindex = _body(got["reindex"])
    assert reindex["skipped"] and all("path" not in row for row in reindex["skipped"]), reindex
    assert {"path": "tagged.md"}.items() <= reindex["malformed"][0].items(), reindex
    # Registering outside every kb_root reached the refusal (not a tier
    # refusal): its fixed text is checked by the cell over the same answer.
    refusal = _body(got["refusal: register outside the roots"])
    code = refusal["detail"]["code"] if surface == "rest" else refusal["error_code"]
    assert code == "KB_PATH_NOT_ALLOWED", refusal
    if surface == "rest":
        # QA reached the file Pyrite cannot model, and names it inside the KB.
        issues = _body(got["qa validate entry"])["issues"]
        rows = [i for i in issues if i["rule"] == "frontmatter_unmodellable"]
        assert rows and rows[0]["path"] == "tagged.md", issues
        assert _body(got["kb health"])["path_exists"] is True
        # The admin's ephemeral create made a KB (whose root was there to
        # leak), and the ephemeral list lists it.
        status, created = got["ephemeral create (admin)"]
        assert status == 200 and created["created"] is True, created
        status, listed = got["ephemeral list"]
        assert status == 200, listed
        assert created["name"] in [k["name"] for k in listed["ephemeral_kbs"]], listed
        # The waited sync walked the KB: the link out is skipped, with no path.
        status, synced = got["sync wait"]
        assert status == 200 and synced["skipped"], synced
        assert all("path" not in row for row in synced["skipped"]), synced
    else:
        discover = _body(got["kb discover"])
        assert discover["kbs"] == [{"name": "found-kb"}], discover
        text = json.dumps(got["prompt summarize"])
        assert f'\\"file_path\\":\\"{ENTRY_REL}\\"' in text, text[:500]


@pytest.mark.parametrize("caller", ["admin", "write"])
def test_a_signed_in_users_ephemeral_kb_was_reached(network_answers, caller):
    """``POST /api/kbs/ephemeral`` is a signed-in user's own (an operator key
    or no auth is refused 401): an admin and a write user each made one, so
    the producer that would name its root was reached."""
    status, created = network_answers[(caller, "rest")]["ephemeral create"]
    assert status == 200 and created["created"] is True, created
    assert "path" not in created, created


# -- the local process ------------------------------------------------------------------


@pytest.fixture(scope="module")
def local_world(tmp_path_factory):
    with located_world(tmp_path_factory.mktemp("local"), auth=False) as located:
        yield located


def _absolute_under_root(value: str, located: Located) -> bool:
    real = os.path.realpath(located.real)
    return os.path.isabs(value) and os.path.realpath(value).startswith(real + os.sep)


@pytest.mark.control(reason="the local process keeps the operator's reach, before and after")
def test_the_local_cli_sees_the_absolute_path(local_world):
    got = local_world.world.cli("get", ENTRY_ID, "-k", KB, "--format", "json")
    assert got.exit_code == 0, got.stdout
    assert _absolute_under_root(json.loads(got.stdout)["file_path"], local_world)
    kbs = local_world.world.cli("kb", "list", "--format", "json")
    assert kbs.exit_code == 0, kbs.stdout
    assert str(local_world.link) in kbs.stdout or str(local_world.real) in kbs.stdout


@pytest.mark.control(reason="the local process keeps the operator's reach, before and after")
def test_pyrite_read_sees_the_absolute_path(local_world):
    """``pyrite-read`` is a local entry point like ``pyrite`` and
    ``pyrite-admin``: its root binds the local process, so ``get`` names the
    entry by its absolute path and ``list`` keeps each KB's path."""
    from pyrite.read_cli import app as read_app

    got = local_world.world.cli("get", ENTRY_ID, "-k", KB, "--format", "json", app=read_app)
    assert got.exit_code == 0, got.stdout
    assert _absolute_under_root(json.loads(got.stdout)["file_path"], local_world), got.stdout
    kbs = local_world.world.cli("list", "--format", "json", app=read_app)
    assert kbs.exit_code == 0, kbs.stdout
    paths = [k.get("path") for k in json.loads(kbs.stdout)["kbs"] if k["name"] == KB]
    assert paths and os.path.isabs(paths[0]), kbs.stdout


@pytest.mark.control(reason="the local process keeps the operator's reach, before and after")
def test_stdio_mcp_sees_the_absolute_path(local_world):
    from pyrite.services.access_policy import Principal
    from pyrite.services.acting import local_process

    server = local_world.world.mcp(tier="admin")
    with local_process(True):
        got = server._dispatch_tool(
            "kb_get", {"entry_id": ENTRY_ID, "kb_name": KB}, principal=Principal.local()
        )
        kbs = server._dispatch_tool("kb_list", {}, principal=Principal.local())
    assert _absolute_under_root(got["entry"]["file_path"], local_world), got
    paths = [k.get("path") for k in kbs["knowledge_bases"] if k["name"] == KB]
    assert paths and os.path.isabs(paths[0]), kbs


def test_the_same_server_answers_a_network_caller_without_it(local_world):
    """The same MCP server object, called as a network caller (a principal
    that is not the local process): the entry's location is KB-relative and
    the KB's root is absent."""
    from pyrite.services.access_policy import Principal

    server = local_world.world.mcp(tier="admin")
    got = server._dispatch_tool(
        "kb_get", {"entry_id": ENTRY_ID, "kb_name": KB}, principal=Principal.from_api_key("admin")
    )
    kbs = server._dispatch_tool("kb_list", {}, principal=Principal.from_api_key("admin"))
    assert got["entry"]["file_path"] == ENTRY_REL, got
    assert all("path" not in k for k in kbs["knowledge_bases"]), kbs
