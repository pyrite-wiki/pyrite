#!/usr/bin/env python3
"""One command from a CI-verified `dev` commit to a GitHub release.

    scripts/release.py 0.24.2              # dry run: every check, every one that
                                           # would stop --execute; changes nothing
    scripts/release.py 0.24.2 --execute    # actually cuts the release
    scripts/release.py 0.24.2 --wait-ci 20 # wait up to 20 min for a pending CI run

v0.24.1 took ten manual steps across two sessions, one of which pushed with
`--no-verify` because the pre-push hooks ran fixers over the wrong range. The
maintainer keeps the *decision* to cut a release; this script makes executing
that decision one command, with every check in front of the first thing that
cannot be undone.

The order is the point (ADR-0032 §3a). Seven steps, and the only two that can
change the world come after every check:

  a. preconditions  -- clean `dev` at `origin/dev`; the repo is taken FROM
                       `origin` (never hard-coded) and the `gh` calls and the
                       push agree on it; `v<version>` exists nowhere
                       yet (locally, on origin, or as a GitHub release) and
                       `origin/main` is an ancestor of the SHA, so step d can
                       only ever fast-forward; the version in pyproject.toml is
                       <version>; README install tags match <version> (so does
                       extensions/software-kb/README.md, the tutorials, and the
                       software-kb developer skills, when they exist); so do
                       pyrite-mcp's version, its `pyrite @ git+...@v<tag>`
                       dependency and its README's tags (when `pyrite-mcp/` exists);
                       `uv lock --check` passes (a version bump leaves uv.lock
                       stale until `scripts/lock-deps.sh`); CHANGELOG has a dated section with content
                       and no stranded `[Unreleased]` entries; no open PR
                       labelled `release-blocker`; the private fixes
                       repository's `dev` (`--private-remote`, default
                       `security`) holds no change the SHA lacks
  b. ci             -- the commit is VERIFIED, and smoke tested: the
                       REQUIRED checks for that exact SHA concluded `success`
                       (default `gate, smoke`; `--require-check` to change it;
                       exact names, runs from the GitHub Actions app only,
                       `skipped` is not success, and every workflow run that
                       ran the check on this SHA must be green). `smoke` runs
                       only after the merge to `dev`, so the merge queue's
                       skipped `smoke` on the same SHA counts as no run: one
                       must still have run, and passed. The definition is
                       scripts/verified_commit.py, shared with the pre-push
                       hook, which requires `gate` alone. Checks not named are
                       advisory and never block -- the other breadth jobs must
                       not hold a tag. Never starts a run; waits, with
                       `--wait-ci`.
  b2. push rehearsal -- what THIS MACHINE's pre-push hook will do for the
                       pushes step d makes, asked of the hook's own decision
                       (`scripts/test-affected --preflight`) with the hook's
                       own interpreter: skip (the commit is verified, or its
                       tree already passed here), or run -- and if it would
                       run, that the suite imports. On 0.25.7 the hook re-ran
                       the suite in a venv missing a dev dependency and
                       blocked the push to `main`; no check was in front of it.
  c. release layer  -- what a *user* gets, checked before the tag exists:
                       install from the SHA into a fresh temp venv with `uv`,
                       `pyrite --version`, and the getting-started tutorial run
                       against that install. The Docker build is OPT-IN
                       (`--docker-check`): no image is published, so building
                       one gated the release on an artifact nobody receives.
  d. publish        -- IRREVERSIBLE. Fast-forward `main` to the SHA, tag it,
                       push the tag, `gh release create` with the CHANGELOG
                       section plus the contributors line.
  e. post-release   -- IRREVERSIBLE (a commit). Reopen `[Unreleased]` on a
                       fresh `release/reopen-unreleased-<version>` branch cut
                       from the release commit, and print the push and
                       `gh pr create` lines. Local `dev` is never committed on:
                       `dev` takes pull requests only.
  f. handoff        -- what the release does NOT do, said out loud: pyrite.wiki
                       (outside this repo, and it names the version and quotes
                       counts that go stale), the deploys the tag does not
                       trigger, the [Unreleased] PR. Changes nothing.

The dry run is the rehearsal, so it does not stop at the first check that
fails: it runs every check it can, names each one that would stop `--execute`,
plans no write, and exits 1. (It used to stop at the first, so a rehearsal run
anywhere but a clean `dev` at `origin/dev` never reached the changelog date,
CI or the hook -- and all of those failed on release day.) `--execute` stops
at the first, before anything is written. A dry run that ends "looks
releasable" means `--execute`, run now in this checkout, stops at none of
them. They describe this checkout on this machine: rehearse where you release.

Safety rules, pinned by tests/test_release_script.py and
tests/test_release_rehearsal.py:

  * `--dry-run` is the default. `--execute` is the only way anything is written.
  * It never passes `--no-verify`, never force-pushes, never deletes a ref.
  * It refuses a dirty checkout, a branch other than `dev`, or a `dev` that is
    not exactly `origin/dev`.
  * Every irreversible command is printed verbatim before it runs, and printed
    *instead of* running without `--execute`.
  * `gh` reads are allowed; `gh` writes are dry-run-printed. This script never
    creates labels: the `release-blocker` label is a one-time prerequisite, and
    a missing one is a hard failure with the `gh label create` line to run --
    never a note the release then proceeds past. See the runbook.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

# Run as a script, scripts/ is already first on sys.path; imported from
# elsewhere, it may not be.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import verified_commit  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
BLOCKER_LABEL = "release-blocker"

# The repository is NOT hard-coded. It is resolved from `origin` at run time by
# `resolve_repo_slug`, so the script releases whatever checkout it is run from.
# It used to be the literal `markramm/pyrite`, and step (a) refused to run when
# `origin` disagreed -- correct while the repo lived there, and a total block on
# releasing the moment it moved to the pyrite-wiki org (#182, #259). The guard
# that mattered is kept and sharpened: see `check_remote_is_the_release_repo`.

# Who is filtered out of the contributors line. This is a *person*, not a
# repository owner, which is why it no longer builds the slug: after the org
# move the owner is an organisation and the maintainer is still a human.
MAINTAINER = "markramm"

SEMVER = re.compile(r"^\d+\.\d+\.\d+([-.][0-9A-Za-z.]+)?$")

# Checks CI runs only after the merge to `dev` (ci.yml: `smoke`'s `if`). A
# release waits on them too (#1454); the pre-push hook cannot, because the
# commit being pushed has none yet.
POST_MERGE_CHECKS = ("smoke",)

# The checks a release waits on, by name: the ones that make a commit VERIFIED,
# plus the post-merge ones. The definition of verified is
# scripts/verified_commit.py and nowhere else: the pre-push hook reads the same
# one, so the hook and this script cannot disagree about whether the commit
# being pushed has been tested.
DEFAULT_REQUIRED_CHECKS = (*verified_commit.REQUIRED_CHECKS, *POST_MERGE_CHECKS)

# The commonest case is "I just merged to dev, CI is running". Defaulting to no
# wait made that an immediate failure and a re-run, which teaches the
# maintainer to retry rather than to trust the check; 15 minutes comfortably
# covers the full matrix on dev (~3 min for one leg). `--wait-ci 0` still
# fails immediately for a scripted check.
DEFAULT_WAIT_CI_MINUTES = 15

# The extras the release layer installs. This must match what
# docs/getting-started.md tells a user to install, because step (c) then runs
# that very tutorial against this install: `[server,cli]` omits
# sentence-transformers, so the tutorial's `pyrite index embed` failed on a
# release candidate that was fine -- the check was narrower than the document
# it was checking.
INSTALL_CHECK_EXTRAS = "all"

# The documents step (c) runs against the install after getting-started, in
# order: the tutorial a newcomer is sent to first (docs/tutorials/pyrite-in-20-minutes.md),
# then the developer-track tutorial (docs/tutorials/agentic-development.md),
# then the flagship research-queue tutorial (docs/tutorials/a-wiki-in-20-minutes.md).
# tests/test_run_tutorial_directives.py holds TUTORIAL_PAGES to its own list
# and to what CI runs, so a page cannot drop out of one of them unnoticed.
TUTORIAL_20_MIN = "docs/tutorials/pyrite-in-20-minutes.md"
TUTORIAL_AGENTIC_DEV = "docs/tutorials/agentic-development.md"
TUTORIAL_WIKI_20_MIN = "docs/tutorials/a-wiki-in-20-minutes.md"
TUTORIAL_PAGES = (TUTORIAL_20_MIN, TUTORIAL_AGENTIC_DEV, TUTORIAL_WIKI_20_MIN)

# Paths whose modification makes a dated flagship hallway check stale (#1669).
FLAGSHIP_HALLWAY_WATCH_PATHS = (
    TUTORIAL_WIKI_20_MIN,
    ".claude/skills/kb-research-worker",
    ".claude/skills/kb-research-conductor",
)
FLAGSHIP_HALLWAY_RECORD_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-hallway-flagship-tutorial.*\.md$")
FLAGSHIP_HALLWAY_PROCEDURE = (
    "CONTRIBUTING.md#hallway-check-of-the-flagship-tutorial-before-each-release"
)

CI_PASSED = verified_commit.PASSED
CI_FAILED = verified_commit.FAILED
CI_PENDING = verified_commit.PENDING
CI_MISSING = verified_commit.MISSING
CI_UNKNOWN = verified_commit.UNKNOWN

# --- changelog fragments (#243) --------------------------------------------
#
# `CHANGELOG.md` conflicted five times in one session and on nothing else --
# three of them on first-time contributors' PRs -- because every `[Unreleased]`
# bullet is appended at the same spot, so any two PRs in flight collide there
# by construction. The resolution was always "keep both, either order": no
# judgement, which is the definition of a conflict that should not exist.
#
# The towncrier pattern, hand-rolled rather than depended on: each change adds
# `changelog.d/<slug>.<section>.md`, a path no other PR writes. This script
# assembles them under the version heading at release time and deletes them.
FRAGMENT_DIR_NAME = "changelog.d"

# Keep a Changelog's sections, because that is the format CHANGELOG.md declares
# and the assembled headings land in that file. A section outside this tuple is
# a hard error, never a skipped file: a dropped entry is how a security fix
# goes unannounced.
FRAGMENT_SECTIONS = ("added", "changed", "deprecated", "removed", "fixed", "security")

# Files that live in the directory without being entries.
FRAGMENT_NON_ENTRIES = frozenset({"README.md", ".gitkeep", ".gitignore"})


class ReleaseError(Exception):
    """A check said no. The message is what the maintainer needs to do."""


# ---------------------------------------------------------------------------
# process plumbing -- one seam (`_check_output`) so tests never shell out
# ---------------------------------------------------------------------------


def _check_output(cmd: list[str], cwd: Path | None = None, env: dict | None = None) -> str:
    """Run a READ-ONLY command and return its stdout. The single subprocess
    seam in this module: tests monkeypatch this and nothing escapes."""
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise ReleaseError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"{proc.stdout}\n{proc.stderr}".rstrip()
        )
    return proc.stdout


def _gh_json(cmd: list[str]) -> list | dict:
    raw = _check_output(cmd).strip()
    if not raw:
        return []
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"could not parse JSON from {' '.join(cmd)}: {exc}") from exc


class Runner:
    """Prints every command; runs the writes only with `--execute`.

    A "write" is anything that changes the world outside this process: a push,
    a tag, `gh release create`, a commit. Reads go through `_check_output`
    directly -- they are safe in both modes and the checks need their answers.
    """

    def __init__(self, execute: bool):
        self.execute = execute
        # Every write this run planned, in order -- printed or performed. The
        # safety tests read it back and assert what was composed, not what the
        # source text happens to say.
        self.planned: list[list[str]] = []
        # Only what actually RAN, and only once it returned. A failure after
        # the first irreversible command must be able to say which of them
        # happened -- "nothing further was attempted" is no help when `main`
        # has already moved.
        self.performed: list[list[str]] = []

    def run_write(self, cmd: list[str], cwd: Path | None = None) -> str | None:
        self.planned.append(list(cmd))
        # shlex.join, not " ".join: the maintainer pastes these lines into a
        # shell, and an unquoted `--description Must not ship in the next
        # release` is five arguments there and one here.
        rendered = shlex.join(cmd)
        if not self.execute:
            print(f"    WOULD RUN: {rendered}")
            return None
        print(f"    RUN: {rendered}")
        out = _check_output(cmd, cwd=cwd)
        self.performed.append(list(cmd))
        return out

    def note(self, message: str) -> None:
        print(f"    {message}")


# ---------------------------------------------------------------------------
# git reads
# ---------------------------------------------------------------------------


def git_status_porcelain(repo: Path) -> str:
    # Every untracked FILE, not its directory collapsed to one line: the check
    # that reads this names them. Trailing newlines only are stripped -- the
    # first line's leading space is part of its status column.
    return _check_output(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"]
    ).rstrip()


def current_branch(repo: Path) -> str:
    return _check_output(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"]).strip()


def rev_parse(repo: Path, ref: str) -> str:
    return _check_output(["git", "-C", str(repo), "rev-parse", ref]).strip()


# ---------------------------------------------------------------------------
# version + CHANGELOG (pure; the bulk of the tests)
# ---------------------------------------------------------------------------


def normalize_version(version: str) -> str:
    """Accept `0.24.2`, refuse `v0.24.2` and `0.24`.

    A `v` prefix is refused rather than stripped: the tag is `v<version>` and
    the pyproject version is `<version>`, and quietly accepting both spellings
    is how one of them ends up wrong.
    """
    if not SEMVER.match(version):
        raise ReleaseError(
            f"{version!r} is not a version: give X.Y.Z with no 'v' prefix "
            "(the tag gets the v, you do not)."
        )
    return version


def read_pyproject_version(repo: Path) -> str:
    """The declared version, or a ReleaseError naming the file.

    Every failure here is a ReleaseError, not a traceback: on release day the
    maintainer needs to know which file is wrong and what to do about it, and a
    `KeyError: 'project'` says neither.
    """
    path = repo / "pyproject.toml"
    if not path.exists():
        raise ReleaseError(f"no pyproject.toml at {path}")
    try:
        parsed = tomllib.loads(path.read_text())
    except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError) as exc:
        raise ReleaseError(f"{path} could not be read as TOML: {exc}") from exc
    project = parsed.get("project")
    if not isinstance(project, dict):
        raise ReleaseError(f"{path} has no `[project]` table, so it declares no version.")
    version = project.get("version")
    if not isinstance(version, str):
        raise ReleaseError(
            f"{path} has no `version` under `[project]`. The release version is "
            "written there and nowhere else."
        )
    return version


def check_version_matches(repo: Path, version: str) -> None:
    declared = read_pyproject_version(repo)
    if declared != version:
        raise ReleaseError(
            f"pyproject.toml says version = {declared!r} but you asked to release "
            f"{version!r}. The release commit belongs on dev: bump pyproject.toml "
            "and date the CHANGELOG section there first."
        )


# `git+https://github.com/pyrite-wiki/pyrite@v<tag>`; the tag stops at whitespace,
# a quote or the `#subdirectory=` fragment pyrite-mcp's install line carries.
_INSTALL_TAG = re.compile(r"git\+https://github\.com/pyrite-wiki/pyrite@v([0-9][^\s\"'#]*)")

# Additional release-tag pins carried by tutorials and developer skills:
# shallow `git clone https://github.com/pyrite-wiki/pyrite.git --branch v<tag>`
# (and `--branch v<tag> ... https://github.com/pyrite-wiki/pyrite`) and
# absolute GitHub blob URLs `https://github.com/pyrite-wiki/pyrite/blob/v<tag>/`.
_CLONE_BRANCH_TAG = re.compile(
    r"github\.com/pyrite-wiki/pyrite(?:\.git)?\s+--branch\s+v([0-9][^\s\"'#]*)"
    r"|--branch\s+v([0-9][^\s\"'#]*)\s+(?:--\S+\s+)*https://github\.com/pyrite-wiki/pyrite(?:\.git)?(?=\s|$)"
)
_BLOB_URL_TAG = re.compile(r"https://github\.com/pyrite-wiki/pyrite/blob/v([0-9][^\s\"'#/]*)/")

_DEVELOPER_SKILLS = (
    "extensions/software-kb/skills/project-memory-bootstrap/SKILL.md",
    "extensions/software-kb/skills/session-start/SKILL.md",
    "extensions/software-kb/skills/session-wrap/SKILL.md",
)


def _all_pinned_tags(text: str) -> list[str]:
    """Every Pyrite release tag (`v<version>`) pinned in `text`."""
    tags = _INSTALL_TAG.findall(text)
    for after_url, before_url in _CLONE_BRANCH_TAG.findall(text):
        tags.append(after_url or before_url)
    tags.extend(_BLOB_URL_TAG.findall(text))
    return tags


def _install_tag_problem(
    name: str,
    text: str,
    version: str,
    *,
    require_install_line: bool = True,
) -> str | None:
    """What is wrong with the release tag pins in `text` (the file `name`), or None."""
    install_tags = _INSTALL_TAG.findall(text)
    if require_install_line and not install_tags:
        return f"{name} has no git+...@v<version> install line."
    tags = _all_pinned_tags(text)
    if not tags:
        return f"{name} has no pinned v<version> install line or GitHub URL."
    if set(tags) != {version}:
        found = ", ".join(f"v{t}" for t in sorted(set(tags)))
        return f"{name} installs {found}, but requested version is {version!r}."
    return None


def check_readme_install_tag(repo: Path, version: str) -> None:
    """Catch stale installation instructions before attempting a release.

    tests/test_readme_install_tag.py asserts the same on every PR; this asks
    again at release time, when the bump is made on the release commit (#1436).
    """
    path = repo / "README.md"
    try:
        readme = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ReleaseError("README.md is missing; cannot check the install tag.") from None
    problem = _install_tag_problem("README.md", readme, version)
    if problem:
        raise ReleaseError(problem)
    # The software-kb extension's README and the tutorials that install from a
    # tag pin the same tag. A checkout without one of them has nothing to check.
    for extra in (
        "extensions/software-kb/README.md",
        "docs/tutorials/agentic-development.md",
        "docs/tutorials/a-wiki-in-20-minutes.md",
    ):
        try:
            text = (repo / extra).read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        problem = _install_tag_problem(extra, text, version)
        if problem:
            raise ReleaseError(problem)
    # The developer skills carry pinned pip install lines and/or absolute GitHub
    # blob URLs at the release tag so they stay valid once copied out of the repo.
    for skill in _DEVELOPER_SKILLS:
        try:
            text = (repo / skill).read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        problem = _install_tag_problem(skill, text, version, require_install_line=False)
        if problem:
            raise ReleaseError(problem)


def check_pyrite_mcp_matches(repo: Path, version: str) -> None:
    """`pyrite-mcp` carries Pyrite's version (#1582): its own `version`, the tag
    its `pyrite @ git+...` dependency names, and the tags in its README.

    One ReleaseError, one line per file that is wrong, each naming the file. A
    checkout with no `pyrite-mcp/` has nothing to check (the script takes its
    repository from `origin`; it is not Pyrite-only).
    """
    root = repo / "pyrite-mcp"
    if not root.is_dir():
        return
    problems: list[str] = []

    name = "pyrite-mcp/pyproject.toml"
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8")).get(
            "project", {}
        )
    except FileNotFoundError:
        problems.append(f"{name} is missing; cannot check its version.")
    except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError) as exc:
        problems.append(f"{name} could not be read as TOML: {exc}")
    else:
        declared = project.get("version") if isinstance(project, dict) else None
        if declared != version:
            problems.append(
                f"{name} says version = {declared!r} but you asked to release {version!r}."
            )
        deps = project.get("dependencies", []) if isinstance(project, dict) else []
        pyrite_deps = [d for d in deps if isinstance(d, str) and d.startswith("pyrite @")]
        if not pyrite_deps:
            problems.append(f"{name} has no `pyrite @ git+...@v<version>` dependency.")
        else:
            problem = _install_tag_problem(name + " dependency", " ".join(pyrite_deps), version)
            if problem:
                problems.append(problem)

    name = "pyrite-mcp/README.md"
    try:
        text = (root / "README.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        problems.append(f"{name} is missing; cannot check the install tags.")
    else:
        problem = _install_tag_problem(name, text, version)
        if problem:
            problems.append(problem)

    if problems:
        raise ReleaseError(
            "\n".join(problems)
            + "\nThe release commit moves these together: bump them on dev first."
        )


def check_lock_is_current(repo: Path) -> None:
    """`uv.lock` agrees with `pyproject.toml` on the commit being released.

    `uv.lock` records the project's own version, so the bump that makes a
    release commit leaves the lock stale until `scripts/lock-deps.sh` is run
    and committed (#1357). CI's `lock` job would say so, but only on a PR;
    this asks again of the exact commit that is about to be tagged. `uv lock
    --check` writes nothing and does not look for newer releases. A checkout
    with no `uv.lock` keeps no lock (the script is not Pyrite-only: it takes
    its repository from `origin`), so there is nothing to be stale; Pyrite's
    own is asserted present by tests/test_dependency_lock.py.
    """
    if not (repo / "uv.lock").exists():
        return
    try:
        _check_output(["uv", "lock", "--check"], cwd=repo)
    except FileNotFoundError as exc:
        raise ReleaseError(
            "`uv` is not on PATH, so whether uv.lock is current cannot be checked. "
            "Install it (https://docs.astral.sh/uv/) and re-run."
        ) from exc
    except ReleaseError as exc:
        raise ReleaseError(
            "uv.lock is stale: it no longer matches pyproject.toml (a version bump "
            "does this). Run `scripts/lock-deps.sh`, commit uv.lock on dev, and "
            f"release from that commit.\n{exc}"
        ) from exc


# ---------------------------------------------------------------------------
# changelog fragments (pure, over the files in `changelog.d/`)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Fragment:
    """One `changelog.d/<slug>.<section>.md`, parsed."""

    slug: str
    section: str
    body: str = ""
    path: Path | None = None


def parse_fragment_name(name: str) -> Fragment:
    """`<slug>.<section>.md` -> Fragment(slug, section), or a ReleaseError.

    The slug may itself contain dots (`pyrite.cli.fixed.md`), so the section is
    the *last* component before `.md` -- and it must be one this project knows.
    Every failure names the file and the sections, because the person reading
    it is a contributor who has just had their fragment refused.
    """
    shape = (
        f"a fragment is named `<slug>.<section>.md`, where <section> is one of "
        f"{', '.join(FRAGMENT_SECTIONS)} (see {FRAGMENT_DIR_NAME}/README.md)."
    )
    if not name.endswith(".md"):
        raise ReleaseError(f"{name!r} is not a changelog fragment: {shape}")
    stem = name[: -len(".md")]
    slug, _, section = stem.rpartition(".")
    if not section or not _:
        raise ReleaseError(f"{name!r} names no section: {shape}")
    if not slug:
        raise ReleaseError(f"{name!r} has an empty slug: {shape}")
    if section not in FRAGMENT_SECTIONS:
        raise ReleaseError(
            f"{name!r} names the section {section!r}, which is not a changelog "
            f"section. {shape} Rename the file -- this is refused rather than "
            "skipped, because an entry silently dropped from the release notes "
            "is how a security fix goes unannounced."
        )
    return Fragment(slug=slug, section=section)


def fragment_paths(repo: Path) -> list[Path]:
    """Every file under `changelog.d/` that is meant to be an entry, sorted.

    The README and a `.gitkeep` live there without being entries; assembling
    the README would put the instructions into the release notes.
    """
    directory = repo / FRAGMENT_DIR_NAME
    if not directory.is_dir():
        return []
    return sorted(
        path
        for path in directory.iterdir()
        if path.is_file() and path.name not in FRAGMENT_NON_ENTRIES
    )


def collect_fragments(repo: Path) -> list[Fragment]:
    """Every fragment, parsed and read, or a ReleaseError naming the bad one.

    Sorted by (section order, slug) so the assembled notes are byte-identical
    on any machine: `iterdir` order is the filesystem's, not the project's.
    """
    fragments: list[Fragment] = []
    for path in fragment_paths(repo):
        parsed = parse_fragment_name(path.name)
        try:
            body = path.read_text().strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise ReleaseError(f"cannot read the changelog fragment {path}: {exc}") from exc
        if not body:
            raise ReleaseError(
                f"the changelog fragment {path.name} is empty. It would assemble "
                "to a heading with nothing under it; write the entry or delete "
                "the file."
            )
        fragments.append(Fragment(slug=parsed.slug, section=parsed.section, body=body, path=path))
    return sorted(fragments, key=lambda f: (FRAGMENT_SECTIONS.index(f.section), f.slug))


def assemble_fragments(repo: Path) -> str:
    """The fragments as CHANGELOG markdown: `### Section` then its entries.

    Only sections with fragments get a heading -- an empty `### Removed` in
    every release is noise -- and the order is Keep a Changelog's, not the
    order the files happened to be written in.
    """
    fragments = collect_fragments(repo)
    if not fragments:
        return ""
    chunks: list[str] = []
    for section in FRAGMENT_SECTIONS:
        entries = [f for f in fragments if f.section == section]
        if not entries:
            continue
        chunks.append(f"### {section.capitalize()}\n\n" + "\n\n".join(f.body for f in entries))
    return "\n\n".join(chunks) + "\n"


def _read_changelog(repo: Path) -> str:
    """The CHANGELOG text, or a ReleaseError naming the file it wanted."""
    path = repo / "CHANGELOG.md"
    try:
        return path.read_text()
    except OSError as exc:
        raise ReleaseError(
            f"cannot read {path}: {exc}. The release notes come from that file; "
            "it must exist on the commit being released."
        ) from exc


def mask_fenced_blocks(text: str) -> str:
    """The same text with fenced code blocks blanked out, offsets preserved.

    A CHANGELOG entry may legitimately quote a heading -- release notes that
    show CHANGELOG syntax, a runbook excerpt. Scanning raw text for `^##\\s`
    then truncates the notes at that quoted line and reports a stranded
    `[Unreleased]` that does not exist. Blanking rather than deleting keeps
    every offset in the masked copy usable against the original, so the notes
    are still sliced out of the real text, fences and all.

    Both ``` and ~~~ fences, three characters or more, per CommonMark.
    """
    out: list[str] = []
    fence: str | None = None

    def blanked(line: str) -> str:
        return " " * (len(line) - 1) + "\n" if line.endswith("\n") else " " * len(line)

    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        marker = re.match(r"(`{3,}|~{3,})", stripped)
        if fence is None:
            if marker:
                fence = marker.group(1)[0]
                out.append(blanked(line))
                continue
            out.append(line)
        else:
            # A closing fence is the same character, at least as long, and
            # carries no info string after it.
            closes = (
                marker
                and marker.group(1)[0] == fence
                and not stripped[len(marker.group(1)) :].strip()
            )
            if closes:
                fence = None
            out.append(blanked(line))
    return "".join(out)


def current_day() -> date:
    """The day this release run is for.

    Every date check reads the day captured once on `Context` (#1128). A run
    that starts at 23:59:59 and checks after midnight used to compare the
    changelog against a different day for each check; tests pin this function
    to freeze the clock.
    """
    return date.today()


def _section_span(text: str, version: str, day: date | None = None) -> tuple[re.Match, int]:
    """Return the heading match for `## [<version>]` and where its body ends.

    Headings are found in a fence-masked copy (`mask_fenced_blocks`), but the
    offsets index the original text position-for-position, so the body sliced
    out is verbatim -- fences included.
    """
    day = current_day() if day is None else day
    masked = mask_fenced_blocks(text)
    pattern = re.compile(rf"^##\s*\[{re.escape(version)}\](?P<rest>[^\n]*)$", re.M)
    matches = list(pattern.finditer(masked))
    if not matches:
        raise ReleaseError(
            f"CHANGELOG.md has no `## [{version}]` section. Add one on dev, "
            f"dated today: `## [{version}] - {day.isoformat()}`."
        )
    if len(matches) > 1:
        lines = ", ".join(str(masked.count("\n", 0, m.start()) + 1) for m in matches)
        raise ReleaseError(
            f"CHANGELOG.md has a `## [{version}]` heading twice (lines {lines}). "
            "The notes would silently be the first one only -- merge them into "
            "one section on dev before releasing."
        )
    heading = matches[0]
    following = re.compile(r"^##\s", re.M).search(masked, heading.end())
    return heading, following.start() if following else len(text)


def check_changelog(repo: Path, version: str, day: date | None = None) -> None:
    """The section exists, is dated today, has content, and nothing is
    stranded under `[Unreleased]` below it.

    ``day`` is the run's own day (``Context.day``); the wall clock is read
    only when a caller names none, so a rehearsal that starts before midnight
    and checks after it still compares one day (#1128).
    """
    day = current_day() if day is None else day
    text = _read_changelog(repo)
    heading, end = _section_span(text, version, day)

    rest = heading.group("rest")
    dated = re.search(r"(\d{4}-\d{2}-\d{2})", rest)
    if not dated:
        raise ReleaseError(
            f"`## [{version}]` is undated. The runbook wants "
            f"`## [{version}] - YYYY-MM-DD` so the release notes and the tag agree."
        )
    if dated.group(1) != day.isoformat():
        raise ReleaseError(
            f"`## [{version}]` is dated {dated.group(1)}, today is "
            f"{day.isoformat()}. Re-date it on dev (and let CI pass on "
            "that commit) before releasing."
        )

    # Parse the fragments here, in the first check, rather than when the notes
    # are composed in step (d): a misspelled section discovered there would be
    # discovered after `main` has already moved.
    fragments = collect_fragments(repo)

    body = text[heading.end() : end].strip()
    if not body and not fragments:
        raise ReleaseError(
            f"`## [{version}]` has no content and there are no fragments under "
            f"{FRAGMENT_DIR_NAME}/. A release with empty notes tells users "
            f"nothing; add the entries as fragments (see {FRAGMENT_DIR_NAME}/README.md) "
            "on dev first."
        )

    masked = mask_fenced_blocks(text)
    unreleased = re.search(r"^##\s*\[Unreleased\][^\n]*$", masked, re.M)
    if unreleased:
        u_end = re.compile(r"^##\s", re.M).search(masked, unreleased.end())
        u_body = text[unreleased.end() : u_end.start() if u_end else len(text)].strip()
        if u_body:
            raise ReleaseError(
                "`## [Unreleased]` still has entries. Either they ship in "
                f"{version} (move them into its section) or they do not (move "
                "them to a later release) -- as written they would be silently "
                "left out of the notes."
            )


def release_notes_for(repo: Path, version: str) -> str:
    """This version's notes: its CHANGELOG section, then the fragments.

    THE seam for where release notes come from, and now it has two sources
    (#243). The hand-written section body is the lede a release sometimes
    carries ("Operational -- see kb/roadmap.md"); the fragments are the
    per-change entries every PR contributed without touching a shared file.
    Keep this the only place that knows the notes' origin.
    """
    text = _read_changelog(repo)
    heading, end = _section_span(text, version)
    written = text[heading.end() : end].strip()
    assembled = assemble_fragments(repo).strip()
    parts = [part for part in (written, assembled) if part]
    return "\n\n".join(parts) + "\n"


def co_author_logins(trailers: list[str]) -> list[str]:
    """Outside people named in `Co-authored-by:` trailers, as logins.

    Crediting only the authors of *merged* PRs misses two real cases (#248):

    - a contributor whose PR is closed rather than merged because someone
      else's branch carried the same fix first -- #237 (Umar-2026) fixed the
      `sw new-adr --title` bug fourteen minutes before #239 merged the
      character-identical line, so their work shipped in 0.24.2 uncredited;
    - anyone whose commit was squashed into another PR, which is now the
      normal path: the merge queue squashes, and a squash keeps the trailers
      and drops the individual commits.

    CONTRIBUTING asks for the trailer precisely because it is machine-readable
    and survives a squash, so this reads what it already tells people to write.

    A GitHub noreply address (`12345+octocat@users.noreply.github.com`) carries
    the login, so it is unwrapped; anything else falls back to the email, which
    a human checks before the notes go out.
    """
    logins: list[str] = []
    for trailer in trailers:
        email = trailer.rpartition("<")[2].rstrip(">").strip()
        if not email:
            continue
        local = email.partition("@")[0]
        login = local.partition("+")[2] if "+" in local else local
        if email.endswith("users.noreply.github.com") and "+" in local:
            candidate = login
        elif "noreply" in email or "no-reply" in email:
            # A bot address with no login in it (opencode, anthropic): skip.
            continue
        else:
            candidate = email
        if not candidate:
            continue
        # Match against the WHOLE trailer, not just the address: the maintainer
        # appears as `markramm <mark.ramm@gmail.com>` (login in the name, not
        # the email) and `dependabot[bot] <support@github.com>` puts the bot
        # name outside the address entirely.
        whole = trailer.lower()
        if (
            MAINTAINER.lower() in whole
            or "dependabot" in whole
            or "copilot" in whole
            or "noreply@anthropic.com" in whole
        ):
            continue
        if candidate not in logins:
            logins.append(candidate)
    return sorted(logins)


def contributors_line(logins: list[str]) -> str | None:
    """Every outside author of a merged PR since the previous tag, credited.

    Contributors are why the project is not a solo project; the runbook says
    to say so.
    """
    outside = sorted(
        {
            login
            for login in logins
            if login
            and "@" not in login  # an email is never published (see below)
            and login != MAINTAINER
            and "dependabot" not in login.lower()
        }
    )
    if not outside:
        return None
    names = ", ".join(f"@{login}" for login in outside)
    return f"Thanks to {names} for their contributions."


def unresolved_contributors(logins: list[str]) -> list[str]:
    """Co-authors known only by email: never published, shown to the releaser.

    `co_author_logins` falls back to the email when a trailer carries no GitHub
    login. Release notes are public, so a personal address must not reach them
    (0.25.1's dry run would have printed one); the releaser credits the person
    by hand, or confirms they are already credited by login as a PR author.
    """
    return sorted({login for login in logins if login and "@" in login})


def compose_notes(repo: Path, version: str, logins: list[str]) -> str:
    notes = release_notes_for(repo, version)
    line = contributors_line(logins)
    if line:
        notes = notes.rstrip() + "\n\n" + line + "\n"
    return notes


# ---------------------------------------------------------------------------
# CI decision: the one definition of a verified commit
# ---------------------------------------------------------------------------

# Bound here, not copied: these ARE scripts/verified_commit.py's functions, so
# the tests that pin the release's verdict pin the hook's too.
_matches = verified_commit.matches
ci_decision = verified_commit.decide
remote_slug = verified_commit.remote_slug


def commit_verdict(
    sha: str, slug: str, required: tuple[str, ...] | None = None
) -> verified_commit.Verdict:
    """Is this commit verified? Asked of GitHub through this module's one
    subprocess seam, so the tests' `_check_output` answers it."""
    return verified_commit.verdict_for(
        sha, slug, lambda cmd: _check_output(cmd), required, post_merge=POST_MERGE_CHECKS
    )


def check_no_release_blockers(prs: list[dict]) -> None:
    if prs:
        listed = ", ".join(f"#{pr['number']} {pr.get('title', '')}".strip() for pr in prs)
        raise ReleaseError(
            f"open PR(s) labelled {BLOCKER_LABEL}: {listed}. Land or unlabel them before releasing."
        )


def origin_push_url(repo: Path) -> str:
    """Where `git push origin ...` goes. THE read of the remote: the slug, the
    re-check of it and the URL handed to the pre-push hook all come from here.

    `--push`, because the release pushes: with a `pushurl` set, `main` and the
    tag go there, not to the fetch URL, and it is that repository whose CI
    must have passed the commit and on which the release must be cut. Three
    reads that disagreed (two fetch, one push) would be the very split
    `check_remote_is_the_release_repo` exists to refuse.
    """
    return _check_output(["git", "-C", str(repo), "remote", "get-url", "--push", "origin"]).strip()


def resolve_repo_slug(repo: Path) -> str:
    """The `owner/name` this checkout releases: where `origin` pushes to.

    Every `gh --repo` call and the install spec read this, so the script
    releases the repository it is actually run from. Hard-coding it meant the
    org move (#182) would have left no release path at all: step (a) refused
    when `origin` disagreed, and `gh release view --repo` kept asking about
    the old address, which GitHub's redirects make *appear* to work -- the
    worse failure of the two, because it answers.

    A remote that is not a recognisable GitHub URL is a hard failure: a
    release cut against a guessed repository is not undoable.
    """
    url = origin_push_url(repo)
    slug = remote_slug(url)
    if not slug:
        raise ReleaseError(
            f"`origin` is {url!r}, which is not a GitHub repository URL. This "
            "script cuts a GitHub release, so it needs to know which repo "
            "`origin` is; it will not guess. Point `origin` at the GitHub "
            "remote, or run it from a checkout that does."
        )
    return slug


def check_remote_is_the_release_repo(repo: Path, slug: str) -> None:
    """The push target and the `gh` target must be the same repository.

    Everything irreversible is split between the two: `git push origin ...`
    moves `main` and pushes the tag, `gh release create --repo <slug>` cuts
    the release. The guard is about them AGREEING, not about which repo it is
    -- a fork releasing itself is legitimate, and after the org move so is
    `pyrite-wiki/pyrite`. What must never happen is pushing to one repo and
    cutting the release on another.

    Since both now derive from the same `origin`, this re-reads it rather than
    trusting the value it was handed: the resolve happens once at startup and
    a release is long enough for a remote to be re-pointed under it.
    """
    url = origin_push_url(repo)
    current = remote_slug(url)
    if current != slug:
        raise ReleaseError(
            f"`origin` now resolves to {current or 'unrecognised'} ({url!r}), "
            f"but this run is releasing {slug}: it would push main and the tag "
            "to one repo and cut the release on the other. Nothing was "
            "changed; re-run from a settled checkout."
        )


def check_tag_is_free(repo: Path, version: str, slug: str) -> None:
    """`v<version>` exists nowhere yet -- locally, on the remote, or as a release.

    Step d pushes `main` BEFORE it tags. Without this, a tag that already
    exists is discovered after `main` has already moved, which is the one
    failure mode the ordering was supposed to make impossible.
    """
    tag = f"v{version}"
    local = _check_output(["git", "-C", str(repo), "tag", "-l", tag]).strip()
    if local:
        raise ReleaseError(
            f"the tag {tag} already exists locally. Either this release is "
            f"already cut, or a stale local tag needs removing by hand "
            f"(`git tag -d {tag}`) -- this script never deletes refs."
        )
    remote = _check_output(
        ["git", "-C", str(repo), "ls-remote", "--tags", "origin", f"refs/tags/{tag}"]
    ).strip()
    if remote:
        raise ReleaseError(
            f"the tag {tag} already exists on origin:\n{remote}\n"
            "That release is cut. Release the next version instead."
        )
    try:
        _check_output(["gh", "release", "view", tag, "--repo", slug, "--json", "tagName"])
    except ReleaseError:
        pass  # `gh release view` exits non-zero when there is no such release
    else:
        raise ReleaseError(
            f"a GitHub release for {tag} already exists on {slug}. "
            "Release the next version instead."
        )


def check_main_can_fast_forward(repo: Path, sha: str) -> None:
    """`origin/main` must be an ancestor of the commit being released.

    The ruleset on `main` refuses a non-fast-forward push, so divergence would
    otherwise surface as a rejected push in the middle of step d. It is a
    precondition: divergence means `main` has commits `dev` lacks (a hotfix
    never merged back), and that needs a person, not a retry.
    """
    _check_output(["git", "-C", str(repo), "fetch", "origin", "main", "--tags"])
    try:
        _check_output(["git", "-C", str(repo), "merge-base", "--is-ancestor", "origin/main", sha])
    except ReleaseError as exc:
        raise ReleaseError(
            f"origin/main is not an ancestor of {sha[:12]}: the fast-forward in "
            "step d would be refused by the ruleset. main has commits dev lacks "
            "-- a hotfix that was never merged back? Find out why before "
            f"releasing (`git log --oneline {sha}..origin/main`).\n{exc}"
        ) from exc


DEFAULT_PRIVATE_REMOTE = "security"


def check_private_fixes_are_on_dev(repo: Path, sha: str, remote: str) -> None:
    """Every change on the private fixes repository's `dev` is on ``sha``.

    The rule: a release stops while the private fixes branch holds commits
    dev lacks. Security fixes are made in a private repository (the remote
    ``remote``) and carried to `dev` before a release. A commit counts as
    carried when ``sha`` holds it or a commit with the same change (git's
    patch id, so a cherry-pick counts); a fix re-applied in another form is
    not, and once it is on `dev` the private `dev` is reset to `dev`.

    A checkout without the remote is refused, not passed: a check that
    passes because it could not look checks nothing. A project that keeps no
    private fixes says so with ``--no-private-remote``.
    """
    remotes = _check_output(["git", "-C", str(repo), "remote"]).split()
    if remote not in remotes:
        raise ReleaseError(
            f"this checkout has no `{remote}` remote, so whether the private fixes "
            "repository holds changes dev lacks cannot be checked. Add it (`git remote "
            f"add {remote} <url>`), name another with --private-remote, or pass "
            "--no-private-remote if this project keeps no private fixes."
        )
    # Into FETCH_HEAD only (`--refmap=` updates no remote-tracking ref): a
    # dry run writes no ref.
    _check_output(["git", "-C", str(repo), "fetch", "--refmap=", remote, "refs/heads/dev"])
    private_dev = rev_parse(repo, "FETCH_HEAD")
    stranded = _check_output(
        [
            "git",
            "-C",
            str(repo),
            "log",
            "--no-merges",
            "--right-only",
            "--cherry-pick",
            "--format=%h %s",
            f"{sha}...{private_dev}",
        ]
    ).splitlines()
    stranded = [line for line in stranded if line.strip()]
    if stranded:
        listed = "\n".join(f"    {line}" for line in stranded)
        raise ReleaseError(
            f"{remote}/dev holds {len(stranded)} commit(s) whose change is not on "
            f"{sha[:12]}; a release stops while the private fixes branch holds "
            f"commits dev lacks:\n{listed}\nCarry each to dev; once dev holds them, "
            f"reset {remote}/dev to dev."
        )


def step_private_fixes(ctx: Context) -> None:
    """Step (a)'s question about the private fixes repository."""
    remote = ctx.private_remote
    if remote is None:
        ctx.runner.note("private fixes repository: not checked (--no-private-remote)")
        return
    if ctx.attempt(lambda: check_private_fixes_are_on_dev(ctx.repo, ctx.sha, remote)):
        ctx.runner.note(f"{remote}/dev holds no change {ctx.sha[:12]} lacks")


def check_no_local_changes(repo: Path) -> None:
    """Nothing uncommitted and nothing untracked.

    Untracked files count: `git status` counts them, and three of them made
    the 0.25.7 checkout dirty on release day. They are named, one per line,
    apart from the modified files -- "the checkout is dirty" sent the
    maintainer looking for an edit that was not there.
    """
    dirty = git_status_porcelain(repo)
    if not dirty:
        return
    lines = dirty.splitlines()
    untracked = [line[3:] for line in lines if line.startswith("??")]
    changed = [line for line in lines if not line.startswith("??")]
    parts = []
    if changed:
        parts.append(
            "uncommitted changes would not be in the released commit:\n"
            + "\n".join(f"    {line}" for line in changed)
        )
    if untracked:
        parts.append(
            f"{len(untracked)} untracked file(s) -- commit, ignore or remove each:\n"
            + "\n".join(f"    {path}" for path in untracked)
        )
    raise ReleaseError("the checkout is dirty -- " + "\n".join(parts))


def check_on_dev(repo: Path) -> None:
    branch = current_branch(repo)
    if branch != "dev":
        raise ReleaseError(
            f"on branch {branch!r}; a release is cut from dev. "
            "`git checkout dev && git pull --ff-only` first."
        )


def check_at_origin_dev(repo: Path) -> str:
    """HEAD is exactly `origin/dev`. Returns the SHA to release."""
    head = rev_parse(repo, "HEAD")
    upstream = rev_parse(repo, "origin/dev")
    if head != upstream:
        raise ReleaseError(
            f"HEAD ({head[:12]}) is not origin/dev ({upstream[:12]}). "
            "Only a commit CI has already seen may be released: "
            "`git fetch origin && git pull --ff-only`."
        )
    return head


def check_clean_checkout(repo: Path) -> str:
    """Clean `dev`, exactly at `origin/dev`. Returns the SHA to release."""
    check_no_local_changes(repo)
    check_on_dev(repo)
    return check_at_origin_dev(repo)


# ---------------------------------------------------------------------------
# the steps
# ---------------------------------------------------------------------------


@dataclass
class Context:
    repo: Path
    version: str
    runner: Runner
    wait_ci_minutes: int
    required_checks: tuple[str, ...] = DEFAULT_REQUIRED_CHECKS
    skip_install_check: bool = False
    rehearse_install_check: bool = False
    docker_check: bool = False
    # The remote holding private (security) fixes; None when the project keeps
    # none (`--no-private-remote`).
    private_remote: str | None = DEFAULT_PRIVATE_REMOTE
    sha: str = ""
    notes: str = ""
    # `owner/name` from `origin`, resolved once at startup. Every `gh --repo`
    # call and the install spec read this, so the script releases the repo the
    # checkout actually points at rather than a literal that goes stale the
    # day the project moves (#259).
    slug: str = ""
    # Dry run only: every check that would stop `--execute`, as (step, why).
    # A rehearsal that stops at the first one hides the rest until release day.
    problems: list[tuple[str, str]] = field(default_factory=list)
    # Not failures, but things a "looks releasable" must not be silent about.
    cautions: list[str] = field(default_factory=list)
    step_key: str = ""
    # The day this run is for, captured once when the run starts (#1128).
    # Every date check reads it, never the wall clock, so a run that starts
    # before midnight and checks after it still compares one day.
    day: date = field(default_factory=lambda: current_day())

    def attempt(self, check: Callable[[], object]) -> bool:
        """Run one check; True when it passed.

        Under `--execute` a failure stops the release right here, as it always
        has: the ReleaseError propagates and nothing after it runs. In a dry
        run it is recorded and printed, and the next check still runs, so one
        rehearsal names everything that would stop the real thing.
        """
        try:
            check()
        except ReleaseError as exc:
            if self.runner.execute:
                raise
            self.record(exc)
            return False
        return True

    def record(self, exc: ReleaseError) -> None:
        message = str(exc)
        self.problems.append((self.step_key, message))
        print(f"    !! WOULD STOP --execute: {message.splitlines()[0]}")


@dataclass
class Step:
    key: str
    name: str
    irreversible: bool
    run: Callable[[Context], None]
    # A check can still stop the release. Everything after the tag exists
    # cannot, whatever it finds, so it is not one -- and the ordering
    # invariant (no irreversible step before a check) is asserted over these.
    is_check: bool = True


def check_flagship_hallway_record(repo: Path) -> tuple[bool, str]:
    """Compare the latest commit touching the flagship tutorial or its research
    skills against the latest commit touching a dated flagship hallway record
    (#1669).

    The record is current when the watched paths' latest commit is the same as,
    or an ancestor of, the latest dated record's commit — so updating the
    tutorial's timing paragraph in the same commit as the record (or squash-
    merging the PR on a later day) stays current, while any edit to the page or
    skills after the record marks it stale even on the same day.

    Returns `(is_current, reminder_message)`. Never raises: this check is a
    pre-release reminder, not a gate.
    """
    feedback_dir = repo / "feedback"
    dated: list[tuple[date, Path]] = []
    if feedback_dir.is_dir():
        for entry in feedback_dir.iterdir():
            if not entry.is_file():
                continue
            match = FLAGSHIP_HALLWAY_RECORD_RE.match(entry.name)
            if not match:
                continue
            try:
                dated.append((date.fromisoformat(match.group(1)), entry))
            except ValueError:
                continue

    if not dated:
        return (
            False,
            "flagship hallway check: no dated record found under feedback/ "
            f"(see {FLAGSHIP_HALLWAY_PROCEDURE})",
        )

    _record_date, record_path = max(dated, key=lambda item: (item[0], item[1].name))
    record_rel = f"feedback/{record_path.name}"
    try:
        record_sha = _check_output(
            ["git", "-C", str(repo), "log", "-1", "--format=%H", "--", record_rel]
        ).strip()
        watched_sha = _check_output(
            [
                "git",
                "-C",
                str(repo),
                "log",
                "-1",
                "--format=%H",
                "--",
                *FLAGSHIP_HALLWAY_WATCH_PATHS,
            ]
        ).strip()
    except ReleaseError:
        record_sha = ""
        watched_sha = ""

    record_sha = record_sha.splitlines()[0].strip() if record_sha else ""
    watched_sha = watched_sha.splitlines()[0].strip() if watched_sha else ""
    if not record_sha or not watched_sha:
        return (
            False,
            f"flagship hallway check: unknown ({record_path.name}; "
            "git history unavailable for record or watched paths)",
        )

    if watched_sha == record_sha:
        return (
            True,
            f"flagship hallway check: current ({record_path.name} at "
            f"{record_sha[:12]}, same commit as latest tutorial/skill change)",
        )

    try:
        _check_output(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", watched_sha, record_sha]
        )
    except ReleaseError:
        return (
            False,
            f"flagship hallway check: STALE ({record_path.name} at "
            f"{record_sha[:12]}, watched tutorial/skill paths moved to "
            f"{watched_sha[:12]}; see {FLAGSHIP_HALLWAY_PROCEDURE})",
        )

    return (
        True,
        f"flagship hallway check: current ({record_path.name} at "
        f"{record_sha[:12]} covers tutorial/skill commit {watched_sha[:12]})",
    )


def step_preconditions(ctx: Context) -> None:
    ctx.runner.note(f"this checkout: {ctx.repo} (the checks below describe it, and this machine)")
    # Not a git checkout at all: nothing below can be asked, in either mode.
    ctx.sha = rev_parse(ctx.repo, "HEAD")

    clean = ctx.attempt(lambda: check_no_local_changes(ctx.repo))
    on_dev = ctx.attempt(lambda: check_on_dev(ctx.repo))
    at_origin = ctx.attempt(lambda: check_at_origin_dev(ctx.repo))
    if clean and on_dev and at_origin:
        ctx.runner.note(f"dev is clean at origin/dev: {ctx.sha}")
    else:
        # Dry run only (`--execute` has already stopped). The rest is still
        # worth knowing, and it is asked about the commit that is checked out.
        ctx.runner.note(f"rehearsing the remaining checks against HEAD, {ctx.sha[:12]}")

    if ctx.attempt(lambda: check_version_matches(ctx.repo, ctx.version)):
        ctx.runner.note(f"pyproject.toml version == {ctx.version}")

    if ctx.attempt(lambda: check_readme_install_tag(ctx.repo, ctx.version)):
        ctx.runner.note(f"README.md install tag == v{ctx.version}")

    if ctx.attempt(lambda: check_pyrite_mcp_matches(ctx.repo, ctx.version)):
        ctx.runner.note(
            f"pyrite-mcp version, pyrite dependency tag and README tags == {ctx.version}"
        )

    if ctx.attempt(lambda: check_changelog(ctx.repo, ctx.version, ctx.day)):
        ctx.runner.note(f"CHANGELOG has `## [{ctx.version}] - {ctx.day.isoformat()}` with content")
    if ctx.attempt(lambda: check_lock_is_current(ctx.repo)):
        ctx.runner.note(
            "uv.lock matches pyproject.toml (uv lock --check; none kept = nothing to check)"
        )

    # Non-gating reminder (#1669): print whether the latest flagship tutorial
    # hallway record is current relative to the page and research skills.
    _hallway_current, hallway_note = check_flagship_hallway_record(ctx.repo)
    ctx.runner.note(hallway_note)

    # Asked unconditionally, as before: the notes are read out of the CHANGELOG
    # section, and `_print_notes` stays silent when there is no section to read,
    # so a missing section is still named once, by the check above (#889). Every
    # other changelog-check failure leaves a section to read, and printing those
    # notes before the cut is what the rehearsal is for.
    ctx.attempt(lambda: _print_notes(ctx))

    # Resolve the repository here, inside the step, so a bad `origin` reads as
    # `FAIL at preconditions` with the header above it rather than as a raw
    # git error printed before the run has announced itself.
    def resolve() -> None:
        ctx.slug = resolve_repo_slug(ctx.repo)
        check_remote_is_the_release_repo(ctx.repo, ctx.slug)

    if not ctx.attempt(resolve):
        # Everything further asks GitHub about a repository, and there is none
        # to ask about. Said once, as its own finding, rather than as four
        # failures that all mean "origin".
        ctx.slug = ""
        ctx.record(
            ReleaseError(
                "not checked, because `origin` names no GitHub repository: that "
                f"v{ctx.version} is free, that main can fast-forward, the "
                f"{BLOCKER_LABEL} label and its PRs, and CI"
            )
        )
        return
    ctx.runner.note(f"origin is {ctx.slug}, the repo this releases")

    if ctx.attempt(lambda: check_tag_is_free(ctx.repo, ctx.version, ctx.slug)):
        ctx.runner.note(f"v{ctx.version} exists neither locally, on origin, nor as a release")

    if ctx.attempt(lambda: check_main_can_fast_forward(ctx.repo, ctx.sha)):
        ctx.runner.note(f"origin/main is an ancestor of {ctx.sha[:12]}: step d can fast-forward")

    if ctx.attempt(lambda: _check_blockers(ctx)):
        ctx.runner.note(f"no open PRs labelled {BLOCKER_LABEL}")

    step_private_fixes(ctx)


def _print_notes(ctx: Context) -> None:
    # Print the notes here rather than in step (d): by step (d) the next thing
    # to happen is the push, and "the release notes are wrong" is a reason to
    # stop. Fragments make this the only place the assembled section can be
    # read before the tag -- CHANGELOG.md does not contain it yet.
    #
    # No section, no notes: `check_changelog` has already named the missing
    # section, and saying it again here would count one problem twice (#889).
    # Every other changelog-check failure leaves a section to read -- undated,
    # dated for another day, or empty -- and those notes still print, because
    # reading them before the cut is the rehearsal's main purpose.
    try:
        _section_span(_read_changelog(ctx.repo), ctx.version, ctx.day)
    except ReleaseError:
        return

    fragments = collect_fragments(ctx.repo)
    notes = release_notes_for(ctx.repo, ctx.version)
    ctx.runner.note(
        f"{len(fragments)} changelog fragment(s) under {FRAGMENT_DIR_NAME}/"
        if fragments
        else f"no fragments under {FRAGMENT_DIR_NAME}/; the notes are the section as written"
    )
    ctx.runner.note(f"release notes for v{ctx.version} (the section plus the fragments):")
    print()
    for line in notes.rstrip().splitlines():
        print(f"      {line}" if line else "")
    print()


def _check_blockers(ctx: Context) -> None:
    # `--repo` on every gh call: it otherwise infers the repo from the cwd,
    # which is not necessarily the repo being released.
    labels = _gh_json(
        ["gh", "label", "list", "--repo", ctx.slug, "--json", "name", "--limit", "200"]
    )
    known = {entry.get("name") for entry in labels} if isinstance(labels, list) else set()
    if BLOCKER_LABEL not in known:
        # Hard stop, not a note. Skipping the blocker query when the label is
        # missing makes the precondition inert exactly when it has never been
        # set up -- the first release, which is the one that most needs it.
        # This script does not create labels; creating one silently would let a
        # release invent its own permission to proceed.
        raise ReleaseError(
            f"the {BLOCKER_LABEL!r} label does not exist on {ctx.slug}, so the "
            "blocker check cannot be evaluated and the release will not guess. "
            "It is a one-time prerequisite -- create it and run this again:\n"
            f"    gh label create {BLOCKER_LABEL} --repo {ctx.slug} "
            "--description 'Must not ship in the next release' --color B60205"
        )
    blockers = _gh_json(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            ctx.slug,
            "--state",
            "open",
            "--label",
            BLOCKER_LABEL,
            "--json",
            "number,title",
        ]
    )
    check_no_release_blockers(blockers if isinstance(blockers, list) else [])


