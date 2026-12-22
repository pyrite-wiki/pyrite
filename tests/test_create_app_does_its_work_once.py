"""What building an app costs, and that a dropped app is freed (#2695).

`create_app` is the largest single cost of the test suite, and every
`pyrite serve` pays it too. Three properties keep it cheap. Each is stated on
what FastAPI is asked to do, never on a clock.
"""

from __future__ import annotations

import gc
import inspect
import weakref

import pytest

pytest.importorskip("fastapi", reason="fastapi not installed")

from fastapi import APIRouter, Depends
from starlette.testclient import TestClient

import pyrite.server.endpoints as endpoints
from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.server import api
from pyrite.server.api import create_app


def _config(root, name="kb"):
    kb = root / name
    kb.mkdir()
    return PyriteConfig(
        knowledge_bases=[KBConfig(name=name, path=kb, kb_type="generic")],
        settings=Settings(index_path=root / f"{name}.db"),
    )


class _CountsReads:
    """A dependency that counts how often its signature is read, which is what
    FastAPI does each time it resolves a route that names it."""

    def __init__(self):
        self.reads = 0

    @property
    def __signature__(self):
        self.reads += 1
        return inspect.Signature()

    def __call__(self):
        return "probe"


@pytest.fixture
def probe(monkeypatch):
    """``GET /api/cost-probe`` in the app, with a dependency that counts."""
    probe = _CountsReads()
    router = APIRouter()

    @router.get("/cost-probe")
    def cost_probe(value: str = Depends(probe)):
        return value

    assert probe.reads, "the probe no longer sees FastAPI read a dependency"
    monkeypatch.setattr(endpoints, "all_routers", [*endpoints.all_routers, router])
    api._api_router.cache_clear()
    yield probe
    api._api_router.cache_clear()


def test_a_second_app_does_not_resolve_the_routes_again(tmp_path, probe):
    first = create_app(_config(tmp_path, "one"))
    after_first = probe.reads
    second = create_app(_config(tmp_path, "two"))
    try:
        assert probe.reads == after_first
        for app in (first, second):
            with TestClient(app, base_url="http://localhost") as client:
                assert client.get("/api/cost-probe").json() == "probe"
        assert probe.reads > after_first
    finally:
        first.state.pyrite_db.close()
        second.state.pyrite_db.close()


def test_a_request_does_not_resolve_its_route_again(tmp_path, probe):
    """With an entry in `dependency_overrides`, FastAPI re-reads every
    dependency of a route on every request; Pyrite's own app has none."""
    app = create_app(_config(tmp_path))
    try:
        with TestClient(app, base_url="http://localhost") as client:
            assert client.get("/api/cost-probe").status_code == 200
            after_first = probe.reads
            assert client.get("/api/cost-probe").status_code == 200
            assert probe.reads == after_first
    finally:
        app.state.pyrite_db.close()


@pytest.mark.parametrize("used", ["built", "served"])
def test_a_dropped_app_is_freed(tmp_path, used):
    """FastAPI caches what it learns about a callable for the life of the
    process. A handler or dependency that closed over the app kept the app,
    about 3 MB each, for every app a test worker built."""

    def build():
        app = create_app(_config(tmp_path))
        if used == "served":
            with TestClient(app, base_url="http://localhost") as client:
                assert client.get("/health").status_code == 200
                assert client.get("/api/kbs").status_code == 200
                assert client.get("/api/stats").status_code == 200
        app.state.pyrite_db.close()
        return weakref.ref(app)

    ref = build()
    gc.collect()
    assert ref() is None
