# Contributing to Pyrite

Thank you for considering contributing to Pyrite! This guide will help you get started.

Before a change, read [Pyrite's design principles](kb/design.md).
New to the code? The [architecture tour](docs/architecture-tour.md) follows one note from creation to its first search result.

If you find Pyrite valuable, please also [star the repository](https://github.com/pyrite-wiki/pyrite).
It costs nothing, and it is one of the signals people use to decide whether a
project is worth their time.

## Development Setup

### Prerequisites

- Python 3.11.5+ (3.13 recommended)
- Git
- Node.js 22.17 or later, only to build or test the web UI in `web/` (SvelteKit 3; `web/package.json` `engines`)
- [uv](https://docs.astral.sh/uv/) (recommended) or pip

### Initial Setup

The quickest path is `scripts/setup-checkout.sh` after cloning: it makes the
venv, installs the extensions and writes the repo-local `.pyrite/config.yaml`
that makes `pyrite -k pyrite` mean this checkout's `kb/` (the KB lookups in
`AGENTS.md` need it). It installs no git hooks: after it, run
`.venv/bin/pre-commit install`. The manual steps, if you prefer them:

```bash
# Clone the repository
git clone https://github.com/pyrite-wiki/pyrite.git
cd pyrite

# Create virtual environment and install dependencies
uv venv
source .venv/bin/activate  # or `.venv\Scripts\activate` on Windows
# `.[all]` is the whole optional surface (CLI, server, MCP, AI) plus the test
# tooling. `.[dev]` alone is tooling only and cannot even collect the suite.
uv pip install -c "$(scripts/lock-constraints.sh)" -e ".[all]"

# Install all extensions (required for full test suite)
for ext in extensions/*/; do uv pip install -c "$(scripts/lock-constraints.sh)" -e "$ext"; done

# Install the git hooks (commit, commit-msg and pre-push in one go)
pre-commit install

# Register this checkout's kb/ as the `pyrite` KB (idempotent; also writes the
# repo-local .pyrite/config.yaml). Without it, `pyrite sw backlog -k pyrite`
# returns KB_NOT_FOUND.
scripts/setup-checkout.sh
pyrite kb list   # the `pyrite` KB path must be this checkout's kb/

# Verify imports resolve to this checkout, including every extension. Pytest
# repeats this check at startup, so a manually created or tool-created worktree
# fails before tests run if its editable installs point at another checkout.
.venv/bin/python scripts/check_checkout_imports.py

# Verify installation
scripts/heavy_lock.py -- .venv/bin/pytest tests/ extensions/*/tests/ -n 2 -q
```

Pytest prints the current collected and passed test counts in its summary;
they change as the project and extensions grow.

Each checkout must use its own environment. Run `scripts/setup-checkout.sh`
for a manually created or tool-created worktree before testing. The pytest
guard reports the package and both checkout paths when it refuses a run. An
environment that intentionally uses non-editable installs may set
`PYRITE_SKIP_CHECKOUT_IMPORTS=1` for that run.

#### The dependency lock

`uv.lock` pins every dependency, transitive ones included, to one version for
all of Python 3.11, 3.12 and 3.13 (#1357). CI and `scripts/setup-checkout.sh`
install with `-c "$(scripts/lock-constraints.sh)"`, which exports the lock as
pip constraints on the spot, so two runs a day apart test the same code. Nothing
derived is committed (it would go stale when Dependabot bumps `uv.lock`). The
install verb is still `uv pip install -e`; `uv sync` is not used, so the
extensions (separate packages with no dependencies of their own) and `--system`
installs work as before. CI's Linux jobs (every workflow that installs `.[all]` except the deliberately unlocked canary) also set `UV_TORCH_BACKEND=cpu`
(#2420): torch comes from the PyTorch CPU index at the version the lock pins,
without the CUDA packages, since no runner has a GPU; `pyproject.toml`, the
lock and your own installs are unchanged. Without `uv` on your PATH, `setup-checkout.sh` puts a
private `uv` in the venv with pip and carries on. `pyproject.toml` keeps its
ranges, they are the contract with people who `pip install pyrite`, and the
published wheel does not read the lock.

After you add or change a dependency, or bump the project version, in
`pyproject.toml`, refresh the lock and commit it with the change:

```bash
scripts/lock-deps.sh            # uv lock: re-resolves only what pyproject.toml forces
scripts/lock-deps.sh --upgrade  # moves every pin to the newest allowed version
scripts/lock-deps.sh --check    # what CI's `lock` job runs: fails if the lock is stale
```

`tests/test_dependency_lock.py` fails offline when a declared dependency is
missing from the lock or pinned outside its range; the `lock` CI job runs
`uv lock --check`, and so does `scripts/release.py` on the release commit (a version
bump leaves the lock stale until you run `scripts/lock-deps.sh`). Dependabot's `uv`
entry bumps the lock only (`versioning-strategy: lockfile-only`). The lock does not hide upstream breakage from us: the
weekly `unlocked.yml` workflow installs `.[all]` *without* it and runs the
suite, so a release inside our ranges that breaks Pyrite shows up there.
Dependabot's `uv` ecosystem (`.github/dependabot.yml`) opens one grouped weekly PR
that updates `uv.lock`; the `lock` job and the install jobs run on it like any PR.

See [Setting Up the Development Environment](kb/runbooks/setting-up-dev-environment.md) for troubleshooting.
Line endings are normalised to LF across platforms via repository `.gitattributes`.

`scripts/setup-checkout.sh` does the venv, the extensions and a repo-local
`.pyrite/config.yaml` (so `pyrite -k pyrite` means this checkout's `kb/`) in
one step; `scripts/new-worktree.sh <branch>` creates a worktree and runs it.

### Developing in Claude Code on the web

A cloud session at [claude.ai/code](https://claude.ai/code) comes in two
halves: a **setup script** you paste into the environment once (the slow part,
cached as a snapshot), and a **SessionStart hook** in the checked-in
`.claude/settings.json` (the cheap part, every session).

**Create the environment** (environment settings at claude.ai/code): keep the
default "Trusted" network level, and paste this one line as the setup script:

```bash
curl -fsSL https://raw.githubusercontent.com/pyrite-wiki/pyrite/dev/scripts/cloud-env-setup.sh | bash
```

It builds `.venv` (pyrite and every in-repo extension), the pre-commit hook
environments and pulls the Postgres image, in parallel (9 s on a laptop with a
fast network), far inside Anthropic's five-minute cache limit. Skip it and sessions still work, only
slower: the hook then does the install itself.

**What the hook does** (`scripts/cloud-session-start.sh`; nothing outside a
cloud session): reinstalls only if a `pyproject.toml` changed since the
snapshot, writes `.pyrite/config.yaml` so `pyrite -k pyrite` means this
checkout's `kb/`, syncs the index, installs the git hooks, puts `.venv/bin` on
`PATH`, and starts Postgres.

- **Postgres tests run here.** The hook starts a `pgvector/pgvector:pg16`
  container (the image, user, password and database CI uses, so a cloud pass
  predicts a CI pass) and exports `PYRITE_TEST_PG_URL` once it accepts
  connections. If Docker or the container fails, the session starts anyway
  with one warning and those tests skip. Set `PYRITE_SETUP_POSTGRES=0` in the
  environment's variables to opt out. Details: `scripts/cloud-postgres.sh`.
- **Embeddings are off by default**: `sentence-transformers` pulls torch; the
  tests that need it skip. For them, set `PYRITE_SETUP_EXTRAS=all,postgres`
  and add `huggingface.co` to the environment's allowed domains.
- **The VM has 4 vCPUs and 16 GB RAM:** run one test suite at a time, with
  `-n 2` (the pre-push hook already does).
- **Frontend:** run `npm ci` in `web/` when your change touches it.
- **Branches:** the session's own branch is fine for a PR to `dev`; name it
  `fix/*` or `feature/*` if you create one yourself. One session is one
  checkout, so there is no worktree to make.

## Moving work to a worktree

Every worktree of a clone shares the same stash stack. A clean checkout's
`git stash push` creates no entry: a subsequent bare `git stash pop` would
apply and remove somebody else's stash (#1063). Use a unique handoff marker
and the matching commit object, never the current top of the stack:

```bash
# Replace both placeholders; the token must be unique to THIS handoff.
git stash push --include-untracked -m "handoff-<branch>-<unique-token>"
git stash list --format='%H %gs'
# Record the hash of the entry containing that exact marker.
# If there is no matching entry (nothing was stashed), do not apply anything.
scripts/new-worktree.sh <branch>
git -C <new-worktree-path> stash apply --index <recorded-stash-hash>
```

`apply --index` restores staged changes too and keeps the stash for recovery.
An interleaved push in another worktree cannot change which commit the
recorded hash names. On a conflict, resolve it in the destination and keep the
stash until the files and staging are verified. For later cleanup, inspect
`git stash list` again and drop only the entry with that marker; its numeric
`stash@{N}` position may have moved. Do not pop or clear the shared stack.
`--include-untracked` includes untracked files, but not ignored files; copy
any needed ignored file explicitly after checking its contents.

## Code Standards

### Style

We use [ruff](https://docs.astral.sh/ruff/) for linting and formatting:

```bash
# Check for issues
ruff check pyrite/

# Auto-fix issues
ruff check --fix pyrite/

# Format code
ruff format pyrite/
```

Run `ruff check --fix` and `ruff format` on the files you touched before every
push, a fix round included. CI's `lint` job runs before any test, so one
trailing space on a blank line means no test runs on that head.

Our config ignores unused imports under `tests/`, so `ruff check` stays quiet about
the ones a split or a moved test leaves behind. After either, run
`ruff check --isolated --select F401,F821 <file>` on each file.

**When you move or share code:**
- A helper that another module now imports gets a public name (no leading
  underscore) in the module that owns it.
- Keep the comments that point at a test or give the reason for a security
  check when you move the check. They tell the next reader what pins it.

### Type Hints

- Use modern Python type hints (3.11+ syntax)
- `list[str]` not `List[str]`
- `str | None` not `Optional[str]`
- `dict[str, Any]` not `Dict[str, Any]`

### Imports

- Use absolute imports within the package
- Group imports: stdlib, third-party, local
- Let ruff sort imports automatically

## Architecture

### Layer Structure

Every package and top-level module under `pyrite/` has a layer, a purpose and
the rule that applies to it in the [code layer map](kb/maps/code-layers.md). In
one line: `cli`/`server` call `services`, which call `storage`. Only two import
rules are enforced; the map lists the upward imports that exist today as known
gaps.

For each SQLite migration, declare its version in one Postgres revision's
`sqlite_versions` or explain it in `NO_REVISION`.
`tests/test_alembic_upgrade_path.py` checks this correspondence. Follow the
[migration checklist](kb/components/schema-migrations.md#adding-a-migration).

### Entry Points

Follow the [checklists for adding a CLI command, MCP tool or REST endpoint](kb/maps/surfaces-and-output-contracts.md#adding-a-surface)
for registration, access rules and the tests that cover each public interface.

Imports flow `cli`/`server` → `services` → `storage`; storage never imports
services. The allowed surface-to-storage exceptions are a ratchet whose count
can only fall, in [test_layer_boundaries.py](tests/test_layer_boundaries.py).
The inner-layer rule is enforced by
[test_storage_never_imports_services.py](tests/test_storage_never_imports_services.py);
the migrated CLI surfaces are covered by
[test_cli_surfaces_through_services.py](tests/test_cli_surfaces_through_services.py).
For public error text, follow the [API standard](kb/standards/api-design.md#error-handling),
enforced by [test_public_message_logged_once.py](tests/test_public_message_logged_once.py).
Text from a caught exception reaches a caller only through `outside_text` or
`public_text` (`pyrite/exceptions.py`), or as a typed `PyriteError`. A helper
that builds a message from `str(exc)` itself is refused by the pins guard
[test_response_text_is_pyrites.py](tests/test_response_text_is_pyrites.py)
(ADR-0052). Run `scripts/test-affected --run --pins` before pushing a storage change.
A new `PyriteError` subclass changes the error-bodies golden. If its constructor
needs more than a message, also add a builder for it to `_BUILDERS` in
[error_bodies.py](tests/characterization/error_bodies.py).

| Command | Module | Purpose |
|---------|--------|---------|
| `pyrite` | `pyrite.cli:main` | Full CLI (Typer) — primary interface for humans and agents |
| `pyrite-read` | `pyrite.read_cli:main` | Read-only CLI (safe for untrusted agents) |
| `pyrite-admin` | `pyrite.admin_cli:main` | Admin CLI (DB management, config) |
| `pyrite-server` | `pyrite.server.api:main` | REST API + web UI server |

### Key Principles

1. **Service Layer**: Business logic lives in `services/`, not in CLI/API/MCP handlers
2. **Repository Pattern**: File operations go through `KBRepository`
3. **Two-Tier Durability**: Markdown files (git) = source of truth, SQLite/Postgres = derived index
4. **Plugin Protocol**: Extensions use structural typing (Protocol) — no base class inheritance required
5. **SearchBackend Abstraction**: All search operations go through `SearchBackend` protocol (SQLite or Postgres)

## Running the tests

Pyrite is written largely by AI agents and runs on its users' machines, so
most tests are **medium**: agents build units that pass alone and do not work
together, and a user's machine is production, with no rollback. New
behaviour, every fix and every guard is tested through the real wiring, so a
guard's test fails when the guard is mis-wired, not only when its logic is
wrong.

| Size | What | For | Runs |
|---|---|---|---|
| Small | one process, no I/O | pure logic with a large input space (parsers, schema validation, query sanitizing, selection rules), where medium is too slow to cover it | editing, pre-push, PR CI |
| **Medium** (default) | one machine, the real wiring: SQLite, temp dirs, `TestClient`, the CLI via Typer, MCP dispatch, git in temp repos, subprocesses | new behaviour, fixes, guards | editing, pre-push, PR CI |
| Large | several processes or a browser | the release gate, standing in for the production monitoring a hosted service would have: live server + MCP smoke, the tutorial, Playwright, install from the tag, upgrade on a real KB | matching PRs (advisory `smoke`), `dev` after merge, manual, release |

`scripts/test-affected` selects by what your change reaches, not by size.
Tests carry no size marker yet. File-operation, path, and case-sensitivity
tests carry `@pytest.mark.filesystem` and run on `macos-latest` in the
nightly `macos-nightly.yml` workflow (daily, and on manual dispatch; not part of
`ci.yml` or its `gate`; `#2073`). macOS is a supported user
platform: a test that fails only on macOS, in a local run on a branch or in
that workflow after a merge, is a finding on the PR that introduced the code under
test, never platform noise to push around.

**Nightly** (`.github/workflows/nightly.yml`, #2732): once a night, and on
`workflow_dispatch`, it dispatches `ci.yml` on `dev` (every job it has: the wide
tier on all three Pythons, experimental, postgres, Playwright e2e, coverage) and
waits for it. It first waits until no `ci.yml` run for `dev`'s head SHA is in
flight, because the dispatch would cancel it (same concurrency group), and it
never cancels a run itself. One narrow race remains: a merge between that check
and `gh workflow run` puts the dispatch on the new head, which can cancel its
push run and fails the nightly's own job. It reads a verdict only from its own run, found by SHA and
`github-actions[bot]`, once that run has completed. It also runs the
`@pytest.mark.slow` tests, which no other job runs (`addopts` says `not slow`).
macOS is not part of this dispatch: it has its own workflow, `macos-nightly.yml`
(#2934), on its own schedule. The report reads that workflow's latest run from
the last 30 hours and lists it if red, in the same issue. The nightly then opens,
updates or closes one `ci`-labelled issue titled "Nightly full run failed
`<date>`" (matched by that exact title): open means last night was red. Any
failed test job counts, non-blocking ones such as e2e included, whatever
`ci.yml` concluded overall; `mypy (advisory)` is listed but never red. The
issue lists every `ci.yml` job that did not succeed and links the runs; the next
green night closes it. It costs about 190 Linux runner-minutes a night.
Look for that issue first when `dev` seems broken and no PR is to blame.

**User-KB compatibility fixtures (`tests/fixtures/user-kbs/`)**

`tests/fixtures/user-kbs/<release-or-shape>/` holds on-disk `kb.yaml` and entry
files written by earlier releases or by hand (`#2073`).
`tests/test_user_kb_upgrade_fixtures.py` discovers every subdirectory
containing a `kb.yaml` and exercises `index sync`, `index health`, `orient`,
schema export (`kb schema show` and MCP `kb_schema`), `search`, and `get`
through the real wiring. When fixing a bug caused by an existing user file
shape, add a fixture directory there rather than writing a one-off test.

**Everything**

Measured gate snapshots are recorded in [#1045](https://github.com/pyrite-wiki/pyrite/issues/1045)
and the CI `shard-report` job. #1045 records about 19,800 collected
ids at `3e350972`; its earlier 16,583-id gate recorded 1,240 seconds of
4-vCPU shard time. Use the shard report to refresh counts and timings as the
suite changes.

```bash
scripts/heavy_lock.py -- .venv/bin/pytest tests/ extensions/ -n 2   # backend
cd web && npm ci && npm run check && npm run test:unit && npm run build   # frontend
HF_HUB_OFFLINE=1 .venv/bin/pytest tests/e2e -m e2e -n 2 --dist loadfile   # large: real server and MCP processes
PATH="$PWD/.venv/bin:$PATH" bash scripts/run_tutorial.sh                  # large: docs/getting-started.md as a test
PATH="$PWD/.venv/bin:$PATH" bash scripts/run_tutorial.sh docs/tutorials/pyrite-in-20-minutes.md   # large: the 20-minute tutorial as a test (clones the demo KBs)
cd web && npx playwright install chromium && cd .. && scripts/e2e.sh      # large: browser; manual-only in CI while non-deterministic
```

**Editing a page that runs as a test** (`docs/getting-started.md`, the 20-minute
tutorial): the runner extracts the page's fenced bash blocks and runs them **in
one shell session, top to bottom**, so a page's state carries forward: a `cd`
in one block is still in effect in the next, a KB registered near the top is
still registered at the bottom, a file created three sections up still exists.
Write one command per line (no `a && b` lists). HTML comments a reader never
sees tell the runner what to check, such as `<!-- runner: expect-text WORD -->`
after a block or `<!-- runner: expect-exit N -->` before one; the header
docstring of [`scripts/run_tutorial.py`](scripts/run_tutorial.py) lists every
marker and what it checks. To run one page locally, pass its path:
`PATH="$PWD/.venv/bin:$PATH" bash scripts/run_tutorial.sh docs/tutorials/pyrite-in-20-minutes.md`.
When you add a section in the middle of a page, account for the state the page
has built up by that point (which directory the shell is in, which KBs and
names already exist); otherwise say that the section starts fresh and have it
do the `cd` or use a new name itself.

Nine things to know about an executable page:

1. The runner does not compare a page's shown output with what the command
   prints. It checks only what the markers name (the words in `expect-text`,
   the entries in `expect-ids`, the exit code), so a JSON key or a line the
   command never prints still passes. Run each command before showing its
   output, paste its real output, and list in `expect-text` the words a reader
   relies on.
2. CI runs the executable pages in the `smoke` job of `.github/workflows/ci.yml`,
   which runs on the push to `dev`, on manual dispatch, and (advisory, out of
   `gate`) on matching PRs whose changed files match `changes.outputs.smoke` in
   `.github/workflows/ci.yml` (#2214). Unrelated PRs skip `smoke`. Run the page
   locally before you push.
3. The whole page shares one temp `HOME` and one Pyrite configuration, so a
   "second machine" or "teammate" step that clones a repository and registers
   a KB under a name already registered is skipped by `kb discover --add`
   without an error, and later searches answer from the first KB. Give such a
   step its own KB name, or its own `PYRITE_DATA_DIR` (the runner sets it, and
   it wins over `PYRITE_CONFIG_DIR`), and an `expect-text` that proves which
   KB answered.
4. A `seed` fixture that stands for a real project (an ADR, component or
   backlog item for a pinned upstream repository) states only what that
   project's README, changelog or code state, and cites only history they
   contain.
5. Sample output on a page is copied from a real run, and any directive that
   checks output asserts text only the real output carries.
6. Example or fixture records (ADRs, decisions) cite only rationale that is
   actually recorded; anything else goes under "Open questions".
7. An output block with no `expect-text` is still checked by the reviewer: derive its
   counts and lines from the page's state at that step (the fixtures and the
   steps above it), never write them by hand.
8. A PR that changes how the runner matches (`scripts/run_tutorial.py`) runs every
   executable page and fixes the mismatches a stricter matcher reveals; `smoke` is
   advisory on PRs, so a green `gate` does not show them.
9. A command that spends money (an agent loop) passes an explicit budget. A cron
   example sets `PATH` and uses a lock that exists on macOS (the `flock` command does
   not ship there).

Use `-n 2`, not `-n auto`, on a laptop: `-n auto` starts a worker per core,
each with its own databases and temp trees, and several worktrees doing that
at once ran a 16 GB machine out of memory (#168) and filled its disk (#356).
Two is the local default (#2106): `scripts/test-affected --run` and the
pre-push hook use it, and `PYRITE_PUSH_WORKERS` (or `-n N`) raises it on a
machine with memory to spare. CI keeps `-n auto` on its dedicated runners.
pytest keeps the temporary directories of failed tests only
(`tmp_path_retention_policy = "failed"`), so passing runs leave no trees on disk.

**One heavy run at a time per machine.** `scripts/test-affected --run` (and
so the pre-push hook), `scripts/verify-red.sh` and `scripts/e2e.sh` (and so
`npm run test:e2e`) take one lock per user per machine,
`~/.cache/pyrite/heavy.lock` (`scripts/heavy_lock.py`), shared by every
worktree. A second run waits its turn, in the order it arrived, and prints
`heavy-lock: waiting for the heavy-run lock ..., held by pid P (command) in
<directory> since <time>` on entry and every minute; it starts when the
holder ends. Anything else heavy goes through the same lock with
`scripts/heavy_lock.py -- <command>`, as in the commands above.

- The lock covers the run's command, not just the wrapper: stopping the
  wrapper (Ctrl-C, `kill`, a closed terminal) passes the signal on and the
  lock is let go only when the command has ended. If the wrapper is
  SIGKILLed, the kernel frees the lock at once -- there is never a stale
  lock to delete -- and the next run waits, saying so, until the command
  that wrapper started has ended.
- A lock it cannot use (an unwritable `~/.cache`, a filesystem without
  `flock`) stops the run with a one-line error naming
  `PYRITE_SUITE_LOCK_SKIP`; where `fcntl` does not exist (Windows) runs go
  ahead without the lock and say so.
- `PYRITE_SUITE_LOCK_SKIP=1` runs without it (a run you know is small, a
  machine that can afford two). A single test file through plain `pytest`
  takes no lock.
- `PYRITE_SUITE_LOCK_TIMEOUT` (seconds, default 3600) bounds the wait; when
  it runs out the command is not run and the exit status is 75.
  `PYRITE_SUITE_LOCK` moves the lock file (tests use a temporary one).
- CI takes no lock (`CI` or `GITHUB_ACTIONS` set).

**A subset**

```bash
.venv/bin/pytest tests/test_storage.py -n 2                         # one file
.venv/bin/pytest tests/test_storage.py -k search                    # matching tests
.venv/bin/pytest "tests/test_rest_api.py::TestKBEndpoints::test_list_kbs"   # one test
.venv/bin/pytest extensions/software-kb -n 2                        # one extension
.venv/bin/pytest tests/ extensions/ -m core -n 2                    # the core smoke set
.venv/bin/pytest -m "not slow and not e2e and not experimental and pins" -n 2  # the pins layer (guards, ratchets, goldens, source-reading contracts)
scripts/test-affected --run           # the tests your change reaches, likeliest failure first, -n 2 (-n N or -n auto)
scripts/test-affected --run --pins    # ... plus core and pins: what the pre-push hook runs
scripts/test-affected --run --wide    # ... plus every wide-tier file the change can affect
scripts/test-affected --run --affected  # every import-affected test file, core and pins
scripts/test-affected --list          # what a run would hold; --explain says why
```

**One command for the right subset** (#2695). `--run` reads which functions you
changed and runs the tests that CI recorded running them (the coverage map), plus
the test files you changed. It spends about 60 s of test time (`--seconds N`): one
test for every changed function first, then the tests that name what you changed,
then the quickest and narrowest, more so in files that have caught failures in CI.
**A green run is not proof**: a change that thousands of tests reach can break one
that did not fit, and only CI runs them all. It prints one line with what it ran
and what it left to CI, and a second line when you should widen:

| What changed | Why the map is not enough | Run |
|---|---|---|
| anything outside a function body: a constant, a class attribute, a decorator, a default value, a removed import, the order of definitions, a new name the code already used | it acts at import, which belongs to no test | `--pins --affected`, or push and let the draft PR's CI answer |
| a function no recorded test runs | nothing covers it, or only a slow, end-to-end or experimental test, which the map leaves out | write its test first, or run the one you know of |
| a new module or data file that no test imports or names | something finds it at run time (a migration, a template) | `--pins --affected` |
| `conftest.py`, `pyproject.toml`, `tests/**/fixtures/` | every test depends on it | the reduced set below runs by itself; `--full` for the rest |
| the map's own code | its answer cannot be trusted | `--pins --affected` |

CI records the map on each push to `dev` and keeps it as the `coverage-map`
artifact. The script fetches it with `gh` at most every 6 hours into the clone's
git directory, which all worktrees share. With no map (no `gh`, offline), or one
more than 100 commits from your base, it says so and runs core + pins + changed
tests instead; `--no-map` asks for that. How the map is recorded and what it cannot
know: the docstring of `scripts/coverage_map.py`. Which tests catch failures, and
which slow ones never have: `scripts/ci_failure_history.py fetch`, then `table` or
`slow`.

`test-affected` diffs your working tree, uncommitted and untracked files
included, against the merge base with `--base` (default `origin/dev`;
`--committed` ignores uncommitted work). Without a map, and under the pre-push
hook in addition to what the map chooses, it runs a bounded set (#2112, #2113): the `core` set, the `pins` layer (`tests/pins_surface.py`: guards,
ratchet tables, goldens, and source-reading structural contracts), and the test
files your branch changed (plus direct importers of a small changed test
helper), printing one line naming how many import-affected tests it left to CI
(`--affected` runs that import-affected set locally). A change to
`.github/workflows/` or `.pre-commit-config.yaml` selects the process-tooling
tests; a change to `conftest.py`, `pyproject.toml`, pytest configuration,
`tests/**/fixtures/` or a widely imported test helper runs the reduced set
(collection of every test module plus core, pins and selection; #2166). CI on
the pull request runs the rest and is the gate.

**CLI output is rendered the same everywhere.** `tests/conftest.py` pins the
rendering environment before any CLI module is imported: ambient `FORCE_COLOR`,
`PY_COLORS`, `NO_COLOR` and `TTY_COMPATIBLE` are removed, `COLUMNS` and
`TERMINAL_WIDTH` are 80, `TERM` is `xterm-256color`, and `_TYPER_FORCE_DISABLE_TERMINAL`
is set. The last matters most: Typer renders help as ANSI in any process where
`GITHUB_ACTIONS` is set (usage errors no longer are Typer's to render: the root
answers them as a JSON document, #303), which is why a test could pass on a
laptop and fail in CI (#884). A test that checks styling on purpose takes the
`terminal_colour` fixture (in-process Typer), `Console(force_terminal=True)`, or
`FORCE_COLOR=1` in a subprocess's env. `tests/test_cli_output_is_deterministic.py`
runs the CLI under the CI variables to catch a regression.

**Experimental tests** (#657). A red required check means the core broke.
Tests of the surfaces `kb/designs/alpha-supported-surface.md` calls
experimental (the extensions, tasks, REST and the web UI, `/ws`, the
AI endpoints, MCP prompts and resources and the non-core tools, Postgres, the
overlay backend and worktrees, the `repo`/`auth`/`extension`/`export`/
`collections` CLI groups) carry the `experimental` marker. Nobody writes it
by hand: `tests/experimental_surface.py` maps paths and node ids to surfaces,
and the root `conftest.py` applies it. Security properties (authorization,
read scoping, containment of paths, credential handling, the characterization
oracle, escaping) are never experimental, whatever surface they go through;
the same file lists them, and a test checks the mapping against a real
collection. The gate decides, not a test's name: an experimental test whose
body touches that vocabulary (paths leaving a root, private or readable sets,
read-only, redaction, credentials, escaping, tiers) fails
`tests/test_experimental_surface.py` until it is listed as security
(`NEVER_EXPERIMENTAL`) or reviewed with a reason (`REVIEWED_EXPERIMENTAL`).

```bash
scripts/test-affected --run --full             # the core, as CI's gating job runs it (-m "not slow and not e2e and not experimental")
scripts/heavy_lock.py -- .venv/bin/pytest tests/ extensions/ -n 2 -m "experimental and not slow and not e2e"   # the experimental set
scripts/test-affected --run --experimental      # the pre-push selection, experimental tests included
```

In CI, a pull request that changes none of the tooling paths skips the
`tooling`-marked tests of the repository's own process tooling (#2066); the
merge queue, the push to `dev` and every local run keep them. See
[docs/testing.md](docs/testing.md), "Process-tooling tests on a pull request".

A plain `pytest` runs both. `scripts/test-affected --run`, and so the
pre-push hook, runs the core only (`PYRITE_PUSH_EXPERIMENTAL=1` or
`--experimental` includes the rest). In CI the `test` job, which `gate`
needs, runs the core; the `experimental` job runs the rest on every PR and on
`dev`, does not block a merge, and is red only for news: a failure in neither
`tests/experimental_known_failures.txt` nor an open `experimental-broken`
issue, a PR that adds to that list (it can only shrink), or a run that did
not complete. On `dev` each of those opens or updates an `experimental-broken`
issue. A file that fails to import stops the core run only if it holds a core
or security case; one whose tests are all experimental is a warning there and
a failure in the experimental job. `test-affected --run` says how many
experimental tests it left out. A new test of an experimental surface needs
no marker if its path is mapped; a new file for one needs a line in
`tests/experimental_surface.py`.

**Call-site tables.** Some guards classify every call site rather than shrink a
list. A new `KBFiles` write or entry-file load needs its row in `CALL_SITES` in
`tests/test_unloadable_file_is_never_written.py`, of kind `WRITER`, `READER`,
`SAFE` or `NOT_ENTRY` (with what it writes); the kinds are the constants in
that file. Run that test before every push: it is not a pin, so the
bounded pre-push set selects it only when you change it, and twice (#2619,
#2628) a missing row was caught only by the merge queue's full suite.

**Ratchets.** A pull request is held to an upper bound (ADR-0054, proposed):
every site must be covered by its list, and the list may not gain a row or a
higher count than at the merge base. A pull request that removes sites need not
edit the list. Where a guard has been converted, its slack check (a row whose
site is gone, a count above the tree) is marked `@pytest.mark.ratchet_slack`
and skipped. The weekly `.github/workflows/ratchet-tighten.yml` runs those
tests with `PYRITE_RATCHET_TIGHTEN=<file>`, applies what they report with
`scripts/tighten_ratchets.py <file>` (it deletes rows and lowers counts, nothing
else), and opens one pull request. Converted so far:
`tests/production_wiring_baseline.txt`, shapes 1-3 of
`tests/failure_shapes_baseline.txt`, and `BASELINE` in
`tests/test_kb_names_resolve_once.py`. The other guards are still exact: delete
the rows you emptied there. You may always delete your own rows: removing a
row needs no other edit, so two pull requests that remove different rows merge. A row is added only by a commit whose final paragraph
carries `Ratchet-raise: <list> <reason>`; the CI step
`scripts/check_ratchets_only_shrink.py --range` refuses the pull request
otherwise. The lists it guards are the `REGISTRY` in that script: every
shrink-only allowlist, baseline and not-yet-migrated list in `tests/`, and the
text baselines (`tests/failure_shapes_baseline.txt` and
`tests/production_wiring_baseline.txt`, where a line's count may fall but not
rise, and a new line is a new row; and `conformance/known-gaps/pyrite.txt`,
whose lines carry no count, so a new line is a new row). Name a list in the trailer by its name
(`NOT_YET`), or as `<path>:<name>` when several files share it (`ALLOWLIST`,
`BASELINE`); the failure message prints the exact line to use. A dict's rows are
its keys, so keys must be literals, and values may be named reasons. A dict
value that carries a count (an int, or a `(count, reason)` pair, as in the layer
allowlist, `ALLOWED`, `BASELINE`) is read as a count that may fall but not rise,
like a text baseline's: raising it fails the check and names the row, and needs
the trailer. The `*_SIZE` pins compare only the number of rows, so they do not
guard a count.
`tests/test_ratchet_lists_are_registered.py` fails when a test file defines a
shrink-only list (named `ALLOWLIST`, `BASELINE`, `*NOT_YET*`, `*NOT_CONVERTED*`,
`KNOWN_LEAKS`, `KNOWN_LIMITS`, `*_EXEMPT`, or with a `<NAME>_SIZE` beside it)
that `REGISTRY` does not name: register it, or, if it is a table that
legitimately grows with the code, add it to that test's short `EXEMPT` table
with the reason. That rule is a tripwire, not a proof: it misses a list with a
different name and no `_SIZE`, and one built by code rather than written as a
literal (register such a list by hand, as `UNREAD`, whose name the rule misses, is). Read a new
ratchet-style list as a reviewer would, and register it when in doubt.
The characterization `PINNED_*_COUNT` values are not
registered; they stay hand-edited (maintainer decision, 2026-11-21).

**A merge conflict in a baseline or allowlist** (a `*_baseline.txt` file, or a
ratchet list in a test):
1. Take dev's copy: `git fetch origin && git checkout origin/dev -- <file>`.
2. Delete or lower only your own rows in it again, then `git add <file>`.
3. Never keep your branch's copy: it brings back rows other pull requests removed.

**CLI startup budget.** [tests/test_cli_startup_budget.py](tests/test_cli_startup_budget.py)
is the CLI startup contract (#2566, #2567). It pins a shrink-only imported-module
ceiling (`BASELINE`) and forbidden-module rules (`ALLOWLIST` for existing debt)
per command class in fresh subprocesses under `python -X importtime`, never wall
clock (#1649). Measure wall time (median of N), module counts and top importers
with [scripts/startup_profile.py](scripts/startup_profile.py). When a change
removes eager imports, lower the affected `BASELINE` counts and delete emptied
`ALLOWLIST` rows in the same PR. When a dependency upgrade moves module counts
upward, inspect the top importers with `scripts/startup_profile.py` and raise
`BASELINE` with a commit trailer in the final paragraph:
`Ratchet-raise: tests/test_cli_startup_budget.py:BASELINE <reason>`.

**Each tree is tested once.** A `--run` that passes on a clean tree (nothing
uncommitted in tracked files, no untracked `.py` file, and no untracked or
gitignored file under `pyrite/`, `tests/`, `extensions/`, `kb/` or `scripts/`
beyond `__pycache__`-style build output), using the worktree's own `.venv`,
records a stamp: the
tree's SHA, the Python major.minor and the tests it ran, under the git common
directory, so every worktree of the repository shares it. A later `--run` --
the pre-push hook's included, which looks up the tree of the ref being pushed
-- whose tests the stamp covers prints `already passed on tree <sha> (...);
skipping` and exits 0. A dirty tree is never stamped and never skips;
failures are never stamped, and neither is a run with `PYTEST_ADDOPTS` or
`PYTEST_PLUGINS` set; `--force` or `PYRITE_PUSH_FORCE=1` ignores stamps.
Stamps older than 14 days are ignored and pruned. A stamp is keyed on the
tree and the Python version, not the environment: a pass where the Postgres
tests skipped (`PYRITE_TEST_PG_URL` unset) covers a later run where it is
set. When what changed is the environment, use `--force`.

**A verified commit is not tested again at the push.** A commit is
*verified* when the required check (`gate`) is green on that exact SHA on
GitHub. That rule lives in one place, `scripts/verified_commit.py`, and
`scripts/release.py` and the pre-push hook both use it. A release asks for
more: `scripts/release.py` also requires a green `smoke` on the SHA, which
runs only after the merge to `dev`. When the tip of the
ref you push is verified, the hook prints `<sha> is verified (gate=success,
gate=success on <owner>/<repo>); not re-running the local suite` and exits 0
(one `gate=` per workflow run that tested the commit: a `dev` tip has two,
the merge queue's and the push's). You will
meet this when you push a commit GitHub has already tested to another
branch; the release's push of `dev`'s tip to `main` is the usual case. An
ordinary push of new commits is unaffected and makes no request: GitHub
cannot have tested a commit it has not been sent.

The lookup fails closed. If `gh` is missing or not logged in, the network
is down, the request takes more than 8 seconds, the API errors, the check
is pending, red, renamed or absent, or the answer is not one the script
understands, the commit is *not verified* and the hook runs the tests as it
always has. Only the pushed tip is asked about: a verified commit says
nothing for commits on top of it. The check must be named exactly `gate`,
come from GitHub Actions, and conclude `success` (`skipped` does not count)
in every workflow run that tested the SHA.

What that is evidence of: CI accepted the commit. Every job `gate` needs
succeeded or was skipped by CI's change classifier: Python 3.13 in the
merge queue and 3.11 and 3.12 on the push to `dev` that follows, one interpreter (with `test` skipped on a docs-only change) on
a pull request. It does not say a particular selection of tests ran. So
`PYRITE_PUSH_FULL=1` still runs the full suite, `PYRITE_PUSH_EXPERIMENTAL=1`
still runs (`gate` does not need the experimental job), and `--force` or
`PYRITE_PUSH_FORCE=1` runs the tests whatever CI said. `git push` of several refs at once is examined
by pre-commit for its first ref only, as before.

**After a failure that looks load-caused** (a timeout, a flaky port), re-run
only what failed rather than the whole selection:

```bash
scripts/test-affected --run -- --lf    # anything after -- goes to pytest
```

A `--lf` pass is not stamped, since only part of the selection ran; when it
is green, the next full `--run` (or the push) runs the selection once more
and stamps it.

**When to test what**

| When | Run |
|---|---|
| While editing | the test file you are changing; `scripts/test-affected --run` |
| Before a commit | nothing extra: the commit hooks run ruff and the fast checks in seconds |
| Before a push | run `scripts/pr-preflight` (ruff on your changed files, the changelog fragment check, the golden checks when their inputs changed, the `@pytest.mark.pins` layer on backend/test/tooling branches, and a Python 3.11 compatibility scan; it prints the fix for each failure; pass `--no-run` to print the slow commands instead); the pre-push hook runs `scripts/test-affected --run` (the bounded set: core, pins, and changed test files, #2112; printing how many import-affected tests are left to CI) on `PYRITE_PUSH_WORKERS` (default 2) workers, unless your own `--run` already passed on the tree being pushed (see *Each tree is tested once* above) or the commit being pushed is already verified by CI (see *A verified commit is not tested again at the push*). Workflow/hook edits select the process-tooling tests; conftest, fixtures and pytest config run collection plus core, pins and selection. CI on the pull request (minus untouched `@pytest.mark.wide` files, #2114) and the merge queue (the full suite) are the gate, including for public-surface, storage and migration changes; pass `--affected` for import-affected tests or `PYRITE_PUSH_FULL=1` for the full suite locally |
| On the pull request | nothing: CI runs the `lint` job first (ruff check and ruff format --check on `pyrite/ tests/ extensions/`, ruff only, at the version `uv.lock` pins; `pins` and the `test` shards wait for it, so a lint failure is the first red thing and nothing else starts), then in parallel: the fast `pins` job (`@pytest.mark.pins` from `tests/pins_surface.py` plus circular-import, KB-schema, fix-commit, ratchet-shrink, and changelog checks, #2113) and the backend suite (`not pins`, minus untouched `@pytest.mark.wide` surface-walk files from `tests/wide_surface.py` on non-infra PRs — any wide file the PR touches directly or through a changed test helper still runs, #2114) on one interpreter (Python 3.12) (a failure is the first thing in its log; the 25 slowest tests go to the step summary and a junit artifact is kept 30 days; mypy is its own advisory job: it fails only when a file has more type errors than the change's base commit (a PR's merge-ref parent, a push's previous tip; `.mypy-baseline.json` is the fallback when there is none), and after you fix errors you lower the baseline with `mypy pyrite/ --ignore-missing-imports > mypy.out; python scripts/mypy_ratchet.py mypy.out --update`); the backend suite runs as 3 parallel shards per interpreter balanced by `.test_durations.gz`, and `shard-report` proves `pins` plus the shards ran every test once (on pull requests, `shard-report`'s step summary also reports the PR's added test cost: ids and seconds added, net seconds, and any added or grown test function over 200 ids)) (all three Pythons (3.11, 3.12, 3.13) when test infrastructure changes: the `infra` filter in `ci.yml`, which is the conftests, pytest and dependency config, `uv.lock`, the pre-commit config, `ci.yml`, `tests/tooling_surface.py` and any script a conftest imports (`scripts/check_checkout_imports.py`). Other scripts, and a change to `tests/pins_surface.py`, `tests/experimental_surface.py` or `tests/wide_surface.py`, which only map tests to tiers, run on one interpreter; the queue and the push to `dev` still cover all three, #2736), KB validation, the frontend job when `web/` changes, the advisory `verify-red` job (your new tests, without and with your change, graded against the merge commit's first parent; it is not in `gate` and never blocks a merge, and CI does not pass it `--enforce-fix`; its claim rule handles module-level tables on the test function itself, grades the whole function for an inline `parametrize` list, and selects nothing for class-level, fixture-params, generate-hook and imported tables; a `control` counts only when written on the test or one of its parameters, and one added another way (class or module `pytestmark`, a hook, a fixture, the test body) turns the job red; it runs on pull requests that change a test file (`changes.outputs.test_files`: `tests/**` or `extensions/*/tests/**`, #2072 a; reviewers need not wait for it), not in the merge queue, and CI's environment, which has no Postgres, is the one it reports in; gating waits for #1104's model; see `docs/testing.md`), the advisory `smoke` job on matching PRs that touch the paths `smoke` exercises (`changes.outputs.smoke` in `ci.yml`, #2214; unrelated PRs skip it, and it is not in `gate`), the advisory `postgres` job (`tests/backends/` against a Postgres service; on a PR only when `pyrite/storage/**` or `tests/backends/**` changes, `changes.outputs.postgres`, #2072 d; the queue and the dev push run it on every backend change), and diff coverage; the advisory jobs `smoke`, `experimental`, `postgres` and `mypy` start after `pins` is green on a pull request (#2735), so a run that is superseded or red before then never spends their runner-minutes, and their verdicts arrive about 5 minutes later; the queue, the push to `dev` and dispatch do not wait on `pins`' result; the merge queue runs the backend suite on Python 3.13 on the exact commit about to land (including every `@pytest.mark.wide` file, #400, #2114); the push to `dev` after a verified queue run covers Python 3.11 and 3.12 on that same commit (also including wide tests), plus the e2e smoke and the tutorial (a push without a verified queue run covers Python 3.11, 3.12 and 3.13); the frontend runs again only if the queue did not already pass that SHA. See [A verified commit is not tested again at the push](#running-the-tests) for the verification details |
| A frontend change | `cd web && npm run check && npm run test:unit && npm run build` |
| A release | first the rehearsal: `scripts/release.py <version>` (a dry run) runs every check and names each one that would stop `--execute` on this machine -- files that must move together with the version (`pyproject.toml`, the README install tag and `extensions/software-kb/README.md`'s, `pyrite-mcp/pyproject.toml`'s version and its `pyrite @ git+...@v<tag>` dependency, the tags in `pyrite-mcp/README.md`; bump all of them on `dev` before the dry run), untracked files, the changelog section's date, the branch, whether the commit is verified and `smoke` is green on it (wait for the push to `dev` to finish, or give `--wait-ci` enough minutes), whether the private fixes repository (the `security` remote; `--private-remote`, or `--no-private-remote` for a project that keeps none) holds a change `dev` lacks, and what the pre-push hook will do for the pushes. Then the large tests: `scripts/release.py` installs the release commit into a fresh venv and runs the tutorial against it; Playwright and the smoke layer per the release runbook |

**What CI guarantees:** no pull request merges until the full backend suite
has passed on top of current `dev` (through the merge queue, which runs every
`@pytest.mark.wide` file). A merge that bypasses the queue lands the wide tests
untested until the push to `dev`. Run the full suite locally to reproduce a
CI failure, not out of habit.

The suite does not load the embedding model unless a test is marked
`@pytest.mark.embeddings`; everything else runs with `auto_embed` off. A test
that passes alone but fails under `-n auto` is a bug in that test (shared
state, a fixed wall-clock timeout, an unclosed database), not a reason to run
serially — `tests/test_task_claim_concurrency.py` shows the pattern for
process-spawning tests.

**Two state machines walk the surfaces for you.** `tests/test_storage_invariants.py`
(entries: create, update, rename, delete, index runs, hand edits) and
`tests/test_task_claim_machine.py` (claim, start, finish, park, reset by
several holders) are Hypothesis `RuleBasedStateMachine`s: each rule performs
its operation through the service, the CLI, REST or MCP *where that surface has
a route* (the adapter is `tests/_machine_surfaces.py`), and the invariants (the
file decides, the index row matches the file, one holder at a time) are checked
after every step. The gaps: rename and the index runs (sync, build, reindex)
are service or CLI only; park and unpark have no REST route; reset has neither
a REST route nor an MCP tool. A new write path is a rule with its own
per-surface call tuple; a new surface is a new branch in the adapter.

PRs run a pinned seed and a few examples (15 storage, 10 claims). The claims
machine does **not gate PRs**: `tests/test_task_*.py` is mapped to the
experimental tasks surface (`tests/experimental_surface.py`), so it runs in the
`experimental` job, not the gating shards; the weekly run covers it either way.
The weekly `.github/workflows/state-machines-weekly.yml` runs about 5,000 on a
fresh seed and opens an issue with the shrunk sequence. Replay one with the
weekly run's example count, or the replay will not reach the sequence:
`PYRITE_INVARIANT_EXAMPLES=2500` (storage) or `PYRITE_CLAIM_MACHINE_EXAMPLES=2500`
(claims), then `PYRITE_MACHINE_SEED=<seed> PYRITE_INVARIANT_SHRINK=1 pytest <test> -p no:randomly --timeout=5000`
(the default 120 s timeout kills a deep run). A known violation is pinned as a
strict xfail tied to its issue.

**The runner itself is pinned.** `pytest`, `pytest-cov` and `pytest-xdist`
are exact `==` pins in the `dev` extra (#128) — not a floor like the rest of
the project's dependencies — so every worktree venv and every CI leg run the
identical version. An unbounded `pytest>=8.0.0` once resolved 9.1.1 on one
interpreter and 9.0.2 on another; a change that passed the PR gate under one
version broke `dev` under the other. `tests/test_dev_process_config.py`
asserts the pins stay exact, so loosening one is a visible diff, not a silent
drift on the next `uv pip install`. The same is now true of every other
dependency through `uv.lock` (see [The dependency lock](#the-dependency-lock));
the runner's exact pins remain because they are also what `pyproject.toml`
tells a contributor who installs without the lock. After changing a pin,
run `scripts/lock-deps.sh`, then refresh your worktree's venv and confirm it
took:

```bash
uv pip install --python .venv/bin/python -c "$(scripts/lock-constraints.sh)" -e ".[all,dev]"
.venv/bin/python -m pytest --version
```

### Writing Tests

Use [`build_world`](tests/_world.py) (or its fixture wrappers `make_client`, `rest_api_env`, `cli_world`, and `mcp_server`) for real-wiring tests: it writes `config.yaml` and reads it back through `load_config`, indexes KB files on disk, runs the FastAPI `TestClient` with `create_app`'s own `get_db` and lifespan (or `rest=False`), exposes `.cli(...)` and `.mcp(...)`, and closes every database and worker in `.close()`. New tests must use it rather than overriding `get_db` in `dependency_overrides` or patching `load_config`, which [`test_production_wiring_guard.py`](tests/test_production_wiring_guard.py) rejects on any new site. See [`test_malformed_files_are_findings.py`](tests/test_malformed_files_are_findings.py) for a short example.

- An empty `parametrize` list fails collection so a test cannot silently skip every case.
- Follow the [deadline rule](kb/standards/testing-standards.md#deadlines-and-waits);
  [test_test_rules.py](tests/test_test_rules.py) enforces it. The default
  per-test timeout is 120 s (`faulthandler_timeout = 60`) in `pyproject.toml`;
  mark any test that genuinely needs longer with `@pytest.mark.timeout(N)` and
  a reason on the same line.
- Drive real services behind entry points; the
  [mocking standard](kb/standards/testing-standards.md) and
  [test_tests_drive_the_surface_not_the_mock.py](tests/test_tests_drive_the_surface_not_the_mock.py)
  define the permitted edges.
- Use the [pinned CLI rendering environment](kb/standards/testing-standards.md#cli-rendering),
  covered by [test_cli_color_environment.py](tests/test_cli_color_environment.py).

- Tests live in `tests/`; extension tests in `extensions/<name>/tests/`
- Keep the tests you did not come to change. A pull request that deletes or
  rewrites an existing test outside its own fix will be sent back, even when the
  suite still passes. If an existing test fails after your change, either your
  change broke the behaviour it pins (fix the change), or the issue asks for that
  behaviour to change (update that one test and say why in the PR body). Removing
  a test because it is in the way is never the fix.
- Name test files `test_*.py`
- A `fix:` commit must include a test that fails without the fix (the local
  commit-msg hook checks that a `fix:` commit touches `tests/`). In CI, the pull
  request as a whole is judged: a branch with a `test:` commit followed by a
  `fix:` commit passes because pull requests are squashed when merged to `dev`.
- Use pytest fixtures for common setup (`tmp_kb`, isolated plugin registry);
  close any `PyriteDB` you open
- Do not add `@pytest.mark.core` to a new test. Core is a closed, named smoke
  set (`TestThisRepository.CORE` in `tests/test_test_affected.py`). The PR gate
  does not check it, but the merge queue's full suite does, so a green PR that adds
  the marker is removed from the queue.
- Use `in` not `len` for registry assertions (see [testing standards](kb/standards/testing-standards.md))
- Assert the exact shape a read returns. A test that accepts either of two shapes
  (`a or b`) passes when the code drifts to the other one.
- A pinned test that fails after your change: first ask whether the change widened
  behaviour. Special-casing the test so it passes is rewriting it.
- A `test:` change whose new tests pass on `dev` (the bug was in a test, or they
  guard behaviour that already holds) says so in the PR body and says what each
  guards; don't call them reproductions.
- A new guard test that passes on `dev` is a control to `verify-red`, which cannot
  show it red. Do a hand mutation check: remove the guard, show the test fail, and
  paste that output in the PR body.
- A timing claim in a code comment or PR body cites the CI run id it came from.
- If you isolate a test (a subprocess, a fresh registry, a reset) to get past state another
  test leaked, file an issue for the leak and name it in the PR body. The isolation hides the
  leak from everyone else; the issue is how it gets fixed.

### Guards

A guard is a test that reads the *test sources* and fails on a pattern. It is
marked `@pytest.mark.guard` (on the function, not the module), and
`scripts/test-affected` always runs it as part of the pins layer (and also
attributes it under `guard` whenever a changed path is under `tests/` or
`extensions/*/tests/`, a deleted test file included), so the pre-push run tells
you before CI does. See why with `scripts/test-affected --explain`.

| Guard | Fails when a test | What to change |
|---|---|---|
| `test_no_test_mocks_the_service_behind_the_entry_point_it_drives` and `test_the_allowlist_matches_the_tree_exactly` (`tests/test_tests_drive_the_surface_not_the_mock.py`) | patches a service behind the entry point it drives; or `ALLOWLIST` (path -> patch count, why) differs from the tree in any file, in either direction | seed the world instead of patching; after removing patches, lower that file's count; never raise it. The list is shrink-only (`scripts/check_ratchets_only_shrink.py`) |
| `test_no_test_call_can_wait_forever` and `test_cheap_bcrypt_patch_lives_only_in_the_root_conftest` (`tests/test_test_rules.py`) | makes a blocking call with no deadline; or sets the test bcrypt cost outside the root conftest | give the call a `timeout=`; keep the cost switch in `conftest.py` |
| `TestSecurityVocabularyNeedsAReason` (`tests/test_experimental_surface.py`) | is mapped experimental yet touches the security vocabulary, or a reviewed entry no longer matches | list it in `NEVER_EXPERIMENTAL`, or in `REVIEWED_EXPERIMENTAL` with the reason it is not a security test; delete a stale entry |
| `test_cli_help_assertions_are_plain` (`tests/test_cli_help_assertions_are_plain.py`) | checks a CLI flag against raw help output | wrap it in `tests.cli_help.plain()` |
| `TestNoTestReadsAFragmentByName` (`tests/test_changelog_fragments.py`) | reads a `changelog.d/` fragment by name | fragments are deleted at release; build the text in the test |
| `test_no_file_adds_a_site` and `test_the_baseline_only_comes_down_from_the_merge_base` (`tests/test_production_wiring_guard.py`) | overrides `get_db` in `dependency_overrides` or patches `load_config` more than `tests/production_wiring_baseline.txt` allows for that file; or a baseline line is added or raised against the merge base with `origin/dev` | use the world (`make_client`, `rest_api_env`, `cli_world`, `tests/_world.py`); never raise a line. A file that dropped below its line passes; the weekly tighten job lowers it (ADR-0054) |

Adding a guard: mark each scanning function `@pytest.mark.guard`, add it to
`tests/pins_surface.py` and the table above, and keep it cheap (these run on
every push that touches a test).

`tests/pins_surface.py` is the single list of protected tests and baseline files
across all four kinds — guards, ratchet tables (and their shrink-only
baselines), goldens and schema snapshots, and source-reading contract tests —
along with the edit each kind allows (#2120, #2113). Root `conftest.py` applies
`@pytest.mark.pins` to every collected test in that list (never write
`@pytest.mark.pins` by hand). Run the layer locally with
`.venv/bin/pytest -m "not slow and not e2e and not experimental and pins" -n 2`
(or via `scripts/pr-preflight` and `scripts/test-affected --run`); in CI, the dedicated
`pins` job runs it alongside the PR-hygiene checks and `shard-report` proves
`pins` plus the 3 `test` shards cover the full collection once. Adding a pin:
add its path (or node-id pattern for a mixed file) to the right `PinKind` in
`tests/pins_surface.py`.

Replacing a check in a protected file with a stricter one is not weakening it.
For example, a check that ran once can move into a fixture that runs after every
test. Say in the PR body which protected test changed and where each removed
assertion now lives, so the reviewer does not have to work it out.

### Regenerating goldens

Characterization goldens (`tests/characterization/goldens/`) pin the response contracts for REST, MCP, and error bodies across all principals, and every CLI command's options and usage-error answer (`cli.json`, recorded by one walk in `tests/characterization/cli_calls.py`; `cli_scenarios.json` adds, for a first ten commands, the answer when it succeeds, the KB or entry is not found, or the KB directory is gone). Gating tests compare against these files; they are never regenerated in CI. A test of a property of every CLI command reads `cli.json` (`load_cli_golden()`) instead of walking the command tree again.

A migration PR may not change a golden (ADR-0037). When an intentional behavior change updates responses:

```bash
PYRITE_CHARACTERIZATION_REGENERATE=1 .venv/bin/pytest tests/characterization/
```

The MCP input-schema snapshots (`tests/characterization/goldens/mcp-input-schemas.*.json`) are written by a test outside that directory, so the command above does not refresh them. After you add, remove or change an MCP tool argument, or a tool's description, also run:

```bash
PYRITE_CHARACTERIZATION_REGENERATE=1 .venv/bin/pytest tests/test_mcp_schema_snapshots.py
```

A public-interface change touches more than the code. When you change an MCP argument, a REST field or a CLI flag, update in the same PR:

- the tool's description and input schema in `pyrite/server/tool_schemas.py`, so an agent reading the tool list sees the new argument;
- the same option on the other surfaces (CLI, REST, MCP), or say in the PR why one surface differs;
- a range, choice set, format, length or item count on the argument: declare it once as an `Arg` in `pyrite/arguments.py` (a per-surface value goes in the same entry, with `why`) and splat its adapter on each surface; `tests/test_argument_bounds_have_one_source.py` refuses a bound written on a surface (see `kb/maps/surfaces-and-output-contracts.md`, "Bounded arguments");
- `docs/json-contracts.md`, when the change adds an error code or changes a response shape (a code cell holds the code only; prose goes in the description column);
- the prose that describes a REST route, when its status code or who may call it changes:
  `docs/json-contracts.md` and `docs/web-ui.md`, not only the goldens;
- the pins of a guard that lists reachable routes: tightening access on a route removes its
  pin from `OUT_OF_GRANT_REACHED` (`tests/test_no_kb_text_without_a_read_grant.py`) in the
  same PR. A stale pin there can fail only in the merge queue's interpreter, after PR CI
  was green;
- every other place the step is described, including the "MCP equivalent" lines in the
  skills (`.claude/skills/`, `extensions/*/skills/`): when a CLI step changes shape, its
  MCP line changes with it. When a claim on a page changes, grep that page and `docs/` for
  the old wording, and fix the second place a review finding quotes as well as the first;
- the goldens above, then read `git diff tests/characterization/goldens/`;
- for a check added to or changed in `scripts/pr-preflight`: its docstring, the "Before a push"
  row in "Running the tests" and the pyrite-dev skill's push step, which list its checks;
- a `changelog.d/` fragment that names the new option, and names any error code exactly as the JSON emits it (`STORAGE_BUSY` is not a code because a class is called `StorageBusyError`). A fix round that widens a contract updates the fragment with the docs;
- `docs/configuration.md`, "Fixed bounds on untrusted input", when the change adds a parser or a size bound on untrusted input: add a row there, and say so in the changelog fragment.

The format conformance suite's manifests (`conformance/expected/`), its lists
(`conformance/meta-lists.json`) and its vectors (`conformance/meta/hash/`) are
goldens too, but nothing regenerates them: they are written by hand from
ADR-0055, and a test may not compute them from the code it checks. A manifest
changes only with a change to the format, what any tool reads or writes on
disk, and then in the same pull request as that change (ADR-0055 8.8); a list
changes only with an amendment to ADR-0055, in the pull request that makes it.
When Pyrite stops failing a case, delete its line from
`conformance/known-gaps/pyrite.txt` (the runner fails while it is there); never
edit a manifest to match Pyrite. The `format-conformance` CI job runs
`python3 conformance/run.py --adapter conformance/adapters/pyrite --level L0`
on every pull request, and `gate` needs it, so a failing case blocks the merge;
`conformance/ADAPTER.md` is the interface.

For the L0+ pin case (#2609), write each complete file under
`conformance/expected/hand-written/pin/` by hand from its fixture and
`read.json`. Insert just the final `id:` line, keeping the previous line's
ending, including CRLF in `crlf-note.md`. The same directory's
`refusals.json` pairs each additional input with its expected refusal.
Run `python3 conformance/run.py --adapter conformance/adapters/stub --level L0+`
and repeat with `conformance/adapters/pyrite`. Only the manifest value can
be a known pin gap. A pin must always keep the id its own reader reported.

When these fixtures change, refresh Pyrite's separate read snapshot on a
clean `dev` checkout with only the fixture changes copied in. Run
`PYRITE_KB_META_INVARIANT_REGENERATE=1 .venv/bin/pytest tests/test_kb_meta_read_invariant.py`
serially. Review `tests/golden_kb_meta_read_invariant.json`, copy just that
file back to the branch and rerun the test with the variable unset.

Run the regenerate serially without `-n`. `golden_io.py` refuses regeneration under pytest-xdist because each worker records only the goldens its own tests observed (#712, fixed by #1225). The per-principal file lock does not make parallel regeneration supported. Review `git diff tests/characterization/goldens/` carefully before committing.

### Removing or renaming a public option

A CLI flag, MCP argument, REST field, error code or command that users and agents may call leaves in two releases, never one:

1. **The release that warns.** The option still works and prints a warning on every use (stderr for the CLI, a warning or deprecation field in the MCP or REST response), naming its replacement and the release that removes it. Add a row to `docs/json-contracts.md`, "Deprecated, still accepted", and a `changelog.d/` fragment. A note in `--help` alone does not count: nobody running a script sees it.
2. **The release that removes.** Only a release after one that shipped the warning may remove the option. Remove it everywhere at once: the code, the docs row, every test that pins it, and any instruction that names it (`AGENTS.md`, the skills). Grep the whole repo for the old name, then run the full suite.
3. **Before you push either release's change,** grep the whole repo (`docs/`, `kb/`, `README*`, `AGENTS.md`, `extensions/*/README*`, and the skills under `.claude/`) for the old command or option name and for the release number the deprecation named, and update or date every mention.

Whether to remove a public option at all is the maintainer's decision. An issue that lists removals asks you to carry out decisions already made; if one has no recorded decision, ask on the issue first. The removal release is the one the decision names; never take it from a nearby deprecation window.

## Branches, hooks and pull requests

**Branches** (ADR-0025 and ADR-0032):

- `dev` is the default branch and where work integrates. `main` is releases
  only and moves by fast-forward to a commit that already passed CI.
- Branch from `dev`, open the PR against `dev`. Name the branch for what it
  holds: `fix/*`, `feature/*`, `docs/*`, `kb/*` (KB entries only) or
  `process/*` (tooling and workflow). Never push to `dev`. The merge queue squashes
  each pull request into a single commit on `dev` by default.
- A `[[link]]` in a `kb/` entry takes the entry's id, which can differ from its
  file name; check the id with `pyrite get <id> -k pyrite` before you write the
  link.
- A PR merges when its checks are green **on top of current `dev`** — one
  required check, `gate`, summarizes the Python suite, the frontend build and
  KB validation (whichever the change needs), and the branch must be up to
  date. If `dev` is broken, nothing merges until it is fixed. A PR goes
  `BEHIND` the moment another one merges; bring it up to date with
  `gh pr update-branch <N> --rebase` (auto-merge does not do it for you).
  Do not rebase a pushed branch locally and force-push it: `kb/*` branches
  refuse force-push (repository rule GH013), and a rewritten history no longer
  matches the commits that were reviewed. Bring a pushed branch current by merging `origin/dev` into it
  (`git fetch origin && git merge origin/dev`, then a plain push).
- **A PR is a unit a reviewer can hold in their head:** complete on one
  theme, as many commits as the idea needs, never a fragment of a larger
  thing. A follow-up to work already in review goes onto that PR's branch,
  not into a new PR.

**Git hooks** — `pre-commit install` installs all three:

| Stage | Runs | Takes |
|---|---|---|
| commit | ruff, formatting, file hygiene, import-cycle check, KB schema validation | seconds |
| commit-msg | a `fix:` commit must touch `tests/` | — |
| pre-push | `scripts/test-affected --run`: core + pins + changed tests (#2112) + the tests the coverage map says the push reaches (#2695; tooling tests for workflow/hook edits) on `PYRITE_PUSH_WORKERS` (default 4) workers, only when the push touches code, tests, scripts or test config (a docs- or KB-only push skips it); prints how many import-affected tests are left to CI (`--affected` runs them locally); skipped when the pushed tree already passed here or the pushed tip is verified by CI; `PYRITE_PUSH_FULL=1` runs the full suite | Bounded (~1–2 min) |

If `pre-commit install` refuses with "Cowardly refusing to install hooks with
`core.hooksPath` set", run `git config --unset-all core.hooksPath` first; some
environments point it at a directory of unused `.sample` files. If
ruff-format reformats files, the commit stops: re-stage and commit again.

The commit stage stays fast on purpose: pre-commit stashes every unstaged
edit in the working tree to `~/.cache/pre-commit/patch*` while the commit
hooks run, so a slow hook makes edits vanish for the minutes it takes, and
there is deliberately **no pytest** at commit. `tests/test_dev_process_config.py`
pins this layout; change the config and the tests together. If a commit is
killed mid-hook, unstaged edits may exist only in the newest patch file:
`git apply --check ~/.cache/pre-commit/patch<newest>`, then `git apply` it.

The hook trigger uses a three-dot diff; `scripts/test-affected` selects from
the two-dot pushed range. A history-only force-push can trigger a core-plus-pins
run. pre-commit checks the first non-deletion ref of a multi-ref push only;
push one branch at a time when relying on the local hook. CI remains the gate.


CI runs the same checks plus the full Python matrix, Postgres, the frontend
build (Playwright runs only by hand, via workflow_dispatch; run `scripts/e2e.sh` locally for a `web/` change), so the pre-push run does not have to be perfect.
The local check finishes in less time than CI, or it hands off to CI: workflow
and `.pre-commit-config.yaml` edits select the process-tooling tests (plus core
and pins); when a change touches `conftest.py`, pytest config (`pyproject.toml`,
`pytest.ini`), shared fixtures, or a widely imported test helper, it runs
collection of every test module, the core set, pins, and the selection (never
the full suite) and prints one line saying what it left to CI; a merge of `dev`
is judged by the branch's own change; Postgres tests skip when no server answers
at `PYRITE_TEST_PG_URL`. `PYRITE_PUSH_FULL=1` still runs everything.

Never push with `--no-verify`. If the hook fails in a test your change does not
touch, re-run that test alone (`scripts/test-affected --run -- --lf`) and push
again once it passes, naming the test in the PR; if CI fails it too, it is a
real failure your change caused, even in a test you did not touch. A failure in
a test your change touches is a real failure: fix it. File an issue for a flaky
test only if it fails that way again.

**Before you open a PR**, check it against [REVIEW.md](REVIEW.md): the rules every review applies. `/code-review` in Claude Code reads it, so you can run the same review on your branch first.

**Claiming an issue:** before you spend more than an hour on an issue, say so
on the issue: two or three lines on how you'll fix it and what test proves
it. A draft PR with that in the body is even better — we'll steer you there
before you write much, and the draft is visible to everyone else looking at
the issue. The plan scales with the change: for a `good first issue` one
sentence is enough ("I'll add `id`/`kb_name` to the three projections and a
test per command").

An issue assigned to a maintainer is not open for contributors; pick one
labelled `help wanted` or `good first issue`.

An issue you file yourself and start coding minutes later has no groom, so
nobody has written what done means. Before you code, write it in the issue:
the property the fix guarantees and the test that proves it. That is the bar
the review measures against.

**Three open PRs until your first merge.** Until you have a merged PR here, please keep at most three pull requests open at a time. Get one through review first, then open more; each review teaches you what the next one needs. A fourth gets a pointer back here instead of a review until one of the others lands or closes.

A claim with no PR after 5 days lapses. Two people on one issue is fine — the
first PR that meets the acceptance criteria merges, and we credit the other
in the changelog entry for the change.

Before you claim an issue, and again before you open a PR, search its open
pull requests (`gh pr list --state open --search "<issue number>"`); if one
exists, review it, extend it or comment there instead of opening another. A
claim posted after a PR already exists makes a duplicate.

A placeholder commit or file is not a claim, and we don't merge placeholders.

Push as you go. A fix that exists only on your machine cannot be reviewed,
and "it's in a local commit" has cost a round trip more than once.

**Pull requests:**

1. `git checkout -b fix/what-it-fixes dev` (or `feature/...`), ideally in its
   own worktree (`scripts/new-worktree.sh fix/what-it-fixes`): one branch,
   one worktree, so parallel work never shares a tree. A worktree is required
   when several sessions or agents work in one clone at once; a single
   session on a plain clone is fine.
2. Write the failing test, then the fix. Commit each passing step. Give the test
   the conditions the issue names: a bug that needs 5,001 newer entries is not
   shown by a test with two, which passes with or without the fix.
3. Push; the pre-push hook runs the bounded set — core, pins, and changed tests (PR CI runs the suite minus untouched wide walks, and the merge queue runs the full suite; `--affected` runs import-affected tests locally)
4. Open the PR against `dev` and fill in the template (`Fixes #N` for bugs).
   The template's lines are prompts: replace each with your answer. If your
   change removes or renames a key in JSON or YAML output, or changes an error's
   shape, say so in the body and add an entry to `docs/upgrading.md`: callers
   match on those keys. Run each command the entry gives on the old version and
   the new one, and say what someone who has already upgraded should do.
   Open it as a **draft** right after your first push so CI starts; mark it
   ready when you think it is done. In the body, name any open PR that edits
   the same files, so the reviewer can order the two. For a bug that is a pattern
   (a null default, a parse), grep for the pattern and list the other sites in the
   body, each fixed or out of scope. When you change a rule, grep for every
   statement of it (docs, docstrings, error text, the conformance suite) and
   change them together. If you claim "no differences from `dev`", list the input
   shapes you compared and the ones you did not, such as a null key. If you
   rename a test or move it to another file or class, list it as old id -> new id.
   When a new key or marker uses a name that stored data could already hold, test
   old data whose value equals the new one, written by `dev`'s own code in every
   style it accepts; if some old data cannot be told apart, state the property
   that does hold, not a list of the exceptions you found.
   From a fork, name the upstream:
   `gh pr create --repo pyrite-wiki/pyrite --base dev --draft`. Review and
   merge are the maintainer's; you do not arm auto-merge. See "From a fork"
   below.
5. A PR open for days falls behind `dev`: merge `dev` into it before you ask
   for another review. A guard added on `dev` after your base fails only once
   the two are merged, so a green branch can still go red in the queue.
6. Expect a first response **within 72 hours**. If you have heard nothing
   after that, comment on the PR — it is a lapse, not a verdict, and saying
   so is doing us a favour.
7. Answer every review note, a non-blocking one too ("deferred, filed #N" is an
   answer). When you point at other work, give its number and say whether it has
   merged. When a review states a required property, add a test that fails
   without it, in the same push as the fix. If GitHub shows the branch
   conflicting, merge `dev` before you push the round.

**From a fork:** `scripts/new-worktree.sh`, `scripts/test-affected` and
`scripts/verify-red.sh` all read `origin/dev`, so `origin` must be the upstream
repo, not your fork (after `gh repo fork --remote`, `origin/dev` is your fork's
stale `dev`). Clone upstream and add the fork as a second remote:

```bash
git clone https://github.com/pyrite-wiki/pyrite.git && cd pyrite
git remote add fork https://github.com/<you>/pyrite.git
# ... work on a branch ...
git push -u fork <branch>
gh pr create --repo pyrite-wiki/pyrite --base dev --draft
```

Stage explicit paths (`git add <file>`), never `git add -A`, `git add -u` or
`git add .`: they sweep in edits you did not mean to commit, including a
sub-agent's.

Commit messages use conventional commits (`feat:`, `fix:`, `docs:`, `test:`,
`refactor:`, `ci:`, `kb:`).

### Maintainer-only landing with a merge commit

Ordinary contributor PRs use the configured merge method. A maintainer who
needs a merge commit for a landing branch must coordinate **three independent
settings** (#1036); green checks and `MERGEABLE` alone do not prove the queue
can use that method:

1. Repository **Settings → General → Pull Requests → Allow merge commits**.
2. The `dev` ruleset's **Require merge queue → Merge method**.
3. The same ruleset's **Require a pull request → Allowed merge methods**.

Before changing anything, record all three original values and the queue's
full parameters, particularly `max_entries_to_merge`, `min_entries_to_merge`
and its wait timeout. Use the repository's ruleset settings or a read-only
snapshot (replace the ID with the `dev` ruleset's ID):

```bash
gh api repos/pyrite-wiki/pyrite/rulesets
gh api repos/pyrite-wiki/pyrite/rulesets/<dev-ruleset-id> > dev-ruleset-before.json
```

The repository-level permission is separate from that ruleset snapshot;
record it too. If the maintainer approves a temporary merge-commit landing,
enable it at all three gates, then use the normal PR and CI queue. This is
not permission to bypass checks or push directly to `dev`.

After the landing, restore the **recorded pre-change values**, including
every queue parameter, and read the settings back. Do not take a new snapshot
of the temporary state as the restoration source. In the #1036 incident,
restoring `max_entries_to_merge: 0` and `min_entries_to_merge: 2` held a green
PR for 30 minutes; the cited normal values were max **5**, min **1**. Prefer
the actual pre-change snapshot over assuming those values forever. If a
green PR stalls, inspect all three merge-method gates and these group-size
parameters before rerunning CI or changing the PR.

## Where work is tracked

Two places, one rule — an item lives in exactly one of them (ADR-0033):

- **Bugs and requests → [GitHub Issues](https://github.com/pyrite-wiki/pyrite/issues).**
  Anyone can file one; use the templates. Issues labelled
  [`good first issue`](https://github.com/pyrite-wiki/pyrite/labels/good%20first%20issue)
  are small, well-specified and a fine place to start.
  An issue assigned to a maintainer is not open for contributors; pick one
  labelled `help wanted` or `good first issue`.
- **The roadmap → `kb/`** in this repo: epics, planned work and architecture
  decisions, browsable with the tool itself:

  ```bash
  pyrite sw backlog        # planned work, by priority
  pyrite sw adrs           # architecture decision records
  pyrite sw components     # module documentation
  ```

  `kb/roadmap.md` is the plan for the next releases. A request we accept gets a
  roadmap item that links back to the issue.

  An ADR amendment is headed and worded as proposed until the maintainer
  accepts its text. A maintainer decision about behaviour is not acceptance of
  the amendment's text, so never write "accepted" in its heading, its status or
  a code comment before then.

  When you draft or rewrite an ADR: before a rewrite, re-verify every count and
  evidence reference (issue, PR, file, line) against current `dev`, because
  both move between drafts. Read a method's docstring, not only its name,
  before you classify it. When the ADR states a security property, list each
  existing handle that reaches the thing and say how each one meets the
  property; a property that names one handle leaves the others unstated.

**Contributing a fix.** The PRs that merge fastest here look like this — and
the ones that arrived on 2026-09-18 from four first-time contributors all did:

- One issue per PR, and the diff stays inside it. A stray hunk from another
  project (an editor's `.gitignore` additions, say) is the most common thing a
  review asks to remove.
- A test that fails without the fix. CI checks it for you: the advisory
  **`verify-red`** job checks out the merge base in a throwaway tree, adds
  your test files, runs the tests you added or edited, then adds the rest of
  your change and runs them again. Its summary line, e.g.
  `verify-red: 3 red · 0 import-only · 1 unexpected pass · 0 n/a`, is on the
  run's summary page, with a row for each test that is not *red*.
  *red* is what a review wants to see. *import-only* is weaker: the test
  fails only because a name your change adds is missing, which shows it needs
  your code, not that it checks what the code does. *unexpected pass* leaves
  a warning on the test: it does not exercise the change. If it is a
  deliberate "this still works" guard, mark it
  `@pytest.mark.control(reason="...")` and it counts as a control instead. *n/a* means no claim (it skipped, failed with
  the fix, or timed out). `scripts/verify-red.sh` runs the same check
  locally; it never modifies your checkout, and it includes uncommitted work.
- Diff coverage: on a pull request the 3.12 test run measures coverage, and
  `diff-cover` lists the lines you changed that no test runs (target 80%).
  Like `verify-red` it is advisory for now; see [docs/testing.md](docs/testing.md).
- The affected tests green locally (`scripts/test-affected --run`), plus
  `ruff check` and `ruff format --check`. PR CI runs the suite minus untouched
  `@pytest.mark.wide` files, and the merge queue runs the full suite.
- A changelog fragment: a **new file** `changelog.d/<slug>.<section>.md`
  containing the bullet as it should read in the release notes. Do **not** edit
  `CHANGELOG.md` — it is the one file every pull request used to conflict on,
  and a fragment has a name nobody else picks, so two branches in flight cannot
  collide. `changelog.d/README.md` lists the sections and shows an example; the
  release script assembles the fragments when the release is cut.

  A fragment for a server change names every public hook the change touches
  (for example `add_event_handler` or `on_event`), so a downstream app can see
  whether it is affected. An attribute on `app.state` that exists only as a test
  seam is underscored or commented "not an extension point", so nobody builds
  on it.

  If your change touches `pyrite/` or `extensions/` and adds no fragment, CI
  leaves a **warning** on the pull request. It is a reminder, not a gate —
  nothing is blocked, and no one has to argue with a script about whether a
  change is user-visible. When it genuinely isn't one (a refactor with no
  behaviour change), say so in the pull-request description and the warning
  goes away:

  ```
  Changelog: none
  ```
  A change that alters public output beyond what its issue asked for says so
  in the pull-request description and in its changelog fragment. A fragment
  and the pull-request description credit only people who worked on this issue:
  the author, and anyone whose report or review shaped the change.
- AI-assisted contributions are welcome here. If an AI coding agent wrote or
  co-wrote your change, declare it with a `Co-authored-by:` trailer on the
  commit (most agent tools add this automatically) — it is machine-readable,
  it survives a squash-merge, and it is the form we'll look for first. A
  mention in the PR body is welcome too, and helps the reviewer know what to
  look at first, but it's optional on top of the trailer, not instead of it.

What happens next: an outside PR is reviewed ahead of the maintainer's own
work, and the review is posted as a comment with a plain recommendation (merge
as is, merge after listed changes, or which of two competing PRs and what to
credit from the other). In practice that has often been within the hour, but
the hour is a happy accident of when you caught us — this is one maintainer
in one timezone who sleeps. **72 hours is the limit**, and it is borrowed from
the Apache Way: there, a proposal that draws no objection in 72 hours is taken
as having consent, on the principle that silence must have a deadline or it
becomes a veto. Here the same clock runs the other direction — it bounds how
long *you* should have to wait for an answer, rather than how long we may
wait for one. Past 72 hours, ping the PR.

First-time contributors' CI runs wait for a maintainer to approve them; that
is a GitHub safety default, not a judgement. A maintainer may
rebase your branch or push one small, credited fixup commit to it with a
comment saying what changed — your commits and authorship stay yours. The
merge itself is the maintainer's click.

**Security issues:** never in a public issue — see [SECURITY.md](SECURITY.md).

**Private material:** this repository and its KB are public. Placeholders, not
names, for anything that is not yours to publish; no absolute home paths.

## Project Configuration

- KB config: `kb.yaml` in each KB directory
- AI agents: start at [AGENTS.md](AGENTS.md); Claude Code users also get the
  `pyrite-dev` skill (`.claude/skills/pyrite-dev/SKILL.md`), which adds a method
  (tests first, evidence, a report) and links back here for every command
- Plugin developer guide: `kb/notes/plugin-developer-guide.md`
- Architecture docs: `kb/components/` and `kb/adrs/`

## Getting Help

- A bug or a feature request: open an issue
- A question about how something works: open an issue with the `question` label
- Something you found by deploying it: that is the most valuable report there
  is — see the v0.24.1 notes for the three that shaped that release

## Contributors

Maintainer: Mark Ramm (BDFL; see ADR-0032). Contributors are credited by
name in the release notes of the release their work ships in (the runbook
lists every outside author of a merged PR), in the changelog entry for the
change, and in the README.

## License

By contributing, you agree that your contributions will be licensed under the same license as the project.

### Refresh the fallback type baseline before a release

Before preparing the release commit, run the same pinned mypy environment as
CI, then lower its no-base fallback (issue#1103):

```bash
mypy pyrite/ --ignore-missing-imports > mypy-release.out || true
python scripts/mypy_ratchet.py mypy-release.out --update
```

Review and include the resulting `.mypy-baseline.json` in the release PR.
A crash or any per-file rise refuses the update: fix those errors instead of
using `--allow-increase`. Normal PR/push runs still compare with their actual
base commit, so refreshing this fallback never hides a regression in a PR.

### Hallway check of the flagship tutorial before each release

`scripts/release.py` runs the deterministic blocks of
`docs/tutorials/a-wiki-in-20-minutes.md`, but cannot exercise the agent prompts.
Run the manual hallway check:

- **When:** before each minor release, and on weekly patch trains (such as
  `0.27.1`, `0.27.2`) whenever `docs/tutorials/a-wiki-in-20-minutes.md` or the
  research skills under `.claude/skills/kb-research-worker/` and
  `.claude/skills/kb-research-conductor/` changed since the last record.
- **Starting state:** a fresh working folder (`wiki-tutorial/`), a fresh Python
  3.11+ virtual environment installed with the page's own `pip install` line,
  and an isolated `HOME` (plus `PYRITE_CONFIG_DIR` and `PYRITE_DATA_DIR`),
  following the page literally from top to bottom.
- **Agent prompts:** name the coding agent and model used, and paste the page's
  own `text` prompt blocks in order without hand-tuning them.
- **Record:** copy `feedback/TEMPLATE-hallway-flagship-tutorial.md` to
  `feedback/YYYY-MM-DD-hallway-flagship-tutorial-<version>.md`, fill in wall
  time, attention time, matched/differed, agent tokens/cost, permission prompts,
  entries written, bounded-loop stats, a redacted transcript summary, and
  one-line candidate issues for each friction. Commit the record in its own
  commit (per `feedback/README.md`).
- **Update the page:** update the **How long it takes** paragraph on
  `docs/tutorials/a-wiki-in-20-minutes.md` with the measured wall times and cite
  the new record by date (keep the tutorial page agent-neutral; leave model and
  token details in the `feedback/` record).

`scripts/release.py --dry-run` checks whether the latest commit touching the
page or research skills is an ancestor of (or the same commit as) the latest
dated `feedback/YYYY-MM-DD-hallway-flagship-tutorial*.md` record, and prints a
reminder (never a gate) when the record is missing, unknown, or stale.
