"""`pyrite kb commit` keeps text as its default output in 0.26.x, and says it
is going: with no format asked for, the answer is text for a person and a
deprecation warning on stderr names 0.27, the release that makes JSON the
default. An asked-for format (`--format`, or `PYRITE_FORMAT`) gets that format
and no warning.

The real command line in a scratch HOME, as `test_requested_effect_exit_code`
runs it: the warning is a property of what a person's terminal shows.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def _env(root: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "PYRITE_FORMAT"}
    env.update(
        {
            "HOME": str(root / "home"),
            "PYRITE_CONFIG_DIR": str(root / "cfg"),
            "HF_HOME": str(root / "hf"),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "PYRITE_AUTO_EMBED": "0",
            "NO_COLOR": "1",
            "COLUMNS": "200",
        }
    )
    return env


def _pyrite(root: Path, *args: str, env: dict[str, str] | None = None):
    code = "import sys; from pyrite.cli import app; sys.argv[0]='pyrite'; app()"
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        capture_output=True,
        text=True,
        env={**_env(root), **(env or {})},
        cwd=root,
        timeout=120,
    )


@pytest.fixture
def kb(tmp_path):
    (tmp_path / "home").mkdir()
    path = tmp_path / "kb"
    made = _pyrite(
        tmp_path, "init", "-t", "research", "-p", str(path), "-n", "demo", "--format", "rich"
    )
    assert made.returncode == 0, made.stdout + made.stderr
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.invalid"],
        ["config", "user.name", "T"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, timeout=120)
    return tmp_path


def _warned(stderr: str) -> bool:
    text = stderr.lower()
    return "deprecated" in text and "0.27" in text and "kb commit" in text


def test_unasked_commit_prints_text_and_warns_naming_0_27(kb):
    out = _pyrite(kb, "kb", "commit", "-k", "demo", "-m", "first")
    assert out.returncode == 0, out.stdout + out.stderr
    assert _warned(out.stderr), out.stderr
    assert "Committed:" in out.stdout, out.stdout
    with pytest.raises(json.JSONDecodeError):
        json.loads(out.stdout)


def test_unasked_refusal_still_warns(kb):
    out = _pyrite(kb, "kb", "commit", "-k", "demo", "-m", "x", "-p", "/abs/path.md")
    assert out.returncode == 1, out.stdout + out.stderr
    assert _warned(out.stderr), out.stderr


@pytest.mark.parametrize("fmt", ["json", "rich"])
def test_an_asked_format_gets_no_warning(kb, fmt):
    out = _pyrite(kb, "kb", "commit", "-k", "demo", "-m", "first", "--format", fmt)
    assert out.returncode == 0, out.stdout + out.stderr
    assert not _warned(out.stderr), out.stderr
    if fmt == "json":
        assert json.loads(out.stdout)["success"] is True


def test_pyrite_format_counts_as_asked(kb):
    out = _pyrite(kb, "kb", "commit", "-k", "demo", "-m", "first", env={"PYRITE_FORMAT": "json"})
    assert out.returncode == 0, out.stdout + out.stderr
    assert not _warned(out.stderr), out.stderr
    assert json.loads(out.stdout)["success"] is True
