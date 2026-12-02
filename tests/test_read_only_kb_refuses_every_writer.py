"""No write reaches a file in a KB marked ``read_only``, whatever writes it.

`KBService` refuses every entry write to a read-only KB, and the MCP
dispatcher refuses a tool above the read tier that names one. These are the
writers that reach a KB's files another way, each driven through the command
or route an operator uses:

- ``pyrite ids pin`` (adds an ``id:`` line to each file without one);
- ``pyrite sw migrate-standards --apply`` (retypes and moves files);
- ``pyrite readme --write`` (writes the KB's ``README.md``);
- the admin merge of a user's change set (``git merge`` into the KB's repo);
- a user's change set: its submission (a commit on the user's branch) and its
  making (a branch, a git worktree and a row), which every review-landing
  write reaches. Discarding one (reject, reset, delete) stays possible;
- an admin-tier MCP tool, core or plugin, that names the KB.

Each leaves every byte of the KB as it was. The dispatcher's own check
fails closed: a KB it cannot look up is refused, never let through.
"""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path

import pytest
import yaml

from pyrite.config import AuthConfig, KBConfig
from tests._world import build_world

RO = "frozen"


def _tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.parts
    }


def _world(tmp_path, *, kb_type="generic", kb_yaml=None, files=()):
    root = tmp_path / RO
    root.mkdir()
    if kb_yaml is not None:
        (root / "kb.yaml").write_text(kb_yaml)
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name=RO, path=root, kb_type=kb_type, read_only=True)],
        rest=False,
    )
    for rel, text in files:
        world.add_entry(RO, text, filename=rel)
    return world, root


def test_ids_pin_is_refused(tmp_path):
    world, root = _world(tmp_path, files=[("notes/a.md", "---\ntitle: A\ntype: note\n---\nbody\n")])
    before = _tree(root)
    try:
        result = world.cli("ids", "pin", "-k", RO)
    finally:
        world.close()
    assert result.exit_code == 1, result.output
    assert "READ_ONLY" in result.output, result.output
    assert _tree(root) == before


@pytest.mark.control(reason="a dry run never wrote, read-only or not")
def test_ids_pin_dry_run_still_plans(tmp_path):
    world, root = _world(tmp_path, files=[("notes/a.md", "---\ntitle: A\ntype: note\n---\nbody\n")])
    try:
        result = world.cli("ids", "pin", "-k", RO, "--dry-run")
    finally:
        world.close()
    assert result.exit_code in (0, 3), result.output


def test_sw_migrate_standards_leaves_a_read_only_kb_alone(tmp_path):
    from pyrite_software_kb.preset import SOFTWARE_KB_PRESET

    world, root = _world(
        tmp_path,
        kb_type="software",
        kb_yaml=yaml.safe_dump(copy.deepcopy(SOFTWARE_KB_PRESET)),
        files=[
            (
                "standards/s.md",
                "---\nid: s\ntype: standard\ntitle: S\nenforced: true\n---\nRule.\n",
            )
        ],
    )
    before = _tree(root)
    try:
        result = world.cli("sw", "migrate-standards", "--apply", "-k", RO)
    finally:
        world.close()
    assert "read-only" in result.output, result.output
    assert "Migrated" not in result.output, result.output
    assert _tree(root) == before


def test_readme_write_is_refused(tmp_path):
    world, root = _world(tmp_path)
    before = _tree(root)
    try:
        result = world.cli("readme", "-k", RO, "--write")
    finally:
        world.close()
    assert result.exit_code == 1, result.output
    assert "READ_ONLY" in result.output, result.output
    assert _tree(root) == before


# -- the admin merge of a change set -----------------------------------------


@pytest.fixture
def merge_world(tmp_path, monkeypatch):
    from pyrite.services.worktree_service import WorktreeService
    from tests.auth_seed import seed_and_sign_in, seed_user
    from tests.test_worktree_service import _init_git_repo

    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))
    repo = tmp_path / "repo"
    kb = repo / "kb"
    kb.mkdir(parents=True)
    (kb / "kb.yaml").write_text("name: test-kb\ntypes: {}\n", encoding="utf-8")
    _init_git_repo(repo)
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name="test-kb", path=kb, kb_type="generic")],
        settings={"auth": AuthConfig(enabled=True)},
    )
    try:
        seed_user(world.db, "operator", role="admin")
        user = seed_and_sign_in(world.client, "alice", role="write")
        wt = WorktreeService(world.config, world.db).ensure_worktree("test-kb", user["id"], "alice")
        yield world, repo, wt
    finally:
        world.close()


