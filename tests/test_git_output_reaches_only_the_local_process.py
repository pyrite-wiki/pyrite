"""Git's words reach the local process only (ADR-0052 N3, program output).

A subprocess's stdout and stderr can only be logged or parsed by Pyrite. A
network caller (a REST request, an MCP call over HTTP: ``is_local_process()``
is False) sees Pyrite's classification of the outcome, a code and Pyrite's own
sentence, never git's words. The local process (the CLI, stdio MCP) keeps
them: the operator needs "the tip of your branch is behind".

Every case stubs the one git subcommand under test with output that carries a
canary, and lets every other git command run for real, so the operation
reaches that subcommand.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from tests._world import build_world
from tests.test_worktree_submit_commit_failure import (
    worktree_world,  # noqa: F401 - a fixture, requested by name
)

from pyrite.config import KBConfig
from pyrite.services import git_service as git_service_module
from pyrite.services.acting import local_process
from pyrite.services.export_service import ExportService
from pyrite.services.git_service import GitService, _see_log

STDERR_CANARY = "CANARY-GIT-STDERR-91c4"
STDOUT_CANARY = "CANARY-GIT-STDOUT-91c4"
REMOTE = "https://github.com/pyrite-test/canary-remote.git"

_REAL_RUN = subprocess.run


def _git(args: list[str], cwd: Path) -> None:
    _REAL_RUN(["git", *args], cwd=str(cwd), capture_output=True, check=True, timeout=60)


@pytest.fixture
def git_kb(tmp_path):
    """A world (production wiring: config on disk, the app as `pyrite serve`
    builds it) whose KB is a git repository with a github.com remote."""
    kb_path = tmp_path / "canary-kb"
    kb_path.mkdir()
    _git(["init", "-b", "main"], kb_path)
    _git(["config", "user.email", "t@example.invalid"], kb_path)
    _git(["config", "user.name", "T"], kb_path)
    (kb_path / "README.md").write_text("# KB\n")
    _git(["add", "README.md"], kb_path)
    _git(["commit", "-m", "init"], kb_path)
    _git(["remote", "add", "origin", REMOTE], kb_path)
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="canary-kb", path=kb_path)])
    try:
        yield {"kb_path": kb_path, "world": world, "config": world.config, "db": world.db}
    finally:
        world.close()


def _stub(monkeypatch, subcommand: str, returncode: int, stderr: str, stdout: str = ""):
    """git ``subcommand`` answers with the canary output; every other git
    command runs for real. Returns the list of argv the stub answered."""
    answered: list[list[str]] = []

    def run(argv, *args, **kwargs):
        argv = list(argv)
        if argv[:1] == ["git"] and subcommand in argv:
            answered.append(argv)
            text = kwargs.get("text") or kwargs.get("universal_newlines")
            out = stdout if text else stdout.encode()
            err = stderr if text else stderr.encode()
            return subprocess.CompletedProcess(argv, returncode, out, err)
        return _REAL_RUN(argv, *args, **kwargs)

    monkeypatch.setattr(git_service_module.subprocess, "run", run)
    return answered


def _carries_canary(value) -> bool:
    text = json.dumps(value, default=str)
    return STDERR_CANARY in text or STDOUT_CANARY in text


def _mcp_push(world, **args):
    return world.mcp().tools["kb_push"]["handler"]({"kb": "canary-kb", **args})


_PUSH_OK_STDERR = (
    f"To {REMOTE}\n   abc1234..def5678  main -> main\n"
    f"remote: {STDERR_CANARY}\nbranch 'main' set up to track 'origin/main'.\n"
)
_PUSH_REJECTED_STDERR = (
    f"To {REMOTE}\n ! [rejected]        main -> main (non-fast-forward)\n"
    "error: failed to push some refs\n"
    "hint: Updates were rejected because the tip of your current branch is behind\n"
    f"remote: {STDERR_CANARY}\n"
)


class TestANetworkPushAnswersPyritesWords:
    def test_rest_push_that_succeeds(self, git_kb, monkeypatch):
        answered = _stub(monkeypatch, "push", 0, _PUSH_OK_STDERR, STDOUT_CANARY)
        resp = git_kb["world"].client.post("/api/kbs/canary-kb/push")
        assert answered, "the push was not reached"
        body = resp.json()
        assert resp.status_code == 200, body
        assert body["success"] is True
        assert not _carries_canary(body), body
        assert body["code"] == "PUSHED"
        assert body["message"]

    def test_mcp_push_that_succeeds(self, git_kb, monkeypatch):
        answered = _stub(monkeypatch, "push", 0, _PUSH_OK_STDERR, STDOUT_CANARY)
        result = _mcp_push(git_kb["world"])
        assert answered, "the push was not reached"
        assert result["success"] is True
        assert not _carries_canary(result), result
        assert result["code"] == "PUSHED"

    def test_rest_push_rejected_as_non_fast_forward(self, git_kb, monkeypatch):
        answered = _stub(monkeypatch, "push", 1, _PUSH_REJECTED_STDERR)
        resp = git_kb["world"].client.post("/api/kbs/canary-kb/push")
        assert answered, "the push was not reached"
        body = resp.json()
        assert body["success"] is False
        assert body["code"] == "PUSH_REJECTED_NON_FAST_FORWARD"
        assert "behind" in body["message"]  # Pyrite's sentence says what happened
        assert not _carries_canary(body), body

    def test_mcp_push_that_fails_unclassified(self, git_kb, monkeypatch):
        answered = _stub(monkeypatch, "push", 128, f"fatal: {STDERR_CANARY}\n")
        result = _mcp_push(git_kb["world"])
        assert answered, "the push was not reached"
        assert result["success"] is False
        assert result["code"] == "PUSH_FAILED"
        assert not _carries_canary(result), result

    def test_rest_publish_push_error(self, git_kb, monkeypatch):
        (git_kb["kb_path"] / "new.md").write_text("---\ntitle: New\n---\n\nbody\n")
        answered = _stub(monkeypatch, "push", 1, _PUSH_REJECTED_STDERR)
        resp = git_kb["world"].client.post("/api/kbs/canary-kb/publish")
        body = resp.json()
        assert answered, body
        assert body["success"] is True  # the commit landed; the push is reported
        assert body["push_error"]
        assert not _carries_canary(body), body


class TestANetworkPullMergeAndCloneAnswerPyritesWords:
    def test_pull_that_succeeds(self, git_kb, monkeypatch):
        _stub(monkeypatch, "pull", 0, STDERR_CANARY, f"Updating 1..2\n{STDOUT_CANARY}\n")
        outcome = GitService.pull(git_kb["kb_path"])
        assert outcome.ok
        assert outcome.code == "PULLED"
        assert not _carries_canary(outcome.shown())
        assert outcome.local_text() is None

    def test_pull_that_fails_on_local_changes(self, git_kb, monkeypatch):
        stderr = (
            "error: Your local changes to the following files would be overwritten by merge:\n"
            f"\t{STDERR_CANARY}.md\nPlease commit your changes or stash them before you merge.\n"
        )
        _stub(monkeypatch, "pull", 1, stderr)
        outcome = GitService.pull(git_kb["kb_path"])
        assert not outcome.ok
        assert outcome.code == "LOCAL_CHANGES_WOULD_BE_OVERWRITTEN"
        assert not _carries_canary(outcome.shown())

    def test_merge_conflict(self, git_kb, monkeypatch):
        kb = git_kb["kb_path"]
        _git(["branch", "feature"], kb)
        _stub(
            monkeypatch, "merge", 1, "", f"CONFLICT (content): Merge conflict in {STDOUT_CANARY}\n"
        )
        outcome = GitService.merge_branch(kb, "feature", into="main")
        assert not outcome.ok
        assert outcome.code == "MERGE_CONFLICT"
        assert not _carries_canary(outcome.shown())

    def test_merge_checkout_failure(self, git_kb, monkeypatch):
        _stub(monkeypatch, "checkout", 1, f"error: {STDERR_CANARY}\n")
        outcome = GitService.merge_branch(git_kb["kb_path"], "feature", into="main")
        assert not outcome.ok
        assert outcome.code == "CHECKOUT_FAILED"
        assert not _carries_canary(outcome.shown())

    def test_worktree_add_failure(self, git_kb, monkeypatch, tmp_path):
        _stub(monkeypatch, "worktree", 128, f"fatal: {STDERR_CANARY}\n")
        outcome = GitService.worktree_add(git_kb["kb_path"], tmp_path / "wt", "user/x")
        assert not outcome.ok
        assert outcome.code == "WORKTREE_FAILED"
        assert not _carries_canary(outcome.shown())


class TestTheLocalProcessKeepsGitsWords:
    def test_service_push_keeps_gits_words_locally(self, git_kb, monkeypatch):
        _stub(monkeypatch, "push", 1, _PUSH_REJECTED_STDERR)
        with local_process(True):
            result = ExportService(git_kb["config"], git_kb["db"]).push_kb("canary-kb")
        assert result["success"] is False
        assert result["code"] == "PUSH_REJECTED_NON_FAST_FORWARD"
        assert "tip of your current branch is behind" in result["message"]
        assert STDERR_CANARY in result["message"]

    def test_pull_keeps_gits_words_locally(self, git_kb, monkeypatch):
        _stub(monkeypatch, "pull", 0, "", f"Fast-forward\n{STDOUT_CANARY}\n")
        with local_process(True):
            outcome = GitService.pull(git_kb["kb_path"])
            assert STDOUT_CANARY in outcome.shown()
            assert STDOUT_CANARY in (outcome.local_text() or "")


@pytest.mark.control(reason="the CLI already prints git's words; pinned so the change keeps them")
def test_cli_kb_push_prints_gits_words(git_kb, monkeypatch):
    monkeypatch.setenv("PYRITE_FORMAT", "rich")
    _stub(monkeypatch, "push", 0, _PUSH_OK_STDERR)
    result = git_kb["world"].cli("kb", "push", "-k", "canary-kb")
    assert result.exit_code == 0, result.output
    assert STDERR_CANARY in result.output


# -- REST: repo sync (pull) and the merge-queue merge ------------------------


@pytest.fixture
def sync_world(tmp_path):
    """A world with auth on, an admin client, and a registered repository
    whose checkout has a github.com remote (an allowed host by default)."""
    from fastapi.testclient import TestClient

    from pyrite.config import AuthConfig
    from pyrite.services.auth_service import AuthService
    from tests.auth_seed import seed_user

    checkout = tmp_path / "workspace" / "o" / "r"
    kb_path = checkout / "kb"
    kb_path.mkdir(parents=True)
    _git(["init", "-b", "main"], checkout)
    _git(["config", "user.email", "t@example.invalid"], checkout)
    _git(["config", "user.name", "T"], checkout)
    (kb_path / "kb.yaml").write_text("name: synced-kb\ntypes: {}\n")
    _git(["add", "kb/kb.yaml"], checkout)
    _git(["commit", "-m", "init"], checkout)
    _git(["remote", "add", "origin", REMOTE], checkout)
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name="synced-kb", path=kb_path, kb_type="generic")],
        settings={"auth": AuthConfig(enabled=True)},
    )
    repo = world.db.register_repo("o/r", str(checkout))
    world.db.link_kb_to_repo("synced-kb", repo["id"], "kb")
    auth = AuthService(world.db, world.config.settings.auth)
    seed_user(world.db, "root", "password123", role="admin")
    client = TestClient(world.app)
    client.cookies.set("pyrite_session", auth.login("root", "password123")[1])
    try:
        yield {"client": client, "checkout": checkout}
    finally:
        client.close()
        world.close()


def _stub_pull_that_lands_a_commit(monkeypatch, checkout: Path, stdout: str, stderr: str):
    """git pull answers with canary output after a real commit lands, so the
    sync takes its "changed" path (HEAD moved)."""

    def run(argv, *args, **kwargs):
        argv = list(argv)
        if argv[:1] == ["git"] and "pull" in argv:
            (checkout / "kb" / "pulled.md").write_text("---\ntitle: Pulled\n---\n\nbody\n")
            _git(["add", "kb/pulled.md"], checkout)
            _git(["commit", "-m", "upstream"], checkout)
            return subprocess.CompletedProcess(argv, 0, stdout, stderr)
        return _REAL_RUN(argv, *args, **kwargs)

    monkeypatch.setattr(git_service_module.subprocess, "run", run)


class TestRestSyncAndMergeAnswerPyritesWords:
    def test_sync_that_pulls_changes(self, sync_world, monkeypatch):
        _stub_pull_that_lands_a_commit(
            monkeypatch,
            sync_world["checkout"],
            f"Updating 1..2\nFast-forward\n {STDOUT_CANARY}\n",
            STDERR_CANARY,
        )
        resp = sync_world["client"].post("/api/repos/o/r/sync")
        body = resp.json()
        assert resp.status_code == 200, body
        entry = body["repos"]["o/r"]
        assert entry["success"] is True and entry["changes"] == 1, entry
        assert entry["message"] == "Pulled new commits from the remote: 1 changed entry file"
        assert not _carries_canary(body), body

    def test_sync_whose_pull_fails(self, sync_world, monkeypatch):
        answered = _stub(monkeypatch, "pull", 1, f"fatal: {STDERR_CANARY}\n", STDOUT_CANARY)
        resp = sync_world["client"].post("/api/repos/o/r/sync")
        body = resp.json()
        assert answered, body
        assert resp.status_code == 200, body
        entry = body["repos"]["o/r"]
        assert entry["success"] is False
        assert entry["error_code"] == "PULL_FAILED"
        assert not _carries_canary(body), body


@pytest.fixture
def submitted_worktree(worktree_world):  # noqa: F811 - the imported fixture
    """A user's worktree with a committed, submitted change, and the world's
    client signed in as the operator."""
    from tests.auth_seed import SESSION_COOKIE, sign_in

    world, _repo, _service, wt = worktree_world
    note = Path(wt.worktree_path) / "kb" / "alice-note.md"
    note.write_text("---\nid: alice-note\ntitle: Alice\ntype: note\n---\nedit\n")
    submitted = world.client.post("/api/worktree/submit", json={"kb": "test-kb"})
    assert submitted.status_code == 200, submitted.text
    world.client.cookies.set(SESSION_COOKIE, sign_in(world.app, "operator"))
    return world


class TestRestMergeQueueMerge:
    def test_merge_conflict(self, submitted_worktree, monkeypatch):
        answered = _stub(
            monkeypatch, "merge", 1, "", f"CONFLICT (content): Merge conflict in {STDOUT_CANARY}\n"
        )
        resp = submitted_worktree.client.post(
            "/api/admin/merge-queue/alice/merge", json={"kb": "test-kb"}
        )
        body = resp.json()
        assert answered, body
        assert resp.status_code == 200, body
        assert body["merged"] is False
        assert "conflict" in body["message"].lower()
        assert not _carries_canary(body), body

    @pytest.mark.control(
        reason="pins the route's answer to a failed checkout; production unchanged"
    )
    def test_merge_whose_checkout_fails(self, submitted_worktree, monkeypatch):
        answered = _stub(monkeypatch, "checkout", 1, f"error: {STDERR_CANARY}\n")
        resp = submitted_worktree.client.post(
            "/api/admin/merge-queue/alice/merge", json={"kb": "test-kb"}
        )
        body = resp.json()
        assert answered, body
        assert resp.status_code == 200, body
        assert body["merged"] is False
        # The route answers only `merged` and `message`; the message is the
        # CHECKOUT_FAILED outcome's own (`merge_branch`), not a merge failure's
        # or a conflict's, and not git's words.
        assert body["message"] == _see_log("Could not check out main."), body
        assert not _carries_canary(body), body
