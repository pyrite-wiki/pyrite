"""Spike prototype A: build expensive, immutable things once per worker.

  PYTHONPATH=spike SPIKE_FAST=cli,db,app pytest -p fastworlds ...

Every test still runs the real CLI, app, config loader, indexer and SQLite
file. What is reused is what a test cannot tell apart from a fresh build:

cli  the click tree Typer builds from an app. A real `pyrite` process builds
     it once; CliRunner rebuilds it on every invoke. Key: identity of every
     registration and callback in the tree, so a test that plants, adds or
     pops a command gets a fresh build.
db   the empty, migrated index file. Made once by the real PyriteDB open, then
     copied to a world's index path; the world still opens it through the
     whole open path (lock, pragmas, extensions, migration and repair checks).
     Only `build_world` uses it, and only when the index file does not exist.
app  FastAPI's reading of a handler's signature, and the dependency subtree a
     route or a parameter names (the auth chain, repeated on every route),
     memoised by their arguments. Routes, app, state and lifespan are built per app.
"""

import functools
import os
import shutil
from collections import OrderedDict

import pytest

FAST = set(filter(None, os.environ.get("SPIKE_FAST", "cli,db,app").split(",")))
STATS = {"cli_hit": 0, "cli_miss": 0, "db_copy": 0}


# -- cli ----------------------------------------------------------------------
def _parts(app, out):
    out += [app, app.info, app.registered_callback]
    if app.registered_callback:
        out.append(app.registered_callback.callback)
    for c in app.registered_commands:
        out += [c, c.callback, c.cls, c.name, c.hidden, c.help]
    for g in app.registered_groups:
        out += [g, g.callback, g.cls, g.name, g.hidden]
        if g.typer_instance is not None:
            _parts(g.typer_instance, out)
    return out


def _install_cli():
    import typer.testing as tt

    build = tt._get_command
    cache: OrderedDict = OrderedDict()  # ids -> (strong refs, command)

    def get_command(app):
        parts = _parts(app, [])
        key = tuple(map(id, parts))
        hit = cache.get(key)
        if hit is None:
            STATS["cli_miss"] += 1
            hit = cache[key] = (parts, build(app))  # parts kept: ids stay unique
            if len(cache) > 8:
                cache.popitem(last=False)
        else:
            STATS["cli_hit"] += 1
            cache.move_to_end(key)
        return hit[1]

    tt._get_command = get_command


# -- db -----------------------------------------------------------------------
_templates: dict = {}


def _install_db(tmpdir):
    import tests._world as w
    from pyrite.plugins import get_registry
    from pyrite.storage.database import PyriteDB
    from pyrite.storage.migrations import CURRENT_VERSION

    build = w.build_world

    def template():
        key = (CURRENT_VERSION, repr(get_registry().get_all_db_tables()))
        if key not in _templates:
            path = tmpdir / f"template-{len(_templates)}" / "index.db"
            PyriteDB(path).close()
            assert not path.with_name("index.db-wal").exists()  # checkpointed
            _templates[key] = path
        return _templates[key]

    class FastWorld(w.World):
        def __init__(self, root, config_dir, config, rest):
            s = config.settings
            path = s.index_path
            if getattr(s, "search_backend", "sqlite") == "sqlite" and not os.path.lexists(path):
                src = template()
                os.makedirs(path.parent, mode=0o700, exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
                    shutil.copyfileobj(inp, out)
                STATS["db_copy"] += 1
            super().__init__(root, config_dir, config, rest)

    w.World = FastWorld
    assert build.__globals__["World"] is FastWorld


# -- app ----------------------------------------------------------------------
def _install_app():
    from fastapi.dependencies import utils as du

    signature, dependant = du.get_typed_signature, du.get_dependant
    signatures: dict = {}
    dependants: dict = {}

    @functools.wraps(signature)
    def get_typed_signature(call):
        try:
            if call not in signatures:
                signatures[call] = signature(call)
            return signatures[call]
        except TypeError:  # unhashable callable
            return signature(call)

    @functools.wraps(dependant)
    def get_dependant(**kw):
        # Only a parameter's sub-dependency (named): the caller appends it and
        # does not change it. A route's own dependant is mutated, so is built.
        if kw.get("name") is None:
            return dependant(**kw)
        try:
            key = tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in sorted(kw.items()))
            if key not in dependants:
                dependants[key] = dependant(**kw)
            return dependants[key]
        except TypeError:
            return dependant(**kw)

    from fastapi import routing

    build = routing._build_dependant_with_parameterless_dependencies
    built: dict = {}

    @functools.wraps(build)
    def route_dependant(*, path, call, dependencies):
        # Overrides are looked up per request through the app, never stored here.
        try:
            key = (path, call, tuple(dependencies))
            if key not in built:
                built[key] = build(path=path, call=call, dependencies=dependencies)
            return built[key]
        except TypeError:
            return build(path=path, call=call, dependencies=dependencies)

    routing._build_dependant_with_parameterless_dependencies = route_dependant
    du.get_typed_signature = get_typed_signature
    du.get_dependant = get_dependant


def pytest_configure(config):
    if "cli" in FAST:
        _install_cli()
    if "app" in FAST:
        _install_app()


@pytest.fixture(scope="session", autouse=True)
def _spike_fast_db(tmp_path_factory):
    if "db" in FAST:
        _install_db(tmp_path_factory.mktemp("spike-template"))
    yield
    out = os.environ.get("SPIKE_STATS")
    if out:
        with open(f"{out}-{os.environ.get('PYTEST_XDIST_WORKER', 'main')}", "w") as f:
            f.write(repr(STATS))
