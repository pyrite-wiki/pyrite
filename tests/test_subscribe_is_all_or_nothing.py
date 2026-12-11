"""A subscribe or fork registers completely or changes nothing.

Property: a subscribe or fork either registers completely, or leaves the
config file, the KB registry, the repository table, the workspace rows, the
index and the workspace directory exactly as they were, and the caller gets
an error. It never modifies or deletes a repository row it did not create.

Medium tests: a real git repository in tmp is cloned with a real ``git
clone`` in place of the network, into a real SQLite index, through
``RepoService``. A failure is injected at each step after the repository row
is claimed; the repository name is registered by "another process" while the
clone runs, i.e. after the name check and before the write.
"""

import contextlib
import subprocess
from pathlib import Path

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings, current_config_file, save_config
from pyrite.services import repo_service as repo_service_module
from pyrite.services.git_service import GitService, _git_env
from pyrite.services.repo_service import RepoService
from pyrite.storage.database import PyriteDB
from pyrite.storage.index import IndexManager

EXISTING = "p"
SUBSCRIBE_URL = "https://github.com/someone/notes"
SUBSCRIBE_NAME = "someone/notes"
FORK_UPSTREAM_URL = "https://github.com/upstream/notes"
FORK_CLONE_URL = "https://github.com/me/notes.git"
FORK_NAME = "me/notes"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=str(cwd), check=True, capture_output=True, env=_git_env(), timeout=120
    )


