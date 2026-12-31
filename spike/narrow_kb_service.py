"""An experiment, not code to keep: what breaks when `ctx.kb_service` is the caller's session.

ADR-0060 question 6. A pytest plugin, run over the extensions' own tests:

    PYTHONPATH=spike .venv/bin/pytest -p narrow_kb_service extensions/encyclopedia/tests \
        extensions/journalism-investigation/tests extensions/social/tests extensions/zettelkasten/tests

Q6_REFUSE=1 (default) refuses `.db`, `.config` and every method the session lacks; 0 lets them
through and counts them. Results: SPIKE.md S16.
"""

import collections
import os
import traceback

from pyrite.engine.native import NativeEngine
from pyrite.engine.surface import EngineService
from pyrite.services import write_target

LOG = collections.Counter()
REFUSE = os.environ.get("Q6_REFUSE", "1") == "1"
MADE = [0]


class Narrow(EngineService):
    def __init__(self, svc):
        MADE[0] += 1
        self._real = svc
        super().__init__(NativeEngine(svc.config, svc.db, svc=svc), svc.config)

    def _leak(self, name):
        st = traceback.extract_stack()[:-2]
        if "/pyrite/engine/" in st[-1].filename:
            return
        f = [x for x in st if "/extensions/" in x.filename and "/src/" in x.filename]
        at = f"{f[-1].filename.split('/src/')[1]}:{f[-1].lineno}" if f else "?"
        LOG[f"{name} at {at}"] += 1
        if REFUSE:
            raise RuntimeError(f"Q6: the session has no `{name}`")

    @property
    def db(self):
        self._leak("db")
        return self._real.db

    @property
    def config(self):
        self._leak("config")
        return self._real.config

    @config.setter
    def config(self, v):
        self.__dict__["_c"] = v

    def create_entry(
        self,
        kb_name,
        entry_id,
        title,
        entry_type,
        body="",
        *,
        allow_undeclared=True,
        owns=frozenset(),
        **kw,
    ):
        if owns:
            LOG["create_entry(owns=)"] += 1
        spec = {**kw, "title": title, "entry_type": entry_type, "body": body, "id": entry_id}
        return self.create(kb_name, {k: v for k, v in spec.items() if v is not None}).entry

    def create(self, kb_name, spec, *, allow_undeclared=False, **kw):
        return super().create(kb_name, spec)

    def update_entry(self, entry_id, kb_name, **up):
        return self.update(entry_id, kb_name, up).entry

    def __getattr__(self, name):
        if name.startswith("__") or name in ("_roots", "_c", "_real", "session", "engine"):
            raise AttributeError(name)
        self._leak(name)
        return getattr(self._real, name)


real = write_target.context_kb_service
write_target.context_kb_service = lambda ctx: Narrow(real(ctx))


def pytest_terminal_summary(terminalreporter):
    terminalreporter.write_line(f"Q6 made {MADE[0]} narrowed services")
    for k, n in LOG.most_common():
        terminalreporter.write_line(f"Q6 {n:5} {k}")
