"""The /auth routes decide who the caller is through the one resolver.

Property: no route decides who the caller is except through the one
credential resolver (``pyrite/server/credentials.py``). On every ``/auth``
route that reads a credential, a presented credential (a key or a session)
that does not verify is refused with 401 and nothing is done; a 401 caused by
the session cookie also clears it; a stale cookie never quietly decides. A
route that needs a signed-in user requires a verified *session* principal: a
verified operator key there gets the route's no-session answer, never the
user of a cookie behind it.

``/auth`` does not read the ``api_key`` query parameter (as ``/mcp``): there
it is not a credential, so it is neither accepted nor refused.

Before this, eleven ``/auth`` routes read the ``pyrite_session`` cookie by
hand and never looked at a presented ``Authorization: Bearer`` or
``X-API-Key``: a key that did not verify next to a valid cookie was served
as the cookie's user, and a stale cookie got the no-session answer on the
GitHub status route instead of a refusal.

Also pinned: the GitHub connection status never answers ``connected: true``
after a token check that raised; and a structural scan of ``pyrite/server``
finds no hand read of a credential (the cookies, or the ``Authorization`` /
``X-API-Key`` headers) outside ``credentials.py`` but the reviewed few.

Every request goes through ``create_app`` with no auth dependency mocked;
only GitHub's own network calls are stubbed.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import tempfile
import urllib.parse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from collections import Counter
from collections.abc import Callable
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from pyrite.config import AuthConfig, KBConfig, OAuthProviderConfig, PyriteConfig, Settings
from pyrite.server.api import create_app
from pyrite.services.auth_service import AuthService
from pyrite.services.oauth_providers import OAuthToken
from pyrite.storage.database import PyriteDB
from tests.auth_seed import SESSION_COOKIE

ADMIN_KEY = "operator-admin-key"
WRONG = "not-a-credential-this-server-knows"
BINDING_COOKIE = "pyrite_oauth_binding"

_PASSES_ON_DEV = (
    "the hand read already gave this answer: no cookie, or the cookie was not consulted"
)
_UNCHANGED = "behaviour that must keep: true on either side of the change"


# =============================================================================
# The world
# =============================================================================


class World:
    """An app with auth on, an admin operator key, GitHub configured, and one
    admin user, alice, with a live and an expired session."""

    def __init__(self, tmp: Path) -> None:
        (tmp / "kb").mkdir()
        self.config = PyriteConfig(
            knowledge_bases=[KBConfig(name="kb", path=tmp / "kb", kb_type="generic")],
            settings=Settings(
                index_path=tmp / "index.db",
                api_keys=[
                    {"key_hash": hashlib.sha256(ADMIN_KEY.encode()).hexdigest(), "role": "admin"}
                ],
                auth=AuthConfig(
                    enabled=True,
                    allow_registration=True,
                    providers={
                        "github": OAuthProviderConfig(client_id="cid", client_secret="csecret")
                    },
                ),
            ),
        )
        self.db = PyriteDB(self.config.settings.index_path)
        self.auth = AuthService(self.db, self.config.settings.auth)
        self.alice = self.auth.create_user("alice", "password123", role="admin")
        _, self.live = self.auth.login("alice", "password123")
        _, self.expired = self.auth.login("alice", "password123")
        past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        self.db.execute_write_sql(
            "UPDATE session SET expires_at = :past WHERE token_hash = :h",
            {"past": past, "h": hashlib.sha256(self.expired.encode()).hexdigest()},
        )
        self.app = create_app(config=self.config)

    def client(self) -> TestClient:
        return TestClient(self.app, follow_redirects=False)


@pytest.fixture
def world():
    with tempfile.TemporaryDirectory() as d:
        w = World(Path(d))
        # GitHub's network: the token exchange succeeds, and the token check
        # reports the token no longer works (so a status call that reached it
        # would clear the stored token: a visible effect).
        with (
            patch(
                "pyrite.server.auth_endpoints.GitHubOAuthProvider.exchange_code",
                new_callable=AsyncMock,
                return_value=OAuthToken(access_token="gho_connected", scope="public_repo"),
            ),
            patch("pyrite.github_auth.get_github_user_info", return_value=None),
        ):
            yield w
        w.db.close()


# =============================================================================
# The presented-credential shapes
# =============================================================================

REFUSED = "refused"  # 401, nothing done
NO_SESSION = "no-session"  # the route's answer to a caller with no session
SIGNED_IN = "signed-in"  # today's answer for alice


@dataclass(frozen=True)
class Shape:
    name: str
    outcome: str
    clears_cookie: bool = False

    def parts(self, w: World) -> tuple[dict[str, str], dict[str, str], str]:
        """(headers, cookies, query) presenting this shape."""
        return {
            "bearer-failing": ({"Authorization": f"Bearer {WRONG}"}, {}, ""),
            "x-api-key-failing": ({"X-API-Key": WRONG}, {}, ""),
            "query-key-failing": ({}, {}, f"api_key={WRONG}"),
            "cookie-stale": ({}, {SESSION_COOKIE: w.expired}, ""),
            "failing-key+valid-cookie": (
                {"Authorization": f"Bearer {WRONG}"},
                {SESSION_COOKIE: w.live},
                "",
            ),
            "valid-key+stale-cookie": ({"X-API-Key": ADMIN_KEY}, {SESSION_COOKIE: w.expired}, ""),
            "valid-key": ({"Authorization": f"Bearer {ADMIN_KEY}"}, {}, ""),
            "valid-key+valid-cookie": ({"X-API-Key": ADMIN_KEY}, {SESSION_COOKIE: w.live}, ""),
            "bearer-session": ({"Authorization": f"Bearer {w.live}"}, {}, ""),
            "bearer-expired": ({"Authorization": f"Bearer {w.expired}"}, {}, ""),
            "bearer-expired+valid-cookie": (
                {"Authorization": f"Bearer {w.expired}"},
                {SESSION_COOKIE: w.live},
                "",
            ),
            "none": ({}, {}, ""),
            "valid-cookie": ({}, {SESSION_COOKIE: w.live}, ""),
        }[self.name]


SHAPES = [
    Shape("bearer-failing", REFUSED),
    Shape("x-api-key-failing", REFUSED),
    # /auth never reads ?api_key: it is not a credential there.
    Shape("query-key-failing", NO_SESSION),
    Shape("cookie-stale", REFUSED, clears_cookie=True),
    Shape("failing-key+valid-cookie", REFUSED),
    # The key decides (precedence); a session-only route has no user for it.
    Shape("valid-key+stale-cookie", NO_SESSION),
    Shape("valid-key", NO_SESSION),
    # A verified key in front of a LIVE cookie: only this shape tells "the key
    # decided" apart from "the cookie was consulted and fell through".
    Shape("valid-key+valid-cookie", NO_SESSION),
    Shape("none", NO_SESSION),
    Shape("valid-cookie", SIGNED_IN),
    # A session token sent as Bearer: /auth now accepts it, as /api, /mcp and
    # /ws do (the resolver's rule). Pinned so the widening is a tested one.
    Shape("bearer-session", SIGNED_IN),
    # An expired session sent as Bearer is refused as a stale cookie is, but
    # the cookie is left alone: it did not cause the 401, so it is not
    # cleared, and a live one behind the Bearer never decides.
    Shape("bearer-expired", REFUSED),
    Shape("bearer-expired+valid-cookie", REFUSED),
]


# =============================================================================
# The eleven routes that need a signed-in user
# =============================================================================


def _count(w: World, table: str) -> int:
    return w.db.execute_sql(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]


def _gh_token(w: World) -> str | None:
    return w.auth.get_github_token_for_user(w.alice["id"])[0]


@dataclass
class Route:
    name: str
    method: str
    path: str
    # Prepare the world; may return extra cookies and a path suffix.
    setup: Callable[[World], dict[str, Any]]
    # What the route would change, read before and after.
    effect: Callable[[World], Any]
    no_session: Callable[[Any], bool]
    signed_in: Callable[[Any, World], bool]
    body: dict | None = None


def _status_401(r) -> bool:
    return r.status_code == 401


def _nothing(_w: World) -> dict:
    return {}


def _store_token(w: World) -> dict:
    w.auth.store_github_token(w.alice["id"], "gho_stored", "public_repo")
    return {}


def _store_llm_key(w: World) -> dict:
    w.auth.store_user_api_key(w.alice["id"], "anthropic", "sk-stored")
    return {}


def _make_invite(w: World) -> dict:
    code = w.auth.create_invite_code(created_by="alice")["code"]
    return {"suffix": code}


def _connect_state(w: World) -> dict:
    state, binding = w.auth.create_oauth_state(flow="connect", user_id=w.alice["id"])
    return {
        "query": f"code=c&state={urllib.parse.quote(state)}",
        "cookies": {BINDING_COOKIE: binding},
    }


def _redirects_to(r, fragment: str) -> bool:
    return r.status_code == 302 and fragment in r.headers.get("location", "")


ROUTES = [
    Route(
        "me",
        "GET",
        "/auth/me",
        _nothing,
        lambda w: None,
        _status_401,
        lambda r, w: r.status_code == 200 and r.json()["username"] == "alice",
    ),
    Route(
        "github-callback-connect",
        "GET",
        "/auth/github/callback",
        _connect_state,
        _gh_token,
        lambda r: _redirects_to(r, "error=connect_failed"),
        lambda r, w: _redirects_to(r, "github=connected") and _gh_token(w) == "gho_connected",
    ),
    Route(
        "github-connect-start",
        "GET",
        "/auth/github/connect",
        _nothing,
        lambda w: _count(w, "oauth_state"),
        _status_401,
        lambda r, w: r.status_code == 302 and _count(w, "oauth_state") == 1,
    ),
    Route(
        "github-status",
        "GET",
        "/auth/github/status",
        _store_token,
        _gh_token,
        lambda r: (
            r.status_code == 200 and r.json() == {"connected": False, "github_configured": True}
        ),
        # Today's answer: the (stubbed) check says the token no longer works.
        lambda r, w: (
            r.status_code == 200
            and r.json().get("reason") == "token_expired"
            and _gh_token(w) is None
        ),
    ),
    Route(
        "github-disconnect",
        "DELETE",
        "/auth/github/connect",
        _store_token,
        _gh_token,
        _status_401,
        lambda r, w: r.status_code == 200 and _gh_token(w) is None,
    ),
    Route(
        "api-keys-list",
        "GET",
        "/auth/api-keys",
        _store_llm_key,
        lambda w: None,
        _status_401,
        lambda r, w: r.status_code == 200 and len(r.json()["keys"]) == 1,
    ),
    Route(
        "api-keys-store",
        "POST",
        "/auth/api-keys",
        _nothing,
        lambda w: len(w.auth.list_user_api_keys(w.alice["id"])),
        _status_401,
        lambda r, w: r.status_code == 200 and len(w.auth.list_user_api_keys(w.alice["id"])) == 1,
        body={"provider": "anthropic", "api_key": "sk-new"},
    ),
    Route(
        "api-keys-delete",
        "DELETE",
        "/auth/api-keys/anthropic",
        _store_llm_key,
        lambda w: len(w.auth.list_user_api_keys(w.alice["id"])),
        _status_401,
        lambda r, w: r.status_code == 200 and not w.auth.list_user_api_keys(w.alice["id"]),
    ),
    Route(
        "invite-codes-create",
        "POST",
        "/auth/invite-codes",
        _nothing,
        lambda w: _count(w, "invite_code"),
        _status_401,
        lambda r, w: r.status_code == 200 and _count(w, "invite_code") == 1,
        body={},
    ),
    Route(
        "invite-codes-list",
        "GET",
        "/auth/invite-codes",
        lambda w: _make_invite(w) and {},
        lambda w: None,
        _status_401,
        lambda r, w: r.status_code == 200 and len(r.json()["codes"]) == 1,
    ),
    Route(
        "invite-codes-delete",
        "DELETE",
        "/auth/invite-codes/",
        _make_invite,
        lambda w: _count(w, "invite_code"),
        _status_401,
        lambda r, w: r.status_code == 200 and _count(w, "invite_code") == 0,
    ),
]

# The routes whose no-session answer is not already a 401: on these, a
# failing key with no cookie got the no-session answer before the change.
_NO_SESSION_IS_NOT_401 = {"github-callback-connect", "github-status"}


def _red_on_dev(route: Route, shape: Shape) -> bool:
    # The cookie decided on dev: a live cookie behind any key was the user,
    # a Bearer session was never looked at, a stale cookie was not cleared.
    if shape.name in (
        "cookie-stale",
        "failing-key+valid-cookie",
        "valid-key+valid-cookie",
        "bearer-session",
        "bearer-expired+valid-cookie",
    ):
        return True
    return route.name in _NO_SESSION_IS_NOT_401 and shape.name in (
        "bearer-failing",
        "x-api-key-failing",
        "bearer-expired",
    )


#: Shapes added as pins after the resolver landed: production already gives
#: their answer here, so they are controls on this tree whatever dev once did.
_PINNED_AFTER_THE_RESOLVER = {"bearer-expired", "bearer-expired+valid-cookie"}
_PINNED = "pins the one resolver's answer to an expired Bearer session; production unchanged"


def _cells():
    out = []
    for route in ROUTES:
        for shape in SHAPES:
            if shape.name in _PINNED_AFTER_THE_RESOLVER:
                marks = [pytest.mark.control(reason=_PINNED)]
            elif _red_on_dev(route, shape):
                marks = []
            else:
                marks = [pytest.mark.control(reason=_PASSES_ON_DEV)]
            out.append(pytest.param(route, shape, marks=marks, id=f"{route.name}-{shape.name}"))
    return out


def _cookie_header(cookies: dict[str, str]) -> dict[str, str]:
    if not cookies:
        return {}
    return {"Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}


def _clears_session_cookie(r) -> bool:
    return any(
        h.startswith(f'{SESSION_COOKIE}=""') and "Max-Age=0" in h and "Path=/" in h
        for h in r.headers.get_list("set-cookie")
    )


def _send(w: World, route: Route, shape: Shape):
    prep = route.setup(w)
    headers, cookies, query = shape.parts(w)
    cookies = {**prep.get("cookies", {}), **cookies}
    path = route.path + prep.get("suffix", "")
    q = "&".join(p for p in (prep.get("query", ""), query) if p)
    if q:
        path = f"{path}?{q}"
    before = route.effect(w)
    r = w.client().request(
        route.method, path, headers={**headers, **_cookie_header(cookies)}, json=route.body
    )
    return r, before


def _clears_binding_cookie(r) -> bool:
    return any(
        h.startswith(f'{BINDING_COOKIE}=""') and "Max-Age=0" in h and "Path=/auth/github" in h
        for h in r.headers.get_list("set-cookie")
    )


@pytest.mark.parametrize(("route", "shape"), _cells())
def test_every_auth_route_decides_through_the_resolver(world, route, shape):
    r, before = _send(world, route, shape)
    if route.name == "github-callback-connect":
        # The OAuth binding cookie is cleared whatever the outcome, the
        # resolver's 401 (refusal_response) included.
        assert _clears_binding_cookie(r), r.headers.get_list("set-cookie")
    if shape.outcome == SIGNED_IN:
        assert route.signed_in(r, world), (r.status_code, r.text[:200])
        return
    if shape.outcome == REFUSED:
        assert r.status_code == 401, (r.status_code, r.text[:200])
        assert "detail" in r.json()
    else:
        assert route.no_session(r), (r.status_code, r.text[:200])
    # Nothing is done: no token stored or cleared, no key stored or deleted,
    # no invite made or removed, no OAuth flow started.
    assert route.effect(world) == before
    # A 401 the cookie caused clears it; nothing else touches the cookie.
    assert _clears_session_cookie(r) == shape.clears_cookie, r.headers.get_list("set-cookie")


def test_a_failing_bearer_next_to_a_valid_cookie_is_not_the_cookies_user(world):
    """The defect as filed: /auth/me answered the cookie's user."""
    r = world.client().get(
        "/auth/me",
        headers={"Authorization": f"Bearer {WRONG}", "Cookie": f"{SESSION_COOKIE}={world.live}"},
    )
    assert r.status_code == 401, r.text[:200]


