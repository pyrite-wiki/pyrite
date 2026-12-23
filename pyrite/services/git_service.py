"""
Git Service — Low-level git operations via subprocess.

Pure git plumbing wrapper with no DB or config dependencies.
A token reaches git only through an inline credential helper (never argv, a remote URL or
a config file).
"""

import contextlib
import logging
import os
import posixpath
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, TypedDict
from urllib.parse import ParseResult, SplitResult, urlparse, urlsplit, urlunsplit

from ..config import DEFAULT_GIT_ALLOWED_HOSTS, GitCredential, GitIdentity, url_path_is_plain
from ..exceptions import InvalidGitRefError, RemoteNotAllowedError, outside_text
from ..utils.egress import github_client
from ..utils.git_hardening import CLOSED_SSH_OPTIONS, compose_git_env, git_env, ssh_command
from .acting import is_local_process

__all__ = ["GitOutcome", "GitRun", "GitService", "RemoteNotAllowedError", "run_git"]

logger = logging.getLogger(__name__)

_GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})


def _is_github_host(parts: SplitResult | ParseResult) -> bool:
    """Whether a parsed https URL's host is GitHub's. The host text in the
    netloc (after any userinfo) must be ASCII, checked before lower-casing,
    which folds some non-ASCII letters into ASCII ("\u212a" to "k"): the
    one-ASCII-form rule holds here by construction."""
    return parts.netloc.rpartition("@")[2].isascii() and (
        (parts.hostname or "").lower() in _GITHUB_HOSTS
    )


_GITHUB_SSH_PREFIX = "git@github.com:"

# The environment variable that carries a token to the inline helper.
_TOKEN_ENV = "PYRITE_GIT_TOKEN"
# An inline credential helper: answers ``get`` from the command's environment
# and ignores ``store`` and ``erase``, so a token is never kept anywhere.
_USERNAME_ENV = "PYRITE_GIT_USERNAME"
_CREDENTIAL_HELPER = (
    '!f() { test "$1" = get && echo "username=${'
    + _USERNAME_ENV
    + ':-oauth2}" && echo "password=$'
    + _TOKEN_ENV
    + '"; }; f'
)


#: What a result says in place of git's stderr or an OS error: that text names
#: server paths and is the operator's (it is logged, ``_log_git_failure``).
_GIT_SEE_LOG = "The server log has git's message."

_IDENTITY_FALLBACK_WARNED = False


def _log_git_failure(what: str, where: Path | str, text: str) -> None:
    """Log the text git (or the OS) gave for a failed command, for the operator."""
    logger.warning("%s failed in %s: %s", what, where, (text or "").strip())


#: Held by the two constructors of a `_NetworkPlan` alone (`_network_plan`,
#: `_exempt_plan`); `_network_git_env` refuses a plan without it, so a plan
#: assembled anywhere else never becomes an environment.
#: ``tests/test_kb_repo_git_commands_are_hardened.py`` checks no other code
#: names it or builds a plan.
_PLAN_SEAL = object()


class _NetworkPlan(NamedTuple):
    """What one git network command (clone, pull, push) runs with, built only
    by `GitService._network_plan` after the host rule passed: the transport
    guards and the one credential it may use. `_network_git_env` turns it
    into the command's environment."""

    env: dict[str, str]
    config: tuple[tuple[str, str], ...]
    #: Which credential the command carries: "none", "caller-token",
    #: "operator-token", "operator-ssh-key" or "operator-exempt" (the local
    #: operator's own push, with their own git setup).
    credential: str
    seal: object = None


# GitHub owner/repo names: alphanumerics plus . _ - and never a leading "-",
# which git would read as an option, nor a leading ".": the names become
# directories under the workspace root, and "." / ".." / hidden names must
# not.
_GITHUB_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")

# Every git network operation Pyrite runs (clone, pull, push; only the local
# operator's own `pyrite kb push` is exempt) is checked against the host rule
# before git runs (`GitService._network_plan`), and git then runs with:
#  * its own transports limited to https (or ssh, for an operator ssh key);
#  * Git LFS transfers off: Pyrite reads and writes plain files, never LFS
#    objects;
#  * HTTP redirects not followed (-c http.followRedirects=false, written out
#    in each command) and, for a network caller, http.proxy set to the
#    operator's git_proxy or reset to none.
# These are generic -c settings. A URL-specific setting in the repository's
# own config (http.<url>.followRedirects, http.<url>.proxy, and
# remote.<name>.proxy) ranks above them, and that config is still read
# (ADR-0052 "Limits"): a repository whose local config says otherwise for its
# own remote is followed. What the rule holds is the host and transport of the
# URL git is given and the credential sent with it, not every hop after.
_ALLOWED_GIT_PROTOCOLS = "https"
# An ssh remote: a user name and a host name as git's own ssh transport
# accepts them, never one that ssh could read as an option.
_SSH_USER_RE = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._-]*")
_SSH_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*")
# A path segment that is "." or "..", spelled literally or percent-encoded:
# git normalises them away, so the repository fetched would not be the one
# the URL appears to name.
_DOT_SEGMENT_RE = re.compile(r"(?:^|/)(?:\.|%2e){1,2}(?:/|$)", re.IGNORECASE)
_REDIRECT_RE = re.compile(r"The requested URL returned error: 30[0-8]\b")
_REDIRECT_MESSAGE = (
    "The remote answered with a redirect, which Pyrite does not follow; "
    "use the repository's current URL"
)

# --- Error disclosure control (CodeQL py/stack-trace-exposure #51/#52/#53) ---
#
# git's stderr is written for the operator at a terminal, not for a remote
# API caller: its very first line is "Cloning into '<absolute dest>'...",
# which hands a write-tier caller the server's filesystem layout ($HOME, the
# workspace root). `_sanitize_output` already removed tokens; these remove
# paths, and `classify_git_error` keeps the message actionable by mapping the
# three failures a caller can do something about onto stable codes.

# Lines that exist only to narrate local filesystem work.
_PATH_NARRATION_RE = re.compile(
    r"^\s*(Cloning into|Checking out files|Updating files|Resolving deltas|"
    r"Receiving objects|Counting objects|Compressing objects|remote: Enumerating)\b.*$",
    re.MULTILINE,
)
_PATH_PLACEHOLDER = "<path>"

# Absolute filesystem paths, in the three shapes git prints them.
#
# Two things the first pass got wrong, both reproduced by the cold read:
#
#  * A bare `/...` run also matches the path portion of a URL, so
#    `repository 'https://github.com/owner/repo/' not found` became
#    `repository 'http<path>' not found` and `git@github.com:owner/repo.git`
#    became `git@github.com:owner<path>`. Those URLs are the caller's *own*
#    input and disclose nothing; they are also the only actionable part of a
#    fork (#52) or pr (#53) error, which is unclassified and returned as text.
#    `(?<![\w:@.-])` refuses a match that continues a scheme, a host or an
#    scp-style `host:path`.
#
#  * A path containing a space was truncated at the space, leaking the rest
#    of the directory name (`'/Users/alice/My Docs/repos/o/r'` →
#    `'<path> Docs<path>'`). Quoted paths are therefore matched to the closing
#    quote, and unquoted ones may absorb spaces up to a `:` or end of line.
#
# Matched in order; the first alternative that fits wins.
_PATH_BODY = r"(?:[A-Za-z]:[\\/]|~/|/)"
_ABS_PATH_RE = re.compile(
    # Quoted: '/a/b c/d' or "C:\a\b c" — redact everything to the closing quote.
    rf"(?<=')(?<![\w:@.-]')(?!//){_PATH_BODY}[^'\n]*(?=')"
    rf"|(?<=\")(?!//){_PATH_BODY}[^\"\n]*(?=\")"
    # Unquoted: absorb spaces, but stop at a `:` (git's "<path>: reason"),
    # a quote, or end of line.
    rf"|(?<![\w:@.\-/]){_PATH_BODY}(?!/)[^\s'\"<>|:\n]*"
    rf"(?:[ \t]+[^\s'\"<>|:\n]+)*"
)

# Order is significant: the first match wins, and the branch and auth shapes
# are the specific ones ("Remote branch X not found in upstream origin" would
# otherwise be swallowed by a looser "not found" reading).
_GIT_ERROR_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("REMOTE_REDIRECTED", _REDIRECT_RE, _REDIRECT_MESSAGE),
    (
        "BRANCH_NOT_FOUND",
        re.compile(
            r"Remote branch .* not found|Could not find remote branch|"
            r"couldn't find remote ref",
            re.IGNORECASE,
        ),
        "Branch not found in the remote repository",
    ),
    (
        "AUTH_REQUIRED",
        re.compile(
            r"Authentication failed|could not read Username|could not read Password|"
            r"Invalid username or (token|password)|Permission denied \(publickey\)|"
            r"terminal prompts disabled|HTTP Basic: Access denied",
            re.IGNORECASE,
        ),
        "Authentication required — connect or refresh the GitHub credentials",
    ),
    (
        "REPO_NOT_FOUND",
        # `does not appear to be a git repository` is deliberately NOT here:
        # git says that when the *local* remote is missing (`fatal: 'origin'
        # does not appear to be a git repository`, i.e. a push from a KB with
        # no remote configured), so mapping it to REPO_NOT_FOUND told the user
        # "Repository not found, or the configured credentials cannot see it"
        # — false on both halves.
        re.compile(
            r"repository .* not found|Repository not found|remote: Not Found",
            re.IGNORECASE,
        ),
        "Repository not found, or the configured credentials cannot see it",
    ),
)
_GIT_ERROR_FALLBACK = ("CLONE_FAILED", "Git operation failed — see the server log for details")

# Outcome shapes a caller acts on differently, read from git's output (both
# streams: a pull's conflicts are on stdout). Checked before the shared
# patterns above, for the operations that name them.
#: git's own words for a folder outside any repository: the one positive
#: "not a repository" answer (``GitService.in_repository``).
_NOT_A_REPOSITORY = re.compile(r"\bnot a git repository\b")

_NON_FAST_FORWARD = (
    "PUSH_REJECTED_NON_FAST_FORWARD",
    re.compile(
        r"\[rejected\].*\((non-fast-forward|fetch first)\)|tip of your current branch is behind",
        re.IGNORECASE,
    ),
    "The remote rejected the push: this branch is behind the remote's (not a "
    "fast-forward). Pull, then push again.",
)
_LOCAL_CHANGES = (
    "LOCAL_CHANGES_WOULD_BE_OVERWRITTEN",
    re.compile(
        r"would be overwritten by (merge|checkout)|Please commit your changes or stash them",
        re.IGNORECASE,
    ),
    "Local changes would be overwritten; commit or discard them, then try again.",
)
_PULL_CONFLICT = (
    "MERGE_CONFLICT",
    re.compile(r"^CONFLICT \(|Automatic merge failed", re.MULTILINE),
    "The pull's merge conflicts with local commits; resolve it in a local checkout.",
)
_DIVERGED = (
    "BRANCHES_DIVERGED",
    re.compile(r"divergent branches|Not possible to fast-forward", re.IGNORECASE),
    "The local and remote branches have diverged; reconcile them in a local checkout.",
)


def _see_log(sentence: str) -> str:
    return f"{sentence} {_GIT_SEE_LOG}"


# =============================================================================
# Program output: the one constructor (ADR-0052 N3, at the source)
# =============================================================================
#
# A subprocess's stdout and stderr are the program's words, written for the
# operator at a terminal. Pyrite logs them or parses them; it never hands them
# to a network caller. `run_git` is the one place a git subprocess starts in
# services, storage and server code, and its `GitRun` keeps both streams
# private: the public members are the return code, a value parsed by a
# registered parser, a classification (a code and Pyrite's sentence), a log
# line, and `local_text()`, git's words for the local process only.
# ``tests/test_program_output_is_logged_not_returned.py`` fails on any read of
# ``.stdout``/``.stderr`` outside this block and on any ``subprocess.run``
# outside `run_git`.

#: The functions `GitRun.parsed` accepts. A parser turns a command's stdout
#: into a value Pyrite chose (a hash, a list of paths, a blob's text); it is
#: registered with `@_git_parser` beside the command that uses it.
_GIT_PARSERS: set = set()


def _git_parser(fn):
    """Register `fn` as a parser of one command's stdout (see `GitRun.parsed`)."""
    _GIT_PARSERS.add(fn)
    return fn


@_git_parser
def _parse_stripped(out: str) -> str:
    """The whole output, stripped: one value (a hash, a URL, a branch name,
    a path git resolved)."""
    return out.strip()


@_git_parser
def _parse_lines(out: str) -> list[str]:
    """One value per non-empty line (paths, remote names)."""
    return [line for line in out.strip().split("\n") if line]


@_git_parser
def _parse_one_line(out: str) -> str:
    """One line with only git's line terminator removed: a directory name
    may begin or end with whitespace (`rev-parse --show-prefix`)."""
    return out.rstrip("\n")


@_git_parser
def _parse_words(out: str) -> list[str]:
    """Whitespace-separated values (URLs, which hold no whitespace)."""
    return out.split()


@_git_parser
def _parse_raw(out):
    """The bytes or text as given, for a command whose stdout is the data
    itself, never prose: a blob (`cat-file blob`), a NUL-separated listing,
    `status --porcelain`, `worktree list --porcelain`, `config --get-regexp`,
    or a diff of the KB's own files (its content, in git's diff format)."""
    return out


@dataclass(frozen=True)
class GitOutcome:
    """What a git operation answers a caller: `ok`, a stable `code`, and
    Pyrite's own `message`. Git's words ride along privately and are
    returned by `local_text()` only to the local process (the CLI, stdio
    MCP), where the operator needs them; a network caller gets `message`.

    `shown()` is the text for whoever is calling. Iterating or indexing
    gives the legacy ``(success, text)`` pair with that text."""

    ok: bool
    code: str
    message: str
    _git_words: str | None = field(default=None, repr=False, compare=False)

    def local_text(self) -> str | None:
        """Git's words (token removed), for the local process only."""
        if self._git_words and is_local_process():
            return self._git_words
        return None

    def shown(self) -> str:
        """`local_text()` for the local process, else Pyrite's `message`."""
        return self.local_text() or self.message

    def __iter__(self):
        yield self.ok
        yield self.shown()

    def __getitem__(self, index):
        return tuple(self)[index]


