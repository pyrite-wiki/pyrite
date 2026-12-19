"""A version answer depends only on the entry's recorded versions.

What a caller learns from a version id, or from a recorded version's text,
depends only on the entry's recorded versions and their regular-file blobs
(ADR-0052 N1, N4):

- an id that matches none of the entry's recorded versions (or more than one
  of them) answers exactly as a missing one does, 404 ``NOT_FOUND``, and no
  git process runs for it: whether git knows the object is not learned;
- the one version read (``GitService.show``) serves only a regular-file blob
  (mode 100644 or 100755), never a link blob (its target string), a
  gitlink or a folder, for every caller: the versions route, attribution, and pending
  changes' ``previous_body``;
- a non-hex id is still ``INVALID_REF`` (400), refused before any lookup.

Medium tests: a real KB in a real git repository.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest
from pyrite.config import KBConfig
from pyrite.services.git_service import REFUSED, SERVABLE, UNKNOWN, GitService, _git_env
from pyrite.services.kb_service import KBService
from pyrite.services.version_service import VersionService
from tests._world import build_world

KB = "notes"
ENTRY = "entry-1"
PATH = "entry-1.md"
#: A link's target, named so that its appearance anywhere is visible.
LINK_TARGET = "/srv/outside-the-kb/link-target-canary"
#: The text of the file inside a folder at the entry's path.
IN_FOLDER = "Inside the folder"


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    env = {
        **_git_env(),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+00:00",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+00:00",
    }
    r = subprocess.run(
        ["git", *args], cwd=str(cwd), check=check, capture_output=True, text=True, env=env,
        timeout=120,
    )  # fmt: skip
    return r.stdout.strip()


def _entry(body: str) -> str:
    return f"---\nid: {ENTRY}\ntype: note\ntitle: One\n---\n\n{body}\n"


def _commit(kb: Path, message: str) -> str:
    _git(kb, "add", "-A", ".")
    _git(kb, "commit", "-q", "--allow-empty", "-m", message)
    return _git(kb, "rev-parse", "HEAD")


class World:
    """A KB that is its git repository's root, with entry ``entry-1``
    recorded at two commits (``v1``, ``v2``)."""

    def __init__(self, root: Path):
        self.root = root
        self.kb = root / "kb"
        self.kb.mkdir(parents=True)
        _git(self.kb, "init", "-q", "-b", "main")
        (self.kb / PATH).write_text(_entry("Version 1"))
        self.v1 = _commit(self.kb, "v1")
        (self.kb / PATH).write_text(_entry("Version 2"))
        self.v2 = _commit(self.kb, "v2")
        self.world = build_world(
            root / "world", kbs=[KBConfig(name=KB, path=self.kb, kb_type="generic")]
        )
        self.config = self.world.config
        self.db = self.world.db
        for c in (self.v1, self.v2):
            self.record(c)

    def record(self, commit: str, path: str = PATH) -> None:
        self.db.upsert_entry_version(
            entry_id=ENTRY,
            kb_name=KB,
            commit_hash=commit,
            author_name="t",
            author_email="t@example.com",
            commit_date="2026-01-01T00:00:00+00:00",
            file_path=path,
        )

    def get(self, version_id: str):
        r = self.world.client.get(f"/api/entries/{ENTRY}/versions/{version_id}", params={"kb": KB})
        return r.status_code, r.json()

    def close(self) -> None:
        self.world.close()

    def write_blob(self, data: bytes) -> str:
        """An object only git knows: a blob in the store, in no tree."""
        p = self.root / "outside.bin"
        p.write_bytes(data)
        return _git(self.kb, "hash-object", "-w", "--", str(p))


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path / "a")
    yield w
    w.close()


def _blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _blob_sharing_prefix(prefix: str) -> bytes:
    """Bytes whose blob id begins with `prefix` (found by search)."""
    i = 0
    while True:
        data = b"outside %d\n" % i
        if _blob_id(data).startswith(prefix):
            return data
        i += 1


@pytest.fixture
def git_runs(monkeypatch):
    """Every git process started while the fixture is active."""
    seen: list[list[str]] = []
    real = subprocess.run

    def spy(argv, *args, **kwargs):
        if list(argv)[:1] == ["git"]:
            seen.append(list(argv))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    return seen


# ---------------------------------------------------------------------------
# The id: 10 forms
# ---------------------------------------------------------------------------

#: form -> (status, code or None for a served answer)
ID_FORMS = {
    "full recorded": (200, None),
    "short recorded prefix": (200, None),
    "uppercase recorded": (200, None),
    "prefix of two recorded hashes": (404, "NOT_FOUND"),
    "prefix ambiguous in git, unique among recorded": (200, None),
    "annotated tag of a recorded commit": (404, "NOT_FOUND"),
    "a blob id": (404, "NOT_FOUND"),
    "missing id": (404, "NOT_FOUND"),
    "not hex": (400, "INVALID_REF"),
    "three characters": (400, "INVALID_REF"),
}


def _id_of(world: World, form: str) -> str:
    if form == "full recorded":
        return world.v1
    if form == "short recorded prefix":
        return world.v1[:7]
    if form == "uppercase recorded":
        return world.v1.upper()
    if form == "prefix of two recorded hashes":
        # Two recorded rows (ids no git object has) that share a prefix.
        world.record("abcd" + "1" * 36)
        world.record("abcd" + "2" * 36)
        return "abcd"
    if form == "prefix ambiguous in git, unique among recorded":
        world.write_blob(_blob_sharing_prefix(world.v1[:4]))
        assert _git(world.kb, "rev-parse", "--verify", "-q", world.v1[:4], check=False) == ""
        return world.v1[:4]
    if form == "annotated tag of a recorded commit":
        _git(world.kb, "tag", "-a", "t1", "-m", "t1", world.v1)
        return _git(world.kb, "rev-parse", "t1")
    if form == "a blob id":
        return world.write_blob(b"bytes outside the KB\n")
    if form == "missing id":
        return "0" * 40
    if form == "not hex":
        return "HEAD"
    if form == "three characters":
        return world.v1[:3]
    raise AssertionError(form)


#: Forms answered the same before this rule (the change must keep them).
_SAME_BEFORE = {
    "full recorded",
    "short recorded prefix",
    "uppercase recorded",
    "prefix of two recorded hashes",
    "missing id",
    "not hex",
    "three characters",
}


def _cases(forms, same_before, reason):
    return [
        pytest.param(
            f, id=f, marks=[pytest.mark.control(reason=reason)] if f in same_before else []
        )
        for f in forms
    ]


@pytest.mark.parametrize(
    "form", _cases(ID_FORMS, _SAME_BEFORE, "this id form answered the same before the rule")
)
def test_each_id_form_answers_by_the_recorded_versions_alone(world, form):
    status, code = ID_FORMS[form]
    got_status, body = world.get(_id_of(world, form))
    assert got_status == status, body
    if code is None:
        assert "Version 1" in body["content"]
    else:
        assert body["detail"]["code"] == code


@pytest.mark.parametrize(
    "form",
    [
        "prefix of two recorded hashes",
        "annotated tag of a recorded commit",
        "a blob id",
        "missing id",
        pytest.param(
            "not hex",
            marks=pytest.mark.control(reason="a non-hex id was refused before any git call"),
        ),
    ],
)
def test_no_git_process_runs_for_an_unrecorded_id(world, git_runs, form):
    version_id = _id_of(world, form)
    git_runs.clear()
    world.get(version_id)
    assert git_runs == []


def test_a_recorded_id_is_read_by_its_full_hash(world, git_runs):
    """One match among the recorded versions: git is handed that full hash,
    never the caller's spelling, and never asked to resolve it."""
    assert world.get(world.v1[:7])[0] == 200
    assert git_runs, "the recorded version was not read"
    assert not [a for a in git_runs if "rev-parse" in a and any(world.v1[:7] in x for x in a)]
    assert all(world.v1[:7] not in x or world.v1 in x for a in git_runs for x in a), git_runs


