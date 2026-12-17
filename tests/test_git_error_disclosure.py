"""GitService error sanitisation, classification, and local/network output tests.

Pure unit tests of ``GitService`` split out of ``tests/test_repo_error_disclosure.py``
(#2521) so the REST disclosure tests stay free of ``GitService`` mocks while
these recorded-stderr unit tests stay explicitly guarded under
``_NO_NETWORK_CLONE_FILES`` and ``experimental_surface.py`` (``ESCAPE``).

Every git call here is stubbed with *recorded* stderr shapes (captured from
real git 2.x on 2026-09-18); nothing in this file clones a real repository or
writes outside ``tmp_path``.
"""

from __future__ import annotations

import logging
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from pyrite.services.acting import local_process
from pyrite.services.git_service import GitService
from tests._git_plans import allowed_remote_plan

# --- Recorded git stderr shapes -------------------------------------------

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

STDERR_AUTH_NO_USERNAME = (
    "Cloning into '{dest}'...\n"
    "fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"
)

STDERR_BRANCH_NOT_FOUND = (
    "Cloning into '{dest}'...\n"
    "warning: Could not find remote branch no-such-branch to clone.\n"
    "fatal: Remote branch no-such-branch not found in upstream origin\n"
)

# Real, non-clone git failures. Both return git's own words to the CLI operator
# and a classified message to network callers.
STDERR_PULL_MERGE_CONFLICT = (
    "error: Your local changes to the following files would be overwritten by merge:\n"
    "\tnotes/inbox.md\n"
    "Please commit your changes or stash them before you merge.\n"
    "Aborting\n"
)

STDERR_PUSH_REJECTED = (
    "To https://github.com/owner/repo.git\n"
    " ! [rejected]        main -> main (fetch first)\n"
    "error: failed to push some refs to 'https://github.com/owner/repo.git'\n"
    "hint: Updates were rejected because the tip of your current branch is behind\n"
    "hint: its remote counterpart. Integrate the remote changes (e.g.\n"
    "hint: 'git pull ...') before pushing again.\n"
    "hint: See the 'Note about fast-forwards' in 'git push --help' for details.\n"
)