def test_a_stale_cookie_401_on_auth_clears_it_and_the_next_request_has_no_session(world):
    """As on /api: the browser's jar honours the deletion, so the next
    request carries no credential and gets the no-session answer."""
    client = world.client()
    client.cookies.set(SESSION_COOKIE, world.expired, domain="testserver.local", path="/")
    r = client.get("/auth/github/status")
    assert r.status_code == 401
    assert SESSION_COOKIE not in client.cookies
    r = client.get("/auth/github/status")
    assert r.status_code == 200
    assert r.json() == {"connected": False, "github_configured": True}


@pytest.mark.control(reason=_UNCHANGED)
def test_auth_does_not_take_a_key_from_the_url(world):
    """``?api_key`` is not a credential on /auth: even a valid one is not
    read, and the cookie behind it decides."""
    r = world.client().get(
        f"/auth/me?api_key={ADMIN_KEY}", headers={"Cookie": f"{SESSION_COOKIE}={world.live}"}
    )
    assert r.status_code == 200
    assert r.json()["username"] == "alice"


def test_a_verified_operator_key_is_not_the_cookies_user_on_a_session_route(world):
    """By precedence the key decides; it is no session, so the route gives
    its no-session answer, never the user of the live cookie behind it."""
    r = world.client().get(
        "/auth/me", headers={"X-API-Key": ADMIN_KEY, "Cookie": f"{SESSION_COOKIE}={world.live}"}
    )
    assert r.status_code == 401, r.text[:200]
    assert not _clears_session_cookie(r)


