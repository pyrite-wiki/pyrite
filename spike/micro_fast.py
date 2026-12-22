# ruff: noqa: B007, B023, E402, UP031 -- spike measurement script
"""create_app before/after the memo, same process."""

import os
import sys
import tempfile
import time
from pathlib import Path

d = Path(tempfile.mkdtemp(prefix="spike-fast-"))
os.environ["PYRITE_CONFIG_DIR"] = str(d)
sys.path.insert(0, "spike")
import fastworlds

from pyrite.config import PyriteConfig, Settings
from pyrite.server.api import create_app

n = [0]


def one():
    n[0] += 1
    p = d / str(n[0])
    p.mkdir()
    t = time.perf_counter()
    create_app(
        PyriteConfig(knowledge_bases=[], settings=Settings(index_path=p / "i.db"))
    ).state.pyrite_db.close()
    return 1000 * (time.perf_counter() - t)


def med(k=9):
    return "%.1fms" % sorted(one() for _ in range(k))[k // 2]


one()
a = med()
fastworlds._install_app()
one()
print("create_app+close before", a, "after", med())