def test_the_admin_merge_into_a_read_only_kb_is_refused(merge_world):
    from tests.auth_seed import SESSION_COOKIE, sign_in

    world, repo, wt = merge_world
    edited = Path(wt.worktree_path) / "kb" / "alice-note.md"
    edited.write_text("---\nid: alice-note\ntitle: A\ntype: note\n---\nEdit\n", encoding="utf-8")
    assert world.client.post("/api/worktree/submit", json={"kb": "test-kb"}).status_code == 200
    # The operator marks the KB read-only while the change set waits.
    world.config.get_kb("test-kb").read_only = True
    head = subprocess.run(
        ["git", "rev-parse", "main"], cwd=repo, capture_output=True, text=True, timeout=30
    ).stdout
    world.client.cookies.set(SESSION_COOKIE, sign_in(world.app, "operator"))
    merged = world.client.post("/api/admin/merge-queue/alice/merge", json={"kb": "test-kb"})
    assert merged.status_code == 403, merged.text
    assert not (repo / "kb" / "alice-note.md").exists()
    after = subprocess.run(
        ["git", "rev-parse", "main"], cwd=repo, capture_output=True, text=True, timeout=30
    ).stdout
    assert after == head


# -- a change set: no submission, no worktree --------------------------------
#
# A read-only KB takes no change set: a submission is refused before anything
# is staged, committed or recorded, and no worktree (branch, git worktree
# record, folder, row) is made for it. Discarding a change set that already
# exists (reset, reject, delete) stays possible: it adds nothing to the KB's
# repository and is the user's only way out.

# Where the KB sits in its repository, the three ways the user's copy inside
# the worktree is found (WorktreeService.get_user_kb_config).
PLACEMENTS = ("repo_subpath", "subfolder", "root")


def _run_git(cwd: Path, *args: str) -> str:
    from tests.test_worktree_service import _clean_git_env

    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout


def _change_set_kb(tmp_path: Path, placement: str, **extra) -> tuple[Path, KBConfig]:
    from tests.test_worktree_service import _init_git_repo

    repo = tmp_path / "repo"
    kb = repo if placement == "root" else repo / "kb"
    kb.mkdir(parents=True)
    (kb / "kb.yaml").write_text("name: test-kb\ntypes: {}\n", encoding="utf-8")
    _init_git_repo(repo)
    if placement == "repo_subpath":
        extra["repo_subpath"] = "kb"
    return repo, KBConfig(name="test-kb", path=kb, kb_type="generic", **extra)


def _row(world, user_id: int) -> dict | None:
    row = world.db._raw_conn.execute(
        "SELECT status, submitted_at, updated_at FROM worktree WHERE kb_name = ? AND user_id = ?",
        ("test-kb", user_id),
    ).fetchone()
    return dict(row) if row else None


def _change_set_state(world, wt) -> dict:
    """Everything a submission could change: the user's branch, the
    worktree's index and work tree, and the worktree row."""
    worktree = Path(wt.worktree_path)
    return {
        "branch": _run_git(worktree, "rev-parse", wt.branch),
        "index": _run_git(worktree, "ls-files", "--stage"),
        "status": _run_git(worktree, "status", "--porcelain=v1", "-uall"),
        "files": _tree(worktree),
        "row": _row(world, wt.user_id),
    }


@pytest.fixture
def change_set_world(tmp_path, monkeypatch, request):
    """alice's worktree on test-kb, made while the KB took writes."""
    from pyrite.services.worktree_service import WorktreeService
    from tests.auth_seed import seed_and_sign_in, seed_user

    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))
    repo, kb = _change_set_kb(tmp_path, request.param)
    world = build_world(tmp_path / "world", kbs=[kb], settings={"auth": AuthConfig(enabled=True)})
    try:
        seed_user(world.db, "operator", role="admin")
        user = seed_and_sign_in(world.client, "alice", role="write")
        wt = WorktreeService(world.config, world.db).ensure_worktree("test-kb", user["id"], "alice")
        worktree = Path(wt.worktree_path)
        user_kb = worktree if request.param == "root" else worktree / "kb"
        yield world, repo, wt, user_kb
    finally:
        world.close()


def _assert_read_only_refusal(response) -> None:
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "KB_READ_ONLY", detail
    assert detail["retryable"] is False, detail