# =============================================================================
# Routes that read no credential, and logout
# =============================================================================

_BAD_PRESENTED = [
    pytest.param({"Cookie": f"{SESSION_COOKIE}=__expired__"}, id="stale-cookie"),
    pytest.param({"Authorization": f"Bearer {WRONG}"}, id="failing-bearer"),
]


def _resolve_headers(w: World, headers: dict[str, str]) -> dict[str, str]:
    return {k: v.replace("__expired__", w.expired) for k, v in headers.items()}


@pytest.mark.control(reason=_UNCHANGED)
@pytest.mark.parametrize("headers", _BAD_PRESENTED)
def test_sign_in_routes_ignore_a_presented_credential(world, headers):
    """How a caller gets a credential must not be blocked by a stale one."""
    c = world.client()
    h = _resolve_headers(world, headers)
    assert c.get("/auth/config", headers=h).status_code == 200
    r = c.post("/auth/login", headers=h, json={"username": "alice", "password": "password123"})
    assert r.status_code == 200, r.text[:200]
    r = c.post("/auth/register", headers=h, json={"username": "bob", "password": "password123"})
    assert r.status_code == 200, r.text[:200]
    r = c.get("/auth/github", headers=h)
    assert r.status_code == 302, r.text[:200]


@pytest.mark.control(reason=_UNCHANGED)
def test_logout_clears_a_failing_session_rather_than_refusing(world):
    r = world.client().post("/auth/logout", headers={"Cookie": f"{SESSION_COOKIE}={world.expired}"})
    assert r.status_code == 200
    assert _clears_session_cookie(r)