def step_ci(ctx: Context) -> None:
    required = tuple(ctx.required_checks)
    deadline = time.monotonic() + ctx.wait_ci_minutes * 60
    while True:
        verdict = commit_verdict(ctx.sha, ctx.slug, required)
        checks = list(verdict.checks)
        if verdict.state == CI_PASSED:
            ctx.runner.note(
                f"{ctx.sha[:12]} is verified: required check(s) green: {verdict.detail}"
            )
            other = [
                c.get("name")
                for c in checks
                if not any(_matches(c.get("name", ""), r) for r in required)
                and c.get("conclusion") not in ("success", "skipped", None)  # advisory only
            ]
            if other:
                ctx.runner.note(
                    f"(advisory, not blocking: {', '.join(other)} -- not in "
                    "--require-check, so it does not hold the release)"
                )
            return
        if verdict.state == CI_FAILED:
            raise ReleaseError(_not_green_message(ctx.sha, verdict))
        if verdict.state == CI_MISSING:
            raise ReleaseError(
                f"{verdict.detail}. Push the commit to dev and let CI run (if that "
                "run has only just started, run this again) -- this script never "
                "starts one, because a run it started is not the run the merge gate saw."
            )
        if verdict.state != CI_PENDING:
            # The lookup failed, or answered with something that cannot be
            # read as a verdict. Never a pass, and never "CI has not run yet":
            # a network or auth failure must not be mistaken for either.
            raise ReleaseError(
                f"could not establish whether {ctx.sha[:12]} is verified: "
                f"{verdict.detail}. Nothing was assumed; fix the lookup "
                "(`gh auth status`, the network) and run this again."
            )
        # pending
        now = time.monotonic()
        if now >= deadline:
            raise ReleaseError(
                f"a required check is still running on {ctx.sha[:12]} after "
                f"{ctx.wait_ci_minutes} min: {verdict.detail}. "
                "Re-run with a longer --wait-ci, or wait and try again."
            )
        # Never sleep past the deadline: a fixed 30s against 5s remaining
        # wastes 25s and reports the timeout later than it was actually reached.
        remaining = deadline - now
        nap = min(30.0, remaining)
        ctx.runner.note(f"required check(s) still running on {ctx.sha[:12]}; waiting {nap:.0f}s")
        time.sleep(nap)


