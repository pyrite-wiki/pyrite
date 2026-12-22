"""Spike: record which product functions each test executes (sys.monitoring).

Each function fires once per test (DISABLE + restart_events), so overhead is
small. Child processes are not seen: tests that start one are marked, and the
replay always selects them.
"""

import json
import os
import subprocess
import sys

import pytest

OUT = os.environ.get("SPEEDPROF_OUT", ".")
ROOT = os.getcwd() + os.sep
M = sys.monitoring
TOOL = 4
_ids: dict = {}
_tests: dict = {}
_cur: list = [None]
_child = [False]


def _start(code, _offset):
    f = code.co_filename
    if f.startswith(ROOT) and _cur[0] is not None:
        r = f[len(ROOT) :]
        if r.startswith(("pyrite/", "extensions/")) and "/tests/" not in r:
            key = f"{r}:{code.co_firstlineno}:{code.co_qualname}"
            _cur[0].add(_ids.setdefault(key, len(_ids)))
    return M.DISABLE


def pytest_configure(config):
    M.use_tool_id(TOOL, "covmap")
    M.register_callback(TOOL, M.events.PY_START, _start)
    M.set_events(TOOL, M.events.PY_START)
    init = subprocess.Popen.__init__

    def popen(self, args, *a, **k):
        exe = os.path.basename(str(args[0] if isinstance(args, (list, tuple)) else args.split()[0]))
        if exe != "git":
            _child[0] = True
        return init(self, args, *a, **k)

    subprocess.Popen.__init__ = popen


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    import time

    _cur[0], _child[0] = set(), False
    M.restart_events()
    t = time.perf_counter()
    try:
        return (yield)
    finally:
        # Module fixtures: what the first test's setup ran is charged to it only.
        _tests[item.nodeid] = [round(time.perf_counter() - t, 4), _child[0], sorted(_cur[0])]
        _cur[0] = None


def pytest_sessionfinish(session):
    if _tests:
        with open(f"{OUT}/cov-{os.environ.get('PYTEST_XDIST_WORKER', 'main')}.json", "w") as f:
            json.dump({"ids": _ids, "tests": _tests}, f)