def test_an_id_git_knows_answers_as_one_it_does_not(tmp_path):
    """N4: two worlds that differ only in one object outside the KB (a blob in
    the store, in no tree); its id as the version id answers the same."""
    data = b"bytes outside the KB\n"
    answers = []
    for name, plant in (("a", False), ("b", True)):
        w = World(tmp_path / name)
        try:
            if plant:
                assert w.write_blob(data) == _blob_id(data)
            answers.append(w.get(_blob_id(data)))
        finally:
            w.close()
    assert answers[0] == answers[1]
    assert answers[0][0] == 404


def test_an_ambiguous_prefix_reads_nothing_from_the_service(world):
    world.record("abcd" + "1" * 36)
    world.record("abcd" + "2" * 36)
    svc = VersionService(world.config, world.db)
    assert svc.get_entry_at_version(ENTRY, KB, "abcd") is None
    assert world.db.recorded_version_hashes(ENTRY, KB, "abcd") == [
        "abcd" + "1" * 36,
        "abcd" + "2" * 36,
    ]
    assert world.db.recorded_version_hashes(ENTRY, KB, "abcd1") == ["abcd" + "1" * 36]
    assert world.db.recorded_version_hashes(ENTRY, KB, "abce") == []
    assert world.db.recorded_version_hashes("other", KB, "abcd") == []