@pytest.mark.control(reason=_UNCHANGED)
def test_logout_ends_a_live_session(world):
    r = world.client().post("/auth/logout", headers={"Cookie": f"{SESSION_COOKIE}={world.live}"})
    assert r.status_code == 200
    assert _clears_session_cookie(r)
    assert world.auth.verify_session(world.live) is None


# =============================================================================
# The GitHub status never claims a token it could not check
# =============================================================================


def test_github_status_is_not_connected_after_a_check_that_raised(world):
    _store_token(world)
    with patch("pyrite.github_auth.get_github_user_info", side_effect=RuntimeError("network")):
        r = world.client().get(
            "/auth/github/status", headers={"Cookie": f"{SESSION_COOKIE}={world.live}"}
        )
    assert r.status_code == 200
    body = r.json()
    assert body["connected"] is False, body
    assert body["reason"] == "unverified", body
    # A check that could not run says nothing about the token: it is kept.
    assert _gh_token(world) == "gho_stored"


@pytest.mark.control(reason=_UNCHANGED)
def test_github_status_is_not_connected_after_a_check_that_failed(world):
    _store_token(world)
    r = world.client().get(
        "/auth/github/status", headers={"Cookie": f"{SESSION_COOKIE}={world.live}"}
    )
    assert r.json()["connected"] is False


@pytest.mark.control(reason=_UNCHANGED)
def test_github_status_is_connected_after_a_check_that_passed(world):
    _store_token(world)
    with patch("pyrite.github_auth.get_github_user_info", return_value={"login": "alice-gh"}):
        r = world.client().get(
            "/auth/github/status", headers={"Cookie": f"{SESSION_COOKIE}={world.live}"}
        )
    assert r.json()["connected"] is True
    assert r.json()["username"] == "alice-gh"


