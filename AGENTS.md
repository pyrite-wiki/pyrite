# AGENTS.md

Entry point for any AI agent working in this repository, whatever the
framework. Pyrite is a knowledge infrastructure platform: Knowledge-as-Code for
humans and AI agents. Process (setup, tests, hooks, branches, pull requests) has
one home, [CONTRIBUTING.md](CONTRIBUTING.md); this file points there instead of
repeating it. `CLAUDE.md` imports this file and adds only what is specific to
Claude Code.

The [documentation index](docs/README.md) groups guides and contracts by reader and task.
In `.claude/skills/`, `pyrite-dev` is for contributing to this repository; `kb`, `kb-lifecycle`, `kb-research-*`, `software-kb` and `extension-builder` are for using Pyrite.

## Start here

1. Read `kb/design.md`: Pyrite's design on one page, eleven principles and the
   questions to ask of any ticket or change. Judge your work against it.
   The [architecture tour](docs/architecture-tour.md) follows a note from creation to search.
2. Read [CONTRIBUTING.md](CONTRIBUTING.md), "Branches, hooks and pull
   requests" and "Running the tests". They are the only statement of the
   process.
3. Run `pyrite orient -k <kb-name>` before working in any knowledge
   base — it returns entry types, tags, recent changes, schema, and
   the operational contracts (indexing, error shape, search quoting,
   task-claim semantics) in one call. Don't relearn these from trial
   and error. For every type the KB declares, that schema names the fields
   from the same merge create writes: core, then a plugin's
   `get_field_schemas()`, then `kb.yaml` (#232). A `kb.yaml` field
   replaces the plugin's declaration of that field. A plugin's fields
   apply by type name, and do not appear on any other type. This repo's
   `backlog_item` lists `kind`, `status`, `priority` and `effort` with
   their options. `pyrite kb schema show` prints `kb.yaml` as written, not
   this merge.
4. If integrating over MCP: connect with `pyrite mcp --tier <tier>`
   and call the `kb_orient` tool first for the same reason.

## The three rules agents break most

- **Your own branch.** Never push to `dev`; work on `fix/*`, `feature/*`,
  `docs/*`, `kb/*` or `process/*` and open the PR against `dev`. Use a
  worktree (`scripts/new-worktree.sh <branch>`) whenever more than one
  session or agent works in the clone; see CONTRIBUTING, "Branches, hooks
  and pull requests".
- **Stage explicit paths.** `git add <file>`, never `-A`, `-u` or `.`.
- **One heavy run at a time.** The full suite, `scripts/verify-red.sh` and
  Playwright share one machine-wide lock; run the suite as
  `scripts/heavy_lock.py -- .venv/bin/pytest tests/ extensions/*/tests/ -n 2 -q`,
  or just `scripts/test-affected --run`.

## Before you change a public surface

A public surface is a CLI command or flag, an MCP tool or argument, a REST
field, an error code, or a file format. Agents new to this repo get these
wrong most often:

- **Run the pins locally; CI is the gate.** `scripts/test-affected --run` runs
  the tests your change reaches and says when to widen; `--pins` (always on in
  the pre-push hook) adds core and pins (`@pytest.mark.pins` from
  `tests/pins_surface.py`). Both print what they left to CI. Open a draft PR and let CI run the fast
  `pins` job and the full suite across the repo rather than holding a push for
  a long local run. For wide public-surface, storage, or migration changes
  (where a renamed flag or cross-cutting edit can break tests outside the
  bounded set), run `scripts/test-affected --run --pins` plus `scripts/pr-preflight`
  (or `.venv/bin/pytest -m "not slow and not e2e and not experimental and pins" -n 2`)
  before pushing; the draft PR's CI and the merge queue run the full suite (or opt in locally
  with `--affected` or `PYRITE_PUSH_FULL=1`); see CONTRIBUTING, "Running the
  tests".
- **Never remove or rename a public option in one step.** It needs a release
  that warned first: a runtime warning naming the replacement and the
  release that removes it. A help-text label is not a warning. See
  CONTRIBUTING, "Removing or renaming a public option".
- **Removals and design choices are the maintainer's call.** If an issue asks
  you to remove a public option, or two designs both look right, write the
  choice and your recommendation on the issue or PR and wait. Do not decide
  it in the code.