# ---------------------------------------------------------------------------
# The tree entry at the version's path: 7 kinds
# ---------------------------------------------------------------------------


def _make(world: World, kind: str) -> str:
    """A commit where the entry's path holds `kind`, recorded for the entry."""
    p = world.kb / PATH
    p.unlink()
    if kind == "regular":
        p.write_text(_entry("Regular"))
    elif kind == "executable":
        p.write_text(_entry("Executable"))
        p.chmod(0o755)
    elif kind == "link, absolute target":
        os.symlink(LINK_TARGET, p)
    elif kind == "link, relative target in the KB":
        (world.kb / "other.md").write_text(_entry("Through the link"))
        os.symlink("other.md", p)
    elif kind == "gitlink":
        _git(world.kb, "rm", "-q", "--cached", PATH)
        _git(world.kb, "update-index", "--add", "--cacheinfo", f"160000,{world.v1},{PATH}")
        _git(world.kb, "commit", "-q", "-m", kind)
        commit = _git(world.kb, "rev-parse", "HEAD")
        world.record(commit)
        return commit
    elif kind == "folder":
        p.mkdir()
        (p / "inner.md").write_text(_entry(IN_FOLDER))
    elif kind == "absent":
        pass
    else:
        raise AssertionError(kind)
    commit = _commit(world.kb, kind)
    world.record(commit)
    return commit


#: kind -> (route status, servability verdict)
TREE_KINDS = {
    "regular": (200, SERVABLE),
    "executable": (200, SERVABLE),
    "link, absolute target": (404, REFUSED),
    "link, relative target in the KB": (404, REFUSED),
    "gitlink": (404, REFUSED),
    "folder": (404, REFUSED),
    "absent": (404, UNKNOWN),
}


@pytest.mark.parametrize(
    "kind",
    _cases(
        TREE_KINDS,
        {"regular", "executable", "absent"},
        "a file, or nothing, at the path answered the same before the rule",
    ),
)
def test_only_a_regular_file_is_a_version(world, kind):
    commit = _make(world, kind)
    status, verdict = TREE_KINDS[kind]
    got, body = world.get(commit)
    assert got == status, body
    assert LINK_TARGET not in str(body) and "other.md" not in str(body)
    assert "Through the link" not in str(body) and IN_FOLDER not in str(body)
    assert GitService.version_servability(world.kb, commit, PATH, PATH, ENTRY)[0] == verdict
    text = GitService.show(world.kb, PATH, commit)
    assert (text is not None) == (status == 200)


def test_attribution_drops_a_row_whose_path_held_a_link(world):
    """A link at a recorded version is a positive fact (the path held no
    entry file): the row is deleted, as a file holding another entry is."""
    commit = _make(world, "link, absolute target")
    from pyrite.storage.index import IndexManager

    IndexManager(world.db, world.config)._drop_unservable_versions(
        ENTRY, KB, world.kb, PATH, set(), GitService
    )
    hashes = {c for c, _p in world.db.list_entry_version_rows(ENTRY, KB)}
    assert commit not in hashes
    assert {world.v1, world.v2} <= hashes


def test_attribution_drops_a_row_whose_path_held_a_folder(world):
    """A folder at a recorded version is a positive fact (the path held no
    entry file), as a link is: the row is deleted, so the version list never
    names a version the read refuses."""
    commit = _make(world, "folder")
    from pyrite.storage.index import IndexManager

    IndexManager(world.db, world.config)._drop_unservable_versions(
        ENTRY, KB, world.kb, PATH, set(), GitService
    )
    hashes = {c for c, _p in world.db.list_entry_version_rows(ENTRY, KB)}
    assert commit not in hashes
    assert {world.v1, world.v2} <= hashes


@pytest.mark.control(reason="regime: UNKNOWN past a shallow boundary, as before")
def test_a_version_past_a_shallow_boundary_is_unknown(tmp_path, world):
    """A clone that lacks the version's objects: UNKNOWN, as before (the row
    is kept, nothing served)."""
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", f"file://{world.kb}", str(shallow))
    assert GitService.version_servability(shallow, world.v1, PATH, PATH, ENTRY) == (UNKNOWN, None)


# ---------------------------------------------------------------------------
# Pending changes' previous_body
# ---------------------------------------------------------------------------