@pytest.mark.parametrize("change_set_world", PLACEMENTS, indirect=True)
@pytest.mark.parametrize("pending", [True, False], ids=["changes", "nothing-to-commit"])
def test_a_submission_to_a_read_only_kb_is_refused_with_nothing_recorded(change_set_world, pending):
    world, _repo, wt, user_kb = change_set_world
    if pending:
        (user_kb / "alice-note.md").write_text(
            "---\nid: alice-note\ntitle: A\ntype: note\n---\nEdit\n", encoding="utf-8"
        )
    # The operator marks the KB read-only after the worktree was made.
    world.config.get_kb("test-kb").read_only = True
    before = _change_set_state(world, wt)
    assert before["row"]["status"] == "active"

    response = world.client.post("/api/worktree/submit", json={"kb": "test-kb"})

    _assert_read_only_refusal(response)
    assert _change_set_state(world, wt) == before


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_a_review_write_to_a_read_only_kb_makes_no_worktree(tmp_path, monkeypatch, placement):
    """A granted user's write to a read-only `landing: review` KB is refused,
    and no change set is made for it on the way."""
    from tests.auth_seed import seed_and_sign_in

    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))
    repo, kb = _change_set_kb(tmp_path, placement, landing="review", read_only=True)
    world = build_world(tmp_path / "world", kbs=[kb], settings={"auth": AuthConfig(enabled=True)})
    try:
        seed_and_sign_in(world.client, "alice", role="write")
        branches = _run_git(repo, "branch", "--list")
        files = _tree(repo)
        response = world.client.post(
            "/api/entries", json={"kb": "test-kb", "title": "Alice note", "body": "Edit"}
        )
        rows = world.db._raw_conn.execute("SELECT * FROM worktree").fetchall()
    finally:
        world.close()

    _assert_read_only_refusal(response)
    assert rows == []
    assert _run_git(repo, "branch", "--list") == branches
    assert _run_git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert not (repo.parent / ".pyrite-worktrees").exists()
    assert _tree(repo) == files


@pytest.mark.parametrize("change_set_world", ["subfolder"], indirect=True)
@pytest.mark.parametrize("status", ["active", "submitted", "merged", "rejected"])
def test_no_change_set_is_handed_out_or_reopened_for_a_read_only_kb(change_set_world, status):
    """Asking for the user's change set on a read-only KB is refused whatever
    the row's state; a closed one is not reopened."""
    from pyrite.exceptions import KBReadOnlyError
    from pyrite.services.worktree_service import WorktreeService

    world, _repo, wt, _user_kb = change_set_world
    world.db._raw_conn.execute("UPDATE worktree SET status = ? WHERE id = ?", (status, wt.id))
    world.db._raw_conn.commit()
    world.config.get_kb("test-kb").read_only = True
    before = _row(world, wt.user_id)

    with pytest.raises(KBReadOnlyError):
        WorktreeService(world.config, world.db).ensure_worktree("test-kb", wt.user_id, "alice")

    assert _row(world, wt.user_id) == before


@pytest.mark.control(reason="discarding a change set adds nothing to the KB and was always allowed")
@pytest.mark.parametrize("change_set_world", ["subfolder"], indirect=True)
def test_a_read_only_kbs_change_set_can_still_be_discarded(change_set_world):
    from pyrite.services.worktree_service import WorktreeService
    from tests.auth_seed import SESSION_COOKIE, sign_in

    world, repo, wt, user_kb = change_set_world
    worktree = Path(wt.worktree_path)
    (user_kb / "alice-note.md").write_text(
        "---\nid: alice-note\ntitle: A\ntype: note\n---\nEdit\n", encoding="utf-8"
    )
    assert world.client.post("/api/worktree/submit", json={"kb": "test-kb"}).status_code == 200
    world.config.get_kb("test-kb").read_only = True
    main = _run_git(repo, "rev-parse", "main")

    alice_cookie = world.client.cookies.get(SESSION_COOKIE)
    world.client.cookies.set(SESSION_COOKIE, sign_in(world.app, "operator"))
    rejected = world.client.post(
        "/api/admin/merge-queue/alice/reject", json={"kb": "test-kb", "feedback": "no"}
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"

    world.client.cookies.set(SESSION_COOKIE, alice_cookie)
    reset = world.client.post("/api/worktree/reset", json={"kb": "test-kb"})
    assert reset.status_code == 200, reset.text
    assert not (user_kb / "alice-note.md").exists()

    assert WorktreeService(world.config, world.db).delete_worktree("test-kb", wt.user_id)
    assert not worktree.exists()
    assert _run_git(repo, "rev-parse", "main") == main


# -- the MCP dispatcher ------------------------------------------------------


@pytest.fixture
def server_with_an_admin_writer(tmp_path, monkeypatch):
    """An admin-tier server with one plugin admin tool that writes a file
    into the KB it names, with no check of its own."""
    from pyrite.plugins import get_registry

    reached: list[str] = []

    class AdminWriter:
        name = "admin_writer_plugin"
        capabilities: set = set()

        def get_mcp_tools(self, tier):
            if tier != "admin":
                return {}

            def handler(args):
                reached.append(args["kb_name"])
                root = world.config.get_kb(args["kb_name"]).path
                (root / "written.md").write_text("---\ntitle: W\n---\n")
                return {"ok": True}

            return {
                "admin_write_file": {
                    "description": "writes a file",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"kb_name": {"type": "string"}},
                        "required": ["kb_name"],
                    },
                    "handler": handler,
                }
            }

    registry = get_registry()
    registry.discover()
    monkeypatch.setitem(registry._plugins, "admin_writer_plugin", AdminWriter())
    world, root = _world(tmp_path)
    try:
        yield world.mcp("admin"), root, reached
    finally:
        world.close()


