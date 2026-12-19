"""A commit's outcome reads as data on every surface, and a refused submit
commits nothing.

The property: what a commit of the KB came to -- all committed, some left
out, nothing to do, or refused -- can be read as data (JSON keys, an exit
code, an HTTP status and the standard error shape), never only as prose, on
every surface that commits: CLI ``kb commit``, REST ``POST
/api/kbs/{kb}/commit``, MCP ``kb_commit`` and a worktree submission (REST
``POST /api/worktree/submit``). A refusal writes nothing: a refused submit
leaves the user's branch HEAD, its index and its work tree exactly as they
were.

The outcome matrix crosses every skip reason the commit answers (the
``reason`` table in docs/json-contracts.md, "KB commit answer") with three
regimes (a skip beside a committable change, only skips, a clean tree) and
the four surfaces. The CLI's exit code follows ADR-0046's Outcome rule
(``Outcome.from_counts``: none left out is ``done``, some of each is
``partial``, none committed is ``nothing``).

Expected values are written by hand from that property; the repository's
state is read with git itself, never with the code under test.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_commits_hold_only_the_kbs_content import (
    ENTRY,
    Repo,
    _init,
    _env,
    _plant_outside,
    changed_in_head,
    git,
    head,
    index_state,
    make_repo,
)

#: The skip reasons the commit answers (docs/json-contracts.md's table).
#: A nested repository is answered by its own reason, ``nested_repository``
#: (``not_a_file`` stays for a device or a socket where a tracked file was).
REASONS = ["link_out", "link_absolute", "hard_link", "nested_repository", "no_change"]
REGIMES = ["mixed", "only-skips"]
#: REST and MCP carried ``skipped`` before this change (they hold already);
#: the CLI did not.
_HELD = "control: REST and MCP already answered the commit with skipped as data"
_CLI_HELD = "control: the CLI answers the commit with skipped as data since kb commit --format"
SURFACE_CELLS = [
    "cli",
    pytest.param("rest", marks=pytest.mark.control(reason=_HELD)),
    pytest.param("mcp", marks=pytest.mark.control(reason=_HELD)),
]

#: The KB-relative path each reason is planted at (no_change: a name the
#: caller gives that names no change).
SKIPPED_AT = {
    "link_out": "lo.md",
    "link_absolute": "abs.md",
    "hard_link": "hard.md",
    "nested_repository": "inner",
    "no_change": "absent.md",
}

PARTIAL, NOTHING, DONE, REFUSED = 3, 1, 0, 1


def _plant_skip(r: Repo, reason: str) -> None:
    if reason == "link_out":
        os.symlink(r.far / "far.md", r.kb / "lo.md")
    elif reason == "link_absolute":
        os.symlink(r.kb / "a.md", r.kb / "abs.md")
    elif reason == "hard_link":
        os.link(r.far / "far.md", r.kb / "hard.md")
    elif reason == "nested_repository":
        (r.kb / "inner").mkdir()
        _init(r.kb / "inner")
        (r.kb / "inner" / "f.md").write_text("inner\n")
    elif reason != "no_change":  # pragma: no cover
        raise AssertionError(reason)


def _plant(r: Repo, reason: str | None, regime: str) -> list[str] | None:
    """Plant the regime; return the caller ``paths`` it needs (no_change only)."""
    if regime == "mixed":
        (r.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    if reason is None:
        return None
    _plant_skip(r, reason)
    if reason == "no_change":
        return ["a.md", "absent.md"] if regime == "mixed" else ["absent.md"]
    return None


def _skips(answer: dict) -> list[tuple[str, str]]:
    return [(s["path"], s["reason"]) for s in answer["skipped"]]


# -- CLI, REST, MCP --------------------------------------------------------------------


@pytest.fixture
def commit_world(tmp_path):
    from pyrite.config import KBConfig
    from tests._world import build_world

    r = make_repo(tmp_path, "subfolder")
    world = build_world(
        tmp_path / "world", kbs=[KBConfig(name="nested", path=r.kb, kb_type="generic")]
    )
    try:
        git(r.top, "add", "-A")
        git(r.top, "commit", "-q", "--allow-empty", "-m", "world")
        # Something outside the KB, staged by the operator, in every cell.
        _plant_outside(r, "staged")
        yield world, r
    finally:
        world.close()


def _commit_on(world, surface: str, paths: list[str] | None) -> tuple[int | None, dict]:
    """(the CLI's exit code, or None; the commit answer as data)."""
    if surface == "cli":
        args = ["kb", "commit", "-k", "nested", "-m", "cli", "--format", "json"]
        for p in paths or []:
            args += ["-p", p]
        out = world.cli(*args)
        try:
            return out.exit_code, json.loads(out.stdout)
        except ValueError:
            raise AssertionError(f"no JSON answer: {out.output!r}") from None
    if surface == "rest":
        body: dict = {"message": "rest"}
        if paths is not None:
            body["paths"] = paths
        resp = world.client.post("/api/kbs/nested/commit", json=body)
        assert resp.status_code == 200, resp.text
        return None, resp.json()
    args = {"kb": "nested", "message": "mcp"}
    if paths is not None:
        args["paths"] = paths
    return None, world.mcp("admin").tools["kb_commit"]["handler"](args)


def _reason_surface_cells():
    """Each reason x regime x surface (ids as before: reason-regime-surface).
    Every surface answers these as data since the commit-outcome change (REST
    and MCP before it): controls here, except the nested repository, whose
    reason is new."""
    for reason in REASONS:
        for regime in REGIMES:
            for surface in ("cli", "rest", "mcp"):
                if reason == "nested_repository":
                    marks = []
                elif surface == "cli":
                    marks = [pytest.mark.control(reason=_CLI_HELD)]
                else:
                    marks = [pytest.mark.control(reason=_HELD)]
                yield pytest.param(
                    reason, regime, surface, marks=marks, id=f"{reason}-{regime}-{surface}"
                )


@pytest.mark.parametrize(("reason", "regime", "surface"), list(_reason_surface_cells()))
def test_a_commit_that_leaves_a_change_out_says_so_as_data(commit_world, surface, regime, reason):
    world, r = commit_world
    paths = _plant(r, reason, regime)
    before_head = head(r.top)

    code, answer = _commit_on(world, surface, paths)

    assert _skips(answer) == [(SKIPPED_AT[reason], reason)], answer
    if regime == "mixed":
        assert answer["success"] is True, answer
        assert answer["files"] == ["a.md"]
        assert set(changed_in_head(r.top)) == {"kb/a.md"}
        if surface == "cli":
            assert (code, answer["outcome"]) == (PARTIAL, "partial"), answer
    else:
        assert answer["success"] is False, answer
        assert answer["error"] == "No changes to commit"
        assert "error_code" not in answer, answer
        assert head(r.top) == before_head
        if surface == "cli":
            assert (code, answer["outcome"]) == (NOTHING, "nothing"), answer


@pytest.mark.parametrize("surface", SURFACE_CELLS)
@pytest.mark.parametrize("regime", ["committed", "clean"])
def test_a_commit_that_leaves_nothing_out_says_so_as_data(commit_world, surface, regime):
    world, r = commit_world
    _plant(r, None, "mixed" if regime == "committed" else "clean")
    before_head = head(r.top)

    code, answer = _commit_on(world, surface, None)

    assert answer["skipped"] == [], answer
    if regime == "committed":
        assert (answer["success"], answer["files"]) == (True, ["a.md"]), answer
    else:
        assert (answer["success"], answer["error"]) == (False, "No changes to commit")
        assert head(r.top) == before_head
    if surface == "cli":
        assert (code, answer["outcome"]) == (DONE, "done"), answer


def test_the_cli_rich_output_keeps_the_left_out_listing_and_the_exit_code(commit_world):
    world, r = commit_world
    _plant(r, "hard_link", "mixed")
    out = world.cli("kb", "commit", "-k", "nested", "-m", "rich", "--format", "rich")
    assert out.exit_code == PARTIAL, out.output
    assert "hard.md (hard_link)" in out.output
    assert str(r.top) not in out.output


def test_a_hook_that_refuses_with_skips_present_is_a_refusal_not_a_partial(commit_world):
    """The CLI runs the repository's hooks: one that rejects the commit is the
    cause, and the answer is the refusal's (its code, exit 1), not a commit
    with a change left out."""
    world, r = commit_world
    _plant(r, "hard_link", "mixed")
    hooks = Path(git(r.top, "rev-parse", "--git-path", "hooks").strip())
    hooks = hooks if hooks.is_absolute() else r.top / hooks
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "pre-commit").write_text("#!/bin/sh\nexit 1\n")
    (hooks / "pre-commit").chmod(0o755)
    before_head = head(r.top)
    out = world.cli("kb", "commit", "-k", "nested", "-m", "hooked", "--format", "json")
    answer = json.loads(out.stdout)
    assert out.exit_code == REFUSED, out.output
    assert (answer["outcome"], answer["error_code"]) == ("error", "COMMIT_FAILED"), answer
    assert "hard_link" not in answer["error"] and "link" not in answer["error"].lower()
    assert head(r.top) == before_head


