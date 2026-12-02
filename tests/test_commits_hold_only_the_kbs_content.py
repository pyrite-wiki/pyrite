"""Every commit Pyrite makes holds only the KB's own content (ADR-0052 N1, N4).

The property, judged on every surface that commits (CLI ``kb commit``, MCP
``kb_commit``, REST commit, REST publish, worktree submit), all of which reach
``GitService.commit``:

* the commit holds only paths under the KB's prefix, each a regular file with
  one name read inside the KB root, or an in-KB link whose stored target is
  relative and resolves inside the root (an alias);
* anything else under the KB (a link out of the KB, a link with an absolute
  target, a file with a second hard link, something that is not a file) is
  left uncommitted, as it was, and reported in ``skipped`` (KB-relative path
  and reason);
* the operator's index outside the KB is left exactly as it was, staged or
  not;
* the answer names paths relative to the KB;
* a caller path that leaves the KB refuses the whole call (``OUTSIDE_KB_ROOT``)
  and nothing is staged or committed.

Expected values are written by hand from the property and read back with git
itself (``diff-tree``, ``ls-files -s``, ``status``), never with the code under
test.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from pyrite.exceptions import ValidationError
from pyrite.services.git_service import GitService
from tests.test_worktree_service import _clean_git_env

# -- git, read as a reference tool ------------------------------------------------------


def _env() -> dict[str, str]:
    env = _clean_git_env()
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def git(cwd: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(
        ["git", *args], cwd=cwd, env=_env(), capture_output=True, text=True, timeout=60
    )
    if check and r.returncode:
        raise AssertionError(f"git {args}: {r.stderr}")
    return r.stdout


def head(top: Path) -> str:
    return git(top, "rev-parse", "HEAD").strip()


def changed_in_head(top: Path) -> dict[str, tuple[str, str]]:
    """{repo-relative path: (new mode, status)} of the last commit, no renames."""
    out = git(top, "diff-tree", "-r", "-z", "--no-renames", "--root", "HEAD")
    parts = out.split("\0")
    if parts and parts[0] and not parts[0].startswith(":"):
        parts = parts[1:]  # the commit id line diff-tree prints first
    found = {}
    for meta, path in zip(parts[::2], parts[1::2], strict=False):
        if not meta:
            continue
        _old, new_mode, _a, _b, status = meta[1:].split(" ")
        found[path] = (new_mode, status)
    return found


def blob(top: Path, rev_path: str) -> bytes:
    r = subprocess.run(
        ["git", "cat-file", "blob", rev_path], cwd=top, env=_env(), capture_output=True, timeout=60
    )
    assert r.returncode == 0, r.stderr
    return r.stdout


def index_state(top: Path) -> tuple[str, str]:
    """The whole index (stage entries) and the whole status, byte for byte."""
    return (
        git(top, "ls-files", "-s", "-z"),
        git(top, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"),
    )


def outside_state(top: Path, prefix: str) -> tuple[list[str], list[str]]:
    """The index entries and status entries of paths outside ``prefix``."""
    stage = [e for e in git(top, "ls-files", "-s", "-z").split("\0") if e and not _under(e, prefix)]
    status = [
        e
        for e in git(
            top, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"
        ).split("\0")
        if e and not e[3:].startswith(prefix)
    ]
    return stage, status


def _under(stage_entry: str, prefix: str) -> bool:
    return stage_entry.split("\t", 1)[1].startswith(prefix)


# -- three KB layouts ------------------------------------------------------------------


@dataclass
class Repo:
    top: Path  # the work tree the KB is in
    kb: Path  # the KB root
    prefix: str  # the KB's prefix in the repository ("" at the root)
    outside: Path | None  # a folder of the repository outside the KB (None at the root)
    far: Path  # a folder outside the repository: link targets


ENTRY = "---\nid: {0}\ntype: note\ntitle: {0}\n---\nbody of {0}\n"
BASE_KB = ("a.md", "gone.md", "t.md", "ren.md", "out.md")


def _init(path: Path) -> None:
    git(path, "init", "-q", "--initial-branch=main")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "t")
    git(path, "config", "commit.gpgsign", "false")


def make_repo(tmp: Path, layout: str) -> Repo:
    far = tmp / "far"
    (far / "dir").mkdir(parents=True)
    (far / "far.md").write_text("outside bytes\n")
    (far / "dir" / "s.md").write_text("outside folder bytes\n")
    top = tmp / "repo"
    top.mkdir()
    _init(top)
    kb = top if layout == "root" else top / "kb"
    kb.mkdir(exist_ok=True)
    for name in BASE_KB:
        (kb / name).write_text(ENTRY.format(name[:-3]))
    outside = None
    if layout != "root":
        outside = top / "outside"
        outside.mkdir()
        (outside / "o.md").write_text("outside tracked\n")
        (top / "other-kb").mkdir()
        (top / "other-kb" / "x.md").write_text("another KB\n")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "base")
    if layout == "worktree":
        wt = tmp / "wt"
        git(top, "worktree", "add", "-q", "-b", "user/alice", str(wt))
        return Repo(wt, wt / "kb", "kb/", wt / "outside", far)
    return Repo(top, kb, "" if layout == "root" else "kb/", outside, far)


# -- eleven kinds of work-tree entry under the KB --------------------------------------

#: kind -> (what it plants, committed {kb path: mode or None for a deletion},
#: skipped {kb path: reason}).
Committed = dict[str, str | None]


def _plant(r: Repo, kind: str) -> None:
    kb, far = r.kb, r.far
    if kind == "modified":
        (kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    elif kind == "untracked":
        (kb / "sub").mkdir()
        (kb / "sub" / "new.md").write_text(ENTRY.format("new"))
    elif kind == "deleted":
        (kb / "gone.md").unlink()
    elif kind == "typechange_link":
        (kb / "t.md").unlink()
        os.symlink(os.path.relpath(far / "far.md", kb), kb / "t.md")
    elif kind == "link_out":
        os.symlink(far / "far.md", kb / "lo.md")
    elif kind == "linked_folder_out":
        os.symlink(far / "dir", kb / "linked")
    elif kind == "hard_link":
        os.link(far / "far.md", kb / "hard.md")
    elif kind == "alias":
        os.symlink("a.md", kb / "al.md")
    elif kind == "abs_alias":
        os.symlink(kb / "a.md", kb / "abs.md")
    elif kind == "rename_inside":
        (kb / "ren.md").rename(kb / "ren2.md")
    elif kind == "rename_across":
        if r.outside is None:
            shutil.move(kb / "out.md", far / "out.md")
        else:
            git(r.top, "mv", f"{r.prefix}out.md", "outside/out.md")
    else:  # pragma: no cover
        raise AssertionError(kind)


EXPECTED: dict[str, tuple[Committed, dict[str, str]]] = {
    "modified": ({"a.md": "100644"}, {}),
    "untracked": ({"sub/new.md": "100644"}, {}),
    "deleted": ({"gone.md": None}, {}),
    "typechange_link": ({}, {"t.md": "link_out"}),
    "link_out": ({}, {"lo.md": "link_out"}),
    "linked_folder_out": ({}, {"linked": "link_out"}),
    "hard_link": ({}, {"hard.md": "hard_link"}),
    "alias": ({"al.md": "120000"}, {}),
    "abs_alias": ({}, {"abs.md": "link_absolute"}),
    "rename_inside": ({"ren.md": None, "ren2.md": "100644"}, {}),
    "rename_across": ({"out.md": None}, {}),
}
KINDS = sorted(EXPECTED)

OUTSIDE_STATES = ["unstaged", "staged", "untracked", "sibling_kb"]


def _plant_outside(r: Repo, state: str) -> None:
    assert r.outside is not None
    if state == "unstaged":
        (r.outside / "o.md").write_text("outside, changed\n")
    elif state == "staged":
        (r.outside / "o.md").write_text("outside, changed and staged\n")
        git(r.top, "add", "outside/o.md")
    elif state == "untracked":
        (r.outside / "u.md").write_text("outside, untracked\n")
    elif state == "sibling_kb":
        (r.top / "other-kb" / "x.md").write_text("another KB, changed\n")
        (r.top / "other-kb" / "new.md").write_text("another KB, new\n")
    else:  # pragma: no cover
        raise AssertionError(state)


def assert_commit_holds(
    r: Repo,
    before_head: str,
    committed: Committed,
    *,
    alias_targets: dict[str, bytes] | None = None,
) -> None:
    """The last commit changes exactly ``committed`` (KB-relative), each with
    the expected mode; an alias's blob is its relative target."""
    if not committed:
        assert head(r.top) == before_head, "a commit was made with nothing to commit"
        return
    assert git(r.top, "rev-parse", "HEAD^").strip() == before_head
    got = changed_in_head(r.top)
    want = {r.prefix + p: mode for p, mode in committed.items()}
    assert set(got) == set(want), f"commit holds {sorted(got)}, expected {sorted(want)}"
    for path, mode in want.items():
        if mode is None:
            assert got[path][1] == "D", (path, got[path])
        else:
            assert got[path][0] == mode, (path, got[path])
    for kb_path, target in (alias_targets or {}).items():
        assert blob(r.top, f"HEAD:{r.prefix}{kb_path}") == target