# =============================================================================
# Structural: no hand read of a credential outside the resolver
# =============================================================================
#
# What the scan flags (``credential_reads``), anywhere in ``pyrite/server``
# (but ``credentials.py``) and ``extensions/*/src``:
#
# - any access to a ``.cookies`` attribute: ``.get(K)``, ``[K]``, ``K in``,
#   and the bare map used whole (``dict(x.cookies)``, ``.items()``,
#   iteration, passing it on);
# - a lookup of a credential header (``authorization``, ``x-api-key``, or the
#   raw ``cookie`` header) on a ``.headers`` attribute or a ``headers`` name:
#   ``.get``, ``.getlist``, ``.get_list``, ``[K]`` and ``K in``. A header name
#   that is not a literal is resolved through module-level string constants
#   (the file's own, then any scanned module's, ``credentials.py`` included);
#   one that cannot be resolved (a parameter, a computed value) is flagged as
#   unknown. A name that resolves to a harmless constant by mistake (a
#   function-local constant shadowing a module one, or a same-named harmless
#   constant in another scanned module) is not caught;
# - raw ASGI headers: ``X["headers"]`` and ``X.get("headers")`` on any owner
#   (a request's scope and a response message alike: the scan cannot tell
#   them apart, so each such read is reviewed), named by the header it picks
#   out: ``raw-headers[scope]['content-length']`` when a ``for n, v in`` loop
#   or comprehension over it compares ``n`` to a literal or a module
#   constant, ``raw-headers[scope][?]`` for any other use. ``REVIEWED_READS``
#   matches on that name, so a credential read added beside a reviewed one is
#   a new finding. An entry covers one read; a second read with the same name
#   is a new finding;
# - FastAPI and Starlette parameter declarations that read a request part
#   for a credential: ``Header()``, ``Cookie()``, and the security classes
#   ``APIKeyHeader``, ``APIKeyCookie``, ``APIKeyQuery``, ``HTTPBearer``,
#   ``HTTPBasic``, ``OAuth2PasswordBearer`` (any use, credential or not).
#
# Stated limits (not detected statically):
#
# - the whole header map used without a credential name in sight
#   (``dict(request.headers)``, iterating it, or passing ``request.headers`` /
#   the connection to a helper in a module outside the scanned trees):
#   ``.headers`` is everywhere, on responses too;
# - dynamic access: ``getattr(request, "cookies")``, a header name built by
#   formatting or concatenation is flagged only as an unknown name when it
#   reaches a lookup the scan recognises, never through ``getattr``;
# - a request part reached through an attribute not named ``cookies`` or
#   ``headers`` (a wrapper object, ``request.scope`` handed elsewhere and read
#   under another name), and Starlette's ``request.auth`` / ``request.user``
#   (no authentication middleware is installed);
# - a header map bound to a name other than ``headers`` and then looked up (``h = request.headers; h.get(...)``), Starlette ``Headers(scope=...)`` / ``MutableHeaders``, and ``headers.get(key=...)`` with a keyword argument;
# - a hand read of the ``api_key`` query location (``query_params``, ``query_string``), and the security classes not in ``_PARAM_READERS`` (``OAuth2AuthorizationCodeBearer``, ``HTTPDigest``, ``OpenIdConnect``);
# - an entry names a read by file, function and name, not by position: the
#   count proves how many reads carry that name, not which one was reviewed;
# - one read is one syntactic access to the header map: uses of a raw ASGI
#   header list after it is bound to a local (``raw = scope["headers"]``,
#   then ``raw`` iterated or passed on) are not reads the scan sees;
# - code outside ``pyrite/server`` and ``extensions/*/src``.

REPO = Path(__file__).resolve().parent.parent
SERVER = REPO / "pyrite" / "server"
_CREDENTIAL_HEADERS = {"authorization", "x-api-key", "cookie"}
_HEADER_LOOKUPS = {"get", "getlist", "get_list"}
_PARAM_READERS = {
    "Header",
    "Cookie",
    "APIKeyHeader",
    "APIKeyCookie",
    "APIKeyQuery",
    "HTTPBearer",
    "HTTPBasic",
    "OAuth2PasswordBearer",
}

# (file, function, what is read) -> why it is not a decision about the caller.
REVIEWED_READS: dict[tuple[str, str, str], str] = {
    ("request_guard.py", "cookie_authenticated", "cookies[SESSION_COOKIE]"): (
        "the Origin rule: decides only whether to apply the cross-origin refusal, and an "
        "unverified read can only make the guard stricter; it never admits a caller"
    ),
    ("request_guard.py", "cookie_authenticated", "headers['x-api-key']"): (
        "the Origin rule, as above: a key that does not resolve exempts nothing"
    ),
    ("auth_endpoints.py", "_github_oauth_callback", "cookies[OAUTH_BINDING_COOKIE]"): (
        "the OAuth binding cookie ties a callback to the browser that started it; it names no "
        "principal and is not a credential"
    ),
    ("auth_endpoints.py", "logout", "cookies[COOKIE_NAME]"): (
        "logout ends the session the browser holds, whatever it is: a failing one is cleared, "
        "never refused, and nothing is decided about the caller"
    ),
    ("body_limit.py", "_declared_length", "raw-headers[scope]['content-length']"): (
        "the body-size limit reads only the request's content-length from the raw headers; "
        "it decides nothing about the caller"
    ),
    ("static.py", "send_with_headers", "raw-headers[message][?]"): (
        "the security-header middleware rewrites the *response* start message's headers, "
        "dropping the names it sets (a computed set, so the name is unknown); no request "
        "credential is read"
    ),
}


