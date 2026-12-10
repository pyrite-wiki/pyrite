"""Collecting the suite imports no ML framework (#2106).

A module-level ``pytest.importorskip("sentence_transformers")`` imported torch
in every xdist worker at collection: 1192 MB peak per worker against 389 MB
without it (whole-suite collection at ``-n 2``, measured 2026-12-10). The
tests that need the model import it when they run. This collects the whole
suite once, in a subprocess, and fails if any test module brings torch,
sentence-transformers or transformers in at import time, wherever the
import hides (a test module, a conftest, a helper, a plugin it loads).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HEAVY = ("torch", "sentence_transformers", "transformers")

_PROBE = f"""
import json, os, sys

def pytest_collection_finish(session):
    seen = sorted(m for m in {HEAVY!r} if m in sys.modules)
    with open(os.environ["PYRITE_COLLECT_PROBE_OUT"], "w") as f:
        json.dump({{"heavy": seen, "items": len(session.items)}}, f)
"""


@pytest.mark.timeout(
    # Whole-suite collection: ~20 s locally, more on a busy CI shard.
    300
)
def test_collecting_the_suite_imports_no_ml_framework(tmp_path):
    (tmp_path / "pyrite_collect_probe.py").write_text(_PROBE)
    out = tmp_path / "probe.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(tmp_path), env.get("PYTHONPATH")]))
    env["PYRITE_COLLECT_PROBE_OUT"] = str(out)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:xdist",
            "-p",
            "no:cacheprovider",
            "-p",
            "pyrite_collect_probe",
            "tests/",
            "extensions/",
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=280,
    )
    assert out.exists(), (
        f"collection did not finish (exit {proc.returncode}):\n{proc.stdout[-3000:]}"
    )
    result = json.loads(out.read_text())
    assert result["items"] > 1000, result
    assert result["heavy"] == [], (
        f"collecting the suite imported {result['heavy']}: a module-level import or "
        "pytest.importorskip of an ML package costs every xdist worker ~800 MB (#2106). "
        "Check with importlib.util.find_spec at module level and import inside the test."
    )
