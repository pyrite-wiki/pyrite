"""Per-KB write authorization on POST /api/worktree/submit and /reset.

A caller's global role is never enough to submit or reset a worktree for a
KB they may only read, and a caller with global role ``read`` who holds an
explicit per-KB ``write`` grant must be able to submit and reset their
worktree on that KB. Missing and unreadable KBs answer 404 ``KB_NOT_FOUND``
(never an existence oracle).
"""

from pathlib import Path

import pytest

from pyrite.config import AuthConfig, KBConfig
from pyrite.services.auth_service import AuthService
from pyrite.services.worktree_service import WorktreeService
from tests._world import build_world
from tests.auth_seed import SESSION_COOKIE, seed_user, sign_in
from tests.test_worktree_service import _init_git_repo


@pytest.fixture
def worktree_auth_world(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))
    repo = tmp_path / "repo"
    kb = repo / "kb"
    kb.mkdir(parents=True)
    (kb / "kb.yaml").write_text("name: test-kb\ntypes: {}\n", encoding="utf-8")
    _init_git_repo(repo)

    priv_repo = tmp_path / "priv-repo"
    priv_kb = priv_repo / "kb"
    priv_kb.mkdir(parents=True)
    (priv_kb / "kb.yaml").write_text("name: private-kb\ntypes: {}\n", encoding="utf-8")
    _init_git_repo(priv_repo)

    world = build_world(
        tmp_path / "world",
        kbs=[
            KBConfig(name="test-kb", path=kb, kb_type="generic", landing="review"),
            KBConfig(
                name="private-kb",
                path=priv_kb,
                kb_type="generic",
                landing="review",
                default_role="none",
            ),
        ],
        settings={"auth": AuthConfig(enabled=True, allow_registration=True)},
    )
    try:
        operator = seed_user(world.db, "operator", role="admin")
        yield world, operator
    finally:
        world.close()


def test_submit_refuses_global_write_user_with_read_only_kb_grant(worktree_auth_world):
    world, operator = worktree_auth_world
    alice = seed_user(world.db, "alice", role="write")
    service = WorktreeService(world.config, world.db)
    wt = service.ensure_worktree("test-kb", alice["id"], "alice")
    (Path(wt.worktree_path) / "kb" / "edit.md").write_text(
        "---\nid: edit\ntitle: Edit\ntype: note\n---\nbody\n", encoding="utf-8"
    )

    # Admin downgrades Alice on test-kb to read-only.
    AuthService(world.db, world.config.settings.auth).grant_kb_permission(
        alice["id"], "test-kb", "read", granted_by=operator["id"]
    )
    world.client.cookies.set(SESSION_COOKIE, sign_in(world.app, "alice"))

    resp = world.client.post("/api/worktree/submit", json={"kb": "test-kb"})
    assert resp.status_code == 403, resp.text
    assert service.get_worktree("test-kb", alice["id"]).status == "active"


def test_reset_refuses_global_write_user_with_read_only_kb_grant(worktree_auth_world):
    world, operator = worktree_auth_world
    alice = seed_user(world.db, "alice", role="write")
    service = WorktreeService(world.config, world.db)
    wt = service.ensure_worktree("test-kb", alice["id"], "alice")
    edited = Path(wt.worktree_path) / "kb" / "edit.md"
    edited.write_text("---\nid: edit\ntitle: Edit\ntype: note\n---\nbody\n", encoding="utf-8")

    AuthService(world.db, world.config.settings.auth).grant_kb_permission(
        alice["id"], "test-kb", "read", granted_by=operator["id"]
    )
    world.client.cookies.set(SESSION_COOKIE, sign_in(world.app, "alice"))

    resp = world.client.post("/api/worktree/reset", json={"kb": "test-kb"})
    assert resp.status_code == 403, resp.text
    assert edited.exists()


def test_submit_and_reset_allow_global_read_user_with_kb_write_grant(worktree_auth_world):
    world, operator = worktree_auth_world
    auth = AuthService(world.db, world.config.settings.auth)
    bob = auth.register("bob", "password123")
    auth.grant_kb_permission(bob["id"], "test-kb", "write", granted_by=operator["id"])
    service = WorktreeService(world.config, world.db)
    wt = service.ensure_worktree("test-kb", bob["id"], "bob")
    edited = Path(wt.worktree_path) / "kb" / "bob-note.md"
    edited.write_text("---\nid: bob-note\ntitle: Bob\ntype: note\n---\nbody\n", encoding="utf-8")

    world.client.cookies.set(SESSION_COOKIE, sign_in(world.app, "bob"))

    submit = world.client.post("/api/worktree/submit", json={"kb": "test-kb"})
    assert submit.status_code == 200, submit.text
    assert submit.json()["submitted"] is True

    reset = world.client.post("/api/worktree/reset", json={"kb": "test-kb"})
    assert reset.status_code == 200, reset.text
    assert reset.json()["reset"] is True
    assert not edited.exists()


@pytest.mark.parametrize("path", ["/api/worktree/submit", "/api/worktree/reset"])
def test_private_and_missing_kb_answer_404_for_read_tier_user(worktree_auth_world, path):
    world, _operator = worktree_auth_world
    AuthService(world.db, world.config.settings.auth).register("carol", "password123")
    world.client.cookies.set(SESSION_COOKIE, sign_in(world.app, "carol"))

    priv = world.client.post(path, json={"kb": "private-kb"})
    missing = world.client.post(path, json={"kb": "no-such-kb"})
    assert priv.status_code == 404, priv.text
    assert missing.status_code == 404, missing.text
    assert priv.json()["detail"]["code"] == "KB_NOT_FOUND"
    assert missing.json()["detail"]["code"] == "KB_NOT_FOUND"