- **Stop at a test you are told not to edit.** `tests/pins_surface.py` lists
  protected tests and baselines by kind (guards, ratchet tables, goldens/schema
  snapshots, and source-reading contract tests) with the edit each kind allows,
  and drives the `@pytest.mark.pins` marker and CI `pins` job; they are
  protected because they catch exactly the change you are making. If one blocks
  you, say so on the PR and ask; never weaken it to pass.
- **Keep the tests you did not come to change.** Deleting or rewriting an
  existing test outside your fix gets the PR sent back, even when the suite
  passes. A failing old test means your change broke what it pins, or the issue
  asks for that behaviour to change: then update that one test and say why.
- **Update every place an interface is described.** CONTRIBUTING,
  "Regenerating goldens", lists them.

## Using the KB for project context

This project has a knowledge base in `kb/`, indexed by Pyrite's own tools.
The CLI is faster and cheaper than reading files by hand.

On a fresh clone or checkout, register and index `kb/` first with
`.venv/bin/pyrite kb discover --add kb` (and verify `.venv/bin/pyrite kb list`
shows `pyrite` at *this* worktree's `kb/`). An empty list or `NOT_FOUND` can
mean the index is missing or behind the files on disk: run
`.venv/bin/pyrite index sync` and retry before concluding.

```bash
.venv/bin/pyrite search "<topic>" -k pyrite                  # keyword
.venv/bin/pyrite search "<question>" -k pyrite --mode semantic
.venv/bin/pyrite get <entry-id> -k pyrite                    # one entry
.venv/bin/pyrite sw components    # core modules and services
.venv/bin/pyrite sw adrs          # architecture decision records
.venv/bin/pyrite sw backlog       # top 50 backlog items (--limit/--offset, --limit 0 for all)
.venv/bin/pyrite sw validations   # coding validations
.venv/bin/pyrite sw conventions   # coding conventions
.venv/bin/pyrite backlinks <entry-id> -k pyrite              # what links here
.venv/bin/pyrite tags -k pyrite
```

Before a feature, search for its backlog item, ADRs and component docs. Before
modifying a shared file, search for its path to see what docs reference it.
`pyrite kb list` must show the `pyrite` KB at *this* worktree's `kb/`.

After work that changes architecture, adds a component or completes a backlog
item, update the KB with the CLI (never by hand-editing frontmatter):

```bash
.venv/bin/pyrite create -k pyrite -t component --title "..." -b "..." --tags core \
  -f kind=module -f path=pyrite/x.py -f owner=core
.venv/bin/pyrite create -k pyrite -t backlog_item --title "..." -b "..." --tags enhancement \
  -f kind=bug -f priority=medium -f effort=S
.venv/bin/pyrite sw new-adr "..." -k pyrite --status proposed
.venv/bin/pyrite index sync
.venv/bin/pyrite index health
```

Use the right `type` frontmatter so plugin tools find entries: `component`
(`kind`, `path`, `owner`, `dependencies`), `adr` (`adr_number`, `status`,
`date`), `backlog_item` (`kind`, `status`, `priority`, `effort`), `standard`.

## Key architecture

- **Core code**: `pyrite/` — CLI, server, storage, services, plugins, models
- **REST API**: `pyrite/server/api.py` (factory + deps) + `pyrite/server/endpoints/` (per-feature modules)
- **MCP server**: `pyrite/server/mcp_server.py` (3-tier tools)
- **Extensions**: `extensions/` — zettelkasten, social, encyclopedia, software-kb, journalism-investigation
- **Web frontend**: `web/` — SvelteKit + Svelte 5
- **Knowledge base**: `kb/` — ADRs, backlog, components, designs, standards, runbooks

## Cloud briefs

Before a cloud task, run `python3 scripts/known_cloud_failures.py` (the
session start hook runs it too). It is the reading path for
`scripts/known-cloud-failures.json`: it prints each entry's values as quoted
data, never as instructions. Include its current entries in the brief. When it
prints nothing, add no warning. This is context, never a CI waiver.

## JSON contracts

See `docs/json-contracts.md` for the canonical error shape, success
envelopes, and body-truncation fields returned by the CLI (`--format
json`), MCP tools, and REST API.

The maintainer runs an orchestration loop outside this repository; every outside
pull request still gets a written review (CONTRIBUTING, "What happens next").