def _not_green_message(sha: str, verdict: verified_commit.Verdict) -> str:
    """Why a red verdict refuses, naming the workflow run and the remedy.

    Every workflow run that ran the check on this commit must be green, so a
    single cancelled or flaky run refuses a commit whose other runs passed.
    Nothing is wrong on dev then, and "fix it on dev" sends the maintainer
    nowhere: the remedy is to re-run THAT run, and it has to be named. This
    script never runs the command it prints.
    """
    lines = [
        f"a required check is not green on {sha[:12]}, in "
        f"{len(verdict.not_green)} of the workflow run(s) that ran it: {verdict.detail}.",
        "Every workflow run that ran the check on this commit must be green.",
    ]
    for name, conclusion, where, run_id in verdict.not_green:
        if run_id:
            lines.append(
                f"  {name}={conclusion}: {where}\n"
                f"    if that run was cancelled or flaky, re-run it and release when it "
                f"is green:  gh run rerun {run_id} --repo {verdict.slug}"
            )
        else:
            lines.append(
                f"  {name}={conclusion}: {where} -- re-run that workflow run from the "
                "commit's checks page if it was cancelled or flaky"
            )
    lines.append(
        "If it is red for a real reason, fix it on dev: the tagged commit must be one CI passed."
    )
    return "\n".join(lines)


