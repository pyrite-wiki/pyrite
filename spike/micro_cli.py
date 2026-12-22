# ruff: noqa: B007, B023, E402, UP031 -- spike measurement script
"""Where one in-process CLI invoke goes. Isolated config dir; relative shares."""

import cProfile
import io
import os
import pstats
import tempfile
import time

d = tempfile.mkdtemp(prefix="spike-cli-")
os.environ["PYRITE_CONFIG_DIR"] = d
import typer
from typer.testing import CliRunner

from pyrite.cli import app

r = CliRunner()
args = ["kb", "list", "--format", "json"]
r.invoke(app, args)


def best(f, n=8):
    o = []
    for _ in range(n):
        t = time.perf_counter()
        f()
        o.append(time.perf_counter() - t)
    return "min %.1fms med %.1fms" % (1000 * min(o), 1000 * sorted(o)[n // 2])


print("get_command   ", best(lambda: typer.main.get_command(app)))
print("invoke        ", best(lambda: r.invoke(app, args)))
cmd = typer.main.get_command(app)
import click.testing

print("invoke, cached", best(lambda: click.testing.CliRunner().invoke(cmd, args)))
p = cProfile.Profile()
p.runcall(lambda: [r.invoke(app, args) for _ in range(5)])
s = io.StringIO()
pstats.Stats(p, stream=s).sort_stats("cumtime").print_stats(22)
print(s.getvalue()[:4500])