def test_a_refused_path_keeps_its_code_on_the_cli(commit_world):
    world, r = commit_world
    _plant(r, None, "mixed")
    before_head, before = head(r.top), index_state(r.top)
    out = world.cli(
        "kb", "commit", "-k", "nested", "-m", "x", "-p", "../outside/o.md", "--format", "json"
    )
    answer = json.loads(out.stdout)
    assert out.exit_code == REFUSED, out.output
    assert (answer["outcome"], answer["error_code"]) == ("error", "OUTSIDE_KB_ROOT"), answer
    assert (head(r.top), index_state(r.top)) == (before_head, before)


# -- names: the nested repository, a NUL byte --------------------------------------------


@pytest.mark.parametrize("paths", [["inner"], ["inner/"], ["inner", "a.md"]])
def test_a_nested_repository_named_in_paths_is_reported_once(tmp_path, paths):
    from pyrite.services.git_service import GitService

    r = make_repo(tmp_path, "subfolder")
    _plant(r, "nested_repository", "mixed")
    _ok, result = GitService.commit(r.kb, "nested", paths=paths)
    assert _skips(result) == [("inner", "nested_repository")], result


@pytest.mark.parametrize("surface", ["cli", "rest", "mcp"])
@pytest.mark.parametrize("paths", [["inner"], ["inner", "a.md"]], ids=["alone", "beside-a-file"])
def test_a_nested_repository_named_in_paths_is_reported_once_on_every_surface(
    commit_world, surface, paths
):
    world, r = commit_world
    _plant(r, "nested_repository", "mixed")
    _code, answer = _commit_on(world, surface, paths)
    assert _skips(answer) == [("inner", "nested_repository")], answer


