"""Every REST route that starts network or git work is rate limited.

The property: every REST route that reaches the network, spawns git or makes
a heavy write is rate limited per principal, and a route registered without a
limit fails a structural test.

- ``test_every_route_carries_a_limit_or_a_reason``: every operation of
  ``create_app()`` (``tests/_surface_inventory.rest_operations``, so a router a
  plugin or a new module adds is walked too) carries a slowapi limit, except
  the few in ``UNLIMITED``, each with the reason. No ``/api`` route may be
  unlimited, and no route in ``NETWORK`` may be.
- ``test_a_planted_unthrottled_router_fails_the_check``: the check run over an
  app with one extra router that has no limit reports it.
- ``test_the_request_over_the_limit_starts_nothing``: per network route, the
  request over the limit answers 429 and never reaches the service that
  starts git or calls GitHub.
- The repos routes key their limit per principal: a signed-in user's budget
  is the user's own, whatever address the requests come from.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi", reason="fastapi not installed")

from pyrite.config import AuthConfig  # noqa: E402
from pyrite.server.api import get_repo_service, limiter  # noqa: E402
from pyrite.services.repo_service import RepoService  # noqa: E402
from tests._surface_inventory import rest_operations  # noqa: E402

#: Operations that reach the network (git or the GitHub API) or spawn git.
#: Each must carry a limit; none may be in UNLIMITED.
NETWORK = {
    "POST /api/repos/subscribe": "clones a remote repository (git)",
    "POST /api/repos/fork": "forks on GitHub, then clones (GitHub API, git)",
    "POST /api/repos/{name:path}/sync": "pulls from the remote (git)",
    "POST /api/repos/{name:path}/pr": "pushes and opens a pull request (git, GitHub API)",
    "GET /api/github/repos": "lists the caller's GitHub repositories (GitHub API)",
    "GET /auth/github/callback": "exchanges the OAuth code and reads the profile (GitHub API)",
    "GET /auth/github/status": "checks the stored token against GitHub (GitHub API)",
}

#: The routes that start git: tighter than the default write limit.
GIT_ROUTES = (
    "POST /api/repos/subscribe",
    "POST /api/repos/fork",
    "POST /api/repos/{name:path}/sync",
    "POST /api/repos/{name:path}/pr",
)
#: The most a git route may allow per minute.
GIT_ROUTE_CEILING = 10

_SESSION = "a session or account read/write against the local database, behind its own auth check"
_ADMIN = "an admin-only user or invite-code operation against the local database"
_AUTH_LIMITED = "rate limited by auth_rate_limit (per client and per username), not slowapi"
_REDIRECT = "builds a redirect URL to GitHub; reaches no network itself (start route: #48)"
_STATIC = "serves a fixed value or a bundled file"

#: Operations outside /api with no slowapi limit, and why. Nothing here may
#: reach the network or spawn git; adding to it is a reviewed decision.
UNLIMITED = {
    "GET /health": _STATIC,
    "GET /config/branding": _STATIC,
    "GET /branding/{filename}": _STATIC,
    "GET /auth/config": _STATIC,
    "POST /auth/register": _AUTH_LIMITED,
    "POST /auth/login": _AUTH_LIMITED,
    "POST /auth/logout": _SESSION,
    "GET /auth/me": _SESSION,
    "GET /auth/github": _REDIRECT,
    "GET /auth/github/connect": _REDIRECT,
    "DELETE /auth/github/connect": _SESSION,
    "GET /auth/api-keys": _SESSION,
    "POST /auth/api-keys": _SESSION,
    "DELETE /auth/api-keys/{provider}": _SESSION,
    "GET /auth/users": _ADMIN,
    "PUT /auth/users/{user_id}/role": _ADMIN,
    "GET /auth/users/{user_id}/permissions": _ADMIN,
    "POST /auth/invite-codes": _ADMIN,
    "GET /auth/invite-codes": _ADMIN,
    "DELETE /auth/invite-codes/{code}": _ADMIN,
    # Mounted only when a built SPA bundle exists; the ``app`` fixture always
    # mounts one so the walk sees the same routes in CI and on a machine that
    # has run ``npm run build``.
    "GET /favicon.ico": _STATIC,
    "GET /{path:path}": _STATIC,
}


def _limits_of(handler) -> list:
    """The slowapi limits registered for ``handler`` (static and dynamic)."""
    name = f"{handler.__module__}.{handler.__name__}"
    return [*limiter._route_limits.get(name, []), *limiter._dynamic_route_limits.get(name, [])]


def unthrottled(app) -> list[str]:
    """The operations of ``app`` that carry no limit and are not in UNLIMITED,
    plus any /api or NETWORK operation that is unlimited whatever the list
    says."""
    found = []
    for op in rest_operations(app):
        if _limits_of(op.handler):
            continue
        path = op.name.split(" ", 1)[1]
        if path.startswith("/api/") or op.name in NETWORK or op.name not in UNLIMITED:
            found.append(op.name)
    return sorted(found)


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    """The app with a built SPA bundle mounted, whatever this checkout has.

    ``create_app`` mounts the static routes only when a bundle exists
    (``web/dist`` or ``PYRITE_STATIC_DIR``), so without this the walk saw
    different routes in CI (no bundle) and on a machine that had built the
    frontend, and the guard passed in one and failed in the other.
    """
    import os

    from pyrite.server.api import create_app

    dist = tmp_path_factory.mktemp("spa-dist")
    (dist / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
    saved = os.environ.get("PYRITE_STATIC_DIR")
    os.environ["PYRITE_STATIC_DIR"] = str(dist)
    try:
        return create_app()
    finally:
        if saved is None:
            os.environ.pop("PYRITE_STATIC_DIR", None)
        else:
            os.environ["PYRITE_STATIC_DIR"] = saved


def test_every_route_carries_a_limit_or_a_reason(app) -> None:
    missing = unthrottled(app)
    assert not missing, (
        "REST operations with no rate limit: add @limiter.limit(...), or, "
        "outside /api for a route that reaches no network and spawns nothing, "
        f"list it in UNLIMITED with the reason: {missing}"
    )


@pytest.mark.control(reason="the exemption list's own bookkeeping")
def test_the_exemption_list_is_reasoned_and_current(app) -> None:
    names = {op.name for op in rest_operations(app)}
    assert not (set(UNLIMITED) & set(NETWORK))
    assert not [n for n in UNLIMITED if n.split(" ", 1)[1].startswith("/api/")]
    assert all(reason.strip() for reason in UNLIMITED.values())
    stale = sorted(set(UNLIMITED) - names)
    assert not stale, f"UNLIMITED names operations that no longer exist: {stale}"
    gone = sorted(set(NETWORK) - names)
    assert not gone, f"NETWORK names operations that no longer exist: {gone}"


def test_every_network_route_is_limited_and_git_routes_tighter(app) -> None:
    by_name = {op.name: op for op in rest_operations(app)}
    for name in NETWORK:
        assert _limits_of(by_name[name].handler), name
    list_amount = min(lim.limit.amount for lim in _limits_of(by_name["GET /api/repos"].handler))
    for name in GIT_ROUTES:
        amounts = [lim.limit.amount for lim in _limits_of(by_name[name].handler)]
        assert max(amounts) <= GIT_ROUTE_CEILING < list_amount, (name, amounts)


@pytest.mark.control(reason="the structural check bites on a planted router")
def test_a_planted_unthrottled_router_fails_the_check() -> None:
    from fastapi import APIRouter

    from pyrite.server.api import create_app

    planted = APIRouter()

    @planted.post("/api/planted/clone")
    def planted_clone():  # pragma: no cover - never called
        return {}

    app = create_app()
    app.include_router(planted)
    assert unthrottled(app) == ["POST /api/planted/clone"]


# -- the request over the limit ---------------------------------------------------


def _service() -> MagicMock:
    svc = MagicMock(spec=RepoService)
    svc._github_token = "ghp_test"
    ok = {"success": True}
    svc.subscribe.return_value = ok
    svc.fork_and_subscribe.return_value = ok
    svc.sync.return_value = {"success": True, "repos": {}}
    svc.create_pr.return_value = ok
    svc.get_repo.return_value = None  # the KB guard passes an unknown repo through
    svc.config = SimpleNamespace(settings=SimpleNamespace(git_proxy=None))
    return svc


#: route -> (method, path, json body, the service method that starts the work)
CELLS = {
    "POST /api/repos/subscribe": (
        "post",
        "/api/repos/subscribe",
        {"remote_url": "https://github.com/owner/repo"},
        "subscribe",
    ),
    "POST /api/repos/fork": (
        "post",
        "/api/repos/fork",
        {"remote_url": "https://github.com/owner/repo"},
        "fork_and_subscribe",
    ),
    "POST /api/repos/{name:path}/sync": ("post", "/api/repos/owner/repo/sync", None, "sync"),
    "POST /api/repos/{name:path}/pr": (
        "post",
        "/api/repos/owner/repo/pr",
        {"title": "t"},
        "create_pr",
    ),
}


def _amount(app, name: str) -> int:
    op = next(op for op in rest_operations(app) if op.name == name)
    return min(lim.limit.amount for lim in _limits_of(op.handler))


@pytest.fixture
def repo_client(make_client):
    svc = _service()
    client, _config, _db = make_client(
        auth=AuthConfig(enabled=True, allow_registration=True),
        dependency_overrides={get_repo_service: lambda: svc},
        register_user=("ratelimited", "password123"),
    )
    limiter.reset()
    return client, svc


@pytest.mark.parametrize("route", list(CELLS))
def test_the_request_over_the_limit_starts_nothing(route, repo_client) -> None:
    client, svc = repo_client
    method, path, body, starts = CELLS[route]
    allowed = _amount(client.app, route)
    send = getattr(client, method)
    kwargs = {"json": body} if body is not None else {}
    for _ in range(allowed):
        assert send(path, **kwargs).status_code == 200
    assert getattr(svc, starts).call_count == allowed
    over = send(path, **kwargs)
    assert over.status_code == 429, over.text
    assert getattr(svc, starts).call_count == allowed, "the refused request started work"


def test_the_github_listing_over_the_limit_calls_nothing(repo_client, monkeypatch) -> None:
    client, _svc = repo_client
    calls = []

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, *args, **kwargs):
            calls.append(args)
            return SimpleNamespace(status_code=200, json=lambda: [])

    import pyrite.utils.egress as egress

    monkeypatch.setattr(egress, "github_client", lambda **kw: _Client())
    allowed = _amount(client.app, "GET /api/github/repos")
    for _ in range(allowed):
        assert client.get("/api/github/repos").status_code == 200
    assert len(calls) == allowed
    assert client.get("/api/github/repos").status_code == 429
    assert len(calls) == allowed


# -- per principal ----------------------------------------------------------------


def test_the_repos_limit_is_keyed_per_signed_in_user() -> None:
    """A session user's key is the user's own, whatever the address; a caller
    with no user (an API key, auth off) is keyed by its client network."""
    from pyrite.server.api import principal_rate_key

    def request(host: str, user_id: int | None):
        state = SimpleNamespace(
            api_role="write", auth_user={"id": user_id} if user_id else None, anonymous=False
        )
        return SimpleNamespace(state=state, client=SimpleNamespace(host=host), headers={})

    assert principal_rate_key(request("10.0.0.1", 7)) == principal_rate_key(request("10.9.9.9", 7))
    assert principal_rate_key(request("10.0.0.1", 7)) != principal_rate_key(request("10.0.0.1", 8))
    assert principal_rate_key(request("10.0.0.1", None)) != principal_rate_key(
        request("192.0.2.1", None)
    )
