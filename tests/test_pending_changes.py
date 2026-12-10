"""Tests for pending changes API (review & publish workflow)."""

import json
import os
import shutil
import subprocess

import pytest


from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.exceptions import NotAGitRepoError
from pyrite.services.git_service import GitService
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not available",
)


def _git(args: list[str], cwd: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=120)


@pytest.fixture
def git_kb(tmp_path):
    """Git-backed KB with initial committed entry."""
    kb_path = tmp_path / "test-kb"
    kb_path.mkdir()

    _git(["init"], str(kb_path))
    _git(["config", "user.email", "test@pyrite.dev"], str(kb_path))
    _git(["config", "user.name", "Pyrite Test"], str(kb_path))

    # Create and commit an initial entry
    entry_file = kb_path / "hello.md"
    entry_file.write_text(
        "---\nid: hello\ntype: note\ntitle: Hello\ntags: []\n---\n\nOriginal body.\n"
    )
    _git(["add", "."], str(kb_path))
    _git(["commit", "-m", "Initial commit"], str(kb_path))

    kb = KBConfig(name="test-kb", path=kb_path, kb_type="generic")
    config = PyriteConfig(
        knowledge_bases=[kb],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    db = PyriteDB(tmp_path / "index.db")
    db.register_kb("test-kb", "generic", str(kb_path), "Test KB")

    svc = KBService(config, db)
    yield {"kb_path": kb_path, "svc": svc, "config": config, "db": db}
    db.close()


class TestGetPendingChanges:
    """Test KBService.get_pending_changes()."""

    def test_no_changes_returns_empty(self, git_kb):
        result = git_kb["svc"].get_pending_changes("test-kb")
        assert result["changes"] == []
        assert result["summary"]["total"] == 0

    def test_modified_entry_detected(self, git_kb):
        # Modify the existing entry
        entry_file = git_kb["kb_path"] / "hello.md"
        entry_file.write_text(
            "---\nid: hello\ntype: note\ntitle: Hello\ntags: []\n---\n\nUpdated body.\n"
        )

        result = git_kb["svc"].get_pending_changes("test-kb")
        assert result["summary"]["total"] == 1
        assert result["summary"]["modified"] == 1
        changes = result["changes"]
        assert len(changes) == 1
        assert changes[0]["change_type"] == "modified"
        assert changes[0]["title"] == "Hello"
        assert "Original body" in changes[0]["previous_body"]
        assert "Updated body" in changes[0]["current_body"]

    def test_new_entry_detected(self, git_kb):
        # Create a new entry
        new_file = git_kb["kb_path"] / "world.md"
        new_file.write_text(
            "---\nid: world\ntype: note\ntitle: World\ntags: []\n---\n\nNew entry.\n"
        )

        result = git_kb["svc"].get_pending_changes("test-kb")
        assert result["summary"]["total"] == 1
        assert result["summary"]["created"] == 1
        changes = result["changes"]
        assert len(changes) == 1
        assert changes[0]["change_type"] == "created"
        assert changes[0]["title"] == "World"
        assert changes[0]["previous_body"] is None

    def test_deleted_entry_detected(self, git_kb):
        # Delete the entry
        (git_kb["kb_path"] / "hello.md").unlink()

        result = git_kb["svc"].get_pending_changes("test-kb")
        assert result["summary"]["total"] == 1
        assert result["summary"]["deleted"] == 1
        changes = result["changes"]
        assert len(changes) == 1
        assert changes[0]["change_type"] == "deleted"

    def test_multiple_changes(self, git_kb):
        # Modify existing + add new
        entry_file = git_kb["kb_path"] / "hello.md"
        entry_file.write_text(
            "---\nid: hello\ntype: note\ntitle: Hello\ntags: []\n---\n\nChanged.\n"
        )
        new_file = git_kb["kb_path"] / "new.md"
        new_file.write_text("---\nid: new\ntype: note\ntitle: New One\ntags: []\n---\n\nFresh.\n")

        result = git_kb["svc"].get_pending_changes("test-kb")
        assert result["summary"]["total"] == 2
        types = {c["change_type"] for c in result["changes"]}
        assert types == {"modified", "created"}


class TestPublishChanges:
    """Test KBService.publish_changes()."""

    def test_publish_commits_and_reports(self, git_kb):
        # Make a change
        (git_kb["kb_path"] / "hello.md").write_text(
            "---\nid: hello\ntype: note\ntitle: Hello\ntags: []\n---\n\nPublished.\n"
        )

        result = git_kb["svc"].publish_changes("test-kb", summary="Test publish")
        assert result["success"] is True
        assert result["commit_hash"]
        assert result["entries_published"] >= 1

        # Verify git is clean after publish
        status = GitService.get_status(git_kb["kb_path"])
        assert status["clean"] is True

    def test_publish_no_changes(self, git_kb):
        result = git_kb["svc"].publish_changes("test-kb")
        assert result["success"] is True
        assert result["entries_published"] == 0

    def test_publish_records_a_readable_version(self, git_kb):
        """#432: KBService.publish (used by the review/publish workflow)
        goes through ExportService.commit_kb, so it must record a version
        too, readable immediately."""
        from pyrite.services.version_service import VersionService
        from pyrite.storage.index import IndexManager

        IndexManager(git_kb["db"], git_kb["config"]).index_all()

        (git_kb["kb_path"] / "hello.md").write_text(
            "---\nid: hello\ntype: note\ntitle: Hello\ntags: []\n---\n\nPublished.\n"
        )

        result = git_kb["svc"].publish_changes("test-kb", summary="Test publish")
        assert result["success"] is True
        commit_hash = result["commit_hash"]

        version_svc = VersionService(git_kb["config"], git_kb["db"])
        versions = version_svc.get_entry_versions("hello", "test-kb")
        assert any(v["commit_hash"] == commit_hash for v in versions), versions

        content = version_svc.get_entry_at_version("hello", "test-kb", commit_hash)
        assert content is not None
        assert "Published." in content

    def test_publish_auto_generates_message(self, git_kb):
        (git_kb["kb_path"] / "hello.md").write_text(
            "---\nid: hello\ntype: note\ntitle: Hello\ntags: []\n---\n\nAuto msg.\n"
        )
        (git_kb["kb_path"] / "new.md").write_text(
            "---\nid: new\ntype: note\ntitle: New\ntags: []\n---\n\nBody.\n"
        )

        result = git_kb["svc"].publish_changes("test-kb")
        assert result["success"] is True
        # Check the commit message in git log
        log = _git(["log", "-1", "--format=%s"], str(git_kb["kb_path"]))
        assert "Updated 1" in log.stdout or "Created 1" in log.stdout or "Published" in log.stdout

    def test_publish_no_remote_reports_real_git_error(self, git_kb):
        """fail-open-exception-sweep site #3: publish_changes wrapped the
        push in a bare `except Exception: push_error = "No remote
        configured"`. GitService.push() never raises for a real no-remote
        failure -- it captures the subprocess error and returns
        (False, "Push failed: ..."), which push_kb already surfaces via
        push_result["message"]. The try/except's fallback was unreachable
        for the real no-remote case and, if it ever did trigger (e.g. a
        future push_kb change that raises), would mask whatever the actual
        error was behind a generic, wrong label. The real git error must
        surface, not a canned string."""
        (git_kb["kb_path"] / "hello.md").write_text(
            "---\nid: hello\ntype: note\ntitle: Hello\ntags: []\n---\n\nPublished.\n"
        )

        result = git_kb["svc"].publish_changes("test-kb", summary="Test publish")

        assert result["success"] is True  # commit succeeds regardless of push
        assert result["push_error"], "expected a push_error since no remote is configured"
        assert result["push_error"] != "No remote configured", (
            "push_error must be the real git failure message, not the generic "
            f"mislabel that could hide the actual cause: {result['push_error']!r}"
        )
        # The stated intent, now enforced: any canned stand-in fails this.
        # Error redaction (CodeQL #51/#52/#53) must not turn every non-clone
        # git failure into "Git operation failed -- see the server log", which
        # the CLI user -- who *is* the operator -- cannot act on, and which the
        # web UI renders verbatim (web/src/routes/changes/+page.svelte).
        assert "see the server log" not in result["push_error"], (
            f"push_error is a canned string, not git's own words: {result['push_error']!r}"
        )
        # The real cause. A repository with no remotes is detected before git
        # runs (push accepts only a configured remote's name), so the message
        # is Pyrite's, and it names the cause. It must NOT be reported as
        # "Repository not found, or the configured credentials cannot see
        # it" -- false on both halves for a KB with no remote.
        assert "no remotes configured" in result["push_error"], (
            f"expected the no-remote cause: {result['push_error']!r}"
        )
        assert "credentials cannot see it" not in result["push_error"]

    def test_publish_push_raising_surfaces_real_exception(self, git_kb, monkeypatch):
        """The narrower regression: if push_kb ever does raise (a future
        change, a genuinely unexpected error), the message must reflect
        that exception -- not be silently relabeled "No remote
        configured", which would be actively misleading (e.g. an auth
        failure told to the user as a missing-remote problem)."""
        (git_kb["kb_path"] / "hello.md").write_text(
            "---\nid: hello\ntype: note\ntitle: Hello\ntags: []\n---\n\nPublished.\n"
        )

        def _raise(*args, **kwargs):
            raise RuntimeError("simulated auth failure")

        monkeypatch.setattr(git_kb["svc"]._export_svc, "push_kb", _raise)

        result = git_kb["svc"].publish_changes("test-kb", summary="Test publish")

        assert result["success"] is True
        # Not relabeled as a missing remote; and the exception's own text is
        # the operator's (the server log has it), so the caller gets Pyrite's.
        assert "No remote" not in (result["push_error"] or "")
        assert result["push_error"] == "Internal error; the server log has the details."


# -- a status read that fails, or a name git would quote --------------------
#
# The property: a publish or a pending-changes read never takes a failed or
# unreadable `git status` for a clean tree, and never misses a change because
# of how its name is spelled. A publish that leaves paths out reports them.

from pathlib import Path  # noqa: E402

from pyrite.exceptions import StorageError  # noqa: E402

ENTRY = "---\nid: {id}\ntype: note\ntitle: {title}\ntags: []\n---\n\n{body}\n"

# Names git quotes in its unquoted porcelain listing (or, for the folder,
# collapses into one untracked folder entry), each a change the KB holds.
QUOTED_NAMES = {
    "space": "has space.md",
    "double-quote": 'has"quote.md',
    "backslash": "back\\slash.md",
    "non-ascii": "caf\u00e9.md",
    "tab": "tab\there.md",
    "leading-quote": '"lead.md',
    "new-folder": "newdir/inner.md",
}
KINDS = ("created", "modified", "deleted")

# Cells the unquoted listing on dev already reads on some git versions, so
# they hold without the change there: controls. Whether git quotes a space
# in that listing depends on its version (2.43 does; older ones do not). A
# new folder's file is hidden only while it is untracked (git lists the
# folder); once tracked, its name needs no quoting.
_SPACE_QUOTING = "git quotes a space in the unquoted listing only in some versions"
_CONTROLS = {("space", kind): _SPACE_QUOTING for kind in KINDS} | {
    ("new-folder", kind): "a tracked file in a folder is listed by name on dev too"
    for kind in ("modified", "deleted")
}


def _cells(kinds=KINDS):
    """(label, kind) cells, each a pytest.param; a control carries its reason."""
    return [
        pytest.param(
            label,
            kind,
            id=f"{label}-{kind}",
            marks=(
                [pytest.mark.control(reason=_CONTROLS[label, kind])]
                if (label, kind) in _CONTROLS
                else []
            ),
        )
        for label in QUOTED_NAMES
        for kind in kinds
    ]


def _clean_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    from tests.test_worktree_service import _clean_git_env

    return subprocess.run(
        ["git", *args], cwd=cwd, env=_clean_git_env(), capture_output=True, timeout=120
    )


def _break_status(top: Path) -> None:
    """`git status` itself fails: the index is not an index."""
    (top / ".git" / "index").write_bytes(b"not an index\n")
    assert _clean_git(["status", "--porcelain"], top).returncode != 0


def _tracked(top: Path) -> list[str]:
    out = _clean_git(["ls-files", "-z"], top).stdout
    return [n.decode() for n in out.split(b"\0") if n]


def _head(top: Path) -> str:
    return _clean_git(["rev-parse", "HEAD"], top).stdout.decode().strip()


def _plant(kb_path: Path, name: str, kind: str) -> None:
    """A change of ``kind`` (created, modified, deleted) to the file ``name``."""
    path = kb_path / name
    if kind != "created":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(ENTRY.format(id="q", title="Quoted", body="Original."))
        assert _clean_git(["add", "--", name], kb_path).returncode == 0
        assert _clean_git(["commit", "-q", "-m", "plant"], kb_path).returncode == 0
    if kind == "deleted":
        path.unlink()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(ENTRY.format(id="q", title="Quoted", body="Changed."))


class TestAStatusFailureIsNeverACleanTree:
    def test_pending_refuses_when_status_fails(self, git_kb):
        (git_kb["kb_path"] / "hello.md").write_text(ENTRY.format(id="h", title="H", body="X"))
        _break_status(git_kb["kb_path"])

        with pytest.raises(StorageError) as exc:
            git_kb["svc"].get_pending_changes("test-kb")
        assert exc.value.error_code == "STORAGE_ERROR"

    def test_pending_refuses_when_the_kb_prefix_is_unknown(self, git_kb, monkeypatch):
        (git_kb["kb_path"] / "hello.md").write_text(ENTRY.format(id="h", title="H", body="X"))
        monkeypatch.setattr(GitService, "get_kb_prefix", staticmethod(lambda _p: None))

        with pytest.raises(StorageError):
            git_kb["svc"].get_pending_changes("test-kb")

    def test_publish_refuses_when_status_fails(self, git_kb):
        top = git_kb["kb_path"]
        (top / "hello.md").write_text(ENTRY.format(id="h", title="H", body="X"))
        _break_status(top)
        before = (top / ".git" / "index").read_bytes()

        result = git_kb["svc"].publish_changes("test-kb", summary="s")

        assert result["success"] is False, result
        assert result["error_code"] == "COMMIT_FAILED", result
        assert result.get("message") != "Nothing to publish"
        assert str(top) not in result["error"]
        assert (top / ".git" / "index").read_bytes() == before

    def test_publish_keeps_the_commits_failure_code(self, git_kb):
        """The status read succeeds and the commit fails (another commit
        holds the index): publish answers the commit's code, never only
        prose."""
        top = git_kb["kb_path"]
        (top / "hello.md").write_text(ENTRY.format(id="h", title="H", body="X"))
        (top / ".git" / "index.lock").write_text("")
        head = _head(top)

        result = git_kb["svc"].publish_changes("test-kb", summary="s")

        assert result["success"] is False, result
        assert result["error_code"] == "COMMIT_FAILED", result
        assert result["skipped"] == []
        assert _head(top) == head

    def test_publish_refuses_when_the_kb_prefix_is_unknown(self, git_kb, monkeypatch):
        top = git_kb["kb_path"]
        (top / "hello.md").write_text(ENTRY.format(id="h", title="H", body="X"))
        head = _head(top)
        monkeypatch.setattr(GitService, "get_kb_prefix", staticmethod(lambda _p: None))

        result = git_kb["svc"].publish_changes("test-kb", summary="s")

        assert result["success"] is False, result
        assert result["error_code"] == "COMMIT_FAILED", result
        assert _head(top) == head


def _status_listing_becomes(monkeypatch, swap) -> None:
    """The KB's status read runs ``swap(argv)`` instead of its own argv: a
    real git listing, of a shape the read must refuse rather than skip."""
    from pyrite.services import git_service

    real = git_service.run_git

    def fake(argv, **kw):
        if list(argv[:2]) == ["git", "status"]:
            argv = swap(list(argv))
        return real(argv, **kw)

    monkeypatch.setattr(git_service, "run_git", fake)


def _not_a_status_record(argv: list[str]) -> list[str]:
    # A commit id and a newline: no "XY name" record.
    return ["git", "rev-parse", "HEAD"]


def _the_whole_repository(argv: list[str]) -> list[str]:
    # The listing no longer limited to the KB: a name outside its prefix.
    return [*argv[:-1], ":/"]


@pytest.mark.parametrize(
    "swap", [_not_a_status_record, _the_whole_repository], ids=["unparseable", "outside-prefix"]
)
class TestAListingThatCannotBeReadIsNeverClean:
    """A listing record that is not ``XY name``, or a name outside the prefix
    the listing was limited to, fails the read; it is never dropped, which
    would make a tree with only such records read as clean."""

    def _world(self, tmp_path):
        top = tmp_path / "repo"
        kb = top / "kb"
        kb.mkdir(parents=True)
        (kb / "hello.md").write_text(ENTRY.format(id="hello", title="Hello", body="Original."))
        for args in (
            ["init", "-q"],
            ["config", "user.email", "test@pyrite.dev"],
            ["config", "user.name", "Pyrite Test"],
            ["add", "-A"],
            ["commit", "-q", "-m", "init"],
        ):
            assert _clean_git(args, top).returncode == 0
        (kb / "hello.md").write_text(ENTRY.format(id="hello", title="Hello", body="Changed."))
        (top / "outside.md").write_text("not the KB's\n")
        config = PyriteConfig(
            knowledge_bases=[KBConfig(name="nested", path=kb, kb_type="generic")],
            settings=Settings(index_path=tmp_path / "index.db"),
        )
        db = PyriteDB(tmp_path / "index.db")
        db.register_kb("nested", "generic", str(kb), "Test KB")
        return top, kb, KBService(config, db), db

    def test_pending_refuses(self, tmp_path, monkeypatch, swap):
        top, kb, svc, db = self._world(tmp_path)
        try:
            _status_listing_becomes(monkeypatch, swap)
            with pytest.raises(StorageError):
                svc.get_pending_changes("nested")
        finally:
            db.close()

    def test_publish_refuses(self, tmp_path, monkeypatch, swap):
        top, kb, svc, db = self._world(tmp_path)
        try:
            head = _head(top)
            _status_listing_becomes(monkeypatch, swap)
            result = svc.publish_changes("nested", summary="s")
            assert result["success"] is False, result
            assert result["error_code"] == "COMMIT_FAILED", result
            assert _head(top) == head
        finally:
            db.close()

    def test_the_commit_refuses(self, tmp_path, monkeypatch, swap):
        """The commit reads the same listing: it fails rather than answer
        "No changes to commit"."""
        top, kb, svc, db = self._world(tmp_path)
        try:
            head = _head(top)
            _status_listing_becomes(monkeypatch, swap)
            ok, answer = GitService.commit(kb, "m")
            assert ok is False, answer
            assert answer["error_code"] == "COMMIT_FAILED", answer
            assert _head(top) == head
        finally:
            db.close()


def test_an_unparseable_record_fails_the_read_of_a_kb_at_the_repository_root(git_kb, monkeypatch):
    """With an empty prefix every name is the KB's, so only the record's own
    shape (``XY name``) can tell a listing from junk."""
    top = git_kb["kb_path"]
    (top / "hello.md").write_text(ENTRY.format(id="h", title="H", body="X"))
    head = _head(top)
    _status_listing_becomes(monkeypatch, _not_a_status_record)

    with pytest.raises(StorageError):
        git_kb["svc"].get_pending_changes("test-kb")
    result = git_kb["svc"].publish_changes("test-kb", summary="s")
    assert (result["success"], result.get("error_code")) == (False, "COMMIT_FAILED"), result
    assert _head(top) == head


class TestAChangeIsSeenWhateverItsName:
    @pytest.mark.parametrize(("label", "kind"), _cells())
    def test_pending_lists_it(self, git_kb, label, kind):
        name = QUOTED_NAMES[label]
        _plant(git_kb["kb_path"], name, kind)

        result = git_kb["svc"].get_pending_changes("test-kb")

        assert [(c["file_path"], c["change_type"]) for c in result["changes"]] == [(name, kind)]
        assert result["summary"]["total"] == 1
        assert result["summary"][kind] == 1

    @pytest.mark.parametrize(("label", "kind"), _cells())
    def test_publish_commits_it(self, git_kb, label, kind):
        top = git_kb["kb_path"]
        name = QUOTED_NAMES[label]
        _plant(top, name, kind)
        head = _head(top)

        result = git_kb["svc"].publish_changes("test-kb", summary="s")

        assert result["success"] is True, result
        assert result["entries_published"] == 1
        assert result["commit_hash"] != head
        assert (name in _tracked(top)) is (kind != "deleted")
        assert _clean_git(["status", "--porcelain=v1", "-z"], top).stdout == b""


class TestAPublishReportsWhatItLeftOut:
    def _hard_link(self, top: Path) -> None:
        (top / "twin.md").write_text(ENTRY.format(id="t", title="T", body="Two names."))
        os.link(top / "twin.md", top.parent / "elsewhere.md")

    def test_a_publish_that_commits_reports_the_paths_it_left_out(self, git_kb):
        top = git_kb["kb_path"]
        (top / "hello.md").write_text(ENTRY.format(id="h", title="H", body="Published."))
        self._hard_link(top)

        result = git_kb["svc"].publish_changes("test-kb", summary="s")

        assert result["success"] is True, result
        assert result["skipped"] == [{"path": "twin.md", "reason": "hard_link"}]
        assert "twin.md" not in _tracked(top)

    def test_a_publish_that_commits_nothing_reports_the_paths_it_left_out(self, git_kb):
        top = git_kb["kb_path"]
        self._hard_link(top)
        head = _head(top)

        result = git_kb["svc"].publish_changes("test-kb", summary="s")

        assert result["success"] is False, result
        assert result["skipped"] == [{"path": "twin.md", "reason": "hard_link"}]
        assert "error_code" not in result  # nothing to commit, as on commit
        assert _head(top) == head

    def test_a_publish_that_leaves_nothing_out_says_so(self, git_kb):
        (git_kb["kb_path"] / "hello.md").write_text(ENTRY.format(id="h", title="H", body="P."))

        result = git_kb["svc"].publish_changes("test-kb", summary="s")

        assert result["success"] is True, result
        assert result["skipped"] == []


# -- the REST surface (the only one that exposes pending and publish) -------


@pytest.fixture
def rest_world(tmp_path):
    """A KB in a folder of its repository (a non-empty prefix), behind REST."""
    from pyrite.config import KBConfig as _KBConfig
    from tests._world import build_world

    top = tmp_path / "repo"
    kb = top / "kb"
    kb.mkdir(parents=True)
    (kb / "hello.md").write_text(ENTRY.format(id="hello", title="Hello", body="Original."))
    for args in (
        ["init", "-q"],
        ["config", "user.email", "test@pyrite.dev"],
        ["config", "user.name", "Pyrite Test"],
        ["add", "-A"],
        ["commit", "-q", "-m", "init"],
    ):
        assert _clean_git(args, top).returncode == 0
    world = build_world(tmp_path / "world", kbs=[_KBConfig(name="nested", path=kb)])
    try:
        _clean_git(["add", "-A"], top)
        _clean_git(["commit", "-q", "--allow-empty", "-m", "world"], top)
        yield world, top, kb
    finally:
        world.close()


def test_rest_pending_refuses_when_status_fails(rest_world):
    world, top, kb = rest_world
    (kb / "hello.md").write_text(ENTRY.format(id="hello", title="Hello", body="X"))
    _break_status(top)

    resp = world.client.get("/api/kbs/nested/changes")

    assert resp.status_code == 500, resp.text
    assert resp.json()["detail"]["code"] == "STORAGE_ERROR"
    assert str(top) not in resp.text


def test_rest_publish_refuses_when_status_fails(rest_world):
    world, top, kb = rest_world
    (kb / "hello.md").write_text(ENTRY.format(id="hello", title="Hello", body="X"))
    _break_status(top)
    head = _head(top)

    resp = world.client.post("/api/kbs/nested/publish", json={"summary": "s"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is False, body
    assert body["error_code"] == "COMMIT_FAILED"
    assert str(top) not in resp.text
    assert _head(top) == head


@pytest.mark.parametrize(("label", "kind"), _cells(kinds=("created",)))
def test_rest_pending_and_publish_see_a_quoted_name(rest_world, label, kind):
    world, top, kb = rest_world
    name = QUOTED_NAMES[label]
    _plant(kb, name, kind)

    pending = world.client.get("/api/kbs/nested/changes")
    assert pending.status_code == 200, pending.text
    assert [c["file_path"] for c in pending.json()["changes"]] == [name]

    resp = world.client.post("/api/kbs/nested/publish", json={"summary": "s"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["success"] is True, resp.json()
    assert resp.json()["skipped"] == []
    assert f"kb/{name}" in _tracked(top)


def test_rest_publish_reports_the_paths_it_left_out(rest_world):
    world, top, kb = rest_world
    (kb / "hello.md").write_text(ENTRY.format(id="hello", title="Hello", body="P."))
    (kb / "twin.md").write_text(ENTRY.format(id="t", title="T", body="Two names."))
    os.link(kb / "twin.md", top / "elsewhere.md")

    resp = world.client.post("/api/kbs/nested/publish", json={"summary": "s"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["success"] is True, resp.json()
    assert resp.json()["skipped"] == [{"path": "twin.md", "reason": "hard_link"}]


# -- only a positive "not inside a work tree" is "no git changes" -----------
#
# The property: a folder git positively answers is not inside a work tree
# has no git changes. Any other failure to establish the repository (git's
# check itself failing) is a failure, never a clean tree.


def _non_git_kb(tmp_path):
    kb = tmp_path / "plain-kb"
    kb.mkdir()
    (kb / "hello.md").write_text(ENTRY.format(id="hello", title="Hello", body="Body."))
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="plain", path=kb, kb_type="generic")],
        settings=Settings(index_path=tmp_path / "index.db"),
    )
    db = PyriteDB(tmp_path / "index.db")
    db.register_kb("plain", "generic", str(kb), "Plain KB")
    return kb, KBService(config, db), db


def _unreadable_gitfile(kb: Path) -> None:
    """The repository check fails without saying "not a git repository": a
    `.git` file git cannot read."""
    (kb / ".git").write_text("not a gitfile\n")
    check = _clean_git(["rev-parse", "--git-dir"], kb)
    assert check.returncode != 0
    assert b"not a git repository" not in check.stderr


def _git_cannot_start(monkeypatch) -> None:
    monkeypatch.setenv("PATH", "/nonexistent-pyrite-test-path")


REPO_CHECK_FAILURES = {
    "unreadable-gitfile": lambda kb, mp: _unreadable_gitfile(kb),
    "git-cannot-start": lambda kb, mp: _git_cannot_start(mp),
}


@pytest.mark.parametrize("failure", list(REPO_CHECK_FAILURES))
class TestARepositoryCheckThatFailsIsNeverClean:
    def test_pending_refuses(self, tmp_path, monkeypatch, failure):
        kb, svc, db = _non_git_kb(tmp_path)
        try:
            REPO_CHECK_FAILURES[failure](kb, monkeypatch)
            with pytest.raises(StorageError) as exc:
                svc.get_pending_changes("plain")
            assert exc.value.error_code == "STORAGE_ERROR"
        finally:
            db.close()

    def test_publish_refuses(self, tmp_path, monkeypatch, failure):
        kb, svc, db = _non_git_kb(tmp_path)
        try:
            REPO_CHECK_FAILURES[failure](kb, monkeypatch)
            result = svc.publish_changes("plain", summary="s")
            assert result["success"] is False, result
            assert result["error_code"] == "COMMIT_FAILED", result
            assert str(kb) not in result["error"]
        finally:
            db.close()

    def test_get_status_cannot_say(self, tmp_path, monkeypatch, failure):
        kb, svc, db = _non_git_kb(tmp_path)
        try:
            REPO_CHECK_FAILURES[failure](kb, monkeypatch)
            assert GitService.get_status(kb) is None
        finally:
            db.close()


@pytest.mark.control(reason="a folder git positively answers is outside a work tree: as on dev")
def test_a_folder_outside_git_has_no_changes(tmp_path):
    kb, svc, db = _non_git_kb(tmp_path)
    try:
        pending = svc.get_pending_changes("plain")
        assert pending == {
            "changes": [],
            "summary": {"total": 0, "created": 0, "modified": 0, "deleted": 0},
        }
        assert GitService.get_status(kb) == {
            "clean": True,
            "staged": [],
            "unstaged": [],
            "untracked": [],
        }
    finally:
        db.close()


def test_publish_outside_git_raises_the_commit_s_refusal(tmp_path):
    """#2282: publish refuses a KB outside a repository as commit does."""
    _kb, svc, db = _non_git_kb(tmp_path)
    try:
        with pytest.raises(NotAGitRepoError) as refused:
            svc.publish_changes("plain", summary="s")
        assert refused.value.error_code == "NOT_A_GIT_REPO"
        assert "git init" in refused.value.suggestion
    finally:
        db.close()


def test_rest_refuses_when_the_repository_check_fails(rest_world):
    world, top, kb = rest_world
    (kb / "hello.md").write_text(ENTRY.format(id="hello", title="Hello", body="X"))
    _unreadable_gitfile(kb)

    pending = world.client.get("/api/kbs/nested/changes")
    assert pending.status_code == 500, pending.text
    assert pending.json()["detail"]["code"] == "STORAGE_ERROR"

    resp = world.client.post("/api/kbs/nested/publish", json={"summary": "s"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["success"] is False, resp.json()
    assert resp.json()["error_code"] == "COMMIT_FAILED"
    assert str(top) not in pending.text + resp.text


def test_rest_publish_outside_git_answers_the_code_the_cli_answers(tmp_path):
    """#2282: the publish route answers `kb commit`'s refusal, not a bare dict."""
    from tests._world import build_world

    kb = tmp_path / "plain-kb"
    world = build_world(tmp_path / "world", kbs=[KBConfig(name="plain", path=kb)])
    try:
        (kb / "hello.md").write_text(ENTRY.format(id="hello", title="Hello", body="X"))

        resp = world.client.post("/api/kbs/plain/publish", json={"summary": "s"})
        cli = world.cli("kb", "commit", "-k", "plain", "-m", "x", "--format", "json")

        assert resp.status_code == 400, resp.text
        detail = resp.json()["detail"]
        assert cli.exit_code == 1, cli.stdout + cli.stderr
        assert json.loads(cli.stdout)["error_code"] == detail["code"] == "NOT_A_GIT_REPO"
        assert detail["retryable"] is False
        assert "git init" in detail["hint"]
        assert str(kb) not in resp.text
    finally:
        world.close()


def test_no_changes_is_never_built_from_an_unread_status(git_kb):
    """The outside-git answer is its own value: the helper that turns a
    status into changes refuses the could-not-read value (None) rather than
    answer no changes."""
    with pytest.raises(StorageError):
        git_kb["svc"]._pending_from_status(git_kb["kb_path"], None)


def test_get_status_counts_a_nested_repository_as_a_change_in_no_list(git_kb):
    """git lists an untracked nested repository as one folder record
    (`inner/`): the tree is not clean, and the folder is in no list (it is
    not the KB's file)."""
    inner = git_kb["kb_path"] / "inner"
    inner.mkdir()
    (inner / "x.md").write_text("inner\n")
    for args in (["init", "-q"], ["add", "x.md"]):
        assert _clean_git(args, inner).returncode == 0
    assert (
        _clean_git(
            ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "i"],
            inner,
        ).returncode
        == 0
    )
    listing = _clean_git(
        ["status", "--porcelain=v1", "-z", "--untracked-files=all"], git_kb["kb_path"]
    )
    assert listing.stdout == b"?? inner/\0"

    assert GitService.get_status(git_kb["kb_path"]) == {
        "clean": False,
        "staged": [],
        "unstaged": [],
        "untracked": [],
    }


def test_in_repository_answers_three_ways(tmp_path, git_kb, monkeypatch):
    """True inside a repository; False only for git's own "not a git
    repository"; None when the check fails any other way."""
    plain = tmp_path / "plain"
    plain.mkdir()
    broken = tmp_path / "broken"
    broken.mkdir()
    _unreadable_gitfile(broken)

    assert GitService.in_repository(git_kb["kb_path"]) is True
    assert GitService.in_repository(plain) is False
    assert GitService.in_repository(broken) is None
    _git_cannot_start(monkeypatch)
    assert GitService.in_repository(plain) is None