class GitRun:
    """The result of one `run_git`. stdout and stderr are private: read
    them through `parsed`, `classify`, `log` or `local_text`."""

    __slots__ = ("_err", "_error_text", "_out", "_token", "argv", "returncode", "timed_out")

    def __init__(
        self,
        argv: Sequence[str],
        returncode: int | None,
        out,
        err,
        token: str | None,
        *,
        timed_out: bool = False,
        error_text: str | None = None,
    ):
        self.argv = tuple(argv)
        self.returncode = returncode
        self._out = out
        self._err = err
        self._token = token
        self.timed_out = timed_out
        #: `outside_text` of the OSError/SubprocessError that stopped git, if any.
        self._error_text = error_text

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def ran(self) -> bool:
        """git started and exited (any code): not a timeout or an OS error."""
        return self.returncode is not None

    def parsed(self, parser):
        """`parser(stdout)`, for a parser registered with `@_git_parser`."""
        if parser not in _GIT_PARSERS:
            raise TypeError("GitRun.parsed takes a parser registered with @_git_parser")
        return parser(self._out)

    def _text(self) -> str:
        parts = []
        for stream in (self._err, self._out):
            if isinstance(stream, bytes):
                stream = stream.decode("utf-8", errors="replace")
            if isinstance(stream, str) and stream.strip():
                parts.append(stream.strip())
        if self._error_text:
            parts.append(self._error_text)
        text = "\n".join(parts)
        if self._token and self._token in text:
            text = text.replace(self._token, "***")
        return text

    def matches(self, pattern: re.Pattern[str]) -> bool:
        """Whether git's output (either stream) matches `pattern`."""
        return bool(pattern.search(self._text()))

    def classify(
        self,
        patterns: Sequence[tuple[str, re.Pattern[str], str]],
        fallback: tuple[str, str],
    ) -> tuple[str, str]:
        """`(code, Pyrite's sentence)` for a failure: the first of `patterns`,
        then the shared ones (redirect, branch, credentials, repository) that
        git's output matches, else `fallback`."""
        text = self._text()
        for code, pattern, message in (*patterns, *_GIT_ERROR_PATTERNS):
            if pattern.search(text):
                return code, message
        return fallback

    def log(self, what: str, where: Path | str | None = None) -> None:
        """Log git's words for the operator, token removed (never paths: the
        log is the operator's)."""
        logger.warning(
            "%s %s in %s (rc=%s): %s",
            what,
            "timed out" if self.timed_out else "failed",
            where if where is not None else "-",
            self.returncode,
            self._text(),
        )

    def local_text(self) -> str | None:
        """Git's words, token removed, for the local process only."""
        if not is_local_process():
            return None
        return self._text() or None

    def outcome(
        self,
        *,
        ok: tuple[str, str],
        failed: tuple[str, str],
        timed_out: tuple[str, str] | None = None,
        patterns: Sequence[tuple[str, re.Pattern[str], str]] = (),
        local_label: str | None = None,
        what: str = "git",
        where: Path | str | None = None,
    ) -> GitOutcome:
        """This run as a `GitOutcome`. A failure is logged; its code and
        message come from `classify`. The local process also gets git's
        words (after `local_label: ` on a failure)."""
        words = self.local_text()
        if self.ok:
            return GitOutcome(True, ok[0], ok[1], words)
        self.log(what, where)
        if self.timed_out and timed_out is not None:
            code, message = timed_out
        else:
            code, message = self.classify(patterns, failed)
        if words and local_label:
            words = f"{local_label}: {words}"
        return GitOutcome(False, code, message, words)