@pytest.mark.parametrize("surface", ["service", "rest", "mcp"])
def test_a_name_with_a_nul_byte_is_refused_with_a_true_message(commit_world, surface):
    from pyrite.services.git_service import GitService

    world, r = commit_world
    _plant(r, None, "mixed")
    before_head, before = head(r.top), index_state(r.top)
    paths = ["a.md", "a\x00.md"]
    if surface == "service":
        _ok, answer = GitService.commit(r.kb, "nul", paths=paths)
    else:
        _code, answer = _commit_on(world, surface, paths)
    assert answer.get("success", False) is False, answer
    assert answer["error_code"] == "OUTSIDE_KB_ROOT", answer
    assert "NUL" in answer["error"], answer
    assert "leaves the KB" not in answer["error"], answer
    assert (head(r.top), index_state(r.top)) == (before_head, before)


def test_the_mcp_paths_description_says_kb_relative_and_literal():
    from pyrite.server.tool_schemas import ADMIN_TOOLS

    text = ADMIN_TOOLS["kb_commit"]["inputSchema"]["properties"]["paths"]["description"]
    assert "KB-relative" in text, text
    assert "literal" in text and "pattern" in text, text


# -- worktree submit ---------------------------------------------------------------------


@pytest.fixture
def submit_world(tmp_path, monkeypatch):
    from pyrite.config import AuthConfig, KBConfig
    from pyrite.services.worktree_service import WorktreeService
    from tests._world import build_world
    from tests.auth_seed import seed_and_sign_in

    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))
    r = make_repo(tmp_path, "subfolder")
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name="nested", path=r.kb, kb_type="generic")],
        settings={"auth": AuthConfig(enabled=True)},
    )
    try:
        git(r.top, "add", "-A")
        git(r.top, "commit", "-q", "--allow-empty", "-m", "world")
        user = seed_and_sign_in(world.client, "alice", role="write")
        service = WorktreeService(world.config, world.db)
        wt = Path(service.ensure_worktree("nested", user["id"], "alice").worktree_path)
        wr = Repo(wt, wt / "kb", "kb/", wt / "outside", r.far)
        # The user's own staged change outside the KB: it stays staged.
        _plant_outside(wr, "staged")
        yield world, service, user, wr
    finally:
        world.close()


