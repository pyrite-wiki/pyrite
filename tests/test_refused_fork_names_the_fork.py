"""A fork refused or failed after the host made it names the fork, and keeps it.

Property (maintainer decision 2026-11-28: report, never delete):

- A fork request that Pyrite refuses, or that fails, after GitHub has answered
  with the fork leaves the fork on GitHub (no host call is made to remove it)
  and the answer the caller sees says plainly that the fork exists and names
  it (``owner/repo``). The public error code is the one the refusal had
  before; nothing is registered locally.
- What can be checked before the host call is checked first: when the
  caller's GitHub login is known, the fork's name ``<login>/<repo>`` is, so a
  repository row or a workspace folder already holding that name refuses the
  request before any fork is asked for.

Medium tests: a real world (config, index, CLI) and the real ``RepoService``.
Only the process edges are replaced: the ``git clone`` subprocess clones a
local repository in place of github.com, GitHub's fork API is a recorder that
answers with the fork, and the caller's GitHub identity lookup answers as
configured per test. Every other call to GitHub fails the test, so a host
delete (or any other host call) cannot pass unseen.
"""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from pyrite.config import KBConfig
from pyrite.services import git_service
from pyrite.services.git_service import GitService, _git_env
from pyrite.services.repo_service import RepoService

UPSTREAM_URL = "https://github.com/someone/notes"
FORK_CLONE_URL = "https://github.com/me/notes.git"
FORK = "me/notes"
EXISTING_KB = "k"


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
    real_run = subprocess.run
    w.sources = {}
    w.fork_calls = []
    w.login = None  # the caller's GitHub login, as the identity lookup answers it

    def run(cmd, *a, **k):
        # The network edge: a clone of github.com clones the local source.
        if "clone" in cmd:
            url = next(c for c in cmd if c in w.sources)
            cmd = [str(w.sources[url]) if c == url else c for c in cmd]
            k = {**k, "env": _git_env()}  # the network env allows https only
        return real_run(cmd, *a, **k)

    def fork_repo(owner, repo, token, proxy=None):
        w.fork_calls.append((owner, repo))
        return True, {"clone_url": FORK_CLONE_URL, "full_name": FORK}

    def no_other_host_call(*_a, **_k):
        raise AssertionError("a GitHub call other than the stubbed fork and identity")

    def user_info(token, proxy=None):
        return {"login": w.login, "id": 4242} if w.login else None

    monkeypatch.setattr(git_service.subprocess, "run", run)
    monkeypatch.setattr(GitService, "fork_repo", staticmethod(fork_repo))
    monkeypatch.setattr(git_service, "github_client", no_other_host_call)
    monkeypatch.setattr(github_auth, "get_github_user_info", user_info)
    with w.pointed():
        save_github_auth(GitHubAuth(access_token="OPERATOR-CLI-TOKEN"))
    w.tmp = tmp_path
    try:
        yield w
    finally:
        w.close()


def _service(world) -> RepoService:
    return RepoService(world.config, world.db, github_token="caller-token")


def _says_the_fork_exists(text: str) -> None:
    flat = " ".join(text.split())
    assert f"fork {FORK}" in flat, flat
    assert "exists" in flat, flat


def _nothing_registered(world) -> None:
    row = world.db.get_repo(name=FORK)
    assert row is None or row["remote_url"] == "https://example.com/x"  # only the arranged one
    assert [kb.name for kb in world.config.knowledge_bases] == [EXISTING_KB]


def _arrange(world, refusal: str) -> None:
    """Make the step after the fork refuse with `refusal` (login unknown, so
    nothing about the fork's name is knowable before the host call)."""
    kb_name = "fresh"
    if refusal == "REPO_NAME_CONFLICT":
        world.db.register_repo(FORK, "/elsewhere", remote_url="https://example.com/x")
    elif refusal == "KB_NAME_CONFLICT":
        kb_name = EXISTING_KB
    elif refusal == "INVALID_KB_NAME":
        kb_name = "not a plain name"
    elif refusal == "PATH_EXISTS":
        (Path(world.config.settings.workspace_path) / FORK).mkdir(parents=True)
    if refusal == "CLONE_FAILED":
        world.sources[FORK_CLONE_URL] = world.tmp / "no-such-repository"
    else:
        world.sources[FORK_CLONE_URL] = _source(world.tmp / f"src-{refusal}", kb_name)


REFUSALS_AFTER_THE_FORK = [
    "REPO_NAME_CONFLICT",
    "KB_NAME_CONFLICT",
    "INVALID_KB_NAME",
    "PATH_EXISTS",
    "CLONE_FAILED",
]


@pytest.mark.parametrize("refusal", REFUSALS_AFTER_THE_FORK)
def test_a_refusal_after_the_fork_names_the_fork_and_keeps_its_code(world, refusal):
    _arrange(world, refusal)

    result = _service(world).fork_and_subscribe(UPSTREAM_URL)

    assert world.fork_calls == [("someone", "notes")]
    assert result["success"] is False
    if refusal == "CLONE_FAILED":
        assert result["error_code"] not in (None, "REGISTRATION_INCOMPLETE"), result
    else:
        assert result["error_code"] == refusal, result
    _says_the_fork_exists(result["error"])
    _nothing_registered(world)