def _string_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "literal"`` (or ``b"literal"``, or annotated)
    assignments, bytes decoded as latin-1 (the ASGI header encoding)."""
    out: dict[str, str] = {}
    for stmt in tree.body:
        targets: list[ast.expr] = []
        value = None
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets, value = [stmt.target], stmt.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str | bytes):
            text = value.value
            for t in targets:
                if isinstance(t, ast.Name):
                    out[t.id] = text.decode("latin-1") if isinstance(text, bytes) else text
    return out


def _scanned_files() -> list[tuple[Path, str]]:
    """(path, name in findings): server files by their path under
    ``pyrite/server``, extension files by their path under the repo."""
    files = [
        (path, path.relative_to(SERVER).as_posix())
        for path in sorted(SERVER.rglob("*.py"))
        if path != SERVER / "credentials.py"
    ]
    for path in sorted(REPO.glob("extensions/*/src/**/*.py")):
        files.append((path, path.relative_to(REPO).as_posix()))
    return files


@functools.cache
def _global_constants() -> dict[str, str]:
    """String constants of every scanned module and of ``credentials.py``,
    for resolving a header name imported from another module. A name bound
    to different values in different modules is left unresolved."""
    seen: dict[str, set[str]] = {}
    paths = [p for p, _ in _scanned_files()] + [SERVER / "credentials.py"]
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, value in _string_constants(tree).items():
            seen.setdefault(name, set()).add(value)
    return {name: next(iter(vals)) for name, vals in seen.items() if len(vals) == 1}


def credential_reads(
    source: str, filename: str, constants: dict[str, str] | None = None
) -> list[tuple[str, str, str]]:
    """Every credential read in ``source`` (the kinds listed above):
    ``(filename, enclosing function, what)``. ``constants`` resolves header
    names imported from other modules; the file's own constants win."""
    tree = ast.parse(source)
    names = {**(constants or {}), **_string_constants(tree)}
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    found: list[tuple[str, str, str]] = []

    def visit(node: ast.AST, func: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func = node.name
        what = _read_of(node, parents, names)
        for w in [what] if isinstance(what, str) else what or []:
            found.append((filename, func, w))
        for child in ast.iter_child_nodes(node):
            visit(child, func)

    visit(tree, "<module>")
    return found


def _header_name(expr: ast.expr, names: dict[str, str]) -> str | None:
    """The lower-cased header name ``expr`` names, or None if unknown."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, bytes):
        return expr.value.decode("latin-1").lower()
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value.lower()
    key = expr.id if isinstance(expr, ast.Name) else getattr(expr, "attr", None)
    if key in names:
        return names[key].lower()
    return None


def _header_read(expr: ast.expr, names: dict[str, str]) -> str | None:
    """The finding for a lookup of header ``expr``: a credential header, or
    a name the scan cannot resolve; None for a known harmless name."""
    name = _header_name(expr, names)
    if name is None:
        return f"headers[?{ast.unparse(expr)}]"
    if name in _CREDENTIAL_HEADERS:
        return f"headers[{name!r}]"
    return None


def _is_headers(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "headers") or (
        isinstance(node, ast.Name) and node.id == "headers"
    )


def _is_cookies_get_call(node: ast.AST) -> bool:
    """``x.cookies.get(K)``: one read, reported by the call."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "cookies"
        and bool(node.args)
    )


def _read_of(
    node: ast.AST, parents: dict[ast.AST, ast.AST], names: dict[str, str]
) -> str | list[str] | None:
    # Any `.cookies` attribute: described by how its parent uses it.
    if isinstance(node, ast.Attribute) and node.attr == "cookies":
        parent = parents.get(node)
        if parent is not None and _is_cookies_get_call(parents.get(parent)):
            return None  # reported once, by the call below
        if isinstance(parent, ast.Subscript) and parent.value is node:
            return f"cookies[{ast.unparse(parent.slice)}]"
        if isinstance(parent, ast.Compare) and node in parent.comparators:
            return f"cookies[{ast.unparse(parent.left)}]"
        return "cookies"
    if _is_cookies_get_call(node):
        return f"cookies[{ast.unparse(node.args[0])}]"
    # A credential header: x.headers.get(K) / getlist / get_list, headers[K], K in headers.
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _HEADER_LOOKUPS
        and _is_headers(node.func.value)
        and node.args
    ):
        return _header_read(node.args[0], names)
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.ctx, ast.Load)
        and _is_headers(node.value)
    ):
        return _header_read(node.slice, names)
    if isinstance(node, ast.Compare) and any(
        isinstance(op, (ast.In, ast.NotIn)) for op in node.ops
    ):
        if any(_is_headers(c) for c in node.comparators):
            return _header_read(node.left, names)
    # Raw ASGI headers: X["headers"] / X.get("headers", ...), named by the
    # header(s) the read picks out (`_raw_header_names`).
    owner = None
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.ctx, ast.Load)
        and isinstance(node.slice, ast.Constant)
        and node.slice.value == "headers"
    ):
        owner = node.value
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "headers"
    ):
        owner = node.func.value
    if owner is not None:
        return [
            f"raw-headers[{ast.unparse(owner)}][{n}]"
            for n in _raw_header_names(node, parents, names)
        ]
    # Parameter declarations that read a request part: Header(), Cookie(), ...
    if isinstance(node, ast.Call):
        fname = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if fname in _PARAM_READERS:
            return f"param:{fname}()"
    return None