def step_push_rehearsal(ctx: Context) -> None:
    """What this machine's pre-push hook will do for the pushes step d makes.

    Step d pushes the commit to `main`, then the tag. git runs the pre-push
    hook for each, and on 0.25.7 the first one re-ran the full local suite --
    on a commit CI had passed -- in a venv with no `hypothesis`, and blocked
    the release at its first write. Nothing in front of it had asked.

    The answer comes from the hook's own decision code, run with the hook's
    own interpreter (`scripts/test-affected --preflight`), so this cannot
    drift from what the push will meet:

      skip        the commit is verified (the same definition step b used), or
                  its tree already passed here. Nothing will run.
      would run   the suite will run at the push, and it imports. That is
                  allowed -- PYRITE_PUSH_FORCE=1 asks for exactly this -- and
                  it is said loudly: whether it passes is unknown until it
                  runs. A red run stops `--execute` at its first write, before
                  anything has moved.
      cannot run  the suite would run and does not import, or there is no
                  `.venv` and the hook refuses. A failed check.

    It is conservative about one thing: the hook runs only when the pushed
    range touches code, and this asks as though it always does.
    """
    hook = _check_output(["git", "-C", str(ctx.repo), "rev-parse", "--git-path", "hooks/pre-push"])
    hook_path = Path(hook.strip() or "hooks/pre-push")
    if not hook_path.is_absolute():
        hook_path = ctx.repo / hook_path
    if not hook_path.is_file():
        ctx.runner.note(
            f"no pre-push hook is installed here ({hook_path}): "
            "the pushes in step d run nothing on this machine"
        )
        return

    python = ctx.repo / ".venv" / "bin" / "python"
    if not os.access(python, os.X_OK):
        raise ReleaseError(
            f"the pre-push hook would refuse the push to main: there is no {python}, "
            "and the hook does not fall back to another checkout's interpreter. "
            'Create it (`uv venv && uv pip install -e ".[all,dev]"`) and run this again.'
        )
    script = ctx.repo / "scripts" / "test-affected"
    url = origin_push_url(ctx.repo)
    env = {
        **os.environ,
        # What pre-commit hands the hook for `git push origin <sha>:refs/heads/main`.
        "PRE_COMMIT_FROM_REF": rev_parse(ctx.repo, "origin/main"),
        "PRE_COMMIT_TO_REF": ctx.sha,
        "PRE_COMMIT_REMOTE_NAME": "origin",
        "PRE_COMMIT_REMOTE_URL": url,
        # A dry run changes nothing on disk, a `scripts/__pycache__` included.
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    workers = os.environ.get("PYRITE_PUSH_WORKERS") or "2"
    try:
        out = _check_output(
            [str(python), str(script), "--preflight", "-n", workers], cwd=ctx.repo, env=env
        )
    except ReleaseError as exc:
        raise ReleaseError(
            "the pre-push hook would stop the push to main on this machine. "
            "Its own preflight says:\n" + str(exc)
        ) from exc
    answer = next((line for line in out.splitlines() if line.startswith("preflight: ")), "")
    if answer.startswith("preflight: skip: "):
        ctx.runner.note(f"push to main: the hook skips -- {answer[len('preflight: skip: ') :]}")
    elif answer.startswith("preflight: would run: "):
        caution = (
            "the pre-push hook WILL RUN the suite at the push to main "
            f"({answer[len('preflight: would run: ') :]}). Whether it passes is not "
            "known until it runs; a red run stops --execute at its first write, "
            "before anything has moved."
        )
        ctx.cautions.append(caution)
        ctx.runner.note(f"!! {caution}")
    else:
        raise ReleaseError(
            f"the pre-push hook's preflight gave no answer this script understands: {out!r}"
        )
    # pre-commit's pre-push shim (hook_impl._pre_push_ns, 4.7) runs hooks for a
    # new ref only over the commits the remote lacks. After the push to main
    # it lacks none, so the tag push runs nothing; were that to change, the
    # tag's commit is this same SHA and gets this same answer.
    ctx.runner.note(
        "push of the tag: the same commit, which origin then has -- the hook has nothing to run"
    )


def step_release_layer(ctx: Context) -> None:
    """What a user actually gets, verified before the tag exists (ADR-0032 §3a).

    Installs from the SHA -- not the tag, which does not exist yet -- into a
    throwaway venv, checks `pyrite --version`, and runs the getting-started
    tutorial against that install.

    Nothing here is irreversible: it writes only to a temp directory. It is
    still minutes of network and CPU, so a dry run prints the commands instead
    of running them; `--install-check` rehearses it for real without
    `--execute`, which is how you test this step before release day.
    """
    if ctx.skip_install_check:
        ctx.runner.note("SKIPPED (--skip-install-check): nothing verified about the install")
        return

    if not (ctx.runner.execute or ctx.rehearse_install_check):
        spec = f"pyrite[{INSTALL_CHECK_EXTRAS}] @ git+https://github.com/{ctx.slug}@{ctx.sha}"
        sw_spec = (
            f"pyrite-software-kb @ git+https://github.com/{ctx.slug}@{ctx.sha}"
            "#subdirectory=extensions/software-kb"
        )
        print("    WOULD RUN: uv venv <tmp>")
        print(f'    WOULD RUN: uv pip install --python <tmp>/bin/python "{spec}"')
        print(f'    WOULD RUN: uv pip install --python <tmp>/bin/python "{sw_spec}"')
        print(f"    WOULD RUN: <tmp>/bin/pyrite --version    (must contain {ctx.version})")
        print("    WOULD RUN: PYRITE_TUTORIAL_VENV=<tmp> scripts/run_tutorial.sh")
        for page in TUTORIAL_PAGES:
            print(f"    WOULD RUN: PYRITE_TUTORIAL_VENV=<tmp> scripts/run_tutorial.sh {page}")
        if ctx.docker_check:
            print(f"    WOULD RUN: docker build -t pyrite:{ctx.version} .")
        else:
            print("    (docker build skipped; pass --docker-check to build it)")
        ctx.runner.note(
            "pass --install-check to actually run this step in a dry run "
            "(minutes: a real install from GitHub plus the tutorial)"
        )
        return

    if not shutil.which("uv"):
        raise ReleaseError(
            "uv is not on PATH; the install check needs it "
            "(https://docs.astral.sh/uv/). Install it, or pass "
            "--skip-install-check and do the runbook's clean-venv check by hand."
        )

    venv = Path(tempfile.mkdtemp(prefix="pyrite-release-venv-"))
    spec = f"pyrite[{INSTALL_CHECK_EXTRAS}] @ git+https://github.com/{ctx.slug}@{ctx.sha}"
    sw_spec = (
        f"pyrite-software-kb @ git+https://github.com/{ctx.slug}@{ctx.sha}"
        "#subdirectory=extensions/software-kb"
    )
    try:
        ctx.runner.note(f"temp venv: {venv}")
        print(f"    RUN: uv venv {venv}")
        _check_output(["uv", "venv", str(venv)])
        print(f'    RUN: uv pip install --python {venv}/bin/python "{spec}"')
        _check_output(["uv", "pip", "install", "--python", str(venv / "bin" / "python"), spec])
        print(f'    RUN: uv pip install --python {venv}/bin/python "{sw_spec}"')
        _check_output(["uv", "pip", "install", "--python", str(venv / "bin" / "python"), sw_spec])

        reported = _check_output([str(venv / "bin" / "pyrite"), "--version"]).strip()
        if ctx.version not in reported:
            raise ReleaseError(
                f"the install from {ctx.sha[:12]} reports {reported!r}, which does "
                f"not contain {ctx.version}. A user installing the tag would get "
                "the wrong version."
            )
        ctx.runner.note(f"`pyrite --version` from the install: {reported}")

        env = dict(os.environ)
        env["PYRITE_TUTORIAL_VENV"] = str(venv)
        print(
            f"    RUN: PYRITE_TUTORIAL_VENV={venv} scripts/run_tutorial.sh"
            "   (docs/getting-started.md against the install)"
        )
        _check_output([str(ctx.repo / "scripts" / "run_tutorial.sh")], cwd=ctx.repo, env=env)
        ctx.runner.note("getting-started tutorial ran clean against the install")
        for page in TUTORIAL_PAGES:
            print(f"    RUN: PYRITE_TUTORIAL_VENV={venv} scripts/run_tutorial.sh {page}")
            _check_output(
                [str(ctx.repo / "scripts" / "run_tutorial.sh"), page],
                cwd=ctx.repo,
                env=env,
            )
            ctx.runner.note(f"{page} ran clean against the install")
    finally:
        shutil.rmtree(venv, ignore_errors=True)

    if not ctx.docker_check:
        ctx.runner.note(
            "docker build not run (pass --docker-check to build it). Nothing "
            "publishes the image: neither CI nor this script pushes to a "
            "registry, so the build verified an artifact that never left the "
            "machine -- while being able to fail a release, which it did twice "
            "on 0.24.3."
        )
        return

    dockerfile = ctx.repo / "Dockerfile"
    if not shutil.which("docker"):
        ctx.runner.note(
            "!! DOCKER NOT VERIFIED: `docker` is not on PATH, so the image in "
            "the release notes is unproven on this machine. Say so in the notes, "
            "or run the build somewhere with docker."
        )
    elif not dockerfile.exists():
        ctx.runner.note(f"!! DOCKER NOT VERIFIED: no Dockerfile at {dockerfile}")
    else:
        print(f"    RUN: docker build -t pyrite:{ctx.version} .")
        _check_output(["docker", "build", "-t", f"pyrite:{ctx.version}", "."], cwd=ctx.repo)
        ctx.runner.note(f"docker image pyrite:{ctx.version} built")


def _contributor_logins(since_tag: str | None, slug: str) -> list[str]:
    if not since_tag:
        return []
    merged_at = _check_output(
        [
            "gh",
            "api",
            f"repos/{slug}/releases/tags/{since_tag}",
            "--jq",
            ".published_at",
        ]
    ).strip()
    if not merged_at:
        return []
    prs = _gh_json(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            slug,
            "--state",
            "merged",
            "--base",
            "dev",
            "--search",
            # Keep the time component. `merged:>2026-09-18` means "after that
            # day ENDS", so truncating a published_at of 09-18T09:22Z to a bare
            # date silently drops every PR merged earlier that same day -- two
            # of them, when 0.24.3 was cut.
            f"merged:>{merged_at}",
            "--limit",
            "200",
            "--json",
            "author",
        ]
    )
    if not isinstance(prs, list):
        return []
    logins = [pr.get("author", {}).get("login", "") for pr in prs]
    return logins + _co_author_logins_since(since_tag)