def _cases():
    for kind in KINDS:
        yield pytest.param("root", kind, None, id=f"root-{kind}")
        for layout in ("subfolder", "worktree"):
            for state in OUTSIDE_STATES:
                yield pytest.param(layout, kind, state, id=f"{layout}-{kind}-{state}")


@pytest.mark.parametrize(("layout", "kind", "state"), list(_cases()))
def test_a_commit_holds_only_the_kbs_content(tmp_path, layout, kind, state):
    r = make_repo(tmp_path, layout)
    if state is not None:
        _plant_outside(r, state)
    _plant(r, kind)
    committed, skipped = EXPECTED[kind]
    before_head = head(r.top)
    before_outside = outside_state(r.top, r.prefix)
    skipped_status = {
        p: git(r.top, "status", "--porcelain=v1", "-z", "--", f"{r.prefix}{p}") for p in skipped
    }

    ok, result = GitService.commit(r.kb, "commit the KB")

    assert outside_state(r.top, r.prefix) == before_outside, "the index outside the KB changed"
    for p, status in skipped_status.items():
        assert git(r.top, "status", "--porcelain=v1", "-z", "--", f"{r.prefix}{p}") == status
    assert sorted((s["path"], s["reason"]) for s in result["skipped"]) == sorted(skipped.items())
    if committed:
        assert ok, result
        assert sorted(result["files"]) == sorted(committed)
        assert result["files_changed"] == len(committed)
    else:
        assert not ok
        assert result["error"] == "No changes to commit"
    assert_commit_holds(
        r, before_head, committed, alias_targets={"al.md": b"a.md"} if kind == "alias" else None
    )


