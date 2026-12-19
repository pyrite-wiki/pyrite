"""Repo endpoints must not leak git stderr or absolute server paths.

CodeQL py/stack-trace-exposure alerts #51 (subscribe), #52 (fork), #53 (pr).
The reproduced leak was a 400 body reading::

    Clone failed: Cloning into '/Users/<user>/.pyrite/repos/owner/repo'...
    remote: Repository not found.
    fatal: repository 'https://github.com/owner/repo/' not found

— raw git stderr plus the server's absolute filesystem layout, handed to a
write-tier caller. The token was already stripped; the paths were not.

Pure ``GitService`` unit tests (sanitiser, classifier, pull/push error text)
live in ``tests/test_git_error_disclosure.py`` (#2521); this file drives the
REST repo endpoints end to end.

Every git call here is stubbed with *recorded* stderr shapes (captured from
real git 2.x on 2026-09-18); nothing in this file clones a real repository or
writes outside ``tmp_path``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from pyrite.config import AuthConfig, PyriteConfig, Settings
from pyrite.services.git_service import GitService
from pyrite.services.repo_service import RepoService
from pyrite.storage.database import PyriteDB

fastapi = pytest.importorskip("fastapi", reason="fastapi not installed")

from pyrite.server.api import get_repo_service  # noqa: E402

# --- Recorded git stderr shapes -------------------------------------------
# Captured verbatim from git; the leading "Cloning into '<abs path>'" line is
# what git always emits first, and is the path disclosure itself.

STDERR_REPO_NOT_FOUND = (
    "Cloning into '{dest}'...\n"
    "remote: Repository not found.\n"
    "fatal: repository 'https://github.com/owner/repo/' not found\n"
)

STDERR_AUTH_FAILED = (
    "Cloning into '{dest}'...\n"
    "remote: Invalid username or token. Password authentication is not supported.\n"
    "fatal: Authentication failed for 'https://github.com/owner/repo/'\n"
)

STDERR_BRANCH_NOT_FOUND = (
    "Cloning into '{dest}'...\n"
    "warning: Could not find remote branch no-such-branch to clone.\n"
    "fatal: Remote branch no-such-branch not found in upstream origin\n"
)

# An unclassified clone failure: matches none of the patterns, so the response
# depends entirely on redaction. The destination is quoted and contains a
# space, which the first pass redacted only partly ("'<path> Docs<path>'").
STDERR_UNCLASSIFIED_SPACED_PATH = (
    "Cloning into '{dest}'...\nfatal: could not create work tree dir '{dest}': Permission denied\n"
)


def _fake_clone_run(stderr_template: str):
    """A subprocess.run stub that fails a `git clone` with `stderr_template`,
    filling in whatever destination path the real call passed."""

    def _run(cmd, *args, **kwargs):
        dest = cmd[-1]
        result = MagicMock(spec=subprocess.CompletedProcess)
        result.returncode = 128
        result.stdout = ""
        result.stderr = stderr_template.format(dest=dest)
        return result

    return _run


@pytest.fixture
def git_effective_url_answered_directly(monkeypatch):
    """Answer `GitService._effective_url` (an EDGE lookup) directly when
    `subprocess.run` is stubbed to fail every git command, so the stubbed
    failure is the clone's. The host rule still checks every URL string; its
    lookups are tested in tests/test_git_destinations_are_allowed.py."""
    monkeypatch.setattr(GitService, "_effective_url", staticmethod(lambda url, cwd=None: url))


@pytest.fixture
def workspace(tmp_path):
    """A workspace root under tmp_path — never ``~/.pyrite``."""
    path = tmp_path / "workspace"
    path.mkdir()
    return path


@pytest.fixture
def repo_service(tmp_path, workspace):
    db = PyriteDB(tmp_path / "index.db")
    config = PyriteConfig(
        settings=Settings(index_path=tmp_path / "index.db", workspace_path=workspace)
    )
    yield RepoService(config, db)
    db.close()


@pytest.fixture
def client_factory(make_client):
    def _make(service):
        client, _, _ = make_client(
            auth=AuthConfig(enabled=True, allow_registration=True),
            dependency_overrides={get_repo_service: lambda: service},
            register_user=("testuser", "password123"),
        )
        return client

    return _make


@pytest.mark.usefixtures("git_effective_url_answered_directly")
class TestSubscribeEndpointDisclosure:
    """Criterion 2 + 3, end to end through the REST endpoint."""

    def test_subscribe_nonexistent_repo_leaks_no_paths(
        self, client_factory, repo_service, workspace, tmp_path
    ):
        client = client_factory(repo_service)

        with patch("subprocess.run", _fake_clone_run(STDERR_REPO_NOT_FOUND)):
            r = client.post(
                "/api/repos/subscribe",
                json={"remote_url": "https://github.com/owner/repo"},
            )

        assert r.status_code == 400
        detail = r.json()["detail"]
        body = r.text

        # The exact regression string from the CodeQL report.
        assert "Cloning into" not in body
        assert str(workspace) not in body
        assert str(tmp_path) not in body
        assert str(Path.home()) not in body
        assert detail["code"] == "REPO_NOT_FOUND"
        # ...but the caller can still act on it.
        assert "not found" in detail["message"].lower()

    @pytest.mark.parametrize(
        ("template", "expected_code"),
        [
            (STDERR_REPO_NOT_FOUND, "REPO_NOT_FOUND"),
            (STDERR_AUTH_FAILED, "AUTH_REQUIRED"),
            (STDERR_BRANCH_NOT_FOUND, "BRANCH_NOT_FOUND"),
        ],
    )
    def test_subscribe_reports_distinct_codes(
        self, client_factory, repo_service, tmp_path, template, expected_code
    ):
        client = client_factory(repo_service)

        with patch("subprocess.run", _fake_clone_run(template)):
            r = client.post(
                "/api/repos/subscribe",
                json={"remote_url": "https://github.com/owner/repo"},
            )

        assert r.status_code == 400
        assert r.json()["detail"]["code"] == expected_code
        assert str(tmp_path) not in r.text

    def test_subscribe_unclassified_failure_stays_path_free(
        self, client_factory, repo_service, workspace, tmp_path
    ):
        """A clone failure matching *no* pattern — the shape most likely to
        carry a path git wrote about the destination.

        Note for the reader: unlike the fork/pr cases below, this one cannot
        be made to depend on `redact_paths`. A clone that matches no pattern
        falls to `CLONE_FAILED`, whose message is a fixed literal by design:
        an unrecognised stderr may embed a hostname or a URL, so none of it is
        forwarded. `TestUnclassifiedErrorsDependOnRedaction` covers the paths
        where redaction is the only thing standing between git's text and the
        caller."""
        client = client_factory(repo_service)

        with patch("subprocess.run", _fake_clone_run(STDERR_UNCLASSIFIED_SPACED_PATH)):
            r = client.post(
                "/api/repos/subscribe",
                json={"remote_url": "https://github.com/owner/repo"},
            )

        assert r.status_code == 400
        body = r.text
        assert "Cloning into" not in body
        assert str(workspace) not in body
        assert str(tmp_path) not in body
        assert str(Path.home()) not in body


class TestUnclassifiedErrorsDependOnRedaction:
    """The headline subscribe test passes with `redact_paths` stubbed to the
    identity, because clone classification short-circuits to a fixed literal.
    These cases return the service's own text, so a clean body proves
    redaction ran — stub `redact_paths` and they go red."""

    def test_fork_error_with_spaced_path_is_fully_redacted(self, client_factory, tmp_path):
        leaky = (
            "fatal: could not create work tree dir "
            f"'{tmp_path}/My Docs/owner/repo': Permission denied\n"
        )
        svc = MagicMock(spec=RepoService)
        svc._github_token = "ghp_test"
        svc.fork_and_subscribe.return_value = {"success": False, "error": leaky}
        client = client_factory(svc)

        r = client.post("/api/repos/fork", json={"remote_url": "https://github.com/owner/repo"})

        assert r.status_code == 400
        assert str(tmp_path) not in r.text
        assert "My Docs" not in r.text
        assert "Docs" not in r.text
        # ...and the actionable part survives.
        assert "Permission denied" in r.json()["detail"]["message"]

    def test_pr_error_keeps_the_remote_url_but_drops_the_path(self, client_factory, tmp_path):
        leaky = (
            "fatal: unable to access 'https://github.com/owner/repo/': "
            f"could not lock config file {tmp_path}/owner/repo/.git/config\n"
        )
        svc = MagicMock(spec=RepoService)
        svc._github_token = "ghp_test"
        svc.create_pr.return_value = {"success": False, "error": leaky}
        client = client_factory(svc)

        r = client.post("/api/repos/owner/repo/pr", json={"title": "T", "body": "B"})

        assert r.status_code == 400
        message = r.json()["detail"]["message"]
        assert str(tmp_path) not in message
        assert "https://github.com/owner/repo/" in message, (
            "the caller's own remote URL is the actionable part and must survive"
        )


class TestSyncEndpointDisclosure:
    """Finding 5: `RepoService.sync` returns `{"success": True, "repos":
    {name: {"success": False, "error": ...}}}`, so a nested per-repo error is
    serialised verbatim at 200, never reaching `_error_detail`."""

    def test_nested_per_repo_error_is_sanitised(self, client_factory, tmp_path):
        leaky = f"Pull failed: fatal: cannot open '{tmp_path}/owner/repo/.git/config'\n"
        svc = MagicMock(spec=RepoService)
        svc._github_token = "ghp_test"
        svc.sync.return_value = {
            "success": True,
            "repos": {"owner/repo": {"success": False, "error": leaky}},
        }
        client = client_factory(svc)

        r = client.post("/api/repos/owner/repo/sync")

        assert r.status_code == 200
        assert str(tmp_path) not in r.text, f"nested error leaked the server path: {r.text!r}"
        nested = r.json()["repos"]["owner/repo"]
        assert nested["success"] is False
        assert "cannot open" in nested["error"]


class TestForkAndPRDisclosure:
    """Criterion 5: fork (#52) and pr (#53) route errors through the same
    sanitiser."""

    def test_fork_error_is_sanitised(self, client_factory, tmp_path):
        leaky = f"Cloning into '{tmp_path}/owner/repo'...\nfatal: repository not found\n"
        svc = MagicMock(spec=RepoService)
        svc._github_token = "ghp_test"
        svc.fork_and_subscribe.return_value = {"success": False, "error": leaky}
        client = client_factory(svc)

        r = client.post("/api/repos/fork", json={"remote_url": "https://github.com/owner/repo"})

        assert r.status_code == 400
        assert str(tmp_path) not in r.text
        assert "Cloning into" not in r.text

    def test_pr_error_is_sanitised(self, client_factory, tmp_path):
        leaky = f"fatal: cannot open '{tmp_path}/owner/repo/.git/config'\n"
        svc = MagicMock(spec=RepoService)
        svc._github_token = "ghp_test"
        svc.create_pr.return_value = {"success": False, "error": leaky}
        client = client_factory(svc)

        r = client.post("/api/repos/owner/repo/pr", json={"title": "T", "body": "B"})

        assert r.status_code == 400
        assert str(tmp_path) not in r.text

    def test_fork_error_redacts_the_services_token(self, client_factory, tmp_path):
        """`_error_detail` called `sanitize_error(str(raw))` with no token,
        while every other call site passes one."""
        leaky = "fatal: unable to access 'https://oauth2:ghp_secret123@github.com/o/r/'\n"
        svc = MagicMock(spec=RepoService)
        svc._github_token = "ghp_secret123"
        svc.fork_and_subscribe.return_value = {"success": False, "error": leaky}
        client = client_factory(svc)

        r = client.post("/api/repos/fork", json={"remote_url": "https://github.com/owner/repo"})

        assert r.status_code == 400
        assert "ghp_secret123" not in r.text


_ABS_PATH_MARKERS = ("/", "~")


def _looks_absolute(value: str) -> bool:
    """True if `value` has the shape of an absolute filesystem path: a
    leading `/`, a leading `~`, or a Windows drive letter (`C:\\...`)."""
    if not isinstance(value, str) or not value:
        return False
    if value[0] in _ABS_PATH_MARKERS:
        return True
    return len(value) >= 3 and value[1] == ":" and value[2] in ("\\", "/")


def _assert_no_absolute_paths(obj, path=""):
    """Recursively walk a JSON-able structure and assert no string value has
    the shape of an absolute path. Asserts the property, not one hardcoded
    temp path, so it holds on any machine."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            _assert_no_absolute_paths(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            _assert_no_absolute_paths(value, f"{path}[{i}]")
    elif isinstance(obj, str):
        assert not _looks_absolute(obj), f"absolute-path-shaped value at {path!r}: {obj!r}"


class TestSuccessBodyDisclosure:
    """Issue #195 -- the success-path twin of #161: `RepoInfo.local_path` and
    the `path` key in `subscribe`/`fork` success bodies carried the server's
    absolute workspace path. The maintainer's decision (2026-09-20): relativize
    to the workspace root (`owner/repo_name`), not drop or opaque-handle --
    `local_path` is public REST response shape an external consumer may read.

    Internal callers (repo_service.py:189, :221, :302, :347; config.py:682)
    consume these fields as absolute paths from the DB row or the service's
    own dict, which are untouched here -- only what crosses the HTTP boundary
    is relativized. See `_repo_dict_to_info` and the endpoint handlers in
    `pyrite/server/endpoints/repos.py`.
    """

    def test_list_repos_local_path_is_relative(self, client_factory, workspace, tmp_path):
        abs_path = workspace / "owner" / "repo"
        svc = MagicMock(spec=RepoService)
        svc._github_token = None
        svc.config = MagicMock()
        svc.config.settings.workspace_path = workspace
        svc.list_repos.return_value = [
            {
                "id": 1,
                "name": "owner/repo",
                "local_path": str(abs_path),
                "owner": "owner",
            }
        ]
        client = client_factory(svc)

        r = client.get("/api/repos")

        assert r.status_code == 200
        body = r.json()
        _assert_no_absolute_paths(body)
        assert body["repos"][0]["local_path"] == "owner/repo"

    def test_get_repo_local_path_is_relative(self, client_factory, workspace):
        abs_path = workspace / "owner" / "repo"
        svc = MagicMock(spec=RepoService)
        svc._github_token = None
        svc.config = MagicMock()
        svc.config.settings.workspace_path = workspace
        svc.get_repo_status.return_value = {
            "id": 1,
            "name": "owner/repo",
            "local_path": str(abs_path),
            "current_branch": "main",
        }
        client = client_factory(svc)

        r = client.get("/api/repos/owner/repo")

        assert r.status_code == 200
        body = r.json()
        _assert_no_absolute_paths(body)
        assert body["local_path"] == "owner/repo"

    def test_subscribe_success_path_is_relative(self, client_factory, workspace):
        abs_path = workspace / "owner" / "repo"
        svc = MagicMock(spec=RepoService)
        svc._github_token = None
        svc.config = MagicMock()
        svc.config.settings.workspace_path = workspace
        svc.subscribe.return_value = {
            "success": True,
            "repo": "owner/repo",
            "path": str(abs_path),
            "kbs": ["some-kb"],
            "entries_indexed": 3,
        }
        client = client_factory(svc)

        r = client.post(
            "/api/repos/subscribe",
            json={"remote_url": "https://github.com/owner/repo"},
        )

        assert r.status_code == 200
        body = r.json()
        _assert_no_absolute_paths(body)
        assert body["path"] == "owner/repo"

    def test_fork_success_path_is_relative(self, client_factory, workspace):
        abs_path = workspace / "myfork" / "repo"
        svc = MagicMock(spec=RepoService)
        svc._github_token = "ghp_test"
        svc.config = MagicMock()
        svc.config.settings.workspace_path = workspace
        svc.fork_and_subscribe.return_value = {
            "success": True,
            "repo": "myfork/repo",
            "path": str(abs_path),
            "kbs": [],
            "is_fork": True,
            "upstream": "owner/repo",
        }
        client = client_factory(svc)

        r = client.post("/api/repos/fork", json={"remote_url": "https://github.com/owner/repo"})

        assert r.status_code == 200
        body = r.json()
        _assert_no_absolute_paths(body)
        assert body["path"] == "myfork/repo"

    def test_relativize_falls_back_gracefully_outside_workspace(self, client_factory, tmp_path):
        """A path the workspace root cannot be relative to (e.g. legacy data
        from a moved workspace) must not raise -- and must still not leak the
        absolute value in a way an external caller could use to learn server
        layout. It's replaced by an opaque marker rather than crashing."""
        outside = tmp_path / "elsewhere" / "owner" / "repo"
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        svc = MagicMock(spec=RepoService)
        svc._github_token = None
        svc.config = MagicMock()
        svc.config.settings.workspace_path = workspace
        svc.list_repos.return_value = [{"id": 1, "name": "owner/repo", "local_path": str(outside)}]
        client = client_factory(svc)

        r = client.get("/api/repos")

        assert r.status_code == 200
        body = r.json()
        _assert_no_absolute_paths(body)


class TestErrorDetailHygiene:
    """Should-fix items: the public code set is closed."""

    def test_unknown_error_code_is_not_echoed_to_the_caller(self, client_factory):
        svc = MagicMock(spec=RepoService)
        svc._github_token = "ghp_test"
        svc.fork_and_subscribe.return_value = {
            "success": False,
            "error": "nope",
            "error_code": "SOMETHING_INTERNAL_1234",
        }
        client = client_factory(svc)

        r = client.post("/api/repos/fork", json={"remote_url": "https://github.com/owner/repo"})

        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "FORK_FAILED"
        assert "SOMETHING_INTERNAL_1234" not in r.text

    def test_known_error_code_is_passed_through(self, client_factory):
        svc = MagicMock(spec=RepoService)
        svc._github_token = "ghp_test"
        svc.fork_and_subscribe.return_value = {
            "success": False,
            "error": "nope",
            "error_code": "AUTH_REQUIRED",
        }
        client = client_factory(svc)

        r = client.post("/api/repos/fork", json={"remote_url": "https://github.com/owner/repo"})

        assert r.json()["detail"]["code"] == "AUTH_REQUIRED"