def _co_author_logins_since(since_tag: str) -> list[str]:
    """Co-authors named in the commits this release ships.

    A PR author is not the only person whose work is in a release (#248). This
    reads `Co-authored-by:` trailers over `<since_tag>..HEAD` -- the form
    CONTRIBUTING asks for, and the only one that survives the merge queue's
    squash. Failure here must not block a release: a missing credit is a thing
    a human can add to the notes, and `git log` failing is not a reason to stop
    shipping.
    """
    try:
        out = _check_output(
            [
                "git",
                "log",
                f"{since_tag}..HEAD",
                "--format=%(trailers:key=Co-authored-by,valueonly)",
            ]
        )
    except ReleaseError:
        return []
    return co_author_logins([line for line in out.splitlines() if line.strip()])


def _tag_is_released(repo: Path, tag: str) -> bool:
    """Did `main` actually move to this tag?

    Not "does a GitHub release exist": the accidental `v0.24.2` had one, empty
    and unnamed. What makes a tag a release in this project is step (d) --
    `main` fast-forwards to the commit. A tag `main` never reached names a
    commit nobody was ever shipped.
    """
    try:
        sha = _check_output(["git", "-C", str(repo), "rev-list", "-n1", tag]).strip()
        if not sha:
            return False
        _check_output(["git", "-C", str(repo), "merge-base", "--is-ancestor", sha, "origin/main"])
        return True
    except ReleaseError:
        return False