def run_git(
    argv: Sequence[str],
    *,
    env: dict[str, str],
    cwd: Path | str | None = None,
    timeout: float | None = None,
    text: bool = True,
    token: str | None = None,
) -> GitRun:
    """Run one git command; the one subprocess start for program output in
    services, storage and server code. Never raises for git's own failure, a
    timeout or an OS error: the `GitRun` says which (`ok`, `timed_out`,
    `ran`). `env` is required: the caller passes the environment its reach
    decided (`_git_env`, `_network_git_env`, ``git_hardening.git_env``).
    `token`, if any, is removed from every text the run gives back."""
    try:
        result = subprocess.run(
            list(argv),
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=text,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        empty = "" if text else b""
        return GitRun(argv, None, empty, empty, token, timed_out=True)
    except (subprocess.SubprocessError, OSError) as e:
        logger.warning("git could not run in %s", cwd, exc_info=True)
        empty = "" if text else b""
        return GitRun(argv, None, empty, empty, token, error_text=outside_text(e))
    return GitRun(argv, result.returncode, result.stdout, result.stderr, token)


def _git_env(*, hooks: bool = False, identity: GitIdentity | None = None) -> dict[str, str]:
    """Environment for a git subprocess: decided by the reach and hardened
    against the repository's own config and hooks (``git_hardening.git_env``).
    `identity` is the operator's `git_identity`, for a command that commits:
    a network caller's git reads it from Pyrite's own global config, so a
    repository's own ``user.*`` still wins (D-U5)."""
    return git_env(hooks=hooks, identity=identity)


def _network_git_env(plan: _NetworkPlan) -> dict[str, str]:
    """The environment of a git network command: `git_env` for the reach,
    with the plan's transport guards and credential layered on. Only a plan
    `GitService._network_plan` built is accepted."""
    if not isinstance(plan, _NetworkPlan) or plan.seal is not _PLAN_SEAL:
        raise TypeError("a network git command needs a plan from GitService._network_plan")
    return compose_git_env(plan.env, plan.config)


def _warn_identity_fallback() -> None:
    """Once per process: a network caller's commit with no `git_identity`
    falls back to the account's global identity, until 0.28.0."""
    global _IDENTITY_FALLBACK_WARNED
    if not _IDENTITY_FALLBACK_WARNED:
        _IDENTITY_FALLBACK_WARNED = True
        logger.warning(
            "settings.git_identity is unset: commits made for network callers use "
            "the server account's global git user.name/user.email. That fallback "
            "is removed in 0.28.0; set git_identity in config.yaml."
        )


# Verdicts of the version-servability check (#453). REFUSED is a positive
# fact (an unsafe stored path, or a readable file holding another entry) and
# the only verdict attribution deletes on. UNKNOWN is every case where git
# did not hand back readable text: nothing was learned, so nothing is acted on.
SERVABLE = "servable"
REFUSED = "refused"
UNKNOWN = "unknown"

# The one command that reads a file at a commit. `cat-file blob` exits 0 only
# when the commit, its trees and the blob were all read and the path names a
# blob (`git show` exits 0 on a directory and prints a tree listing). Its
# exit code is the fact; stderr is never classified, because git words
# "path absent from a readable commit" and "commit unreadable" alike (#453).
READ_BLOB_ARGV = ("git", "cat-file", "blob", "--end-of-options")
# The tree entry at a path, read before its blob: `ls-tree -z` names the
# entry's mode, so a link (120000, whose blob is its target string), a
# gitlink (160000) or a folder (040000) is told from a file. ls-tree reads its paths literally (no
# wildcards) and relative to cwd, as `<rev>:./<path>` does.
LIST_TREE_ENTRY_ARGV = ("git", "ls-tree", "-z", "--end-of-options")
# The only modes whose blob is a file's text.
_REGULAR_FILE_MODES = (b"100644", b"100755")
# Modes that are never a file at that path: a positive fact (REFUSED). A link
# (120000), a gitlink (160000), a folder (040000: `ls-tree` on a folder's own
# path names the folder's entry, one record, not its contents).
_NOT_A_FILE_MODES = (b"120000", b"160000", b"040000")


class GitWorkingTreeStatus(TypedDict):
    """Git working tree status shape returned by GitService.get_status (#1047)."""

    clean: bool
    staged: list[str]
    unstaged: list[str]
    untracked: list[str]


class GitService:
    """Low-level git operations via subprocess."""

    # The servability verdicts, reachable through an injected GitService
    # (storage receives the class and does not import this module).
    SERVABLE = SERVABLE
    REFUSED = REFUSED
    UNKNOWN = UNKNOWN

    @staticmethod
    def get_kb_prefix(kb_path: Path) -> str | None:
        """The KB's path relative to its git repo ROOT, e.g. "kbdir/" for a
        KB that is a subdirectory of its repo, or "" when the KB path IS
        the repo root. None when git cannot say.

        `git log`/`git show` report paths relative to the repo root, not to
        `cwd` -- joining such a path directly onto `kb_path` double-prefixes
        a KB in a subdirectory (repo/kbdir/ + "kbdir/a.md" ->
        repo/kbdir/kbdir/a.md). Every caller that turns a repo-relative
        path into a KB-relative one must go through this (#432 cold read).

        Fails closed: "" means "every path in the repo is this KB's", so a
        failure is None, never "", and `_kb_relative_path` refuses every
        path against None. Only git's line terminator is removed -- a
        directory name may begin or end with whitespace, and " kb/" is not
        "kb/".
        """
        run = run_git(
            ["git", "rev-parse", "--show-prefix"], cwd=kb_path, timeout=10, env=_git_env()
        )
        if not run.ok:
            run.log("git rev-parse --show-prefix", kb_path)
            return None
        return run.parsed(_parse_one_line)

    @staticmethod
    def _kb_relative_path(repo_relative_path: str, kb_prefix: str | None) -> str | None:
        """Convert a repo-relative path to KB-relative, or None if the path
        falls outside the KB's own subtree (e.g. another KB in a sibling
        directory, or `--follow` reporting a path from before a move into
        this KB). Never resolves a path outside the prefix -- a caller must
        treat None as "not this KB's file", not fall back to any other
        path (#432 cold read: refuse, don't guess). An unknown prefix
        (None) refuses every path."""
        if kb_prefix is None:
            return None
        if not kb_prefix:
            return repo_relative_path
        if not repo_relative_path.startswith(kb_prefix):
            return None
        rest = repo_relative_path[len(kb_prefix) :]
        return rest or None

    @staticmethod
    def is_safe_kb_relative_path(path: str) -> bool:
        """True for a non-empty relative path with no ".." segment -- the
        only shape a stored KB-relative path may have. An absolute path or
        a ".." segment is refused rather than resolved: git anchors
        "<rev>:./<path>" at the KB, so either would name a file other than
        the one recorded (#432)."""
        if not path or path.startswith("/"):
            return False
        return ".." not in path.split("/")

    @staticmethod
    def show(repo_path: Path, path: str, rev: str = "HEAD") -> str | None:
        """The text of `path` at `rev` in `repo_path`'s tree, or None when the
        path is unsafe, holds no regular file (a link, a gitlink or a folder,
        all REFUSED; or nothing), or git did not hand back a UTF-8 blob (an unreadable object,
        a timeout, an OSError, a decode error). The one version read: never
        raises for a file it cannot serve. Its verdict is `_read_version`'s.

        Only a regular file's blob is text: a link's blob is its target string
        (a path, possibly outside the KB), never the entry's text."""
        verdict, text = GitService._read_version(repo_path, path, rev)
        return text if verdict == SERVABLE else None

    @staticmethod
    def _read_version(repo_path: Path, path: str, rev: str) -> tuple[str, str | None]:
        """`(verdict, text)` of the file at `path` in `rev`'s tree.

        SERVABLE with the text only for a regular file (mode 100644/100755)
        whose blob was read and is UTF-8. REFUSED on a positive fact: the path
        is unsafe, or the tree entry there is a link, a gitlink or a folder
        (the path holds no file). UNKNOWN for everything else: no entry there,
        a commit, tree object or blob git could not read, a timeout, a decode
        error.

        The path is read as `./<path>` from `repo_path` (a KB that is a
        subdirectory of its repo, #415). The blob read is the object the tree
        entry named, so the mode checked is the mode of the bytes served."""
        if not GitService.is_safe_kb_relative_path(path):
            return REFUSED, None
        listing = run_git(
            [*LIST_TREE_ENTRY_ARGV, rev, "--", f"./{path}"],
            cwd=repo_path,
            timeout=10,
            env=_git_env(),
            text=False,
        )
        if not listing.ok:
            return UNKNOWN, None
        records = [r for r in listing.parsed(_parse_raw).split(b"\0") if r]
        if len(records) != 1:
            return UNKNOWN, None  # nothing there, or a folder's contents ("a/")
        meta, _, name = records[0].partition(b"\t")
        mode, _, rest = meta.partition(b" ")
        _kind, _, oid = rest.partition(b" ")
        if name != posixpath.normpath(path).encode("utf-8", "surrogateescape"):
            return UNKNOWN, None
        if mode in _NOT_A_FILE_MODES:
            return REFUSED, None
        if mode not in _REGULAR_FILE_MODES or not re.fullmatch(rb"[0-9a-f]{40,64}", oid):
            return UNKNOWN, None
        run = run_git(
            [*READ_BLOB_ARGV, oid.decode("ascii")],
            cwd=repo_path,
            timeout=10,
            env=_git_env(),
            text=False,
        )
        if not run.ok:
            return UNKNOWN, None
        try:
            text = run.parsed(_parse_raw).decode("utf-8")
        except UnicodeDecodeError:
            logger.warning("Version of %s at %s is not UTF-8", path, rev)
            return UNKNOWN, None
        # Universal newlines, as the `text=True` read before #453 returned:
        # "\r\n" and a lone "\r" become "\n", so a CRLF file reads as it did.
        return SERVABLE, text.replace("\r\n", "\n").replace("\r", "\n")

    @staticmethod
    def read_file_at(local_path: Path, commit: str, kb_relative_path: str) -> str | None:
        """The KB-relative spelling of `show`, kept for its callers."""
        return GitService.show(local_path, kb_relative_path, rev=commit)

    @staticmethod
    def version_servability(
        local_path: Path,
        commit: str,
        versioned_path: str | None,
        current_rel_path: str | None,
        entry_id: str,
    ) -> tuple[str, str | None]:
        """`(verdict, text)`: can a recorded version row be served for this
        entry? The one rule for it, used by `VersionService.get_entry_at_version`
        (which serves only SERVABLE) and by attribution (which deletes a row
        only on REFUSED, #453).

        Read at the path that version recorded (`versioned_path`, else the
        entry's current one). REFUSED only on a positive fact: the path is
        unsafe, the tree entry there is a link, a gitlink or a folder (no
        file), or the file was read and holds another entry. No path to read, or no text
        from `_read_version` (absent from the commit, the commit or blob
        unreadable, a shallow boundary, a timeout, a decode error): UNKNOWN. A path absent from a readable commit is UNKNOWN too:
        the read refuses it either way, and keeping a row is the safe side.
        """
        from ..models.core_types import entry_id_from_markdown, explicit_entry_id

        rel_path: str | None
        if versioned_path:
            # Stored KB-relative from #432 onward. Tolerate an absolute path
            # under the KB (a dev database may hold rows from before paths
            # were stored relative); any other absolute path is refused,
            # never resolved.
            if Path(versioned_path).is_absolute():
                try:
                    rel_path = str(Path(versioned_path).relative_to(local_path))
                except ValueError:
                    rel_path = versioned_path
            else:
                rel_path = versioned_path
        else:
            rel_path = current_rel_path
        if rel_path is None:
            return UNKNOWN, None  # the entry's indexed path is not under the KB
        if not GitService.is_safe_kb_relative_path(rel_path):
            return REFUSED, None

        verdict, text = GitService._read_version(local_path, rel_path, commit)
        if text is None:
            # A link, a gitlink or a folder at the path is REFUSED (the path
            # held no entry file); anything git did not hand back is UNKNOWN.
            return verdict, None
        if rel_path != current_rel_path:
            # A path other than the current one (a rename): git pairs renames
            # by similarity and entries share boilerplate, so only the id says
            # the file is this entry (#432).
            return (SERVABLE, text) if entry_id_from_markdown(text) == entry_id else (REFUSED, None)
        # The same path can hold a different entry at an older commit. A file
        # stating another id is not this entry's version; one with no explicit
        # id is served (its id comes from the title, which an edit may change).
        stated_id = explicit_entry_id(text)
        if stated_id is not None and stated_id != entry_id:
            return REFUSED, None
        return SERVABLE, text

    @staticmethod
    def _parse_nul_separated_name_status(raw: bytes) -> list[dict]:
        """Parse `git log --name-status -z` / `git show --name-status -z`
        output into per-commit blocks.

        NUL-separated so a quoted path (core.quotePath: unicode, a tab, a
        backslash) comes back as the exact raw bytes git wrote, never
        through the human-quoted plain-output form (#432 cold read; one
        parser, shared by every caller that reads --name-status -z).

        Byte layout per commit (verified against real git output, not
        assumed): "<format-line>\\0\\n<status>\\0<path>\\0[<path2>\\0]",
        repeated. The "\\n" is a PREFIX of the status token, not a suffix
        of the header -- splitting on "\\0" alone and looking for "\\n"
        inside the *header* token finds nothing; it must be looked for at
        the START of the token that follows a header. Positional, not
        content-sniffed: a path or commit message could itself contain
        anything, so the only reliable signal is "this token follows
        either the very start of the stream, or the expected number of
        path tokens for the previous status field."

        Returns a list of dicts: {"header": <the format-string line, str>,
        "statuses": [(status, [paths...]), ...]}.
        """
        text = raw.decode("utf-8", errors="surrogateescape")
        tokens = text.split("\0")
        blocks: list[dict] = []
        i = 0
        n = len(tokens)
        while i < n:
            header = tokens[i]
            i += 1
            if header == "" and i >= n:
                break
            statuses: list[tuple[str, list[str]]] = []
            # Each status token begins with the "\n" left over from the
            # header/status boundary; strip exactly that one leading
            # newline (never anything else -- a status code is never
            # itself empty) to recover the real status field.
            while i < n and tokens[i].startswith("\n"):
                status_field = tokens[i][1:]
                i += 1
                if status_field[:1] in ("R", "C"):
                    old_path = tokens[i] if i < n else ""
                    i += 1
                    new_path = tokens[i] if i < n else ""
                    i += 1
                    statuses.append((status_field, [old_path, new_path]))
                else:
                    path = tokens[i] if i < n else ""
                    i += 1
                    statuses.append((status_field, [path]))
            blocks.append({"header": header, "statuses": statuses})
        return blocks

    @staticmethod
    def check_remote_allowed(
        url: object,
        allowed_hosts: Sequence[str] | None = None,
        *,
        allow_userinfo: bool = False,
    ) -> None:
        """Raise RemoteNotAllowedError unless `url` is an https:// URL on a host
        in `allowed_hosts` (the operator's `git_allowed_hosts` setting; None
        means the default, github.com).

        An entry is a hostname, matched case-insensitively against a URL with
        no explicit port, or `host:port` for a URL that names a port. The URL
        must name its host directly: userinfo, a query, a fragment and "." or
        ".." path segments are refused. `allow_userinfo` exists only for
        checking a URL Pyrite built or configured itself (a clone's origin
        carries the token Pyrite injected).
        """
        allowed = GitService._allowed_set(allowed_hosts)
        if GitService._remote_host_key(url, allow_userinfo) not in allowed:
            raise GitService._refusal(allowed)

    @staticmethod
    def _allowed_set(allowed_hosts: Sequence[str] | None) -> set[str]:
        """The comparison keys of an allowed-host list. A non-ASCII entry is
        dropped here, before lower-casing (which folds "\u212a" into "k"), so
        the one-ASCII-form rule holds even for a list that never went through
        Settings load."""
        hosts = list(DEFAULT_GIT_ALLOWED_HOSTS if allowed_hosts is None else allowed_hosts)
        return {
            h.strip().lower() for h in hosts if isinstance(h, str) and h.isascii() and h.strip()
        }

    @staticmethod
    def _refusal(
        allowed: set[str], *, rewritten: bool = False, ssh: bool = False
    ) -> RemoteNotAllowedError:
        """The refusal: names the setting and what to change, never the URL,
        and never the allowed hosts (they can name internal servers; they go
        to the log for the operator)."""
        logger.info("Git remote refused; git_allowed_hosts is %s", sorted(allowed))
        if ssh:
            return RemoteNotAllowedError(
                "Git remote refused: an ssh remote is used only with an ssh_key the "
                "operator configured for its host in git_credentials (and the host "
                "in git_allowed_hosts). An operator adds that entry, or the remote "
                "uses https://."
            )
        if rewritten:
            return RemoteNotAllowedError(
                "Git remote refused: the git configuration of the account Pyrite "
                "runs as rewrites this URL (a url.<base>.insteadOf rule) to one "
                "that is not https:// on a host in the git_allowed_hosts setting. "
                "An operator removes or changes that rule, or adds the rewritten "
                "host to git_allowed_hosts."
            )
        if not allowed:
            return RemoteNotAllowedError(
                "Git remote refused: the git_allowed_hosts setting is empty, so no "
                "host may be cloned from or pushed to. To allow one, an operator "
                "adds it to git_allowed_hosts in config.yaml or "
                "PYRITE_GIT_ALLOWED_HOSTS."
            )
        return RemoteNotAllowedError(
            "Git remote refused: only https:// URLs on a host listed in the "
            "git_allowed_hosts setting may be cloned from or pushed to. To use "
            "another host, an operator adds it to git_allowed_hosts in "
            "config.yaml or PYRITE_GIT_ALLOWED_HOSTS."
        )

    @staticmethod
    def _remote_host_key(url: object, allow_userinfo: bool) -> str | None:
        """`host` or `host:port` of an acceptable https URL, else None."""
        if not isinstance(url, str) or not url:
            return None
        if any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in url):
            return None
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return None
        if parts.scheme != "https" or not parts.hostname:
            return None
        # A host compares in one form, ASCII (an internationalised name in its
        # xn-- form), as the ssh branch of `_endpoint` and config load hold.
        # Read before `hostname` lower-cases it, which folds some non-ASCII
        # letters into ASCII.
        if not parts.netloc.rpartition("@")[2].isascii():
            return None
        if not allow_userinfo and (parts.username is not None or parts.password is not None):
            return None
        if _DOT_SEGMENT_RE.search(parts.path):
            return None
        host = parts.hostname.lower()
        return host if port is None else f"{host}:{port}"

    @staticmethod
    def _endpoint(url: object, allow_userinfo: bool) -> tuple[str, str] | None:
        """``(scheme, host key)`` of a remote git could contact: an https URL
        (`_remote_host_key`), or an ssh one, ``ssh://[user@]host[:port]/path``
        or ``[user@]host:path``. None for anything else. An ssh remote is only
        ever used with an operator ssh key (`_network_plan`)."""
        key = GitService._remote_host_key(url, allow_userinfo)
        if key is not None:
            return "https", key
        if not isinstance(url, str) or not url:
            return None
        if any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in url):
            return None
        if url.startswith("ssh://"):
            try:
                parts = urlsplit(url)
                port = parts.port
            except ValueError:
                return None
            user, host, path = parts.username, parts.hostname, parts.path
            if parts.password is not None or not parts.netloc.rpartition("@")[2].isascii():
                return None
        elif "://" not in url and ":" in url.split("/", 1)[0]:
            login, _, path = url.partition(":")
            user, _, host = login.rpartition("@") if "@" in login else (None, "", login)
            port = None
            if "[" in login or not host or not host.isascii():
                return None  # ASCII only, checked before lower-casing (above)
            host = host.lower()
        else:
            return None
        if not host or not _SSH_HOST_RE.fullmatch(host):
            return None
        if user is not None and not _SSH_USER_RE.fullmatch(user):
            return None
        if not path or path.lstrip("/").startswith("-") or _DOT_SEGMENT_RE.search(path):
            return None
        return "ssh", host if port in (None, 22) else f"{host}:{port}"

    @staticmethod
    def _effective_url(url: str, cwd: Path | None = None) -> str | None:
        """The URL git will actually contact for `url`, after the
        url.<base>.insteadOf rules of the config this reach reads (the
        account's for the local operator; for a network caller, none but the
        repository's own)."""
        run = run_git(
            ["git", "ls-remote", "--get-url", "--", url],
            cwd=cwd or None,
            # The same config the network command will read.
            env=_git_env(),
            timeout=10,
        )
        effective = run.parsed(_parse_stripped)
        return effective if run.ok and effective else None

    @staticmethod
    def _remote_plan(
        local_path: Path,
        remote: str,
        *,
        push: bool,
        token: str | None,
        allowed_hosts: Sequence[str] | None,
        credentials: Sequence[GitCredential] | None,
        kb_name: str | None,
        registered_remote: bool,
        proxy: str | None,
    ) -> _NetworkPlan:
        """`_network_plan` for every URL git would contact for `remote` (every
        push URL, or every fetch URL). Raises RemoteNotAllowedError.

        `git remote get-url` reports URLs after insteadOf rewriting, so the
        check is on what git will contact; the configured URLs are read too,
        only to say whether a rewrite is what made the remote unacceptable.
        """
        allowed = GitService._allowed_set(allowed_hosts)
        get_url = ["git", "remote", "get-url", "--all"]
        if push:
            get_url.append("--push")
        configured = [f"remote.{remote}.url"] + ([f"remote.{remote}.pushurl"] if push else [])
        effective = run_git([*get_url, "--", remote], cwd=local_path, env=_git_env(), timeout=10)
        readings = [
            run_git(
                ["git", "config", "--get-all", "--", key],
                cwd=local_path,
                env=_git_env(),
                timeout=10,
            )
            for key in configured
        ]
        if not effective.ran or not all(r.ran for r in readings):
            logger.warning("Could not read the URLs of remote %s", remote)
            raise GitService._refusal(allowed) from None
        raw = [r.parsed(_parse_words) for r in readings]
        urls = effective.parsed(_parse_words) if effective.ok else []
        try:
            return GitService._network_plan(
                urls,
                token=token,
                allowed_hosts=allowed_hosts,
                credentials=credentials,
                kb_name=kb_name,
                allow_userinfo=True,
                registered_remote=registered_remote,
                proxy=proxy,
            )
        except RemoteNotAllowedError as refused:
            # push URLs replace the fetch URL when set; either way the
            # configured set is what git rewrote into `urls`.
            raw_urls = (raw[1] or raw[0]) if push else raw[0]
            if raw_urls and raw_urls != urls:
                try:
                    GitService._network_plan(
                        raw_urls,
                        token=None,
                        allowed_hosts=allowed_hosts,
                        credentials=credentials,
                        kb_name=kb_name,
                        allow_userinfo=True,
                        registered_remote=registered_remote,
                        proxy=proxy,
                    )
                except RemoteNotAllowedError:
                    raise refused from None
                raise GitService._refusal(allowed, rewritten=True) from None
            raise

    @staticmethod
    def clone(
        remote_url: str,
        local_path: Path,
        branch: str = "main",
        depth: int | None = 1,
        token: str | None = None,
        allowed_hosts: Sequence[str] | None = None,
        credentials: Sequence[GitCredential] | None = None,
        kb_name: str | None = None,
        proxy: str | None = None,
    ) -> GitOutcome:
        """
        Clone a repository.

        Args:
            remote_url: https:// URL on an allowed host
            local_path: Where to clone to
            branch: Branch to clone
            depth: Shallow clone depth (None for full clone)
            token: GitHub OAuth token for private repos
            allowed_hosts: the operator's `git_allowed_hosts` (None: github.com)
            credentials: the operator's `git_credentials` (a clone's URL is
                one a caller named: an entry serves it only through its
                url_prefixes, D-U1)
            kb_name: the KB the command is for, if any (a KB-scoped credential)
            proxy: the operator's `git_proxy` (None: no proxy for a network caller)

        Returns:
            a `GitOutcome`; see `clone_with_code` for the codes.
        """
        return GitService._clone(
            remote_url,
            local_path,
            branch=branch,
            depth=depth,
            token=token,
            allowed_hosts=allowed_hosts,
            credentials=credentials,
            kb_name=kb_name,
            proxy=proxy,
        )

    @staticmethod
    def clone_with_code(
        remote_url: str,
        local_path: Path,
        branch: str = "main",
        depth: int | None = 1,
        token: str | None = None,
        allowed_hosts: Sequence[str] | None = None,
        credentials: Sequence[GitCredential] | None = None,
        kb_name: str | None = None,
        proxy: str | None = None,
    ) -> tuple[bool, str, str]:
        """Clone a repository, returning `(success, code, text)`: `clone`'s
        outcome, with `text` its `shown()` (Pyrite's sentence for a network
        caller, git's words for the local process)."""
        outcome = GitService._clone(
            remote_url,
            local_path,
            branch=branch,
            depth=depth,
            token=token,
            allowed_hosts=allowed_hosts,
            credentials=credentials,
            kb_name=kb_name,
            proxy=proxy,
        )
        return outcome.ok, outcome.code, outcome.shown()

    @staticmethod
    def _clone(
        remote_url: str,
        local_path: Path,
        branch: str = "main",
        depth: int | None = 1,
        token: str | None = None,
        allowed_hosts: Sequence[str] | None = None,
        credentials: Sequence[GitCredential] | None = None,
        kb_name: str | None = None,
        proxy: str | None = None,
    ) -> GitOutcome:
        """Clone a repository.

        The remote must be on a host in `allowed_hosts` (the operator's
        `git_allowed_hosts`; None means github.com), over https, or over ssh
        when the operator configured an ssh key for the host; checked before
        git runs (`_network_plan`), and git itself runs with only that
        transport enabled and LFS transfers and redirects off.

        `code` is a stable identifier a caller can branch on (REPO_NOT_FOUND /
        AUTH_REQUIRED / BRANCH_NOT_FOUND / CLONE_FAILED / CLONE_TIMEOUT /
        REMOTE_NOT_ALLOWED), and
        `message` is Pyrite's sentence. Git's output goes to the log at
        WARNING so the operator loses nothing (CodeQL py/stack-trace-exposure
        #51), and to the local process (`local_text`).
        """
        # A value beginning with "-" would be parsed by git as an option
        # (--upload-pack=<cmd> is code execution). "--" below covers the
        # positionals; --branch's value is an option argument, so refuse it.
        if remote_url.startswith("-") or branch.startswith("-"):
            return GitOutcome(False, "INVALID_REQUEST", "Invalid repository URL or branch")
        plan_args = {
            "token": token,
            "allowed_hosts": allowed_hosts,
            "credentials": credentials,
            "kb_name": kb_name,
            # A clone's URL is always one a caller named (subscribe, fork,
            # export), never a remote a registered KB already has.
            "registered_remote": False,
            "proxy": proxy,
        }
        try:
            plan = GitService._network_plan([remote_url], allow_userinfo=False, **plan_args)
            url = remote_url
            # The URL git will really use -- after the insteadOf rules of the
            # config this reach reads -- must pass the same check as the one
            # named, and is the one the credential is chosen for.
            effective = GitService._effective_url(url)
            if effective != url:
                try:
                    if effective is None:
                        raise RemoteNotAllowedError("unknown")
                    plan = GitService._network_plan([effective], allow_userinfo=True, **plan_args)
                except RemoteNotAllowedError:
                    raise GitService._refusal(
                        GitService._allowed_set(allowed_hosts), rewritten=effective is not None
                    ) from None
        except RemoteNotAllowedError as e:
            return GitOutcome(False, RemoteNotAllowedError.error_code, str(e))

        cmd = ["git", "-c", "http.followRedirects=false", "clone", "--branch", branch]
        if depth is not None:
            cmd.extend(["--depth", str(depth)])
        cmd.extend(["--", url, str(local_path)])

        run = run_git(cmd, timeout=120, env=_network_git_env(plan), token=token)
        return run.outcome(
            ok=("OK", "Cloned the repository"),
            failed=_GIT_ERROR_FALLBACK,
            timed_out=("CLONE_TIMEOUT", "Clone timed out"),
            local_label="Clone failed",
            what=f"git clone of {remote_url}",
            where=local_path,
        )

    @staticmethod
    def pull(
        local_path: Path,
        token: str | None = None,
        allowed_hosts: Sequence[str] | None = None,
        credentials: Sequence[GitCredential] | None = None,
        kb_name: str | None = None,
        registered_remote: bool = False,
        proxy: str | None = None,
    ) -> GitOutcome:
        """Pull latest changes. Returns a `GitOutcome` (PULLED, MERGE_CONFLICT,
        LOCAL_CHANGES_WOULD_BE_OVERWRITTEN, BRANCHES_DIVERGED, AUTH_REQUIRED,
        REPO_NOT_FOUND, REMOTE_REDIRECTED, REMOTE_NOT_ALLOWED, PULL_TIMEOUT,
        PULL_FAILED).

        `registered_remote`: `local_path` is a registered KB's repository (a
        subscribed clone) and its remote is the one already configured there,
        so an unscoped `git_credentials` entry may serve it (D-U1).

        Every fetch URL of the remote the pull uses must be https on a host in
        `allowed_hosts` (the operator's `git_allowed_hosts`; None means
        github.com), checked before git fetches, with the same transport, LFS
        and redirect restrictions as a clone. A remote that is not allowed --
        an ssh remote from before the setting existed, or a host since removed
        from it -- is refused with a message naming the setting.
        """
        try:
            remote = GitService._pull_remote(local_path)
            GitService.scrub_remote_credentials(local_path)
            plan = GitService._remote_plan(
                local_path,
                remote,
                push=False,
                token=token,
                allowed_hosts=allowed_hosts,
                credentials=credentials,
                kb_name=kb_name,
                registered_remote=registered_remote,
                proxy=proxy,
            )
        except RemoteNotAllowedError as e:
            return GitOutcome(False, RemoteNotAllowedError.error_code, f"Pull refused: {e}")

        run = run_git(
            ["git", "-c", "http.followRedirects=false", "pull"],
            cwd=local_path,
            env=_network_git_env(plan),
            timeout=60,
            token=token,
        )
        # The local process gets git's words (the CLI user is the operator,
        # with no server log to read: "Your local changes ... would be
        # overwritten by merge"); a network caller gets the classification,
        # which names the outcomes a caller acts on differently.
        return run.outcome(
            ok=("PULLED", "The pull from the remote succeeded"),
            failed=("PULL_FAILED", _see_log("The pull failed.")),
            timed_out=("PULL_TIMEOUT", "Pull timed out"),
            patterns=(_LOCAL_CHANGES, _PULL_CONFLICT, _DIVERGED),
            local_label="Pull failed",
            what="git pull",
            where=local_path,
        )

    @staticmethod
    def _pull_remote(local_path: Path) -> str:
        """The remote a bare `git pull` fetches from: the checked-out branch's
        configured remote, else origin."""
        branch = GitService._checked_out_branch(local_path)
        if not branch:
            return "origin"
        configured = run_git(
            ["git", "config", "--get", "--", f"branch.{branch}.remote"],
            cwd=local_path,
            env=_git_env(),
            timeout=10,
        ).parsed(_parse_stripped)
        return configured or "origin"

    @staticmethod
    def get_remote_url(local_path: Path) -> str | None:
        """Get the 'origin' remote URL."""
        run = run_git(["git", "remote", "get-url", "origin"], cwd=local_path, env=_git_env())
        return run.parsed(_parse_stripped) if run.ok else None

    @staticmethod
    def get_current_branch(local_path: Path) -> str:
        """Get the current branch name."""
        run = run_git(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=local_path, env=_git_env())
        return run.parsed(_parse_stripped) if run.ok else "main"

    @staticmethod
    def _checked_out_branch(local_path: Path) -> str | None:
        """The checked-out branch's name, or None on a detached HEAD.

        Unlike `get_current_branch`, which answers "HEAD" (detached) or
        "main" (on error), this never invents a name to push.
        """
        run = run_git(
            ["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=local_path, env=_git_env()
        )
        name = run.parsed(_parse_stripped)
        return name if run.ok and name else None

    @staticmethod
    def get_head_commit(local_path: Path) -> str:
        """Get HEAD commit hash."""
        run = run_git(["git", "rev-parse", "HEAD"], cwd=local_path, env=_git_env())
        return run.parsed(_parse_stripped) if run.ok else ""

    @staticmethod
    def get_file_log(
        local_path: Path,
        file_path: str,
        since_commit: str | None = None,
    ) -> list[dict]:
        """
        Get git log for a specific file, following renames.

        `local_path` is the KB directory (git's cwd for this call);
        `file_path` is KB-relative. Returns list of dicts with: hash,
        author_name, author_email, date, message, status, file_path --
        `status` is git's name-status code for the file in that commit
        ("A" where it was added, which starts that path's current life);
        `file_path` is the KB-relative path this file had *at that commit* (its tree),
        which for commits before a rename is the old name, not the name
        passed in (#432: reading a pre-rename commit at the current path
        404s, because that path did not exist yet).

        Uses `-z` throughout: `--name-status` alone prints a quoted,
        escaped form for a non-ASCII or whitespace-containing name
        (core.quotePath), which a naive split would return verbatim
        instead of the real filename (#432 cold read).

        Rename detection uses git's default similarity threshold. A lower
        one pairs a deleted entry with an unrelated added one, because
        entries share frontmatter boilerplate. The limit that follows: a
        rename bundled with an edit that drops similarity below the
        default starts the file's history at the rename. Even at the
        default, similarity does not prove two files are one entry --
        callers that record versions also require the entry id to match
        across a rename (#432).

        git reports every path relative to the repo ROOT, not to
        `local_path` -- a KB that is a subdirectory of its repo would
        otherwise get its prefix doubled by a caller that joins the
        reported path onto `local_path` directly (#432 cold read). Any
        commit whose reported path falls outside the KB's own subtree
        (e.g. `--follow` chasing a rename from a sibling KB, or from
        before a move into this KB) is dropped, not guessed at.
        """
        kb_prefix = GitService.get_kb_prefix(local_path)
        cmd = [
            "git",
            "log",
            "--follow",
            "--format=%H|%an|%ae|%aI|%s",
            "--name-status",
            "-z",
        ]
        if since_commit:
            cmd.extend(["--end-of-options", f"{since_commit}..HEAD"])
        cmd.extend(["--", file_path])

        run = run_git(cmd, cwd=local_path, timeout=30, env=_git_env(), text=False)
        if not run.ok:
            return []
        entries = []
        for block in GitService._parse_nul_separated_name_status(run.parsed(_parse_raw)):
            header = block["header"]
            parts = header.split("|", 4)
            if len(parts) < 5:
                continue
            # The status line(s) for this commit: for a plain change,
            # one ("M", [path]); for a rename/copy, ("R100", [old,
            # new]) -- the path that existed in *this* commit's tree is
            # always the last path (the new name on a rename, the only
            # name otherwise).
            repo_relative_path = None
            status = ""
            if block["statuses"]:
                status, paths = block["statuses"][0]
                if paths:
                    repo_relative_path = paths[-1]
            if repo_relative_path is None:
                continue
            kb_relative_path = GitService._kb_relative_path(repo_relative_path, kb_prefix)
            if kb_relative_path is None:
                # Outside this KB's subtree -- never resolve to it.
                continue
            entries.append(
                {
                    "hash": parts[0],
                    "author_name": parts[1],
                    "author_email": parts[2],
                    "date": parts[3],
                    "message": parts[4],
                    "file_path": kb_relative_path,
                    "status": status,
                }
            )
        return entries

    @staticmethod
    def get_commit_info(local_path: Path, commit_hash: str) -> dict | None:
        """Get author/date/message for a single commit.

        Returns None if the commit cannot be read. Used alongside
        `get_commit_file_changes` to record entry_version rows for a commit the
        server just made (#432), without a full `get_file_log` walk.
        """
        run = run_git(
            [
                "git",
                "show",
                "--no-ext-diff",
                "--no-textconv",
                "--no-patch",
                "--format=%H|%an|%ae|%aI|%s",
                "--end-of-options",
                commit_hash,
            ],
            cwd=local_path,
            timeout=30,
            env=_git_env(),
        )
        if not run.ok:
            return None
        parts = run.parsed(_parse_stripped).split("|", 4)
        if len(parts) < 5:
            return None
        return {
            "hash": parts[0],
            "author_name": parts[1],
            "author_email": parts[2],
            "date": parts[3],
            "message": parts[4],
        }

    @staticmethod
    def get_commit_file_changes(
        local_path: Path, commit_hash: str
    ) -> list[tuple[str, str, str | None]]:
        """(status, KB-relative path, KB-relative source path) for each file
        a single commit changed. The source path is set only for a rename
        whose source lies inside this KB; it is None otherwise, including a
        rename from outside the KB (confinement: a path outside the KB is
        never resolved). Rename detection is git's default threshold (see
        `get_file_log`).
        """
        # None (git could not say) refuses every path in _kb_relative_path.
        kb_prefix = GitService.get_kb_prefix(local_path)
        run = run_git(
            [
                "git",
                "show",
                "--no-ext-diff",
                "--no-textconv",
                "--name-status",
                "--format=",
                "-z",
                "--end-of-options",
                commit_hash,
            ],
            cwd=local_path,
            timeout=30,
            env=_git_env(),
            text=False,
        )
        if not run.ok:
            return []
        out: list[tuple[str, str, str | None]] = []
        raw = run.parsed(_parse_raw)
        for status, paths in GitService._parse_nul_separated_name_only_statuses(raw):
            if not paths:
                continue
            kb_relative_path = GitService._kb_relative_path(paths[-1], kb_prefix)
            if kb_relative_path is None:
                continue
            source = None
            if len(paths) == 2:
                source = GitService._kb_relative_path(paths[0], kb_prefix)
            out.append((status, kb_relative_path, source))
        return out

    @staticmethod
    def _parse_nul_separated_name_only_statuses(raw: bytes) -> list[tuple[str, list[str]]]:
        """Parse `git show --name-status -z --format=` output (no header
        line -- just NUL-terminated status/path tokens) into (status,
        [paths]) pairs, sharing the rename/copy two-path handling with
        `_parse_nul_separated_name_status`."""
        text = raw.decode("utf-8", errors="surrogateescape")
        tokens = [t for t in text.split("\0") if t != ""]
        out: list[tuple[str, list[str]]] = []
        i = 0
        n = len(tokens)
        while i < n:
            status_field = tokens[i]
            i += 1
            if status_field and status_field[0] in ("R", "C"):
                old_path = tokens[i] if i < n else ""
                i += 1
                new_path = tokens[i] if i < n else ""
                i += 1
                out.append((status_field, [old_path, new_path]))
            else:
                path = tokens[i] if i < n else ""
                i += 1
                out.append((status_field, [path]))
        return out

    @staticmethod
    def get_changed_files(
        local_path: Path,
        since_commit: str | None = None,
    ) -> list[str]:
        """
        Get list of changed .md files since a commit.

        If since_commit is None, lists all tracked .md files.
        """
        if since_commit:
            cmd = [
                "git",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--name-only",
                "--end-of-options",
                f"{since_commit}..HEAD",
                "--",
                "*.md",
            ]
        else:
            cmd = ["git", "ls-files", "*.md"]

        run = run_git(cmd, cwd=local_path, timeout=30, env=_git_env())
        return run.parsed(_parse_lines) if run.ok else []

    @staticmethod
    def is_git_repo(path: Path) -> bool:
        """Check if a path is inside a git repository."""
        return run_git(["git", "rev-parse", "--git-dir"], cwd=path, env=_git_env()).ok

    @staticmethod
    def in_repository(path: Path) -> bool | None:
        """Whether ``path`` is inside a git repository: True; False only when
        git positively answers that it is not ("not a git repository"); None
        when the check itself fails any other way (git cannot read the
        repository, cannot start, or times out), logged. None is never "no
        repository": a caller that reads git changes refuses on it.

        git's answer is matched in its own words, so a git that answers in
        another language reads as None (a refusal), never as no repository.
        """
        run = run_git(["git", "rev-parse", "--git-dir"], cwd=path, env=_git_env())
        if run.ok:
            return True
        if run.ran and run.matches(_NOT_A_REPOSITORY):
            return False
        run.log("git rev-parse (repository check)", path)
        return None

    @staticmethod
    def add_remote(
        local_path: Path,
        name: str,
        url: str,
        allowed_hosts: Sequence[str] | None = None,
    ) -> GitOutcome:
        """Add a git remote.

        The URL must be https on a host in `allowed_hosts` (the operator's
        `git_allowed_hosts`; None means github.com), so a later fetch from
        this remote can pass the same check; neither value is ever read as an
        option.
        """
        if not isinstance(name, str) or not name or name.startswith("-"):
            return GitOutcome(False, "INVALID_REMOTE", "Invalid remote name")
        try:
            GitService.check_remote_allowed(url, allowed_hosts)
        except RemoteNotAllowedError as e:
            return GitOutcome(False, RemoteNotAllowedError.error_code, str(e))
        run = run_git(["git", "remote", "add", "--", name, url], cwd=local_path, env=_git_env())
        return run.outcome(
            ok=("REMOTE_ADDED", f"Added remote '{name}'"),
            failed=("REMOTE_ADD_FAILED", _see_log(f"Could not add remote '{name}'.")),
            local_label="Could not add the remote",
            what="git remote add",
            where=local_path,
        )

    @staticmethod
    def fork_repo(owner: str, repo: str, token: str, proxy: str | None = None) -> tuple[bool, dict]:
        """
        Fork a repo on GitHub via the API, with the caller's `token`; `proxy`
        is the operator's `git_proxy` (``egress.github_client``).

        Returns (success, dict): on success ``clone_url`` and ``full_name``;
        on failure ``error`` (Pyrite's sentence with the HTTP status). The
        provider's own text is logged, never returned.
        """
        try:
            import httpx  # noqa: F401 (only to say it is missing)
        except ImportError:
            return False, {"error": "httpx required for GitHub API operations"}

        try:
            with github_client(proxy=proxy) as client:
                response = client.post(
                    f"https://api.github.com/repos/{owner}/{repo}/forks",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github+json",
                    },
                    timeout=30,
                )
                if response.status_code in (200, 202):
                    data = response.json()
                    # Only the fields Pyrite uses, never the provider's text.
                    return True, {
                        "clone_url": data.get("clone_url"),
                        "full_name": data.get("full_name"),
                    }
                return False, GitService._provider_refusal("fork", response)
        except (subprocess.SubprocessError, OSError) as e:
            return False, {"error": outside_text(e)}

    @staticmethod
    def create_pull_request(
        owner: str,
        repo: str,
        title: str,
        body: str,
        head: str,
        base: str,
        token: str,
        proxy: str | None = None,
    ) -> tuple[bool, dict]:
        """
        Create a pull request on GitHub via the API.

        Args:
            owner: Repo owner (upstream)
            repo: Repo name (upstream)
            title: PR title
            body: PR body/description
            head: Head branch (e.g. "user:branch" for cross-fork PRs)
            base: Base branch to merge into
            token: GitHub OAuth token
            proxy: the operator's `git_proxy` (``egress.github_client``)

        Returns:
            (success, response_dict)
        """
        try:
            import httpx  # noqa: F401 (only to say it is missing)
        except ImportError:
            return False, {"error": "httpx required for GitHub API operations"}

        try:
            with github_client(proxy=proxy) as client:
                response = client.post(
                    f"https://api.github.com/repos/{owner}/{repo}/pulls",
                    json={
                        "title": title,
                        "body": body,
                        "head": head,
                        "base": base,
                    },
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github+json",
                    },
                    timeout=30,
                )
                if response.status_code in (200, 201):
                    data = response.json()
                    return True, {
                        "pr_url": data.get("html_url"),
                        "pr_number": data.get("number"),
                    }
                return False, GitService._provider_refusal("pull request", response)
        except (subprocess.SubprocessError, OSError) as e:
            return False, {"error": outside_text(e)}

    @staticmethod
    def _provider_refusal(what: str, response) -> dict:
        """A GitHub API refusal as Pyrite says it: the status, never the
        provider's message text (logged for the operator)."""
        logger.warning(
            "GitHub API %s request answered %s: %s", what, response.status_code, response.text
        )
        return {"error": f"GitHub API error: {response.status_code}"}

    @staticmethod
    def parse_github_url(url: str) -> tuple[str, str] | None:
        """
        Parse a GitHub URL into (owner, repo).

        Handles:
          https://github.com/owner/repo
          https://github.com/owner/repo.git
          git@github.com:owner/repo.git
        """
        path = GitService._github_repo_path(url)
        if path is None:
            return None
        path = path.strip("/")
        if path.endswith(".git"):
            path = path[:-4]
        parts = path.split("/")
        # Exactly owner/repo: any further segment ("..", or a browser page
        # such as /tree/main) would make the repository git fetches differ
        # from the owner/repo used for the workspace path and the name.
        if len(parts) != 2:
            return None
        owner, repo = parts[0], parts[1]
        if not _GITHUB_NAME_RE.fullmatch(owner) or not _GITHUB_NAME_RE.fullmatch(repo):
            return None
        if repo in (".", ".."):
            return None
        return owner, repo

    @staticmethod
    def _github_repo_path(url: str) -> str | None:
        """Return the path portion of `url` iff its host *is* github.com.

        The host is compared for equality after real URL parsing. Searching
        the string for "github.com" is not a host check: it also matches
        https://evil.example/github.com/x, github.com.evil.example, query
        strings and fragments -- and the token injector trusted that match enough
        to hand over the caller's OAuth token.
        """
        if url.startswith(_GITHUB_SSH_PREFIX):
            return url[len(_GITHUB_SSH_PREFIX) :]
        parsed = urlparse(url)
        if parsed.scheme != "https":
            return None
        # Userinfo is refused outright: "https://github.com@evil.example/" has
        # hostname evil.example, and a legitimate caller never supplies it.
        if parsed.username is not None or parsed.password is not None:
            return None
        if not _is_github_host(parsed):
            return None
        return parsed.path

    @staticmethod
    def _commit_failure(
        error: str,
        skipped: list[dict[str, str]] | None = None,
        code: str | None = "COMMIT_FAILED",
    ) -> dict:
        """A commit's failure answer: ``error``, ``error_code`` (``COMMIT_FAILED``:
        git could not list, stage or commit the changes), and ``skipped`` once
        the KB's changes were judged (the one shape for every failure below).
        Nothing to commit is not a failure of git's and carries no code
        (``code=None``), so a caller tells the two apart without the text."""
        out: dict = {"error": error}
        if code is not None:
            out["error_code"] = code
        if skipped is not None:
            out["skipped"] = skipped
        return out

    #: The answer that nothing the rule accepts changed (no ``error_code``).
    NOTHING_TO_COMMIT = "No changes to commit"

    #: ``_kb_commit_reason``'s answer for a tracked name whose folder is now a
    #: link or a file: a deletion, never staged by name.
    _FOLDER_REPLACED = "folder_replaced"

    #: Files in the git directory that mark an operation the operator has not
    #: finished. Pyrite does not commit into one: its commit would land inside
    #: the operator's merge, rebase, cherry-pick or revert.
    _IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")

    @staticmethod
    def _kb_commit_candidates(
        kb_path: Path, paths: list[str] | None
    ) -> tuple[str, dict[str, tuple[str, bool]], list[dict[str, str]]] | dict[str, str]:
        """What a commit of the KB at ``kb_path`` may take: (the KB's prefix,
        accepted, skipped), names KB-relative; or a refusal dict (``error``, and
        ``error_code`` for a caller path that leaves the KB). ``accepted`` maps
        each name to (its kind: ``file``, ``link`` or ``gone``; whether the
        work tree differs from the index, so it needs staging).

        The candidates are the KB's entries ``git status`` reports (limited to
        the KB, ``-z`` for any name). Each is judged by the rule
        ``KBFiles.read_bytes`` applies to a read, so the commit and the readers
        agree on what is the KB's: a regular file with one name, read inside
        the root; an in-KB link whose stored target is relative and resolves
        inside the root (an alias, committed as a link); a name that is gone
        (its deletion). Anything else is skipped with its reason: ``link_out``
        (a link that resolves outside the root, or a path that leaves it
        through a linked folder), ``link_absolute`` (an in-KB link that stores
        an absolute target: a server path), ``hard_link`` (a second name,
        which may be outside the KB), ``not_a_file`` (a folder where git
        tracks one name, as a submodule's, a device, a socket) and ``nested_repository`` (the one entry git lists for a
        nested repository: what is inside it is that repository's). A tracked
        name whose folder is now a link or a file is gone from the KB's files
        (kind ``replaced``): its deletion is the KB's, but it is never staged
        or committed by name, because ``git commit --only`` reads such a name
        through the link; its deletion goes in only when what took the
        folder's place is committed. So it is accepted only when that
        replacement is accepted too; otherwise (git ignores the replacement,
        it is itself skipped, or ``paths`` does not name it) the name is
        skipped as ``folder_replaced``. Nothing here reads a file
        outside the KB: ``lstat`` of names under the root, and ``realpath`` of
        links, as ``KBFiles.resolved`` does.

        ``paths``, if given, narrows the candidates to those names and what is
        under them; a name that names no change is skipped as ``no_change``. A
        name inside a nested repository is answered by the repository's own
        entry, once, as ``nested_repository``.
        An absolute or empty name, one with a NUL byte, or one with a ``..``
        segment or that resolves outside the root, refuses the whole call
        (``OUTSIDE_KB_ROOT``, with a message true for that name).
        """
        from ..utils.kb_files import KBFiles

        files = KBFiles(kb_path)
        wanted: list[str] | None = None
        if paths:  # an empty list names nothing: every change, as None does
            wanted = []
            for p in paths:
                if isinstance(p, str) and "\0" in p:
                    logger.warning("Refusing to commit %r in %s: a NUL byte", p, kb_path)
                    return {
                        "error_code": "OUTSIDE_KB_ROOT",
                        "error": "Commit paths are file names; a name containing a NUL "
                        "byte names no file; nothing was committed",
                    }
                if not isinstance(p, str) or not p or p.startswith("/"):
                    logger.warning("Refusing to commit %r in %s: not KB-relative", p, kb_path)
                    return {
                        "error_code": "OUTSIDE_KB_ROOT",
                        "error": "Commit paths are names relative to the KB's folder; an "
                        "absolute or empty path is not accepted; nothing was committed",
                    }
                norm = os.path.normpath(p)
                if ".." in p.split("/") or files.resolved(norm) is None:
                    logger.warning("Refusing to commit %r in %s: it leaves the KB", p, kb_path)
                    return {
                        "error_code": "OUTSIDE_KB_ROOT",
                        "error": "Refusing to commit a path that leaves the KB's folder (a "
                        "'..' or a symbolic link leading outside the KB); nothing was "
                        "committed",
                    }
                # ".", "./" and "" (after normpath) all name the whole KB.
                wanted.append("" if norm == "." else norm)

        listing = GitService._kb_status_run(kb_path)
        if isinstance(listing, dict):
            return listing
        prefix, status = listing
        entries = GitService._kb_status_records(status.parsed(_parse_raw), prefix, kb_path)
        if isinstance(entries, dict):
            return entries
        accepted: dict[str, tuple[str, bool]] = {}
        skipped: list[dict[str, str]] = []
        matched: set[str] = set()
        replaced_by: dict[str, str] = {}
        for xy, rel in entries:
            # An untracked nested repository is listed as its folder ("inner/"):
            # one entry, matched by its name, or by a caller's name inside it,
            # so a caller hears of it once, by the repository's name, as
            # nested_repository, never also as no_change.
            folder = rel.endswith("/")
            rel = rel.rstrip("/")
            if wanted is not None:
                hits = [
                    w
                    for w in wanted
                    if not w
                    or rel == w
                    or rel.startswith(w + "/")
                    or (folder and w.startswith(rel + "/"))
                ]
                if not hits:
                    continue
                matched.update(hits)
            if folder:
                skipped.append({"path": rel, "reason": "nested_repository"})
                continue
            reason = GitService._kb_commit_reason(files, kb_path, rel)
            if reason == GitService._FOLDER_REPLACED:
                accepted[rel] = ("replaced", False)
                replaced_by[rel] = GitService._replacement_of(kb_path, rel)
                continue
            if reason is not None:
                skipped.append({"path": rel, "reason": reason})
                continue
            path = kb_path / rel
            kind = "link" if path.is_symlink() else "file" if os.path.lexists(path) else "gone"
            # Y (the work tree against the index) is " " when the index already
            # holds what the work tree does: nothing to stage, and `git add`
            # would refuse a name that is in neither.
            accepted[rel] = (kind, xy[1:2] != b" ")
        # A replaced name's deletion goes in only with what took its folder's
        # place: when that is not accepted (git ignores it, so it is never
        # listed; it is itself skipped; paths do not name it), the deletion
        # stays uncommitted, and the answer says so.
        for rel, replacement in replaced_by.items():
            if accepted.get(replacement, ("",))[0] not in ("file", "link"):
                del accepted[rel]
                skipped.append({"path": rel, "reason": "folder_replaced"})
        # A caller's name that names no change (names are literal, so a glob
        # such as "*.md" names a file of that name) is answered, not dropped.
        skipped += [
            {"path": w or ".", "reason": "no_change"}
            for w in dict.fromkeys(wanted or [])
            if w not in matched
        ]
        return prefix, accepted, skipped

    @staticmethod
    def _kb_status_run(kb_path: Path) -> tuple[str, GitRun] | dict[str, str]:
        """The KB's one ``git status`` run: (the KB's prefix, the run, whose
        output ``_kb_status_records`` reads), or a ``_commit_failure`` dict
        (``COMMIT_FAILED``) when the prefix cannot be read or git cannot give
        the listing.

        The one status read of the KB, shared by the commit
        (``_kb_commit_candidates``) and ``get_status`` (the pending-changes
        read and publish). ``-z``, so a name is its bytes, never git's quoted
        spelling of it (a space, a quote, a backslash, a non-ASCII name);
        ``--untracked-files=all``, so a new folder's files are listed one by
        one; limited to the KB (``-- .``). A failure is never an empty
        listing, which would read as a clean tree.
        """
        prefix = GitService.get_kb_prefix(kb_path)
        if prefix is None:
            return GitService._commit_failure(
                f"Could not read the KB's place in its repository. {_GIT_SEE_LOG}"
            )
        status = run_git(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"]
            + ["--", "."],
            cwd=kb_path,
            env=_git_env(),
            text=False,
        )
        if not status.ok:
            status.log("git status", kb_path)
            return GitService._commit_failure(f"Could not list the KB's changes. {_GIT_SEE_LOG}")
        return prefix, status

    @staticmethod
    def _kb_status_records(
        raw: bytes, prefix: str, kb_path: Path
    ) -> list[tuple[bytes, str]] | dict[str, str]:
        """``_kb_status_run``'s listing as ``[(XY, name)]``, each name
        KB-relative, with a trailing ``/`` for the one folder entry git lists
        for an untracked nested repository; or a ``_commit_failure`` dict when
        a record is not ``XY name`` or names a path outside the prefix the
        listing was limited to: a record that cannot be placed fails the
        read, never drops out of it."""
        entries: list[tuple[bytes, str]] = []
        for record in raw.split(b"\0"):
            if not record:
                continue  # the listing ends with a NUL
            rel = None
            if len(record) >= 4 and record[2:3] == b" ":
                rel = GitService._kb_relative_path(os.fsdecode(record[3:]), prefix)
            if rel is None:
                logger.error(
                    "git status in %s listed a record Pyrite cannot place in the KB "
                    "(prefix %r): %r",
                    kb_path,
                    prefix,
                    record,
                )
                return GitService._commit_failure(
                    f"Could not read the KB's changes. {_GIT_SEE_LOG}"
                )
            entries.append((record[:2], rel))
        return entries

    @staticmethod
    def _replacement_of(kb_path: Path, rel: str) -> str:
        """The KB-relative name of the link or file that took the place of a
        folder on ``rel``'s path: its first ancestor that is not a folder
        (``_kb_commit_reason`` answered ``_FOLDER_REPLACED`` for ``rel``)."""
        import stat as _stat

        parts = rel.split("/")
        for i in range(1, len(parts)):
            name = "/".join(parts[:i])
            try:
                if not _stat.S_ISDIR(os.lstat(kb_path / name).st_mode):
                    return name
            except OSError:
                return name
        return rel  # pragma: no cover - the caller saw a replaced folder

    @staticmethod
    def _kb_commit_reason(files, kb_path: Path, rel: str) -> str | None:
        """Why the KB-relative ``rel`` may not be committed, or None when it
        may (see ``_kb_commit_candidates``); ``_FOLDER_REPLACED`` for a name
        whose folder is now a link or a file."""
        import stat as _stat

        parts = rel.split("/")
        here = kb_path
        for part in parts[:-1]:
            here = here / part
            try:
                st = os.lstat(here)
            except FileNotFoundError:
                return None  # the folder is gone: a deletion
            except OSError:
                return "not_a_file"
            if not _stat.S_ISDIR(st.st_mode):  # a link (in or out) or a file
                return GitService._FOLDER_REPLACED
        path = kb_path / rel
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return None  # gone: its deletion is the KB's
        except OSError:
            return "not_a_file"
        if _stat.S_ISLNK(st.st_mode):
            if files.resolved(path) is None:
                return "link_out"
            try:
                target = os.readlink(path)
            except OSError:
                return "not_a_file"
            return "link_absolute" if os.path.isabs(target) else None
        if not _stat.S_ISREG(st.st_mode):
            return "not_a_file"
        if st.st_nlink > 1:
            return "hard_link"
        return None

    @staticmethod
    def _commit_tripwire(
        kb_path: Path, commit_hash: str, prefix: str, accepted: dict[str, tuple[str, bool]]
    ) -> list[str] | None:
        """The KB-relative paths the commit just made changed (None when git
        cannot say), and a log line (never a refusal: the commit is made) for
        each path outside ``accepted`` or of another kind than accepted (a link
        where a regular file was): a file swapped between the check and git's
        read of it. The swap needs write access to the KB's folder on the
        server."""
        run = run_git(
            ["git", "show", "--no-ext-diff", "--no-textconv", "--raw", "-z", "--no-renames"]
            # The repository's own diff.relative and log.showSignature would
            # change what is listed: both are turned off here.
            + ["--no-relative", "--no-show-signature", "--format="]
            + ["--end-of-options", commit_hash],
            cwd=kb_path,
            env=_git_env(),
            text=False,
        )
        if not run.ok:
            run.log("git show (commit check)", kb_path)
            return None
        held: list[str] = []
        fields = run.parsed(_parse_raw).split(b"\0")
        for meta, name in zip(fields[::2], fields[1::2], strict=False):
            meta = meta.lstrip(b"\n")
            if not meta.startswith(b":"):
                continue
            new_mode = meta[1:].split(b" ")[1]
            rel = GitService._kb_relative_path(os.fsdecode(name), prefix)
            if rel:
                held.append(rel)
            kind = accepted[rel][0] if rel in accepted else None
            kind = "gone" if kind == "replaced" else kind
            committed = {b"120000": "link", b"000000": "gone"}.get(new_mode, "file")
            if kind != committed or new_mode == b"160000":
                logger.error(
                    "Commit %s in %s holds %r, which the KB's commit did not accept "
                    "(a file changed while it was committed)",
                    commit_hash,
                    kb_path,
                    os.fsdecode(name),
                )
        return sorted(held)

    @staticmethod
    def _operation_in_progress(local_path: Path) -> str | None:
        """Why no commit can be made now: a merge, rebase, cherry-pick or
        revert in progress, or git cannot say whether one is (logged); None
        when none is."""
        markers = run_git(
            ["git", "rev-parse"]
            + [arg for name in GitService._IN_PROGRESS for arg in ("--git-path", name)],
            cwd=local_path,
            env=_git_env(),
        )
        if not markers.ok:
            markers.log("git rev-parse --git-path", local_path)
            return f"Commit failed. {_GIT_SEE_LOG}"
        if any(os.path.lexists(Path(local_path, m)) for m in markers.parsed(_parse_lines)):
            return (
                "A merge, rebase, cherry-pick or revert is in progress in the KB's "
                "repository; finish or abort it, then commit"
            )
        return None

    @staticmethod
    def commit_blocker(local_path: Path, paths: list[str]) -> str | None:
        """Why an all-or-nothing :meth:`commit` of ``paths`` (KB-relative),
        once the caller has written them, would be refused, judged before it
        writes anything; None when nothing known would refuse it.

        The checks ``commit`` makes that do not depend on the new bytes: an
        operation in progress, and each path's own kind by the rule
        ``_kb_commit_reason`` applies (a link out of the KB, a second hard
        link, not a regular file). A path git ignores is the caller's to
        leave out first (:meth:`ignored_paths`): ``commit`` answers it as
        ``no_change``."""
        from ..utils.kb_files import KBFiles

        in_progress = GitService._operation_in_progress(local_path)
        if in_progress is not None:
            return in_progress
        files = KBFiles(local_path)
        for rel in paths:
            reason = GitService._kb_commit_reason(files, local_path, rel)
            if reason is not None:
                return f"{rel} cannot be committed ({reason})"
        return None

    @staticmethod
    def ignored_paths(local_path: Path, paths: list[str]) -> list[str] | None:
        """Which of ``paths`` (KB-relative) git ignores and does not track
        (``git check-ignore``; a tracked file is never ignored), in their
        order; None when git cannot say (logged), which a caller must not
        take for "none".

        One run for all of them (``-z`` needs ``--stdin``, which ``run_git``
        does not feed, so the answer is read as lines with
        ``core.quotePath`` off); a name git would still quote (a quote, a
        backslash or a control character in it) is asked about alone, by
        exit code, so no name is read from git's quoting (nor one with a
        space at either end, which the line reading would trim)."""
        if not paths:
            return []

        def ask(names: list[str]) -> GitRun:
            return run_git(
                ["git", "-c", "core.quotePath=false", "check-ignore", "--", *names],
                cwd=local_path,
                env=_git_env(),
            )

        run = ask(paths)
        if run.returncode == 1:  # git's answer for "none of them"
            return []
        if not run.ok:
            run.log("git check-ignore", local_path)
            return None
        lines = set(run.parsed(_parse_lines))
        out: list[str] = []
        for p in paths:
            if p in lines:
                out.append(p)
            elif (
                p != p.strip()
                or any(c in p for c in '"\\')
                or any(ord(c) < 0x20 or ord(c) == 0x7F for c in p)
            ):
                alone = ask([p])
                if alone.ok:
                    out.append(p)
                elif alone.returncode != 1:
                    alone.log("git check-ignore", local_path)
                    return None
        return out

    @staticmethod
    def commit(
        local_path: Path,
        message: str,
        paths: list[str] | None = None,
        sign_off: bool = False,
        run_hooks: bool = False,
        identity: GitIdentity | None = None,
        all_or_nothing: bool = False,
    ) -> tuple[bool, dict]:
        """Commit the KB at ``local_path``: its own content and nothing else.

        The one commit every surface reaches (CLI ``kb commit``, MCP
        ``kb_commit``, REST commit and publish, worktree submit, export). It
        holds only paths under the KB's prefix that ``_kb_commit_candidates``
        accepts (regular files with one name, in-KB relative links,
        deletions); the rest under the KB is left as it is and answered in
        ``skipped``. The repository's index outside the KB is left exactly as
        the operator left it, staged or not: the accepted paths are staged by
        name and committed with ``--only``, which commits those paths alone.
        Every name in the answer is KB-relative.

        Args:
            local_path: the KB's folder (inside its repository)
            message: Commit message
            paths: KB-relative names to commit (and what is under them); every
                change of the KB if None. One that leaves the KB refuses the
                call with ``error_code`` ``OUTSIDE_KB_ROOT``.
            sign_off: Add Signed-off-by line
            run_hooks: run the repository's own commit hooks. Off unless the
                caller is the operator's own command: a hook is a program the
                repository supplies.
            identity: the operator's `git_identity`, which a commit made for
                a network caller carries unless the repository sets its own
                ``user.*`` (it is written into Pyrite's own global config,
                D-U5).
            all_or_nothing: commit nothing when any change would be left out
                (a worktree submission). The changes are judged once, here,
                before anything is staged: on a skip the answer is a failure
                with ``skipped``, and HEAD, the index and the work tree are as
                they were.

        Returns:
            (success, result). On success: ``commit_hash``, ``files_changed``,
            ``files`` (KB-relative), ``skipped`` (``[{path, reason}]``),
            ``message``. On failure: ``error``, with ``skipped`` once the
            KB's changes were judged, and ``error_code``: ``OUTSIDE_KB_ROOT``
            for a refused path, ``VALIDATION_FAILED`` for an all-or-nothing
            commit that would leave a change out, ``COMMIT_FAILED`` when git
            could not list, stage or commit the changes; none for
            ``NOTHING_TO_COMMIT``.
        """
        import tempfile

        if not GitService.is_git_repo(local_path):
            return False, GitService._commit_failure("Not a git repository")
        if identity is None and not is_local_process():
            _warn_identity_fallback()

        in_progress = GitService._operation_in_progress(local_path)
        if in_progress is not None:
            return False, GitService._commit_failure(in_progress)

        judged = GitService._kb_commit_candidates(local_path, paths)
        if isinstance(judged, dict):
            return False, judged
        prefix, accepted, skipped = judged
        if all_or_nothing and skipped:
            return False, GitService._commit_failure(
                "Changes of the KB cannot be committed; nothing was committed",
                skipped,
                code="VALIDATION_FAILED",
            )
        if not accepted:
            return False, GitService._commit_failure(
                GitService.NOTHING_TO_COMMIT, skipped, code=None
            )
        to_stage = [p for p, (_kind, unstaged) in accepted.items() if unstaged]
        # The names are names, never patterns (":(literal)"): a "*" in a file
        # name matches only that file.

        fd, listing = tempfile.mkstemp(prefix="pyrite-commit-", suffix=".paths")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(b"".join(b":(literal)" + os.fsencode(p) + b"\0" for p in to_stage))
            pathspec = ["--pathspec-from-file=" + listing, "--pathspec-file-nul"]
            run = None
            if to_stage:
                run = run_git(
                    ["git", "add", *pathspec], cwd=local_path, env=_git_env(hooks=run_hooks)
                )
            if run is not None and not run.ok:
                run.log("git add", local_path)
                return False, GitService._commit_failure(
                    f"Failed to stage the changes. {_GIT_SEE_LOG}", skipped
                )

            # What the accepted names change against HEAD, now that they are staged.
            staged = run_git(
                ["git", "diff", "--no-ext-diff", "--no-textconv", "--cached", "--name-only"]
                + ["-z", "--no-renames", "--relative"],
                cwd=local_path,
                env=_git_env(hooks=run_hooks),
                text=False,
            )
            if not staged.ok:
                staged.log("git diff --cached", local_path)
                return False, GitService._commit_failure(f"Commit failed. {_GIT_SEE_LOG}", skipped)
            in_kb = {os.fsdecode(n) for n in staged.parsed(_parse_raw).split(b"\0") if n}
            # A name under a replaced folder is never on the list: --only would
            # read it through the link. It goes with its replacement.
            changed = sorted(n for n in in_kb & set(accepted) if accepted[n][0] != "replaced")
            if not changed:
                return False, GitService._commit_failure(
                    GitService.NOTHING_TO_COMMIT, skipped, code=None
                )
            with open(listing, "wb") as f:
                f.write(b"".join(b":(literal)" + os.fsencode(p) + b"\0" for p in changed))

            cmd = ["git", "commit", "--only", "-m", message]
            if sign_off:
                cmd.append("--signoff")
            run = run_git(
                [*cmd, *pathspec],
                cwd=local_path,
                timeout=30,
                env=_git_env(hooks=run_hooks, identity=identity),
            )
            if run.timed_out:
                return False, GitService._commit_failure("Commit timed out", skipped)
            if not run.ok:
                run.log("git commit", local_path)
                return False, GitService._commit_failure(f"Commit failed. {_GIT_SEE_LOG}", skipped)
        except OSError as e:
            _log_git_failure("git commit", local_path, str(e))
            return False, GitService._commit_failure(f"Commit failed. {_GIT_SEE_LOG}", skipped)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(listing)

        commit_hash = GitService.get_head_commit(local_path)
        if commit_hash:
            held = GitService._commit_tripwire(local_path, commit_hash, prefix, accepted)
            changed = held if held is not None else changed
        return True, {
            "commit_hash": commit_hash,
            "files_changed": len(changed),
            "files": changed,
            "skipped": skipped,
            "message": message,
        }

    # =========================================================================
    # Caller-supplied ref and remote names
    # =========================================================================
    #
    # A remote or branch that reaches a git command line from a caller must
    # never be parsed by git as an option (`--receive-pack=<cmd>` runs a
    # command) or as a URL or path (a push to anywhere). Values are validated
    # as names here and, where git supports it, passed after
    # `--end-of-options` as well. tests/test_git_ref_arguments.py pins every
    # git argument list in this module.

    @staticmethod
    def is_valid_branch_name(name: object) -> bool:
        """True for a valid branch name that git cannot read as an option.

        Nor as anything but a branch: a leading "+" is a forced update in a
        push refspec, and `git check-ref-format` accepts it.
        """
        if not isinstance(name, str) or name.startswith(("-", "+")):
            return False
        # `git check-ref-format` accepts "refs/heads/-x", hence the check
        # above; it rejects whitespace, control characters, "..", "@{" and
        # the other forms a ref name may not take. The argument starts with
        # "refs/", so git cannot read it as an option either.
        return run_git(["git", "check-ref-format", f"refs/heads/{name}"], env=_git_env()).ok

    @staticmethod
    def validate_branch_name(name: object) -> str:
        """Return `name` if it is a valid branch name, else raise InvalidGitRefError."""
        if not GitService.is_valid_branch_name(name):
            raise InvalidGitRefError("Invalid branch name")
        return name  # type: ignore[return-value]

    @staticmethod
    def list_remotes(local_path: Path) -> set[str]:
        """The names of the repository's configured remotes."""
        run = run_git(["git", "remote"], cwd=local_path, env=_git_env())
        if not run.ok:
            return set()
        return {line.strip() for line in run.parsed(_parse_lines) if line.strip()}

    @staticmethod
    def validate_remote_name(local_path: Path, name: object) -> str:
        """Return `name` if it is one of the repository's configured remotes.

        A URL, a path or an option is never a configured remote's name, so
        membership is the whole check.
        """
        if not isinstance(name, str) or name not in GitService.list_remotes(local_path):
            raise InvalidGitRefError("Remote must be the name of a configured remote")
        return name

    @staticmethod
    def push(
        local_path: Path,
        remote: str = "origin",
        branch: str | None = None,
        token: str | None = None,
        allowed_hosts: Sequence[str] | None = None,
        credentials: Sequence[GitCredential] | None = None,
        kb_name: str | None = None,
        operator_push: bool = False,
        registered_remote: bool = False,
        proxy: str | None = None,
    ) -> GitOutcome:
        """
        Push commits to a remote repository.

        Args:
            local_path: Path to the git repository
            remote: Remote name (default: origin)
            branch: Branch to push (default: current branch)
            token: OAuth token for authentication
            allowed_hosts: the operator's `git_allowed_hosts` (None means the
                default, github.com, as on every git operation): every push
                URL of `remote` must be on one of these hosts, over https (or
                ssh with an operator ssh key), and git runs with the same
                transport, LFS and redirect restrictions as a clone.
            credentials: the operator's `git_credentials`.
            kb_name: the KB being pushed, if any (a KB-scoped credential).
            registered_remote: `local_path` is a registered KB's repository
                and `remote` one already configured there (the push of a KB),
                so an unscoped `git_credentials` entry may serve it; False for
                a remote cloned from a URL a caller named (export), D-U1.
            proxy: the operator's `git_proxy`.
            operator_push: a push of the operator's own KB to its configured
                remote (``pyrite kb push``). For the local process only, it is
                exempt from the host rule and runs with the operator's own git
                setup; for a network caller it changes nothing (ADR-0052 N2,
                no exemption for operator-configured remotes).

        Returns:
            a `GitOutcome`: PUSHED, PUSH_REJECTED_NON_FAST_FORWARD,
            AUTH_REQUIRED, REPO_NOT_FOUND, REMOTE_REDIRECTED,
            REMOTE_NOT_ALLOWED, NO_REMOTE, DETACHED_HEAD, NOT_A_GIT_REPO,
            PUSH_TIMEOUT or PUSH_FAILED, with Pyrite's sentence; git's words
            for the local process only (`local_text`).

        Raises:
            InvalidGitRefError: `remote` is not a configured remote, or
                `branch` is not a valid branch name. Git is not run.
        """
        if not GitService.is_git_repo(local_path):
            return GitOutcome(False, "NOT_A_GIT_REPO", "Not a git repository")

        if not GitService.list_remotes(local_path):
            # Nothing can be pushed anywhere: an ordinary push failure, not a
            # rejected value, reported with its real cause.
            return GitOutcome(
                False, "NO_REMOTE", "Push failed: this repository has no remotes configured"
            )
        if branch is None:
            branch = GitService._checked_out_branch(local_path)
            if branch is None:
                # Not a rejected value: there is nothing to default to.
                return GitOutcome(
                    False,
                    "DETACHED_HEAD",
                    "Push failed: the repository has no current branch "
                    "(detached HEAD); name the branch to push",
                )
        GitService.validate_remote_name(local_path, remote)
        GitService.validate_branch_name(branch)
        if token:
            # An operator's own push (no token) keeps whatever remote they set.
            GitService.scrub_remote_credentials(local_path)
        # The refspec is built here, never taken from the caller: a branch
        # value names that branch on both sides and nothing else (not a tag
        # of the same name, not a forced update).
        refspec = f"refs/heads/{branch}:refs/heads/{branch}"

        try:
            if operator_push and is_local_process():
                plan = GitService._exempt_plan(token)
            else:
                plan = GitService._remote_plan(
                    local_path,
                    remote,
                    push=True,
                    token=token,
                    allowed_hosts=allowed_hosts,
                    credentials=credentials,
                    kb_name=kb_name,
                    registered_remote=registered_remote,
                    proxy=proxy,
                )
        except RemoteNotAllowedError as e:
            return GitOutcome(False, RemoteNotAllowedError.error_code, f"Push failed: {e}")
        if plan.credential == "operator-exempt":
            cmd = ["git", "push", "-u", "--end-of-options", remote, refspec]
        else:
            cmd = [
                "git",
                "-c",
                "http.followRedirects=false",
                "push",
                "-u",
                "--end-of-options",
                remote,
                refspec,
            ]

        run = run_git(cmd, cwd=local_path, env=_network_git_env(plan), timeout=60, token=token)
        # A rejected push ("the tip of your current branch is behind")
        # reaches the local process as git wrote it; a network caller gets
        # its classification (PUSH_REJECTED_NON_FAST_FORWARD).
        return run.outcome(
            ok=("PUSHED", f"Pushed {branch} to {remote}"),
            failed=("PUSH_FAILED", _see_log("The push failed.")),
            timed_out=("PUSH_TIMEOUT", "Push timed out"),
            patterns=(_NON_FAST_FORWARD,),
            local_label="Push failed",
            what=f"git push to {remote}/{branch}",
            where=local_path,
        )

    @staticmethod
    def get_status(local_path: Path) -> GitWorkingTreeStatus | None:
        """The KB's working tree status: clean (bool) and the KB-relative
        names staged, unstaged and untracked; or None when it cannot be
        read (logged), which a caller must never take for a clean tree.

        A folder git positively answers is outside any repository is clean
        (it has no git changes); a repository check that fails otherwise is
        None (``in_repository``). Otherwise the names come from ``_kb_status_run``, the
        commit's own ``-z`` listing: every name as its bytes, a new folder's
        files one by one. The folder entry of an untracked nested repository
        makes the tree not clean and is in no list (it is not the KB's file).
        """
        result: GitWorkingTreeStatus = {
            "clean": True,
            "staged": [],
            "unstaged": [],
            "untracked": [],
        }

        repository = GitService.in_repository(local_path)
        if repository is None:
            return None
        if not repository:
            return result

        listing = GitService._kb_status_run(local_path)
        if isinstance(listing, dict):
            return None
        prefix, status = listing
        entries = GitService._kb_status_records(status.parsed(_parse_raw), prefix, local_path)
        if isinstance(entries, dict):
            return None
        for xy, rel_name in entries:
            result["clean"] = False
            if rel_name.endswith("/"):
                continue
            index_status, work_status = xy[0:1], xy[1:2]
            if index_status == b"?":
                result["untracked"].append(rel_name)
            elif index_status != b" ":
                result["staged"].append(rel_name)
            if work_status not in (b" ", b"?"):
                result["unstaged"].append(rel_name)

        return result

    @staticmethod
    def _is_github_url(url: str) -> bool:
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        return parts.scheme == "https" and _is_github_host(parts)

    @staticmethod
    def _remote_path(url: str) -> str:
        """The path of a remote URL, as written (``https://h/p``,
        ``ssh://h/p`` or ``user@h:p``)."""
        return urlsplit(url).path if "://" in url else url.partition(":")[2]

    @staticmethod
    def _repo_segments(url: str) -> tuple[str, ...]:
        """The path of a remote URL as segments, without a trailing ``.git``."""
        path = GitService._remote_path(url)
        segments = [s for s in path.split("/") if s]
        if segments and segments[-1].endswith(".git"):
            segments[-1] = segments[-1][: -len(".git")]
        return tuple(segments)

    @staticmethod
    def _under_prefix(url: str, prefix: str) -> bool:
        """Whether remote `url` is a repository under `prefix` (one of an
        entry's url_prefixes): the same transport and host, and the prefix's
        path segments lead the URL's. A prefix ending in "/" names a folder
        and covers only what is inside it; otherwise it also covers itself."""
        here, there = GitService._endpoint(url, True), GitService._endpoint(prefix, True)
        if here is None or there is None or here != there:
            return False
        # Both paths must be plain (`url_path_is_plain`): printable ASCII with
        # no "%", backslash or ";". Only a plain path is compared, exactly as
        # written and never normalised; any other path is under no prefix.
        if not (
            url_path_is_plain(GitService._remote_path(url))
            and url_path_is_plain(GitService._remote_path(prefix))
        ):
            return False
        url_segments = GitService._repo_segments(url)
        prefix_segments = GitService._repo_segments(prefix)
        if not prefix_segments or url_segments[: len(prefix_segments)] != prefix_segments:
            return False
        return len(url_segments) > len(prefix_segments) or not prefix.endswith("/")

    @staticmethod
    def _operator_credential(
        credentials: Sequence[GitCredential] | None,
        host: str,
        transport: str,
        kb_name: str | None,
        urls: Sequence[str],
        registered_remote: bool,
    ) -> GitCredential | None:
        """The operator's `git_credentials` entry for this command, chosen by
        (host, KB, transport) and scope; the KB's own first, then the host's
        unscoped one, else None.

        An entry applies when its host and transport are the remote's, its
        `kb` (if set) is `kb_name`, and either the remote is one already
        configured in a registered KB's repository (`registered_remote`) or
        every URL lies under one of its `url_prefixes` (a URL a caller named,
        D-U1). The local process never gets one (D-U6): it uses the
        operator's own git setup."""
        if is_local_process():
            return None
        entries = [
            c
            for c in credentials or ()
            if c.host == host
            and c.transport == transport
            and (
                registered_remote
                or all(any(GitService._under_prefix(u, p) for p in c.url_prefixes) for u in urls)
            )
        ]
        # An entry for another KB is never chosen: only the KB's own, then an
        # unscoped one.
        for entry in entries:
            if kb_name is not None and entry.kb == kb_name:
                return entry
        return next((c for c in entries if c.kb is None), None)

    @staticmethod
    def _token_helper(token: str, username: str, urls: Sequence[str]) -> tuple[dict, list]:
        """The inline helper that hands `token` to git for the origins of
        `urls` alone: nothing is written to disk, and the token is not in argv,
        a remote URL or a config file. Every other configured helper is reset
        for the command, so none is consulted and none is handed the token."""
        origins = []
        for url in urls:
            parts = urlsplit(url)
            origin = f"https://{parts.hostname}" + (f":{parts.port}" if parts.port else "")
            if origin not in origins:
                origins.append(origin)
        config = [("credential.helper", ""), ("core.askPass", "")]
        config += [(f"credential.{origin}.helper", _CREDENTIAL_HELPER) for origin in origins]
        return {_TOKEN_ENV: token, _USERNAME_ENV: username}, config

    @staticmethod
    def _exempt_plan(token: str | None) -> _NetworkPlan:
        """The local operator's own push (``operator_push``): their git setup,
        no host rule. Only `push` builds it, and only for the local process."""
        if not is_local_process():
            raise RemoteNotAllowedError("an exempt push is for the local process only")
        return _NetworkPlan({}, (), "operator-exempt", _PLAN_SEAL)

    @staticmethod
    def _network_plan(
        urls: Sequence[str],
        *,
        token: str | None,
        allowed_hosts: Sequence[str] | None,
        credentials: Sequence[GitCredential] | None,
        kb_name: str | None,
        allow_userinfo: bool,
        registered_remote: bool,
        proxy: str | None = None,
    ) -> _NetworkPlan:
        """The one constructor of a git network command (clone, pull, push),
        for every reach. In order:

        1. **Host rule.** Every URL in `urls` (what git will contact, after
           insteadOf) is on a host in `allowed_hosts` (None means the
           default), over https, or over ssh when the operator's credential
           for that host is an ssh key. Otherwise RemoteNotAllowedError,
           before git runs.
        2. **Transport.** Only that protocol (``GIT_ALLOW_PROTOCOL``), Git LFS
           transfers off, no terminal prompt; the commands also pass
           ``http.followRedirects=false``. For a network caller, ``http.proxy``
           is the operator's `proxy` (``git_proxy``) or reset to none (D-U2).
        3. **Credential** (D3): the caller's own `token`, when every URL is
           https on GitHub; else, for a network caller, the operator's
           `git_credentials` entry chosen by host, KB, transport and scope
           (`_operator_credential`; D-U1); else none. A token reaches git
           only through the inline helper; an ssh key through an ssh command
           that reads no other identity, agent, ssh config or known_hosts.

        The account's own stores are closed for a network caller by the
        environment itself (``git_hardening.git_env``); the local operator's
        stay open, and are the only ones it uses besides its own token
        (D-U6).
        """
        allowed = GitService._allowed_set(allowed_hosts)
        endpoints = [GitService._endpoint(u, allow_userinfo) for u in urls]
        if not urls or any(e is None or e[1] not in allowed for e in endpoints):
            raise GitService._refusal(allowed)
        hosts = {host for _, host in endpoints}  # type: ignore[misc]
        schemes = {scheme for scheme, _ in endpoints}  # type: ignore[misc]
        operator = (
            GitService._operator_credential(
                credentials,
                next(iter(hosts)),
                next(iter(schemes)),
                kb_name,
                urls,
                registered_remote,
            )
            if len(hosts) == 1 and len(schemes) == 1
            else None
        )
        if "ssh" in schemes and (
            schemes != {"ssh"} or operator is None or operator.ssh_key is None
        ):
            raise GitService._refusal(allowed, ssh=True)

        network = not is_local_process()
        base_config = (("http.proxy", proxy or ""),) if network else ()
        env = {
            "GIT_ALLOW_PROTOCOL": "ssh" if schemes == {"ssh"} else _ALLOWED_GIT_PROTOCOLS,
            "GIT_LFS_SKIP_SMUDGE": "1",
            "GIT_LFS_SKIP_PUSH": "1",
            "GIT_TERMINAL_PROMPT": "0",
        }
        if token and all(GitService._is_github_url(u) for u in urls):
            extra, config = GitService._token_helper(token, "oauth2", urls)
            return _NetworkPlan(
                {**env, **extra}, (*base_config, *config), "caller-token", _PLAN_SEAL
            )
        if operator is not None and operator.ssh_key is not None:
            key = Path(operator.ssh_key)
            if not key.is_file() or not os.access(key, os.R_OK):
                # Refused here, with a clear reason, rather than handed to ssh:
                # the grant cannot be used, and nothing takes its place.
                logger.warning(
                    "git_credentials: the ssh_key for %s cannot be read: %s", operator.host, key
                )
                raise RemoteNotAllowedError(
                    "Git remote refused: the ssh_key configured for this host in "
                    "git_credentials cannot be read. An operator fixes its path or "
                    "permissions; Pyrite does not fall back to any other key."
                )
            env["GIT_SSH_COMMAND"] = ssh_command(
                *CLOSED_SSH_OPTIONS,
                "-i",
                str(key),
                # Should the key become unreadable after this check, ssh falls
                # back to ~/.ssh/id_* unless the default identities are off
                # (`ssh -G` lists them for a missing -i).
                "-o",
                "IdentityFile=none",
                "-o",
                f"UserKnownHostsFile={operator.known_hosts}",
            )
            return _NetworkPlan(env, base_config, "operator-ssh-key", _PLAN_SEAL)
        operator_token = operator.token() if operator is not None else None
        if operator is not None and operator_token:
            extra, config = GitService._token_helper(operator_token, operator.username, urls)
            return _NetworkPlan(
                {**env, **extra}, (*base_config, *config), "operator-token", _PLAN_SEAL
            )
        return _NetworkPlan(env, base_config, "none", _PLAN_SEAL)

    @staticmethod
    def _without_userinfo(url: str) -> str:
        try:
            parts = urlsplit(url)
        except ValueError:
            return url
        if parts.scheme != "https" or "@" not in parts.netloc or not _is_github_host(parts):
            return url
        netloc = parts.netloc.rpartition("@")[2]
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))

    @staticmethod
    def repository_top_level(path: Path) -> Path | None:
        """The top level of the repository `path` is in, or None."""
        run = run_git(["git", "rev-parse", "--show-toplevel"], cwd=path, env=_git_env())
        top = run.parsed(_parse_stripped)
        return Path(top) if run.ok and top else None

    @staticmethod
    def reset_to_main(worktree_path: Path) -> bool:
        """`git reset --hard main` in a worktree Pyrite manages; whether it
        succeeded (a failure is logged)."""
        run = run_git(["git", "reset", "--hard", "main"], cwd=worktree_path, env=_git_env())
        if not run.ok:
            run.log("git reset --hard", worktree_path)
        return run.ok

    @staticmethod
    def resolve_commit(repo_path: Path, rev: str) -> str | None:
        """`git rev-parse --verify --quiet <rev>`: the object id `rev` names,
        or None. Raises OSError when git did not run (a timeout, an OS
        error), so a caller can tell "names nothing" from "not asked"."""
        run = run_git(
            ["git", "rev-parse", "--verify", "--quiet", "--end-of-options", rev],
            cwd=repo_path,
            timeout=10,
            env=_git_env(),
        )
        if not run.ran:
            raise OSError("git rev-parse did not run")
        return run.parsed(_parse_stripped) if run.ok else None

    @staticmethod
    def _is_repository_root(local_path: Path) -> bool:
        """Whether ``local_path`` is the top level of a repository of its own:
        it has a ``.git`` and git's ``--show-toplevel`` from it is the same
        folder (``os.path.samefile``). A folder nested in another repository
        without its own ``.git`` is not (git would walk up to that one)."""
        try:
            if not (Path(local_path) / ".git").exists():
                return False
        except OSError:
            return False
        run = run_git(
            ["git", "rev-parse", "--show-toplevel"], cwd=local_path, env=_git_env(), timeout=10
        )
        top = run.parsed(_parse_stripped)
        if not run.ok or not top:
            return False
        # The same folder, however it is spelled (letter case on a
        # case-insensitive filesystem, a link on the way): compared by identity.
        try:
            return os.path.samefile(top, local_path)
        except OSError:
            return False

    @staticmethod
    def scrub_remote_credentials(local_path: Path) -> int:
        """Remove user information from every remote URL of the repository.

        A workspace cloned by an earlier version carries the token in
        ``remote.<name>.url``. Run before a pull or push so the next use
        removes it; returns the number of URLs rewritten. Only the userinfo
        changes: scheme, host, port and path stay as they were. Only https GitHub
        URLs are touched, the ones this service put a token into; a remote an
        operator configured elsewhere keeps what they set.

        Only the repository whose top level is ``local_path`` itself is
        changed: a folder with no repository of its own is left alone, never
        the enclosing repository git would find by walking up from it
        (``_is_repository_root``). Each key is rewritten in place
        (``--replace-all`` with the first clean URL, then ``--add`` for the
        rest), so a failure part way never leaves a remote with no URL.
        """
        scrubbed = 0
        if not GitService._is_repository_root(local_path):
            return 0
        listing = run_git(
            ["git", "config", "--local", "--get-regexp", r"^remote\..*\.(push)?url$"],
            cwd=local_path,
            env=_git_env(),
            timeout=10,
        )
        if not listing.ran:
            logger.warning("Could not read the remotes of a repository")
            return 0
        urls_by_key: dict[str, list[str]] = {}
        for line in listing.parsed(_parse_raw).splitlines():
            key, _, url = line.partition(" ")
            urls_by_key.setdefault(key, []).append(url)
        for key, urls in urls_by_key.items():
            clean_urls = [GitService._without_userinfo(u) for u in urls]
            if clean_urls == urls:
                continue
            # Replaced, not unset then added: the key holds a URL at every
            # step, so a failed command leaves the old value or the new one.
            commands = [["git", "config", "--local", "--replace-all", "--", key, clean_urls[0]]]
            commands += [
                ["git", "config", "--local", "--add", "--", key, u] for u in clean_urls[1:]
            ]
            for argv in commands:
                if not run_git(argv, cwd=local_path, env=_git_env(), timeout=10).ok:
                    logger.warning("Could not remove credentials from a remote URL")
                    break
            else:
                scrubbed += len(urls)
        return scrubbed

    @staticmethod
    def _sanitize_output(output: str, token: str | None) -> str:
        """Remove tokens from error messages."""
        if token and token in output:
            return output.replace(token, "***")
        return output

    @staticmethod
    def redact_paths(output: str) -> str:
        """Replace absolute filesystem paths with a stable placeholder and drop
        the lines that exist only to narrate local filesystem work.

        git's first clone line is `Cloning into '<absolute dest>'...`, which
        tells a remote caller the server's `$HOME` and workspace root. Nothing
        a caller can act on lives in it.
        """
        cleaned = _PATH_NARRATION_RE.sub("", output)
        cleaned = _ABS_PATH_RE.sub(_PATH_PLACEHOLDER, cleaned)
        # Collapse the blank lines the narration removal leaves behind.
        return "\n".join(line for line in cleaned.splitlines() if line.strip()).strip()

    @staticmethod
    def sanitize_error(output: str, token: str | None = None) -> str:
        """Tokens removed and absolute paths redacted: for a log line. It is a
        deny list, so it never decides what a network caller sees (git's
        words reach the local process only, `GitRun`/`GitOutcome`)."""
        return GitService.redact_paths(GitService._sanitize_output(output, token))

    @staticmethod
    def classify_git_error(output: str, token: str | None = None) -> tuple[str, str]:
        """Map git stderr onto a stable `(code, safe_message)` pair.

        The three failures a write-tier caller can act on -- the repository is
        not there, the credentials are wrong, the branch is wrong -- each get
        their own code, so collapsing them into one opaque "Clone failed" is a
        regression rather than a fix. The message never carries a path; the
        caller gets the code, and the operator gets the full stderr in the log.
        """
        for code, pattern, message in _GIT_ERROR_PATTERNS:
            if pattern.search(output):
                return code, message
        safe = GitService.sanitize_error(output, token)
        # An unrecognised shape may still embed a URL or a hostname, so only
        # the fixed fallback text is returned; `safe` is what the caller logs.
        logger.debug("Unclassified git error: %s", safe)
        return _GIT_ERROR_FALLBACK

    # =========================================================================
    # Git worktree operations
    # =========================================================================

    @staticmethod
    def worktree_add(repo_path: Path, worktree_path: Path, branch: str) -> GitOutcome:
        """Create a git worktree with a new branch.

        Args:
            repo_path: Path to the main git repository.
            worktree_path: Path where the worktree will be created.
            branch: Branch name for the worktree (created if not exists).

        Returns:
            a `GitOutcome` (WORKTREE_CREATED, INVALID_BRANCH, WORKTREE_FAILED).
        """
        if not GitService.is_valid_branch_name(branch):
            return GitOutcome(False, "INVALID_BRANCH", "Invalid branch name")
        worktree_path = Path(worktree_path)
        worktree_path.parent.mkdir(parents=True, exist_ok=True)
        # Try creating with new branch first
        run = run_git(
            ["git", "worktree", "add", "-b", branch, "--end-of-options", str(worktree_path)],
            cwd=repo_path,
            env=_git_env(),
        )
        if run.ok:
            return GitOutcome(True, "WORKTREE_CREATED", f"Created worktree on branch {branch}")
        # Branch may already exist — try without -b
        run = run_git(
            ["git", "worktree", "add", "--end-of-options", str(worktree_path), branch],
            cwd=repo_path,
            env=_git_env(),
        )
        return run.outcome(
            ok=("WORKTREE_CREATED", f"Created worktree on existing branch {branch}"),
            failed=("WORKTREE_FAILED", _see_log("Could not create the worktree.")),
            local_label="git worktree add failed",
            what="git worktree add",
            where=repo_path,
        )

    @staticmethod
    def worktree_list(repo_path: Path) -> list[dict[str, str]]:
        """List all git worktrees for a repository.

        Returns list of dicts with 'worktree', 'HEAD', 'branch' keys.
        """
        run = run_git(["git", "worktree", "list", "--porcelain"], cwd=repo_path, env=_git_env())
        if not run.ok:
            return []
        worktrees = []
        current: dict[str, str] = {}
        for line in run.parsed(_parse_raw).splitlines():
            if line.startswith("worktree "):
                if current:
                    worktrees.append(current)
                current = {"worktree": line[9:]}
            elif line.startswith("HEAD "):
                current["HEAD"] = line[5:]
            elif line.startswith("branch "):
                current["branch"] = line[7:]
            elif line == "bare":
                current["bare"] = "true"
            elif line == "detached":
                current["detached"] = "true"
        if current:
            worktrees.append(current)
        return worktrees

    @staticmethod
    def worktree_remove(repo_path: Path, worktree_path: Path, force: bool = False) -> GitOutcome:
        """Remove a git worktree (WORKTREE_REMOVED, WORKTREE_FAILED).

        The path follows ``--`` so git never reads it as an option."""
        cmd = ["git", "worktree", "remove"]
        if force:
            cmd.append("--force")
        cmd.extend(["--", str(worktree_path)])
        return run_git(cmd, cwd=repo_path, env=_git_env()).outcome(
            ok=("WORKTREE_REMOVED", "Removed the worktree"),
            failed=("WORKTREE_FAILED", _see_log("Could not remove the worktree.")),
            local_label="git worktree remove failed",
            what="git worktree remove",
            where=repo_path,
        )

    @staticmethod
    def merge_branch(
        repo_path: Path, branch: str, into: str = "main", identity: GitIdentity | None = None
    ) -> GitOutcome:
        """Merge a branch into another (typically main).

        Performs checkout + merge in the repo_path working directory. Returns
        a `GitOutcome`: MERGED, INVALID_BRANCH, CHECKOUT_FAILED (with
        LOCAL_CHANGES_WOULD_BE_OVERWRITTEN when that is why), MERGE_CONFLICT
        (the merge is aborted) or MERGE_FAILED. A network caller is not told
        which files conflict (that list is git's output); the local process
        gets git's words, the list included.
        """
        if not (GitService.is_valid_branch_name(branch) and GitService.is_valid_branch_name(into)):
            return GitOutcome(False, "INVALID_BRANCH", "Invalid branch name")
        # Checkout target branch
        run = run_git(["git", "checkout", into], cwd=repo_path, env=_git_env())
        if not run.ok:
            return run.outcome(
                ok=("MERGED", ""),
                failed=("CHECKOUT_FAILED", _see_log(f"Could not check out {into}.")),
                patterns=(_LOCAL_CHANGES,),
                local_label=f"Failed to checkout {into}",
                what=f"git checkout {into}",
                where=repo_path,
            )

        # Merge
        if identity is None and not is_local_process():
            _warn_identity_fallback()
        run = run_git(
            ["git", "merge", "--no-edit", "--end-of-options", branch],
            cwd=repo_path,
            env=_git_env(identity=identity),
        )
        if run.ok or not run.ran:
            return run.outcome(
                ok=("MERGED", f"Merged {branch} into {into}"),
                failed=("MERGE_FAILED", _see_log(f"Could not merge {branch} into {into}.")),
                local_label="Merge failed",
                what="git merge",
                where=repo_path,
            )

        # Merge conflict (or another refusal) — abort and report
        abort = run_git(["git", "merge", "--abort"], cwd=repo_path, env=_git_env())
        if not abort.ok:
            abort.log("git merge --abort", repo_path)
        return run.outcome(
            ok=("MERGED", ""),
            failed=(
                "MERGE_CONFLICT",
                f"Merging {branch} into {into} conflicts; the merge was aborted. "
                "Resolve the conflict in the branch, then submit again.",
            ),
            patterns=(_LOCAL_CHANGES,),
            local_label="Merge conflict",
            what="git merge",
            where=repo_path,
        )

    @staticmethod
    def diff_branches(
        repo_path: Path, base: str, head: str, stat_only: bool = False
    ) -> tuple[bool, str]:
        """Get diff between two branches.

        Args:
            repo_path: Path to the git repository.
            base: Base branch (e.g., "main").
            head: Head branch (e.g., "user/alice").
            stat_only: If True, return --stat summary only.

        Returns:
            (success, diff_output) tuple.
        """
        if not (GitService.is_valid_branch_name(base) and GitService.is_valid_branch_name(head)):
            return False, "Invalid branch name"
        cmd = ["git", "diff", "--no-ext-diff", "--no-textconv"]
        if stat_only:
            cmd.append("--stat")
        cmd.extend(["--end-of-options", f"{base}...{head}"])
        run = run_git(cmd, cwd=repo_path, timeout=30, env=_git_env())
        if run.ok:
            # The diff of the branch's own files: KB content, not git's prose.
            return True, run.parsed(_parse_raw)
        run.log("git diff", repo_path)
        if run.timed_out:
            return False, "Diff timed out"
        return False, f"Diff failed. {_GIT_SEE_LOG}"