def test_pending_changes_never_carry_a_links_target(world):
    """HEAD holds a link at an entry's path (committed by hand); the working
    file is now a regular file. The pending change has no previous body: the
    link's target is not an entry's text. (The walk does not reach this:
    its commit-type operations leave nothing pending.)"""
    _make(world, "link, absolute target")
    p = world.kb / PATH
    p.unlink()
    p.write_text(_entry("Working copy"))
    result = KBService(world.config, world.db).get_pending_changes(KB)
    [change] = [c for c in result["changes"] if c["file_path"].endswith(PATH)]
    assert change["change_type"] == "modified"
    assert LINK_TARGET not in str(result)
    assert change.get("previous_body") is None


def test_pending_changes_never_carry_a_folders_contents(world):
    """HEAD holds a folder at an entry's path; the working file is now a
    regular file, added with intent to add, so git status names the path as
    changed and the pending change reads HEAD at it. That read is refused:
    the change has no previous body, and nothing from inside the folder.
    (The file inside is a change of its own, a deleted regular file, and
    carries its own previous text, as any deleted file does.)
    (The body was absent before the refusal too, as UNKNOWN; the verdict is
    what this cell pins. A plain `git add` of the file instead pairs the
    folder's file and the new one as a rename when they look alike.)"""
    _make(world, "folder")
    p = world.kb / PATH
    (p / "inner.md").unlink()
    p.rmdir()
    p.write_text(_entry("Working copy"))
    _git(world.kb, "add", "-N", "--", PATH)
    assert GitService.version_servability(world.kb, "HEAD", PATH, PATH, ENTRY)[0] == REFUSED
    result = KBService(world.config, world.db).get_pending_changes(KB)
    [change] = [c for c in result["changes"] if c["file_path"] == PATH]
    assert change["change_type"] == "modified"
    assert IN_FOLDER not in str(change)
    assert change.get("previous_body") is None


@pytest.mark.control(reason="a regular file's previous text is served, as before")
def test_pending_changes_still_carry_a_regular_files_previous_text(world):
    (world.kb / PATH).write_text(_entry("Working copy"))
    result = KBService(world.config, world.db).get_pending_changes(KB)
    [change] = result["changes"]
    assert "Version 2" in change["previous_body"]


# ---------------------------------------------------------------------------
# The rename check: a link at the older path is not the entry
# ---------------------------------------------------------------------------


def test_the_rename_check_never_reads_a_link_as_the_entry(world):
    """Where the history crosses a rename, the older path must hold this entry
    at that commit. A link there is not a file: its blob is its target
    string, which here reads as this entry's frontmatter, and it still does
    not count (both rename checks: attribution's history, and the version
    record's)."""
    from pyrite.storage.index import _same_entry_history

    old = world.kb / "old.md"
    os.symlink(f"---\nid: {ENTRY}\ntype: note\ntitle: One\n---\n", old)
    linked = _commit(world.kb, "a link at the old path")
    old.unlink()
    renamed = _commit(world.kb, "the entry's file under its new name")
    log = [
        {"hash": renamed, "file_path": PATH, "status": "M"},
        {"hash": linked, "file_path": "old.md", "status": "A"},
    ]
    assert _same_entry_history(ENTRY, PATH, log, world.kb, GitService) == log[:1]
    assert not VersionService._same_entry_at(world.kb, linked, "old.md", ENTRY)


def test_the_rename_check_never_reads_a_folder_as_the_entry(world):
    """A folder at the older path holds no file, even when a file inside it
    holds this entry: the read at that path is refused, so neither rename
    check counts the older path as this entry. (The read returned no text
    before the refusal too, as UNKNOWN; the verdict is what this cell pins.)"""
    from pyrite.storage.index import _same_entry_history

    old = world.kb / "old.md"
    old.mkdir()
    (old / "inner.md").write_text(_entry(IN_FOLDER))
    folder = _commit(world.kb, "a folder at the old path")
    (old / "inner.md").unlink()
    old.rmdir()
    renamed = _commit(world.kb, "the entry's file under its new name")
    log = [
        {"hash": renamed, "file_path": PATH, "status": "M"},
        {"hash": folder, "file_path": "old.md", "status": "A"},
    ]
    assert GitService.version_servability(world.kb, folder, "old.md", PATH, ENTRY)[0] == REFUSED
    assert _same_entry_history(ENTRY, PATH, log, world.kb, GitService) == log[:1]
    assert not VersionService._same_entry_at(world.kb, folder, "old.md", ENTRY)