def _previous_tag(repo: Path, exclude: str | None = None) -> str | None:
    """The newest tag `main` actually moved to, for the contributor window.

    `git describe --tags --abbrev=0` returns the newest *tag*, which is not
    the same thing. Cutting 0.24.3 it returned `v0.24.2` -- a tag pointing at
    a mid-development commit whose own pyproject said 0.24.1, published with
    an empty release by accident. An accidental tag is not a release
    boundary, and anchoring the window to one moves it by an arbitrary amount.
    """
    try:
        tags = _check_output(
            ["git", "-C", str(repo), "tag", "--list", "v*", "--sort=-v:refname"]
        ).splitlines()
    except ReleaseError:
        return None
    for tag in (t.strip() for t in tags):
        if not tag or tag == exclude:
            continue
        if _tag_is_released(repo, tag):
            return tag
    return None


def step_publish(ctx: Context) -> None:
    """IRREVERSIBLE. Fast-forward main, tag, push the tag, cut the release.

    `git push origin <sha>:refs/heads/main` is a fast-forward-only push: the
    ruleset on main refuses anything else, which is the safety net. No force,
    no lease, no delete.
    """
    tag = f"v{ctx.version}"
    logins = _contributor_logins(_previous_tag(ctx.repo, exclude=tag), ctx.slug)
    ctx.notes = compose_notes(ctx.repo, ctx.version, logins)
    line = contributors_line(logins)
    ctx.runner.note(
        "release notes: the CHANGELOG section and the assembled fragments (printed in step a)"
        + (f" + {line}" if line else " (no outside contributors this cycle)")
    )
    unresolved = unresolved_contributors(logins)
    if unresolved:
        ctx.runner.note(
            "NOT credited (co-author with no GitHub login; emails are never published): "
            + ", ".join(unresolved)
            + " -- credit by hand if they are not already named above"
        )

    ctx.runner.run_write(
        ["git", "-C", str(ctx.repo), "push", "origin", f"{ctx.sha}:refs/heads/main"]
    )
    ctx.runner.run_write(
        [
            "git",
            "-C",
            str(ctx.repo),
            "tag",
            "-a",
            tag,
            "-m",
            f"{tag}: see CHANGELOG.md",
            ctx.sha,
        ]
    )
    ctx.runner.run_write(["git", "-C", str(ctx.repo), "push", "origin", tag])

    # A context-managed temp dir, and written only under --execute: a dry run
    # must change nothing on disk, and the old code wrote a notes file into the
    # system temp dir outside the Runner choke point and never removed it.
    with tempfile.TemporaryDirectory(prefix="pyrite-release-notes-") as tmpdir:
        notes_file = Path(tmpdir) / "notes.md"
        if ctx.runner.execute:
            notes_file.write_text(ctx.notes)
            ctx.runner.note(f"(notes written to {notes_file})")
        else:
            ctx.runner.note(f"(would write the notes to {notes_file})")
        # --repo explicitly: `gh` otherwise infers it from the cwd, which is not
        # necessarily the repo being released, and a release cut against the wrong
        # repo is not undoable.
        ctx.runner.run_write(
            [
                "gh",
                "release",
                "create",
                tag,
                "--repo",
                ctx.slug,
                "--title",
                tag,
                "--notes-file",
                str(notes_file),
            ]
        )