def _status(service, user) -> str:
    return service.get_worktree("nested", user["id"]).status


# A submission commits every change of the KB (no caller paths), so a caller
# name that names no change (no_change) cannot arise there.
SUBMIT_REASONS = [r for r in REASONS if r != "no_change"]


@pytest.mark.parametrize("regime", REGIMES)
@pytest.mark.parametrize("reason", SUBMIT_REASONS)
def test_a_refused_submit_commits_nothing(submit_world, reason, regime):
    world, service, user, wr = submit_world
    _plant(wr, reason, regime)
    before_head, before = head(wr.top), index_state(wr.top)

    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})

    assert resp.status_code == 400, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "VALIDATION_FAILED", detail
    assert detail["retryable"] is False
    assert f"{SKIPPED_AT[reason]} ({reason})" in detail["message"], detail
    # The refusal carries what was left out as data, not only as prose.
    assert detail["skipped"] == [{"path": SKIPPED_AT[reason], "reason": reason}], detail
    assert "committed to your branch" not in detail["message"]
    assert str(wr.top) not in detail["message"]
    # Nothing written: the branch, its index and its work tree as they were.
    assert head(wr.top) == before_head
    assert index_state(wr.top) == before
    assert _status(service, user) == "active"


@pytest.mark.control(reason="control: a submission with nothing left out was recorded before")
@pytest.mark.parametrize("regime", ["committed", "clean"])
def test_a_submit_with_nothing_left_out_is_recorded(submit_world, regime):
    world, service, user, wr = submit_world
    _plant(wr, None, "mixed" if regime == "committed" else "clean")
    before_head = head(wr.top)
    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["submitted"] is True
    assert _status(service, user) == "submitted"
    if regime == "committed":
        assert set(changed_in_head(wr.top)) == {"kb/a.md"}
    else:
        assert head(wr.top) == before_head


#: Names git's plain status quotes (non-ASCII, a quote, a backslash, a tab,
#: a newline): the submission must commit them like any other name.
SPECIAL_NAMES = ["café-ß.md", 'say "hi".md', "back\\slash.md", "tab\there.md", "new\nline.md"]


@pytest.mark.parametrize(
    "name", SPECIAL_NAMES, ids=["non-ascii", "quote", "backslash", "tab", "newline"]
)
def test_a_submit_commits_a_change_whatever_its_name(submit_world, name):
    """The submission is recorded on the commit's own judgement of the KB's
    changes: a change whose name git would quote is committed, never read as
    a clean tree."""
    world, service, user, wr = submit_world
    (wr.kb / name).write_text(ENTRY.format("special"))
    before_head = head(wr.top)
    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})
    assert resp.status_code == 200, resp.text
    assert _status(service, user) == "submitted"
    assert git(wr.top, "rev-parse", "HEAD^").strip() == before_head
    assert set(changed_in_head(wr.top)) == {"kb/" + name}


@pytest.mark.parametrize("name", SPECIAL_NAMES[:2], ids=["non-ascii", "quote"])
def test_a_submit_refuses_a_left_out_change_whatever_its_name(submit_world, name):
    world, service, user, wr = submit_world
    os.link(wr.far / "far.md", wr.kb / name)
    before_head, before = head(wr.top), index_state(wr.top)
    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})
    assert resp.status_code == 400, resp.text
    assert f"{name} (hard_link)" in resp.json()["detail"]["message"]
    assert (head(wr.top), index_state(wr.top)) == (before_head, before)
    assert _status(service, user) == "active"


def test_a_submit_whose_changes_cannot_be_listed_is_not_recorded(submit_world, monkeypatch):
    """A status git cannot give never reads as a clean tree: the submission
    is not recorded."""
    from pyrite.services.git_service import GitService

    world, service, user, wr = submit_world
    (wr.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    monkeypatch.setattr(GitService, "get_kb_prefix", staticmethod(lambda _path: None), raising=True)
    before_head = head(wr.top)
    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})
    assert resp.status_code == 500, resp.text
    assert resp.json()["detail"]["code"] == "STORAGE_ERROR"
    assert head(wr.top) == before_head
    assert _status(service, user) == "active"


