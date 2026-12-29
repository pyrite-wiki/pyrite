"""Pyrite's REST routes, their bodies unchanged, on the engine interface.

The routes take their services by injection, so this is one override. Each
request is asked by an administrator, who reads every KB, and by a reader who
may not know that `hidden` is there.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pyrite.config import AuthConfig, KBConfig
from pyrite.engine.surface import VARIABLE
from pyrite.server import api
from pyrite.server.on_engine import ServiceForEach
from pyrite.services.kb_service import KBService
from tests._world import build_world
from tests.auth_seed import seed_and_sign_in
from tests.engine.test_mcp_on_the_line import FILES, KB, plain

ASKED = [
    "/api/entries?sort_by=title&sort_order=asc",
    "/api/entries?kb=open&where=pages > 5",
    "/api/entries?agg=count(*) by type",
    "/api/entries?kb=open&where=pages ~ 5",
    "/api/entries?kb=hidden",
    "/api/entries/one?kb=open",
    "/api/entries/one",
    "/api/entries/secret?kb=hidden",
    "/api/entries/secret",
    "/api/entries/nobody?kb=open",
    "/api/entries/types?kb=open",
    "/api/search?q=gardens&mode=keyword",
    "/api/search?q=gardens&mode=keyword&where=pages > 5",
    "/api/tags",
    "/api/timeline",
    "/api/kbs/open/orient",
    "/api/kbs/hidden/orient",
]
SERVICES = (api.get_kb_service, api.get_read_kb_service, api.get_search_service)


@pytest.fixture
def world(tmp_path):
    base = tmp_path
    for name in ("open", "hidden"):
        (base / name).mkdir()
        (base / name / "kb.yaml").write_text(KB.format(name=name))
    for path, text in FILES.items():
        (base / path).write_text(f"---\nid: {path.split('/')[1][:-3]}\n{text}\n")
    auth = AuthConfig(enabled=True, allow_registration=True, anonymous_tier="none")
    made = build_world(
        base,
        kbs=[
            KBConfig(name=n, path=base / n, kb_type="generic", default_role=role)
            for n, role in (("open", "read"), ("hidden", "none"))
        ],
        settings={"auto_embed": False, "auth": auth},
    )
    clients = {}
    for name, role in (("admin", "admin"), ("reader", "read")):
        clients[name] = TestClient(made.app)
        seed_and_sign_in(clients[name], f"{name}-1", "password123", role=role)
    yield base, made, clients
    made.close()


@pytest.mark.parametrize("who", ["admin", "reader"])
def test_a_route_answers_the_same(world, monkeypatch, who):
    base, made, clients = world
    before = [clients[who].get(url) for url in ASKED]
    monkeypatch.setenv(VARIABLE, "native")
    line = ServiceForEach.over(KBService(made.config, made.db))
    for service in SERVICES:
        monkeypatch.setitem(made.app.dependency_overrides, service, lambda: line)
    after = [clients[who].get(url) for url in ASKED]
    for url, one, two in zip(ASKED, before, after, strict=True):
        assert (url, two.status_code, plain(two.json(), base)) == (
            url,
            one.status_code,
            plain(one.json(), base),
        )
        if who == "reader":
            assert "covert" not in two.text and "Secret" not in two.text
    assert {200, 422} < {one.status_code for one in before}
