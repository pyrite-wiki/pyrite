"""The public CLI defaults to the documented JSON commit answer in 0.27."""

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


def test_unasked_commit_prints_json_without_warning(kb):
    out = _pyrite(kb, "kb", "commit", "-k", "demo", "-m", "first")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "deprecated" not in out.stderr.lower()
    answer = json.loads(out.stdout)
    assert answer["success"] is True
    assert answer["outcome"] == "done"
    assert answer["files_changed"] == len(answer["files"])
    assert answer["skipped"] == []


def test_unasked_no_change_answers_done(kb):
    first = _pyrite(kb, "kb", "commit", "-k", "demo", "-m", "first")
    assert first.returncode == 0, first.stdout + first.stderr
    out = _pyrite(kb, "kb", "commit", "-k", "demo", "-m", "second")
    assert out.returncode == 0, out.stdout + out.stderr
    answer = json.loads(out.stdout)
    assert answer["success"] is False
    assert answer["outcome"] == "done"
    assert answer["skipped"] == []


@pytest.mark.parametrize("fmt", ["text", "rich"])
def test_explicit_human_output_is_retained(kb, fmt):
    out = _pyrite(kb, "kb", "commit", "-k", "demo", "-m", "first", "--format", fmt)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "deprecated" not in out.stderr.lower()
    assert "Committed:" in out.stdout
    assert "file(s) changed" in out.stdout


def test_pyrite_format_still_sets_the_default(kb):
    out = _pyrite(kb, "kb", "commit", "-k", "demo", "-m", "first", env={"PYRITE_FORMAT": "rich"})
    assert out.returncode == 0, out.stdout + out.stderr
    assert "Committed:" in out.stdout


def test_text_does_not_become_a_global_format(kb):
    out = _pyrite(kb, "index", "sync", "--format", "text")
    assert out.returncode == 2, out.stdout + out.stderr
    assert "unknown format" in out.stderr.lower()
