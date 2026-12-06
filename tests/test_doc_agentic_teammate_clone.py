"""The agentic-development tutorial's teammate-clone step is a fresh machine (#2204).

`scripts/run_tutorial.py` runs every block with ``PYRITE_DATA_DIR`` pinned to
the first temp HOME's ``.pyrite``. The teammate step gives the clone its own
``HOME`` and ``PYRITE_CONFIG_DIR``; if it does not also give it its own
``PYRITE_DATA_DIR``, the clone opens the first machine's ``index.db``, where
the KB is already registered (at the original path), so ``kb discover --add``
honestly answers ``"already_registered": true`` and indexes nothing. That is
what turned the dev ``smoke`` job red after #2158 stopped running
``pyrite index sync`` in this step.

The runner checks ``expect-text "already_registered": false`` word by word,
and ``false`` matched git's detached-HEAD advice, so the check could not see
this. These tests check the whole phrase.

The test runs the page's own two teammate blocks, in the runner's environment,
against a small committed software KB named like the tutorial's.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TUTORIAL = REPO / "docs" / "tutorials" / "agentic-development.md"
STEP = "### 1. A teammate or cloud session clones the repository"

ADR = """\
---
id: adr-0001
type: adr
title: TimestampSigner signs with a time
adr_number: 1
status: accepted
date: '2026-01-01'
---

TimestampSigner appends a timestamp before signing.
"""


@pytest.fixture(scope="module")
def run_tutorial():
    spec = importlib.util.spec_from_file_location(
        "run_tutorial_2204", REPO / "scripts" / "run_tutorial.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _teammate_items(run_tutorial, scratch: Path) -> list[tuple[str, str]]:
    """The page's items from the teammate step up to the next step."""
    text = TUTORIAL.read_text(encoding="utf-8")
    start = text.index(STEP)
    end = text.index("\n### ", start + len(STEP))
    section = scratch / "teammate-step.md"  # extract_items reads a path
    section.write_text(text[start:end], encoding="utf-8")
    return run_tutorial.extract_items(section)


def _runner_env(home: Path) -> dict[str, str]:
    """The environment run_tutorial.py gives every block (main())."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYRITE_")}
    env.pop("CLAUDE_CONFIG_DIR", None)
    env.update(
        {
            "HOME": str(home),
            "PYRITE_DATA_DIR": str(home / ".pyrite"),
            "PYRITE_CONFIG_DIR": str(home / ".pyrite"),
            "PYRITE_AUTO_EMBED": "0",
            "HF_HUB_OFFLINE": "1",
            "NO_COLOR": "1",
            "GIT_AUTHOR_NAME": "Tutorial",
            "GIT_AUTHOR_EMAIL": "tutorial@example.invalid",
            "GIT_COMMITTER_NAME": "Tutorial",
            "GIT_COMMITTER_EMAIL": "tutorial@example.invalid",
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
        }
    )
    return env


def _sh(args: list[str], cwd: Path, env: dict[str, str]) -> str:
    done = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"{args}: {done.stdout}\n{done.stderr}"
    return done.stdout


def test_teammate_clone_step_registers_and_indexes_on_a_fresh_machine(tmp_path, run_tutorial):
    home = tmp_path / "pyrite-tutorial-home"
    home.mkdir()
    env = _runner_env(home)

    # Act 1 on the first machine: a committed software KB named itsdangerous,
    # registered and indexed in the runner's ~/.pyrite.
    repo = home / "itsdangerous"
    repo.mkdir()
    _sh(["git", "init", "-q", "."], repo, env)
    _sh(["pyrite", "init", "-t", "software", "--path", "kb", "--name", "itsdangerous"], repo, env)
    (repo / "kb" / "adrs" / "0001-timestamp-signer.md").write_text(ADR, encoding="utf-8")
    _sh(["pyrite", "index", "sync"], repo, env)
    _sh(["git", "add", "kb"], repo, env)
    _sh(["git", "commit", "-qm", "kb"], repo, env)

    items = _teammate_items(run_tutorial, tmp_path)
    blocks = [body for kind, body in items if kind == "block"]
    assert len(blocks) == 2, items

    # The clone step, as the runner runs it.
    clone = run_tutorial.run_block(blocks[0], repo, env)
    output = run_tutorial.strip_marker(clone.stdout) + clone.stderr
    assert clone.returncode == 0, output
    row = json.loads(run_tutorial.strip_marker(clone.stdout))["discovered"][0]
    assert row["path"].endswith("itsdangerous-teammate/kb")
    assert row["type"] == "software"
    assert row["already_registered"] is False, output
    assert row["entries_indexed"] >= 1, output
    # Every expect-text the page promises for this block, as a whole phrase.
    clone_directives = items[items.index(("block", blocks[0])) + 1 :]
    phrases = []
    for kind, text in clone_directives:
        if kind != "directive":
            break
        if text.startswith("expect-text "):
            phrases.append(text[len("expect-text ") :])
    assert '"already_registered": false' in phrases
    for phrase in phrases:
        assert phrase in output, f"{phrase!r} not in:\n{output}"

    # The search step reads the clone's own index, not the first machine's.
    cwd = run_tutorial.resulting_cwd(clone.stdout, repo)
    search = run_tutorial.run_block(blocks[1], cwd, env)
    assert search.returncode == 0, search.stdout + search.stderr
    run_tutorial.assert_expected_ids(
        blocks[1], run_tutorial.strip_marker(search.stdout), ["itsdangerous:adr-0001"]
    )
    teammate_index = home / "teammate-home" / ".pyrite" / "index.db"
    assert teammate_index.exists(), "the teammate step must build its own index"