@pytest.mark.parametrize("refusal", ["KB_NAME_CONFLICT", "CLONE_FAILED"])
@pytest.mark.parametrize("surface", ["pyrite", "pyrite-admin"])
def test_the_cli_shows_the_fork_on_a_refusal(world, refusal, surface):
    from pyrite.admin_cli import app as admin_app

    _arrange(world, refusal)
    out = world.cli(
        "repo", "fork", UPSTREAM_URL, app=admin_app if surface == "pyrite-admin" else None
    )

    assert out.exit_code == 1, out.output
    _says_the_fork_exists(out.output)
    if refusal != "CLONE_FAILED":  # git's own text names the stub's local source
        assert str(world.tmp) not in " ".join(out.output.split())


def test_rest_shows_the_fork_on_a_refusal(world):
    from pyrite.server.endpoints import repos
    from pyrite.server.schemas import ForkRequest

    _arrange(world, "KB_NAME_CONFLICT")
    with pytest.raises(HTTPException) as exc:
        # The handler under its rate-limit wrapper: the wrapper needs a real Request.
        repos.fork_repo.__wrapped__(
            ForkRequest(remote_url=UPSTREAM_URL), MagicMock(), svc=_service(world)
        )

    detail = exc.value.detail
    assert detail["code"] == "KB_NAME_CONFLICT"
    _says_the_fork_exists(detail["message"])


def _never_asks_to_remove_the_fork(answer: dict, left_behind_key: str = "left_behind") -> None:
    """The fork is reported, never listed among things the caller should
    remove: `left_behind` holds local undo steps only, and no sentence that
    asks for removal names the fork."""
    assert not any("fork" in label for label in answer.get(left_behind_key) or []), answer
    text = " ".join(str(answer.get("error") or answer.get("message") or "").split())
    for sentence in text.split(". "):
        if "Remove" in sentence or "still present" in sentence:
            assert f"fork {FORK}" not in sentence, text


def test_an_incomplete_local_undo_after_the_fork_lists_only_local_remains(world, monkeypatch):
    import shutil

    _arrange(world, "INVALID_KB_NAME")
    monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: None)  # the clone will not go

    result = _service(world).fork_and_subscribe(UPSTREAM_URL)

    assert result["error_code"] == "REGISTRATION_INCOMPLETE"
    assert result["retryable"] is False  # a local remain does block a retry
    assert result["left_behind"] == [f"workspace folder {FORK}"]
    _says_the_fork_exists(result["error"])
    _never_asks_to_remove_the_fork(result)
    assert str(world.tmp) not in result["error"]


def _fault_after_the_clone(monkeypatch, exc: BaseException) -> None:
    def broken(*_a, **_k):
        raise exc

    monkeypatch.setattr(RepoService, "discover_kbs", broken)


def test_a_failure_after_the_fork_that_undoes_locally_is_a_plain_refusal(world, monkeypatch):
    """Everything local is undone, so nothing blocks a retry: no
    REGISTRATION_INCOMPLETE, no `left_behind`, not marked unretryable; a
    refusal with no code of its own, which the surfaces answer FORK_FAILED."""
    _arrange(world, "fresh")
    _fault_after_the_clone(monkeypatch, RuntimeError("a fault after the clone"))

    result = _service(world).fork_and_subscribe(UPSTREAM_URL)

    assert result["success"] is False
    assert result.get("error_code") is None, result  # the surfaces answer FORK_FAILED
    assert "left_behind" not in result and result.get("retryable") is not False
    _says_the_fork_exists(result["error"])
    _never_asks_to_remove_the_fork(result)
    assert "a fault after the clone" not in result["error"], "the cause is logged, not shown"
    _nothing_registered(world)
    assert not (Path(world.config.settings.workspace_path) / FORK).exists()


@pytest.mark.parametrize("surface", ["pyrite", "pyrite-admin", "rest"])
def test_a_failure_after_the_fork_answers_fork_failed_on_every_surface(world, monkeypatch, surface):
    from pyrite.admin_cli import app as admin_app

    _arrange(world, "fresh")
    _fault_after_the_clone(monkeypatch, RuntimeError("a fault after the clone"))

    if surface == "rest":
        detail = _rest_detail(world)
        assert detail["code"] == "FORK_FAILED"
        assert "left_behind" not in detail
        _says_the_fork_exists(detail["message"])
        return
    out = world.cli("repo", "fork", UPSTREAM_URL, app=admin_app if surface != "pyrite" else None)
    assert out.exit_code == 1, out.output
    assert "[FORK_FAILED]" in out.output
    _says_the_fork_exists(out.output)


