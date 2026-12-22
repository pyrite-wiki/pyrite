# ruff: noqa: E402 -- spike measurement script
"""Resident memory growth per create_app, without and with the app memo."""

import gc
import os
import sys
import tempfile
from pathlib import Path

d = Path(tempfile.mkdtemp(prefix="spike-leak-"))
os.environ["PYRITE_CONFIG_DIR"] = str(d)
sys.path.insert(0, "spike")
import fastworlds

from pyrite.config import PyriteConfig, Settings
from pyrite.server.api import create_app

if sys.argv[1] == "memo":
    fastworlds._install_app()


def rss():
    gc.collect()
    return int(Path("/proc/self/statm").read_text().split()[1]) * 4 / 1024


def app(i):
    cfg = PyriteConfig(knowledge_bases=[], settings=Settings(index_path=d / f"{i}.db"))
    create_app(cfg).state.pyrite_db.close()


for i in range(20):
    app(i)
a = rss()
for i in range(20, 80):
    app(i)
print(f"{sys.argv[1]:5} {(rss() - a) / 60:.2f} MB per app")
