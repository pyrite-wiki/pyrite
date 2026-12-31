---
id: hardening-review-2026-12-26
title: "Hardening review 2026-12-26"
type: note
date: 2026-12-26
tags:
  - review
  - hardening
---

# Pyrite hardening review

## Summary

Reviewed at commit `03f16e51e3e30e3376e7375563c6185d8e6e6a62` (`dev`, 2026-12-25, version 0.27.0 plus 179 commits). The core is in good shape: file writes are atomic and compared before they replace, refusals are typed, and most of the gaps found here already have an issue. In 40 creates killed at random moments, no file was truncated and `index sync` recovered every entry.

The most useful untracked work is at the edges. The documented command for upgrading an extension silently does nothing. A create killed at one precise point leaves an entry that Pyrite can no longer read, update or delete. `pyrite schema validate` passes on a path that does not exist. The build metadata uses a form that setuptools says it will stop supporting on 2027-02-18, and existing release tags cannot be edited to fix that.

CI is strict on pull requests, but three scheduled workflows have no green scheduled run in the history read, and the post-merge run for the reviewed commit is itself red.

"Tracked" below means an open upstream issue covers it. "Untracked" means a search of the issue tracker found none.

## Hardening candidates

| # | Item | Paths | Why |
|---|---|---|---|
| 1 | Give extensions real versions and a stated range of Pyrite versions they work with (untracked) | `extensions/*/pyproject.toml:7`, `README.md:390-399` | All five are always `0.1.0`, so installing from a newer tag keeps the old code. pip gives no error |
| 2 | Recover from a create killed between publishing the file and removing its temp name (untracked) | `pyrite/utils/kb_files.py:639-735`, `pyrite/storage/unloadable.py:27` | The entry has two hard links and every Pyrite read, update and delete refuses it until someone deletes a hidden file by hand |
| 3 | `pyrite schema validate <path>` must fail when the path is missing (untracked) | `pyrite/cli/schema_commands.py:406-414`, `:547-549` | A typo or renamed folder turns a validation gate green |
| 4 | Move `project.license` to an SPDX string before 2027-02-18 (untracked) | `pyproject.toml:2,10`, `pyrite-mcp/pyproject.toml:2,10` | Installs from a git tag build with the newest setuptools, so a removal there would break new and old tags |
| 5 | Make the scheduled workflows produce a verdict someone sees (tracked: #2072, #2731, #2692) | `.github/workflows/unlocked.yml`, `ratchet-tighten.yml`, `state-machines-weekly.yml` | `unlocked` is the only check of the dependency versions users get; its last six runs were not green |
| 6 | Stop the gating tests depending on a model download (tracked: #2739) | `tests/test_embedding.py:247`, `.github/workflows/ci.yml` | It reddened the push run for the reviewed commit |
| 7 | Keep leftover write temp files out of commits and name them in `index health` (untracked) | `pyrite/utils/kb_files.py:511`, `pyrite/services/git_service.py` | `pyrite kb commit` committed them |
| 8 | Finish "an absent id is a not-found refusal" on every surface (tracked: #610, #1987, #1531) | `pyrite/server/mcp_server.py:1411-1431`, `pyrite/server/endpoints/` | A misspelled id reads as "nothing links here" |
| 9 | Say so when the index was written by a newer Pyrite (untracked) | `pyrite/storage/migrations.py:681-697` | Two installs sharing one index give no warning |
| 10 | Report Pyrite's version in the MCP handshake (untracked) | `pyrite/server/mcp_server.py:4319-4322` | Clients see the protocol library's version |

### Detail on the untracked items

**1. Extension upgrades do nothing.** In a clean virtualenv with pip 26.3, I ran the README's command for `pyrite-software-kb` at `v0.26.5`, then at `v0.27.0`, then again with `-U`. After all three, `direct_url.json` still named `v0.26.5` and the checksum of the installed Python files had not changed. pip downloads and prepares the new tag, sees that `0.1.0` is already installed, and stops. A user who upgrades Pyrite then runs a new core with an old extension. `pyrite extension list` prints no version, so the mismatch is invisible. The extensions declare no dependency on Pyrite either (`dependencies = []`). `docs/upgrading.md:384` uses `--force-reinstall` for the core package, but no equivalent line for extensions was found in the README, `docs/` or the extension READMEs. Releasing extensions with the core version number would fix it; until then the docs need `--force-reinstall --no-deps`.

**2. A killed create can strand an entry.** An exclusive create links the temp file to its final name and then unlinks the temp name. I ended the process between those two steps by fault injection. The result:

- `index sync` skipped the file: "a file with more than one hard link; not read".
- `update` and `delete` both answered `NOT_FOUND`.
- `index health` was `unhealthy` and advised replacing the file, without naming the hidden `.crashy.md.<hex>.tmp` beside it that causes the state.

The window is very small. None of the 40 random kills hit it, and no content is lost. The recovery is still not something a user would guess. Removing a sibling that matches the temp-name pattern and shares the inode, at the next write or sync, would close it.

**3. A missing path validates.** `pyrite schema validate /does/not/exist` prints "No .md files found to validate." and exits 0. With one good folder and one missing file, the missing one is dropped without a word and the exit is still 0. The project's own gating `kb` job runs `pyrite schema validate kb/`, so it would stay green if that folder moved. Exiting 0 is right for `--changed`, which can truly have nothing to check, but not for a path the caller typed.

**4. License metadata.** Building the wheel prints: "By 2027-Feb-18, you need to update your project and remove deprecated calls or your builds will no longer be supported." Whether setuptools enforces that on the day is unknown. The exposure is that `requires = ["setuptools>=61.0"]` has no upper bound and every documented no-clone install builds from a tag. Release tags are immutable by repository rule, so `v0.27.0` cannot be fixed later. Release the change before the date.

**7. Temp files in commits.** I killed an update just before its rename, then ran `pyrite kb commit`. The commit included `people/.sarah-chen.md.<hex>.tmp`, which held the unsaved draft. The docstring at `pyrite/utils/atomic_write.py:27-29` says nothing reads or removes these files.

**9. Newer index.** I set the recorded schema version to 99; this build knows 31. `get` and `index health` ran with no notice. The practical case is a release install and a development checkout sharing one data directory.

## Tests

The suite is large (916 test files; 33,981 recorded test ids) and unusually good at pinning contracts. These gaps remain:

- **Extension upgrade path.** No test installs an older extension and then a newer one.
- **Process death.** Tests cover failed renames, migrations and backups. A search of `tests/` for the temp-name pattern and for kill or crash cases found none that ends the process between the link and the unlink.
- **`schema validate` on a missing path.** `tests/test_cli_input_paths.py:120` exempts this argument from the missing-file walk with the reason "reported one by one with a read error each". That is not what happens for a path that does not exist.
- **MCP handshake version.** `tests/e2e/test_mcp_stdio.py:169` and `tests/e2e/test_mcp_sse.py:65` assert only that `serverInfo` is present.
- **MCP `kb_backlinks` for an unknown id.** No test pins the current empty answer or a refusal.
- **Experimental tier.** Every extension test runs in a job the merge gate does not require, although its known-failures list is empty (tracked: #2737).
- **Randomised state machines.** The first scheduled run failed both. The project traced that to a 60-second fault-handler setting rather than a product bug (#2692), so the exploratory runs have given no evidence yet.
- **Flaky tests on `dev`.** Recent post-merge failures include a model download that hit the 120 s limit, a crashed test worker, and `tests/test_research_loop_smoke.py` (twice). Of the last 100 push runs on `dev`, 25 failed; in the merge queue it was 12 of 100.

The web unit suite passes (72 files, 725 tests). The browser suite failed in the last three full runs on `dev` (tracked: #419, #1328).

## CI

**What is enforced.** The rules on `dev` and `main` require one check, `gate`, with the branch up to date. No one can bypass them, and force pushes are blocked everywhere. `gate` needs `changes`, `kb`, `lock`, `lint`, `pins`, `test`, `shard-report`, `frontend`, `real-kb-walk` and `format-conformance` (`ci.yml:1952-1954`).

**What runs but cannot block a merge:** `postgres`, `experimental`, `smoke`, `e2e`, `mypy` and `verify-red`. `smoke`, which runs the tutorials and real server processes, does not run in the merge queue at all (tracked: #1257).

| Workflow | Recent scheduled result |
|---|---|
| `nightly.yml` | Green on 12-24 and 12-25, but it then ignored a failing browser job. The reviewed commit changes it to count that as red, so expect an open report until the browser tests are fixed |
| `macos-nightly.yml` | Failed 12-24, passed 12-25 |
| `unlocked.yml` | Last six: three failed, three cancelled. The last two hit the 45-minute limit, so they gave no answer about new dependency releases |
| `ratchet-tighten.yml` | Failed 3 of 3; it cannot open its pull request |
| `state-machines-weekly.yml` | Failed on its only run |

**Gaps:**

- **Interpreters.** An ordinary pull request tests 3.12 and the queue tests 3.13. A failure only on 3.11 or 3.12 therefore appears after the merge.
- **Packaging.** No push or pull-request job builds or installs a wheel; they all use editable installs. The release script installs from the tag, so a missing file would first show up at release time.
- **Docker.** No workflow builds the image (tracked: #2141).
- **Windows.** The docs give Windows steps (`CONTRIBUTING.md:36`, `docs/getting-started.md:298`), but no job runs there. Either test it or say it is untested.
- **Web lint.** The `frontend` job runs a type check, unit tests and a build, with no linter. The type check reports 22 warnings in 6 files.

## Interfaces

I ran about 100 CLI commands, 36 MCP calls and 29 REST requests, mostly with unknown KBs, unknown ids and bad input. An unknown KB answered `KB_NOT_FOUND` on nearly every call tried, and usage errors are always one JSON document with exit code 2. The differences:

| Case | CLI | MCP | REST |
|---|---|---|---|
| Missing entry, single read | `NOT_FOUND` | `ENTRY_NOT_FOUND` | `NOT_FOUND`, no `retryable` |
| Backlinks of an unknown id | `ENTRY_NOT_FOUND`, exit 1 | success, empty list | no route |
| Finish a missing task | `NOT_FOUND` | `ENTRY_NOT_FOUND` | `ENTRY_NOT_FOUND` |
| Checkpoint or decompose a missing task | not run | `OPERATION_FAILED` (tracked: #2268) | not run |
| Versions of a missing entry | not run | not run | 200, empty list |

- **REST envelope** (tracked: #1531, #1987). A syntax scan of `pyrite/server/` found 152 `HTTPException` calls. In 89 the detail object has no `retryable`, and in 42 it is a plain string. Framework validation errors return FastAPI's list. The contract promises one shape.
- **`task claim` on a missing task** returns `error` and `error_code` but no `retryable`, which `docs/json-contracts.md` says is always present. A lost claim has no `error_code`; the page documents that.
- **Commands not yet on the outcome contract.** 166 are listed in `tests/legacy_commands/`. Some still print plain text when asked for JSON, for example `init` with an unknown template (tracked: #2925).
- **MCP `has_more` for backlinks** is `len(page) == limit`, so it is true when the last page is exactly full. The contract documents this meaning for some tools; a total would be clearer.
- **`repo sync <unknown name>`** answers "No repos found" rather than naming the missing repository.
- **Two announced changes have no runtime notice.** Release 0.27.2 will drop defaulted fields from single reads and regrade some `pyrite ci` checks. The maintainer approved announcing both in the changelog and contracts page. `pyrite get` and `pyrite ci` print nothing about it, although `CONTRIBUTING.md` ("Removing or renaming a public option") says a note users never see does not count.

## Docs vs code

- `docs/json-contracts.md:2558` lists `ENTRY_NOT_FOUND` for finishing a missing task. The CLI answers `NOT_FOUND`, because `pyrite/cli/context.py:140-141` rewrites the code.
- `README.md:390-399` says to install each extension "with the same version as Pyrite itself". Extensions have no matching version, and the command does not upgrade one already installed.
- `pyrite-mcp/README.md` describes a package without the CLI dependencies. Installing it also puts `pyrite`, `pyrite-read` and `pyrite-server` on the path. In a base-only install those three stop with a Python traceback (`No module named 'typer'` or `'fastapi'`). One line naming the missing extra would do. `pyrite-mcp init` and `serve` themselves work.
- `README.md` ("Development") runs the suite with `-n 4`; `CONTRIBUTING.md` sets `-n 2` and explains why.
- `kb/designs/alpha-supported-surface.md` gives 112 admin tools. The server lists 110, as `KNOWN-ISSUES.md` says. The design page dates its count, so this is only stale.

## Release readiness

- **License.** MIT `LICENSE` and `NOTICE` are at the root and inside the core wheel. The built `pyrite-mcp`, `pyrite-software-kb` and `pyrite-zettelkasten` wheels contain no license file, and no extension's `pyproject.toml` declares a license.
- **PyPI.** There is no usable package. The `pyrite` name belongs to another account and `pyrite-mcp` returns 404. The README says plainly to install from source or a tag. `publish.yml` is manual and cannot publish `pyrite-mcp` while it depends on a git URL; its header says so.
- **npm.** Pyrite publishes no npm packages. `web/package.json` is private, so package scope does not apply.
- **Install commands.** The core wheel and source archive build cleanly. The base wheel installs, and `pyrite-mcp` can create a KB and an entry over stdio. The `v0.26.5` and `v0.27.0` extension commands install in a fresh environment.
- **Web UI.** A tag install has no built frontend. This is documented in the README and `KNOWN-ISSUES.md`.
- **Unreleased fixes.** `changelog.d/` holds 107 files, and the 0.27.1 milestone was due on 2026-12-18.

## What is already solid

- Writes use a temp file, fsync, an atomic replace and a compare with the bytes the change was based on.
- SQLite migrations are transactional, with tests for failure and rollback. A test pairs every SQLite migration with its Postgres counterpart.
- `index health` finds unindexed, missing, unreadable and duplicate files and usually says how to fix them.
- MCP refuses unknown arguments on write tools and reports ignored ones on read tools.
- Tutorials run as tests, dependencies are locked for CI, and known defects are written down with issue numbers.

## Method and limits

Everything ran in a copy of the repository with its own `HOME` and `PYRITE_DATA_DIR`. The reviewed working tree was left unchanged.

| What | Result |
|---|---|
| Eight backend test files, `pytest -n 2` | 472 passed, 13 skipped |
| `vitest run` | 725 passed |
| `npm run check` | 0 errors, 22 warnings |
| `python -m build`, core | wheel and source archive built, with deprecation warnings |
| 40 `pyrite create` runs, most killed at 0.25 to 1.1 s | no truncated files; 3 unindexed, all recovered by `index sync` |
| Fault injection at two points in the write path | items 2 and 7 |
| CLI, MCP and REST probes | see Interfaces |
| Branch rules, workflow runs and issues, read through the GitHub API | see CI |

**Not checked:**

- The full backend suite, by project policy; also the Postgres tests, the browser suite, and macOS or Windows behaviour.
- The Docker image: the build stopped at `apt-get` in this environment, so nothing is concluded about the image itself.
- Semantic search with a real model.
- "Untracked" rests on keyword searches of issues, so an issue worded differently could have been missed.