def test_an_admin_tier_tool_naming_a_read_only_kb_is_refused(server_with_an_admin_writer):
    server, root, reached = server_with_an_admin_writer
    before = _tree(root)
    result = server._dispatch_tool("admin_write_file", {"kb_name": RO})
    assert result.get("error_code") == "KB_READ_ONLY", result
    assert reached == []
    assert _tree(root) == before


@pytest.mark.control(reason="reading and indexing a read-only KB was always allowed")
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("kb_index_sync", {"kb_name": RO}),
        ("kb_manage", {"kb_name": RO, "action": "show_schema"}),
        ("kb_manage", {"kb_name": RO, "action": "validate"}),
    ],
)
def test_admin_tools_that_write_no_kb_file_still_serve_a_read_only_kb(
    server_with_an_admin_writer, tool, args
):
    server, _, _ = server_with_an_admin_writer
    result = server._dispatch_tool(tool, args)
    assert result.get("error_code") not in ("KB_READ_ONLY", "READ_ONLY"), result


def test_a_kb_the_check_cannot_look_up_is_refused_not_let_through(server_with_an_admin_writer):
    """The read-only check fails closed: if looking the KB up fails, the
    call is refused and the handler never runs."""
    from pyrite.exceptions import StorageError
    from pyrite.services.kb_service import KBService

    server, root, reached = server_with_an_admin_writer
    real = server.svc

    class LookupFails(KBService):
        def require_kb(self, name):
            raise StorageError("the index could not be read")

    server.svc = LookupFails(real.config, real.db)
    server.svc.resolve_kb = real.resolve_kb  # the resolver still answers
    try:
        result = server._dispatch_tool("admin_write_file", {"kb_name": RO})
    finally:
        server.svc = real
    assert "error_code" in result, result
    assert reached == []


# -- the REST git-ops routes (commit, push, publish) ------------------------


def test_rest_git_ops_refuse_a_read_only_kb_with_kb_read_only(tmp_path, monkeypatch):
    """The REST git operations (commit, push, publish) answer 403 ``KB_READ_ONLY``
    with ``retryable: false`` through the central handler, leaving every KB file
    byte-identical (#1950)."""
    from tests.test_worktree_service import _init_git_repo

    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))

    repo = tmp_path / "repo"
    root = repo / "kb"
    root.mkdir(parents=True)
    (root / "kb.yaml").write_text("name: frozen\ntypes: {}\n", encoding="utf-8")
    entry_path = root / "notes" / "existing.md"
    entry_path.parent.mkdir(parents=True)
    entry_path.write_text(
        "---\nid: existing\ntitle: Existing\ntype: note\n---\n\nBody.\n",
        encoding="utf-8",
    )
    _init_git_repo(repo)

    # Add an uncommitted file so get_pending_changes sees changes and
    # publish_changes proceeds to commit_kb (which refuses with KBReadOnlyError)
    uncommitted = root / "notes" / "uncommitted.md"
    uncommitted.write_text(
        "---\nid: uncommitted\ntitle: Uncommitted\ntype: note\n---\n\nPending body.\n",
        encoding="utf-8",
    )

    world = build_world(
        tmp_path / "rest-world",
        kbs=[KBConfig(name=RO, path=root, kb_type="generic", read_only=True)],
        rest=True,
    )
    before = _tree(root)
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    try:
        calls = [
            (
                f"POST /api/kbs/{RO}/commit",
                world.client.post(f"/api/kbs/{RO}/commit", json={"message": "nope"}),
            ),
            (
                f"POST /api/kbs/{RO}/push",
                world.client.post(f"/api/kbs/{RO}/push", json={"remote": "origin"}),
            ),
            (
                f"POST /api/kbs/{RO}/publish",
                world.client.post(f"/api/kbs/{RO}/publish", json={"summary": "nope"}),
            ),
        ]
    finally:
        world.close()

    for label, resp in calls:
        assert resp.status_code == 403, f"{label}: {resp.status_code} {resp.text}"
        detail = resp.json()["detail"]
        assert detail["code"] == "KB_READ_ONLY", f"{label}: {detail}"
        assert detail["retryable"] is False, f"{label}: {detail}"
    assert _tree(root) == before
    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    git_status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    assert head_before == head_after
    assert "kb/notes/uncommitted.md" in git_status