@pytest.mark.parametrize("layout", ["root", "subfolder", "worktree"])
def test_every_kind_at_once_commits_the_kbs_part_and_reports_the_rest(tmp_path, layout):
    r = make_repo(tmp_path, layout)
    if r.outside is not None:
        _plant_outside(r, "staged")
        _plant_outside(r, "untracked")
    for kind in KINDS:
        _plant(r, kind)
    committed: Committed = {}
    skipped: dict[str, str] = {}
    for c, s in EXPECTED.values():
        committed |= c
        skipped |= s
    before_head = head(r.top)
    before_outside = outside_state(r.top, r.prefix)

    ok, result = GitService.commit(r.kb, "commit the KB")

    assert ok, result
    assert outside_state(r.top, r.prefix) == before_outside
    assert sorted(result["files"]) == sorted(committed)
    assert sorted((s["path"], s["reason"]) for s in result["skipped"]) == sorted(skipped.items())
    assert_commit_holds(r, before_head, committed, alias_targets={"al.md": b"a.md"})
    # What was skipped is still there, as it was, and uncommitted.
    assert os.path.islink(r.kb / "lo.md") and os.path.islink(r.kb / "t.md")
    assert os.stat(r.kb / "hard.md").st_nlink == 2


_COMMITTED_WITH_IT = "control: a replacement that is committed takes the deletion with it"


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param("in-kb-link", marks=pytest.mark.control(reason=_COMMITTED_WITH_IT)),
        "link-out",
        pytest.param("file", marks=pytest.mark.control(reason=_COMMITTED_WITH_IT)),
    ],
)
def test_a_folder_replaced_by_a_link_or_a_file(tmp_path, replacement):
    """A tracked folder replaced by a link or a file: its tracked file is gone
    from the KB's files, so its deletion goes in exactly when what replaced
    the folder does (an alias or a file); a link out stays out and the
    tracked file stays tracked."""
    r = make_repo(tmp_path, "subfolder")
    for folder in ("d", "e"):
        (r.kb / folder).mkdir()
        (r.kb / folder / "x.md").write_text(ENTRY.format(folder))
    git(r.top, "add", "kb/d", "kb/e")
    git(r.top, "commit", "-q", "-m", "two folders")
    shutil.rmtree(r.kb / "d")
    if replacement == "in-kb-link":
        os.symlink("e", r.kb / "d")
    elif replacement == "link-out":
        os.symlink(r.far / "dir", r.kb / "d")
    else:
        (r.kb / "d").write_text("a file where the folder was\n")
    before_head = head(r.top)
    ok, result = GitService.commit(r.kb, "replaced folder")
    skipped = [(s["path"], s["reason"]) for s in result["skipped"]]
    if replacement == "link-out":
        # The link out is left out, so the deletion that would go with it is
        # too, and the answer names both.
        assert (ok, result["error"]) == (False, "No changes to commit")
        assert skipped == [("d", "link_out"), ("d/x.md", "folder_replaced")]
        assert head(r.top) == before_head
        return
    assert ok, result
    assert skipped == []
    mode = "120000" if replacement == "in-kb-link" else "100644"
    assert_commit_holds(
        r,
        before_head,
        {"d": mode, "d/x.md": None},
        alias_targets={"d": b"e"} if replacement == "in-kb-link" else None,
    )


