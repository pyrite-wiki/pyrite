"""Spike profiler (not product code): pytest plugin that attributes wall time.

  PYTHONPATH=spike SPEEDPROF_OUT=<dir> pytest -p speedprof ...

Per test: setup/call/teardown wall and CPU (self + reaped children); per
fixture: self time; per kind: EXCLUSIVE main-thread time, so the kinds of one
test never sum to more than its wall time. Work a TestClient request does runs
in another thread and is therefore inside `rest.request`.
"""

import functools
import json
import os
import threading
import time
from collections import defaultdict

import pytest

OUT = os.environ.get("SPEEDPROF_OUT", ".")
_main = threading.main_thread()
_stack: list[list] = []  # [key, start, child_time]
_kinds: dict = defaultdict(lambda: [0, 0.0])
_fx_stack: list[float] = []
_tests: dict = {}
_fixtures: dict = defaultdict(lambda: [0, 0.0])
_t0 = time.perf_counter()
_first = [None]
_cur = [None]


def _wrap(owner, name, key):
    orig = getattr(owner, name)

    @functools.wraps(orig)
    def inner(*a, **k):
        if threading.current_thread() is not _main:
            return orig(*a, **k)
        kk = key(a, k) if callable(key) else key
        frame = [kk, time.perf_counter(), 0.0]
        _stack.append(frame)
        try:
            return orig(*a, **k)
        finally:
            _stack.pop()
            total = time.perf_counter() - frame[1]
            for d in (_kinds, _cur[0]["kinds"] if _cur[0] else None):
                if d is not None:
                    e = d.setdefault(kk, [0, 0.0]) if d is not _kinds else d[kk]
                    e[0] += 1
                    e[1] += total - frame[2]
            if _stack:
                _stack[-1][2] += total

    setattr(owner, name, inner)


def _argv_kind(argv):
    if isinstance(argv, (str, bytes)):
        argv = str(argv).split()
    argv = [str(x) for x in argv]
    exe = os.path.basename(argv[0]) if argv else "?"
    if exe == "git":
        sub = next(
            (x for x in argv[1:] if not x.startswith("-") and "=" not in x and "/" not in x), "?"
        )
        return "git.init" if sub == "init" else "git.other"
    if exe.startswith("pyrite"):
        return "proc.pyrite-cli"
    if exe.startswith("python"):
        return "proc.pyrite-cli" if "pyrite.cli" in " ".join(argv) else "proc.python"
    return "proc.other"


def pytest_configure(config):
    import subprocess

    def popen_kind(a, k):
        return _argv_kind(k.get("args", a[1] if len(a) > 1 else []))

    def self_kind(a, k):
        return _argv_kind(a[0].args)

    _wrap(subprocess.Popen, "__init__", popen_kind)
    _wrap(subprocess.Popen, "wait", self_kind)
    _wrap(subprocess.Popen, "communicate", self_kind)
    _wrap(time, "sleep", "sleep")

    import bcrypt
    from starlette.testclient import TestClient
    from typer.testing import CliRunner

    import pyrite.config as pc
    import pyrite.server.api as api
    from pyrite.server.mcp_server import PyriteMCPServer
    from pyrite.storage.database import PyriteDB
    from pyrite.storage.index import IndexManager
    from pyrite.storage.repository import KBRepository

    _wrap(bcrypt, "hashpw", "bcrypt")
    _wrap(bcrypt, "checkpw", "bcrypt")
    _wrap(CliRunner, "invoke", "cli.invoke")
    _wrap(TestClient, "request", "rest.request")
    _wrap(TestClient, "__enter__", "rest.lifespan")
    _wrap(TestClient, "__exit__", "rest.lifespan")
    _wrap(api, "create_app", "rest.create_app")
    _wrap(PyriteMCPServer, "__init__", "mcp.server_init")
    _wrap(PyriteDB, "__init__", "db.open+migrate")
    _wrap(PyriteDB, "close", "db.close")
    for n in ("index_all", "index_kb", "sync_incremental"):
        if hasattr(IndexManager, n):
            _wrap(IndexManager, n, "index.build")
    _wrap(KBRepository, "save", "repo.save")
    _wrap(pc, "load_config", "config.load")


def _cpu():
    t = os.times()
    return t.user + t.system + t.children_user + t.children_system


def _phase(item, name):
    rec = _tests.setdefault(item.nodeid, {"kinds": {}})
    _cur[0] = rec
    if _first[0] is None:
        _first[0] = time.perf_counter() - _t0
    w, c = time.perf_counter(), _cpu()
    try:
        return (yield)
    finally:
        rec[name] = [time.perf_counter() - w, _cpu() - c]
        _cur[0] = None


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_setup(item):
    return (yield from _phase(item, "setup"))


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_call(item):
    return (yield from _phase(item, "call"))


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item):
    return (yield from _phase(item, "teardown"))


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef, request):
    t = time.perf_counter()
    _fx_stack.append(0.0)
    try:
        return (yield)
    finally:
        child = _fx_stack.pop()
        total = time.perf_counter() - t
        if _fx_stack:
            _fx_stack[-1] += total
        e = _fixtures[
            f"{fixturedef.baseid or '<plugin>'}::{fixturedef.argname}[{fixturedef.scope}]"
        ]
        e[0] += 1
        e[1] += total - child


def pytest_sessionfinish(session):
    w = os.environ.get("PYTEST_XDIST_WORKER", "main")
    if not _tests:
        return
    with open(os.path.join(OUT, f"prof-{w}.json"), "w") as f:
        json.dump(
            {
                "worker": w,
                "startup_to_first_test": _first[0],
                "session": time.perf_counter() - _t0,
                "tests": _tests,
                "fixtures": _fixtures,
                "kinds": _kinds,
            },
            f,
        )