def _raw_header_names(
    read: ast.AST, parents: dict[ast.AST, ast.AST], names: dict[str, str]
) -> list[str]:
    """The headers a raw ASGI header read picks out, each ``'name'``
    (lower-cased) when compared to a literal or a module constant, and ``?``
    when the read is used any other way (whole, passed on, compared to a name
    the scan cannot resolve). Recognised: ``for n, v in <read>`` (a loop or a
    comprehension) whose body compares an expression of ``n`` (``n``,
    ``n.lower()``, ``n.decode(...).lower()``) with ``==``/``!=``/``in``/
    ``not in`` to a header name or a tuple/list/set of them."""
    parent = parents.get(read)
    if isinstance(parent, (ast.For, ast.AsyncFor)) and parent.iter is read:
        target, body = parent.target, parent.body
    elif isinstance(parent, ast.comprehension) and parent.iter is read:
        comp = parents.get(parent)
        target, body = parent.target, [comp]
    else:
        return ["?"]
    if not (isinstance(target, ast.Tuple) and target.elts and isinstance(target.elts[0], ast.Name)):
        return ["?"]
    var = target.elts[0].id

    def of_name(expr: ast.AST) -> bool:
        return any(isinstance(n, ast.Name) and n.id == var for n in ast.walk(expr))

    found: set[str] = set()
    uses = 0
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and node.id == var and isinstance(node.ctx, ast.Load):
                uses += 1
            if not isinstance(node, ast.Compare) or len(node.ops) != 1:
                continue
            left, right = node.left, node.comparators[0]
            if not (of_name(left) or of_name(right)):
                continue
            other = right if of_name(left) else left
            for literal in (
                other.elts if isinstance(other, ast.Tuple | ast.List | ast.Set) else [other]
            ):
                name = _header_name(literal, names)
                found.add("?" if name is None else repr(name))
    # a use of the name outside any comparison the scan read: unknown
    compared = sum(
        isinstance(n, ast.Name) and n.id == var
        for stmt in body
        for c in ast.walk(stmt)
        if isinstance(c, ast.Compare) and len(c.ops) == 1
        for n in ast.walk(c)
    )
    if not found or uses > compared:
        found.add("?")
    return sorted(found)


def _server_reads() -> list[tuple[str, str, str]]:
    constants = _global_constants()
    reads = []
    for path, name in _scanned_files():
        reads.extend(credential_reads(path.read_text(encoding="utf-8"), name, constants))
    return reads