def _inline_fragments(text: str, version: str, assembled: str) -> str:
    """The CHANGELOG with the assembled fragments written under `## [version]`.

    The fragments are the release's entries: once the tag carries them in its
    notes, the file has to carry them too, or CHANGELOG.md documents every
    release except the ones cut since fragments existed. They go under the
    *released* heading, not under the reopened `[Unreleased]` -- they shipped.
    """
    heading, end = _section_span(text, version)
    written = text[heading.end() : end].strip()
    body = "\n\n".join(part for part in (written, assembled.strip()) if part)
    return text[: heading.end()] + "\n\n" + body + "\n\n" + text[end:]


def step_post_release(ctx: Context) -> None:
    """IRREVERSIBLE (a commit, on a fresh branch). Consume the fragments that
    shipped, and reopen `[Unreleased]`.

    Two edits to one file, so one commit:

    * The fragments assembled into the released section. Leaving them under
      `changelog.d/` would republish every entry in the *next* release, and
      leaving CHANGELOG.md without them would mean the file documents every
      release except this one.
    * A fresh `## [Unreleased]` heading, when the file does not already carry
      one -- a second empty one would only be noise.

    A NO-OP when there is neither work to do: nothing to consume and the
    heading already there.

    The commit goes on `release/reopen-unreleased-<version>`, cut from the
    released commit, never on local `dev`. `dev` takes pull requests only (the
    ruleset refuses a direct push), so a commit on the local branch could not
    be pushed anyway -- and it would leave the checkout ahead of `origin/dev`,
    which is exactly the state step a refuses on the next release.

    pyproject.toml is deliberately NOT bumped to a `.dev0`: `pyrite.__version__`
    reads it and `tests/test_version_consistency.py` pins it, so dev between
    releases reports the last released version -- the runbook's long-standing
    behaviour. The next release's bump is part of its own release commit.
    """
    changelog = ctx.repo / "CHANGELOG.md"
    text = _read_changelog(ctx.repo)

    consumed = fragment_paths(ctx.repo)
    assembled = assemble_fragments(ctx.repo)
    has_unreleased = bool(re.search(r"^##\s*\[Unreleased\]", mask_fenced_blocks(text), re.M))

    if not consumed and has_unreleased:
        ctx.runner.note(
            "CHANGELOG already has an `[Unreleased]` section and there are no "
            "fragments to consume; nothing to do"
        )
        return

    updated = text
    if assembled:
        updated = _inline_fragments(updated, ctx.version, assembled)
    if not has_unreleased:
        marker = re.search(
            rf"^##\s*\[{re.escape(ctx.version)}\]", mask_fenced_blocks(updated), re.M
        )
        if not marker:
            raise ReleaseError("cannot reopen [Unreleased]: the released section vanished")
        updated = updated[: marker.start()] + "## [Unreleased]\n\n" + updated[marker.start() :]

    branch = f"release/reopen-unreleased-{ctx.version}"
    ctx.runner.run_write(["git", "-C", str(ctx.repo), "checkout", "-b", branch, ctx.sha])

    described = []
    if assembled:
        described.append(f"{len(consumed)} fragment(s) assembled into `## [{ctx.version}]`")
    if not has_unreleased:
        described.append("a fresh `## [Unreleased]`")
    what = " and ".join(described)
    if ctx.runner.execute:
        changelog.write_text(updated)
        print(f"    RUN: write CHANGELOG.md with {what}")
    else:
        print(f"    WOULD RUN: write CHANGELOG.md with {what}")

    # Removing the files is a write like writing the CHANGELOG above, and is
    # printed the same way: a dry run removes nothing. Plain `unlink` rather
    # than `git rm`, because the commit below names `changelog.d/` in its
    # pathspec and `git commit -- <path>` stages the deletions it finds there
    # -- while `git rm` would fail outright on a fragment that was never added
    # to the index, in the middle of an irreversible step.
    for path in consumed:
        rendered = f"remove {FRAGMENT_DIR_NAME}/{path.name} (assembled above)"
        if ctx.runner.execute:
            path.unlink(missing_ok=True)
            print(f"    RUN: {rendered}")
        else:
            print(f"    WOULD RUN: {rendered}")

    paths = ["CHANGELOG.md"]
    if consumed:
        paths.append(f"{FRAGMENT_DIR_NAME}/")
    ctx.runner.run_write(
        [
            "git",
            "-C",
            str(ctx.repo),
            "commit",
            "-m",
            f"chore: consume changelog fragments and open [Unreleased] after v{ctx.version}",
            "--",
            *paths,
        ]
    )
    ctx.runner.note(
        f"local dev is untouched; the commit is on {branch}. Open it as a PR like any other change:"
    )
    ctx.runner.note(f"  git push -u origin {branch}")
    ctx.runner.note("  gh pr create --base dev --fill")


