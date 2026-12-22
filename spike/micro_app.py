# ruff: noqa: B007, B023, E402, UP031 -- spike measurement script
"""Where create_app and a PyriteDB open go. Isolated temp dirs; relative shares."""

import cProfile
import io
import os
import pstats
import tempfile
import time
from pathlib import Path

d = Path(tempfile.mkdtemp(prefix="spike-app-"))
os.environ["PYRITE_CONFIG_DIR"] = str(d)
import shutil

from pyrite.config import PyriteConfig, Settings
from pyrite.server.api import create_app
from pyrite.storage.database import PyriteDB

n = [0]


def cfg():
    n[0] += 1
    p = d / str(n[0])
    p.mkdir()
    return PyriteConfig(knowledge_bases=[], settings=Settings(index_path=p / "index.db"))


def app():
    create_app(cfg()).state.pyrite_db.close()


def db():
    PyriteDB(cfg().settings.index_path).close()


app()
db()
src = cfg().settings.index_path
x = PyriteDB(src)
x.close()


def copied():
    p = cfg().settings.index_path
    shutil.copy(src, p)
    PyriteDB(p).close()


def best(f, k=8):
    o = []
    for _ in range(k):
        t = time.perf_counter()
        f()
        o.append(time.perf_counter() - t)
    return "min %.1fms med %.1fms" % (1000 * min(o), 1000 * sorted(o)[k // 2])


print("create_app+close       ", best(app))
print("PyriteDB fresh+close   ", best(db))
print("PyriteDB on copied file", best(copied))
for f in (app, db):
    p = cProfile.Profile()
    p.runcall(lambda: [f() for _ in range(5)])
    s = io.StringIO()
    pstats.Stats(p, stream=s).sort_stats("cumtime").print_stats(26)
    print(s.getvalue()[:4800])