def _unreviewed(reads: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """The reads in ``reads`` that no ``REVIEWED_READS`` entry covers. An
    entry covers one read: the first read with its name is reviewed, and each
    further read with the same name is returned, once per extra occurrence."""
    seen: Counter[tuple[str, str, str]] = Counter()
    out = []
    for r in reads:
        seen[r] += 1
        if r not in REVIEWED_READS or seen[r] > 1:
            out.append(r)
    return out


def test_no_hand_read_of_a_credential_outside_the_resolver():
    unreviewed = _unreviewed(_server_reads())
    assert not unreviewed, (
        "A credential read outside pyrite/server/credentials.py decides who the caller is "
        "around the one resolver. Ask credentials.resolve_credential (or resolve_session) "
        "instead. A reviewed entry covers one read; a name listed here that is also in "
        f"REVIEWED_READS is an extra occurrence of it: {unreviewed}"
    )


@pytest.mark.control(reason="keeps the reviewed list honest: every entry is still a real read")
def test_every_reviewed_read_still_exists():
    stale = set(REVIEWED_READS) - set(_server_reads())
    assert not stale, f"remove these from REVIEWED_READS: {sorted(stale)}"


# One planted handler per kind of read: (source of the body, expected finding).
_PLANTED_KINDS = [
    ("cookie-get", 'request.cookies.get("pyrite_session")', "cookies['pyrite_session']"),
    ("cookie-subscript", 'request.cookies["pyrite_session"]', "cookies['pyrite_session']"),
    ("cookie-membership", '"pyrite_session" in request.cookies', "cookies['pyrite_session']"),
    ("cookie-map-dict", "dict(request.cookies)", "cookies"),
    ("cookie-map-items", "request.cookies.items()", "cookies"),
    ("cookie-map-iterated", "[k for k in request.cookies]", "cookies"),
    ("cookie-map-passed", "helper(request.cookies)", "cookies"),
    ("header-get", 'request.headers.get("Authorization")', "headers['authorization']"),
    ("header-subscript", 'request.headers["x-api-key"]', "headers['x-api-key']"),
    ("header-getlist", 'request.headers.getlist("authorization")', "headers['authorization']"),
    ("header-get_list", 'request.headers.get_list("X-API-Key")', "headers['x-api-key']"),
    ("header-raw-cookie", 'request.headers.get("cookie")', "headers['cookie']"),
    ("header-bare-name", 'headers.get("x-api-key")', "headers['x-api-key']"),
    ("header-membership", '"authorization" in request.headers', "headers['authorization']"),
    ("header-not-in", '"x-api-key" not in request.headers', "headers['x-api-key']"),
    ("header-module-constant", "request.headers.get(AUTH_HEADER)", "headers['authorization']"),
    ("header-imported-constant", "request.headers.get(API_KEY_HEADER)", "headers['x-api-key']"),
    ("header-attribute-constant", "request.headers.get(c.API_KEY_HEADER)", "headers['x-api-key']"),
    ("header-unknown-name", "request.headers.get(name)", "headers[?name]"),
    ("raw-scope-subscript", 'scope["headers"]', "raw-headers[scope][?]"),
    ("raw-scope-get", 'scope.get("headers", [])', "raw-headers[scope][?]"),
    ("raw-request-scope", 'request.scope["headers"]', "raw-headers[request.scope][?]"),
    ("param-header", "Header(None)", "param:Header()"),
    ("param-cookie", "fastapi.Cookie(None)", "param:Cookie()"),
    ("param-api-key-header", 'APIKeyHeader(name="X-API-Key")', "param:APIKeyHeader()"),
    ("param-http-bearer", "HTTPBearer()", "param:HTTPBearer()"),
]

_PLANTED_MODULE = """
AUTH_HEADER = "Authorization"

def handler(request, scope, headers, name, c, helper):
    return {body}
"""


@pytest.mark.control(reason="the scan itself: it must see each planted read")
@pytest.mark.parametrize(
    ("body", "expected"), [pytest.param(b, e, id=k) for k, b, e in _PLANTED_KINDS]
)
def test_the_scan_finds_a_planted_hand_read(body, expected):
    # API_KEY_HEADER is not defined in the planted module: it resolves
    # through the scanned modules' constants (credentials.py defines it).
    found = credential_reads(_PLANTED_MODULE.format(body=body), "planted.py", _global_constants())
    assert ("planted.py", "handler", expected) in found, found
    assert all(r not in REVIEWED_READS for r in found)


@pytest.mark.control(reason="the scan itself: a parameter default reads a request part")
def test_the_scan_finds_a_header_or_cookie_parameter_default():
    source = (
        "from typing import Annotated\n"
        "def handler(x_api_key: str = Header(None), s: Annotated[str, Cookie()] = ''):\n"
        "    return x_api_key, s\n"
    )
    found = credential_reads(source, "planted.py")
    assert ("planted.py", "handler", "param:Header()") in found, found
    assert ("planted.py", "handler", "param:Cookie()") in found, found


@pytest.mark.control(reason="the scan itself: what is not a credential read is not flagged")
def test_the_scan_leaves_harmless_reads_alone():
    source = (
        'ACCEPT = "accept"\n'
        "def handler(request, response):\n"
        '    request.headers.get("accept")\n'
        "    request.headers.get(ACCEPT)\n"
        '    "content-type" in request.headers\n'
        '    response.set_cookie("x", "y")\n'
        '    response.delete_cookie("x")\n'
    )
    assert credential_reads(source, "planted.py") == []


# Raw ASGI header reads are named by the header they pick out, so a reviewed
# raw read in a function does not cover a credential read added beside it.
_RAW_HEADER_NAMES = [
    (
        "raw-literal-name",
        "for n, v in scope['headers']:\n        if n == b'x-api-key':\n            return v",
        "raw-headers[scope]['x-api-key']",
    ),
    (
        "raw-constant-name",
        "for n, v in scope.get('headers', []):\n"
        "        if n.lower() == RAW_AUTH:\n            return v",
        "raw-headers[scope]['authorization']",
    ),
    (
        "raw-unknown-name",
        "for n, v in scope['headers']:\n        if n == name:\n            return v",
        "raw-headers[scope][?]",
    ),
    ("raw-used-whole", "return dict(scope['headers'])", "raw-headers[scope][?]"),
]

_RAW_MODULE = """
RAW_AUTH = b"authorization"

def handler(scope, name):
    {body}
"""


@pytest.mark.control(reason="the scan itself: a raw header read is named by its header")
@pytest.mark.parametrize(
    ("body", "expected"), [pytest.param(b, e, id=k) for k, b, e in _RAW_HEADER_NAMES]
)
def test_a_raw_header_read_is_named_by_its_header(body, expected):
    found = credential_reads(_RAW_MODULE.format(body=body), "planted.py")
    assert found == [("planted.py", "handler", expected)], found


@pytest.mark.control(reason="the scan itself: a reviewed function masks no new credential read")
def test_a_credential_read_inside_a_reviewed_raw_header_function_is_flagged():
    source = (
        "def _declared_length(scope):\n"
        '    for name, value in scope.get("headers", []):\n'
        '        if name == b"content-length":\n'
        "            return int(value)\n"
        '        if name == b"authorization":\n'
        "            return value\n"
        "    return None\n"
    )
    unreviewed = [r for r in credential_reads(source, "body_limit.py") if r not in REVIEWED_READS]
    assert unreviewed == [
        ("body_limit.py", "_declared_length", "raw-headers[scope]['authorization']")
    ], unreviewed


@pytest.mark.control(
    reason="the scan itself: a reviewed entry covers one read, not every same-named one"
)
def test_a_second_unknown_raw_header_read_in_a_reviewed_function_is_flagged():
    # Shaped like static.send_with_headers, listed for one raw-headers[message][?]
    # read: a second read of the message's raw headers, whose name the scan
    # cannot resolve, carries the same name and must not hide under the entry.
    source = (
        "async def send_with_headers(message):\n"
        '    names = {"x-frame-options"}\n'
        '    raw = [(k, v) for k, v in message.get("headers", []) if k.lower() not in names]\n'
        '    extra = dict(message["headers"])\n'
        "    return raw, extra\n"
    )
    assert _unreviewed(credential_reads(source, "static.py")) == [
        ("static.py", "send_with_headers", "raw-headers[message][?]")
    ]


@pytest.mark.control(
    reason="the scan itself: a reviewed entry covers one read, not every same-named one"
)
def test_a_second_resolved_read_in_a_reviewed_function_is_flagged():
    # Shaped like auth_endpoints.logout, listed for one cookies[COOKIE_NAME] read.
    source = (
        "def logout(request, auth_service):\n"
        "    token = request.cookies.get(COOKIE_NAME)\n"
        "    if token:\n"
        "        auth_service.logout(token)\n"
        "    return request.cookies[COOKIE_NAME]\n"
    )
    found = credential_reads(source, "auth_endpoints.py", _global_constants())
    assert _unreviewed(found) == [("auth_endpoints.py", "logout", "cookies[COOKIE_NAME]")]