def _make_repo(path: Path, kbs: dict[str, str]) -> Path:
    """A real git repo holding one KB directory per {subdir: kb.yaml name}."""
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    for subdir, kb_name in kbs.items():
        kb_dir = path / subdir if subdir else path
        kb_dir.mkdir(exist_ok=True)
        (kb_dir / "kb.yaml").write_text(f"name: {kb_name}\nkb_type: generic\n")
        (kb_dir / f"{kb_name}-entry.md").write_text(
            f"---\nid: {kb_name}-entry\ntype: note\ntitle: Entry in {kb_name}\n---\nbody\n"
        )
    _git(path, "add", "-A")
    _git(path, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "i")
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    existing_dir = tmp_path / "existing-kb"
    existing_dir.mkdir()
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name=EXISTING, path=existing_dir, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db", workspace_path=tmp_path / "workspace"),
    )
    save_config(config)
    db = PyriteDB(config.settings.index_path)
    db.register_kb(EXISTING, "generic", str(existing_dir))
    db.upsert_entry(
        {
            "id": "kept",
            "kb_name": EXISTING,
            "entry_type": "note",
            "title": "Existing entry",
            "body": "b",
            "file_path": str(existing_dir / "kept.md"),
        }
    )
    other = db.register_repo("team/other", str(tmp_path / "other"), remote_url="https://x/o")
    db.link_kb_to_repo(EXISTING, other["id"], "")

    sources: dict[str, Path] = {}
    after_clone: list = []

    def clone_from_local(remote_url, local_path, branch="main", depth=1, **_):
        cmd = ["git", "clone", "-q", "--branch", branch, "--", str(sources[remote_url])]
        subprocess.run(
            [*cmd, str(local_path)], check=True, capture_output=True, env=_git_env(), timeout=120
        )
        for hook in after_clone:
            hook()
        return True, "OK", "cloned"

    monkeypatch.setattr(GitService, "clone_with_code", staticmethod(clone_from_local))
    monkeypatch.setattr(
        GitService,
        "fork_repo",
        staticmethod(
            lambda owner, repo, token, proxy=None: (
                True,
                {"clone_url": FORK_CLONE_URL, "full_name": FORK_NAME},
            )
        ),
    )
    svc = RepoService(config, db, github_token="gh-test-token")
    # Who the workspace rows are recorded for is resolved before anything is
    # injected, so the user row is part of the "before" state.
    svc._current_user()

    def snapshot() -> dict:
        # Every table's rows, except virtual tables and their shadow tables,
        # whose storage segments change on any write; the full-text index is
        # compared by what it matches instead.
        virtual = [
            r["name"]
            for r in db.execute_sql(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND sql LIKE 'CREATE VIRTUAL%'"
            )
        ]
        tables = [
            r["name"]
            for r in db.execute_sql(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            if not any(r["name"] == v or r["name"].startswith(f"{v}_") for v in virtual)
        ]
        rows = {
            t: sorted(repr(sorted(r.items())) for r in db.execute_sql(f'SELECT * FROM "{t}"'))
            for t in tables
        }
        rows["entry_fts MATCH"] = [
            r["rowid"]
            for r in db.execute_sql(
                "SELECT rowid FROM entry_fts WHERE entry_fts MATCH 'entry OR body' ORDER BY rowid"
            )
        ]
        cfg_file = current_config_file()
        workspace = config.settings.workspace_path
        return {
            "config_file": cfg_file.read_bytes() if cfg_file.exists() else None,
            "config_kbs": sorted(
                (k.name, str(k.path), k.repo, k.read_only) for k in config.knowledge_bases
            ),
            "db": rows,
            "workspace": sorted(str(p) for p in workspace.rglob("*")) if workspace.exists() else [],
        }

    try:
        yield {
            "svc": svc,
            "db": db,
            "config": config,
            "tmp": tmp_path,
            "sources": sources,
            "after_clone": after_clone,
            "snapshot": snapshot,
        }
    finally:
        db.close()


def _subscribe(env, kbs: dict[str, str]) -> dict:
    env["sources"][SUBSCRIBE_URL] = _make_repo(env["tmp"] / "incoming", kbs)
    return env["svc"].subscribe(SUBSCRIBE_URL)


def _fork(env, kbs: dict[str, str]) -> dict:
    env["sources"][FORK_CLONE_URL] = _make_repo(env["tmp"] / "fork-src", kbs)
    return env["svc"].fork_and_subscribe(FORK_UPSTREAM_URL)


#: How every answer after the fork names it. A host resource is never
#: removed (decision: report, never delete) and is never listed among the
#: local remains a caller must clear: it is named in the message only.
FORK_NAMED = f"The fork {FORK_NAME} on GitHub exists and was left in place."


def faulted(op: str, run, raises=None) -> dict | None:
    """Run `op` into an injected fault after its first write, which its undo
    removes completely. A subscribe re-raises the fault. A fork has a fork on
    GitHub by then, so it answers instead: a refusal with no code of its own
    (the surfaces answer FORK_FAILED), nothing in `left_behind`, not marked
    unretryable, and the message naming the fork as existing."""
    if op == "subscribe":
        with pytest.raises(raises or InjectedError):
            run()
        return None
    result = run()
    assert result["success"] is False
    assert result.get("error_code") is None, result  # the surfaces answer FORK_FAILED
    assert "left_behind" not in result and result.get("retryable") is not False
    assert FORK_NAMED in result["error"]
    return result


# ---------------------------------------------------------------------------
# A repository name registered after the check, before the write
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", ["subscribe", "fork"])
@pytest.mark.parametrize(
    "kbs",
    [{"": "fresh-kb"}, {"": EXISTING}],
    ids=["fresh-kb", "kb-name-also-taken"],
)
def test_a_repository_name_registered_during_the_clone_is_refused_and_left_alone(env, op, kbs):
    name = SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME
    db = env["db"]

    def another_process_registers_the_name():
        db.register_repo(name, "/elsewhere", remote_url="https://example.com/theirs", owner="them")

    env["after_clone"].append(another_process_registers_the_name)
    theirs: list[dict] = []
    before: list[dict] = []

    def snapshot_after_their_insert():
        theirs.append(db.get_repo(name=name))
        before.append(env["snapshot"]())

    env["after_clone"].append(snapshot_after_their_insert)
    before_call = env["snapshot"]()

    result = _subscribe(env, kbs) if op == "subscribe" else _fork(env, kbs)

    assert result["success"] is False
    assert result["error_code"] == "REPO_NAME_CONFLICT"
    assert db.get_repo(name=name) == theirs[0], "their row is neither changed nor deleted"
    after = env["snapshot"]()
    assert not (env["config"].settings.workspace_path / name).exists(), "the clone is removed"
    assert after["workspace"] == before_call["workspace"]
    # Everything else is as it was once their row existed.
    for key in ("config_file", "config_kbs", "db"):
        assert after[key] == before[0][key], key
    assert env["config"].get_kb("fresh-kb") is None


# ---------------------------------------------------------------------------
# A failure at any step after the first write unwinds everything
# ---------------------------------------------------------------------------


class InjectedError(RuntimeError):
    pass


def _fail_on_call(n: int, original):
    calls = {"n": 0}

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == n:
            raise InjectedError("injected failure")
        return original(*args, **kwargs)

    return wrapper


# (step, call number that fails). Steps inside the per-KB loop fail on the
# second KB, so the first KB's config entry, registry row, link and index
# rows exist and must be unwound.
FAILURE_POINTS = [
    ("synced", 1),
    ("kb_config_add", 2),
    ("kb_insert", 2),
    ("link", 2),
    ("index", 2),
    ("workspace_row", 1),
    ("config_save", 1),
]


def _inject(env, monkeypatch, step: str, n: int) -> None:
    db, config = env["db"], env["config"]
    if step == "synced":
        monkeypatch.setattr(db, "update_repo_synced", _fail_on_call(n, db.update_repo_synced))
    elif step == "kb_config_add":
        monkeypatch.setattr(config, "add_kb", _fail_on_call(n, config.add_kb))
    elif step == "kb_insert":
        monkeypatch.setattr(db, "insert_new_kb", _fail_on_call(n, db.insert_new_kb))
    elif step == "link":
        monkeypatch.setattr(db, "link_kb_to_repo", _fail_on_call(n, db.link_kb_to_repo))
    elif step == "index":
        monkeypatch.setattr(
            IndexManager,
            "index_with_attribution",
            _fail_on_call(n, IndexManager.index_with_attribution),
        )
    elif step == "workspace_row":
        monkeypatch.setattr(db, "add_workspace_repo", _fail_on_call(n, db.add_workspace_repo))
    elif step == "config_save":
        monkeypatch.setattr(
            repo_service_module, "save_config", _fail_on_call(n, repo_service_module.save_config)
        )
    else:  # pragma: no cover
        raise AssertionError(step)


@pytest.mark.parametrize("op", ["subscribe", "fork"])
@pytest.mark.parametrize(("step", "n"), FAILURE_POINTS, ids=[s for s, _ in FAILURE_POINTS])
def test_a_failure_after_the_first_write_leaves_everything_as_it_was(env, monkeypatch, op, step, n):
    before = env["snapshot"]()
    _inject(env, monkeypatch, step, n)
    kbs = {"a": "kb-one", "b": "kb-two"}

    faulted(op, lambda: _subscribe(env, kbs) if op == "subscribe" else _fork(env, kbs))

    after = env["snapshot"]()
    for key in before:
        assert after[key] == before[key], f"{key} changed after a failure at {step}"


@pytest.mark.parametrize("op", ["subscribe", "fork"])
def test_a_complete_registration_still_registers_everything(env, op):
    kbs = {"a": "kb-one", "b": "kb-two"}
    result = _subscribe(env, kbs) if op == "subscribe" else _fork(env, kbs)

    assert result["success"] is True, result
    assert sorted(result["kbs"]) == ["kb-one", "kb-two"]
    name = SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME
    repo = env["db"].get_repo(name=name)
    assert repo is not None
    linked = env["db"].execute_sql(
        "SELECT name FROM kb WHERE repo_id = :r ORDER BY name", {"r": repo["id"]}
    )
    assert [r["name"] for r in linked] == ["kb-one", "kb-two"]
    assert env["db"].count_entries("kb-one") == 1
    assert env["db"].execute_sql(
        "SELECT 1 FROM workspace_repo WHERE repo_id = :r", {"r": repo["id"]}
    )
    assert b"kb-two" in current_config_file().read_bytes()


# ---------------------------------------------------------------------------
# A failure before the repository claim unwinds the clone and its folders
# ---------------------------------------------------------------------------


def _operational_error(*_args, **_kwargs):
    from sqlalchemy.exc import OperationalError

    raise OperationalError("INSERT INTO repo", {}, Exception("disk I/O error"))


def _raise_injected(*_args, **_kwargs):
    raise InjectedError("injected failure")


def _inject_before_claim(env, monkeypatch, step: str) -> None:
    if step == "discover_kbs":
        monkeypatch.setattr(env["svc"], "discover_kbs", _raise_injected)
    elif step == "head_commit":
        monkeypatch.setattr(GitService, "get_head_commit", staticmethod(_raise_injected))
    elif step == "claim_insert":
        monkeypatch.setattr(env["db"], "insert_new_repo", _operational_error)
    elif step == "clone_raises":
        # The clone is on disk when the clone step raises.
        env["after_clone"].append(_raise_injected)
    else:  # pragma: no cover
        raise AssertionError(step)


PRE_CLAIM_STEPS = ["discover_kbs", "head_commit", "claim_insert", "clone_raises"]


@pytest.mark.parametrize("op", ["subscribe", "fork"])
@pytest.mark.parametrize("parents", ["created", "owner-folder-exists"])
@pytest.mark.parametrize("step", PRE_CLAIM_STEPS)
def test_a_failure_before_the_claim_leaves_everything_as_it_was(
    env, monkeypatch, op, parents, step
):
    if parents == "owner-folder-exists":
        owner = "someone" if op == "subscribe" else "me"
        owner_dir = env["config"].settings.workspace_path / owner
        owner_dir.mkdir(parents=True)
        (owner_dir / "theirs.txt").write_text("not ours")
    before = env["snapshot"]()
    _inject_before_claim(env, monkeypatch, step)
    kbs = {"a": "kb-one", "b": "kb-two"}

    from sqlalchemy.exc import OperationalError

    faulted(
        op,
        lambda: _subscribe(env, kbs) if op == "subscribe" else _fork(env, kbs),
        raises=(InjectedError, OperationalError),
    )

    after = env["snapshot"]()
    for key in before:
        assert after[key] == before[key], f"{key} changed after a failure at {step}"


# ---------------------------------------------------------------------------
# An unwind step that fails is reported, never hidden
# ---------------------------------------------------------------------------


def _leaves_folder(*_args, **_kwargs):
    """An rmtree that removes nothing (a file the OS will not let go of)."""


def _break_unwind_step(env, monkeypatch, kind: str) -> None:
    db, config = env["db"], env["config"]
    if kind == "rollback":
        monkeypatch.setattr(db.session, "rollback", _raise_injected)
    elif kind == "config_remove":
        original = config.remove_kb
        monkeypatch.setattr(
            config,
            "remove_kb",
            lambda name: _raise_injected() if name == "kb-one" else original(name),
        )
    elif kind == "kb_unregister":
        original_unregister = db.unregister_kb
        monkeypatch.setattr(
            db,
            "unregister_kb",
            lambda name: _raise_injected() if name == "kb-two" else original_unregister(name),
        )
    elif kind == "repo_delete":
        monkeypatch.setattr(db, "delete_repo_by_id", _raise_injected)
    elif kind == "clone_removal":
        monkeypatch.setattr(repo_service_module.shutil, "rmtree", _leaves_folder)
    else:  # pragma: no cover
        raise AssertionError(kind)


def _no_server_path(env, result: dict) -> None:
    text = repr(result)
    assert str(env["tmp"]) not in text, "a server path in the answer"
    assert "workspace" not in result.get("error", "").split("workspace folder")[0]


# (unwind step that fails, what is reported as remaining). The primary
# failure is the index of the second KB, so both KBs' config entries and
# registry rows, the repository row and the clone exist when the unwind runs.
UNWIND_STEP_FAILURES = [
    ("config_remove", ["KB kb-one (config)"]),
    ("kb_unregister", ["KB kb-two (index)"]),
    ("repo_delete", ["repository {name}"]),
    ("clone_removal", ["workspace folder {name}"]),
]


@pytest.mark.parametrize("op", ["subscribe", "fork"])
@pytest.mark.parametrize(
    ("kind", "remains"), UNWIND_STEP_FAILURES, ids=[k for k, _ in UNWIND_STEP_FAILURES]
)
def test_a_failed_unwind_step_is_reported_as_incomplete_naming_what_remains(
    env, monkeypatch, op, kind, remains
):
    name = SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME
    _inject(env, monkeypatch, "index", 2)
    _break_unwind_step(env, monkeypatch, kind)
    kbs = {"a": "kb-one", "b": "kb-two"}

    result = _subscribe(env, kbs) if op == "subscribe" else _fork(env, kbs)

    assert result["success"] is False
    assert result["error_code"] == "REGISTRATION_INCOMPLETE"
    assert result["retryable"] is False
    assert result["left_behind"] == [r.format(name=name) for r in remains]
    for label in result["left_behind"]:
        assert label in result["error"], "the message names what remains"
    _no_server_path(env, result)


@pytest.mark.parametrize("op", ["subscribe", "fork"])
def test_a_failed_rollback_is_reported_as_incomplete(env, monkeypatch, op):
    _inject(env, monkeypatch, "index", 2)
    _break_unwind_step(env, monkeypatch, "rollback")
    kbs = {"a": "kb-one", "b": "kb-two"}

    result = _subscribe(env, kbs) if op == "subscribe" else _fork(env, kbs)

    assert result["error_code"] == "REGISTRATION_INCOMPLETE"
    assert "uncommitted index changes" in result["left_behind"]
    _no_server_path(env, result)


@pytest.mark.parametrize("op", ["subscribe", "fork"])
def test_a_refusal_whose_repository_row_cannot_be_removed_is_incomplete_not_a_plain_refusal(
    env, monkeypatch, op
):
    name = SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME
    _break_unwind_step(env, monkeypatch, "repo_delete")

    result = _subscribe(env, {"": EXISTING}) if op == "subscribe" else _fork(env, {"": EXISTING})

    assert result["error_code"] == "REGISTRATION_INCOMPLETE"
    assert result["left_behind"] == [f"repository {name}"]
    assert env["db"].get_repo(name=name) is not None, "the row really is still there"
    _no_server_path(env, result)


@pytest.mark.parametrize("op", ["subscribe", "fork"])
@pytest.mark.parametrize("cause", ["invalid_kb_name", "discover_kbs"])
def test_a_clone_that_cannot_be_removed_before_the_claim_is_reported(env, monkeypatch, op, cause):
    name = SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME
    _break_unwind_step(env, monkeypatch, "clone_removal")
    kbs = {"": "not a plain name"} if cause == "invalid_kb_name" else {"": "fresh-kb"}
    if cause == "discover_kbs":
        _inject_before_claim(env, monkeypatch, "discover_kbs")

    result = _subscribe(env, kbs) if op == "subscribe" else _fork(env, kbs)

    assert result["error_code"] == "REGISTRATION_INCOMPLETE"
    assert result["left_behind"] == [f"workspace folder {name}"]
    assert env["db"].get_repo(name=name) is None
    _no_server_path(env, result)


# ---------------------------------------------------------------------------
# A fork registers with its upstream link and remote, or not at all
# ---------------------------------------------------------------------------


def _register_upstream_locally(env) -> dict:
    return env["db"].register_repo(
        "upstream/notes", str(env["tmp"] / "upstream-clone"), remote_url=FORK_UPSTREAM_URL
    )


def _remotes(env) -> str:
    clone = env["config"].settings.workspace_path / FORK_NAME
    out = subprocess.run(
        ["git", "remote", "-v"],
        cwd=str(clone),
        capture_output=True,
        text=True,
        env=_git_env(),
        timeout=120,
    )
    return out.stdout


@pytest.mark.parametrize("upstream", ["registered-locally", "not-registered"])
def test_a_refused_upstream_remote_unwinds_the_fork(env, monkeypatch, upstream):
    from pyrite.services.git_service import GitOutcome

    if upstream == "registered-locally":
        _register_upstream_locally(env)
    before = env["snapshot"]()
    monkeypatch.setattr(
        GitService,
        "add_remote",
        staticmethod(lambda *a, **k: GitOutcome(False, "REMOTE_ADD_FAILED", "Could not add")),
    )

    result = _fork(env, {"a": "kb-one", "b": "kb-two"})

    assert result["success"] is False
    assert result["error_code"] == "REMOTE_ADD_FAILED"
    after = env["snapshot"]()
    for key in before:
        assert after[key] == before[key], f"{key} changed after a refused upstream remote"


@pytest.mark.parametrize("step", ["add_remote_raises", "upstream_link_raises"])
def test_a_failing_fork_follow_up_step_unwinds_the_fork(env, monkeypatch, step):
    _register_upstream_locally(env)
    before = env["snapshot"]()
    if step == "add_remote_raises":
        monkeypatch.setattr(GitService, "add_remote", staticmethod(_raise_injected))
    else:
        monkeypatch.setattr(env["db"], "set_repo_upstream", _raise_injected)

    faulted("fork", lambda: _fork(env, {"a": "kb-one", "b": "kb-two"}))

    after = env["snapshot"]()
    for key in before:
        assert after[key] == before[key], f"{key} changed after a failure at {step}"


@pytest.mark.control(reason="pins the upstream link and remote a complete fork keeps")
def test_a_complete_fork_links_its_upstream_and_adds_the_remote(env):
    upstream = _register_upstream_locally(env)

    result = _fork(env, {"a": "kb-one"})

    assert result["success"] is True, result
    assert result["is_fork"] is True and result["upstream"] == "upstream/notes"
    fork = env["db"].get_repo(name=FORK_NAME)
    assert fork["upstream_repo_id"] == upstream["id"] and fork["is_fork"]
    assert f"upstream\t{FORK_UPSTREAM_URL}" in _remotes(env)


@pytest.mark.control(reason="pins the workspace role each entry point records")
@pytest.mark.parametrize(("op", "role"), [("subscribe", "subscriber"), ("fork", "contributor")])
def test_the_workspace_row_records_the_entry_points_role_for_the_caller(env, op, role):
    caller = env["svc"]._current_user()
    result = _subscribe(env, {"a": "kb-one"}) if op == "subscribe" else _fork(env, {"a": "kb-one"})

    assert result["success"] is True, result
    repo = env["db"].get_repo(name=SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME)
    rows = env["db"].execute_sql(
        "SELECT user_id, role FROM workspace_repo WHERE repo_id = :r", {"r": repo["id"]}
    )
    assert [(r["user_id"], r["role"]) for r in rows] == [(caller["id"], role)]


@pytest.mark.parametrize(
    "op",
    [
        pytest.param(
            "subscribe", marks=pytest.mark.control(reason="subscribe looked the caller up once")
        ),
        "fork",
    ],
)
def test_the_caller_is_looked_up_once_per_call(env, monkeypatch, op):
    calls: list = []
    original = env["svc"].user_service.get_current_user

    def counting(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(env["svc"].user_service, "get_current_user", counting)

    result = _subscribe(env, {"a": "kb-one"}) if op == "subscribe" else _fork(env, {"a": "kb-one"})

    assert result["success"] is True, result
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# The caller's user row is identity, not registration state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", ["subscribe", "fork"])
@pytest.mark.parametrize(
    "step",
    [
        "discover_kbs",
        "index",
        pytest.param(
            "workspace_row",
            marks=pytest.mark.control(reason="the user row was resolved before this step on dev"),
        ),
    ],
)
def test_the_callers_user_row_is_identity_and_stays_after_a_failed_call(env, monkeypatch, op, step):
    import pyrite.github_auth as github_auth

    monkeypatch.setattr(
        github_auth,
        "get_github_user_info",
        lambda token, proxy=None: {"login": "newcaller", "id": 4242, "name": "New Caller"},
    )
    db = env["db"]
    assert not db.execute_sql("SELECT 1 FROM user WHERE github_login = 'newcaller'")
    if step == "discover_kbs":
        _inject_before_claim(env, monkeypatch, step)
    else:
        _inject(env, monkeypatch, step, 2 if step == "index" else 1)

    kbs = {"a": "kb-one", "b": "kb-two"}
    faulted(op, lambda: _subscribe(env, kbs) if op == "subscribe" else _fork(env, kbs))

    assert db.execute_sql("SELECT 1 FROM user WHERE github_login = 'newcaller'"), (
        "the caller's user row is identity and is never undone"
    )
    assert db.get_repo(name=SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME) is None


# ---------------------------------------------------------------------------
# Guards of the unwind
# ---------------------------------------------------------------------------


def _another_writer_after_the_check(env, monkeypatch, make) -> None:
    """Another writer makes a folder after the call checked the clone path
    and before it makes anything: while the caller is being looked up."""
    users = env["svc"].user_service
    original = users.get_current_user

    def look_up_then_another_writer(*args, **kwargs):
        user = original(*args, **kwargs)
        make()
        return user

    monkeypatch.setattr(users, "get_current_user", look_up_then_another_writer)


@pytest.mark.parametrize("op", ["subscribe", "fork"])
@pytest.mark.parametrize(
    "clone",
    [
        "raises",
        pytest.param(
            "returns_failure",
            marks=pytest.mark.control(reason="a returned clone failure never removed the path"),
        ),
    ],
)
def test_a_folder_another_writer_made_at_the_clone_path_is_left_untouched(
    env, monkeypatch, op, clone
):
    name = SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME
    target = env["config"].settings.workspace_path / name

    def theirs():
        target.mkdir(parents=True)
        (target / "theirs.md").write_text("not ours")

    _another_writer_after_the_check(env, monkeypatch, theirs)

    def clone_fails(remote_url, local_path, **_):
        if clone == "raises":
            raise InjectedError("injected failure")
        return False, "CLONE_FAILED", "Clone failed"

    monkeypatch.setattr(GitService, "clone_with_code", staticmethod(clone_fails))
    svc = env["svc"]

    result = None
    with contextlib.suppress(InjectedError):
        result = (
            svc.subscribe(SUBSCRIBE_URL)
            if op == "subscribe"
            else svc.fork_and_subscribe(FORK_UPSTREAM_URL)
        )

    assert sorted(p.name for p in target.iterdir()) == ["theirs.md"]
    assert (target / "theirs.md").read_text() == "not ours"
    if result is not None:
        assert result["success"] is False
        assert result.get("left_behind") is None, "their folder is not ours to report"


@pytest.mark.parametrize("op", ["subscribe", "fork"])
def test_a_parent_folder_another_writer_made_meanwhile_is_left(env, monkeypatch, op):
    owner = "someone" if op == "subscribe" else "me"
    owner_dir = env["config"].settings.workspace_path / owner
    original_mkdir = Path.mkdir
    made: list = []

    def another_writer_first(self, *args, **kwargs):
        if self == owner_dir and not made:
            made.append(1)
            original_mkdir(self, parents=True)  # theirs, a moment before ours
        return original_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", another_writer_first)
    _inject_before_claim(env, monkeypatch, "discover_kbs")

    faulted(
        op,
        lambda: _subscribe(env, {"": "fresh-kb"}) if op == "subscribe" else _fork(env, {"": "x"}),
    )

    assert owner_dir.is_dir(), "a folder another writer made is not removed"
    assert not any(owner_dir.iterdir()), "the clone made inside it is removed"


def _times_out(remote_url, local_path, **_):
    """A clone killed at its deadline: git has written part of the clone."""
    (local_path / ".git").mkdir(parents=True)
    (local_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    return False, "CLONE_TIMEOUT", "Clone timed out"


@pytest.mark.parametrize("op", ["subscribe", "fork"])
def test_a_timed_out_clone_leaves_the_workspace_as_it_was(env, monkeypatch, op):
    before = env["snapshot"]()
    monkeypatch.setattr(GitService, "clone_with_code", staticmethod(_times_out))
    svc = env["svc"]

    result = (
        svc.subscribe(SUBSCRIBE_URL)
        if op == "subscribe"
        else svc.fork_and_subscribe(FORK_UPSTREAM_URL)
    )

    assert result["error_code"] == "CLONE_TIMEOUT"
    after = env["snapshot"]()
    for key in before:
        assert after[key] == before[key], f"{key} changed after a timed-out clone"


@pytest.mark.parametrize("op", ["subscribe", "fork"])
def test_a_timed_out_clone_that_cannot_be_removed_is_reported(env, monkeypatch, op):
    name = SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME
    monkeypatch.setattr(GitService, "clone_with_code", staticmethod(_times_out))
    _break_unwind_step(env, monkeypatch, "clone_removal")
    svc = env["svc"]

    result = (
        svc.subscribe(SUBSCRIBE_URL)
        if op == "subscribe"
        else svc.fork_and_subscribe(FORK_UPSTREAM_URL)
    )

    assert result["error_code"] == "REGISTRATION_INCOMPLETE"
    assert result["left_behind"] == [f"workspace folder {name}"]
    _no_server_path(env, result)


@pytest.mark.parametrize("op", ["subscribe", "fork"])
def test_an_empty_folder_the_unwind_cannot_remove_is_reported(env, monkeypatch, op):
    owner = "someone" if op == "subscribe" else "me"
    owner_dir = env["config"].settings.workspace_path / owner
    _inject_before_claim(env, monkeypatch, "discover_kbs")
    original_rmdir = Path.rmdir

    def refuse_owner_dir(self):
        if self == owner_dir:
            raise PermissionError("refused")
        return original_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", refuse_owner_dir)

    result = _subscribe(env, {"": "fresh-kb"}) if op == "subscribe" else _fork(env, {"": "x"})

    assert result["error_code"] == "REGISTRATION_INCOMPLETE"
    assert result["left_behind"] == [f"workspace folder {owner}"]
    _no_server_path(env, result)


@pytest.mark.parametrize("op", ["subscribe", "fork"])
def test_an_interrupt_before_the_claim_unwinds_and_propagates(env, monkeypatch, op):
    before = env["snapshot"]()

    def interrupt(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(env["svc"], "discover_kbs", interrupt)

    with pytest.raises(KeyboardInterrupt):
        kbs = {"a": "kb-one"}
        _subscribe(env, kbs) if op == "subscribe" else _fork(env, kbs)

    after = env["snapshot"]()
    for key in before:
        assert after[key] == before[key], key