@pytest.mark.parametrize("where", ["before the unit", "inside the unit"])
def test_a_pyrite_refusal_raised_after_the_fork_keeps_its_code_and_names_the_fork(
    world, monkeypatch, caplog, where
):
    """A config save refused because another writer changed the config during
    the call: before the undo unit (the check after the host call) or inside
    it (the final save). The same error is raised, so every surface answers
    its own code and status as before. Its public text (what REST and MCP
    show) names the fork; the CLI is shown the operator's own text, and the
    operator's log (the CLI's stderr at its default level) names the fork."""
    import pyrite.services.repo_service as repo_service_module
    from pyrite.exceptions import ConfigSaveRefusedError, public_text
    from pyrite.server.errors import error_response

    _arrange(world, "fresh")
    calls = {"n": 0}
    real = repo_service_module.check_config_save

    def second_check_refuses(config, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:  # the one after the host call
            raise ConfigSaveRefusedError("the config changed under the call")
        return real(config, *a, **k)

    def save_refuses(*_a, **_k):
        raise ConfigSaveRefusedError("the config changed under the call")

    if where == "before the unit":
        monkeypatch.setattr(repo_service_module, "check_config_save", second_check_refuses)
    else:
        monkeypatch.setattr(repo_service_module, "save_config", save_refuses)

    with caplog.at_level("WARNING", logger="pyrite.services.repo_service"):
        with pytest.raises(ConfigSaveRefusedError) as raised:
            _service(world).fork_and_subscribe(UPSTREAM_URL)

    assert world.fork_calls == [("someone", "notes")]
    _says_the_fork_exists(public_text(raised.value, local=False))
    _says_the_fork_exists(caplog.text)
    status, body = error_response(raised.value)
    assert body["detail"]["code"] == "CONFIG_SAVE_REFUSED"
    assert status == error_response(ConfigSaveRefusedError("x"))[0], "the status is its own"
    _says_the_fork_exists(body["detail"]["message"])
    _nothing_registered(world)


def test_a_fork_answered_without_a_clone_url_names_the_fork(world, monkeypatch):
    def fork_repo(owner, repo, token, proxy=None):
        world.fork_calls.append((owner, repo))
        return True, {"clone_url": "", "full_name": FORK}

    monkeypatch.setattr(GitService, "fork_repo", staticmethod(fork_repo))

    result = _service(world).fork_and_subscribe(UPSTREAM_URL)

    assert result["success"] is False
    _says_the_fork_exists(result["error"])
    _never_asks_to_remove_the_fork(result)


def test_an_interrupt_after_the_fork_logs_the_fork_and_propagates(world, monkeypatch, caplog):
    _arrange(world, "fresh")
    _fault_after_the_clone(monkeypatch, KeyboardInterrupt())

    with caplog.at_level("WARNING", logger="pyrite.services.repo_service"):
        with pytest.raises(KeyboardInterrupt):
            _service(world).fork_and_subscribe(UPSTREAM_URL)

    _says_the_fork_exists(caplog.text)
    assert not (Path(world.config.settings.workspace_path) / FORK).exists()


def _rest_detail(world) -> dict:
    from pyrite.server.endpoints import repos
    from pyrite.server.schemas import ForkRequest

    with pytest.raises(HTTPException) as exc:
        # The handler under its rate-limit wrapper: the wrapper needs a real Request.
        repos.fork_repo.__wrapped__(
            ForkRequest(remote_url=UPSTREAM_URL), MagicMock(), svc=_service(world)
        )
    return exc.value.detail


def test_rest_lists_only_local_remains_in_left_behind(world, monkeypatch):
    import shutil

    _arrange(world, "INVALID_KB_NAME")
    monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: None)

    detail = _rest_detail(world)

    assert detail["code"] == "REGISTRATION_INCOMPLETE"
    assert detail["left_behind"] == [f"workspace folder {FORK}"]
    _says_the_fork_exists(detail["message"])
    _never_asks_to_remove_the_fork(detail)


def test_rest_answers_a_refusal_knowable_before_the_host_call_without_a_fork(world):
    world.login = "me"
    world.db.register_repo(FORK, "/elsewhere", remote_url="https://example.com/x")

    detail = _rest_detail(world)

    assert world.fork_calls == []
    assert detail["code"] == "REPO_NAME_CONFLICT"
    assert "no fork was made" in detail["message"]


@pytest.mark.parametrize("taken", ["repository row", "workspace folder"])
def test_a_name_refusal_knowable_before_the_host_call_makes_no_fork(world, taken):
    world.login = "me"
    if taken == "repository row":
        world.db.register_repo(FORK, "/elsewhere", remote_url="https://example.com/x")
        expected = "REPO_NAME_CONFLICT"
    else:
        (Path(world.config.settings.workspace_path) / FORK).mkdir(parents=True)
        expected = "PATH_EXISTS"

    result = _service(world).fork_and_subscribe(UPSTREAM_URL)

    assert world.fork_calls == []
    assert result["success"] is False
    assert result["error_code"] == expected
    assert "fork" in result["error"].lower() and "exists" not in result["error"]


@pytest.mark.control(reason="a fork that registers was never affected; pins no false report")
def test_a_fork_that_registers_reports_no_leftover(world):
    world.login = "me"
    world.sources[FORK_CLONE_URL] = _source(world.tmp / "src-ok", "fresh")

    result = _service(world).fork_and_subscribe(UPSTREAM_URL)

    assert result["success"] is True, result
    assert result["repo"] == FORK
    assert world.fork_calls == [("someone", "notes")]
