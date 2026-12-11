"""A subscribe or fork refusal answers the same code on every surface.

Property: for the same refusal, ``pyrite repo subscribe|fork``, ``pyrite-admin
repo subscribe|fork`` and REST ``POST /api/repos/subscribe`` answer the same
code, the service's own, and an incomplete unwind names what remains on each.
MCP has no subscribe or fork tool.

Medium tests: a real world (config, index, CLI, REST app) and the real
``RepoService``. Only the process edges are replaced: the ``git clone``
subprocess clones a local repository in place of github.com, GitHub's fork
API answers with the fork's URL, and the caller's GitHub identity lookup
answers nobody. An unwind that cannot remove the clone is a stdlib
``shutil.rmtree`` that removes nothing.
"""

import contextlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from pyrite.services import git_service
from pyrite.services.git_service import GitService, _git_env

UPSTREAM_URL = "https://github.com/someone/notes"
FORK_CLONE_URL = "https://github.com/me/notes.git"
NAMES = {"subscribe": "someone/notes", "fork": "me/notes"}
EXISTING_KB = "k"
REFUSALS = ["REPO_NAME_CONFLICT", "KB_NAME_CONFLICT", "REGISTRATION_INCOMPLETE"]


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=str(cwd), check=True, capture_output=True, env=_git_env(), timeout=120
    )


def _source(path: Path, kb_name: str) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    (path / "kb.yaml").write_text(f"name: '{kb_name}'\nkb_type: generic\n")
    _git(path, "add", "-A")
    _git(path, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "i")
    return path


@pytest.fixture
def world(tmp_path, monkeypatch):
    import pyrite.github_auth as github_auth
    from pyrite.github_auth import GitHubAuth, save_github_auth
    from tests._world import build_world

    w = build_world(
        tmp_path / "w", kbs=[KBConfig(name=EXISTING_KB, path=tmp_path / "k", kb_type="generic")]
    )
    sources: dict[str, Path] = {}
    real_run = subprocess.run

    def run(cmd, *a, **k):
        # The network edge: a clone of github.com clones the local source.
        if "clone" in cmd:
            url = next(c for c in cmd if c in sources)
            cmd = [str(sources[url]) if c == url else c for c in cmd]
            k = {**k, "env": _git_env()}  # the network env allows https only
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(git_service.subprocess, "run", run)
    monkeypatch.setattr(
        GitService,
        "fork_repo",
        staticmethod(
            lambda owner, repo, token, proxy=None: (
                True,
                {"clone_url": FORK_CLONE_URL, "full_name": NAMES["fork"]},
            )
        ),
    )
    monkeypatch.setattr(github_auth, "get_github_user_info", lambda token, proxy=None: None)
    with w.pointed():
        save_github_auth(GitHubAuth(access_token="OPERATOR-CLI-TOKEN"))
    w.sources = sources
    w.tmp = tmp_path
    try:
        yield w
    finally:
        w.close()


def _arrange(world, op: str, refusal: str) -> None:
    url = UPSTREAM_URL if op == "subscribe" else FORK_CLONE_URL
    if refusal == "REPO_NAME_CONFLICT":
        world.db.register_repo(NAMES[op], "/elsewhere", remote_url="https://example.com/x")
        kb_name = "fresh"
    elif refusal == "KB_NAME_CONFLICT":
        kb_name = EXISTING_KB
    else:  # REGISTRATION_INCOMPLETE: refused for its KB name, and the clone stays
        kb_name = "not a plain name"
    world.sources[url] = _source(world.tmp / f"src-{op}-{refusal}", kb_name)


@contextlib.contextmanager
def _clone_cannot_be_removed(refusal: str):
    if refusal != "REGISTRATION_INCOMPLETE":
        yield
        return
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(shutil, "rmtree", lambda *a, **k: None)
        yield


def _cli_code(output: str) -> str:
    match = re.search(r"ERROR \[([A-Z_]+)\]", output)
    assert match, output
    return match.group(1)


@pytest.mark.parametrize("op", ["subscribe", "fork"])
@pytest.mark.parametrize("refusal", REFUSALS)
@pytest.mark.parametrize("surface", ["pyrite", "pyrite-admin"])
def test_the_cli_answers_the_services_code(world, op, refusal, surface):
    from pyrite.admin_cli import app as admin_app

    _arrange(world, op, refusal)
    with _clone_cannot_be_removed(refusal):
        out = world.cli(
            "repo", op, UPSTREAM_URL, app=admin_app if surface == "pyrite-admin" else None
        )

    assert out.exit_code == 1, out.output
    assert _cli_code(out.output) == refusal
    if refusal == "REGISTRATION_INCOMPLETE":
        flat = " ".join(out.output.split())
        assert f"workspace folder {NAMES[op]}" in flat
        assert str(world.tmp) not in flat


@pytest.mark.parametrize(
    "refusal",
    [
        pytest.param(r, marks=pytest.mark.control(reason="REST already echoed this code"))
        for r in REFUSALS[:2]
    ]
    + ["REGISTRATION_INCOMPLETE"],
)
def test_rest_answers_the_services_code(world, refusal):
    _arrange(world, "subscribe", refusal)
    with _clone_cannot_be_removed(refusal):
        r = world.client.post("/api/repos/subscribe", json={"remote_url": UPSTREAM_URL})

    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert detail["code"] == refusal
    if refusal == "REGISTRATION_INCOMPLETE":
        assert detail["left_behind"] == [f"workspace folder {NAMES['subscribe']}"]
        assert str(world.tmp) not in r.text