def test_a_name_under_a_linked_folder_out_is_never_read_through_the_link(tmp_path):
    """The tracked file's removal hand-staged, its folder replaced by a link
    out of the KB: the commit holds only the other change; nothing is read
    through the link, and the operator's staged removal stays staged."""
    r = make_repo(tmp_path, "subfolder")
    (r.kb / "d").mkdir()
    (r.kb / "d" / "s.md").write_text(ENTRY.format("d"))
    git(r.top, "add", "kb/d")
    git(r.top, "commit", "-q", "-m", "a folder")
    git(r.top, "rm", "-q", "--cached", "kb/d/s.md")
    shutil.rmtree(r.kb / "d")
    os.symlink(r.far / "dir", r.kb / "d")  # far/dir holds an s.md too
    (r.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    before_head = head(r.top)
    ok, result = GitService.commit(r.kb, "beside a link out")
    assert ok, result
    assert result["files"] == ["a.md"]
    # The hand-staged removal stays uncommitted: it is reported, not dropped.
    assert [(s["path"], s["reason"]) for s in result["skipped"]] == [
        ("d", "link_out"),
        ("d/s.md", "folder_replaced"),
    ]
    assert_commit_holds(r, before_head, {"a.md": "100644"})
    assert git(r.top, "diff", "--cached", "--name-status") == "D\tkb/d/s.md\n"


def test_a_nested_repository_is_skipped_as_one(tmp_path):
    r = make_repo(tmp_path, "subfolder")
    (r.kb / "inner").mkdir()
    _init(r.kb / "inner")
    (r.kb / "inner" / "f.md").write_text("inner\n")
    before_head = head(r.top)
    ok, result = GitService.commit(r.kb, "nested")
    assert (ok, result["error"]) == (False, "No changes to commit")
    assert [(s["path"], s["reason"]) for s in result["skipped"]] == [("inner", "nested_repository")]
    assert head(r.top) == before_head


def test_a_hand_staged_outside_file_stays_staged_and_out_of_the_commit(tmp_path):
    """The groom's red case: kb_commit on a KB in a subfolder while the
    operator has a file outside the KB staged."""
    r = make_repo(tmp_path, "subfolder")
    _plant_outside(r, "staged")
    staged_before = git(r.top, "ls-files", "-s", "--", "outside/o.md")
    (r.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    before_head = head(r.top)

    ok, result = GitService.commit(r.kb, "commit the KB")

    assert ok, result
    assert_commit_holds(r, before_head, {"a.md": "100644"})
    assert git(r.top, "ls-files", "-s", "--", "outside/o.md") == staged_before
    assert git(r.top, "diff", "--cached", "--name-only") == "outside/o.md\n"
    assert result["files"] == ["a.md"]


# -- names -----------------------------------------------------------------------------

NAMES = ["with space.md", "non-ascii-éß.md", "new\nline.md"]


@pytest.mark.parametrize("name", NAMES, ids=["space", "non-ascii", "newline"])
def test_names_come_back_as_written_kb_relative(tmp_path, name):
    r = make_repo(tmp_path, "subfolder")
    (r.kb / name).write_text(ENTRY.format("n"))
    before_head = head(r.top)
    ok, result = GitService.commit(r.kb, "names")
    assert ok, result
    assert result["files"] == [name]
    assert_commit_holds(r, before_head, {name: "100644"})


def test_a_name_is_a_name_never_a_pattern(tmp_path):
    """A deleted file named ``star*.md`` commits its deletion alone:
    ``starX.md`` beside it, which the name would match as a pattern, stays
    untracked and unstaged."""
    r = make_repo(tmp_path, "subfolder")
    (r.kb / "star*.md").write_text(ENTRY.format("star"))
    git(r.top, "add", "--", ":(literal)kb/star*.md")
    git(r.top, "commit", "-q", "-m", "a starred name")
    (r.kb / "star*.md").unlink()
    (r.kb / "starX.md").write_text(ENTRY.format("x"))
    before_head = head(r.top)
    ok, result = GitService.commit(r.kb, "literal", paths=["star*.md"])
    assert ok, result
    assert result["files"] == ["star*.md"]
    assert_commit_holds(r, before_head, {"star*.md": None})
    assert git(r.top, "status", "--porcelain=v1", "--", "kb/starX.md") == "?? kb/starX.md\n"


# -- caller paths ----------------------------------------------------------------------


def _caller_world(tmp_path) -> Repo:
    r = make_repo(tmp_path, "subfolder")
    _plant_outside(r, "staged")
    (r.kb / "notes").mkdir()
    (r.kb / "notes" / "n.md").write_text(ENTRY.format("n"))
    (r.kb / "other.md").write_text(ENTRY.format("other"))
    os.symlink(r.far / "far.md", r.kb / "lo.md")
    os.symlink(r.far / "dir", r.kb / "linked")
    return r


@pytest.mark.parametrize(
    ("paths", "committed"),
    [
        (None, {"notes/n.md": "100644", "other.md": "100644"}),
        ([], {"notes/n.md": "100644", "other.md": "100644"}),
        (["other.md"], {"other.md": "100644"}),
        (["notes"], {"notes/n.md": "100644"}),
        (["./notes/"], {"notes/n.md": "100644"}),
        (["."], {"notes/n.md": "100644", "other.md": "100644"}),
        (["./"], {"notes/n.md": "100644", "other.md": "100644"}),
    ],
    ids=[
        "absent",
        "empty-list",
        "kb-relative-file",
        "kb-relative-folder",
        "dotted-folder",
        "dot",
        "dot-slash",
    ],
)
def test_caller_paths_inside_the_kb_commit_only_what_they_name(tmp_path, paths, committed):
    r = _caller_world(tmp_path)
    before_head = head(r.top)
    before_outside = outside_state(r.top, r.prefix)
    ok, result = GitService.commit(r.kb, "named", paths=paths)
    assert ok, result
    assert sorted(result["files"]) == sorted(committed)
    assert_commit_holds(r, before_head, committed)
    assert outside_state(r.top, r.prefix) == before_outside


@pytest.mark.parametrize(
    "path",
    ["../outside/o.md", "{kb}/other.md", "linked/s.md", "lo.md", "notes/../../outside/o.md"],
    ids=["dotdot", "absolute", "through-linked-folder", "a-link-out", "dotdot-inside"],
)
def test_a_caller_path_that_leaves_the_kb_refuses_the_whole_call(tmp_path, path):
    r = _caller_world(tmp_path)
    path = path.format(kb=r.kb)
    before_head = head(r.top)
    before = index_state(r.top)
    ok, result = GitService.commit(r.kb, "named", paths=["other.md", path])
    assert not ok
    assert result["error_code"] == "OUTSIDE_KB_ROOT"
    assert str(r.kb) not in result["error"] and str(r.far) not in result["error"]
    assert head(r.top) == before_head
    assert index_state(r.top) == before, "a refused call staged something"
    if path.startswith("/"):
        # True for this input: the name is not refused for leaving the KB.
        assert "relative to the KB" in result["error"] and "leaves" not in result["error"]
    else:
        assert "leaves the KB's folder" in result["error"]


@pytest.mark.parametrize(
    ("paths", "committed", "no_change"),
    [
        (["*.md"], {}, ["*.md"]),
        (["other.md", "missing.md"], {"other.md": "100644"}, ["missing.md"]),
        (["notes", "./absent/"], {"notes/n.md": "100644"}, ["absent"]),
    ],
    ids=["glob-names-nothing", "one-of-two", "folder-and-absent-folder"],
)
def test_a_caller_path_that_names_no_change_is_reported(tmp_path, paths, committed, no_change):
    """Names are literal: a name that names no changed file (a glob such as
    ``*.md`` among them) is answered in ``skipped`` as ``no_change``."""
    r = _caller_world(tmp_path)
    before_head = head(r.top)
    ok, result = GitService.commit(r.kb, "named", paths=paths)
    assert ok is bool(committed), result
    if not committed:
        assert result["error"] == "No changes to commit"
    assert [(s["path"], s["reason"]) for s in result["skipped"]] == [
        (n, "no_change") for n in no_change
    ]
    assert_commit_holds(r, before_head, committed)


# -- regimes ---------------------------------------------------------------------------


def test_nothing_to_commit_changes_nothing(tmp_path):
    r = make_repo(tmp_path, "subfolder")
    _plant_outside(r, "staged")
    before_head, before = head(r.top), index_state(r.top)
    ok, result = GitService.commit(r.kb, "nothing")
    assert (ok, result["error"], result["skipped"]) == (False, "No changes to commit", [])
    assert (head(r.top), index_state(r.top)) == (before_head, before)


def test_every_entry_refused_makes_no_commit_and_answers_the_skipped_list(tmp_path):
    r = make_repo(tmp_path, "subfolder")
    os.symlink(r.far / "far.md", r.kb / "lo.md")
    os.link(r.far / "far.md", r.kb / "hard.md")
    before_head = head(r.top)
    ok, result = GitService.commit(r.kb, "refused")
    assert not ok and result["error"] == "No changes to commit"
    assert sorted((s["path"], s["reason"]) for s in result["skipped"]) == [
        ("hard.md", "hard_link"),
        ("lo.md", "link_out"),
    ]
    assert head(r.top) == before_head


def test_a_concurrent_commit_holding_the_index_lock_is_refused_and_loses_nothing(tmp_path):
    """git's own index.lock: the second writer answers a refusal; the change
    is still in the work tree and commits once the lock is gone."""
    r = make_repo(tmp_path, "subfolder")
    changed = ENTRY.format("a") + "changed\n"
    (r.kb / "a.md").write_text(changed)
    lock = Path(git(r.top, "rev-parse", "--git-path", "index.lock").strip())
    lock = lock if lock.is_absolute() else r.top / lock
    lock.write_text("")
    before_head = head(r.top)
    ok, result = GitService.commit(r.kb, "locked")
    assert not ok and result["error"] != "No changes to commit"
    assert head(r.top) == before_head
    assert (r.kb / "a.md").read_text() == changed
    lock.unlink()
    ok, result = GitService.commit(r.kb, "unlocked")
    assert ok and result["files"] == ["a.md"]


def _hook(r: Repo, marker: Path) -> None:
    hooks = Path(git(r.top, "rev-parse", "--git-path", "hooks").strip())
    hooks = hooks if hooks.is_absolute() else r.top / hooks
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "pre-commit"
    hook.write_text(f"#!/bin/sh\necho ran > '{marker}'\n")
    hook.chmod(0o755)


@pytest.mark.parametrize("run_hooks", [True, False], ids=["hooks-on-cli", "hooks-off-network"])
def test_hooks_run_only_for_the_operator_and_the_commit_holds_only_the_kb(tmp_path, run_hooks):
    r = make_repo(tmp_path, "subfolder")
    marker = tmp_path / "hook-ran"
    _hook(r, marker)
    _plant_outside(r, "staged")
    (r.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    before_head = head(r.top)
    ok, result = GitService.commit(r.kb, "hooks", run_hooks=run_hooks)
    assert ok, result
    assert marker.exists() is run_hooks
    assert_commit_holds(r, before_head, {"a.md": "100644"})


def _conflict(r: Repo) -> None:
    git(r.top, "checkout", "-q", "-b", "side")
    (r.outside / "o.md").write_text("side\n")
    git(r.top, "commit", "-q", "-am", "side")
    git(r.top, "checkout", "-q", "main")
    (r.outside / "o.md").write_text("main\n")
    git(r.top, "commit", "-q", "-am", "main")


@pytest.mark.parametrize("operation", ["merge", "rebase"])
def test_a_repository_mid_merge_or_mid_rebase_is_refused(tmp_path, operation):
    """Pyrite does not commit into the operator's unfinished merge or rebase:
    the answer is a refusal and the repository's state is as it was."""
    r = make_repo(tmp_path, "subfolder")
    _conflict(r)
    if operation == "merge":
        git(r.top, "merge", "side", check=False)
    else:
        git(r.top, "checkout", "-q", "side")
        git(r.top, "rebase", "main", check=False)
    (r.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    before_head, before = head(r.top), index_state(r.top)
    ok, result = GitService.commit(r.kb, "mid")
    assert not ok
    assert "in progress" in result["error"]
    assert (head(r.top), index_state(r.top)) == (before_head, before)


def test_the_tripwire_logs_a_commit_that_holds_what_was_not_accepted(tmp_path, caplog):
    """The check after the commit (log only): a path committed that the
    judgement did not accept, or a link where a regular file was accepted."""
    r = make_repo(tmp_path, "subfolder")
    os.symlink("a.md", r.kb / "al.md")
    git(r.top, "add", "kb/al.md")
    git(r.top, "commit", "-q", "-m", "a link")
    commit = head(r.top)
    with caplog.at_level("ERROR", logger="pyrite.services.git_service"):
        GitService._commit_tripwire(r.kb, commit, "kb/", {"al.md": ("link", False)})
    assert not caplog.records
    with caplog.at_level("ERROR", logger="pyrite.services.git_service"):
        GitService._commit_tripwire(r.kb, commit, "kb/", {"al.md": ("file", True)})
    assert len(caplog.records) == 1
    caplog.clear()
    with caplog.at_level("ERROR", logger="pyrite.services.git_service"):
        GitService._commit_tripwire(r.kb, commit, "kb/", {})
    assert len(caplog.records) == 1


def test_the_repositorys_own_diff_config_does_not_change_the_answer(tmp_path, caplog):
    """``files`` is read back from the commit: a repository that sets
    diff.relative or log.showSignature changes neither it nor the check."""
    r = make_repo(tmp_path, "subfolder")
    git(r.top, "config", "diff.relative", "true")
    git(r.top, "config", "log.showSignature", "true")
    (r.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    with caplog.at_level("ERROR", logger="pyrite.services.git_service"):
        ok, result = GitService.commit(r.kb, "with repo config")
    assert ok, result
    assert result["files"] == ["a.md"]
    assert not caplog.records


def test_a_symlinked_kb_root_commits_its_content(tmp_path):
    """The KB configured through a link to its folder (KBFiles.real_root)."""
    r = make_repo(tmp_path, "subfolder")
    alias_root = tmp_path / "kb-link"
    os.symlink(r.kb, alias_root)
    (r.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    before_head = head(r.top)
    ok, result = GitService.commit(alias_root, "via link")
    assert ok, result
    assert result["files"] == ["a.md"]
    assert_commit_holds(r, before_head, {"a.md": "100644"})


# -- every surface ---------------------------------------------------------------------

SURFACE_COMMITTED: Committed = {
    "a.md": "100644",
    "sub/new.md": "100644",
    "gone.md": None,
    "al.md": "120000",
}
SURFACE_SKIPPED = {"lo.md": "link_out", "hard.md": "hard_link", "abs.md": "link_absolute"}


def _surface_plant(r: Repo) -> None:
    _plant_outside(r, "staged")
    _plant_outside(r, "untracked")
    for kind in ("modified", "untracked", "deleted", "alias", "link_out", "hard_link", "abs_alias"):
        _plant(r, kind)


@pytest.fixture
def surface_world(tmp_path):
    from pyrite.config import KBConfig
    from tests._world import build_world

    r = make_repo(tmp_path, "subfolder")
    world = build_world(
        tmp_path / "world", kbs=[KBConfig(name="nested", path=r.kb, kb_type="generic")]
    )
    try:
        # Whatever the world wrote into the KB is committed first, by git.
        git(r.top, "add", "-A")
        git(r.top, "commit", "-q", "--allow-empty", "-m", "world")
        _surface_plant(r)
        yield world, r
    finally:
        world.close()


def _check_surface(r: Repo, before_head: str, before_outside, answer: dict | None) -> None:
    assert outside_state(r.top, r.prefix) == before_outside
    assert_commit_holds(r, before_head, SURFACE_COMMITTED, alias_targets={"al.md": b"a.md"})
    if answer is not None:
        assert sorted(answer["files"]) == sorted(SURFACE_COMMITTED)
        assert sorted((s["path"], s["reason"]) for s in answer["skipped"]) == sorted(
            SURFACE_SKIPPED.items()
        )


_UNCHANGED = "control: this surface's commit answer is unchanged; only the CLI's exit code moved"


@pytest.mark.parametrize(
    "surface",
    [
        "cli",
        pytest.param("mcp", marks=pytest.mark.control(reason=_UNCHANGED)),
        pytest.param("rest-commit", marks=pytest.mark.control(reason=_UNCHANGED)),
        pytest.param("rest-publish", marks=pytest.mark.control(reason=_UNCHANGED)),
    ],
)
def test_every_surface_commits_only_the_kbs_content(surface_world, surface):
    world, r = surface_world
    before_head = head(r.top)
    before_outside = outside_state(r.top, r.prefix)
    answer = None
    if surface == "cli":
        with world.pointed():
            out = world.cli("kb", "commit", "-k", "nested", "-m", "cli", "--format", "rich")
        # Committed with changes left out: partial (ADR-0046), exit 3.
        assert out.exit_code == 3, out.output
        assert str(r.top) not in out.output
        for path in SURFACE_COMMITTED:
            assert path in out.output, out.output
        for path, reason in SURFACE_SKIPPED.items():
            assert f"{path} ({reason})" in out.output, out.output
    elif surface == "mcp":
        answer = world.mcp("admin").tools["kb_commit"]["handler"](
            {"kb": "nested", "message": "mcp"}
        )
        assert answer.get("success"), answer
    elif surface == "rest-commit":
        resp = world.client.post("/api/kbs/nested/commit", json={"message": "rest"})
        assert resp.status_code == 200, resp.text
        answer = resp.json()
    else:
        resp = world.client.post("/api/kbs/nested/publish", json={"summary": "publish"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["commit_hash"] == head(r.top)
    _check_surface(r, before_head, before_outside, answer)


def test_the_cli_reports_a_change_it_left_out_and_keeps_a_refusals_code(surface_world):
    world, r = surface_world
    git(r.top, "add", "-A", "--", "kb")
    git(r.top, "commit", "-q", "-m", "everything committable, by hand")
    for name in ("lo.md", "hard.md", "abs.md", "al.md"):
        git(r.top, "rm", "-q", "--cached", "--ignore-unmatch", f"kb/{name}")
    git(r.top, "commit", "-q", "-m", "untrack the planted links")
    os.unlink(r.kb / "al.md")
    before_head = head(r.top)
    with world.pointed():
        out = world.cli("kb", "commit", "-k", "nested", "-m", "only skipped", "--format", "rich")
    # Changes left out and nothing committed: none of what was asked, exit 1.
    assert out.exit_code == 1, out.output
    assert "No changes to commit" in out.output
    for path, reason in SURFACE_SKIPPED.items():
        assert f"{path} ({reason})" in out.output, out.output
    with world.pointed():
        refused = world.cli("kb", "commit", "-k", "nested", "-m", "x", "-p", "../outside/o.md")
    assert refused.exit_code == 1, refused.output
    assert "OUTSIDE_KB_ROOT" in refused.output
    assert head(r.top) == before_head


@pytest.mark.parametrize("surface", ["mcp", "rest-commit"])
def test_network_caller_paths_leaving_the_kb_are_refused(surface_world, surface):
    world, r = surface_world
    before_head, before = head(r.top), index_state(r.top)
    paths = ["a.md", "../outside/o.md"]
    if surface == "mcp":
        answer = world.mcp("admin").tools["kb_commit"]["handler"](
            {"kb": "nested", "message": "m", "paths": paths}
        )
    else:
        answer = world.client.post(
            "/api/kbs/nested/commit", json={"message": "m", "paths": paths}
        ).json()
    assert answer.get("success") is False, answer
    assert answer["error_code"] == "OUTSIDE_KB_ROOT"
    assert (head(r.top), index_state(r.top)) == (before_head, before)


@pytest.mark.parametrize("repo_subpath", [True, False], ids=["repo_subpath", "nested-path"])
def test_worktree_submit_commits_only_the_users_kb(tmp_path, monkeypatch, repo_subpath):
    from pyrite.config import AuthConfig, KBConfig
    from pyrite.services.worktree_service import WorktreeService
    from tests._world import build_world
    from tests.auth_seed import seed_and_sign_in

    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))
    r = make_repo(tmp_path, "subfolder")
    extra = {"repo_subpath": "kb"} if repo_subpath else {}
    world = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name="nested", path=r.kb, kb_type="generic", **extra)],
        settings={"auth": AuthConfig(enabled=True)},
    )
    try:
        git(r.top, "add", "-A")
        git(r.top, "commit", "-q", "--allow-empty", "-m", "world")
        user = seed_and_sign_in(world.client, "alice", role="write")
        service = WorktreeService(world.config, world.db)
        info = service.ensure_worktree("nested", user["id"], "alice")
        wt = Path(info.worktree_path)
        wr = Repo(wt, wt / "kb", "kb/", wt / "outside", r.far)
        _surface_plant(wr)
        before_head = head(wt)
        before_outside = outside_state(wt, "kb/")
        before = index_state(wt)
        with pytest.raises(ValidationError) as refused:
            service.submit("nested", user["id"])
        # The submission holds every change of the KB or nothing: while a
        # change is left out nothing is committed or staged, and the refusal
        # says why.
        assert (head(wt), index_state(wt)) == (before_head, before)
        for path, reason in SURFACE_SKIPPED.items():
            assert f"{path} ({reason})" in str(refused.value)
        assert str(wt) not in str(refused.value)
        assert service.get_worktree("nested", user["id"]).status == "active"
        for name in SURFACE_SKIPPED:
            os.unlink(wr.kb / name)
        service.submit("nested", user["id"])
        assert service.get_worktree("nested", user["id"]).status == "submitted"
        _check_surface(wr, before_head, before_outside, None)
    finally:
        world.close()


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
        yield world, service, user, Repo(wt, wt / "kb", "kb/", wt / "outside", r.far)
    finally:
        world.close()


def test_submit_with_every_change_left_out_refuses_with_the_reasons(submit_world):
    _world, service, user, wr = submit_world
    os.link(wr.far / "far.md", wr.kb / "hard.md")
    before_head = head(wr.top)
    with pytest.raises(ValidationError) as refused:
        service.submit("nested", user["id"])
    assert "hard.md (hard_link)" in str(refused.value)
    assert head(wr.top) == before_head
    assert service.get_worktree("nested", user["id"]).status == "active"


def test_submit_refuses_when_the_users_kb_cannot_be_resolved(submit_world):
    """The KB gone from the config, the worktree row still there: submit
    refuses and commits nothing, never the worktree root in the KB's place."""
    from pyrite.exceptions import KBNotFoundError

    world, service, user, wr = submit_world
    _plant_outside(wr, "untracked")
    (wr.kb / "a.md").write_text(ENTRY.format("a") + "changed\n")
    assert world.config.remove_kb("nested")
    before_head, before = head(wr.top), index_state(wr.top)
    with pytest.raises(KBNotFoundError):
        service.submit("nested", user["id"])
    assert (head(wr.top), index_state(wr.top)) == (before_head, before)
    assert service.get_worktree("nested", user["id"]).status == "active"
