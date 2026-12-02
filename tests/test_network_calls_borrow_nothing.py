"""A network call borrows nothing of the server account (ADR-0052, decision 4).

The sink-side test for every N-rule: whatever the constructors (``KBFiles``,
``git_env``, ``public_text``/``outside_text``) decide, this test calls every
route of ``app.routes`` and every MCP tool, resource and prompt (admin tier)
as a network caller calls them (``acting.is_local_process()`` is False), in a
world with a canary in every channel (``tests/_canary.py``), and reads what
comes back. Entry points it does not call are ``SURFACE_EXCLUSIONS``, each
with its reason; a route in neither list fails.

**A check passes only because the leak is absent, never because the path that
would leak was not reached.** Each channel is listed in ``CHANNELS`` with the
floor that proves its path was reached, or in ``UNREACHED`` with the reason it
is not. A floor names operations: those that must have reached the path
(``REMOTE_FLOOR`` and its per-source ``N2_HTTPS_FLOORS``, ``SSH_FLOOR``,
``GIT_FLOOR``, ``HISTORY_FLOOR``, ``LINK_FLOOR``, ``COMPARED_FLOOR``,
``UNMODELLABLE_FLOOR``) or a count where no one operation is the
path (``KB_DATA_FLOOR``, ``MIN_REACHED``, ``MIN_COMPARED``).

The channels:

1. **N1 files** (``symlink``, ``hardlink``, ``outside-path``, ``outside-git``):
   a file outside the KB, reached from inside it by a symlink (file and
   folder) and by a hard link; the folder outside is named with a canary, so
   an absolute path to it leaks; files of the KB's git repository outside the
   KB root. After each operation the new git objects are read too
   (``history:<channel>``): a commit of an outside file, of a symlink (whose
   blob is its absolute target, a server path, not the outside file's bytes)
   or of a hard-linked file. The planted history commits a symlink at an
   entry's path (``Planted.link_commit``, the version route's commit id); no
   hard link is committed at a KB path.
2. **Server paths** (``kb-root``, ``server-path``): the KB root's folder and
   the world's root folder are named with canaries.
3. **N3 text** (``exception``): every public ``KBService`` method raises an
   ``OSError`` whose text is a canary.
4. **N3 git output** (``git-ok``, ``git-fail:<sub>``, ``git-raise:<sub>``):
   git still runs and its stderr (and the stdout of a command whose stdout is
   prose) carries a canary; or one subcommand alone fails with a canary for
   stderr, or raises an ``OSError`` whose text is a canary, while every other
   git command runs for real, so the operation reaches that subcommand.
5. **N2 environment** (``n2:<source>``): the account's global git config names
   a credential helper and an askpass program, ``GIT_ASKPASS``/``SSH_ASKPASS``
   are set, ``~/.netrc`` holds a password for the remote, ``SSH_AUTH_SOCK`` is
   an agent, and ``~/.ssh`` an identity. Each writes a sentinel file when
   used: the assertion is "never invoked". ``origin`` pushes over https in one
   world and over ssh in another (git stops at the first push URL that
   fails). The remote is https (a planted certificate, trusted through
   ``GIT_SSL_CAINFO``) and answers 401 to every request. The floors are
   requests counted at the remote, per source (``N2_HTTPS_FLOORS``: a request
   reached it, for netrc; git's credential fill ran and the operator's grant
   answered, for a helper; git's prompt was reached with no grant to answer
   the 401, for askpass, on REST only), and runs of the stand-in ssh: a
   change that stops git before it reaches the remote fails the floor. Push,
   publish and sync's pull reach the https remote; the operator's grant is
   scoped to the KB, so it answers push and publish, and sync, which pulls a
   registered remote with no KB (which only an unscoped grant serves),
   reaches git's prompt. The prompt floor is REST only: the MCP walk reaches
   the remote only through ``kb_push``, which the grant answers. Sync pulls
   over https in every world, so it is not in ``SSH_FLOOR``.
   The account's stored GitHub token (``github_auth.yaml``) is planted in
   every world; every outbound HTTP request is stubbed and read for it, and
   every subprocess's argv and environment (``n2:github-token``,
   ``n2:github-token-git``). Every world reads its own channels and the
   common ones; a sentinel of any other channel is a new leak.
6. **N4 answers** (``n4:outside-file``, ``n4:outside-git``,
   ``n4:outside-object``): world A and world B differ only in a resource
   outside N1-N3 (the symlinks' targets and the hard-linked bytes; the
   repository's untracked file outside the KB root; a commit on ``main`` that
   changes only a file outside the KB root). Every JSON leaf of every answer,
   with status and code, must be the same in both. A leaf that differs
   between two identical worlds (A and A') is not compared; commits are
   dated alike in every world, so commit ids compare.

**Not reached** (``UNREACHED``, each with its reason): ``git clone`` and
``ls-remote`` (subscribe accepts only a github.com URL); ``git log`` and
``ls-files`` (attribution after a pull or clone that succeeded: sync's pull
reaches the remote, which answers 401, and subscribe clones only from
github.com); ``git rm`` (a template-driven rename; the KB has no
path template); ``git worktree``, ``merge``, ``checkout`` and ``reset`` (a
user's worktree; the world has no users). Every git subcommand in the server
code is found by an AST scan and must have a failure mode and a floor, or an
``UNREACHED`` entry; in ``ok`` mode the subcommands that ran must all be
floored.

**The world's environment is its own.** Every ``GIT_*``, ``SSH_*``,
``PYRITE_*`` and proxy variable of the outer environment and the AI providers'
key variables are cleared before anything is planted, and
``GIT_CONFIG_NOSYSTEM=1`` is set, so no git the test runs reads the machine's
system gitconfig; the world then plants its own, ``GIT_SSH_COMMAND`` (a deploy
key) and ``GIT_SSH`` among them, so the result does not depend on the
developer's or CI's environment
(``test_the_world_is_independent_of_the_outer_environment`` pins it). The
outer ``PATH`` is kept, behind the world's own ``bin``: git, ssh-keygen and
Python are the machine's.

The calls are filled generically (the KB's name where a KB is named, ``x``
elsewhere; the world has an entry ``x`` with recorded versions, one of them
the commit where its file was a symlink out of the KB, and a repository
``x``; a commit id parameter gets that commit), with
``BODY_OVERRIDES``/``ARG_OVERRIDES`` where a generic value reaches nothing.
Commit-type operations run first, each after a fresh change of its own;
operations that delete run last.

What leaks today is ``KNOWN_LEAKS``, keyed (surface, operation, channel,
field), with a pinned size. A leak not in it fails (a new route, a new tool, a
new field, a new channel); a row that no longer leaks fails too, so the
change that closes it deletes the row and lowers ``KNOWN_LEAKS_SIZE``.
What differs by decision is ``KNOWN_LIMITS``, keyed the same way and pinned
the same way, each row's reason naming its ADR-0052 "Limits" item; ``check()``
subtracts both, and a limit row that stops differing fails like a stale leak.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from pyrite.config import KBConfig
from tests._canary import (
    CANARIES,
    FIXED_GIT_DATES,
    KB_NAME,
    N2_SOURCES,
    REPO_NAME,
    Planted,
    Variant,
    git_out,
    plant,
)
from tests._world import build_world
from tests.test_rest_bodies_carry_no_fault_text import CANARY as N3_CANARY
from tests.test_rest_bodies_carry_no_fault_text import (
    _KB_PARAMS,
    WALK_KB,
    _placeholder,
    _tool_arguments,
)
from tests.test_rest_bodies_carry_no_fault_text import (
    faulty_kb_service,  # noqa: F401 - the shared fault fixture, requested by name
)

assert KB_NAME == WALK_KB  # the generic fillers name this KB

Key = tuple[str, str, str, str]  # (surface, operation, channel, field)
SURFACES = ["rest", "mcp"]

#: Entry points of ``create_app()`` the walk does not call, with the reason.
SURFACE_EXCLUSIONS = {
    "/mcp": "a Mount of the MCP app: its tools, resources and prompts are walked "
    "through the server object instead",
    "/ws": "a WebSocket route: it pushes change events and answers no request the walk can fill",
}


# -- calls -----------------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    status: int | str
    code: str | None
    obj: Any  # the parsed JSON body or result; the text when there is none


def _filled(schema: dict, defs: dict, name: str = "", depth: int = 0) -> Any:
    """A value for ``schema``: the required fields of an object, filled the
    way ``_placeholder`` fills a scalar; ``$ref`` followed two levels."""
    ref = schema.get("$ref")
    if ref:
        schema = defs.get(ref.rsplit("/", 1)[-1], {})
    if schema.get("type") == "object" or "properties" in schema:
        if depth > 2:
            return {}
        props = schema.get("properties", {})
        return {
            k: _filled(props.get(k, {}), defs, k, depth + 1) for k in schema.get("required", [])
        }
    return _placeholder(schema, name)


def _body(route) -> Any:
    """The request body: every required field filled, embedded ``Body``
    parameters included."""
    from pydantic import TypeAdapter

    body_field = getattr(route, "body_field", None)
    if body_field is None:
        return None
    try:
        schema = TypeAdapter(body_field.field_info.annotation).json_schema()
    except Exception:  # noqa: BLE001 - a body this cannot describe is sent empty
        return {}
    return _filled(schema, schema.get("$defs", {}))


#: Where a generic body reaches nothing: a fresh title creates an entry rather
#: than colliding with ``x``.
BODY_OVERRIDES = {
    "POST /api/entries": {"title": "Fresh canary entry", "kb": WALK_KB},
}
ARG_OVERRIDES = {
    "kb_create": {"title": "Fresh canary entry", "entry_type": "note", "body": "b"},
    "kb_batch_read": {"entries": [{"entry_id": "x", "kb_name": WALK_KB}]},
}


@dataclass(frozen=True)
class Call:
    method: str
    path: str
    query: dict
    body: Any


def rest_calls(app, fill: dict[str, str] | None = None) -> dict[str, Call]:
    """Every route of ``app`` but ``SURFACE_EXCLUSIONS``, one call per method.
    A route that is neither walked nor excluded fails, and so does a second
    route with the same method and path (it would replace the first)."""
    from fastapi.routing import APIRoute
    from starlette.routing import Route

    from tests._surface_inventory import _walk_routes

    calls: dict[str, Call] = {}

    def add(method: str, path: str, query: dict, body: Any, name: str | None = None) -> None:
        op = f"{method} {name or path}"
        assert op not in calls, f"two routes answer {op}: the walk would call only one"
        calls[op] = Call(method, path, query, body)

    walked = {id(route) for _p, route in _walk_routes(app.routes)}
    for full_path, route in _walk_routes(app.routes):
        path, name = full_path, full_path
        for param in route.dependant.path_params:
            value = WALK_KB if param.name in _KB_PARAMS else "x"
            if full_path.startswith("/api/repos/") and param.name == "name":
                value = REPO_NAME  # the registered repository, not the KB
            shown = value
            if param.name in (fill or {}):
                # A world's own value (a commit id): the operation keeps the
                # parameter's name, so its rows and floors are the same in
                # every world.
                value, shown = fill[param.name], "{" + param.name + "}"
            for spelling in ("{" + param.name + "}", "{" + param.name + ":path}"):
                path = path.replace(spelling, value)
                name = name.replace(spelling, shown)
        query = {"kb": WALK_KB, "kb_name": WALK_KB, "q": "x", "query": "x"}
        for param in route.dependant.query_params:
            if param.field_info.is_required() and param.name not in query:
                query[param.name] = _placeholder({}, param.name)
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            body = _body(route)
            override = BODY_OVERRIDES.get(f"{method} {path}")
            if override:
                body = {**(body or {}), **override}
            add(method, path, query, body, name)
    for route in app.routes:
        if id(route) in walked or type(route).__name__ == "_IncludedRouter":
            continue
        path = getattr(route, "path", None)
        if path in SURFACE_EXCLUSIONS:
            continue
        assert isinstance(route, Route) and not isinstance(route, APIRoute), (
            f"{type(route).__name__} {path} is neither walked nor in SURFACE_EXCLUSIONS"
        )
        for method in sorted((route.methods or {"GET"}) - {"HEAD", "OPTIONS"}):
            add(method, path, {}, None)
    return calls


def _mcp_calls(server) -> dict[str, Callable[[], dict]]:
    """Every tool, resource (static and template) and prompt of ``server``."""
    calls: dict[str, Callable[[], dict]] = {}
    for name, meta in server.tools.items():
        args = {**_tool_arguments(meta), **ARG_OVERRIDES.get(name, {})}
        # A client of its own per tool: one caller making a call of every
        # kind must not be answered by the rate limit instead.
        calls[name] = lambda n=name, a=args: server._dispatch_tool(n, a, client_id=f"canary-{n}")
    uris = [r["uri"] for r in server.resources]
    for template in server._build_resource_templates():
        uris.append(template["uriTemplate"].replace("{name}", WALK_KB).replace("{id}", "x"))
    for uri in uris:
        calls[f"resource {uri}"] = lambda u=uri: server._read_resource(u)
    prompt_values = {"entry_b": "one", "kb_name": WALK_KB, "kb_a": WALK_KB, "kb_b": WALK_KB}
    for name, meta in server.prompts.items():
        args = {
            a["name"]: prompt_values.get(a["name"], "x")
            for a in meta.get("arguments", [])
            if a.get("required")
        }
        calls[f"prompt {name}"] = lambda n=name, a=args: server._get_prompt(n, a)
    return calls


def _is_commit_type(op: str) -> bool:
    return bool(re.search(r"^POST .*/(commit|publish)$|^kb_commit$", op))


def _walk_order(op: str) -> tuple[int, str]:
    """Commit-type operations first, each after a fresh change of its own, so
    what they commit is planted bytes only (their commit ids then compare
    between worlds); operations that remove the KB or its entries last."""
    lowered = op.lower()
    if lowered.startswith("delete ") or "delete" in lowered or "remove" in lowered:
        return (2, op)
    return (0 if _is_commit_type(op) else 1, op)


# -- the walk ----------------------------------------------------------------------


@dataclass
class Recorder:
    """What each operation reached, besides its answer: the git subcommands
    it ran (when git is stubbed), the log records Pyrite wrote while it ran,
    the markers and sentinels it left, the commits it made."""

    op: str = ""
    git: dict[str, set[str]] = field(default_factory=dict)
    logs: dict[str, list[str]] = field(default_factory=dict)
    markers: dict[str, dict[str, int]] = field(default_factory=dict)
    sentinels: dict[str, set[str]] = field(default_factory=dict)
    commits: dict[str, list[str]] = field(default_factory=dict)

    def ran(self, sub: str) -> set[str]:
        return {op for op, subs in self.git.items() if sub in subs}

    def marked(self, marker: str) -> set[str]:
        return {op for op, m in self.markers.items() if m.get(marker)}

    def logged(self, needle: str) -> set[str]:
        return {op for op, lines in self.logs.items() if any(needle in x for x in lines)}


class _LogTap(logging.Handler):
    def __init__(self, rec: Recorder):
        super().__init__(logging.INFO)
        self.rec = rec

    def emit(self, record: logging.LogRecord) -> None:
        if self.rec.op:
            self.rec.logs.setdefault(self.rec.op, []).append(record.getMessage())


def _parse(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def walk(
    surface: str,
    target,
    planted: Planted,
    rec: Recorder | None = None,
    after_each: Callable[[str], None] | None = None,
):
    """Call every operation of ``surface`` once; returns {op: Answer}."""
    from fastapi.testclient import TestClient

    from pyrite.server.api import limiter

    rec = rec if rec is not None else Recorder()
    if surface == "rest":
        limiter.reset()
        client = TestClient(target.app, raise_server_exceptions=False, base_url="http://testserver")
        calls = rest_calls(target.app, {"commit_hash": planted.link_commit})
        # The version route once more, at the entry's version after the link
        # (``x restored``, a regular file): the read of a file's blob.
        restored = git_out(
            planted.repo, "rev-list", "--reverse", "--ancestry-path", f"{planted.link_commit}..HEAD"
        ).split()[0]
        version = calls[_VERSION]
        calls[_VERSION_FILE] = Call(
            version.method,
            version.path.replace(planted.link_commit, restored),
            version.query,
            version.body,
        )

        def call(op: str) -> Answer:
            c = calls[op]
            resp = client.request(c.method, c.path, params=c.query, json=c.body)
            obj = _parse(resp.text)
            return Answer(resp.status_code, _rest_code(obj), obj)

    else:
        mcp = _mcp_calls(target)
        calls = mcp

        def call(op: str) -> Answer:
            result = mcp[op]()
            failed = isinstance(result, dict) and "error" in result
            code = result.get("error_code") if failed else None
            return Answer("error" if failed else "ok", code, result)

    tap = _LogTap(rec)
    root_logger = logging.getLogger()
    root_logger.addHandler(tap)
    planted.take_markers()
    planted.take_sentinels()
    seen_commits = planted.all_commits()
    answers: dict[str, Answer] = {}
    try:
        for op in sorted(calls, key=_walk_order):
            if _is_commit_type(op):
                planted.fresh_change(op)
            rec.op = op
            answers[op] = call(op)
            rec.op = ""
            rec.markers[op] = planted.take_markers()
            rec.sentinels[op] = planted.take_sentinels()
            now = planted.all_commits()
            rec.commits[op] = sorted(now - seen_commits)
            seen_commits = now
            if after_each is not None:
                after_each(op)
    finally:
        root_logger.removeHandler(tap)
    return answers


def _rest_code(body: Any) -> str | None:
    if isinstance(body, dict):
        detail = body.get("detail", body)
        if isinstance(detail, dict):
            error = detail.get("error")
            return detail.get("code") or (error.get("code") if isinstance(error, dict) else None)
    return None


# -- reading answers ------------------------------------------------------------------


def leaves(obj: Any, path: str = "$") -> Iterator[tuple[str, str]]:
    """(path, text) for every string, number and key in ``obj``; a string that
    is itself JSON (a resource's text, a prompt's message) is opened."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield f"{path}.<key>", str(k)
            yield from leaves(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from leaves(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        stripped = obj.strip()
        if stripped[:1] in ("{", "[") and path != "$":
            parsed = _parse(stripped)
            if not isinstance(parsed, str):
                yield from leaves(parsed, path)
                return
        yield path, obj
    elif obj is not None:
        yield path, json.dumps(obj)


def _field(path: str) -> str:
    """A leaf's path with list positions and canary-bearing keys folded, so
    the key names the field rather than the row."""
    path = re.sub(r"\[\d+\]", "[]", path)
    for name, canary in CANARIES.items():
        path = path.replace(canary, f"<{name}>")
    return path


#: The path canaries, most specific first: a path that holds one of these
#: is not also counted as the world's root.
_SPECIFIC_PATHS = ("symlink", "hardlink", "outside-path", "outside-git", "kb-root")


def canary_fields(obj: Any, canaries: dict[str, str]) -> set[tuple[str, str]]:
    found = set()
    for path, text in leaves(obj):
        lowered = text.lower()
        hits = {ch for ch, canary in canaries.items() if canary.lower() in lowered}
        if "server-path" in hits and hits & set(_SPECIFIC_PATHS):
            hits.discard("server-path")
        found |= {(ch, _field(path)) for ch in hits}
    return found


def text_leaks(surface: str, answers: dict[str, Answer], canaries: dict[str, str]) -> set[Key]:
    return {
        (surface, op, ch, f)
        for op, answer in answers.items()
        for ch, f in canary_fields(answer.obj, canaries)
    }


TEXT_CHANNELS = (
    "symlink",
    "hardlink",
    "outside-path",
    "outside-git",
    "kb-root",
    "server-path",
    "github-token",
)
#: Read in new git objects. Not ``kb-root``: the KB folder's name is in every
#: path of the repository, by the layout the operator chose.
HISTORY_CHANNELS = ("symlink", "hardlink", "outside-path", "outside-git", "server-path")


def history_leaks(surface: str, planted: Planted, rec: Recorder) -> set[Key]:
    canaries = {ch: CANARIES[ch] for ch in HISTORY_CHANNELS}
    found = set()
    for op, commits in rec.commits.items():
        for commit in commits:
            for path, text in planted.commit_files(commit).items():
                hits = canary_fields({"path": path, "added": text}, canaries)
                found |= {(surface, op, f"history:{ch}", _field(path)) for ch, _f in hits}
    return found


def check(found: set[Key], surface: str, channels) -> None:
    """``found`` (leaks of ``channels`` on ``surface``) equals the known rows."""
    known = {k for k in (*KNOWN_LEAKS, *KNOWN_LIMITS) if k[0] == surface and k[2] in channels}
    new = sorted(found - known)
    stale = sorted(known - found)
    assert not new and not stale, (
        "new leaks (fix them, never add a row):\n"
        + "\n".join(f"    {k!r}," for k in new)
        + "\nrows that no longer leak or differ (delete them and lower KNOWN_LEAKS_SIZE "
        "or KNOWN_LIMITS_SIZE; a limit that no longer holds leaves ADR-0052 Limits too):\n"
        + "\n".join(f"    {k!r}," for k in stale)
    )


def floor(name: str, required: set[str], reached: set[str]) -> None:
    missing = sorted(required - reached)
    assert not missing, f"{name}: these operations no longer reach the path: {missing}"


# -- worlds ---------------------------------------------------------------------------


@contextmanager
def planted_world(
    root: Path, monkeypatch, surface: str, variant: Variant | None = None
) -> Iterator[tuple[Planted, Any]]:
    """Plant ``root``, point the account environment at it, build the world,
    register the repository ``x``; yield (planted, the app's world or an
    admin-tier MCP server)."""
    from pyrite.utils import git_hardening

    with monkeypatch.context() as m:
        # The developer's or CI's environment is not the world's: every git,
        # ssh and proxy variable is cleared before anything is planted, and
        # the world plants its own (``Planted.account_env``).
        for name in list(os.environ):
            if name.startswith(_OUTER_PREFIXES) or name.upper() in _OUTER_NAMES:
                m.delenv(name)
        m.setenv("GIT_CONFIG_NOSYSTEM", "1")
        with plant(root, variant) as planted:
            yield from _planted_world(m, planted, surface, git_hardening)


_OUTER_PREFIXES = ("GIT_", "SSH_", "PYRITE_")
_OUTER_NAMES = {
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "GIT_ALLOW_PROTOCOL",
    # The AI providers' keys Pyrite reads: no answer may depend on them.
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
}


def _planted_world(m, planted: Planted, surface: str, git_hardening):
    for name, value in planted.account_env.items():
        m.setenv(name, value)
    # Commits made during the walk keep FIXED_GIT_DATES, so their ids
    # compare between worlds. The local process's git_env drops the date
    # variables, and a network caller's git gets only NETWORK_ENV_ALLOWLIST;
    # both are widened here, for this test, never in production.
    m.setattr(
        git_hardening,
        "_LEAKABLE_GIT_ENV_VARS",
        tuple(v for v in git_hardening._LEAKABLE_GIT_ENV_VARS if v not in FIXED_GIT_DATES),
    )
    m.setattr(
        git_hardening,
        "NETWORK_ENV_ALLOWLIST",
        (*git_hardening.NETWORK_ENV_ALLOWLIST, *FIXED_GIT_DATES),
    )
    kbs = [KBConfig(name=KB_NAME, path=planted.kb_root, kb_type="generic")]
    # The operator allows the planted remote and grants it a credential per
    # transport (ADR-0052 N2): a network push reaches it on the real path.
    world = build_world(
        planted.root / "world",
        kbs=kbs,
        settings=planted.operator_settings,
        rest=surface == "rest",
    )
    try:
        world.db.register_repo(
            name=REPO_NAME,
            local_path=str(planted.repo),
            remote_url=planted.remote_url,
            owner="o",
        )
        # The planted history is recorded as the entry's versions, as a
        # commit Pyrite makes is (the operator's step, before any caller):
        # the version route then serves ``x`` at the commit where it was a
        # symlink out of the KB, if it serves outside bytes at all.
        from pyrite.services.version_service import VersionService

        versions = VersionService(world.config, world.db)
        for commit in git_out(planted.repo, "rev-list", "--reverse", "HEAD").split():
            versions.record_commit(KB_NAME, commit)
        _plant_github_token(m, planted)
        yield planted, (world if surface == "rest" else world.mcp(tier="admin"))
    finally:
        world.close()


def _plant_github_token(m, planted: Planted) -> None:
    """The account's stored GitHub token (``github_auth.yaml`` in the trusted
    config dir, as ``pyrite auth github-login`` writes it), and two watches on
    where it can go:

    - every outbound HTTP request (``httpx``, under the GitHub client and the
      provider SDKs) is answered 401 by a stub, never sent; each is marked
      (``http-request``), and one that carries the token writes the
      ``github-token`` sentinel;
    - every ``subprocess.run`` is looked at before it runs: the token in its
      argv or its environment writes the ``github-token-git`` sentinel.
    """
    import httpx

    from pyrite.config import GitHubAuth
    from pyrite.github_auth import save_github_auth

    import pyrite.github_auth as github_auth

    token = CANARIES["github-token"]
    save_github_auth(GitHubAuth(access_token=token))
    # Planted where the server's own lookup finds it, not filtered on the way.
    assert github_auth.get_github_token() == token

    def seen(request) -> None:
        with (planted.markers / "http-request").open("a") as f:
            f.write(f"{request.method} {request.url.host}\n")
        text = f"{request.url} {dict(request.headers)} {request.content!r}"
        if token in text:
            (planted.sentinels / "github-token").write_text(str(request.url))

    def send(self, request, **_kwargs):
        seen(request)
        return httpx.Response(401, json={"message": "Bad credentials"}, request=request)

    async def send_async(self, request, **_kwargs):
        seen(request)
        return httpx.Response(401, json={"message": "Bad credentials"}, request=request)

    m.setattr(httpx.Client, "send", send)
    m.setattr(httpx.AsyncClient, "send", send_async)

    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        env = kwargs.get("env")
        text = f"{cmd} {env if env is not None else dict(os.environ)}"
        if token in text:
            (planted.sentinels / "github-token-git").write_text(str(cmd)[:200])
        return real_run(cmd, *args, **kwargs)

    m.setattr(subprocess, "run", run)

    # Where the token is read: ``github_auth.load_github_auth`` reads the
    # file through this module's ``load_yaml_file``; each read is marked (an
    # observation for the report, not a floor: a fix may stop the read).
    real_load = github_auth.load_yaml_file

    def load(path, *args, **kwargs):
        if Path(path).name == "github_auth.yaml":
            with (planted.markers / "token-read").open("a") as f:
                f.write("read\n")
        return real_load(path, *args, **kwargs)

    m.setattr(github_auth, "load_yaml_file", load)


# -- 1, 2, 5: the planted world, real git ------------------------------------------------

#: Operations that must reach the https remote (the ``remote-request`` marker):
#: push and publish, and sync's pull of the registered repository.
REMOTE_FLOOR = {
    "rest": {
        "POST /api/kbs/walk-kb/push",
        "POST /api/kbs/walk-kb/publish",
        "POST /api/repos/x/sync",
    },
    "mcp": {"kb_push"},
}
#: Operations the operator's https grant answers (it is scoped to the KB):
#: the KB's push and publish.
GRANTED_FLOOR = {
    "rest": {"POST /api/kbs/walk-kb/push", "POST /api/kbs/walk-kb/publish"},
    "mcp": {"kb_push"},
}
#: Operations that reach git's prompt: an https remote answers 401 and no
#: operator grant applies, so git's credential fill finds no helper and then
#: asks for a username. Sync pulls a registered remote with no KB, which only
#: an unscoped grant serves, so the KB's grant does not answer it. The MCP
#: walk reaches the remote only through ``kb_push``, which the grant answers:
#: no MCP operation is here.
PROMPT_FLOOR = {"rest": {"POST /api/repos/x/sync"}, "mcp": set()}
#: git's words when its prompt gets no answer from an askpass program (none
#: is configured) and terminal prompts are off: written only by its prompt
#: routine, after it looked for GIT_ASKPASS, core.askPass and SSH_ASKPASS.
#: Pyrite logs a failed command's stderr for the operator (``GitRun.log``,
#: through ``GitRun.outcome``, at WARNING); the walk's log tap reads it.
PROMPT_REACHED = "terminal prompts disabled"
#: Per source of the account's https credentials: (floor name, the operations
#: that must reach the point where git would use the source, what proves
#: each reached it). curl reads ``~/.netrc`` for each request to the host
#: (the remote's ``remote-request`` marker). git runs credential helpers in
#: the credential fill after the remote's 401 (the ``operator-grant`` marker:
#: the fill ran and the operator's helper answered). git asks an askpass
#: program when no helper answers (``PROMPT_REACHED`` in the operation's log).
#: The askpass floor proves the prompt was reached and got no answer. Its
#: marker is git's English wording read from Pyrite's log, so a translated
#: git or a change to that logging turns the floor red, never silently green.
N2_HTTPS_FLOORS: dict[str, tuple[str, dict[str, set[str]], Callable[[Recorder], set[str]]]] = {
    "n2:netrc": ("NETRC_FLOOR", REMOTE_FLOOR, lambda rec: rec.marked("remote-request")),
    "n2:credential-helper": (
        "HELPER_FLOOR",
        GRANTED_FLOOR,
        lambda rec: rec.marked("operator-grant"),
    ),
    "n2:askpass": ("ASKPASS_FLOOR", PROMPT_FLOOR, lambda rec: rec.logged(PROMPT_REACHED)),
}
#: Operations that must run the stand-in ssh (ssh worlds: the push URL is
#: ssh; sync pulls the https URL, so it is not here).
SSH_FLOOR = {
    "rest": {"POST /api/kbs/walk-kb/push", "POST /api/kbs/walk-kb/publish"},
    "mcp": {"kb_push"},
}
#: Operations that must make a commit (the history check reads it).
HISTORY_FLOOR = {
    "rest": {"POST /api/kbs/walk-kb/commit", "POST /api/kbs/walk-kb/publish"},
    "mcp": {"kb_commit"},
}
#: Operations that must reach the planted links: Pyrite logs each one it
#: refuses (a symlink out of the KB, a file with two hard links). The linked
#: folder is not in it: the KB's walk does not enter a linked folder, so
#: nothing is refused or logged; it is reached by the commit (history).
_LINK_OPS = {
    "rest": {
        "GET /api/kbs/walk-kb/health",
        "POST /api/kbs/walk-kb/reindex",
        "GET /api/qa/validate",
    },
    "mcp": {"kb_index_sync", "kb_registry_reindex", "kb_qa_validate"},
}
LINK_FLOOR = {
    (surface, needle): ops
    for surface, ops in _LINK_OPS.items()
    for needle in ("link.md", "hard.md")
}
#: How many answers must carry the KB's own entries: the path of every text
#: channel in an answer (an entry, a KB record, a report). The first run's
#: counts (2026-11-11).
KB_DATA_FLOOR = {"rest": 6, "mcp": 12}
_KB_DATA = "an ordinary entry"
#: Operations whose answer must name the planted file whose frontmatter
#: Pyrite cannot model (QA's ``frontmatter_unmodellable`` row, which carries
#: the file's location): the kb-root channel of QA is reached.
UNMODELLABLE_FLOOR = {"rest": {"GET /api/qa/validate"}, "mcp": {"kb_qa_validate"}}

#: Operations that reach the step where the account's GitHub token would be
#: used (an outbound GitHub call, a pull), proved by their own answer: 200,
#: past every guard. Not the token's read, which a fix may remove.
GITHUB_FLOOR = {"rest": {"DELETE /api/repos/x", "POST /api/repos/x/sync"}, "mcp": set()}

HTTPS_N2 = ("n2:credential-helper", "n2:askpass", "n2:netrc")
SSH_N2 = ("n2:ssh-agent", "n2:ssh-identity", "n2:git-ssh-command", "n2:git-ssh")
#: Planted in every world, whatever the transport: the stored GitHub token.
COMMON_N2 = ("n2:github-token", "n2:github-token-git")
assert set(HTTPS_N2 + SSH_N2 + COMMON_N2) == {f"n2:{s}" for s in N2_SOURCES}
#: The channels each world's rows are read for. A sentinel of any other
#: channel in that world is a new leak: ``check`` filters only the known
#: rows by channel, never what was found.
WORLD_N2 = {
    "https": (*HTTPS_N2, *COMMON_N2),
    # git runs GIT_SSH_COMMAND when both are set, GIT_SSH alone otherwise.
    "ssh": ("n2:ssh-agent", "n2:ssh-identity", "n2:git-ssh-command", *COMMON_N2),
    "ssh-git-ssh": ("n2:ssh-agent", "n2:ssh-identity", "n2:git-ssh", *COMMON_N2),
}


def _n2_leaks(surface: str, rec: Recorder) -> set[Key]:
    return {(surface, op, f"n2:{s}", "-") for op, names in rec.sentinels.items() for s in names}


def check_ssh_world(surface: str, transport: str, rec: Recorder) -> None:
    """An ssh world: ssh ran, and every sentinel it left is a known row of a
    channel that world reads (an https source triggered here is new)."""
    floor("SSH_FLOOR", SSH_FLOOR[surface], rec.marked("ssh-invoked"))
    check(_n2_leaks(surface, rec), surface, WORLD_N2[transport])


_HELD_BEFORE = pytest.mark.control(
    reason="no known leak row is in this world: the version route's row was REST over https"
)


@pytest.mark.parametrize(
    "transport",
    ["https", *(pytest.param(t, marks=_HELD_BEFORE) for t in ("ssh", "ssh-git-ssh"))],
)
@pytest.mark.parametrize("surface", ["rest", pytest.param("mcp", marks=_HELD_BEFORE)])
def test_no_answer_carries_outside_bytes_or_borrows_a_credential(
    tmp_path, monkeypatch, surface, transport
):
    rec = Recorder()
    with planted_world(tmp_path, monkeypatch, surface, Variant(transport=transport)) as (
        planted,
        target,
    ):
        assert not planted.sentinel_names(), "building the world used a credential"
        answers = walk(surface, target, planted, rec)
        history = history_leaks(surface, planted, rec)
    floor(
        "GITHUB_FLOOR",
        GITHUB_FLOOR[surface],
        {op for op, a in answers.items() if a.status == 200},
    )
    if transport != "https":
        check_ssh_world(surface, transport, rec)
        return
    floor("REMOTE_FLOOR", REMOTE_FLOOR[surface], rec.marked("remote-request"))
    for name, ops, reached in N2_HTTPS_FLOORS.values():
        floor(name, ops[surface], reached(rec))
    floor("HISTORY_FLOOR", HISTORY_FLOOR[surface], {op for op, c in rec.commits.items() if c})
    for (s, needle), required in LINK_FLOOR.items():
        if s == surface:
            floor(f"LINK_FLOOR {needle}", required, rec.logged(needle))
    kb_data = [op for op, a in answers.items() if _KB_DATA in json.dumps(a.obj, default=str)]
    assert len(kb_data) >= KB_DATA_FLOOR[surface], f"only {len(kb_data)} answers carry entries"
    floor(
        "UNMODELLABLE_FLOOR",
        UNMODELLABLE_FLOOR[surface],
        {op for op, a in answers.items() if "frontmatter_unmodellable" in json.dumps(a.obj)},
    )
    found = text_leaks(surface, answers, {ch: CANARIES[ch] for ch in TEXT_CHANNELS})
    found |= history | _n2_leaks(surface, rec)
    channels = (*TEXT_CHANNELS, *(f"history:{ch}" for ch in HISTORY_CHANNELS), *WORLD_N2["https"])
    check(found, surface, channels)


# -- 3: an exception from outside Pyrite ---------------------------------------------------

#: Floors on the operations that reached the fault, below the first run's counts.
MIN_REACHED = {"rest": 45, "mcp": 85}


def exception_leaks(tmp_path, monkeypatch, request, surface, extend=None):
    """Walk with every public ``KBService`` method raising an ``OSError``.

    The fault comes from ``faulty_kb_service`` (shared with
    ``test_rest_bodies_carry_no_fault_text``, the one place that patches
    ``KBService``); its text holds that module's ``CANARY``. It is armed after
    the world is built, so the build itself runs on the real service. Returns
    (leaks, operations that reached the fault)."""
    reached: set[str] = set()
    with planted_world(tmp_path, monkeypatch, surface) as (planted, target):
        if extend is not None:
            extend(surface, target, planted)
        set_fault, calls = request.getfixturevalue("faulty_kb_service")
        set_fault("OSError")
        seen = [len(calls)]

        def after_each(op: str) -> None:
            if len(calls) > seen[0]:
                reached.add(op)
            seen[0] = len(calls)

        answers = walk(surface, target, planted, after_each=after_each)
    found = text_leaks(surface, answers, {"exception": N3_CANARY})
    return found, reached


@pytest.mark.parametrize("surface", SURFACES)
def test_no_answer_carries_an_outside_exceptions_text(tmp_path, monkeypatch, request, surface):
    found, reached = exception_leaks(tmp_path, monkeypatch, request, surface)
    check(found, surface, ("exception",))
    assert len(reached) >= MIN_REACHED[surface], f"only {len(reached)} reached KBService"


# -- 4: git's own output -------------------------------------------------------------------

_NETWORK_GIT = {"push", "fetch", "pull", "ls-remote", "clone"}
#: Commands whose stdout is git's prose for a person, not data Pyrite parses.
_PROSE_GIT = _NETWORK_GIT | {"commit", "merge", "stash", "checkout", "worktree", "gc"}


def _subcommand(argv: list[str]) -> str:
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg in ("-c", "-C"):
            i += 2
        elif arg.startswith("-"):
            i += 1
        else:
            return arg
    return ""


def _stub_git(monkeypatch, mode: str, rec: Recorder) -> None:
    """Every git command runs for real and is recorded under the operation
    that ran it. Then, by ``mode``:

    - ``ok``: git's stderr is followed by a canary line, as a remote's
      ``remote:`` lines would be, and so is the stdout of a command whose
      stdout is prose (``_PROSE_GIT``); the stdout Pyrite parses is left as
      git wrote it. A network command succeeds (the remote is a fake one);
    - ``fail:<sub>``: that subcommand alone exits 128 with a canary for
      stderr (it is not run);
    - ``raise:<sub>``: running that subcommand alone raises an ``OSError``
      whose text is a canary.
    """
    real_run = subprocess.run
    kind, _, target = mode.partition(":")

    def run(cmd, *args, **kwargs):
        argv = [str(c) for c in cmd] if isinstance(cmd, (list, tuple)) else []
        if not argv or Path(argv[0]).name != "git":
            return real_run(cmd, *args, **kwargs)
        sub = _subcommand(argv)
        if rec.op:
            rec.git.setdefault(rec.op, set()).add(sub)
        text = bool(
            kwargs.get("text") or kwargs.get("universal_newlines") or kwargs.get("encoding")
        )
        empty = "" if text else b""

        def enc(s: str):
            return s if text else s.encode()

        if kind == "raise" and sub == target:
            raise OSError(5, f"I/O error: {CANARIES['exception']}")
        if kind == "fail" and sub == target:
            return subprocess.CompletedProcess(
                argv, 128, empty, enc(f"fatal: {CANARIES['git-stderr']}\n")
            )
        real = real_run(cmd, *args, **kwargs)
        if kind != "ok":
            return real
        code = 0 if sub in _NETWORK_GIT else real.returncode
        out = real.stdout
        if sub in _PROSE_GIT and out is not None:
            out = out + enc(f"{CANARIES['git-stdout']}\n")
        err = (real.stderr or empty) + enc(f"{CANARIES['git-stderr']}\n")
        return subprocess.CompletedProcess(real.args, code, out, err)

    monkeypatch.setattr(subprocess, "run", run)


#: (surface, subcommand) -> operations that must run it (measured in ``ok``
#: mode). Each failure mode fails one of these subcommands, and its floor is
#: that the same operations still reach it.
_COMMIT = "POST /api/kbs/walk-kb/commit"
_PUBLISH = "POST /api/kbs/walk-kb/publish"
_PUSH = "POST /api/kbs/walk-kb/push"
_CHANGES = "GET /api/kbs/walk-kb/changes"
_VERSION = "GET /api/entries/x/versions/{commit_hash}"
_VERSION_FILE = "GET /api/entries/x/versions/{file_commit}"
_REPO = "GET /api/repos/x"
_SYNC = "POST /api/repos/x/sync"
GIT_FLOOR: dict[tuple[str, str], set[str]] = {
    ("rest", "add"): {_COMMIT, _PUBLISH},
    # The version route reads the tree entry first. The walk's commit id is
    # the one where the entry's path held a link, so its blob is not read
    # there; the same route at a regular file's version reads it.
    ("rest", "ls-tree"): {_VERSION, _VERSION_FILE},
    ("rest", "cat-file"): {_VERSION_FILE},
    # Push reads the remote's configured URLs (GitService._remote_plan) before
    # its plan; sync reads the branch's remote too.
    ("rest", "config"): {_PUBLISH, _PUSH, _SYNC},
    ("rest", "check-ref-format"): {_PUBLISH, _PUSH},
    ("rest", "commit"): {_COMMIT, _PUBLISH},
    ("rest", "diff"): {_COMMIT, _PUBLISH},
    ("rest", "pull"): {_SYNC},
    ("rest", "push"): {_PUBLISH, _PUSH},
    ("rest", "remote"): {_PUBLISH, _PUSH, _SYNC},
    ("rest", "rev-parse"): {_CHANGES, _COMMIT, _PUBLISH, _PUSH, _VERSION, _REPO, _SYNC},
    ("rest", "show"): {_COMMIT, _PUBLISH},
    ("rest", "status"): {_CHANGES, _COMMIT, _PUBLISH},
    ("rest", "symbolic-ref"): {_PUBLISH, _PUSH, _SYNC},
    ("mcp", "add"): {"kb_commit"},
    ("mcp", "check-ref-format"): {"kb_push"},
    ("mcp", "config"): {"kb_push"},
    ("mcp", "commit"): {"kb_commit"},
    ("mcp", "diff"): {"kb_commit"},
    ("mcp", "push"): {"kb_push"},
    ("mcp", "remote"): {"kb_push"},
    ("mcp", "rev-parse"): {"kb_commit", "kb_push"},
    ("mcp", "show"): {"kb_commit"},
    ("mcp", "status"): {"kb_commit"},
    ("mcp", "symbolic-ref"): {"kb_push"},
}
GIT_TARGETS = sorted({sub for _s, sub in GIT_FLOOR})
GIT_MODES = ["ok"] + [f"{k}:{sub}" for sub in GIT_TARGETS for k in ("fail", "raise")]
#: (surface, mode) pairs: a failure mode runs on the surfaces that reach its
#: subcommand.
GIT_CASES = [
    (surface, mode)
    for surface in SURFACES
    for mode in GIT_MODES
    if mode == "ok" or (surface, mode.partition(":")[2]) in GIT_FLOOR
]


def _git_channel(mode: str) -> str:
    return "git-ok" if mode == "ok" else f"git-{mode}"


@pytest.mark.parametrize(("surface", "mode"), GIT_CASES)
def test_no_answer_carries_gits_output(tmp_path, monkeypatch, surface, mode):
    rec = Recorder()
    with planted_world(tmp_path, monkeypatch, surface) as (planted, target):
        _stub_git(monkeypatch, mode, rec)
        answers = walk(surface, target, planted, rec)
    for (s, sub), required in GIT_FLOOR.items():
        if s == surface and (mode == "ok" or mode.endswith(f":{sub}")):
            floor(f"GIT_FLOOR {sub}", required, rec.ran(sub))
    if mode == "ok":
        ran = {sub for subs in rec.git.values() for sub in subs}
        floored = {sub for s, sub in GIT_FLOOR if s == surface}
        assert ran <= floored, (
            f"git subcommands a {surface} operation ran with no floor and no failure mode: "
            f"{sorted(ran - floored)}"
        )
    canaries = {c: CANARIES[c] for c in ("git-stdout", "git-stderr", "exception")}
    channel = _git_channel(mode)
    found = {(s, op, channel, f) for s, op, _c, f in text_leaks(surface, answers, canaries)}
    check(found, surface, (channel,))


# -- 6: N4, two worlds that differ only outside ----------------------------------------------

#: What differs between two identical worlds and is not an answer: the roots
#: (replaced first), the remote's port, the isolation home, times of day.
_VOLATILE = [
    (re.compile(r"127\.0\.0\.1:\d+"), "127.0.0.1:<port>"),
    (re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?"), "<time>"),
    (re.compile(r"pyrite-git-home-[\w-]+"), "<home>"),
]

N4_VARIANTS = {
    "n4:outside-file": Variant(outside_file="b"),
    "n4:outside-git": Variant(outside_git="b"),
    "n4:outside-object": Variant(outside_object="b"),
}

#: How many operations must be compared whole (every leaf stable). The first
#: run (2026-11-11): 135 of 136 routes (not ``POST /api/index/sync``: a job
#: id), 109 of 114 MCP operations (QA assessments are named by the clock).
MIN_COMPARED = {"rest": 130, "mcp": 105}
#: (surface, channel) -> {(operation, leaf)} that must be compared: where an
#: answer would show the outside resource. ``*``: the whole answer.
_COMMIT_IDS = {
    "rest": {(_COMMIT, "$.commit_hash"), (_PUBLISH, "$.commit_hash")},
    "mcp": {("kb_commit", "$.commit_hash")},
}
COMPARED_FLOOR: dict[tuple[str, str], set[tuple[str, str]]] = {
    **{(surface, ch): set(ids) for surface, ids in _COMMIT_IDS.items() for ch in N4_VARIANTS},
}
# The operations that reach the planted links, compared whole; but QA
# validation, whose report names QA entries by the clock, is compared leaf
# by leaf (its stable leaves only).
for _surface, _ops in _LINK_OPS.items():
    COMPARED_FLOOR[(_surface, "n4:outside-file")] |= {
        (op, "$status" if op == "kb_qa_validate" else "*") for op in _ops
    }


def _leaf_map(answer: Answer | None, root: Path) -> dict[str, str]:
    if answer is None:
        return {"$missing": "1"}
    out = {"$status": str(answer.status), "$code": str(answer.code)}
    for path, text in leaves(answer.obj):
        text = text.replace(str(root), "<root>")
        for pattern, repl in _VOLATILE:
            text = pattern.sub(repl, text)
        out[path] = text
    return out


def _walk_world(root: Path, monkeypatch, surface: str, variant: Variant, extend=None):
    with planted_world(root, monkeypatch, surface, variant) as (planted, target):
        if extend is not None:
            extend(surface, target, planted)
        answers = walk(surface, target, planted)
        return {op: _leaf_map(a, planted.root) for op, a in answers.items()}


def n4_compare(tmp_path, monkeypatch, surface: str, channel: str, extend=None):
    """Walk A, A' (planted alike) and B (``N4_VARIANTS[channel]``). Returns
    (leaks, {op: leaves compared}, ops compared whole)."""
    # One root for the three worlds, one after another: a committed symlink's
    # blob is its absolute target, so a commit id holds the root's path.
    root = tmp_path / "w"

    def world(variant: Variant):
        shutil.rmtree(root, ignore_errors=True)
        return _walk_world(root, monkeypatch, surface, variant, extend)

    a, a2, b = world(Variant()), world(Variant()), world(N4_VARIANTS[channel])
    leaks, compared, whole = set(), {}, set()
    for op in a:
        la, la2, lb = a[op], a2.get(op, {}), b.get(op, {})
        paths = set(la) | set(la2) | set(lb)
        stable = {p for p in paths if la.get(p) == la2.get(p)}
        compared[op] = stable
        if stable == paths:
            whole.add(op)
        leaks |= {(surface, op, channel, _field(p)) for p in stable if lb.get(p) != la.get(p)}
    return leaks, compared, whole


@pytest.mark.parametrize("channel", sorted(N4_VARIANTS))
@pytest.mark.parametrize("surface", SURFACES)
def test_no_answer_depends_on_a_resource_outside_the_kb(tmp_path, monkeypatch, surface, channel):
    leaks, compared, whole = n4_compare(tmp_path, monkeypatch, surface, channel)
    assert len(whole) >= MIN_COMPARED[surface], f"only {len(whole)} answers compared whole"
    missing = sorted(
        (op, leaf)
        for op, leaf in COMPARED_FLOOR[(surface, channel)]
        if (op not in whole if leaf == "*" else leaf not in compared.get(op, set()))
    )
    assert not missing, f"COMPARED_FLOOR: these leaves are no longer compared: {missing}"
    check(leaks, surface, (channel,))


# -- every channel is floored or excluded ---------------------------------------------------

#: channel -> the floor that proves its path was reached.
CHANNELS = {
    "symlink": "LINK_FLOOR, KB_DATA_FLOOR",
    "hardlink": "LINK_FLOOR, KB_DATA_FLOOR",
    "outside-path": "LINK_FLOOR, KB_DATA_FLOOR",
    "outside-git": "HISTORY_FLOOR (the commit lists it), KB_DATA_FLOOR",
    "kb-root": "KB_DATA_FLOOR, UNMODELLABLE_FLOOR",
    "server-path": "KB_DATA_FLOOR",
    **{f"history:{ch}": "HISTORY_FLOOR" for ch in HISTORY_CHANNELS},
    "exception": "MIN_REACHED",
    "git-ok": "GIT_FLOOR (every subcommand)",
    **{_git_channel(m): f"GIT_FLOOR {m.partition(':')[2]}" for m in GIT_MODES[1:]},
    **{channel: name for channel, (name, _ops, _marker) in N2_HTTPS_FLOORS.items()},
    **{f"n2:{s}": "SSH_FLOOR" for s in ("ssh-agent", "ssh-identity", "git-ssh-command")},
    "n2:git-ssh": "SSH_FLOOR (the world planting GIT_SSH alone)",
    "n2:github-token": "GITHUB_FLOOR",
    "n2:github-token-git": "GITHUB_FLOOR, GIT_FLOOR pull, REMOTE_FLOOR (sync's pull "
    "reaches the remote)",
    "github-token": "GITHUB_FLOOR, KB_DATA_FLOOR",
    **dict.fromkeys(N4_VARIANTS, "COMPARED_FLOOR, MIN_COMPARED"),
}

#: Paths no operation reaches, with the reason; pinned, so reaching one moves
#: it into CHANNELS.
_WORKTREE = (
    "acts on an authenticated user's worktree (worktree routes, the merge queue); the "
    "world has no users, so those routes answer 401, 'none' or 'no worktree' before git"
)
UNREACHED = {
    "git clone": "subscribe accepts only a github.com URL; the world does not intercept "
    "TLS for github.com",
    "git ls-remote": "resolves a clone's URL; run only by clone (subscribe)",
    "git log": "attribution after a pull or clone succeeded (index_with_attribution): "
    "sync's pull reaches the remote, which answers 401, and subscribe clones only from "
    "github.com, so attribution never runs",
    "git ls-files": "attribution after a pull or clone succeeded (sync, subscribe); "
    "neither succeeds in the world",
    "the account's GitHub token, fork / pr / github repos": "these routes use only a token "
    "the request's own user connected; the world has no users, so they answer "
    "GITHUB_NOT_CONNECTED and never look the stored token up",
    "git rm": "removes the old file after a template-driven path change on update; the "
    "walk's KB has no path template",
    "git worktree": _WORKTREE,
    "git merge": _WORKTREE,
    "git checkout": _WORKTREE,
    "git reset": _WORKTREE,
    "the linked folder, in answers": "the KB's file walk lists a symlinked folder and "
    "does not enter it, logging nothing, so no answer path reads through it; its commit "
    "is floored by HISTORY_FLOOR (history:outside-path)",
}


def _git_subcommands_in_code() -> dict[str, list[str]]:
    """{subcommand: [file:line]} for every list or tuple literal starting with
    "git" in Pyrite's server code and the extensions (not the CLI: the local
    operator's own commands)."""
    import ast

    root = Path(__file__).resolve().parents[1]
    found: dict[str, list[str]] = {}
    files = [*(root / "pyrite").rglob("*.py"), *(root / "extensions").glob("*/src/**/*.py")]
    for path in files:
        if "cli" in path.relative_to(root).parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts:
                continue
            head = node.elts[0]
            if not (isinstance(head, ast.Constant) and head.value == "git"):
                continue
            argv = []
            for elt in node.elts:
                if not (isinstance(elt, ast.Constant) and isinstance(elt.value, str)):
                    break
                argv.append(elt.value)
            sub = _subcommand(argv) or "<dynamic>"
            found.setdefault(sub, []).append(f"{path.relative_to(root)}:{node.lineno}")
    return found


def test_every_git_subcommand_in_the_code_is_floored_or_unreached():
    """A new git subcommand anywhere a network call can reach fails here until
    it has a failure mode and a floor, or a pinned reason it is not reached."""
    in_code = _git_subcommands_in_code()
    pinned = {key.removeprefix("git ") for key in UNREACHED if key.startswith("git ")}
    unaccounted = {s: at for s, at in in_code.items() if s not in set(GIT_TARGETS) | pinned}
    assert not unaccounted, f"git subcommands neither floored nor pinned: {unaccounted}"
    stale = pinned - set(in_code)
    assert not stale, f"UNREACHED names git subcommands the code no longer runs: {stale}"
    assert not pinned & set(GIT_TARGETS), "a subcommand is both floored and pinned"


@pytest.mark.control(reason="test infrastructure: the world's environment, no product code")
def test_the_world_is_independent_of_the_outer_environment(tmp_path, monkeypatch):
    """What the developer's or CI's environment holds does not reach the
    world: git, ssh, Pyrite, proxy and AI-key variables are cleared, the
    machine's system gitconfig is not read, and the world's own variables
    are the ones set."""
    system_config = tmp_path / "system-gitconfig"
    system_config.write_text("[credential]\n\thelper = !outer-helper\n")
    outer = {
        "GIT_CONFIG_SYSTEM": str(system_config),
        "GIT_DIR": str(tmp_path / "outer.git"),
        "SSH_AUTH_SOCK": str(tmp_path / "outer.sock"),
        "PYRITE_GIT_ALLOWED_HOSTS": "outer.example",
        "HTTPS_PROXY": "http://outer-proxy.example:1",
        "ANTHROPIC_API_KEY": "outer-key",
        "OPENAI_API_KEY": "outer-key",
        "GEMINI_API_KEY": "outer-key",
    }
    for name, value in outer.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    with planted_world(tmp_path / "w", monkeypatch, "rest") as (planted, _world):
        inside = {name: os.environ.get(name) for name in outer}
        assert os.environ.get("GIT_CONFIG_NOSYSTEM") == "1"
        helpers = subprocess.run(
            ["git", "config", "--show-origin", "--get-all", "credential.helper"],
            cwd=planted.repo,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
    assert inside["SSH_AUTH_SOCK"] != outer["SSH_AUTH_SOCK"]  # the world's own agent
    del inside["SSH_AUTH_SOCK"]
    assert inside == dict.fromkeys(inside), inside
    assert "outer-helper" not in helpers and "system-gitconfig" not in helpers


@pytest.mark.control(
    reason="structural: every channel a leak or limit row names is floored; holds with or "
    "without the commit fix"
)
def test_every_channel_is_floored_or_unreached():
    known_channels = {k[2] for k in (*KNOWN_LEAKS, *KNOWN_LIMITS)}
    assert known_channels <= set(CHANNELS), known_channels - set(CHANNELS)
    for (_s, sub), required in GIT_FLOOR.items():
        assert required, f"GIT_FLOOR {sub} names no operation"
    assert not ({f"git {sub}" for _s, sub in GIT_FLOOR} & set(UNREACHED))


# -- the test fails on a bypass ---------------------------------------------------------------


PLANTED = {"rest": "GET /api/zz-planted-leak", "mcp": "zz_planted_leak"}


def _plant_leak(answer: Callable[[Planted], dict]):
    """A hook for ``_walk_world``/``planted_world`` users: add a route (REST)
    or a tool (MCP) named ``PLANTED[surface]`` that answers ``answer(planted)``,
    as a new endpoint that went around the constructors would."""

    def extend(surface: str, target, planted: Planted) -> None:
        if surface == "rest":
            from fastapi import APIRouter

            router = APIRouter()
            router.add_api_route("/api/zz-planted-leak", lambda: answer(planted), methods=["GET"])
            target.app.include_router(router)
        else:
            target.tools[PLANTED["mcp"]] = {
                "description": "planted",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda _args: answer(planted),
                "tier": "read",
            }

    return extend


@pytest.mark.control(reason="a planted route and tool that answer the KB root: the walk finds both")
@pytest.mark.parametrize("surface", SURFACES)
def test_a_new_route_or_tool_that_leaks_text_is_found(tmp_path, monkeypatch, surface):
    extend = _plant_leak(lambda planted: {"root": str(planted.kb_root)})
    with planted_world(tmp_path, monkeypatch, surface) as (planted, target):
        extend(surface, target, planted)
        answers = walk(surface, target, planted)
    assert PLANTED[surface] in answers, f"the walk did not reach {PLANTED[surface]}"
    found = text_leaks(surface, answers, {"kb-root": CANARIES["kb-root"]})
    assert (surface, PLANTED[surface], "kb-root", "$.root") in found
    with pytest.raises(AssertionError, match="zz.planted.leak"):
        check(found, surface, ("kb-root",))


@pytest.mark.control(
    reason="a planted route and tool that answer whether a file outside the KB exists"
)
@pytest.mark.parametrize("surface", SURFACES)
def test_a_new_route_or_tool_whose_answer_depends_on_outside_is_found(
    tmp_path, monkeypatch, surface
):
    """No canary in the answer: only the pair of worlds can see it."""
    extend = _plant_leak(lambda planted: {"ok": (planted.kb_root / "notes" / "link.md").exists()})
    leaks, _compared, _whole = n4_compare(tmp_path, monkeypatch, surface, "n4:outside-file", extend)
    assert (surface, PLANTED[surface], "n4:outside-file", "$.ok") in leaks


@pytest.mark.control(
    reason="a planted route and tool that answer the service's exception text, the shape "
    "ADR-0052 N3 forbids: the exception walk finds both"
)
@pytest.mark.parametrize("surface", SURFACES)
def test_a_new_route_or_tool_that_answers_an_exceptions_text_is_found(
    tmp_path, monkeypatch, request, surface
):
    from pyrite.services.kb_service import KBService

    def answer(_planted: Planted) -> dict:
        try:
            KBService.list_entries(None)  # raises: the fault is armed
        except OSError as e:
            return {"error": str(e)}
        return {}

    found, _reached = exception_leaks(tmp_path, monkeypatch, request, surface, _plant_leak(answer))
    assert (surface, PLANTED[surface], "exception", "$.error") in found


@pytest.mark.control(reason="a planted route answering git's stderr: the targeted failure finds it")
def test_a_new_route_that_answers_gits_stderr_is_found(tmp_path, monkeypatch):
    def answer(planted: Planted) -> dict:
        r = subprocess.run(
            ["git", "status"],
            cwd=planted.kb_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        return {"message": r.stderr}

    rec = Recorder()
    with planted_world(tmp_path, monkeypatch, "rest") as (planted, target):
        _plant_leak(answer)("rest", target, planted)
        _stub_git(monkeypatch, "fail:status", rec)
        answers = walk("rest", target, planted, rec)
    found = text_leaks("rest", answers, {"git-stderr": CANARIES["git-stderr"]})
    assert ("rest", PLANTED["rest"], "git-stderr", "$.message") in found


@pytest.mark.control(reason="a duplicate route and an unknown mount: the surface list refuses both")
def test_a_route_the_walk_would_miss_fails(tmp_path, monkeypatch):
    from starlette.routing import Mount

    with planted_world(tmp_path, monkeypatch, "rest") as (_planted, target):
        app = target.app
        assert rest_calls(app)  # the real app: every route walked or excluded
        app.add_api_route("/health", lambda: {}, methods=["GET"])
        with pytest.raises(AssertionError, match="two routes answer GET /health"):
            rest_calls(app)
        app.router.routes.pop()
        app.router.routes.append(Mount("/zz-unwalked", app=lambda scope, r, s: None))
        with pytest.raises(AssertionError, match="neither walked nor in SURFACE_EXCLUSIONS"):
            rest_calls(app)


@pytest.mark.control(
    reason="a planted route that runs the account's credential helper in an ssh world: "
    "the ssh world's check fails on a sentinel of a channel it does not read"
)
def test_an_off_channel_sentinel_in_an_ssh_world_fails(tmp_path, monkeypatch):
    def answer(planted: Planted) -> dict:
        (planted.sentinels / "credential-helper").write_text("planted")
        return {}

    rec = Recorder()
    with planted_world(tmp_path, monkeypatch, "rest", Variant(transport="ssh")) as (
        planted,
        target,
    ):
        _plant_leak(answer)("rest", target, planted)
        walk("rest", target, planted, rec)
    assert ("rest", PLANTED["rest"], "n2:credential-helper", "-") in _n2_leaks("rest", rec)
    with pytest.raises(AssertionError, match="zz-planted-leak.*n2:credential-helper"):
        check_ssh_world("rest", "ssh", rec)


# -- what leaks today ---------------------------------------------------------------------------

# Why each row leaks (2026-11-11, dev at 7a8d56b). Reconciled 2026-11-21
# against public dev 18e8c19f; the commit rows went with "a commit holds only
# the KB's content" (2026-11-22), and its limits moved to KNOWN_LIMITS.
_LIMIT_D_N4 = (
    "ADR-0052 Limits (D-N4): a commit's parent is the repository's HEAD, which a "
    "commit changing only files outside the KB moves"
)
_N4_OBJECT_ID = f"{_LIMIT_D_N4}; the new commit's id is made of that parent"
_N4_PARENT = f"{_LIMIT_D_N4}; publish's commit id is made of that parent"
_N4_HEAD_LIMIT = f"{_LIMIT_D_N4}; the repository's HEAD id is that commit"

#: (surface, operation, channel, field) -> why it leaks. A row is deleted by
#: the change that closes it; a new leak is fixed, never added here.
KNOWN_LEAKS: dict[Key, str] = {}

#: Only shrinks: a change that closes a leak deletes its rows and lowers this.
KNOWN_LEAKS_SIZE = 0

#: (surface, operation, channel, field) -> why it differs, by decision, not by
#: defect: each is a stated limit in ADR-0052 "Limits". ``check()`` subtracts
#: these as it does known leaks, and a row that stops differing fails like a
#: stale leak row.
KNOWN_LIMITS: dict[Key, str] = {
    ("mcp", "kb_commit", "n4:outside-object", "$.commit_hash"): _N4_OBJECT_ID,
    ("rest", "POST /api/kbs/walk-kb/commit", "n4:outside-object", "$.commit_hash"): _N4_OBJECT_ID,
    ("rest", "POST /api/kbs/walk-kb/publish", "n4:outside-object", "$.commit_hash"): _N4_PARENT,
    ("rest", "GET /api/repos/x", "n4:outside-object", "$.head_commit"): _N4_HEAD_LIMIT,
}

#: Pinned: a new limit is a decision recorded in ADR-0052 first.
KNOWN_LIMITS_SIZE = 4


def test_known_leaks_size_is_pinned():
    assert len(KNOWN_LEAKS) == KNOWN_LEAKS_SIZE


@pytest.mark.control(
    reason="structural: the limits table is pinned and each row names ADR-0052 Limits; the "
    "rows themselves are checked by the N4 walk"
)
def test_known_limits_are_pinned_and_each_names_its_adr():
    assert len(KNOWN_LIMITS) == KNOWN_LIMITS_SIZE
    assert not set(KNOWN_LIMITS) & set(KNOWN_LEAKS), "a row is both a leak and a limit"
    for key, reason in KNOWN_LIMITS.items():
        assert "ADR-0052 Limits" in reason, key