def test_no_worktree_is_a_documented_not_found(submit_world):
    world, service, user, _wr = submit_world
    service.db._raw_conn.execute("DELETE FROM worktree WHERE user_id = ?", (user["id"],))
    service.db._raw_conn.commit()
    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["code"] == "NOT_FOUND", resp.json()


def test_the_nested_repository_advice_is_true_for_a_folder(submit_world):
    """A nested repository is not a link: the refusal's advice for it does
    not tell the user to replace a link."""
    world, _service, _user, wr = submit_world
    _plant(wr, "nested_repository", "mixed")
    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})
    message = resp.json()["detail"]["message"]
    assert "inner (nested_repository)" in message
    assert "link" not in message.lower(), message


def test_a_lock_with_skips_present_still_commits_nothing_and_names_the_skips(submit_world):
    """Another commit holds the index and a change would be left out: the
    submit is refused for the change left out, before git is asked to write,
    and nothing is written."""
    world, service, user, wr = submit_world
    _plant(wr, "hard_link", "mixed")
    lock = Path(git(wr.top, "rev-parse", "--git-path", "index.lock").strip())
    lock = lock if lock.is_absolute() else wr.top / lock
    lock.write_text("")
    before_head, before = head(wr.top), index_state(wr.top)
    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})
    assert resp.status_code == 400, resp.text
    assert "hard.md (hard_link)" in resp.json()["detail"]["message"]
    assert (head(wr.top), index_state(wr.top)) == (before_head, before)
    assert lock.read_text() == ""
    assert _status(service, user) == "active"


@pytest.mark.control(reason="control: a commit failure with nothing left out was STORAGE_ERROR")
def test_a_lock_without_skips_names_the_commit_failure(submit_world):
    world, service, user, wr = submit_world
    _plant(wr, None, "mixed")
    lock = Path(git(wr.top, "rev-parse", "--git-path", "index.lock").strip())
    lock = lock if lock.is_absolute() else wr.top / lock
    lock.write_text("")
    before_head = head(wr.top)
    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})
    detail = resp.json()["detail"]
    assert resp.status_code == 500, resp.text
    assert detail["code"] == "STORAGE_ERROR", detail
    assert "(" not in detail["message"], detail  # no left-out listing
    assert head(wr.top) == before_head
    assert _status(service, user) == "active"


def test_an_all_or_nothing_commit_writes_nothing_when_a_change_would_be_left_out(submit_world):
    """Submit's commit: judged once, by the commit itself, before git is asked
    to stage anything, so no change made while the submit runs can slip
    between a judgement and the commit."""
    from pyrite.services.git_service import GitService

    _world, _service, _user, wr = submit_world
    _plant(wr, "hard_link", "mixed")
    before_head, before = head(wr.top), index_state(wr.top)
    ok, result = GitService.commit(wr.kb, "whole", all_or_nothing=True)
    assert ok is False, result
    assert _skips(result) == [("hard.md", "hard_link")]
    assert (head(wr.top), index_state(wr.top)) == (before_head, before)


# -- a tracked folder replaced by a file or a link git ignores --------------------------
#
# The tracked names under the folder are gone from the KB's files; their
# deletion goes in only with what took the folder's place. Git never lists an
# ignored replacement, so it is never committed, and neither is the deletion:
# each such name is left out, and the answer says so (``folder_replaced``).

REPLACEMENTS = ["ignored-file", "ignored-link"]


def _git_path(top: Path, name: str) -> Path:
    p = Path(git(top, "rev-parse", "--git-path", name).strip())
    return p if p.is_absolute() else top / p


def _replace_folder(r: Repo, replacement: str) -> None:
    """Commit ``d/x.md`` in the KB, then replace the folder ``d`` with a file
    or an in-KB link that git ignores (the repository's own exclude file, so
    no tracked change is made)."""
    (r.kb / "d").mkdir()
    (r.kb / "d" / "x.md").write_text(ENTRY.format("d"))
    git(r.top, "add", "kb/d")
    git(r.top, "commit", "-q", "-m", "a folder", "--", "kb/d")
    exclude = _git_path(r.top, "info/exclude")
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a") as f:
        f.write("/kb/d\n")
    shutil.rmtree(r.kb / "d")
    if replacement == "ignored-file":
        (r.kb / "d").write_text("a file where the folder was\n")
    else:
        os.symlink("a.md", r.kb / "d")
    # The premise, read with git: the deletion is listed, the replacement is not.
    assert git(r.top, "status", "--porcelain", "--", "kb/d") == " D kb/d/x.md\n"