# git's wording when the *local* remote is missing — nothing to do with a
# remote repository being absent or the credentials being wrong.
STDERR_NO_REMOTE = (
    "fatal: 'origin' does not appear to be a git repository\n"
    "fatal: Could not read from remote repository.\n"
    "\n"
    "Please make sure you have the correct access rights\n"
    "and the repository exists.\n"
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


def _fake_failing_run(stderr: str):
    """A subprocess.run stub that fails whatever git command it is given."""

    def _run(cmd, *args, **kwargs):
        result = MagicMock(spec=subprocess.CompletedProcess)
        result.returncode = 1
        result.stdout = ""
        result.stderr = stderr
        return result

    return _run


@pytest.fixture
def git_url_lookups_answered_directly(monkeypatch):
    """For the classes below whose subprocess stubs fail every git command:
    the host rule's own local lookups (insteadOf expansion, a remote's
    configured URLs) are answered from the URL itself, so the stubbed failure
    is the clone/pull/push's. The rule still checks every URL string; its
    lookups are tested in tests/test_git_destinations_are_allowed.py."""
    monkeypatch.setattr(GitService, "_effective_url", staticmethod(lambda url, cwd=None: url))
    monkeypatch.setattr(GitService, "_remote_plan", staticmethod(allowed_remote_plan))
    monkeypatch.setattr(GitService, "_pull_remote", staticmethod(lambda path: "origin"))


class TestSanitiser:
    """Criterion 1: a path-redacting step additive to _sanitize_output."""

    def test_absolute_path_is_replaced_with_placeholder(self, tmp_path):
        dest = tmp_path / "owner" / "repo"
        raw = STDERR_REPO_NOT_FOUND.format(dest=dest)

        safe = GitService.sanitize_error(raw, token=None)

        assert str(tmp_path) not in safe
        assert str(dest) not in safe
        assert "Cloning into" not in safe

    def test_token_redaction_is_preserved(self, tmp_path):
        raw = f"Cloning into '{tmp_path}/o/r'...\nfatal: bad token ghp_secret123\n"

        safe = GitService.sanitize_error(raw, token="ghp_secret123")

        assert "ghp_secret123" not in safe
        assert str(tmp_path) not in safe

    def test_windows_style_absolute_path_is_replaced(self):
        # NOT a "Cloning into" line: the narration regex deletes those whole,
        # so the Windows arm of the path regex was never exercised.
        raw = "fatal: could not create work tree dir 'C:\\Users\\alice\\.pyrite\\repos\\o\\r'\n"

        safe = GitService.sanitize_error(raw, token=None)

        assert "C:\\Users\\alice" not in safe
        assert "alice" not in safe
        assert "could not create work tree dir" in safe

    def test_sanitize_output_still_exists_and_redacts_tokens(self):
        assert GitService._sanitize_output("err ghp_x", "ghp_x") == "err ***"


class TestSanitiserPreservesURLs:
    """Finding 3: `_ABS_PATH_RE` must not eat scheme-qualified URLs or
    scp-style remotes — that mangled text is what fork (#52) and pr (#53)
    callers actually receive, since only clone is classified."""

    @pytest.mark.parametrize(
        ("raw", "must_survive"),
        [
            (
                "fatal: repository 'https://github.com/owner/repo/' not found\n",
                "https://github.com/owner/repo/",
            ),
            (
                "fatal: Could not read from remote repository ssh://git@github.com/owner/repo.git\n",
                "ssh://git@github.com/owner/repo.git",
            ),
            (
                "fatal: 'git@github.com:owner/repo.git' does not appear to be a git repository\n",
                "git@github.com:owner/repo.git",
            ),
            (
                "hint: See https://docs.github.com/articles/about-remote-repositories\n",
                "https://docs.github.com/articles/about-remote-repositories",
            ),
        ],
    )
    def test_urls_survive_redaction(self, raw, must_survive):
        safe = GitService.sanitize_error(raw, token=None)

        assert must_survive in safe, f"URL mangled by path redaction: {safe!r}"


class TestSanitiserPathsWithSpaces:
    """Finding 4: a path containing a space must be redacted whole — the first
    pass left `'<path> Docs<path>'`, leaking a directory name."""

    def test_quoted_path_with_space_is_fully_redacted(self):
        raw = (
            "fatal: could not create work tree dir "
            "'/Users/alice/My Docs/repos/o/r': Permission denied\n"
        )

        safe = GitService.sanitize_error(raw, token=None)

        assert "My Docs" not in safe
        assert "Docs" not in safe
        assert "alice" not in safe
        assert "Permission denied" in safe

    def test_unquoted_path_with_space_is_fully_redacted(self):
        raw = "fatal: cannot access /Users/alice/My Docs/repos/o/r: Permission denied\n"

        safe = GitService.sanitize_error(raw, token=None)

        assert "Docs" not in safe
        assert "alice" not in safe
        assert "Permission denied" in safe

    def test_windows_path_with_space_is_fully_redacted(self):
        raw = "fatal: cannot open 'C:\\Users\\alice\\My Docs\\repos\\o\\r\\.git'\n"

        safe = GitService.sanitize_error(raw, token=None)

        assert "Docs" not in safe
        assert "repos" not in safe
        assert "alice" not in safe

    def test_tilde_path_with_space_is_fully_redacted(self):
        raw = "fatal: cannot open '~/My Docs/repos/o/r/.git': No such file\n"

        safe = GitService.sanitize_error(raw, token=None)

        assert "Docs" not in safe
        assert "No such file" in safe


class TestErrorClassification:
    """Criterion 3: three actionable failures map to three stable codes."""

    @pytest.mark.parametrize(
        ("template", "expected_code"),
        [
            (STDERR_REPO_NOT_FOUND, "REPO_NOT_FOUND"),
            (STDERR_AUTH_FAILED, "AUTH_REQUIRED"),
            (STDERR_AUTH_NO_USERNAME, "AUTH_REQUIRED"),
            (STDERR_BRANCH_NOT_FOUND, "BRANCH_NOT_FOUND"),
        ],
    )
    def test_classify(self, tmp_path, template, expected_code):
        raw = template.format(dest=tmp_path / "owner" / "repo")

        code, message = GitService.classify_git_error(raw, token=None)

        assert code == expected_code
        assert str(tmp_path) not in message
        assert "Cloning into" not in message

    def test_codes_are_distinct(self, tmp_path):
        codes = {
            GitService.classify_git_error(t.format(dest=tmp_path / "o" / "r"), None)[0]
            for t in (STDERR_REPO_NOT_FOUND, STDERR_AUTH_FAILED, STDERR_BRANCH_NOT_FOUND)
        }
        assert len(codes) == 3

    def test_unknown_stderr_falls_back_without_leaking(self, tmp_path):
        raw = f"Cloning into '{tmp_path}/o/r'...\nfatal: something entirely new\n"

        code, message = GitService.classify_git_error(raw, token=None)

        assert code == "CLONE_FAILED"
        assert str(tmp_path) not in message

    def test_branch_pattern_is_matched_before_repo_pattern(self, tmp_path):
        """Pattern order is load-bearing: git says "Remote branch X not found
        in upstream origin", which a looser "not found" reading would swallow
        into REPO_NOT_FOUND. Pins the order against a reorder."""
        raw = STDERR_BRANCH_NOT_FOUND.format(dest=tmp_path / "o" / "r")

        code, _message = GitService.classify_git_error(raw, token=None)

        assert code == "BRANCH_NOT_FOUND"
        assert code != "REPO_NOT_FOUND"

    def test_missing_local_remote_is_not_repo_not_found(self):
        """Finding 2: `does not appear to be a git repository` is what git says
        when the *local* remote is missing (a push from a KB with no remote).
        Telling that user "Repository not found, or the configured credentials
        cannot see it" is false on both halves."""
        code, message = GitService.classify_git_error(STDERR_NO_REMOTE, token=None)

        assert code != "REPO_NOT_FOUND"
        assert "credentials cannot see it" not in message


@pytest.mark.usefixtures("git_url_lookups_answered_directly")
class TestCloneLogsFullStderr:
    """Criterion 4: the operator still gets everything the body omits."""

    def test_clone_logs_raw_stderr_at_warning(self, tmp_path, caplog):
        dest = tmp_path / "owner" / "repo"
        raw = STDERR_REPO_NOT_FOUND.format(dest=dest)

        with (
            patch("subprocess.run", _fake_clone_run(STDERR_REPO_NOT_FOUND)),
            caplog.at_level(logging.WARNING, logger="pyrite.services.git_service"),
        ):
            success, message = GitService.clone(
                "https://github.com/owner/repo", dest, branch="main"
            )

        assert success is False
        assert str(dest) not in message
        assert "Cloning into" not in message

        carrying = [r for r in caplog.records if "Repository not found" in r.getMessage()]
        assert carrying, "the raw stderr must reach the log"
        assert all(r.levelno == logging.WARNING for r in carrying), (
            "the record carrying the stderr must be at WARNING, not DEBUG: "
            f"{[(r.levelname, r.getMessage()[:60]) for r in carrying]}"
        )

        logged = "\n".join(r.getMessage() for r in carrying)
        assert str(dest) in logged, "the operator must still see the real path"
        assert raw.strip().splitlines()[-1] in logged


@pytest.mark.usefixtures("git_url_lookups_answered_directly")
class TestPullAndPushReturnGitsOwnWords:
    """Finding 1, as ADR-0052 N3 now holds it: `pull`/`push` give the local
    process (the CLI operator, who has no server log to read) git's own text,
    token removed, not a canned "see the server log". A network caller gets
    Pyrite's classification instead: a code and Pyrite's sentence, never
    git's words (``tests/test_git_output_reaches_only_the_local_process.py``)."""

    def _repo(self, tmp_path):
        path = tmp_path / "repo"
        path.mkdir()
        (path / ".git").mkdir()
        return path

    def _push(self, repo, stderr):
        with (
            patch.object(GitService, "is_git_repo", return_value=True),
            patch.object(GitService, "_checked_out_branch", return_value="main"),
            # push checks its remote against `git remote` and its branch
            # with `git check-ref-format` first; this test is about what
            # it reports when the push itself fails.
            patch.object(GitService, "list_remotes", return_value={"origin"}),
            patch.object(GitService, "is_valid_branch_name", return_value=True),
            patch("subprocess.run", _fake_failing_run(stderr)),
        ):
            return GitService.push(repo)

    @pytest.mark.control(
        reason="the local process kept git's words before; pinned so it still does"
    )
    def test_pull_surfaces_merge_conflict_stderr_locally(self, tmp_path):
        with (
            local_process(True),
            patch("subprocess.run", _fake_failing_run(STDERR_PULL_MERGE_CONFLICT)),
        ):
            success, message = GitService.pull(self._repo(tmp_path))

        assert success is False
        assert "would be overwritten by merge" in message, (
            f"the real git error must surface, not a canned string: {message!r}"
        )
        assert "see the server log" not in message

    def test_pull_classifies_merge_conflict_for_a_network_caller(self, tmp_path):
        with patch("subprocess.run", _fake_failing_run(STDERR_PULL_MERGE_CONFLICT)):
            outcome = GitService.pull(self._repo(tmp_path))

        assert outcome.ok is False
        assert outcome.code == "LOCAL_CHANGES_WOULD_BE_OVERWRITTEN"
        assert "would be overwritten by merge" not in outcome.shown()
        assert str(tmp_path) not in outcome.shown()

    @pytest.mark.control(
        reason="the local process kept git's words before; pinned so it still does"
    )
    def test_push_surfaces_rejected_stderr_locally(self, tmp_path):
        with local_process(True):
            success, message = self._push(self._repo(tmp_path), STDERR_PUSH_REJECTED)

        assert success is False
        assert "tip of your current branch is behind" in message, (
            f"the real git error must surface, not a canned string: {message!r}"
        )
        assert "see the server log" not in message
        assert "https://github.com/owner/repo.git" in message

    def test_push_rejection_is_classified_for_a_network_caller(self, tmp_path):
        outcome = self._push(self._repo(tmp_path), STDERR_PUSH_REJECTED)

        assert outcome.ok is False
        assert outcome.code == "PUSH_REJECTED_NON_FAST_FORWARD"
        assert "tip of your current branch is behind" not in outcome.shown()
        assert str(tmp_path) not in outcome.shown()

    def test_push_with_no_remote_says_so(self, tmp_path):
        """Finding 2, end to end: a push from a KB with no remote must not be
        reported as "Repository not found, or the configured credentials
        cannot see it", to either reader."""
        repo = self._repo(tmp_path)
        with local_process(True):
            success, message = self._push(repo, STDERR_NO_REMOTE)
        assert success is False
        assert "does not appear to be a git repository" in message
        assert "credentials cannot see it" not in message

        outcome = self._push(repo, STDERR_NO_REMOTE)
        assert outcome.code == "PUSH_FAILED"
        assert "credentials cannot see it" not in outcome.shown()

    def test_pull_still_removes_tokens(self, tmp_path):
        stderr = (
            f"fatal: unable to access 'https://oauth2:ghp_secret123@github.com/o/r/': "
            f"could not lock config file {tmp_path}/repo/.git/config\n"
        )
        repo = self._repo(tmp_path)
        with patch("subprocess.run", _fake_failing_run(stderr)):
            network = GitService.pull(repo, token="ghp_secret123")
            with local_process(True):
                success, message = GitService.pull(repo, token="ghp_secret123")

        assert success is False
        assert "ghp_secret123" not in message
        assert "could not lock config file" in message
        assert "ghp_secret123" not in network.shown()
        assert str(tmp_path) not in network.shown()
        assert "could not lock config file" not in network.shown()


def test_no_second_clone_implementation_returning_raw_stderr():
    """`github_auth.clone_private_repo` was a second, dead clone path that
    returned `f"Clone failed: {result.stderr}"` — raw, path-bearing, bypassing
    every control in GitService. Nothing called it; it is gone, and must not
    come back as a way around the sanitiser."""
    import pyrite.github_auth as github_auth

    assert not hasattr(github_auth, "clone_private_repo")


def test_no_second_pull_implementation_returning_raw_stderr():
    """`github_auth.pull_repo` was the same shape of hole as
    `clone_private_repo`: a second, dead `git pull` that returned
    `f"Pull failed: {result.stderr}"` with only the token replaced, so the
    message carried absolute paths and bypassed `GitService.sanitize_error`.

    `git grep pull_repo` found only the definition, so there was no caller to
    migrate and it is gone rather than routed through the sanitiser. It must
    not come back as a way around the redaction (#185)."""
    import pyrite.github_auth as github_auth

    assert not hasattr(github_auth, "pull_repo")


@pytest.mark.usefixtures("git_url_lookups_answered_directly")
class TestGitMessagePrefixHygiene:
    """Messages returned by GitService.clone/push are not double-prefixed."""

    def test_clone_message_is_not_double_prefixed(self, tmp_path):
        with patch("subprocess.run", _fake_clone_run(STDERR_REPO_NOT_FOUND)):
            success, message = GitService.clone(
                "https://github.com/owner/repo", tmp_path / "o" / "r"
            )

        assert success is False
        assert not message.startswith("Clone failed: Repository not found"), (
            f"double prefix: {message!r}"
        )

    def test_push_message_is_not_double_prefixed(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        with (
            patch.object(GitService, "is_git_repo", return_value=True),
            patch.object(GitService, "_checked_out_branch", return_value="main"),
            # push checks its remote against `git remote` and its branch
            # with `git check-ref-format` first; this test is about what
            # it reports when the push itself fails.
            patch.object(GitService, "list_remotes", return_value={"origin"}),
            patch.object(GitService, "is_valid_branch_name", return_value=True),
            patch("subprocess.run", _fake_failing_run(STDERR_PUSH_REJECTED)),
        ):
            success, message = GitService.push(repo)

        assert success is False
        assert message.count("Push failed:") <= 1