def step_handoff(ctx: Context) -> None:
    """What the release does NOT do, said out loud while it is still in mind.

    Changes nothing and can stop nothing -- by the time it runs, the tag
    exists. It is here because the steps this script cannot automate are the
    ones that get forgotten, and a release is not finished when the tag is
    pushed.

    pyrite.wiki is the case that motivated it: the marketing site lives
    outside this repo, and it carries version-specific claims (the current
    version, tool counts, test counts) that go stale silently the moment a
    release lands. Nothing in this path can update it.
    """
    tag = f"v{ctx.version}"
    if ctx.runner.execute:
        print("    The tag is cut. These are yours -- nothing here is automated:")
    else:
        print("    After --execute, these would be yours -- nothing here is automated:")
    print()
    print(f"    1. pyrite.wiki -- the site lives OUTSIDE this repo. Update it for {tag}:")
    print("         - the version it names, and any install command pinned to a tag")
    print("         - the counts it quotes (MCP tools, tests, ADRs); they drift every")
    print("           release and the top GitHub referrer is chatgpt.com, so these are")
    print("           what gets quoted to prospective users")
    print(f"         - whatever {tag} added that the site's feature list should say")
    print()
    print("    2. Deploys -- the tag does not deploy itself (site mapping, runbook):")
    print("       (demo.pyrite.wiki follows dev HEAD automatically; nothing to do)")
    print()
    print(
        f"    3. The [Unreleased] commit from step e is on "
        f"release/reopen-unreleased-{ctx.version} and still needs a PR to dev."
    )
    print()
    print(f"    4. Announce {tag} wherever the release is announced.")


STEPS: list[Step] = [
    Step("preconditions", "a. preconditions", False, step_preconditions),
    Step("ci", "b. CI is green on this SHA", False, step_ci),
    Step(
        "push_rehearsal",
        "b2. this machine's pre-push hook, for the pushes in step d",
        False,
        step_push_rehearsal,
    ),
    Step("release_layer", "c. release layer: install, tutorial, docker", False, step_release_layer),
    Step("publish", "d. main, tag, GitHub release", True, step_publish, is_check=False),
    Step("post_release", "e. reopen [Unreleased]", True, step_post_release, is_check=False),
    Step(
        "handoff",
        "f. what is still yours to do",
        False,
        step_handoff,
        is_check=False,
    ),
]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="scripts/release.py",
        description="Cut a Pyrite release from a CI-verified dev commit. "
        "Dry run by default: nothing is written without --execute.",
    )
    parser.add_argument("version", help="the version to release, e.g. 0.24.2 (no 'v')")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--execute",
        action="store_true",
        help="actually do it. Without this, every irreversible command is printed only.",
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="the default; accepted so you can say it out loud.",
    )
    parser.add_argument(
        "--require-check",
        action="append",
        metavar="NAME",
        help="a check that must be green before the tag, by its exact name "
        "(a matrix leg is `test (3.12)`, not `test`). Repeatable. "
        f"Default: {', '.join(DEFAULT_REQUIRED_CHECKS)}. Checks NOT named here are "
        "advisory and never block the release -- that is deliberate for the other "
        "breadth jobs.",
    )
    parser.add_argument(
        "--wait-ci",
        type=int,
        default=DEFAULT_WAIT_CI_MINUTES,
        metavar="MINUTES",
        help=f"wait up to this many minutes for a pending required check "
        f"(default: {DEFAULT_WAIT_CI_MINUTES}; 0 to fail immediately). The "
        "release never starts a run -- it only waits for the one the merge gate saw.",
    )
    parser.add_argument(
        "--skip-install-check",
        action="store_true",
        help="skip step c (the temp-venv install and tutorial run) entirely. Only "
        "when you have done the runbook's clean-venv check by hand.",
    )
    parser.add_argument(
        "--docker-check",
        action="store_true",
        help="also build the Docker image in step c. Off by default: nothing "
        "publishes the image, so the build gates a release on an artifact that "
        "is never shipped. Turn it back on when images are published.",
    )
    parser.add_argument(
        "--install-check",
        action="store_true",
        help="in a dry run, actually perform step c instead of printing it. Takes "
        "minutes (a real install from GitHub plus the tutorial); harmless.",
    )
    private = parser.add_mutually_exclusive_group()
    private.add_argument(
        "--private-remote",
        default=DEFAULT_PRIVATE_REMOTE,
        metavar="REMOTE",
        help="the remote holding private (security) fixes; the release stops while "
        f"its dev holds a change the commit lacks (default: {DEFAULT_PRIVATE_REMOTE}).",
    )
    private.add_argument(
        "--no-private-remote",
        dest="private_remote",
        action="store_const",
        const=None,
        help="this project keeps no private fixes repository: skip that check.",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=REPO,
        help=argparse.SUPPRESS,  # tests only
    )
    args = parser.parse_args(argv)
    # `action="append"` starts at None rather than the default, and giving it a
    # list default would append to it instead of replacing it.
    if not args.require_check:
        args.require_check = list(DEFAULT_REQUIRED_CHECKS)
    return args


def run_release(args: argparse.Namespace) -> tuple[int, Runner]:
    """Walk the steps. Returns the exit code and the Runner, whose `planned`
    list is every write the run printed or performed -- what the safety tests
    inspect."""
    runner = Runner(execute=args.execute)

    try:
        version = normalize_version(args.version)
    except ReleaseError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1, runner

    ctx = Context(
        repo=args.repo,
        version=version,
        runner=runner,
        wait_ci_minutes=args.wait_ci,
        required_checks=tuple(args.require_check),
        skip_install_check=args.skip_install_check,
        rehearse_install_check=args.install_check,
        docker_check=args.docker_check,
        private_remote=args.private_remote,
    )

    mode = "EXECUTE" if args.execute else "DRY RUN"
    print(f"pyrite release {version} [{mode}]")
    if not args.execute:
        print(
            "  Dry run: every irreversible command is printed, not run. "
            "Re-run with --execute to cut the release."
        )
    print()

    for step in STEPS:
        if ctx.problems and not step.is_check:
            # Dry run only: every check has now been asked. The steps that
            # write are not rehearsed past a check that would have stopped
            # them, so no write is ever planned behind a failure.
            break
        marker = " (IRREVERSIBLE)" if step.irreversible else ""
        print(f"  {step.name}{marker}")
        ctx.step_key = step.key
        try:
            step.run(ctx)
        except ReleaseError as exc:
            if step.is_check and not args.execute and ctx.sha:
                # A check that failed as a whole, in a rehearsal: record it and
                # ask the next one. (No `ctx.sha` means not even HEAD could be
                # read -- nothing further can be asked, so that still stops.)
                ctx.record(exc)
                print()
                continue
            # Piped, stdout block-buffers and stderr does not: without this the
            # failure prints above the header and the step it failed in, which
            # is how it reads in a log or a CI transcript.
            sys.stdout.flush()
            print(f"\nFAIL at {step.key}: {exc}", file=sys.stderr)
            if runner.performed:
                # `main` may already have moved. Saying "nothing further was
                # attempted" would be true and useless: what the maintainer
                # needs is which irreversible commands already succeeded, so
                # they know what state the repo is in before they retry.
                print(
                    "\nThese commands ALREADY RAN and their effects stand:",
                    file=sys.stderr,
                )
                for cmd in runner.performed:
                    print(f"    {shlex.join(cmd)}", file=sys.stderr)
                print(
                    "Nothing after them was attempted. Reconcile that state before re-running.",
                    file=sys.stderr,
                )
            else:
                print("Nothing further was attempted.", file=sys.stderr)
            sys.stderr.flush()
            return 1, runner
        print()

    if ctx.problems:
        sys.stdout.flush()
        for key, message in ctx.problems:
            print(f"\nFAIL at {key}: {message}", file=sys.stderr)
        count = len(ctx.problems)
        print(
            f"\nDry run: v{version} is NOT ready. --execute would stop at the first of "
            f"the {count} check(s) above; each has to be fixed. Nothing was changed. "
            "Nothing further was attempted.",
            file=sys.stderr,
        )
        sys.stderr.flush()
        return 1, runner

    if args.execute:
        print(f"Released v{version}. Deploy with pyrite_deployments/deploy.sh.")
    elif ctx.cautions:
        print(
            f"Dry run complete: v{version} looks releasable, with "
            f"{len(ctx.cautions)} caution(s) marked !! above. Re-run with --execute."
        )
    else:
        print(f"Dry run complete: v{version} looks releasable. Re-run with --execute.")
    return 0, runner


def main(argv: list[str] | None = None) -> int:
    args = parse_args(list(argv) if argv is not None else sys.argv[1:])
    code, _runner = run_release(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