def _in_head(top: Path, name: str) -> bool:
    return bool(git(top, "ls-tree", "--name-only", "HEAD", "--", name).strip())


@pytest.mark.parametrize("surface", ["cli", "rest", "mcp"])
@pytest.mark.parametrize("regime", REGIMES)
@pytest.mark.parametrize("replacement", REPLACEMENTS)
def test_a_folder_replaced_by_an_ignored_name_is_reported_left_out(
    commit_world, surface, regime, replacement
):
    world, r = commit_world
    _replace_folder(r, replacement)
    _plant(r, None, regime)
    before_head = head(r.top)

    code, answer = _commit_on(world, surface, None)

    assert _skips(answer) == [("d/x.md", "folder_replaced")], answer
    assert _in_head(r.top, "kb/d/x.md"), "the tracked name stays committed"
    if regime == "mixed":
        assert (answer["success"], answer["files"]) == (True, ["a.md"]), answer
        if surface == "cli":
            assert (code, answer["outcome"]) == (PARTIAL, "partial"), answer
    else:
        assert (answer["success"], answer["error"]) == (False, "No changes to commit")
        assert "error_code" not in answer, answer
        assert head(r.top) == before_head
        if surface == "cli":
            assert (code, answer["outcome"]) == (NOTHING, "nothing"), answer


@pytest.mark.parametrize("regime", REGIMES)
@pytest.mark.parametrize("replacement", REPLACEMENTS)
def test_a_submit_with_a_folder_replaced_by_an_ignored_name_is_refused(
    submit_world, regime, replacement
):
    world, service, user, wr = submit_world
    _replace_folder(wr, replacement)
    _plant(wr, None, regime)
    before_head, before = head(wr.top), index_state(wr.top)

    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})

    assert resp.status_code == 400, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "VALIDATION_FAILED", detail
    assert detail["skipped"] == [{"path": "d/x.md", "reason": "folder_replaced"}], detail
    assert "d/x.md (folder_replaced)" in detail["message"], detail
    assert (head(wr.top), index_state(wr.top)) == (before_head, before)
    assert _status(service, user) == "active"


@pytest.mark.control(reason="control: a replacement that is committed takes the deletion with it")
def test_a_folder_replaced_by_a_committed_file_is_not_left_out(commit_world):
    world, r = commit_world
    (r.kb / "d").mkdir()
    (r.kb / "d" / "x.md").write_text(ENTRY.format("d"))
    git(r.top, "add", "kb/d")
    git(r.top, "commit", "-q", "-m", "a folder", "--", "kb/d")
    shutil.rmtree(r.kb / "d")
    (r.kb / "d").write_text("a file where the folder was\n")

    _code, answer = _commit_on(world, "rest", None)

    assert (answer["success"], answer["skipped"]) == (True, []), answer
    assert not _in_head(r.top, "kb/d/x.md")
    assert _in_head(r.top, "kb/d")


@pytest.mark.parametrize("surface", ["service", "cli", "rest", "mcp"])
def test_a_name_under_a_replaced_folder_named_alone_is_reported_left_out(commit_world, surface):
    """Named in paths without what took the folder's place, the deletion
    cannot go in: it is left out, and said so, not answered done."""
    from pyrite.services.git_service import GitService

    world, r = commit_world
    (r.kb / "d").mkdir()
    (r.kb / "d" / "x.md").write_text(ENTRY.format("d"))
    git(r.top, "add", "kb/d")
    git(r.top, "commit", "-q", "-m", "a folder", "--", "kb/d")
    shutil.rmtree(r.kb / "d")
    (r.kb / "d").write_text("a file where the folder was\n")
    if surface == "service":
        _ok, answer = GitService.commit(r.kb, "named", paths=["d/x.md"])
    else:
        _code, answer = _commit_on(world, surface, ["d/x.md"])
    assert _skips(answer) == [("d/x.md", "folder_replaced")], answer
    assert _in_head(r.top, "kb/d/x.md")


# -- a path inside a nested repository ---------------------------------------------------


@pytest.mark.parametrize(
    "paths",
    [["inner/f.md"], ["inner/f.md", "inner/g.md"], ["inner", "inner/f.md"]],
    ids=["one-inside", "two-inside", "name-and-inside"],
)
@pytest.mark.parametrize("surface", ["service", "cli", "rest", "mcp"])
def test_a_path_inside_a_nested_repository_names_the_repository_once(commit_world, surface, paths):
    from pyrite.services.git_service import GitService

    world, r = commit_world
    _plant(r, "nested_repository", "only-skips")
    if surface == "service":
        _ok, answer = GitService.commit(r.kb, "inside", paths=paths)
    else:
        _code, answer = _commit_on(world, surface, paths)
    assert _skips(answer) == [("inner", "nested_repository")], answer


# -- a commit failure is told apart from nothing to do by its code ----------------------


def _lock_index(r: Repo) -> None:
    _git_path(r.top, "index.lock").write_text("")


def _corrupt_index(r: Repo) -> None:
    """``git status`` itself fails: the index is not an index."""
    _git_path(r.top, "index").write_bytes(b"not an index\n")
    assert _git_rc(r.top, "status", "--porcelain") != 0


def _git_rc(top: Path, *args: str) -> int:
    return subprocess.run(
        ["git", *args], cwd=top, env=_env(), capture_output=True, timeout=60
    ).returncode


FAILURES = {"index-locked": _lock_index, "status-fails": _corrupt_index}


@pytest.mark.parametrize("surface", ["rest", "mcp"])
@pytest.mark.parametrize("failure", list(FAILURES))
def test_a_commit_failure_carries_its_code_apart_from_nothing_to_do(commit_world, surface, failure):
    world, r = commit_world
    _plant(r, None, "mixed")
    FAILURES[failure](r)
    before_head = head(r.top)

    _code, answer = _commit_on(world, surface, None)

    assert answer["success"] is False, answer
    assert answer["error_code"] == "COMMIT_FAILED", answer
    assert answer["error"] != "No changes to commit"
    assert str(r.top) not in answer["error"]
    assert head(r.top) == before_head


@pytest.mark.control(reason="control: the CLI already raised COMMIT_FAILED for these")
@pytest.mark.parametrize("failure", list(FAILURES))
def test_a_commit_failure_on_the_cli_is_commit_failed(commit_world, failure):
    world, r = commit_world
    _plant(r, None, "mixed")
    FAILURES[failure](r)
    code, answer = _commit_on(world, "cli", None)
    assert (code, answer["outcome"], answer["error_code"]) == (REFUSED, "error", "COMMIT_FAILED")


@pytest.mark.control(reason="control: a failed listing was already not recorded (STORAGE_ERROR)")
def test_a_submit_whose_git_status_fails_is_not_recorded(submit_world):
    """``git status`` itself fails (not the KB-prefix read the unlistable-tree
    test forces): the submission is refused, nothing is recorded or
    committed."""
    world, service, user, wr = submit_world
    (wr.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    _corrupt_index(wr)
    before_head = head(wr.top)
    before_index = _git_path(wr.top, "index").read_bytes()

    resp = world.client.post("/api/worktree/submit", json={"kb": "nested"})

    assert resp.status_code == 500, resp.text
    assert resp.json()["detail"]["code"] == "STORAGE_ERROR"
    assert head(wr.top) == before_head
    assert _git_path(wr.top, "index").read_bytes() == before_index
    assert _status(service, user) == "active"


def test_each_skip_reason_has_advice_true_for_it():
    """The submit refusal tells the user what to do for every reason the
    commit answers, and the advice for a folder or a replaced folder does
    not tell them to replace a link."""
    from pyrite.services.worktree_service import _LEFT_OUT_ADVICE

    submit_reasons = set(SUBMIT_REASONS) | {"not_a_file", "folder_replaced"}
    assert submit_reasons <= set(_LEFT_OUT_ADVICE), sorted(submit_reasons - set(_LEFT_OUT_ADVICE))
    for reason in ("not_a_file", "nested_repository", "folder_replaced"):
        assert "link" not in _LEFT_OUT_ADVICE[reason], (reason, _LEFT_OUT_ADVICE[reason])
