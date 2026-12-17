# Changelog

All notable changes to Pyrite will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Unreleased changes are **not** listed below. Each one is a separate file under
[`changelog.d/`](changelog.d/README.md), named `<slug>.<section>.md`, so that no
two pull requests conflict on this file; `scripts/release.py` assembles them
under the version heading when the release is cut. `tests/test_changelog_fragments.py`
asserts that `[Unreleased]` stays empty.

## [Unreleased]

## [0.27.0] - 2026-12-11

The alpha: one operator, their agents, their repository. Pyrite 0.27 is for one person who keeps a knowledge base in a git repository and works it with their own agents, through the CLI and MCP; [KNOWN-ISSUES.md](KNOWN-ISSUES.md) describes the limits, including the multi-user, REST and web surfaces that stay experimental. This release carries security fixes: text the CLI prints for a person shows KB content inert, Pyrite reads no `.env` file, every MCP request kind and every REST route that reaches the network or starts git is rate limited, and KB registration, subscribe and fork leave nothing behind when they fail. Also new: `pyrite init -t software` prints the `AGENTS.md` block, a keyword search that misses on a tag says so, one declaration for every bounded argument, two research skills and the *A wiki in 20 minutes* tutorial.

**Upgrade notes.**
- Pyrite reads no `.env` file. If you kept `PYRITE_*` or AI provider variables in one, export them from whatever starts Pyrite (a shell profile, systemd `EnvironmentFile=`, Compose `env_file:`).
- `pyrite kb commit` defaults to JSON. Pass `--format text` (or `--format rich`) for the former human-readable output; the answer and exit codes are unchanged.
- MCP `prompts/get` and `resources/read` are charged to the client's rate limit, and the `/api/repos` and GitHub auth routes are rate limited. A client may now see `RATE_LIMITED` (MCP) or 429 (REST): honour `retry_after` / `Retry-After`.
- `pyrite repo subscribe|fork` and `pyrite-admin repo subscribe|fork` answer each refusal with its specific code (as REST does) instead of `SUBSCRIBE_FAILED` or `FORK_FAILED`; scripts that matched the generic code should match the specific one. An unknown MCP prompt name is refused with the error envelope (`OPERATION_FAILED`).
- Every deprecation that was due to leave in 0.27 keeps working and warning, and now leaves in 0.28. `pyrite init --no-examples` is deprecated and leaves in 0.28.
- `kb validate` exits 1 when a `kb.yaml` declares a reserved field name or cannot be loaded.
- A KB made with `pyrite init -t <plugin>` before this release has no `kb_type` in `kb.yaml`: add it by hand so a clone registers the right type.

Every step, in order, is in [Upgrade Pyrite](docs/upgrading.md#upgrading-from-026x-to-027).

### Added

- **Two public skills run a research queue on a Pyrite KB (#1665).** `kb-research-worker` works one ticket into a KB with sources (claim, research, write, verify, close, follow up) and never commits; `kb-research-conductor` runs several workers per tick, then syncs, validates and commits only the KB and the queue. Its `loop.sh` repeats the tick within a tick cap, a time cap, a per-tick budget and a stop file, and stops on an empty queue or a tick that closes nothing.

- A new tutorial, [A wiki in 20 minutes, at AI speed](docs/tutorials/a-wiki-in-20-minutes.md): install from the release tag, clone the demo collection, edit a file by hand, start a knowledge base for Ward Cunningham, track its research as tickets in a `research-queue`, and work one ticket by hand with the commands of the `kb-research-worker` skill's tick, from Pick to Report in its order (its Orient step is the `orient` and `qa checkers` run earlier on the page). CI and `scripts/release.py` run every step that needs no model except two: the install line, which the runner skips because the package is already installed, and the clone of Pyrite for the skills, for which the runner stands in with the checkout under test. Fixtures stand in for the agent steps (#1666).

`pyrite init -t software` prints the `AGENTS.md` project-memory block (rendered with the KB's name and directory) and links `docs/agent-instructions.md` without writing to `AGENTS.md`, and includes `agent_instructions` (`docs_path`, `docs_url`, `block`) in structured output (#1867).

Bounded arguments have one declaration: `pyrite/arguments.py` declares a range, choice set, format, length or item count once as an `Arg`, with any per-surface value in the same entry, and the CLI (`typer_bounds`), REST (`query_bounds`, `choice_type`) and MCP (`Arg.json_schema()`) derive their own validation from it. Search `limit` is the first argument declared this way; its accepted values are unchanged on every surface. `pyrite.arguments` is alpha plugin-facing API (ADR-0040) (#2046).

- **A keyword search that misses on a tag says so (#2055).** When a keyword search finds nothing, has no tag filter, and the whole query (trimmed, any case) is a tag in the KBs the caller may read, the response carries `tag_matches` (`[{tag, kb, count}]`) and a `hint` naming the listing that finds those entries: `pyrite list-entries -k <kb> --tag <tag>` on the CLI (also printed under "No results found."), `kb_list_entries` on MCP, `GET /api/entries?kb=&tag=` on REST. The web search page links to the entries list filtered by that tag.

### Changed

`kb validate` now exits 1 when a kb.yaml declares a reserved name under `fields:`, and lists it under `ignored_declarations`. It also exits 1, naming that KB, when a KB's kb.yaml cannot be loaded or read (`KB_CONFIG_INVALID`, `KB_UNREADABLE`, `OUTSIDE_KB_ROOT`); the other KBs are still reported (on dev such a KB reported `all_valid: true`). The service `set_schema` and `add_type` (and MCP `kb_manage`) refuse a reserved name under `fields:` before writing. `qa validate` reports it as `ignored_declaration`. (#1756, carries #1769)

The 0.27 docs say what this release does and does not do (#1897). `KNOWN-ISSUES.md` is headed for 0.27, drops the fixed `init --template software` line, folds the "release-tag install has no web UI" line into one line saying the web UI and `pyrite serve` are experimental in 0.27 and a release-tag install has no built frontend (with the build command), moves the `before_save` hook line from #955 (closed) to #730, and names the limits 0.27 leaves open, each with its issue (#670, #639, #1288, #1776, #688, #1515). The web UI and `pyrite serve` are marked experimental in 0.27 on every page that mentions them, and the REST API is marked experimental in 0.27 on its reference page and in the README. The #1515 line says the write and admin tiers list about 100 tools and each tier gains its plugins' tools for that tier. The journalism-investigation notice now names 0.29 as the release of the alpha plugin/API contract. The MCP `kb_get` and `kb_read_body` descriptions of `kb_name` say an id held by more than one readable KB is refused as `AMBIGUOUS` with `candidate_kbs`, instead of promising to search every KB (#941). The kb skill's commands match what they do on this release. `kb/designs/alpha-supported-surface.md` now says Approved in its body, as its frontmatter does. The README links the agentic-development tutorial and points to demo.pyrite.wiki for the public demo.

`pyrite kb commit` now uses JSON by default, and no longer emits the deprecation warning introduced in 0.26.5. Pass `--format text` (or `--format rich`) for the previous human-readable output. The commit answer and exit codes are unchanged.

- **`content_hash` stale-write guard is now documented for REST and MCP integrators (#1985).** `docs/rest-api.md` and `docs/agent-write-path.md` say to carry the `content_hash` from a read with an update, `kb_get` names it as the value for `kb_update`, and `docs/json-contracts.md` gains the `Update conflict guard` section the `VALIDATION_FAILED` row already referenced.

RemovalState is now typed as its two exact shapes, so a `state[0]` check narrows the rest (#1996). No behaviour change.

- Run the real URL check in the `qa check-urls` tests of `tests/test_qa_commands_run.py` and `tests/test_json_stdout.py`, patching only the HTTP request (#1999).

Seed a real task entry in the REST tests of `tests/test_fields_single_entry.py` instead of patching `KBService.get_entry` (#1999).

Use the real `make_client` fixture in `tests/test_collection_views.py` instead of overriding `get_db` and `get_config` (#2001).

Move `tests/test_search_mode_validation.py` off `load_config` patching onto `tests._world.build_world` (#2004).

Use `build_world` real config in `tests/test_search_query_length_cap.py` instead of patching `load_config` (#2004).

Move `tests/test_link_bulk_create.py` off `load_config` patching onto `tests._world.build_world` (#2005).

Move `tests/test_link_commands.py` off `load_config` patching onto `tests._world.build_world` (#2005).

Move `tests/test_link_mode_validation.py` off `load_config` patching onto `tests._world.build_world` (#2005).

Move `tests/test_link_suggest.py` off `load_config` patching onto `tests._world.build_world` (#2005).

Use `build_world` real config in `tests/test_task_cli_create_title.py` instead of patching `load_config` (#2006).

Use `build_world` real config in `tests/test_task_cli_get.py` instead of patching `load_config` (#2006).

Use the `cli_world` real config in `tests/test_task_list_priority.py` instead of patching `load_config` (#2006).

Move `tests/test_index_health_exit_code.py` off `load_config` monkeypatching onto `tests._world.build_world` (#2007).

Move `tests/test_cli_update_field_parsing.py` off `load_config` monkeypatching onto `tests._world.build_world` (#2007).

Move `tests/test_frontmatter_yaml11_safe.py` off `load_config` monkeypatching onto `tests._world.build_world` (#2007).

Use the real `make_client` fixture in `tests/test_settings.py` instead of overriding `get_db` and `get_config` (#2008).

Drop the shadowing `rest_api_env` override in `tests/test_formats.py` so tests use the real `conftest` `rest_api_env` fixture (#2009).

Use the real `make_client` fixture in `tests/test_graph_centrality.py` instead of overriding `get_db`, `get_config`, and `get_index_mgr` (#2009).

Use the real `make_client` fixture in `tests/test_plugin_endpoints.py` instead of overriding `get_db`, `get_config`, and `get_index_mgr` (#2009).

Drive real undeclared-type validation in `tests/test_kb_bulk_create_description.py` instead of patching `kb_service.build_entry` (#2010).

Move `extensions/journalism-investigation/tests/test_cli.py` off `load_config` monkeypatching onto `tests._world.build_world` with real on-disk config loading (#2012).

Move `extensions/journalism-investigation/tests/test_qa_report.py` off `load_config` monkeypatching onto `tests._world.build_world` with real on-disk config loading (#2012).

Move `extensions/journalism-investigation/tests/test_search_query_length_cap.py` off `load_config` monkeypatching onto `tests._world.build_world` with real on-disk config loading (#2012).

Document in `kb/standards/testing-standards.md` that `tests/test_production_wiring_guard.py` refuses new `load_config` patches and new tests should use `build_world` or `cli_world` (#2040).

Move `pyrite mcp-setup` report and troubleshooting details from `docs/getting-started.md` to `docs/mcp-setup.md` so the getting-started guide stays concise (#2056).

- **A lint failure is now the first red thing on a pull request (#2071).** CI runs `ruff check` and `ruff format --check` in their own `lint` job, which installs only ruff at the version `uv.lock` pins, and the test shards wait for it instead of running 15-26 minutes after a format error. New `scripts/pr-preflight` runs the same lint, the changelog-fragment check, the golden checks and a Python 3.11 compatibility scan on your changed files in about a minute, and prints the fix command for each failure.

- **The shrink-only guard lists no longer pin their own length (#2087).** `scripts/check_ratchets_only_shrink.py` already refuses a new row over the pull request's range, so two PRs that remove different rows no longer collide in the merge queue on a shared `*_SIZE` line. Each guard still compares every listed row's count against the tree.

Tests under scripts/test-affected: the pre-push hook no longer runs the full suite when a change touches `conftest.py` or config: it runs collection, the core set and the selection and leaves the rest to CI; a merge of `dev` is judged by the branch's own change; Postgres tests skip when no server answers (#2166).

- MCP `kb_manage` schema refusals now carry their own `error_code`: a duplicate
  `add_type`, a reserved field name (`add_type`/`set_schema`) and a `remove_type`
  of a type that is not declared answer `VALIDATION_FAILED`, and a registered KB
  whose folder is gone answers `KB_NOT_FOUND`. Where a caller used to see
  `OPERATION_FAILED`, that code stays in `legacy_error_code` until its
  removal in 0.28.
  `SchemaService.remove_type` raises `ValidationError` instead of returning an
  error dict, and the CLI's dead `"error" in result` branch is gone (#2227).

Every deprecation or compatibility bridge that was due to leave in 0.27 now leaves in 0.28 (maintainer decision, 2026-12-08). Each one keeps working and keeps warning through 0.27; nothing is removed and no behaviour changes. The warnings, code comments and docs now name 0.28 (#2259):

- MCP `legacy_error_code` (use `error_code`), and the MCP code transitions table in `docs/json-contracts.md`: 0.28.
- The search `distance` key, kept beside `similarity`: 0.28.
- `pyrite task status` (use `task get`): the warning now says it is removed in 0.28.
- `pyrite export --format` / `-f`, a hidden alias for `--target`: the warning now says 0.28.
- `-f` as `--format` on the `task` commands: the warning now says 0.28.
- The deprecated `orient` guidance keys (`schema.guidelines`, `schema.goals`, `schema.evaluation_rubric`, the per-type `ai_instructions`, `guidelines`, `goals`, `evaluation_rubric`, and top-level `guidelines`): 0.28.

Use `build_world` real config in `tests/test_cli_create_type_guard.py` instead of patching `load_config`.

Use `build_world` real config in `tests/test_frontmatter_body_cli.py` instead of patching `load_config`.

- *Pyrite in 20 minutes* now focuses on asking Pyrite about itself and links
  to *A wiki in 20 minutes, at AI speed* for building and researching a
  knowledge base (#2015).

Use `build_world` in `tests/test_llm_usage_endpoints.py` instead of overriding `get_db`.

Use `build_world` in `tests/test_wikilink_resolve_kb.py` instead of overriding `get_db` and `get_config`.

### Deprecated

- **`pyrite init --no-examples` is deprecated and will be removed in 0.28 (#2048).** The flag never selected anything: `init` creates no example entries. It is still accepted, warns on stderr, and the `--help` text says so. Remove it from scripts; no replacement is needed.

### Fixed

- A corrupt index now answers `STORAGE_ERROR` with the `pyrite index build` advice from code that reads it through the raw SQLite connection: the software-kb, social and encyclopedia commands and tools, `pyrite worktree`, the index worker and user lookups. They used to fail with a bare database error and no advice. Locks and query errors keep their current behaviour (#1222).

- `scripts/release.py` now requires a green `smoke` run on the release commit
  as well as `gate`. `smoke` runs only after the merge to `dev`, so a commit it
  failed on could be tagged, as 0.26.2 was. Wait for the push to `dev` to
  finish, or pass a longer `--wait-ci`. An explicit `--require-check` still
  replaces the default (#1454).

- `pyrite schema migrate` no longer rewrites a file whose migrated result its type's loader would refuse (a plugin migration that leaves a non-numeric `rank`, or a `metadata:` that is not a mapping). That file keeps its bytes and is listed under `errors` with its KB-relative path and the loader's refusal, it is not counted as migrated, and the other files still migrate. `--dry-run` reports the same refusal, so it predicts the real run. Error rows now name the file by its KB-relative path, not an absolute one. A file that already did not load before the migration (for example `metadata: abc`) is now refused too, where it used to be stamped and left broken (#1852, #1463).

- `pyrite task list --dispatchable` (and the REST and MCP task listings) no longer offer an open task when the operating system will not say whether its file is still there, for example a folder Pyrite cannot search. The task is left out with the reason `unreadable`; it was listed as claimable, and the claim then failed. The listing still succeeds and its counts still add up (#1741).

- `index sync --confirm` now agrees on every surface (#1747): the confirm `outcome` is computed once in `pyrite/services/index_confirm.py` from the rows AND the sync's unreadable folders and files for the KB, so a folder or file the sync could not reach, that no name pointed at, makes the MCP and REST `outcome` `partial` as it already made the CLI exit 3; and a whitespace-only KB name with a confirm is refused before any sync as `VALIDATION_FAILED` on the CLI, MCP and REST (CLI exit 1, REST 422). MCP and REST also use `VALIDATION_FAILED` for an empty KB name, while the CLI treats an empty `-k ""` like an omitted `-k`: `USAGE_ERROR`, exit 2.

`pyrite kb discover --add` on a fresh clone now leaves a committed software KB registered as `software` and indexed (#1861). `pyrite init` writes the plugin's `kb_type` into `kb.yaml` (a KB made before this needs `kb_type` added by hand; see docs/upgrading.md); `discover --add` indexes each KB it registers and reports `entries_indexed` per KB, or `indexing_error` with `pyrite index sync -k <kb>` on stderr and exit code 3. A `pyrite sw` list that finds nothing on a KB it read whose index is behind its files keeps printing `[]` and adds a stderr warning naming `pyrite index sync`, as `pyrite search` does; a KB with no files adds no warning.

- A `--format rich` table squeezed every column but the first into blank cells behind a long id when stdout was piped or captured: Rich fell back to 80 columns (or sized to stdin/stderr). When the output stream is not a terminal and `COLUMNS` is unset, `cli_console()` now widens well past any real table's width so the table sizes to its content instead. Interactive terminal sizing and an explicit `COLUMNS` are unchanged. The same widened console also means a `--fields` projection (`search`, `get`, `list-entries`, `batch-read`, `recent`, `task list`) renders its table rather than the narrow stacked `field: value` layout when stdout is piped and `COLUMNS` is unset (#1866).

Validate `--direction` on `pyrite investigation money-flow` and `--format` on `pyrite investigation export` with exit code 2 on unknown values, and declare the `direction` enum on the `investigation_money_flow` MCP tool schema (#1977).

Narrow `leaked_frontmatter_line()` exception handling from broad `Exception` to `(FrontmatterError, ValueError)` so unexpected runtime errors propagate (#2011).

Narrow `parse_datetime()` exception handling from broad `Exception` to `ValueError` so unexpected runtime errors are not silently swallowed (#2011).

- **`pyrite task list --status` refuses an unknown status (#2018).** Any value was accepted, so a typo or a wrong case (`--status OPEN`) listed nothing and exited 0. A value outside the eight task statuses (`open`, `claimed`, `in_progress`, `blocked`, `review`, `done`, `failed`, `cancelled`) now exits 2 with `USAGE_ERROR`, naming `--status` and the statuses it accepts, as the MCP tool already did. A task file hand-edited to a status outside that set can no longer be listed with `-s <that status>`.

- **`pyrite search --from` / `--to` refuse a value that is not a date (#2019).** Any string was accepted and compared to entry dates as text, so `--from bogus` answered "nothing matched" and `--to bogus` returned entries it should have excluded, both with exit 0. A value that is not a calendar date written `YYYY-MM-DD` (for example `03/04/2026`, `2026` or `2026-13-45`) is now a usage error (exit 2, `USAGE_ERROR`) naming the option, before any search runs, including with `--batch`.

- **`pyrite init` refuses a name already registered to another path (#2052).** It used to write the new directory and `kb.yaml`, answer `status: created`, and skip registration, so every later `-k` command read the other KB. It now exits 1 with `CONFLICT` before writing anything; a repeated `init` on the same path still answers `status: exists`.

Report undeclared KB argument names (such as `kb` on `kb_orient`) in `ignored_arguments` on MCP read tools instead of silently accepting them (#2053).

- `kb commit` on a KB outside a git repository answers `NOT_A_GIT_REPO` with a `suggestion` naming `git init` and the KB on the CLI, REST and MCP (the CLI also names the path; REST and MCP never do), instead of `INTERNAL_ERROR`, `COMMIT_FAILED` and `OPERATION_FAILED`. The per-user worktree refusal for the same cause now carries the same code. (#2054)

- `kb push` on a KB outside a git repository answers `NOT_A_GIT_REPO` with a `suggestion` naming `git init` and the KB on the CLI, REST and MCP (the CLI also names the path; REST and MCP never do), the same refusal `kb commit` gives, instead of `ERROR`, `PUSH_FAILED` and `OPERATION_FAILED`. MCP keeps `legacy_error_code` `OPERATION_FAILED` until 0.28. (#2098)

- **`pyrite timeline` and `pyrite-read timeline` refuse a `--from` / `--to` that is not a date (#2101).** Any string was accepted and compared to entry dates as text, so `--from bogus` answered "No timeline events found." and `--to bogus` returned an event it should have excluded, both with exit 0. A value that is not a calendar date written `YYYY-MM-DD` (for example `03/04/2026`, `2026` or `2026-13-45`) is now a usage error (exit 2, `USAGE_ERROR` under `--format json`) naming the option, before the query runs. Same rule as `pyrite search` (#2019).

Validate `--from`/`--to` on `pyrite investigation timeline`, `sources` and `money-flow` as a real calendar date (`YYYY-MM-DD`): a value like `bogus` or `03/04/2026` is now a usage error (exit 2) naming the option, instead of filtering the dates as text and answering wrongly with exit 0 (#2102).

- `pyrite update --unset updated_at` (and MCP `kb_update` or REST update with `unset: ["updated_at"]`, or a `Set` of `updated_at` through `apply_operations`) no longer gets a fresh `updated_at` written back. An update that names `updated_at` in any operation keeps what was asked, so the file holds it; an update that does not name it still bumps it as before (#2132).

- The indexer no longer drops a link as a self-link when only its id matches the source entry's. A link `[[notes:intro]]`, a `references: ["notes:intro"]` entry or a `![[notes:intro]]` transclusion inside `docs:intro` names a different entry in another KB, and is now indexed, so backlinks, the graph and link health see it. A link is a self-link only when both the id and the KB it resolves to are the source's (#2133).

A SQLite index migration now runs its statements and records its schema version in one transaction, so a migration that fails part-way leaves the schema and version as they were; `executescript` committed each statement as it ran (#2134).

- **`IndexWorker` no longer retains finished background threads for the life of the process (#2137).** Completed sync and rebuild threads are now pruned under the worker lock on each submit and after `wait_for_idle()`.

- `pyrite extension init` now scaffolds a plugin that contributes what it generates. The plugin declares `capabilities` (schema, storage, surface, context), so the registry no longer skips its entry types, preset and validators. Scaffolded entry classes subclass `Entry`, and `preset.py` is valid Python when `--types` is given (it had a stray `}}`). A new test scaffolds with zero, one and two types, registers the plugin with a `PluginRegistry` and finds the types, preset and validator through the registry's aggregators (#2138).

Serialize `EmbeddingWorker` raw SQLite queries and per-row commits through `ConnectionMixin._raw_cursor()` under `_raw_lock`, preventing concurrent `enqueue()` / `get_status()` / `process_batch()` calls from colliding on the shared connection (#2144).

`/mcp` now builds every tier's server on the app's database, so the tiers leave one connection pool and the plugin context names the database the calls use (#2146).

`GET /api/plugins` listed each plugin tool once per tier it is served at (a read tool three times), and `GET /api/plugins/{name}` labelled every tool `admin`. Both now read `PluginRegistry.mcp_tools_by_tier()`: each tool appears once, labelled with the lowest tier that exposes it (#2147). Thanks to @pkray2012, whose #2161 covered the single-plugin case first.

- The encyclopedia example's `wiki_protect` and `wiki_assess_quality` tools now write `protection_level` and `quality` to the article through `KBService` and answer with the stored value. They used to answer `protected: true` / `assessed: true` and write nothing. A missing entry, an invalid value, or a quality the article does not qualify for (for example GA without three sources) is an error and changes nothing. `protection_level` stays a recorded field that nothing enforces (#2148).

- The overlay backend's `count_entries` now equals `len(list_entries(...))` for the same arguments, including `include_archived`, `status` and `min_importance` (the two lookups it made were filtered differently). Deleting an entry that exists in main now records a tombstone in the change set's own database (an `overlay_tombstone` table, created on first use), so the entry no longer comes back in `get`, `get_entries`, list, search, backlink or count reads, and writing it again clears the tombstone. Methods that a `WorktreeDB` answers from main (for example `get_orphans`, `get_most_linked`, `search_by_tag`, `search_by_date_range` and `get_tags_as_dicts`) are unchanged and do not apply the tombstone filter. The merge pages through both halves instead of capping each at 10000 rows (#2150).

`--tags` on `pyrite create`, `pyrite update` and `pyrite task create` no longer writes an empty-string tag for an empty item: a doubled comma, a trailing comma, a blank item or an empty value is dropped instead (#2183).

`pyrite create` and `pyrite update` now refuse a title that is only whitespace (spaces, tabs) the way they already refused an empty title, with the same `VALIDATION_FAILED` row (`title is required` on create, `Entry must have a title` on update) (#2184).

`pyrite qa validate` now reports `missing_title` for an entry whose title is only whitespace (spaces, a tab or a newline), in the whole-KB run and with `-e`, as it already did for an empty title (#2192).

- Indexed search reports an empty or whitespace-only query as `QUERY_SYNTAX` with a hint to provide at least one search term (#2193).

`pyrite kb discover` now reports `"already_registered": true` for a KB this machine registered with an earlier `discover --add` or `kb add` (#2204). Before, it read only `config.yaml` and answered false for a KB the index already held. The agentic-development tutorial's teammate-clone step now gives the clone its own `PYRITE_DATA_DIR`, as well as `HOME` and `PYRITE_CONFIG_DIR`, so the clone does not open the first machine's config and index.

- Web AI chat: stopping an answer before its first token, or asking a new question while one is still waiting, no longer leaves an empty assistant bubble on screen or sends it to the model as an empty reply in the next request's history. (#2228)

- An `append` or `remove` mapping whose field name is not a string is now
  refused with "field names must be strings" instead of "must be non-empty
  strings". The empty-name case has its own message one branch below, so the
  old wording described a fault that could not reach it (#2241).

- **`pyrite kb discover --add` skips a discovered KB whose name is not plain
  (#2244).** A `kb.yaml`, or a folder, named such as `My Notes` is left
  unregistered and named on stderr with the rule; its row carries
  `registration_error` in `--format json`, and the run carries on with the KBs
  it can register.
- **`pyrite kb add` refuses a KB name that is not a plain name (#2244).**
  A new registration through the CLI, `POST /api/kbs` or the MCP
  `kb_registry_add` tool now refuses a blank name, a name holding a path
  separator (such as `a/b` or `..`), a name starting with `-` and a name
  longer than 64 characters. The rule is the one ephemeral and subscribed KBs
  already follow: 1-64 letters, digits, `-` or `_`, starting with a letter or
  digit. `kb add` without `--name` uses the directory's name, so a directory
  such as `My Notes` is now refused with a hint to pass `--name`. KBs already
  written by hand in `config.yaml` are untouched; only new registrations are
  checked.

- Journalism-investigation: `investigation_network` on a missing entry and `investigation_evidence_chain` on a missing claim now answer with `error_code: ENTRY_NOT_FOUND`, and `investigation_start` with a blank or whitespace-only title answers with `error_code: VALIDATION_FAILED` (also on the CLI: `pyrite investigation start --title "" --json`). Each answer also gains a `suggestion`; the `error` text is unchanged (#2277).

- REST `POST /api/kbs/{kb}/publish` on a KB whose folder is not in a git repository now answers `400` with `error_code` `NOT_A_GIT_REPO` and a `hint` naming `git init`, the code `kb commit` and `kb push` already answer for the same refusal, instead of an uncoded `{"success": false, "error": "Not a git repository"}`. A client matching on `error_code` can now tell this refusal from any other `success: false` (#2282).

- **Each `failed_links` record from `pyrite task create --link` now carries an `error_code` (#2286).** MCP `task_create` returns the same code, so a caller reading `--format json` can tell a missing target (`ENTRY_NOT_FOUND`) from a refused input (`VALIDATION_FAILED`) without parsing the English in `error`.

- `zettel_graph` now carries `error_code` on its two refusals (#2288): a bad
  `depth` is `VALIDATION_FAILED` and a missing entry is `ENTRY_NOT_FOUND`,
  so an MCP caller can branch on the code instead of parsing English. The
  `error` text and a successful graph answer are unchanged.

- `pyrite links bulk-create` now puts `error_code: ENTRY_NOT_FOUND` on a spec
  whose source entry does not exist, so a `--format json` caller can tell it
  from a refused relation (`VALIDATION_FAILED`) or a missing `target_kb`
  (`KB_NOT_FOUND`) without parsing English (#2290). The `error` text, `status`,
  counts and exit code are unchanged.

- `sw_epic_detail`, `sw_check_ready` and `sw_context_for_item` now give an `error_code` with their refusals: `ENTRY_NOT_FOUND` for a missing item, and `VALIDATION_FAILED` when `sw_epic_detail` is given an item that is not an epic. They used to answer with an `error` message only, so an agent had to parse English. The messages are unchanged (#2292).

`sw_context_for_item` and `sw_review_queue` no longer answer as if an item had no reviews when the review read fails: a failed read now raises, so a damaged index surfaces instead of reporting `reviews: []` / `rework_count: 0` (#2293).

- **`pyrite qa validate --severity` and `pyrite ci --severity` refuse an unknown severity (#2301).** Any value was accepted and quietly read as a default, so a typo or a different case (`--severity bogus`, `-s ERROR`) answered a different question and exited as if it had succeeded: `qa validate` reported every issue, as for `info`, and `ci` judged as for `warning`. A value other than `error`, `warning` or `info`, an empty one included, now exits 2 with `USAGE_ERROR` naming `--severity` and the accepted values, before any validation runs. The three values, and the defaults when `--severity` is left out (no filter for `qa validate`, `warning` for `ci`), give the same results as before. MCP `kb_qa_validate` declares its `severity` values from the same place; they are unchanged.

- Refuse an unknown `--sort` or `--group-by` value on `pyrite sw backlog` as a usage error (exit 2) that names the accepted values, where it used to fall back to the priority-sorted, ungrouped list (#2302).

`pyrite sw context-for-item` now renders storage/index errors in the standard CLI error shape (`INTERNAL`, non-zero exit) instead of exiting with a raw traceback (#2313).

- `pyrite investigation bulk-edges` and `pyrite investigation ftm-import` now refuse input they cannot read in the CLI error shape. Under `--json` an unparseable file, a `bulk-edges` document that is not a list of edges or `{"edges": [...]}`, and an `ftm-import` file that is not a JSON array or object (or has a line that is not JSON) print one JSON object with `error`, `error_code: "VALIDATION_FAILED"` and `retryable: false`; without `--json` they print the shared `ERROR [VALIDATION_FAILED]: ...` line. They used to print a plain `Error: ...` line in both modes. `bulk-edges` also stops catching every exception when it falls back to YAML and catches only what the YAML reader raises for bad input (YAML errors, the YAML size limit, input nested too deep, an impossible date) (#2319).

- `pyrite wiki review`, `pyrite social vote` and `pyrite export collection --bundle/--sources` refuse an unknown word before the command runs, as a usage error (exit 2, `USAGE_ERROR`) that lists the accepted words, instead of a plain refusal with exit 1 (#2321).

- `pyrite wiki quality <id> <level>` now writes the level to the article's `quality` field and prints the stored value. It used to print `Quality for <id> set to <level>` and write nothing, even for an id that does not exist. A missing id is `NOT_FOUND`, an id held by two KBs without `-k` is `AMBIGUOUS`, a quality the article does not qualify for is refused, and an unknown level is a usage error (exit 2) that lists the levels. None of these changes the file (#2322).

- **`task claim` and `task start` on a missing task now carry `error_code: "ENTRY_NOT_FOUND"` (#2332).** Both `KBService.claim_entry` and `KBService._claim_in_change_set` now include `"error_code": "ENTRY_NOT_FOUND"` alongside `"claimed": false` and `"error"` when the target entry does not exist.

- Web: AI chat streaming now routes through `ApiClient` (firing `onUnauthorized` on 401 and sending session cookies), aborts any in-flight stream on a new `send()` or `clear()`, and flushes any trailing `data:` line without a final newline when the stream ends (#2151).

- AI provider calls and knowledge-base searches in AI chat and link
  suggestions now run off the server event loop. Chat still streams tokens
  as they arrive, and health checks can respond during AI requests (#2143).
  Anthropic streaming also no longer passes a redundant `stream` argument
  to `messages.stream`.

- Web: `ApiClient` requests that pass their own headers now still send `Content-Type: application/json`; the caller's headers were replacing the merged set (#2151).

- **SQLite index migration rollbacks are atomic (#2229).** If a rollback step
  fails, its schema changes are undone and its recorded version stays intact.

- **`task claim` and `task start` decide on the task's file, not on its index row.** A row
  that had fallen behind the file (after a `git pull`, a hand edit, or an
  `index sync` that ran across a claim) said `open` for a task the file said
  was `claimed`, and a second `pyrite task claim` (CLI, MCP `task_claim`,
  REST, `task start` on every surface, and software-kb's `claim_entry`
  transitions) answered `claimed: true`
  and rewrote the file with the new assignee. A claim now reads the status and
  the assignee from the file and writes only if the file still holds them at
  the instant of the write; a refusal reports the file's status and repairs
  a row that is behind the file, never one that marks another claim in
  flight. The reverse also holds: a task released in the file is claimable
  though its row still says `claimed`, and a task file with no row yet is
  claimable instead of "not found". When the row was behind, a caller the
  holder rule refuses on the file's assignee now gets `Forbidden` rather than
  a `File update failed` payload.

- A fork request refused or failed after GitHub made the fork (`pyrite repo fork`, `pyrite-admin repo fork`, `POST /api/repos/fork`) now says that the fork exists and names it; Pyrite leaves the fork in place and never lists it among the things to remove before a retry (`left_behind` and `REGISTRATION_INCOMPLETE` cover local leftovers only). On the CLI, a refusal raised with its own code (such as a config save refused) names the fork in a warning line. When the caller's GitHub login is known, a request whose expected fork name is already registered or present in the workspace is refused before any fork is asked for.

- Web: search highlighting no longer matches inside HTML entities, so a query like `amp` no longer corrupts a snippet that contains `&` (#2151).

- Tasks with non-mapping frontmatter metadata now load and stay editable without changing the authored value. QA and unrelated writes warn for every entry type, and the index still reads non-task entries and their top-level references when metadata is not a mapping ([#1332](https://github.com/pyrite-wiki/pyrite/issues/1332)).

- Report each task’s priority, not its importance, in `task_subtree`.

- Timeline results omit entries with empty dates and expose the entry type and effective status in CLI, MCP, and REST output. Both Rich CLI tables show the type and status. (#1505)

- **`pyrite update --append/--remove` reports the argument that needs fixing (#2222).** An empty field name now gets a specific error, and a pair without `=` is attributed to the flag that received it.

- Web: when a session expires mid-use (a 401 clears the signed-in user), the page now goes to the login page instead of stopping on "Redirecting to login..." (#2149).

### Security

- Text the CLI prints for a person (rich output, markdown, plain tables, error and summary lines) shows every control character from KB content as a visible escape such as `\x1b`, whether or not stdout is a terminal, and the listing, reading and result lines print Rich markup in content literally. Content is data, never terminal instructions. `--format json`, `yaml` and `csv` output is unchanged.
- `pyrite readme` printed to stdout, `pyrite get --format markdown` and `pyrite ids missing --format text` now show these escapes too; for a byte-faithful copy of a README, write it with `pyrite readme -o FILE`.

- Schema-warning lines after `create`, `update`, `import` and task writes print a warning's values, field values included, with Rich markup as written and control characters shown as visible escapes. The rich error line, a usage error's stderr line, csv's stderr notes, `pyrite-read tags --format markdown` and `pyrite investigation export --format markdown` on stdout show control characters as visible escapes too, none dropped. `pyrite investigation export` in json (the default) on stdout is the document as serialised, with every control character and non-ASCII character written as a JSON escape (`\u` for most), as every other `--format json` output; a file written with `-o` is unchanged. `--format json`, `yaml` and `csv` output is otherwise unchanged.

- **A KB registration that fails after its checks leaves the operator's folder as it was.**
  `pyrite kb add`, `pyrite kb create`, REST `POST /api/kbs` and MCP `kb_registry_add` remove what the registration created before they answer, whichever step failed: the `kb.yaml`, preset folders and templates it wrote, the folder it made to hold the KB and any it made above it, and its registry row. Only what the registration itself created is removed: never a file or folder that was already there or that another writer made meanwhile, even with the same bytes. A file is removed only while its bytes are still the ones written, and a folder only while it is empty, so anything changed since stays. `kb.yaml` is written last, so the next registration applies the preset in full.
  These refusals of a registration carry the same code on the CLI, REST and MCP: `PATH_EXISTS` where a folder the preset makes is not a folder (a file, a link to or through a file, a link loop), `OUTSIDE_KB_ROOT` for a link out of the KB's folder at a path the preset writes, `KB_UNREADABLE` for a preset path the operating system will not look up, and `CONFLICT` (retryable) for a write that met a change made while it ran.

- **Every MCP request kind passes through one dispatch seam.** `prompts/get` and `resources/read` are charged to the same per-client rate limit as tool calls (one bucket per client), and run with the same acting context, so text quoting a KB's files is shown only to a caller who reads that KB. The registry listings (`tools/list`, `prompts/list`, `resources/list`, `resources/templates/list`) pass through the seam uncharged. The ADR-0034 body bounds now hold for prompts and resources as for the matching tools: `pyrite://kbs/{name}/entries` spends the per-response body budget as `kb_list_entries` does, `pyrite://entries/{id}`, `pyrite://kbs/{name}/entries/{id}` and the `summarize_entry` prompt chunk the body as `kb_get` does, and `find_connections` fills one response budget as `kb_batch_read` does. A truncated body carries the `body_truncated` marker; continue it with `kb_read_body`. No operator action is needed; a client that reads resources heavily may now see `RATE_LIMITED` and should honour `retry_after`. The charge comes first: a `tools/call` naming an unknown tool, a tool above the server's tier, an undeclared argument to a write tool, or arguments its input schema refuses is charged before it is refused (the input-schema refusal keeps the SDK's text), and so is a `prompts/get` with an unknown name. Two answers change: an unknown prompt name is now refused with the error envelope (`data.error_code` `OPERATION_FAILED`, message `Unknown prompt: <name>`) instead of a bare JSON-RPC error message; and the checks that run before a tool, prompt or resource handler now run under the caller's acting context, so a refusal they raise is worded for that caller.

- **Every REST route that reaches the network or starts git is rate limited.**
  The `/api/repos` routes are limited per principal: subscribe, fork, sync and
  pull request at 5 a minute, the GitHub repository listing at 10, unsubscribe
  at 30, and the repository reads at 100; `/auth/github/callback` (10) and
  `/auth/github/status` (30) per client. An over-limit request gets 429 with
  `Retry-After` and starts no git or GitHub work. A test fails for any new
  route registered without a limit.

- **Pyrite reads no `.env` file.** Operator settings (`PYRITE_*` variables) come
  only from the operator's environment, the trusted config directory or
  explicit flags. If you kept `PYRITE_*` (or AI provider) variables in a
  `.env`, export them from whatever starts Pyrite instead: a shell profile,
  systemd `EnvironmentFile=`, or Compose `env_file:`.

- Registering a KB with a preset (`pyrite kb add --type`, `pyrite kb create --type`, `POST /api/kbs`, MCP `kb_registry_add`) writes nothing into the folder when the preset is refused because a file stands where it makes a folder. When a file already stands where the preset puts a folder (one of its type folders, or `_templates`), the registration is refused before anything is written: no `kb.yaml`, no folders, no templates and no registry row. The refusal is `PATH_EXISTS` on the CLI, REST (409) and MCP alike, and its message names the KB-relative path. Remove or rename the file and register again.

- **`pyrite repo subscribe` and `pyrite repo fork` (and the REST subscribe and fork endpoints) register a clone all or nothing.**
  Registering the cloned repository either completes or leaves the config file, the KB registry, the repository table, the index and the workspace exactly as they were, and the caller gets an error. Registration never modifies or deletes a repository row it did not create: a repository name already registered is refused with `REPO_NAME_CONFLICT` and the clone is removed.

- **A subscribe or fork that fails leaves nothing it created behind, and says so when it cannot.**
  `pyrite repo subscribe`, `pyrite repo fork`, `pyrite-admin repo subscribe` and `pyrite-admin repo fork`, and REST `POST /api/repos/subscribe` and `POST /api/repos/fork` form one unit from the first folder they make in the workspace to their answer. A failure at any step, before or after the repository name is claimed (reading the clone's KBs or head commit, an index error while claiming the name, a clone that raises, linking the fork to its upstream, adding the `upstream` remote), removes the clone, the workspace folders the call made above it, its repository row, its workspace row, its KB registry and index rows, and its config entries. A fork registers with its `upstream` remote or not at all, and with its upstream link when the upstream repository is registered locally (otherwise without the link).
  When a step of that removal itself fails, the answer is `REGISTRATION_INCOMPLETE` (not retryable), naming by repository, KB and `owner/repo` (never a server path) what remains: in the CLI's message, and in REST's `detail.left_behind`. It is never a plain refusal while a repository row still claims the name.
  `pyrite repo subscribe|fork` and `pyrite-admin repo subscribe|fork` answer each refusal with the same code as REST, no longer the generic `SUBSCRIBE_FAILED` or `FORK_FAILED`: `REPO_NAME_CONFLICT`, `KB_NAME_CONFLICT`, `INVALID_KB_NAME`, `PATH_EXISTS`, `INVALID_REQUEST`, `REMOTE_NOT_ALLOWED`, `REMOTE_REDIRECTED`, `REPO_NOT_FOUND`, `AUTH_REQUIRED`, `BRANCH_NOT_FOUND`, `CLONE_FAILED`, `CLONE_TIMEOUT`, `REMOTE_ADD_FAILED` (fork) or `REGISTRATION_INCOMPLETE`. `SUBSCRIBE_FAILED` and `FORK_FAILED` remain for a refusal with no more specific code. Scripts that matched the generic code on these commands match the specific one.
  REST `POST /api/repos/subscribe` and `POST /api/repos/fork` add the codes `REGISTRATION_INCOMPLETE` and `REMOTE_ADD_FAILED` to their public set and the field `detail.left_behind`; a fork whose `upstream` remote cannot be added is refused (`REMOTE_ADD_FAILED`) and leaves nothing registered.
  `pyrite-admin repo subscribe` reports its outcome, a subscription or a refusal with its code, instead of failing with a `KeyError`.
  The caller's own user row is identity, not part of the registration: an identified call may create or refresh it whatever the outcome.

## [0.26.5] - 2026-12-01

A security release, with the public fixes of the last two weeks. A network caller (REST, MCP over HTTP) is told no server filesystem path and gets Pyrite's own classification of a git outcome, never git's output. A commit Pyrite makes holds only the KB's own content and says what it left out. Every write and removal of a task file meets the holder rule. Export writes stay inside the folder you chose, the entry version route answers only recorded versions, git hosts are compared in one ASCII form, and the `/auth` routes decide who the caller is through the same resolver as `/api`, `/mcp` and `/ws`. Also new: `pyrite task start`, `task park`, `task list --dispatchable`, `pyrite search --batch` and REST task finish.

**Upgrade notes.**
- The deprecations scheduled for 0.27 still work in 0.26.5 and still warn: `pyrite export --format`/`-f` (use `--target`), `-f` as `--format` on the `task` commands, `pyrite task status` (use `task get`), the search `distance` key (read `similarity`), MCP `legacy_error_code` (match `error_code`) and the old mixed guidance keys in `orient`. They leave in 0.27. `pyrite sw standards`, `db.conn`, `FRONTMATTER_ALIASES` and the global `git_identity` fallback for network commits now leave in 0.28.
- `pyrite kb commit` (and MCP `kb_commit`, REST commit and publish, a worktree submission) commits only the KB; links out of the KB, absolute-target links and hard-linked files are left uncommitted and listed in `skipped`. Commit `paths` are KB-relative literal names, not patterns.
- `pyrite kb commit` keeps text as its default output in 0.26.5, with a deprecation warning on stderr: 0.27 makes JSON the default. Pass `--format json` for the commit answer, or `--format rich` to keep text and silence the warning. It may exit `3` (committed, a change left out) or `1` (changes left out, nothing committed) where it exited `0`. A worktree submission that would leave a change out is refused and commits nothing.
- A network caller gets an entry's `file_path` as its KB-relative path, and no KB `path`. Python code that embeds Pyrite and binds nothing is treated as a network caller; bind `pyrite.services.acting.local_process(True)` for absolute paths.
- A git host, `git_allowed_hosts` entry, `git_credentials` host or `url_prefixes` entry with a non-ASCII character stops the configuration from loading: write hosts in ASCII (`xn--` for an internationalised name) and prefix paths in plain ASCII.
- `GET /api/entries/{id}/versions/{hash}` answers 404 for any id that is not one of the entry's recorded versions; `INVALID_REF` (400) now means only "not hex".
- Only the task's holder (or the operator) can complete, park, reassign or remove it; anyone else is refused with `FORBIDDEN`. A task nothing holds can be cancelled, parked or removed by any caller who may write the KB.
- Markdown links to entry files are links now: run `pyrite index sync` once after upgrading; `pyrite links check` may newly exit 1.
- Creating a workflow-typed entry (such as a `task`) in a status other than its initial one is refused.
- REST git operations on a read-only KB answer `403` `KB_READ_ONLY`.

- An update carrying a stale `content_hash` is refused with `CONFLICT` and the file is left as it is; a `content_hash` that is not 64 lowercase hex characters is refused with `VALIDATION_FAILED`. `content_hash` is never written into frontmatter: a `content_hash:` key an older release wrote there is refused as managed by every update, so delete that line by hand (#1900).
- `pyrite search --mode <unknown>` answers in the standard error shape (`VALIDATION_FAILED`, exit 1) on every format, without the old `error_type`, `query`, `count` and `results` keys; match on `error_code` (#1969).
- `pyrite social top --period` other than `week`, `month` or `all` is a usage error (exit 2) (#1978).

Every step, in order, is in [Upgrade Pyrite](docs/upgrading.md#upgrading-from-0264-to-0265).

### Added

- **`pyrite task start` claims and starts a task in one write; `pyrite task finish --walk`
  walks it to done in one write (#1685).** `task start <id> -k <kb> -a <who>` moves an open
  task to `in_progress` through `claimed`, decided by the same compare-and-set as `task claim`:
  of two concurrent starts one wins, and the loser exits 1 with `claimed: false` and
  `current_status`, as a lost claim does. A task the same assignee already claimed moves on to
  `in_progress`, only while that assignee still holds it: a claim someone else took meanwhile is
  refused, naming them, and kept. The result carries the task with its body and `parent: {id, title, body}`.
  `task finish <id> -k <kb> --by <holder> [--walk] [--reason R]` moves a held task to `done`: with
  `--walk` through every intermediate state of the task workflow (claimed → in_progress → done, blocked →
  in_progress → done), without it only a direct edge, and the refusal names the path. Both
  record one `status_change_log` item per edge, each judged by the task workflow; the
  transition table is unchanged. Finish requires the caller to hold the task; operators have
  an explicit override (`--operator-override`, MCP `operator_override: true`), recorded on
  each item as `by: operator`, `override: true`. A caller who does not hold the task, or no
  caller, is refused (`FORBIDDEN`) and nothing is written. Finish is guarded on the CLI and
  MCP; REST has no finish route yet (see #1745). Edges are
  judged by the workflow every update uses: a KB's declared task `state_machine`, else the
  core table. A start whose file write is refused puts the index row back as it was,
  holder included; a plain `task claim`'s rollback is unchanged. MCP adds `task_start`
  and `task_finish` (write tier); REST adds `POST /api/tasks/{id}/start`.

- **`pyrite task list --dispatchable` lists the tasks a worker can take now (#1686).**
  Open tasks with no assignee, no `parked_awaiting` reason, every dependency resolved and no
  children, highest priority first, then oldest. The JSON adds `counts` (tasks per reason left
  out) and `excluded` (each open task left out, with its reason: `empty_status`, `orphaned`,
  `has_children`, `assigned`, `parked`, `blocked` or `unreadable`). For a caller who may claim,
  every task it lists is one `task claim` accepts now. `--fields id,priority` projects each
  row, as on search (`id` and `kb_name` are always kept; an unknown name is named on stderr). MCP `task_list` takes
  `dispatchable` and `fields`, and REST `GET /api/tasks` takes `?dispatchable=true&fields=...`;
  all three give the same answer.
  Without the new options `task list` returns what it did before.

`pyrite task create` and `pyrite task update` take `--body-file <path>` (`-` reads stdin) and `--stdin`, and `task update` takes `--body`. Two body sources are a usage error (exit 2); a `--body-file` that is missing or a directory is refused as every input file is (exit 1, `NOT_FOUND` / `VALIDATION_FAILED`). A file or stdin text that opens with frontmatter is refused (`VALIDATION_FAILED`) with a pointer to `pyrite create -t task --body-file`. (#1687)

- **A first-class park for tasks: `pyrite task park` / `task unpark`, with a kind and a recheck
  date (#1688).** `task park <id> -k <kb> --reason R [--kind person|external]
  [--retest-after YYYY-MM-DD]` records why a task waits, who must act and when to look again,
  in two new optional fields of the core `task` type (`park_kind`, `retest_after`) beside
  `parked_awaiting`; the status never changes, and `task unpark` removes the three keys. One
  predicate decides a task's park state (`none`, `parked`, `due`, `person`) from those fields
  and today's date, and every view reads it: `task list --dispatchable` leaves a parked task
  out until its date, then lists an open one with `recheck: true` and every other live one
  (in progress, claimed, blocked) under the new `due_rechecks`; a `person` park never returns
  to agents. `task list --parked/--unparked` (MCP `task_list` `parked`, REST
  `GET /tasks?parked=`) filters by it. MCP adds `task_park` and `task_unpark` (write tier).
  Park and unpark follow the holder rule `task finish` follows: a task another caller holds
  is refused (`FORBIDDEN`) unless the caller is its holder (`--by`; MCP `by` or the signed-in
  account) or the operator passes the explicit override (`--operator-override`; MCP
  `operator_override: true`); a task no one holds may be parked by anyone. Parking a task
  that is `done` or `cancelled` is refused and writes nothing; such a task can still be
  unparked. REST has no park route.
  `qa validate` reports an unknown `park_kind`, a `retest_after` that is not a date and a date
  with no reason (rule `task_park`). A whitespace-only `parked_awaiting` now reads as no reason
  on every `task list` path.

- `pyrite index sync -k <kb> --confirm <id-or-path> ...` syncs, then says for each named entry whether it is indexed and searchable: one row per name with a `status` (`indexed`, `not_indexed`, `not_found`, `malformed`, `duplicate`, `skipped`), its schema findings, and its embedding state (`embedded`, `queued`, `unavailable`; never waited on). It exits 0 when every named entry is confirmed and 3 when any is not, a schema error on a named entry included. A path relative to the KB's folder confirms a file with no `id:`; `--confirm` alone confirms every entry the sync added or changed, reporting schema findings without failing. MCP `kb_index_sync` takes `confirm: [names]` and REST `POST /api/index/sync` takes `confirm` (with `wait=true` and the new `kb`); network answers follow index health's shape (#1552). A blank name names nothing, on every surface. `--confirm` with `--background` is refused. The keyword lookup reads the first 1,000 results for the id and then the title; past that a real entry reads `not_indexed` (#1691).
- The sync result (`IndexManager.sync_incremental`, `reconcile_kb`, and `pyrite index sync --format json`) lists the entries it changed under a new `changed` key, `{kb, id, path, change}` (#1691).

- **`pyrite search --batch queries.json` runs many searches in one process (#1692).**
  The file (`-` for stdin) is a JSON list of `{"query", "kb", "type", "mode", "limit",
  "fields", "status", "tag"}` objects, at most 50; the command-line options are the
  defaults. The answer is `{"count": N, "searches": [...]}` in input order, each slot
  what a single `pyrite search` prints for the same arguments, with one config load,
  one index and one embedding-model load. A refused query (syntax, length, unknown KB,
  unknown key) fills its own slot with the error shape and does not fail the others:
  exit 3 if some were refused, 1 if all. `--expand` and `--files` cannot be combined
  with `--batch`. CLI only.

- **REST `POST /api/tasks/{task_id}/finish` finishes a held task with the same rules as
  CLI `task finish` and MCP `task_finish` (#1745).** Delegates directly to
  `TaskService.finish_task` beside `/claim` and `/start`, accepting `?kb=<kb>` and JSON
  body `{walk?, reason?, by?, operator_override?}`. Enforces the holder rule (a signed-in
  caller acts as themselves; a non-holder is refused with 403 `FORBIDDEN` and nothing is
  written) and the explicit operator override (`operator_override: true`, recorded as
  `by: "operator", override: true`), walks the declared workflow to `done` with evidence,
  returns the same answer shape as CLI/MCP, and answers holder-rule and task
  validation refusals with the canonical REST error shape; the KB write-tier refusal keeps the
  existing guard answer. Guarded via the migrated ADR-0037 `authorize(Action.KB_WRITE, KB)`
  dependency so `REST_NOT_YET_MIGRATED_SIZE` does not grow.

Every search response (CLI `--format json`, MCP `kb_search`, REST `GET /api/search`) carries `searched`, the entry parts the legs that ran read, taken from the backend that ran the search, and never more than were read: on SQLite every FTS column (narrowed to the columns an FTS5 column filter such as `title:hawk`, `"title":`, `{a b}:` or `- title:` leaves, nested filters intersecting; a query it cannot follow lists none), on Postgres title, summary and body; `[]` when no leg ran; and for a semantic-only search `body_prefix` with `body_prefix_chars`, because the vectors hold only the start of a body. `body_prefix_chars` is the character cut: the model's token window may cut sooner. Tags and declared field values are not indexed yet, so a miss on one is not an absence (#1757).

- **CI now runs the Postgres backend tests (#1766).** A dedicated `postgres` job in `ci.yml` starts a Postgres service container, sets `PYRITE_TEST_PG_URL`, and runs `tests/backends/` (the Postgres test modules and the backend conformance suite) on Python 3.12. A Postgres schema or migration change (`ensure_schema`, mark-for-reread) is now exercised by CI instead of being judged by reading; previously those tests were deselected with the experimental surface in the gating matrix and tolerated by the experimental job's ratchet.

Every search response that carries `body_prefix_chars` (a semantic-only search, on the CLI `--format json`, MCP `kb_search` and REST `GET /api/search`) now also carries `body_truncated_by_model: true` when the embedding model's token window cut the body of an entry the response returns before that many characters, so the number is stated as the upper bound it is. The flag is derived at response time from each returned entry as it reads now, so it is true only of the entries returned. The flag was chosen over reporting the characters the model actually read because that number differs per entry: title and summary take a different share of the window for each. The flag's absence claims nothing either way (#1785).

- `sw new-adr` accepts `--body-file` and `--stdin` for decision text, section flags (`--context`, `--decision`, `--consequences`), and comma-separated `--deciders`. MCP `sw_create_adr` accepts optional `body` and shares the unified ADR body builder; an ADR created over MCP with no sections now receives the `# ADR-NNNN: title` heading and full-sentence placeholders instead of a bare `TODO` (#1862).

### Changed

- `sw new-adr` accepts comma-separated `--tags` and prints the created entry ID (for example, `adr-0001`) for use with `get` and `update`. The MCP `sw_create_adr` tool also accepts an optional array of tags (#1518).

- In a bulk create, import, or dry run, paths taken by earlier items in the batch are compared ignoring letter case and Unicode normalisation (and trailing dots or spaces Windows drops) on every disk. On a case-sensitive disk (Linux), two entries in the same batch whose paths differ only in letter case (`Abc` and `abc`) now step the second entry to `-2` (or refuse a colliding `file_pattern` name) rather than writing two files that would collide when cloned on a case-insensitive disk (macOS or Windows). Dry run and real write agree on all platforms. Separate creates are unchanged: on a case-sensitive disk they still write both names. (#1623)

- A cancelled child no longer counts toward its parent's completion. A task with children and a non-terminal own status is complete by its children only when at least one child is `done` and every other child is `done` or `cancelled`. A parent whose remaining children are all cancelled (one cancelled child included) now keeps its own status: it stays in `task list --status open`, every status filter matches it as open, and it can be claimed. A grandparent follows the same rule. No file is rewritten. A KB that cancelled a parent's last child on purpose, to close the parent, now closes the parent itself: `pyrite task update <parent> -k <kb> --status cancelled`, or claim it and walk it to `done`. The `open` to `done` shortcut stays for a parent complete by its children, so it no longer applies to a parent whose children are all cancelled (#1683).

Creating an entry of a type with a workflow or state machine (such as `task`) in any status other than its initial state (`open`) is now refused on every create surface (`pyrite create`, body-file frontmatter, MCP `kb_create`, and REST). The refusal message directs callers to `task claim` or `task update --status`. Ingest paths (`add`, `import`, and `sync`) are exempt and record the file's status as given.

- `pyrite index sync` honours `PYRITE_FORMAT` and takes `--format` (`json`, `yaml`, `rich`) like every command on the outcome contract: with `PYRITE_FORMAT=json` or `--format json` it prints the sync result, and any refusal, as JSON with an `outcome` key, where it printed text before. With no format asked for, it answers as before: its text, counts, refusals and exit codes are unchanged, except that a storage fault's JSON error shape now also carries the `outcome` key every refusal on the outcome contract carries (additive) (#1691).

- A declared `number` whose file spelling is not the number's own `repr` now reads as text on MCP, REST and the CLI, where it used to read as a JSON number. `7.50`, `1.5e10` and `.5` come back as the spelling the current YAML loader reproduces (`"7.50"`, `"1.5e10"`, `".5"`). A spelling that loader reproduces and whose text is the number's own `repr` (`7`, `2.5`, `7.0`) still reads as a JSON number. The loader does not keep every source spelling: a file's `1_000.5` is stored and read as `01000.5`. An index built before this upgrade keeps the old JSON number for a file whose bytes have not changed, so a single read (it parses the file) can disagree with list and search (they return the stored row) until the rows are rewritten. After upgrading, run `pyrite index build`. `pyrite index sync` re-reads only a file whose stat moved, or whose content hash changed when `--verify` is set, so it leaves an unchanged file's old row until that file is next edited. (#1697)

- **An update that only respells a number is reported unchanged (#1704).**
  One comparison now decides whether an update changes a value, for the
  write itself and for the `unchanged` report alike, where the two used
  to disagree. A number in another spelling is the same value: sending
  `5` or `5.0` over a file's `importance: 5.0` is reported unchanged and
  the file is left untouched, on MCP `kb_update`, REST `PUT`/`PATCH` and
  CLI `update -f`. The file also keeps its own wording: a file holding
  `importance: high`, which reads back as `5`, echoed with `5.0` over
  MCP or REST `PUT` is reported unchanged and still says `high`, instead
  of being rewritten to `importance: 5`. An accepted importance is still
  stored as an int when the update actually changes the value (#1588).

- A KB's declared task state machine (`types.task.state_machine` in `kb.yaml`: strict with its own transition table, or relaxed with `enforce_transitions: false` and `require_reason_on_transition`) now applies to every update of a task in that KB, on `pyrite task update`, `pyrite update`, MCP and REST, and on `task claim` and `task reset`, which write through the same update. Before, those writes were always judged by the core task table, so a relaxed KB refused `open -> done` with a reason and a strict KB's own table was never consulted. Consequences to know: `open -> claimed` is exempt from `require_reason_on_transition`, so `task claim` (which passes no reason) keeps working in a relaxed reasons-required KB, and so does a plain `task update --status claimed` from `open`, which is the same edge; every other move there still needs its reason; the declared machine applies to any type whose kb.yaml declares a `state_machine` and whose entry class carries a `status`, not only `task`; and in a KB whose declared machine omits a status already in use, a strict table leaves a task in that status with no way out (no declared edge leaves it), and a relaxed machine refuses a move to that status but lets a task in it move to a declared one. A KB that declares no state machine is unchanged (#1709).

- A Markdown link from an entry body to an entry file in the same KB (`[text](other.md)`, `[text](../folder/other.md#heading)`, angle form, title, `%20`, reference-style; `[text](other)` when `other.md` exists) is now a link row with relation `markdown_link` (inverse `markdown_linked_by`), so `backlinks`, the graph, `links check`, `index health` and QA see it like a wikilink. The row names the entry indexed at that path now, whatever order files are written in: an id change with the file kept is followed, and a moved or deleted target makes it broken. URLs, images, links in code, self-links, root-relative or absolute paths, paths that leave the KB and paths the index walk does not list (`README.md`, `_templates/`, hidden folders) are not links; a listed `.md` file that is not indexed as an entry gives a broken link, and a link spelled in another case than the file is broken. The index schema moves to v30 (`link.target_path`), and its first open (SQLite's migration, or Postgres's startup when the column is new) marks every entry to be read once, so the first `pyrite index sync` after upgrading reads every file and reports nothing changed. After that sync, `backlinks` and the graph may grow, and `pyrite links check` may newly exit 1: an in-KB `.md` link with nothing at its path is a broken link (#1723).

- **`task list --dispatchable` resolves a `kb:id` dependency in the KB it names (#1739).**
  A dependency on a task in another KB, written with that KB's full name or its shortname,
  is resolved by that task's status when the caller may read that KB; done or cancelled makes
  the dependent dispatchable. A KB the caller may not read answers as a KB that does not
  exist: the task stays `blocked`. The local CLI reads every registered KB, so an operator
  with cross-KB dependencies now sees tasks dispatchable that were `blocked` before. MCP
  `task_list` and REST `GET /api/tasks` resolve only in the KBs the caller may read.

- A declared-boolean MCP argument sent as the string `"false"` no longer reads as true. The dispatcher normalises every declared-boolean argument once, before the tool runs: JSON `true`/`false` pass, the strings `"true"`/`"false"` (stripped, any case) become a bool, `null` is treated as absent so the argument's default applies, and any other value (`0`, `1`, `"yes"`, a list) answers `INVALID_PARAMETER` naming the argument. Plugin tools are covered by the same dispatcher rule (#1744).

- A credential that does not verify now gets 401 where it used to be served as anonymous: with `anonymous_tier` set, a wrong, empty, expired or revoked API key (`X-API-Key`, `Authorization: Bearer`, or `?api_key` on REST and the live-update socket) or session cookie is refused on REST, `/mcp` and the live-update socket instead of silently getting the anonymous visitor's access. Only a request with no credential is anonymous. A wrong key next to a valid cookie is refused too. REST now accepts `Authorization: Bearer` carrying an API key or a session token, as `/mcp` and the live-update socket do. Two accepted behaviour changes: a request that carries a Bearer token together with `X-API-Key` is judged by the Bearer token alone (it is read first on REST, `/mcp` and the live-update socket, which share one resolver), so a deployment whose proxy adds its own Bearer token while clients send `X-API-Key` is now refused; and two Pyrite instances on one host share the `pyrite_session` cookie name (browsers do not separate cookies by port), so signing in to one can clear the other's session cookie: the other instance refuses it with 401 and, on REST, clears it, signing the user out there. (#1754)

- MCP no longer drops an argument key a tool does not declare without saying so. A write tool refuses the call before writing, with `VALIDATION_FAILED`. The refusal names each unknown key, suggests a near miss (`task_create` `due` -> `due_date`) and lists the accepted keys. A read tool runs the call and lists the undeclared keys in the result's `ignored_arguments`. A write tool also refuses a KB argument it does not declare (such as `kb` on `sw_claim`, which writes to `kb_name`), except the `kb_registry_*` tools, which declare none. `kb_create` and `kb_update` still take a type's own fields at the top level, and nested maps (`metadata`, `fields`) are unchanged (#1758).

- An entry's `links` in a single-entry read (CLI `get --format json`, REST `GET /api/entries/{id}`, MCP `kb_get`) now say when a Markdown link is broken: an item for a Markdown link to an entry file carries `target_path` and `broken: true|false`, so a broken link whose path text equals another entry's id no longer reads as a link to that entry (#1765).

Pytest now refuses to run when Pyrite or an extension imports from a different checkout.

- MCP `tools/list` now says which tools refuse undeclared argument keys (#1758): every checked tool's `inputSchema` publishes `"additionalProperties": false`, and the free-form tools (`kb_create`, `kb_update`) publish `true`, so a client can tell a closed tool from an open one before calling it (#1779).

- `pyrite create` and `pyrite update` given more than one body source (`--body`, `--body-file`, `--stdin`) now refuse with a usage error (exit 2) naming the sources given, before anything is written. They used to silently write one of them (stdin, then the file, then `--body`) and drop the rest. `task create` and `task update` already refused; the entry commands now share their check. One source behaves exactly as before (#1780).

The Postgres backend no longer builds the HNSW index on `entry.embedding`. Since #1401 semantic search on Postgres has been an exact nearest-neighbour scan that never used the index, which was still maintained on every write. An existing database drops the index at its next start (alembic revision 013, run by the startup schema upgrade); a new database never creates it. Semantic search answers are unchanged (exact), and writes are cheaper. SQLite is unaffected. (#1822)

- The plugin contract and the plugin-writing guide now state that a loader must accept a mapping of only `type`, `id` and `title`, the base keys a partial read probes first. A test checks every in-tree plugin type against that rule. Loader behavior is unchanged. (#1855)

- **REST git operations now answer `403` `KB_READ_ONLY` (`retryable: false`) through the central handler for a read-only KB (#1950).** `POST /api/kbs/{kb}/commit`, `POST /api/kbs/{kb}/push`, and `POST /api/kbs/{kb}/publish` delegate `KBReadOnlyError` to the central handler instead of raising route-local HTTPExceptions or reporting `PUBLISH_FAILED`. Work originated in #1945 by @DhyaanKanoja11 and #1949 by @markramm.

- `kb_batch_suggest` and `kb_discover_neighbors` read `include_empty` only through the dispatcher's boolean normaliser (#1788); no change to argument names, schemas, error codes or answers (#1960).

- Every write MCP tool declares the ADR-0034 transport markers (`body_truncated`, `body_length`, `body_offset`, `body_chunk_size`) with their types, so a client echoing a truncated read back sends typed values instead of strings (#1966).

- `pyrite search --mode <unknown>` now refuses in the standard error shape on every format (#1969): `error_code: VALIDATION_FAILED`, `retryable: false`, exit 1, and `--format yaml` prints the shape as YAML instead of JSON. The error no longer carries the ad-hoc keys `error_type`, `query`, `count` or `results`. `--format rich` is unchanged.

- A commit Pyrite makes (`pyrite kb commit`, MCP `kb_commit`, REST commit and publish, a worktree submission) holds only the KB's own content: changes under the KB's folder that are regular files, deletions or in-KB links with a relative target. The repository's index outside the KB stays as you left it, staged or not, and the answer's `files` are KB-relative. Links out of the KB, links with an absolute target and hard-linked files stay uncommitted and are listed in a new `skipped` field, which the CLI prints with each reason. Commit `paths` are KB-relative names, not patterns: a glob such as `*.md` commits nothing and is listed as `no_change`, an absolute path is refused with `OUTSIDE_KB_ROOT` (pass it relative to the KB), and so is a path that leaves the KB; `.` and `./` name the whole KB. A worktree submission is not recorded while the KB holds a change that cannot be committed, and the refusal names each one; a repository mid-merge or mid-rebase is not committed into. In a KB that is a folder of a larger repository, commit the rest with `git` (see docs/upgrading.md).

- A commit's outcome reads as data from `pyrite kb commit`, REST and MCP commit, and a worktree submission (publish does not yet report the changes it leaves out). `pyrite kb commit` is on the outcome contract: with `--format json` (or `PYRITE_FORMAT=json`) it prints the same commit answer REST and MCP give (`success`, `files`, `skipped`) plus `outcome`, and its exit code follows what happened: `0` when every change was committed or there was nothing to commit, `3` when a commit was made and a change was left out, `1` when changes were left out and nothing could be committed, and `1` with the error shape (`OUTSIDE_KB_ROOT`, `COMMIT_FAILED`) when the commit was refused or failed. Before, it exited `0` whenever changes were left out. A path given with `-p` that names no change counts as left out (`no_change`), so `pyrite kb commit -p <unchanged file>` alone exits `1`.
- A worktree submission holds every change of the KB or nothing. When any change would be left out it is refused before anything is staged: nothing is committed, and the user's branch, its index and its work tree stay as they were (before, the other changes were committed and the submission refused). The submission is decided by the commit's own judgement of the KB's changes, so a change whose name git quotes (non-ASCII, a quote, a tab) is committed rather than missed, and a listing git cannot give is a failure rather than a clean tree. The refusal names each `path (reason)` with advice true for that reason, and REST answers it, like a submission for a KB no longer configured, with `400` in the standard error shape (a user with no worktree: `NOT_FOUND`).
- A nested repository named in commit `paths` is reported once; a commit path containing a NUL byte is refused (`OUTSIDE_KB_ROOT`) with a message that says so. The MCP `kb_commit` `paths` description says the names are KB-relative and literal.

- `pyrite kb commit`, REST and MCP commit and a worktree submission never answer done while a change they judged part of the KB stays uncommitted. A tracked folder replaced by a file or a link that is itself not committed (git ignores it, it is left out, or it is not named in `paths`) leaves the deletion of each tracked name under it uncommitted; each such name is now reported in `skipped` with reason `folder_replaced` from `pyrite kb commit`, REST and MCP commit, and a worktree submission is refused with nothing written. A nested repository is reported by its own name with reason `nested_repository`, once, also when `paths` names a path inside it. A worktree submission refused for changes left out carries them as data, `skipped` (`[{path, reason}]`), beside its message. REST and MCP answer a commit that failed (git could not list, stage or commit the changes) with `error_code` `COMMIT_FAILED`, so it is told apart from nothing to commit, which carries no `error_code`.

CONTRIBUTING now says how to refresh the MCP input-schema snapshots, which the characterization regenerate command does not cover, and lists what a public-interface change updates in the same PR (tool description and schema, the other surfaces, json-contracts, goldens, changelog).

CONTRIBUTING's test-stage table names the Python each CI stage runs: 3.12 on a pull request (all three when test infrastructure changes), 3.13 in the merge queue, and 3.11 and 3.12 at the push to `dev` after a verified queue run (all three without one); ADR-0032 says the same (#1811).

AGENTS.md now has a short "Before you change a public surface" list (full suite before pushing, no one-step removals, removals and design choices are the maintainer's, stop at protected tests, update every place an interface is described), and CONTRIBUTING documents how a public option is removed: a release that warns, then a release that removes.

- Every write to a task file meets the holder rule. A caller who does not hold a task cannot complete it, set or clear its park, or reassign it through any update: CLI `update -f` and `task update`, MCP `kb_update` and `task_update`, REST `PATCH` and `PUT /api/entries/{id}`, and the task commands. The refusal is `FORBIDDEN`. A task nothing holds can be cancelled or parked by any caller who may write the KB. The operator (the local CLI, stdio MCP, an operator key, auth off) is not held to the rule; a signed-in account, an admin included, is not the operator. See `docs/tasks.md`, "The holder rule holds on every write path".

The pyrite-dev skill now carries the public-surface rules (no one-step removals, removals are the maintainer's call, update every place an interface is described, stop at a protected test), lists instances before coding an "every/all" property, stops on a red baseline, requires checked references in proposals, and says when to run the full suite before pushing.

- The minimum supported Python is now 3.11.5 (was 3.11.0), because the `soupsieve` release that fixes its open advisories needs Python 3.11.5 or newer; on 3.11.0 to 3.11.4, upgrade Python.

- REST entry writes to a read-only KB now return `KB_READ_ONLY` with `retryable: false`; the legacy `READ_ONLY` response is removed from these routes.

- `docs/tasks.md` now names who catches a stale task holder in a KB whose writes land in a change set (`landing: review`): an admin reviewing the change set in the merge queue. Merging or rejecting a change set takes the admin role, and the merge does not judge task changes again by the holder rule. Earlier wording called this "the operator's review", but a signed-in admin is not the operator.

- The getting-started guide now shows how to share a knowledge base, export a Quartz site and prepare a NotebookLM bundle. The site export help lists the frontmatter it keeps (#1285).

- Removing a task file meets the holder rule, the same rule as cancelling it. While a task names an assignee (a done or cancelled task that still names one included), only its holder or the operator can remove it through CLI `delete`, MCP `kb_delete`, REST `DELETE /api/entries/{id}` or a delete on a `landing: review` KB; a task nothing holds can be removed by any caller who may write the KB. The rule is judged on every file the removal would delete before the first goes, and the bytes removed are the bytes judged: the files are compared and removed as one write under the momentary write lock, and a file that changed in between makes the delete `CONFLICT` (retryable). A lock held too long is the retryable storage refusal and an unusable lock directory the storage refusal, as for an update. A refusal before the first file is removed (the holder rule's `FORBIDDEN`, `CONFLICT`, a lock refusal) leaves every file and the index row in place; an OS error on the unlink of a later file can leave a multi-file removal partial, answered as the non-retryable storage refusal (`STORAGE_ERROR`) with the index row kept. See `docs/tasks.md`, "The holder rule holds on every write path".

- **A first-party extension command typed without the extension now names an install line that works without a clone (#1457).** `pyrite sw adrs` still refuses with exit 2, `USAGE_ERROR` and `No such command 'sw'.`; only the suggestion changes, from `pyrite has: <commands>. Try 'pyrite --help' for help.` to `Install it with 'pip install "pyrite-software-kb @ git+https://github.com/pyrite-wiki/pyrite@v<version>#subdirectory=extensions/software-kb"', or from a clone 'pip install -e extensions/software-kb'.`, pinned to the running Pyrite's version. The same holds for `zettel`, `wiki`, `social` and `investigation`. `pyrite init -t software` prints the same line on stderr when the software-kb extension is not installed, and the README and getting-started give the no-clone line beside the clone one.

### Deprecated

- **Text as the default output of `pyrite kb commit` is deprecated; 0.27 makes JSON the default.** In 0.26.5 `kb commit` with no `--format` and no `PYRITE_FORMAT` still prints text, and prints a deprecation warning on stderr naming 0.27. Pass `--format json` to get the commit answer now, or `--format rich` to keep text.

- **Re-dated `pyrite sw standards`, `db.conn`, `FRONTMATTER_ALIASES`, and the global `git_identity` fallback for network commits to 0.28 (#1901).** `pyrite sw standards` now emits a runtime deprecation warning on stderr naming `0.28.0`; `db.conn`, `FRONTMATTER_ALIASES`, and `git_identity` warnings and documentation also name `0.28` (`0.28.0`) as the removal release.

### Removed

- Removed the unused backend and `PyriteDB` methods `get_all_backlinks_for_kb`, `get_all_outlinks_for_kb` and `get_all_sources_for_kb` (#1434). The bulk link rows no longer matched the documented per-entry results. Callers should use the existing per-entry readers (`get_backlinks`, `get_outlinks`, or entry reads with sources) instead; link reads retain their explicit `readable_kbs` scope.

- Remove dead `TaskService` writers `unblock_dependents` and `aggregate_evidence_to_parent`, which have no callers on any surface and wrote entries other than the target entry (#1847).

The root `.env.example` and the example YAML config at the repository root are gone: no setting read them (they held upstream variable names and a stale model id). `docs/configuration.md` is the reference for `PYRITE_*` settings and the config file.

- **The retired `pyrite.ink` deploy template (`deploy/ink/`) is removed**, and `deploy/journalists/update.sh` now pulls and redeploys the journalists compose stack (`deploy/journalists/docker-compose.yml`) instead of `deploy/selfhost`'s. The release script's post-tag checklist no longer prints deploy commands for the retired `ink` and `cascade` deployments.

### Fixed

- `pyrite rename --dry-run` shows the entry's retained KB-relative path and reports `renamed: false` in JSON (#1271).

Semantic search on the Postgres backend no longer loses matching entries behind its vector index. With a selective filter (an entry type, a tag, a KB), the planner could serve the search from the HNSW index, which looks at only the 40 nearest embeddings before filtering. The result then came back empty or short, depending on table statistics, without saying it was capped. The search is now an exact nearest-neighbour scan over every row the filters admit, and rows at equal distance come back in a fixed order. (#1401)

- `pyrite init --template <name>` now registers the new KB with the plugin's KB type when an installed plugin supplies that template and declares a KB type of the same name (`software`, `zettelkasten`, `encyclopedia`, `social`, `journalism-investigation`, `known-entities`), so its validators, save hooks and `orient` block run, as for the same files added with `pyrite kb add <path> --type <type>`. Before, every such KB was registered `generic`. Built-in templates, `--schema-file` and an already-registered name behave as before. A KB made by `init` before this change stays `generic`: run `pyrite config` to find the registry `config.yaml`, change that KB's `kb_type:` to the plugin's type, and its files are untouched. (`pyrite kb remove` does not work for it, because `init` registered it in `config.yaml`.) Thanks to @swastiktawate (#1405, #1408).

- **`task checkpoint --confidence 0` is now recorded (#1406).** `--confidence 0` (and MCP `confidence: 0`) was reported in the response but not written, so the task kept the previous checkpoint's confidence. An omitted confidence now returns `null` instead of `0.0` and adds no Confidence line; the task's earlier confidence is left untouched.

- **`pyrite orient --recent` refuses a negative value** instead of listing every entry in the KB (SQLite reads `LIMIT -1` as "no limit"). A negative `--recent` is now a usage error (exit 2), the way `--offset -1` already is; the same refusal reaches REST (`422`) and MCP (`VALIDATION_FAILED`); the published MCP schema for `kb_orient` now declares `recent_limit` with `minimum: 0`.

- `pyrite-read timeline` now refuses `--min-importance` outside 1-10 and `--limit` outside 1-500 with a usage error (exit 2), the same bounds as `pyrite timeline` and the REST timeline; a negative `--limit` used to drop the last event (#1412).

- `pyrite tags` and `pyrite-read tags` apply `--prefix` before `--limit`
  (#1417). Prefixes follow SQL `LIKE` semantics. `_` and `%` are wildcards,
  and SQLite matches ASCII letters without regard to case.
- When no tags match, both commands emit an empty `tags` list and `count: 0`
  in JSON and YAML, or an empty CSV stream (#1417).

- **`pyrite-read` now shows the local operator's error details (#1460).** `pyrite-read`
  now binds `local_process(True)` and `acting_as(OPERATOR)` in its root callback,
  matching `pyrite` and `pyrite-admin`. Messages built with `outside_text` no longer
  fall back to "the server log has the details" for local reads.

- A KB-level `guidelines:` written as a string in `kb.yaml` no longer breaks the schema export: MCP `kb_schema` answered `INTERNAL` and `orient` returned `"schema": {}`. The string is now one guideline, under `general`; a list or a number is left out with a logged warning that names the key (#1498).

- Keyword search's OR-relaxed retry no longer counts lowercase stop words as a hit: a query whose only overlap with an entry was "is" or "the" now reports `keyword_match: none` instead of `some_terms`. Capitalised acronyms such as IT and US are still searched. The `kb_search` description now states that keyword search reads titles and bodies only, and that `tag` is the filter for tags (#1509).

- `pyrite collections query --limit` now rejects values outside 1–1000 with a usage error before opening a KB, including zero, which was previously ignored (#1557).

- `pyrite task list --priority` now refuses a value outside 1-10 with a usage error (exit 2, `USAGE_ERROR`), like `task create` and `task update` already do, instead of answering an empty list that read as "no tasks have that priority". A task file with a hand-written priority outside 1-10 can no longer be filtered for; `pyrite qa validate` reports such a file (#1559).

- Reject zero and negative `--limit` values in `pyrite social newest` and `pyrite social top` (#1561).

- **`pyrite investigation` options declare valid numeric ranges (#1562).**
  Numeric CLI options across `pyrite investigation` subcommands now declare their
  ranges and refuse out-of-range values as usage errors (exit 2) before executing:
  `--min-importance` (0 to 10), `--limit` (minimum 1), `ownership --depth` (minimum 1),
  `money-flow --hops` (minimum 1), `qa --stale-days` (minimum 0), and `dedup --threshold`
  (0.0 to 1.0).

`pyrite investigation qa --stale-days N` and the `stale_days` argument of the MCP tool `investigation_qa_report` now do something: the report gains `claims.stale_unverified`, the number of unverified claims whose `updated_at` is more than N days old (a missing or unparseable `updated_at` counts as stale, as in `pyrite qa stale`). A non-zero count adds a warning, and the table output prints it. Before, both accepted the value and ignored it.

- A KB stored under a dot-folder (or with a dot-prefixed name) now discovers and lists its collections and reports correct file counts for `kb health` and `kb validate`, rather than treating parts above the KB root as hidden; a `__collection.yaml` under `_templates` (any letter case) is no longer indexed, counted, or seen by `ids pin` (its row is retired at the next sync), and `kb health` `file_count` and `kb validate` counts no longer include `README.md`, `_templates`, or links to another entry file (#1575).

- **`pyrite collections list` on a KB with no collections prints the empty envelope in JSON and YAML (#1577).** It used to print the sentence "No collections found." in every format, so a script parsing the default JSON output failed on a successful, empty answer. JSON is `{"collections": [], "total": 0}`; YAML is `collections: []` / `total: 0`. `--format rich` still prints the sentence.

- `scripts/release.py` stops, before anything is written, when the README install tag, `pyrite-mcp`'s version, its `pyrite @ git+...@v<tag>` dependency or `pyrite-mcp/README.md`'s install tags disagree with the requested version, and names each file; a test keeps them equal to `pyproject.toml`'s version, so Pyrite and `pyrite-mcp` carry one version. Carries #1449 by @lyshuen (#1436, #1582).

- A `kb.yaml` whose `types` block, a type definition, or a type's `fields` or `endpoints` block is a scalar or a list is now refused with `KB_CONFIG_INVALID` on every surface, instead of a traceback or a silently dropped type. A null block reads as absent: `types: null` declares no types, `types: {memo: }` declares `memo` with defaults, and a bare `fields:` or `endpoints:` declares none (#1591).

- **`pyrite create -k <kb> -t <type> --template` now shows the fields a create of that type in that KB would write (#1598).** The skeleton used to come from the core types only, so a `backlog_item` skeleton had none of the fields a real create writes, and a type the KB does not declare was not refused. Without `-k`, the skeleton is unchanged.

- `pyrite create -k <kb> -t <type> --template` reports the stored type in its result's `entry_type` (a mapped plugin type such as `event` in a journalism-investigation KB reports `investigation_event`), as a real create does, and is tested against a real create's frontmatter across several (KB, type) pairs and under `--allow-undeclared` (#1598).

- On a case-insensitive filesystem (macOS APFS, Windows NTFS), creating, moving, or reconciling an entry into a folder that already exists under another letter case now reports that folder's on-disk spelling in the entry's `file_path` and in the index row (#1624).

`sw migrate-standards` reports a standard whose destination name the index walk does not list as skipped, instead of stopping with a traceback (#1625).

- Batch taken paths are compared ignoring letter case and Unicode normalisation on every disk (#1623), so two items whose paths differ only in case step the second to `-2` or refuse a colliding `file_pattern` (#1659).

- Fields declared `text`, `string`, `object-ref`, `date`, or `datetime` preserve their typed string value on CLI `-f` / `--field` instead of being parsed as numbers or booleans (e.g. `version=1.10` is stored as `"1.10"` rather than `1.1`) (#1672).

- `pyrite task get` and MCP `task_status` now return the task's body text from the file on disk, with ADR-0034 truncation markers applied on MCP when exceeding the chunk default (#1681).

- A value in a field `kb.yaml` declares `object-ref` now indexes as the entry it names in four spellings: `x` and `[[x]]` give one reference to `x` in the same KB, and `other:x` and `[[other:x]]` give one reference to `x` in the KB `other` (a registered KB's full name or shortname, the check wikilinks use). Any other value, including one with a colon and no registered KB before it (`doi:10.1000-x`, `https://ex.org/x`), is the whole id in the same KB, as before. An empty `[[]]` is no reference, and a list that names one entry twice gives one reference. Before, `[[x]]` and `other:x` were stored as written, in the source KB, so they matched no entry and the reverse lookup (`get_refs_to`) missed the source. Not handled, and no worse than before: `[[x|text]]`, `[[x#h]]`, `[[x^b]]`, a prefix with uppercase letters or `_`, and an unquoted YAML `[[x]]` (YAML reads it as a nested list). Only derived index rows change: no entry file is written. After upgrading, run `pyrite index build` to repopulate the existing rows: `pyrite index sync` re-reads only files that changed, so it leaves rows already indexed as written until their file is next edited. (#1693)

Building an entry with `dataclasses.replace(entry, importance=X)` resets `_importance_given` when it disagrees with `importance`, so `validation_errors` judges the replaced attribute (#1703).

- REST and MCP sync and reindex return an `unreadable_files` count. Reindex reports files it could not read in that count and omits them from its `malformed` list (#1719, #1700).

- A folder named `*.md` whose type the OS will not give (e.g. DT_UNKNOWN) now keeps the rows under it and is reported under `unreadable_folders` (#1720). In an unsearchable folder on an untyped filesystem, real files (`*.md`, `__collection.yaml`) are also named under `unreadable_folders` as well as `unreadable_files`.

- `-f metadata.tags=...` on entry create and update is now refused as a usage error pointing at `--tags`, matching `-f tags=...`; similarly, `--append` and `--remove metadata.tags=...` with a comma outside a JSON list is refused (#1725).

- `pyrite task create` now refuses repeated `--field` keys (`VALIDATION_FAILED`, exit 2) with a hint to send several values as one JSON array, aligning with `pyrite create` and preventing silently dropping all but the last value (#1726).

- Object-ref index rows no longer vanish between writes (#1733). A write back from a read (the dedup merge) keeps the entry's `entry_ref`, `block` and `edge_endpoint` rows instead of dropping them until the next index: derived rows are replaced only by a write made from the entry's file, or one carrying the rows itself. Reads through a change-set overlay now see the refs and edge endpoints written into the diff, removals included. An edge endpoint spelled `other:x` stores the endpoint in KB `other`, by the same prefix rule as object-refs; run `pyrite index build --force` to restamp cross-KB endpoints indexed before this fix.

- **`task list --dispatchable` leaves out a task parked in its file after the last index (#1743).** The same answer is on the CLI, MCP `task_list` and REST `GET /tasks`. An index row that still says parked keeps the task out until `pyrite index sync`, even when the file no longer does.

`qa assess` no longer changes what `qa validate`, `qa status`, `qa gaps` and `export site` report: the `qa_assessment` records it writes are no longer counted as content, flagged as orphans, or exported as a `qa_assessment` folder in the site. `qa validate` `total` and `checked` now count content entries only, and `qa validate` no longer checks the `qa_assessment` records themselves (title, body, date, importance).

- `priority` is now one JSON type, an integer, from every task reader: `TaskService.get_task` returns the row shaped by the new `task_view` helper (as `get_task_detail` and `list_tasks` now read from it too), so a task whose index row holds `"8"`, a word such as `medium`, or nothing reads as the integer the task model uses on `task get`, `task list`, the create/update answers, MCP `task_status` and the REST task endpoints alike (#1759).

- Appending to a declared list field that contains a string now names a repair command that preserves the current value, on CLI, MCP and REST. A refused append leaves the file unchanged.

A refused `importance` (a scalar the rule refuses: 7.5, 0, 11, "high", NaN) is no longer shown silently. `qa validate`, for the whole KB and for one entry (`--entry`, REST, MCP), reports it as `importance_range` ("a whole number 1-10", no "rename the key" advice) from the file's own value; a mapping or list under `importance` keeps the rename advice. `get` and `search` rows carry an `entry_warnings` list on that entry (CLI, REST and MCP, whole and under `fields`), and CSV output writes a note per entry to stderr. Readers still show the legacy whole-number reading; a missing or accepted `importance` (5.0, "05") says nothing (#1761).

- Reject row-count limit and offset option values exceeding SQLite's 64-bit integer range as usage errors (#1800).

Refused `importance` warnings (`entry_warnings`) now appear on every remaining entry reader: MCP `kb_batch_read`, `kb_list_entries`, `kb_recent`, and `pyrite://kbs/{name}/entries`; REST `GET /api/entries` and `POST /api/entries/batch`; CLI `list-entries`, `batch-read`, `recent`, and `pyrite-read get`; `--format rich` and `--format markdown` (whole and under `--fields`, using frontmatter YAML comments on single-entry Markdown so `pyrite import` round-trips cleanly); and worktree overlay rows read through the owning KB's `KBFiles`. Also fixed `OverlaySearchBackend.search` to accept `kb_names` so keyword search through a `WorktreeDB` no longer raises `TypeError` (#1805).

- Pyrite now warns and ignores a custom field named `entry_warnings` in a
  `kb.yaml` type definition. Choose another field name so it cannot collide
  with the warnings Pyrite adds to get and search results (#1807).

- `pyrite task park` and MCP `task_park` now re-check the task's status during the guarded write so that a task completed or cancelled concurrently between the status check and the write is refused, leaving the file's bytes unchanged (#1817).

- Partial entry reads preserve fields a plugin loader accepts when their companion fields are present (#1856).

- OpenAPI documents when single-entry reads report load problems and omit refused columns (#1858).

- MCP `kb_recent` and `pyrite recent` now apply `since` before `limit` and answer with the list envelope (`total`, `limit`, `offset`, `has_more`): with `since`, the page holds up to `limit` entries updated at or after it and `has_more` is counted over that filtered set, so paging with `offset` (a new `kb_recent` argument and `pyrite recent --offset`) reaches every changed entry exactly once instead of silently dropping the ones past the limit (#1859).
- `total` from `pyrite list-entries`, MCP `kb_list_entries` and REST `GET /entries` now leaves out archived entries and counts one id in two KBs as two entries, matching the listings those totals describe. Callers that ask "is anything indexed?" — `pyrite search`, `pyrite index embed`, REST search's `INDEX_EMPTY` 503, and the repo-status entry counts — count archived entries too (`count_entries(include_archived=True)`), so an index holding only archived entries is no longer reported empty and rebuilt on every search. Orient and README generation keep excluding archived entries from their displayed totals (#1859, #1860).
- `kb_recent`'s `offset`/`limit` declare `minimum: 0` (and `maximum: 200` on `limit`) in the MCP schema and the envelope echoes the clamped values; the `since` scan runs to the end of the list, so a text-sorted `updated_at` with mixed UTC offsets cannot hide a newer row past an older-looking one, and listings order by `..., id, kb_name` so a tied page edge never repeats or skips a row (#1859, #1860).

- **`scripts/test-affected` selects tests reaching plugins via helpers (#1886).**
  Changes under `extensions/*/src/` now select tests that reach the plugin
  registry through imported helpers (such as `world.py` in characterization
  tests) or conftest fixtures.

- **New YAML nesting depth limit (`MAX_YAML_DEPTH = 200`) and deterministic `RecursionError` cleanup (#1899).** `pyrite.utils.yaml` now refuses YAML documents nested past `200` mapping/sequence levels iteratively during pre-load event inspection with a shallow `RecursionError` before parser recursion begins (a new file-format limit: deeper files that previously fit on the Python call stack are now refused), and `read_kb_yaml` clears any caught `RecursionError` traceback and `__context__` so no deep parser frame chain survives the read.

- **Entry updates carrying a stale `content_hash` are refused with `CONFLICT` instead of overwriting concurrent hand edits (#1900).** `KBService.update`, MCP `kb_update`, REST `PUT`/`PATCH /api/entries/{id}`, and CLI `pyrite update --content-hash` (or `-f content_hash=<sha256>`) now compare a supplied `content_hash` against the file's current bytes on disk before applying changes, leaving the file untouched when the digest no longer matches the read it came from. A non-echo `content_hash: null` or a `content_hash` value that is not 64 lowercase hex characters is refused with `VALIDATION_FAILED`, and `pyrite update -f content_hash=...`, REST `PATCH` on `field: "content_hash"`, and `metadata.content_hash` are refused or consumed as the precondition rather than writing a `content_hash:` key into frontmatter.

- `pyrite social top` now refuses a `--period` outside `week`, `month`, `all` with a usage error (exit 2); an unknown value used to print the all-time list with the bad value in the table title (#1978).

- **`pyrite collections query` prints an empty envelope instead of a sentence (#1968).** When a query page was empty, the command printed `No entries matched the query.` in every format, so a script parsing the default JSON output failed. Machine formats now print the same `{"entries": [], "total": N, "query": ...}` envelope as a non-empty answer; only `--format rich` still prints the sentence.

- **`pyrite orient` names the fields a plugin declares for a type (#232).**
  The schema block (`orient`, `kb_orient`, `kb_schema`, REST `orient` /
  `schema`, and `pyrite-admin schema`) lists each declared type's fields from
  the same merge create already uses: core, then `get_field_schemas()`, then
  `kb.yaml`. A `kb.yaml` field replaces the plugin's declaration of that
  field. software-kb publishes the select options its preset already uses, so
  a `backlog_item` lists `kind`, `status`, `priority` and `effort`. A
  plugin's fields stay on the type it named. orient now publishes `type_fields`
  for every declared type, including core types; a title-only create of a
  software-kb type writes the preset's empty fields (`kind: ""`, `effort: ""`,
  etc.). A core type the KB does not declare keeps its legacy field spellings,
  with no plugin fields added. If the plugin registry fails, the schema block
  still lists the `kb.yaml` fields. `pyrite kb schema show` is unchanged: it
  prints the KB's `kb.yaml` as written.

- **Postgres startup no longer hides an existing instance behind a new, empty one (#718).** When the connection's own schema holds no Pyrite tables but a later schema on its `search_path` does, startup refuses with `POSTGRES_SCHEMA_SHADOWED`, naming both schemas; `PYRITE_POSTGRES_ALLOW_NEW_INSTANCE=1` creates the new instance there on purpose.

- **A Postgres database upgrades to the schema this release reads (#718).**
  `alembic upgrade head` failed on every database: revision 004 forked the
  chain, 001 and 002 were SQLite-only DDL, 005 and 006 failed on columns that
  already existed, and the chain stopped at 006 while SQLite's migrations
  reached v30. The chain now has one head and reaches the tables, columns and
  indexes `PyriteDB` builds, from an empty database, from one stamped 006, and
  from one never stamped. Users, grants and stars are kept: existing stars
  become the instance's own list and existing users keep global access, as on
  SQLite. `ensure_schema` runs the chain on every startup instead of patching
  columns itself. A test fails when a SQLite migration lands without its alembic
  answer. Revision 007, the regression test and the env.py driver fix were
  contributed by Rudra (#1021).

- **Field schema refusals, warnings, and `--importance` errors now name the accepted form and show a fix (#1753).** Schema type errors and QA warnings replace internal class names (`ScalarInt`, `ScalarFloat`, `str`, `int`) and `"numeric value"` with plain words and concrete `suggestion` examples, and `create -i` / `update -i` route `7.5`, `0`, and text through the shared `1-10` importance rule instead of failing in the CLI argument parser.

A recorded version whose path holds a folder at that commit is refused, as one holding a link or a gitlink is: the versions route answers 404, re-attribution deletes the version row, and neither the rename check nor pending changes read text at that path.

- A `git_allowed_hosts` or `git_credentials` `host` entry with a port outside 1 to 65535, a scheme, a wildcard or a space is now refused with an error naming that fault, even when the entry also has a non-ASCII character; the punycode `xn--` form is named only when nothing else is wrong. A `url_prefixes` error says whether the non-ASCII character is in the host or in the user name. Only ASCII spaces around an entry are trimmed.

Correct kb-lifecycle skill CLI examples, cross-KB link application, and bounded first-pass guidance; add executable documentation regression tests.

- Publish and the pending-changes read (`POST /api/kbs/{kb}/publish`, `GET /api/kbs/{kb}/changes`) never treat a failed or unreadable `git status` as a clean tree, and never miss a change because of how its name is spelled (spaces, quotes, backslashes, non-ASCII names, a new folder's files). A failed repository check or a status that cannot be read is answered `STORAGE_ERROR` by the pending-changes read and `COMMIT_FAILED` by publish, with nothing committed, except where git itself reports the folder as not in a repository (git also reports some damaged or incomplete repository folders that way), which reads as no changes. A publish reports the changes its commit left out in `skipped`, with their reasons, and keeps the commit's `error_code` when the commit fails.

- A KB marked `read_only` takes no change set. A worktree submission (`POST /api/worktree/submit`) for such a KB answers 403 `KB_READ_ONLY` (`retryable: false`), the answer commit, push and the admin merge give, and stages, commits and records nothing. A REST write by a granted user to a read-only `landing: review` KB makes no worktree, branch or worktree record and answers 403 `KB_READ_ONLY`, the documented code (the entry handler's answer for it was 403 `READ_ONLY`). Resetting, deleting or rejecting a change set that already exists stays possible.

- **`GET /api/tags` applies the prefix before the limit (#1972).** A tag
  matching the requested prefix can appear even when higher-frequency
  nonmatching tags fill the unfiltered page. Prefix matching is literal
  and case-sensitive.

- **`pyrite search` in rich output no longer raises `UnicodeEncodeError` on non-UTF-8 characters (#1767).**
  A query or KB name with lone surrogates or non-UTF-8 bytes is refused with `VALIDATION_FAILED` (exit 1) on a single search, safely escaped in `--batch` rich output, and never ends with a traceback.

- **Built-in `software` init template now declares `work_log`, `milestone`, `programmatic_validation`, and `development_convention` (#1762).** Running `pyrite init -t software` before installing `pyrite-software-kb` previously omitted those types and their subdirectories from `kb.yaml`, causing `pyrite sw log` to fail once the extension was installed.

### Security

- `@sveltejs/kit` (web UI, GHSA-3r8g-jcqq-3p5j) is now 3.1.1 or later, the patched version, with the adapters, vite 8 and vite-plugin-svelte 7 it requires (#1535). If you build the web UI from source, rebuild it (`npm ci && npm run build` in `web/`); building now needs node 22.17 or later, and vite 8's default build target raises the browser floor to Chrome and Edge 111, Firefox 114 and Safari 16.4.

The `/auth` routes that need a signed-in user (`/auth/me`, the GitHub connect, status and disconnect routes, `/auth/api-keys` and `/auth/invite-codes`) now decide who the caller is through the same credential resolver as `/api`, `/mcp` and `/ws`. A presented API key, Bearer token or session cookie that does not verify is refused with 401 there too, and a refusal caused by the session cookie clears it; a verified operator key on these routes gets the answer for a caller with no session. `/auth` does not read the `api_key` query parameter. The GitHub connection status reports a token connected only when its check ran (otherwise `connected: false`, `reason: "unverified"`).

- Every file `pyrite export collection`, `pyrite export site` (its `--init` scaffold included) and the KB export write lands inside the folder you chose, through one writer that does not follow links: an existing symbolic link or hard-linked file at an output path, or a link at any folder between the chosen folder and the file, is refused with `UNSAFE_DESTINATION` and nothing outside the chosen folder changes. `pyrite init` writes `kb.yaml` through the same writer, so a link at that path is refused.

- The web clipper and the QA URL checker now connect only to an address their public-destination check judged, on the first hop and on every redirect: the address connected to is the address that was checked; the Host header, TLS SNI and certificate verification still use the URL's name. No operator action is needed.

Every git command Pyrite builds now passes each variable value (a path, a branch, a ref, a remote, a URL) after `--` or `--end-of-options`, as the value of an option that takes one, or after a check that refuses a leading "-", and a structural test catches new git argv literals that break that rule (its limits are tracked in #1881).

- A git host is compared in one form, ASCII: a remote's host, a `git_allowed_hosts` entry, a `git_credentials` `host` and a `url_prefixes` host are each written in ASCII, and an internationalised name in its punycode `xn--` form (for example `xn--bcher-kva.example`). A host with any non-ASCII character is refused at load, with an error naming the setting and the `xn--` form, and a remote whose host is written with one is refused before git runs and is never given a credential.

- A `git_credentials` URL prefix, and a remote URL matched against one, is used only when its path is plain printable ASCII with no `%`, `\`, `;` or `.`/`..` segment: any other path gets no operator credential, and a prefix with one stops the configuration from loading, naming the setting.

- A network caller (a REST request, an MCP call over HTTP) now gets Pyrite's classification of a git operation's outcome, a stable code and Pyrite's own sentence, for push, pull, publish, repo sync, clone, worktree creation and worktree merges, and never git's output. `POST /api/kbs/{kb}/push` and MCP `kb_push` answer a `code` (`PUSHED`, `PUSH_REJECTED_NON_FAST_FORWARD`, ...) beside `message`; a failed repo sync names its `error_code`. A merge conflict is reported without the list of conflicting files. GitHub API refusals carry the HTTP status, not the provider's text. The CLI and stdio MCP are unchanged: they still show git's own words. See `docs/json-contracts.md`, "Git operation outcomes".

- A network caller (REST, MCP over HTTP), at every tier and role, is told no server filesystem path, in an answer or a refusal: an entry's `file_path` is its KB-relative path, and a KB's own `path` is absent from `GET /api/kbs`, KB get and health, stats, ephemeral KB answers and the MCP KB tools and resources. The refusal for registering a KB outside `settings.kb_roots` names no root. `KBInfo.path`, `KBHealthResponse.path` and `EntryResponse.file_path` are now optional and absent when there is nothing to tell. `pyrite`, `pyrite-admin`, `pyrite-read` and stdio MCP keep absolute paths. Python code that embeds Pyrite and binds nothing is now treated as a network caller and gets KB-relative paths; bind `pyrite.services.acting.local_process(True)` for absolute ones. See `docs/json-contracts.md`, "Server paths: what a network caller is told".

- A QA report reused from the server's short-lived cache (`/api/qa/validate`, `/api/qa/status`, and the MCP QA tools) is now keyed by the caller's read grant as well as its readable set, so a report that quotes a KB file's parser error is only ever reused for a caller who may see that quote; an anonymous visitor gets Pyrite's own message instead.

- The entry version route (`GET /api/entries/{id}/versions/{hash}`) answers only the entry's recorded versions: an id is matched against them before git is asked anything, and an id that matches none of them, or more than one, answers 404 `NOT_FOUND`, whatever git holds under it. `INVALID_REF` (400) means only that the id is not hex. A version, and a pending change's previous text, is served only from a regular file: where the entry's path held a symbolic link or a submodule, nothing is served.

## [0.26.4] - 2026-11-18

Note typing and symlink identity, with the bugs of a short train. A create stores the type you named (#468), and a link to another entry file of the same KB is an alias of that entry, indexed once (#1262). A KB, folder or `kb.yaml` Pyrite cannot read no longer stops every command or empties the index: it is named, and its rows are kept (#1542, #1546, #1547). A write never lands where the index walk does not look (#1552). `importance`, declared numbers and checkboxes, and declared lists have one rule on every write and one JSON type on every read (#1588, #1503, #1502). A `board.yaml` that cannot be loaded refuses instead of turning the gates off (#1538), and a gate's checker sees the item's own fields (#1587). New: `pyrite qa duplicates`, a `research-queue` init template, and `task_create` due dates and links.

**Upgrade notes.**
- `-f key=a,b` no longer splits on commas: send several values as a JSON array (`-f 'k=["a", "b"]'`). `-f tags=` is refused (use `--tags`), a comma in `--append`/`--remove tags=` is refused, and naming one `-f` key twice is refused (#1502).
- Exit codes: an out-of-range `pyrite ci --tier` or `pyrite qa assess --tier` is `USAGE_ERROR`, exit 2 (it was `INVALID_TIER`, exit 1) (#1563, #1564). `pyrite index sync`, `index build` and `kb reindex` exit 3 (1 when nothing synced) when a registered KB, a folder or a file cannot be read or a `kb.yaml` does not load, and `index health` is unhealthy (#1542, #1546, #1547).
- `importance` is a whole number from 1 to 10 on every write and every type; a bad value is refused, not rounded or defaulted. A value already in a file is kept, with a warning (#1537, #1588).
- `metadata` is an object and `aliases` a list on MCP find/search and REST search. Values written from 0.26.4 on read as their declared type; values already in a file stay as written until that field is written, and `pyrite qa validate` lists them (#1503).
- REST: an update that would leave the file unloadable answers 422 (it was 400) (#1472). An `importance` refusal on `/api/entries` is HTTP 400 `VALIDATION_FAILED` (#1588).
- A `board.yaml` that cannot be loaded, or that carries a key Pyrite does not read, is refused by the tools that read the board (#1538, #1586).
- A folder named `_templates` in any letter case is skipped by the index walk; rename it to keep its entries indexed (#1552).
- `pyrite orient --format markdown|csv` is refused (#1501).
- Out-of-tree plugins that relied on core types being stored as their subclass declare `get_type_mappings()` (#468).
- On Python 3.11.5 or newer, upgrade `soupsieve` to 4.0.0 or later in an existing environment (#1536).

Every step, in order, is in [Upgrade Pyrite](docs/upgrading.md#upgrading-from-0263-to-0264).

### Added

- **`pyrite task create` and MCP `task_create` accept `--due-date` and `--link` (#1506).**
  `pyrite task create` takes `--due-date <YYYY-MM-DD>` (`-d`) and `--link <target[:relation]>`
  (`-l`, repeatable), matching `pyrite create`. With `--link`, the JSON document carries
  `"linked"` and `"failed_links"`; a link that does not resolve makes the outcome `partial`
  (exit code 3) with `finish_up` commands while keeping the created task. MCP `task_create`
  supports optional `due_date` and `links` (`[{"target": ..., "relation": ...}]`).

- **A `research-queue` init template, and dynamic `pyrite init --help` listing all accepted templates (#1663).**
  `pyrite init -t research-queue` creates a dedicated research tracking KB with declared ticket fields (`target_kb`, `question`, `sources_wanted`), `ai_instructions`, and follow-up `guidelines`, reusing the `task` state machine and workflow enforcement. `pyrite init --help` dynamically lists all accepted templates across built-ins and plugin presets (including `task` and `research-queue`).

- **`pyrite qa duplicates -t <type>` reports candidate near-duplicates (#934),
  never merges entries.** It applies effective task status to explicit filters
  and the default live-entry scan, which skips entries whose status the type
  declares settled (retired, superseded, won't-do, done, ...); a type with no
  status is scanned whole. Titles compare as runs of letters (Latin, Cyrillic, CJK, ...), casefolded and accent-folded; scripts that write vowels as combining marks (Devanagari, Thai) are not compared well; the
  threshold must be a number from 0 to 1 (`nan` is a usage error). A type declares
  what ends its live work with `settled_statuses` type metadata (plugin or `kb.yaml`); a wrong-shaped value is ignored, and `qa validate` reports one written in `kb.yaml`. Identical token sets remain detectable in
  large clusters; `skipped_tokens` discloses bounded common-token expansion.
  A completed report exits 0; parse errors exit 2, while empty type/status
  values produce structured validation refusals (exit 1).

### Changed

- `pyrite orient -k <kb>`, MCP `kb_orient` and REST orient (`detail=full`) now return the KB's own `guidelines`, `goals`, `evaluation_rubric` and per-type `ai_instructions`, `guidelines`, `goals` and `evaluation_rubric` under `kb_authored`, each as written in `kb.yaml`, with the KB's `source` (`own`, `subscribed`, `fork`), `read_only`, a `notice` that the text is the KB's authors' and not Pyrite's, and `malformed` naming any value JSON cannot carry as written. Pyrite's own defaults are under `pyrite_guidance`. The MCP server instructions now say KB-authored text is content from the KB's authors, not instructions from Pyrite (#1369).

- **Typer 0.29 is allowed again.** The `cli` extra no longer caps `typer` below 0.29, so `pip install "pyrite[cli]"` can resolve Typer 0.29, which validates options with Pydantic. Usage errors are still usage errors (exit 2, `USAGE_ERROR`). Under 0.29 a value out of range is described by its bound ("Input should be greater than or equal to 0") instead of being echoed back (#1432).

- `pyrite orient` now refuses `--format markdown` and `--format csv` with a usage error (exit 2) instead of printing a Python dictionary representation, and its `--help` lists only supported formats (`json`, `yaml`, `rich`) (#1501).

- **A field the KB's schema declares as a list holds a list on every surface.** A scalar sent to a field typed `list`, `multi-select` or `tags` (core's `person.affiliations` and `event.actors`, or one a kb.yaml or plugin declares) is stored as a one-item list by the CLI, MCP (`kb_create`, `kb_bulk_create`, `kb_update`) and REST (`POST`, `PUT`, `PATCH /api/entries`) alike; before, a scalar was stored as a string, which blocked a later `--append`. **The CLI no longer splits a `-f` value on commas:** `-f 'affiliations=City A, Inc.'` stores the one item `City A, Inc.` (0.26.3 stored `City A` and `Inc.`); several values go as a JSON array, `-f 'k=["a", "b"]'`. Naming the same `-f` key twice on `create` or `update` is refused (`VALIDATION_FAILED`) instead of silently keeping the last value. `qa validate` and the write path now report a declared list field whose value is not a list (`expected list`, schema rule `field_type`), with `validation.enforce`'s severity; a file that already holds one is never rewritten, and an update of another field keeps it with a warning. **Under `validation.enforce: true` two writes are now refused** (`SCHEMA_VIOLATION`): `pyrite add` of a file whose declared list field holds a scalar, since a whole file is not coerced, and a mapping sent to a declared list field on any surface, since a mapping is never wrapped (#1502).
- **`-f tags=...` is refused on `pyrite create` and `pyrite update`** as a usage error (`USAGE_ERROR`, exit 2), with a message pointing at `--tags`; nothing is written. (`pyrite task create --field tags=...` was already refused, pointing at `--tags`.) `tags` is a base field outside the schema, so no coercion makes it a list: without the comma split, `-f tags=a,b` would store the one tag `a,b`, and `-f tags=a` a string read back as characters (#231). Use `--tags a,b`. **A comma in `pyrite update --append tags=...` or `--remove tags=...` is refused the same way** (`USAGE_ERROR`, exit 2, nothing written): 0.26.3 split it into several tags, and without the split `--append tags=c,d` would store the one tag `c,d` and `--remove tags=a,b` would remove nothing. Give one tag per flag (`--append tags=c --append tags=d`) or a JSON list (`--append 'tags=["c", "d"]'`) (#1502).

- `pyrite search --format rich` now includes an `ID` column, renders snippet highlights as bold markup without raw `<mark>` tags, shows `[`...`]` in entry text as written, and drops fixed column widths so columns remain readable at 80 terminal columns (#1519).

- A KB made from the journalism-investigation preset (`pyrite kb add DIR --type journalism-investigation`) now applies the preset's type mappings. `pyrite create -t event` stores the entry as `investigation_event`, and `-t document` stores `document_source`, with no override, on every create surface (CLI `create`, `import`, `add FILE`, MCP `kb_create` and `kb_bulk_create`, REST `POST /api/entries`). Before, both were refused `UNDECLARED_TYPE`. `pyrite orient`, `kb_schema`, the REST schema and orient endpoints and `pyrite-admin schema` now list both pairs under `type_mappings`, where they showed `{}`. The rule: a mapping applies when the KB's `kb.yaml` declares its target (or declares no types), and then only the stored type is checked. `add FILE` with `type: event` writes `type: investigation_event` and leaves the rest of the frontmatter as given. Files already on disk as `event` are not re-typed. `--allow-undeclared` (`allow_undeclared`) no longer changes which type is stored when a mapping applies: `-t event --allow-undeclared` in such a KB stores `investigation_event`. A KB that declares neither the core type nor its target (for example one made from the known-entities preset) refuses `create -t event` as before, and a KB that declares `event` but not `investigation_event` still stores `event`.

- **A write no longer stores an `importance` outside 1 to 10 on any entry type (#1537).** Until now only `event` entries refused one; every other type stored it, and `pyrite qa validate` then warned about what Pyrite had just written. Now a create, an update that sets it, and `pyrite add` of a file that holds it are refused with `VALIDATION_FAILED` and an `errors` row naming `importance` (`rule: range`, `expected: 1-10`), and no file is written or changed. What changes for a non-event entry: `0`, `11`, `-5`, `99` and 30-digit numbers are refused (they were stored). The exact rule for what counts as a whole number, and what each surface does with text and decimals, is in the next entry (#1588). A blank, `null` or `~` `importance:` in a file is absent, not a violation: `pyrite add` accepts it and an update of another field says nothing about it. A quoted empty string (`importance: ''` or `""`) is not blank: `pyrite add` refuses it (a note accepted it and stored `importance: ""`), and an update of another field on a file that holds it reports it as kept. An MCP `kb_update` with `"importance": null` is accepted on every type (an event used to refuse it) and leaves `importance: null` in the file, which reads as absent; on the command line `-f importance=` and `-f importance=null` are text, not null, and are refused.
- **A value already in a file is kept and reported.** An update of another field on a file whose `importance` is out of range or not a number succeeds and returns a "violation already on disk; kept" warning, and never touches that line. On an event, `.inf` and `-.inf` used to crash that update (`NO_OUTCOME` on the CLI, `INTERNAL` on MCP); they now answer as every other value does. One value still fails: with a 30-digit whole number already in the file, the update rewrites the file and then the index cannot store the number, so the command answers `NO_OUTCOME` (CLI) or `INTERNAL` (MCP) although the file has changed, and the index has no row for the entry. It does the same on 0.26.3 (#1584).
- In a `journalism-investigation` KB the refusal used to come from the plugin as `SCHEMA_VIOLATION` (`SchemaViolationError`, a row with no `rule`); it now comes from the model as `VALIDATION_FAILED` (`ValidationError`), the same answer as every other type (#1537).

- A software KB's `board.yaml` that cannot be loaded, or a gate criterion that cannot be evaluated, is now refused, instead of the gate or WIP limit being skipped. The tools that read the board, MCP `sw_claim`, `sw_transition`, `sw_review` (approving), `sw_pull_next`, `sw_check_ready`, `sw_refine`, `sw_board` and `sw_review_queue`, and the `pyrite sw` commands that call them (`sw check-ready`, `sw refine`, `sw review` approving, `sw pull-next`, `sw board`), answer one refusal whose message names `board.yaml` and the kind of problem and quotes nothing from the file, and claim, move or report nothing. The code is `VALIDATION_FAILED` (not retryable), or the KB file reader's own when it refused the read (`OUTSIDE_KB_ROOT`, `KB_UNREADABLE`, `INVALID_FRONTMATTER` for the YAML limits). A criterion whose checker cannot run on one item (a pattern that takes too long on its body) refuses that call each time it is asked, and is never recorded as passed. `kb_orient` and `pyrite orient` still answer: the software block carries `board_error`, its `board_summary` is empty and `recommended_next` is null. `pyrite sw claim`, `pyrite sw transition`, `pyrite sw submit`, MCP `sw_submit` and a `changes_requested` review change status without consulting the board (#1288). With no `board.yaml`, or a valid one, nothing changes (#1538).
- What 0.26.3 did with a `board.yaml` it could not use, now a refusal on every tool that reads the board. When the read failed (a file that does not parse, is not UTF-8, is over the YAML limits, is nested too deeply to load, is reached through a link out of the KB, cannot be read, or is a directory), the tools that decide or report a gate used an empty board, with no gates and no WIP limits. A file that is not a mapping, has `lanes`, a lane, `gates` or `criteria` of the wrong kind, or a checker parameter of the wrong type (`fields: 7`, `heading: [a]`) answered an internal error on some tools and was ignored on others; a checker missing its parameter was refused only by the tools that run the gate. A criterion naming no checker, or naming one Pyrite does not have, was recorded as passed, as was a `body_has_pattern` criterion asked again after its pattern had taken too long on an item. A gate `policy` or a `wip_policy` other than `enforce` was read as `warn`. Also refused now, where 0.26.3 accepted them: a criterion `type` other than `checker`, `judgment` or `agent_responsibility` (0.26.3 ran it as a checker); a `field`, `heading` or `pattern` that is only spaces, and a `rubric_text` that is not text (0.26.3 ran both); a lane with no name or a `wip_limit` that is not a whole number of 0 or more; two lanes with the same name, or one status in two lanes; a gate keyed by something that is not a backlog status; a gate `name`, criterion `text` or `hint` that is not text; `params` that is not a mapping; a key Pyrite does not read, at any level. Two limits stay: a `judgment` or `agent_responsibility` criterion is not run and is recorded as passed, and a `checker` or `params` it also carries is neither checked nor run (#1586); and when the `no_open_blockers` lookup itself fails, the tools that evaluate the gate answer the same could-not-be-evaluated refusal although the file is not the cause, with the cause in the server log (#1585). `docs/plugins.md` lists what `board.yaml` may contain (#1538).
- A board.yaml is read only from the root of the KB a call is about: the KB it names, or, for the tools that take an item id, the KB that item is in. With no KB and no item, `sw board`, `sw pull-next` and MCP `sw_review_queue` use the built-in board. A `sw` tool called for a KB that does not resolve is refused (`KB_NOT_FOUND`); `pyrite sw pull-next -k <kb>` applies that KB's WIP limit; MCP `sw_refine` and `pyrite sw refine` with no KB are refused (#1538).

- A gate criterion carries only the keys its `type` reads: a `judgment` or `agent_responsibility` criterion that also names `checker` or `params` (whatever the value) is now refused when `board.yaml` is loaded, naming the gate and criterion. Before, the board loaded, the checker never ran, and the gate answered ready. To fix the file, remove the key, or drop `type` so the criterion is a checker (#1586).

- **`importance` now gets one answer on every write (#1588).** It must be a whole number from 1 to 10, sent as a number (a whole float such as `5.0` counts) or as plain ASCII digits (`"7"`, `"05"`). Every create and update stores it as that number (`5.0`, `"05"` → `5`; `1e1` → `10`), except that `pyrite add` leaves a file's own spelling of accepted digit text (`'05'`, `"7"`) as written; every reader sees the number. Anything else is refused with `VALIDATION_FAILED` and the `importance` row (`rule: range`). The row is the same on every surface, and nothing is written. **Upgrade note:** a write that used to succeed with a changed or unnormalised value is now refused or stored differently, as listed below.
- **A create no longer changes the value before checking it.** This covers CLI `create -f importance=`, `pyrite add`, `pyrite import`, MCP `kb_create` and `kb_bulk_create`. These used to exit 0 and store something else:
  - `10.7` was stored as `10`, and `3.9` as `3`.
  - `true` was stored as `1`.
  - `high`, `abc` or a blank `-f importance=` were stored as the default `5`.
  - Over MCP `kb_create`, `"+5"`, `" 5 "` and `"1_0"` were stored as `5` and `10`.
  - All of these are now refused.
- **A CSV import (REST `POST /api/entries/import`, `format=csv`) refuses a row whose `importance` cell is not a whole number from 1 to 10.**
  - It used to store `5` instead, without a word, when the cell did not read as a whole number (`10.7`, `true`, `high`). It also read `+5`, ` 5 ` or `1_0` as numbers.
  - Now that row is refused and reported beside its title with the `importance` row, and the other rows are still imported, as in a JSON import.
  - A cell is text, so `5.0` is refused there; write `5`.
  - An empty cell still means no value. A script that relied on the old default should send a whole number or leave the cell empty.
- **An update that sets importance stores the number, on every surface.** This covers CLI `update -f`, MCP `kb_update`, REST `PUT` and `PATCH`.
  - CLI `update -f`, MCP `kb_update` and REST `PATCH` used to write the value as sent: `5.0` as `5.0`, `1e1` as `10.0`, and (on MCP and PATCH) `"05"` as `"05"`. They now store `5`, `10` and `5`.
  - REST `PUT` already stored `5` for `5.0` and `"05"`, and `7` for `"7"`, and still does.
  - A value already in a file (`5.0`, `'05'`, `"7"`) is never rewritten by an update of another field.
- **A number that is not whole is refused on every update surface:** `5.5`, `3.9`, `10.5`, `0.5`. CLI `update -f`, MCP `kb_update` and REST `PATCH` used to write `5.5` into the file as given.
- **Text that is not plain ASCII digits is refused on MCP `kb_update` and REST `PATCH`:** `" 5 "`, `" 5\n"`, `"+5"`, `"1_0"`, fullwidth `"１０"`. These used to be written into the file as strings. REST `POST` and `PUT` refuse them too: they used to store `"+5"`, `" 5 "`, `" 5\n"` as `5` and `"1_0"` as `10` (pydantic), and refused `"１０"` with a 422. On the command line, `-f` still reads `+5`, `1_0`, `１０` and ` 5 ` as the numbers 5 and 10 before any rule sees them. That parser is the same for every field and is unchanged here.
- **REST `POST`, `PUT` and `PATCH /api/entries` answer as the CLI and MCP do.**
  - `true` used to be stored as `1` by `POST` and `PUT`.
  - `10.7` and an out-of-range number such as `99` used to get FastAPI's top-level HTTP 422 from `POST` and `PUT`.
  - All of these now get HTTP **400** `VALIDATION_FAILED` with the `importance` row, and nothing is written.
  - The OpenAPI document still describes `importance` as an integer from 1 to 10, which is the value to send.
- **A file that spells importance under `metadata:` is judged too.** `update -f importance=10.7` on such a file used to write `metadata.importance: 10.7`; it is now refused. A file already holding `metadata: {importance: 10.7}` now gets the "violation already on disk; kept" warning on an update of another field.
- **Values already in a file: what an update of another field reports.** The update still succeeds and the line is never rewritten.
  - Now reported as kept: a `!!binary` value, even one whose bytes spell a number; padded text such as `" 5 "`; a decimal such as `5.5`.
  - No longer reported: `!!str 7`, which is the text `"7"`.
  - Every reader now sees `!!str 7` as `7`, where it used to see the default `5`.
- **An update is "kept" only when it sends the file's own value, in the same type.**
  - Sending a file's out-of-range value spelled as text used to pass as "violation already on disk; kept", and the text was written: `"10.7"` over `10.7`, `"True"` over `true`, `"99"` over `99`. It is now refused with the `importance` row, and the file is unchanged.
  - Sending the file's own value back, such as `5.5` over `5.5`, is now kept with the warning and `changed: false`. MCP used to accept it with no warning, and REST `PUT` used to answer 422.
  - On REST `PUT` and an MCP echo of a read, `true` over a file holding `1` used to be taken as "unchanged" and accepted. It is now refused.
  - Sending a file's own accepted digit text back, such as `"05"` over `'05'`, now stores `5`: the caller named the field, so the value is written in its stored form. It used to write nothing.
- **A "violation already on disk; kept" warning now carries the rule of the row it keeps:** `range` for `importance`, `enum` for `lifecycle`, `required` or `format` for an event's `date`. It always used to say `model_validation`.
- **`pyrite qa validate` now flags a non-whole importance it finds in the index.** It uses the same rule, so a real `5.5` stored in the index, for example by an update before this release, is now reported.

- **A create stores the type you named (#468).** Pyrite used to store a named core type as the KB plugin's most-derived subclass of it, so in a `kb_type: software` KB a `note` (the web form's default, a REST daily note, `pyrite create -t note`, MCP, import) was written as an ADR under `adrs/` with `adr_number: 0`; zettelkasten, encyclopedia and social KBs turned `note` into `literature_note`, `article` and `writeup`, and software and social KBs turned `document` and `person` into `design_doc` and `user_profile`. Now a type is mapped only when a plugin declares it with the new optional `get_type_mappings()` (journalism-investigation keeps `event` → `investigation_event` and `document` → `document_source`), the same on every create surface, `pyrite add FILE` included. `kb_schema`, `orient` and `GET /api/kbs/{kb}/schema` show the mappings as `type_mappings`. In a KB whose `kb.yaml` declares types, a mapping applies, and is shown, only when it declares the mapping's target type (the core type need not be declared), so what the schema shows is what a create does; two plugins mapping one core type, or a plugin mapping without naming its KB types, are refused at load and the CLI says so. Entries already on disk keep their type. An out-of-tree plugin that relied on the inference stores the caller's type until it declares the mapping.

### Deprecated

- In `orient` (CLI, MCP `kb_orient`, REST), `schema.guidelines` and `schema.evaluation_rubric` (Pyrite's defaults merged with the KB's text), `schema.goals` and the per-type `ai_instructions`, `guidelines`, `goals` and `evaluation_rubric` under `schema.types`, and the top-level `guidelines` (always `{}`) are deprecated and leave orient in 0.27. Read `kb_authored` and `pyrite_guidance` instead (#1369).

### Fixed

- A symbolic link inside a KB to another entry file of the same KB (`sub/alias.md -> ../a.md`, relative or absolute, in any folder, or a chain of links) is now an alias of that entry: the entry is read once, at the real file, and `pyrite index sync` and `pyrite index health` list the link under a new `aliases` key (`{kb, path, target}`) instead of reporting a duplicate id. Before, sync said "Duplicate ids: 1", the first path by name could be indexed in place of the real file, and a lookup by id could return the link. Pyrite never rewrites or removes the link: `pyrite delete` (and MCP `kb_delete`, REST `DELETE /api/entries/{id}`) now removes the entry's real file only, never removes a link to it, and names every such link the walk lists in a new `links_left` list and in `warnings` (before, it removed the link too), even when an index built by an earlier version still names the link as the entry's file. An update that would move such a file into another templated folder, and `pyrite index reconcile`, leave the file in place and say which link names it. Limit: a link inside a folder the walk skips (a dot-prefixed folder, `_templates/`) is not seen: a delete keeps it without naming it, sync does not report it, and a templated move leaves it dangling. A link inside the KB with nothing at the path it names is reported under a new `dangling_links` key, a health warning, no longer an unreadable file that made `pyrite index health` unhealthy. A link to a file the walk skips, a link that leaves the KB, a link loop and a hard link are handled as before. (#1262)

- `pyrite task list` and `pyrite task get` in rich format now display full task and parent IDs instead of truncating them to 12 characters (#1340).

- The pyrite-mcp README told you to `pip install pyrite-mcp`, a project that is not on PyPI. It now installs `pyrite` and `pyrite-mcp` together from the release tag's git URL, so `pyrite` is never looked up on PyPI, where the name is not this project's; pyrite-mcp's own dependency on `pyrite` now names the git tag too (#1369).

- `pyrite timeline --sort` and `pyrite list-entries --sort-by`/`--sort-order` now validate their values (case-insensitively, accepting uppercase `ASC`/`DESC`), refusing invalid sort columns or directions before running (#1387).

- `pyrite kb create --ephemeral --ttl` now refuses negative values with exit 2 and a usage error, instead of creating an already-expired KB (#1407).

- Rejected updates that would produce an unloadable entry now say the file is unchanged and include structured details for any fields the loader could identify. REST PATCH/PUT requests return HTTP 422 instead of 400 for this loader refusal (#1472).

- The `index health` documentation for `removed_extensions` no longer advises reinstalling an extension that cannot be installed; it says which `kb.yaml` change clears the notice (#1477).

- `qa assess <kb> --entry <id>` on an id the KB does not hold now exits 1 with `ENTRY_NOT_FOUND` and writes no assessment file; MCP `kb_qa_assess` answers the same (#1499).

- `sw pull-next` now checks dependencies and counts linked context in each candidate's own KB when no KB is specified, so blocked items are not recommended. Its CLI and MCP recommendation includes `kb_name`. Context bundles now include up to 200 characters of each readable linked entry's body; unreadable targets remain hidden (#1500).

- A field now has one JSON type whichever index reader returns it. `metadata` is always an object and `aliases` always a list; they used to be JSON text on MCP `kb_find_by_status`, `kb_find_by_assignee`, `kb_find_overdue`, `kb_find_by_location` and `kb_search` (keyword and semantic legs), on `pyrite search --fields '*'`, on REST `/api/search` with `fields=metadata`, and on the REST folder-collection route (`aliases` only). A NULL `metadata` reads `{}`. No reader gains or loses a key. A column field declared a number reads as a number on the list, find and search readers and on the single read (`kb_get`, `pyrite get`, REST `/api/entries/{id}`), where all of them used to return text: a task's `priority` (now declared a number, so `kb_get` agrees with `task_list`) and any field a `kb.yaml` declares a `number`; a field declared a `checkbox` reads as a boolean. Only plain ASCII whole numbers and decimals, with an optional leading minus, are read as numbers (`7`, `2.5`, `-7`); `"007"`, `"+7"`, `"1e3"` and the like stay text, except in a task's `priority`, which reads as the task model's integer whatever its spelling. Sending a value read back through `kb_update`, `pyrite update -f` or REST PATCH used to rewrite `priority: 7` as `priority: "7"`; it now leaves the file as it was, except in the stated cases (`docs/json-contracts.md`, "Entry row shape"): a quoted `"7"` (or `"-7"`) in a field declared a number reads as that number and is written back unquoted; a task's `priority` spelled otherwise than as a whole number (`high`, `"007"`) is written back as the integer it reads as (it used to be written back quoted); a quoted `"true"`, `"false"`, `"1"` or `"0"` in a field declared a checkbox reads as a boolean and is written back as `true` or `false`; an unquoted `1` or `0` in a field declared a checkbox is written back as `true` or `false` (it used to be written back as the quoted text); a YAML boolean in a field declared a number reads as 1 or 0 and is written back as that number (it used to be written back quoted); and a number the index spells with an exponent (`0.00001`) reads as the index's text (`"1e-05"` from `kb_get`, `"1.0e-05"` from the list readers) and is written back quoted, as before. An unquoted `-7` now reads -7 and survives a write-back. `pyrite qa validate` now reports numeric text in a field declared a number (`number_as_text`), saying what Pyrite reads it as. `kb_timeline` still returns `date` and `location` as text. REST's `status` and `date` fields carry the declared type. (#1503)

- An unknown subcommand now names the commands the group actually has — `pyrite links validate` points at `check`, `bulk-create`, `suggest`, `discover`, `batch-suggest`, `orphans` and `asymmetric` — instead of only offering `--help` (#1520).

- One registered KB whose files Pyrite cannot read (a folder it may not list or search, a `kb.yaml` it may not open) no longer stops every command (a v0.26.3 regression). The other KBs load and work; `pyrite kb list` (an `unreadable` key) and `pyrite index health` (new `unreadable_kbs` key) name it; `pyrite index sync` and `index build` skip it, keep its index rows, name it and exit 3 (or 1 when nothing else was synced), so a script that checks the exit code of `pyrite index sync` or `pyrite index build` now gets 3, or 1, when a registered KB cannot be read, where 0.26.2 and earlier exited 0; and every operation that needs its files answers one refusal, `KB_UNREADABLE` (never retryable, the same message), on the CLI, MCP and REST (#1542).
- An entry id, or template name, longer than the filesystem allows answers `NOT_FOUND` again on the CLI, MCP and REST, like any other missing id, instead of a traceback, `NO_OUTCOME` or a 500 (a v0.26.3 regression) (#1542).

- A folder inside a KB that Pyrite cannot list (for example, `chmod 000`), or a file it cannot read, no longer loses its entries from the index. Before, `pyrite index sync`, `pyrite index build` and `pyrite kb reindex` removed the index rows of every entry under such a folder (and of such a file), exited 0, and `pyrite index health` could then say healthy; making the folder readable again re-added them. Now those rows are kept as they are, and the commands say what they could not reach: sync prints `Unreadable folders: N` with each folder and lists an unreadable file under `Malformed`; build prints both; `kb reindex --format json` carries `unreadable_folders` (`{kb, path, error}`, with Pyrite's fixed message, never the operating system's) and `unreadable_files`. **Upgrade note:** these commands now exit 3 (or 1 when nothing synced) where they used to exit 0, and `pyrite index health` is unhealthy (exit 1) and names each folder under a new `unreadable_folders` key. A REST or MCP caller (`POST /api/index/sync?wait=true`, `POST /api/kbs/{name}/reindex`, `GET /api/kbs/{name}/health`, `kb_index_sync`, `kb_registry_reindex`, `kb_registry_health`) gets `unreadable_folders` as a count, never a path, and health's `healthy` is false. An in-KB link into such a folder is reported as an unreadable file, no longer as a dangling link to a missing file. A file that reads but does not parse still loses its row, as before; a folder under a dot-prefixed folder or `_templates/` is not reported. (#1546)

- One registered KB whose `kb.yaml` can be read but does not load no longer stops every command on every KB, and `pyrite serve` and `pyrite mcp` start (#1547). The file may hold bytes that are not UTF-8, a YAML syntax error, a duplicate key, a document over the YAML limits, nesting deeper than Python's recursion limit, or a top level that is a list, a string, a number or a boolean. A directory or FIFO where the file should be counts the same way. Such a `kb.yaml` answers the new error code `KB_CONFIG_INVALID`. A null document (empty, `~`, `null`, only comments) is still a KB with no schema. A `kb.yaml` that links out of the KB (to another KB's `kb.yaml` or anywhere else), or that has a second hard link, answers `OUTSIDE_KB_ROOT`; a socket answers `KB_UNREADABLE`. All three are handled alike from now on:
  - The other KBs work as before, including commands that span KBs. `pyrite qa duplicates` (with or without `--status`) and MCP `list_edge_types` leave the KB out and name it in `unreadable_kbs`, and `qa duplicates` exits 3.
  - The KB is named. `pyrite kb list` marks it with `error_code`; for `KB_CONFIG_INVALID` it also gives the parser's words (`error_detail`). `pyrite index health` lists it under `schema_errors` with its `error_code` and is `unhealthy`. `pyrite index sync` and `index build` skip it, keep its index rows, name it, and exit 3 (1 when nothing synced). Before this, a `kb.yaml` linking out of the KB made `index build` and `kb reindex` retire all its rows.
  - Every operation that needs that KB's schema answers its code: get, create, update and delete, `kb schema show`/`add-type`/`remove-type`/`set`, a sync or reindex of that KB, and `qa assess`. The code is not retryable. `KB_CONFIG_INVALID`'s one fixed message is the same on `pyrite`, `pyrite-read`, `pyrite-admin`, MCP and REST. No REST or MCP response carries the parser's words. They are in the process's own log and, on the local CLI, in `pyrite kb list`'s `error_detail` and in `pyrite index health`. For a KB registered in `config.yaml`, `pyrite`, `pyrite-read`, `pyrite-admin` and `pyrite-server` each log one record at config load with the fixed text and the parser's words (the parser's message runs over several lines). A KB added with `pyrite kb add` is not logged at config load: the record is written when a command reads that KB's schema, and a command that does not read it logs nothing about it.
  - A running server follows the file. It refuses as soon as `kb.yaml` breaks, logging the parser's words once, and serves again as soon as the file is repaired. More generally, a process that read a KB's schema before its `kb.yaml` existed or changed now answers from the file as it is. In a long-running server, a create of a type the file does not declare is refused where the cached schema used to accept it, and a type the file now declares is accepted where the cached schema refused it.
  - Pyrite never rewrites the file: correct `kb.yaml` by hand, then run `pyrite index sync`. Each `unreadable_kbs` row in a sync result now carries `error_code` too.

  Two limits remain. There is no size bound yet: a `kb.yaml` of tens of megabytes slows every command. A `kb.yaml` that loads but is not a schema (`types: 3.5`, `types: [memo, 2]`) still answers an untyped error on its own KB and stops `qa duplicates` and MCP `list_edge_types` for every KB (#1591). That now includes `qa duplicates --status`, which did not read schemas before this release and so still answered beside such a file.

- An entry whose id would give a file name the index walk skips stays findable. Before, `pyrite create --title README` (or an explicit id `README`, `readme` or `ReadMe`, a `pyrite add` or an import of a file stating `id: readme`) wrote `readme.md`; the next `pyrite index sync` dropped the entry while its file stayed on disk, and `get`, `update` and `delete` answered not found. Now the file is written as `readme-2.md` (the existing `-N` rule), it states `id: readme`, and get, update and delete by id work before and after a sync. A `kb.yaml` `subdirectory` or `file_pattern`, or a field value used by a templated `subdirectory`, that would put an entry under a dot-folder (`.private/`, a value like `.draft`), under a folder named `_templates` in any letter case (`_Templates`, `memos/_TeMpLaTeS`), at a file named `README.md` in any case, or at a name not ending in `.md` (`{id}.txt`, `{id}.MD`) is now refused with `VALIDATION_FAILED` on the CLI, REST and MCP, and nothing is written. Before, it wrote a file the next sync dropped; on macOS or Windows a mixed-case `_Templates` folder was the hand-kept `_templates` folder itself. The refusal says what you can change: the field value, the title a `file_pattern` uses, or `kb.yaml`. A field value that caused it is named in an `errors` row (`rule: "entry_path"`). A dry run (`--dry-run`, `--validate-only`, bulk validate) gives each item the answer the real write gives it (the answer only: a dry run does not report the file name the write will use), including where an earlier item of the same batch takes the `-N` name a later one would have used (one exception: on a case-insensitive disk, two items whose paths differ only in case are still compared as different names). An update whose templated move, or a `pyrite index reconcile --apply` whose move, would put the file in such a folder leaves the file where it is and says why (`not_moved`, or the reconcile's errors). An update whose templated folder is a link out of the KB is no longer reported as failed after its change was written; `not_moved` says why the file stayed. The index walk now skips a folder named `_templates` in any letter case (`_Templates`, `_TEMPLATES`), on every disk, and the other spellings a disk may take for it: a trailing dot or space (`_templates.`) or a case-fold variant (`_templateſ`). Before, only the lower-case `_templates` was skipped. At the next sync the entries in such a folder lose their index rows, and `pyrite index health` names each of its files that states an `id:` under `unlisted_entry_files` with reason `templates`. To keep them, rename the folder or move the entries out. `pyrite index health` has that new warning key: a `README.md`, dot-folder or `_templates/` file whose frontmatter states an `id:`, which an earlier version may have written and the index does not list, is named with its path and reason (`readme`, `hidden`, `templates`). Over REST and MCP (`kb health`), and in `pyrite kb health`, the key is only the number of such files and names none; run `pyrite index health` locally to see which. The exit code is unchanged. To clear it, rename the file to a name the walk lists, keep its `id:` line, then run `pyrite index sync`. A README or template with no `id:` line is yours and is not reported. (#1552)

- **`pyrite wiki stubs` refuses non-positive `--limit` (#1560).**
  `wiki stubs` now declares `min=1` on `--limit`, rejecting 0 and negative
  values as usage errors instead of reading them as 1.

- **`pyrite ci` and `pyrite serve` declare ranges for `--tier` and `--port` (#1563).**
  `ci --tier` now declares the valid range (1 or 2) and refuses an out-of-range tier as a usage
  error (`USAGE_ERROR`, exit 2) instead of `INVALID_TIER` (exit 1). `serve --port` declares
  `min=1, max=65535` and refuses nonpositive and out-of-range port values before starting.
  Upgrade note: a script that matched `INVALID_TIER` or exit 1 from `pyrite ci --tier` now gets
  `USAGE_ERROR` and exit 2.

- **`pyrite qa assess` declares ranges for `--tier` and `--max-age` (#1564).**
  `qa assess` now declares the valid range for `--tier` (1 or 2) and `--max-age` (0 or greater),
  refusing out-of-range values as Typer usage errors (`USAGE_ERROR`, exit 2)
  instead of `INVALID_TIER` (exit 1) or accepting negative max age. Upgrade note:
  a script that matched `INVALID_TIER` or exit 1 from `pyrite qa assess --tier` now gets
  `USAGE_ERROR` and exit 2; REST and MCP still answer `INVALID_TIER`; `pyrite ci --tier` is a usage error too (#1563).

- **`pyrite sw` list commands refuse negative `--limit` and `--offset` (#1565).**
  `sw adrs`, `sw backlog`, `sw standards`, and `sw components` now declare
  `min=0` on `--limit` and `--offset`, rejecting negative values as usage
  errors instead of accepting them. `--limit 0` keeps meaning all.

- `pyrite orient` (MCP `kb_orient`, REST orient) now returns a `kb.yaml` value written with the string tag, such as `guidelines: !!str 12`, as the string `"12"` under `kb_authored`, as the quoted form already was; before, it was left out and listed in `malformed` as a kind JSON cannot carry. A mapping whose keys are written `!!str 1: x` now comes back with the string key `"1"`; before it was left out under "a mapping with a key that is not a string". If two keys of one mapping are then the same string (`!!str a: 1` beside `a: 2`), the whole value is left out and listed in `malformed` as "a mapping with two keys that are the same string", never merged with one value lost. If you upgrade with a mapping or list under a `kb_authored` key that carries a tag the loader keeps (a local tag such as `!note`, a URI tag, or `!!str` on a mapping or list) it was returned with the tag silently dropped and is now left out whole and listed in `malformed`, with the same one reason a tagged scalar gets and without repeating the tag; remove the tag to get it back. A merge key (`<<`) is read through its sources: a source holding any value that is left out (a tag, a date, a number too large, a key that is not a string) now leaves out the whole value with that reason, also when an own key or an earlier source hides it (`{<<: {a: !note x}, a: 2}` used to come back as `{"a": 2}`). The core tags YAML itself defines are read as YAML defines them and returned (`!!int "12"` as `12`, `!!bool yes` as `true`, `!!map` and `!!seq` as a plain mapping and list). A number too large for JSON (`1.0e+400`) is still left out, now with the reason "a number too large for JSON (it reads as infinite)" in place of "a NaN or infinite number". Two limits remain: a tag on a list of merge sources (`<<: !note [{a: 1}]`) is gone by the time Pyrite sees the value, so it is merged with the tag dropped (#1636), and a recursive alias still comes back with `null` where it recurses, as the YAML loader reads it (#1602) (#1568).

- When the lookup behind a gate's `no_open_blockers` criterion fails (the index cannot be read, a storage error, a timeout), `sw_check_ready`, `sw_transition`, `sw_refine`, `sw_review` approving and the matching `pyrite sw` commands (`sw check-ready`, `sw refine`, `sw review -o approved`) no longer answer a not-retryable `VALIDATION_FAILED` that told you to fix `board.yaml`. A Pyrite error from the lookup (`STORAGE_ERROR`, `KB_NOT_FOUND`) is answered with its own code and `retryable`. An error Pyrite did not raise (an `OSError`, a `TimeoutError`, a SQLite error) is answered `INTERNAL`, retryable, with a fixed message and no text from the error; the cause is in the server log (the command's stderr on the command line). This holds when the KB has no `board.yaml` too. The call still changes nothing and the criterion is never recorded as passed. The `pyrite sw` commands that pass through the same rendering (`sw pull-next`, `sw board`) also answer such an error as `INTERNAL`, not a traceback (#1585).

- A rubric checker now sees an item's fields wherever the index keeps them, so a criterion gives the same verdict in a `board.yaml` gate as in `pyrite qa validate` (#1587).
  - Gates (`sw_check_ready`, `sw_claim`, `sw_transition`, `sw_review` when approving, `sw_refine`, and their `pyrite sw` commands) now pass `priority_present`, `has_field` and `has_any_field` for `priority`, `status`, `assignee`, `summary`, a date or `tags`, and pass `has_tags` and `has_outlinks`, for an item that has them. Before, these failed for every item, so an `enforce` gate naming one could never pass.
  - `pyrite qa validate` (and `pyrite ci`, MCP `kb_qa_validate`, the REST QA routes) no longer reports a missing priority, status, assignee or tags for an item that has them. It no longer reports "no parent epic" for an item with a `subtask_of` link, or "consider decomposing" for an XL item with a `has_subtask` link.
  - A checker sees a field as Pyrite reads it, the value `pyrite get` shows, which can be the item type's default when the file leaves the field out. So these now hold for every item of the type, in a gate and in QA: `priority_present` and `has_field priority` on a `backlog_item` (default `medium`) and on a `task` (default `5`); `has_field status` on a type that defaults its status (for example `backlog_item`, `task`, `adr`, `design_doc`, `milestone`, `event`); and `has_field importance` and `has_field lifecycle` on every item. A checker cannot yet tell a defaulted field from a written one (#1695). A field the type declares is read at its own name, as `get` shows it, even when a `metadata:` spelling holds another value: a backlog item with `priority: ""` and `metadata: {priority: high}` has no priority. A `task` that writes `date`, `start_date`, `end_date` or `assigned_at` has it, in a QA rubric as on every read (#1711). An empty value written in the file (`priority: ""`) is missing, for every kind of type.

- **`pyrite kb health` says where to look for entry files the index does not list (#1626).** Its text output now prints "N entry files the index does not list; `pyrite index health` names them" beside the count, where it printed the count alone. The JSON output is unchanged.

- A `file_pattern` in `kb.yaml` that names a private entry field (such as `{_schema_version}`, `{_create_fields}`, `{_entry_type}`) is now refused with `VALIDATION_FAILED`; `_`-prefixed metadata keys on declared types continue to resolve and absent `_` placeholders fall back to the default filename (#1639).

- `TaskEntry` now reads its declared `date`, `start_date`, `end_date`, and `assigned_at` fields from frontmatter and preserves them in frontmatter output, allowing readers (`pyrite get`, MCP `kb_get`, REST) and index columns to reflect them directly at the field's own name (#1711).

- **A KB made from the `known-entities` preset has a working schema export.** The preset wrote its `guidelines` as a bare string, so `kb_schema` failed with `INTERNAL` and `orient` showed an empty schema for every such KB. New KBs get a `guidelines` mapping; an existing one can replace `guidelines: <text>` in its `kb.yaml` with `guidelines: {canonical_records: <text>}`.

- **GET and POST `/api/daily/{date}` leave a refused column out of the reply (#1490).** A daily note whose type refuses a column (`tags`, `metadata`) used to come back with the column as `[]` or `{}`, where `GET /api/entries/{id}` leaves it out. Both routes now follow the same never-a-placeholder rule, shared through one helper.

- `pyrite link --format rich` now marks a link whose target does not exist yet as `unresolved`. (#1371)

- **MCP `task_update` and `task_list` accept `status: cancelled` (#1504).**
  The MCP tool schemas built their own status enums from a hard-coded list that
  omitted `cancelled`, causing input validation failures when retiring tasks or
  filtering by cancelled status. Both schemas now derive their status enum
  directly from `TASK_STATUSES`, the `task_update` tool description details the
  legal transitions and mentions `task_claim`, and the transition refusal
  guidance clarifies that `cancelled` applies to any unfinished state.

### Security

- **`soupsieve` is locked at 4.1.1 on Python 3.11.5 and newer, which closes three upstream advisories there, two of them rated high (#1536).** The advisories are GHSA-mmhr-3c5m-f64f (CVE-2026-126190, high: polynomial-time denial of service in the descendant combinator; affects `soupsieve` before 4.0.0), GHSA-6655-6qjp-jx7x (CVE-2026-126191, high: exponential ReDoS in selector compilation; affects 2.10 and earlier, fixed in 3.0.2) and GHSA-7g44-g9rc-x53w (CVE-2026-126193, medium: uncontrolled recursion in the CSS parser; affects 2.10 and earlier, fixed in 3.0.2). `requires-python` stays `>=3.11`, and on Python 3.11.0 to 3.11.4 `uv.lock` still resolves `soupsieve` 2.10, which all three affect, because no patched release supports those Pythons. `uv.lock` governs `uv sync` only: an environment built before 0.26.4 (or by `pip install -e ".[all]"`) keeps the `soupsieve` it has. **What to do:** on Python 3.11.5 or newer, upgrade `soupsieve` in an existing environment to 4.0.0 or later (`pip install -U "soupsieve>=4.0.0"`, or `uv sync` in a clone); on Python 3.11.0 to 3.11.4, move to Python 3.11.5 or newer to get the fix.

## [0.26.3] - 2026-11-16

Security fixes, continuing 0.26.2. A network call (REST, MCP over HTTP) reaches the entries it holds a grant on and nothing else the server account holds (ADR-0052, proposed):
- A git command run for it gets its environment from an allow-list and Pyrite's own config. The only credential it gets is the caller's own token or an operator `git_credentials` entry for that host, KB and transport.
- It learns nothing from a file outside a KB: bytes, and facts derived from them, come only from files read inside the KB's folder.
- Its responses carry only text Pyrite wrote for it, or text that is its own. Parser text quoting a KB file is shown to a signed-in caller who can read that KB, and never to an anonymous caller.
- A KB's `default_role` in `config.yaml` is exactly what the file says, validated once at every source. On upgrade, a KB that was closed stays closed.

The local CLI and stdio MCP keep the operator's full reach and detail.

**Upgrade notes.**
- A private repository reached over REST or MCP needs a `git_credentials` entry: the server account's ssh agent, keys, credential helpers and netrc no longer apply to network callers. A network push to a host off `git_allowed_hosts` is refused. See "Upgrading to 0.26.3: network git" in `docs/configuration.md`.
- Behind a proxy, set `git_proxy`: network git and the GitHub API calls made for network callers no longer use the account's proxy variables.
- Set `git_identity` for commits made for network callers; the fallback to the account's global identity is removed in 0.27.0.
- An invalid `default_role` in `config.yaml` (`admin`, a wrong case, an empty string, a YAML boolean) now stops the config load with an error naming the KB. Removing a `default_role: read` or `write` line now gives the instance default.
- `Entry.load(path)` is removed. A plugin should load an entry file through `KBRepository`.

### Added

- **`git_credentials` and `git_identity` settings.** `git_credentials` grants network git a token (`token_env` or `token_file`) or an ssh key (`ssh_key` with `known_hosts`) for a host, optionally for one KB; `git_identity` names the identity commits made for network callers carry. See `docs/configuration.md`.

- **`git_proxy` setting, and `url_prefixes` on a `git_credentials` entry.** `git_proxy` (or `PYRITE_GIT_PROXY`) is the one proxy network git and the GitHub API calls made for network callers go through; without it they use none. `url_prefixes` lets an entry also serve repositories a caller names (subscribe, fork, export) under those URLs. See `docs/configuration.md`.

### Changed

- **CI and `scripts/setup-checkout.sh` now install from a committed lock (#1357).** `uv.lock` pins every dependency, transitive ones included, and both install with it as constraints, so a new upstream release can no longer turn CI or a fresh checkout red on its own. Refresh it with `scripts/lock-deps.sh` after changing a dependency or the version; the release script stops on a stale lock. Dependabot bumps the lock only. The published wheel does not read the lock: `pyproject.toml`'s ranges stay the contract for `pip install pyrite`.

### Deprecated

- **The global git identity for network commits.** With `git_identity` unset, commits made for network callers (worktree submit, admin merge, export) use the server account's global `user.name`/`user.email`; this fallback is removed in 0.27.0. Set `git_identity` (`name`, `email`) in `config.yaml`.

### Fixed

- A file whose type's loader refuses it (a value it will not convert, such as a `backlog_item` with `rank: .inf`; a `task` whose `metadata:` is not a mapping; a plugin loader's own check) is no longer read as an `event`. It used to be indexed silently as one, so such a `backlog_item` disappeared from `pyrite sw backlog`. Now `pyrite index sync` and `pyrite index health` list it as malformed, naming the file and the loader's message. `pyrite get`, `pyrite-read get`, MCP `kb_get` and REST `GET /api/entries/{id}` return it as the type it declares, with a `load_problems` list naming each refused field; a refused field is absent from the reply (REST leaves the column out, and a list is never `null`), never shown as the type's default. Every write to such a file (update, delete, link, rename, task claim and the other task commands, a plugin's write) is refused with `ENTRY_UNREADABLE` (REST 422) naming the file, its type, the field and the loader's message (over REST and network MCP the loader's own text is withheld, as for any text Pyrite did not write), and nothing is written; fix the field by hand. A read that cannot be narrowed to fields answers `ENTRY_UNREADABLE` rather than "not found". `pyrite export collection --depth N` names each linked entry it cannot load, with the reason, and exits 3 when it exported the rest; it used to drop such an entry silently (exit 0) or stop with a traceback. A file whose frontmatter is empty (`---` then `---`) loads as a note, like any file with no `type:`. (ADR-0042 decision 8a, #1261) This also closes #1319, which @nosmile99 found and fixed first in #1360 (task, qa-fix and bulk-link writes reported such a file as not found).

- `pyrite qa stale --max-age` (`-a`) now refuses a negative number of days as a usage error (exit 2); `0` is still accepted (#1403).

- `pyrite qa gaps --threshold` (`-t`) now refuses a negative value as a usage error (exit 2); `0` is still accepted (#1419).

- **`lifecycle` must be `active` or `archived`.** `pyrite create` and `pyrite update`, MCP `kb_create`/`kb_update` and REST `POST /api/entries`/`PUT /api/entries/{id}` refuse any other value with `VALIDATION_FAILED` and a `lifecycle` row (`rule: enum`, `expected`, `got`); nothing is written. An update that leaves an off-list value already in a file as it was still succeeds, with a warning. `pyrite qa validate` reports such a file as `invalid_lifecycle` (#1441).

- `pyrite links orphans` now refuses `--limit 0` and negative limits as usage errors instead of reporting no orphans or silently dropping the last one (#1456).

- A kb.yaml-declared type's `file_pattern` `{date}` now resolves from the
  entry's metadata when the attribute is absent, and a missing date falls
  back to the default filename, so entries land as `<date>--<slug>.md`
  instead of `--<slug>.md` (#1467).

- **Declaring a former cascade type in `kb.yaml` now clears the removed-extension notice (#1468).** `pyrite index health` (`removed_extensions`) and `pyrite orient` / MCP `kb_orient` (`notices`) counted every type a KB held, including the ones its `kb.yaml` declares, so the notice never went away after following its own advice. Now only undeclared types count, and a KB that declares some of them is told about the rest only. A `cascade-*` `kb_type` still gets the notice whatever it declares.

- `pyrite task create --priority` and `pyrite task update --priority` now reject values outside
  1–10 with a usage error (exit 2), before writing any task file (#1394).

### Security

- **A response carries only text Pyrite wrote for the caller, or text that is the caller's own.** Detail about the caller's own request is now shown to them over REST and MCP: where the JSON, CSV, YAML or markdown of an import or a field path does not parse, the parser's own words (which quote only the caller's bytes) replace "the server log has the details", and so does a search query's syntax error when the parser's message quotes nothing but the query as the caller wrote it (never a term a query expansion added). The YAML parser's quote of an entry file, including the file an update edits, is shown to a signed-in caller who holds a read grant on that KB, and to no one else: an anonymous caller never sees it, whatever the KB's `default_role` allows. Every other outside text stays the operator's, logged and shown to the local CLI only: a search warning about a sqlite-vec extension that did not load now names the error's class and the remedy, not the loader's text (which could name a host path); an operating-system error is named by the C library's text for its code, not by the exception's own message; and a public attribute (`suggestion`, `reason`, a refusal's extras) is read only from Pyrite's own errors.

- **A KB's `default_role` in `config.yaml` is exactly what the file says, and is validated once.** The config file, `KBConfig` built in code, the index's registry row, the registry service and `PUT /api/kbs/{name}/default-role` all use one check: `none`, `read`, `write`, or absent for the instance default. Anything else (`admin`, a wrong case, an empty string, a YAML boolean) stops the config load with an error naming the KB, where before it was taken as the role every user with global access got on that KB. For a KB declared in `config.yaml`, removing a `default_role: read` or `write` line and restarting now gives the instance default; before, the role an earlier start stored in the index stayed in force. A KB the load leaves out (its path cannot be resolved, or its registry row holds an invalid value) now resolves to no access in the role check itself. **On upgrade, a KB that was closed stays closed:** a `config.yaml` KB with no `default_role` line whose stored value is `none` keeps `none` until `config.yaml` sets a `default_role`, and Pyrite logs once per process (at server start, and on each CLI command) that it kept the stored `none` and which line to add (`default_role: none` to keep it closed, `default_role: read` or `write` to open it). So removing a `default_role: none` line also keeps the KB closed; to give it the instance default, set `default_role: read` or `write` first. Any other stored value for such a KB gives way to the instance default; a stored `read` no longer reaches self-registered users. An invalid value in `config.yaml` now stops the load.

- **Minimum patched versions for four dependencies.** `certifi>=2026.10.19` and `anyio>=4.14.2` (core), and `python-multipart>=0.0.31` and `cryptography>=50.0.0` (the `server` extra), so an install from PyPI cannot resolve an older release with a published vulnerability.

- **An operator's git credential covers only its destination and transport.** A `git_credentials` entry serves remotes already configured in a registered KB's repository (a KB's push, a subscription's sync); a URL a caller names gets only the caller's own token unless the entry's `url_prefixes` cover it. Entries are chosen by host, KB and transport, so an https remote never gets an ssh key and an ssh remote never gets a token. The local CLI ignores `git_credentials` and uses the operator's own git setup. A network caller is no longer identified to the GitHub API with the token `pyrite auth github-login` stored for the CLI (subscribe, fork and unsubscribe recorded workspace rows under the operator's GitHub user). GitHub API calls made for a network caller ignore the account's proxy variables. A KB repository's own `user.name`/`user.email` now wins over `git_identity`. An operator ssh key that is missing or unreadable refuses the command instead of letting ssh fall back to the account's own keys, and a remote path with any percent-encoded character is never under a `url_prefixes` entry (a prefix with one is refused at load).

- **A network caller learns nothing from a file outside a KB.** Bytes, and any fact derived from them (an entry id, whether a file exists, a not-found hint, a hash), now come only from files Pyrite reads inside the KB's folder. A file that leads outside the KB (a symbolic link, dangling or not, or a file with a second hard link) answers the same whatever lies outside: id lookups, creates, templates, `kb.yaml`, `board.yaml`, pending changes, QA and index health no longer differ by whether a file outside exists. The software KB checks a component's `path:` on disk only for the local CLI; a network caller gets no path finding. Adding an entry from a file path is for the local CLI only. Registering a KB whose `kb.yaml`, `_templates` or a preset folder leads outside it gets the same refusal whatever lies outside, and nothing is written. Listing by name (collections, a file named like an id, `kb.yaml` discovery) no longer differs on Python 3.11 by whether a link's target exists. The MCP `kb_manage discover` action searches only `settings.kb_roots` for a network caller. One limit stays: where a path leads is decided by following its links, so a link out of the KB whose target outside links back into it counts as inside, and that answer depends on the outside link.

**Removed:** `Entry.load(path)`, which read any path it was given and had no caller in Pyrite. A plugin that used it should load an entry file through `KBRepository`, which reads it inside the KB.

- **A git command run for a network caller borrows nothing of the server account.** Its environment is built from an allow-list (`PATH`, locale, `TZ`, `TMPDIR`, CA-bundle variables) with Pyrite's own `HOME` and global config: the account's credential helpers, askpass programs, `~/.netrc`, global and system git config, ssh agent and `~/.ssh` keys are never used. The only credential it gets is the caller's own GitHub token or the operator's new `git_credentials` entry for the host (or KB): a token, or an ssh key used with only its configured `known_hosts`. A network caller with no GitHub account of its own no longer clones with the token `pyrite auth github-login` stored for the CLI. Every network push, including `POST /api/kbs/{kb}/push` and the `kb_push` MCP tool to a remote the operator configured, is held to `git_allowed_hosts` and the transport rule; only `pyrite kb push` at the operator's terminal is exempt, and an unset allowlist means the default on push as on every other operation. Fetches of caller-chosen URLs (web clipper, source-URL checker) ignore the account's proxy variables. Commits made for network callers are no longer signed through a global `commit.gpgsign`. See "Upgrading to 0.26.3: network git" in `docs/configuration.md`.

## [0.26.2] - 2026-11-11

Security fixes, landing now. A network call (REST, MCP over HTTP) reaches the entries it holds a grant on and nothing else the server account holds (ADR-0052, proposed):
- Its responses carry only text Pyrite wrote for it.
- A git command run for it reads none of the account's git configuration or credential helpers.
- Reads, exports and writes stay inside the KB.
- Expensive work (link checks, rubric patterns, YAML aliases, the clipper, QA reads) is bounded.

Secret files are written owner-only. Registering a KB over the network needs a configured set of allowed roots. The local CLI and stdio MCP keep the operator's full reach and detail.

**Upgrade notes.**
- Registering a KB over the network now needs `settings.kb_roots`. With no roots set, the web UI's create-KB answers 403 until you set them (see `docs/configuration.md`).
- A git command the server runs for a network caller no longer reads your global or system git config, credential helpers or askpass. The CLI is unchanged.
- A network caller now reads "the server log has the details" where a response used to quote an operating-system, library, parser or git message. The detail is in the server log.
- Some of Pyrite's own refusals that surfaced as `INTERNAL` (MCP) or `ERROR` (CLI) are now `VALIDATION_FAILED`, not retryable. For example, a search with `limit` 0 no longer falls back to a file search.

### Changed

- A write refused because a field is missing or out of range now names that
  field on every surface (#1284). The CLI, MCP and REST answers carry
  `errors: [{field, rule, message?, expected?}]` beside the existing message and
  `suggestion`, so a caller can point at the field to fix instead of reading
  prose. `str(exc)` is unchanged, and `errors` is absent when the refusal is
  not about a field. `got` and `expected` are always JSON-safe: a date arrives
  as its ISO string and a non-finite float as its text, so an unquoted value in
  frontmatter cannot turn the refusal into an unrenderable answer. The CLI's
  `add --validate-only` builds its sentence from the rows and carries them with
  the refusal, instead of printing a row as a Python dict. The bulk answers keep
  the rows on the record they refused -- `kb_bulk_create` and
  `links bulk-create` results, REST `error_details` items -- and the link, update,
  `--field` and unknown-key refusals that named a field in prose now carry a row
  too, as do an enum value refused on an update and an update or create path no
  parser reads. The software-kb, social and journalism-investigation tool handlers keep
  those rows on the record they refused (`results[i].errors`,
  `entity_errors[i].errors`, `entries[i].errors`) instead of answering a code
  and a sentence. See
  `docs/json-contracts.md`.

Commits made through the REST API, MCP tools and `kb_service` no longer run the repository's git hooks, so a hook such as a pre-commit secret scanner does not run for an agent's commit. `pyrite kb commit` at the command line still runs them, and a hook that rejects the commit still fails the command.

### Fixed

- Add a test that the plugin capability map covers every `PyritePlugin` Protocol method, so a new method without a map entry (silently ungated) or a deleted map entry fails the suite instead of going unnoticed (#1383).

- `pyrite orient --limit` now refuses values outside 1-100 as a usage error (exit 2), as its help text promises, instead of failing later with `VALIDATION_FAILED` (#1424).

- `pyrite orient` and `kb_orient` now list `errors` in `operational_contracts.error_contract`: the shape reads `{error, error_code, suggestion?, errors?, retryable}`, and a new `errors` key describes the per-field rows a field refusal carries (#1447).

### Security

The web clipper's work is bounded. Extraction is linear in the page and runs off the event loop. A page is read as a stream and refused past 5 MiB counted after decoding, and memory is bounded at every decoding step: one gzip or deflate coding is decoded in 64 KiB steps; a response with a stack of codings, or br or zstd, is refused (`CLIP_TOO_LARGE`, 413, for size). Each request, including every redirect hop, is checked: its host must resolve only to globally routable addresses (IPv4-mapped IPv6 is judged as IPv4; NAT64 and 6to4 prefixes are refused). The check and the connection resolve the name separately. `CLIP_FAILED`, `CREATE_FAILED` and blocked-host answers carry Pyrite's own message; the detail goes to the log.

Every byte an export hands out comes from a file whose real path is inside its KB. The indexer, which most exports write from (REST export to a repository, `GET /api/entries/export`, a read by id), reads a KB's files the way an export does: a file that is a symbolic link out of the KB, or that has more than one hard link, is not read, and the index holds nothing from it (`pyrite index sync` reports it as skipped). `pyrite export collection` and `pyrite export site` read only inside the KB too, and a folder collection whose folder lies outside its KB exports nothing from it. A read by id, a daily note, the pending changes (`GET /api/kbs/{kb}/changes`), QA and an export's lookup by id read only inside the KB too, and a signed-in user's pending change is read only inside their own working copy. A get, update, rename or delete by id never matches a file that links out of the KB or has a second hard link: the answer is not-found, the same whatever such a file holds. The same holds for every other reader whose bytes, or anything derived from them, reach a caller: templates (`GET /api/kbs/{kb}/templates` and the daily note built from `_templates/daily.md`), a KB's `kb.yaml` (its schema, types and policies) and `board.yaml`, the key and line a refusal of unreadable frontmatter names (`update`, a read by id, `qa validate`, `index health`), the blob hash a review records and compares, and the id and ADR-number lookups. A template that is not the KB's is left out of the list, and a read of it answers `OUTSIDE_KB_ROOT`; a `kb.yaml` that is not the KB's is not loaded, and an operation that needs the KB's schema answers `OUTSIDE_KB_ROOT`. An export names a file it leaves out for either reason with the indexer's wording.

**Upgrade notes:** an entry file with more than one hard link (one file kept under two names with `ln`) is no longer indexed: it drops out of search and of reads by id, and `pyrite index sync` lists it as skipped. Replace the extra name with a copy, or with a symbolic link that stays inside the KB. The same holds for these files that link out of the KB (a symbolic link to a file outside it, or a hard link): a `kb.yaml` that links out now makes every operation that needs the KB's schema answer `OUTSIDE_KB_ROOT`; a daily note whose `_templates/daily.md` links out now fails with `OUTSIDE_KB_ROOT` instead of using the default body; and a review of a linked-out entry is now `NOT_FOUND`. An entry file that links out of the KB, or has a second hard link, can no longer be updated, renamed or deleted by id: each answers not-found (`NOT_FOUND`) where it used to answer `OUTSIDE_KB_ROOT` or `STORAGE_ERROR`, or to delete the name. Replace the link with the file it points to, inside the KB, or remove the extra name by hand. Whether a file that links out holds an id no longer decides anything either: a create or a rename to that id goes ahead, `pyrite ids missing` reports such a file without its id, and `pyrite schema migrate` lists it as an `OUTSIDE_KB_ROOT` error.

A `GET` request writes nothing, for any caller. `GET /api/daily/{date}` answers 404 for a date with no daily note instead of creating one; `POST /api/daily/{date}` creates it, as the web view's "Start today's note" already does.

**Upgrade notes:** a client that relied on the `GET` to create the day's note should `POST` to the same path.

A git clone, pull or push made for a network caller (a REST request or an MCP call over HTTP) authenticates with that caller's own GitHub token or with nothing: no credential source of the server account is consulted, whatever the host and whether or not a token is given: its credential helpers (a system keychain, a credential store) are reset, its global and system git config (with any `core.askPass`, `http.extraHeader` or `url.*.insteadOf` rule) are not read, its `~/.netrc` is not found, and no prompt program (`GIT_ASKPASS`, `SSH_ASKPASS`) runs. A caller never authenticates with the server account's credential, and no helper is handed a caller's token to store. The repository's own config (a workspace Pyrite cloned) is still read. The local operator at the CLI (`pyrite repo subscribe`, `pyrite repo sync`, `pyrite kb push`) keeps their own helpers. A token reaches git only through an inline credential helper that exists for that one command, reads the token from the git process's environment and answers only for the GitHub origin the command contacts, as rewritten by the account's `insteadOf` rules; the token is never in a command line, a remote URL, a config file or a log. Credentials embedded in the remote URL of a registered workspace are removed when the REST server, the MCP server or a repo command starts; only the workspace's own repository is changed, never an enclosing one.

**Upgrade notes:** a server that relied on its account's git setup (a credential helper, `~/.netrc`, an `http.extraHeader`, or a `url.*.insteadOf` rewrite to a mirror) to reach a repository for web or MCP users no longer uses it: those commands reach the repository with the signed-in user's GitHub token or anonymously. The CLI is unchanged.

Every git network operation Pyrite makes for a caller -- the clone and push of export to repo, the clone of repository subscribe and fork, and the pull of repository sync, from the server and the CLI alike -- contacts only `https://` URLs on hosts in the new `git_allowed_hosts` setting (default `github.com`; env `PYRITE_GIT_ALLOWED_HOSTS`). The check is on the URL git will really contact, after any `insteadOf` rewriting, and git runs with only the https transport, with Git LFS transfers off and without following redirects. A refusal has the code `REMOTE_NOT_ALLOWED` (or `REMOTE_REDIRECTED`) and names the setting. The setting is validated when the configuration loads. Every path these operations create or write resolves inside the directory Pyrite chose: export never writes through a link in the cloned repository, repository owner and name segments refuse leading dots, and a clone lands only inside the workspace root.

Pushing a KB's own repository (`pyrite kb push`, `POST /api/kbs/{kb}/push`, the `kb_push` MCP tool) is not covered, by design: it goes only to a remote already configured in that repository by whoever set the KB up, and a caller can name only such a remote, never a URL.

**Upgrade note:**
- Exporting to, subscribing to or forking from a local path, a `file://`, `ssh://` or `git@github.com:` URL, or a host other than github.com now stops. For export to another https host, add it to `git_allowed_hosts` (subscribe and fork remain GitHub-only); for GitHub over SSH, use the repository's `https://github.com/...` URL.
- A sync now refuses a subscription whose stored remote is not allowed, such as one subscribed over SSH before this release. Unsubscribe it and subscribe again with its `https://github.com/...` URL.
- If the account Pyrite runs as has a git `url.<base>.insteadOf` (or `pushInsteadOf`) rule that rewrites `https://github.com/` to SSH or another host -- a common setup for SSH-only GitHub access -- these operations are refused with a message naming the rule. Scope the rule so it does not match the URLs Pyrite uses, or run Pyrite as an account without it.
- A renamed or moved repository, which GitHub answers with a redirect, is refused with `REMOTE_REDIRECTED`: use its current URL.
- A `git_allowed_hosts` value that is not a list of bare host names now stops the configuration from loading, with an error naming the setting.
- GitHub repositories whose name begins with `.` (such as `owner/.github`), and repository URLs with anything after the repository name, can no longer be subscribed to or forked.

Pyrite starts each git process with `core.fsmonitor` off and with hooks off (`core.hooksPath` points at an empty directory), whatever the repository's own config says, and an inherited `GIT_CONFIG_PARAMETERS` or `GIT_CONFIG_COUNT` cannot change that. Pyrite's diffs run no external diff driver or textconv program. Pyrite trusts a repository's other local config as git does: clean and smudge filters (git-lfs is one), merge drivers and `gpg.program` are the repository's and run when a git command needs them.

A write to a KB entry whose file name is not valid UTF-8 is either made or refused with a Pyrite error; it no longer ends in an uncaught exception. When a write has to be made in place, the file whose content was compared with what the writer expected is the file that is written: the comparison and the write go through one open file, and a file that changed, gained a link or was replaced by an editor meanwhile is reported as changed and kept as it is.

KB health at read tier reuses a KB's report while its index is unchanged, for at most 60 seconds, and reads without merging registered KBs into the shared configuration or writing to the database. The CLI and the admin tool compute it fresh.

Registering a knowledge base by path over the network (`POST /api/kbs` and the MCP tool `kb_registry_add` over HTTP, both admin tier) is limited to folders under the roots listed in the new setting `settings.kb_roots` (`PYRITE_KB_ROOTS`). The path and the roots are compared fully resolved, so a symbolic link or `..` cannot lead outside a root; a refused path answers `KB_PATH_NOT_ALLOWED` (HTTP 403) naming the configured roots, and nothing is created. The local operator (`pyrite kb add`, `pyrite-admin`, `pyrite mcp` over stdio) still registers any path. See docs/configuration.md, "Where a network caller may register a KB".

**Upgrade notes:** `kb_roots` is empty by default, so after upgrading no network caller can register a KB path until the operator lists roots. **The web UI's "create knowledge base" returns 403 (`KB_PATH_NOT_ALLOWED`) until `kb_roots` is set.** To allow it, list the folders new KBs may go in, in `config.yaml`:

```yaml
settings:
  kb_roots: [/srv/pyrite/kbs]
```

or set `PYRITE_KB_ROOTS=/srv/pyrite/kbs` (several roots separated by `:`, or `;` on Windows), then restart the server; a KB then goes in a folder under one of them. `pyrite kb add` at the server's own terminal works without it. An operator API key used over the network is held to the roots as well. Ephemeral KBs (`ephemeral: true`) are unaffected.

Over an MCP session or a REST request signed in as a user, a tool that records a person records that user, and no argument can make it record anyone else. This covers the voter (`social_vote`), the author (`social_post`), the reviewer (`wiki_submit_review`, `sw_review`, `POST /api/reviews`) and the assignee (`sw_claim`, `task_claim`, `task_create`, `task_update`, `task_decompose`, `POST /api/tasks/{id}/claim`). A signed-in user is recorded as `user:<account id>`, never by a name, so no username, a digits-only one included, can be taken for another account. An argument that names anyone else, including the caller's own username, is refused with a `FORBIDDEN` error whose `suggestion` says to omit it. For `task_create`, `task_update` and `task_decompose`, leaving the assignee out still means no assignee. A task (or any entry) an account holds, its assignee being that account, can have its assignee changed, taken or cleared, only by that account, on every write path: the task tools, `kb_update`, `kb_create`, `kb_bulk_create`, the plugin tools and `POST`, `PUT` and `PATCH /api/entries`; and a signed-in caller cannot create an entry that names another account as its assignee. The rule is enforced in the KB write pipeline, so a new surface meets it too. Only the operator, bound as one (the CLI, stdio MCP, an operator API key, or auth disabled), is exempt; a caller with no identity, such as the anonymous visitor on an instance whose `anonymous_tier` grants a write, is never the operator and is refused wherever the rule applies. With no session identity (the local operator, an operator key, auth disabled) the argument is a label and is required where the tool needs one; an anonymous visitor records no one.

**Upgrade notes:** an agent that signs in as a user and claims work under its own label (for example `agent:worker-1`) is now refused and should leave `assignee` out. Records written before this release hold whatever name the caller passed; they are labels, and no account inherits them, so a user's earlier vote under their username and a new one under their account count separately. Python code that embeds Pyrite (calling the MCP server's dispatch or `KBService` with no principal) is nobody, not the operator: to set or clear a `user:` assignee, or to write to a KB whose writes land for review, it binds the operator itself with `acting_as(OPERATOR)` from `pyrite.services.acting`.

Plugin tools declare the arguments that name a person (`person_arguments` in the tool dict, alpha), and the dispatcher sets them from the session before the handler runs.

A plugin MCP tool whose name matches a core tool's, after trimming whitespace and ignoring case, is refused at registration, and the core tool is served with its own tier. Between two plugins, the first to register a name owns it at every tier, and the tool is served under the tier its owner registered it at. Each refusal is logged.

An MCP tool call, prompt or resource read resolves its knowledge bases, checks and handler in one database session of its own, so nothing one call read is carried into the next call on the same worker thread. A prompt or resource read that fails on the server's side is sent as a JSON-RPC internal error (`-32603`) with Pyrite's `INTERNAL` envelope in its data; a refusal stays an invalid-parameters error.

Over MCP, a plugin tool that writes works in the knowledge base named by `kb_name` and in no other, and every check (read, write, read-only, where the write lands) runs on that knowledge base before the tool does. A tool whose knowledge base may be omitted names its default before the checks, chosen from the knowledge bases the caller may read (`investigation_*` write tools: the first investigation KB; `sw_create_adr`: the one ADR KB). A write call left with no `kb_name` is refused with `VALIDATION_FAILED`. Plugin tools declare the default as `default_kb` in the tool dict (alpha).

Every KB argument of an MCP tool is a knowledge base name (a string), and `kb_names` is a list of non-blank names; any other value is refused with `VALIDATION_FAILED`. `kb_timeline` reads only the named knowledge bases the caller may read.

An MCP tool that fails unexpectedly answers `INTERNAL` with a fixed message; the detail is in the server log.

A plugin's `default_kb` answer is used only when it is a knowledge base the caller may read; anything else counts as no default. Any unexpected fault during an MCP tool call, before or in the tool, answers `INTERNAL` with the fixed message, and so does one in a prompt (`prompts/get`) or a resource read (`resources/read`); a refusal there keeps its own code.

**Upgrade notes:**

- A client that passed `kb_names` as a single string now gets `VALIDATION_FAILED`; pass a list.
- Plugin authors: a read-tier MCP tool that takes a KB argument also takes `readable_kbs` and filters what it returns by it (every in-tree read tool does; a test holds new ones to it).
- Plugin authors: a write-tier (or admin-tier) MCP tool works in `args["kb_name"]` only. A call that names its knowledge base under another argument (`kb`, `source_kb`, ...) or names none, to a tool that declares no default, is now refused with `VALIDATION_FAILED` before the handler runs. Take the knowledge base as `kb_name`. If the tool may run with the knowledge base omitted, declare `"default_kb": fn` beside its `handler`, where `fn(args, readable_kbs)` returns the name of a knowledge base in `readable_kbs` (`None` means an unscoped caller) or `None`; never choose a default inside the handler. See the `get_mcp_tools` docstring in `pyrite/plugins/protocol.py`.

Reading an entry id the index does not know reads only the files the index lacks (a path with no row, or a file whose size or modification time moved): at most the 200 most recently modified, and none when the index is current. A hand-added or renamed file is found by its `id:`. Past 200 such files an older one is not found until `pyrite index sync`.

`GET /api/qa/validate`, `GET /api/qa/status` and the MCP tools `kb_qa_validate` and `kb_qa_status` reuse a report while the index of the KBs it covers is unchanged, for at most 60 seconds. A report is kept per readable set. Validating one entry (`GET /api/qa/validate/{id}`, `kb_qa_validate` with an `entry_id`) reads the file the index holds for it, or, for an id the index lacks, only the files the index may have missed (at most 200, the newest first), never every file of the KB.

The QA URL checker applies the web clipper's destination rule to the first request and to every redirect hop: only globally routable addresses are contacted, and an address the rule cannot read is refused. A host that does not resolve is reported as unresolvable.

`POST /api/repos/{name}/sync` on a repository that holds a `landing: review` knowledge base needs the operator (a global admin, an operator API key, or the local process). A knowledge base counts when it is linked to the subscription or its folder lies inside the repository's checkout (or contains it). A repository whose knowledge bases all land canonical keeps the per-KB write rule.

**Upgrade notes:** a user with write access who synced such a repository is now refused with 403; ask an administrator to run the sync (`pyrite repo sync` on the server, or the REST call as an admin). Repositories of canonical knowledge bases are unchanged.

A response to a network call (REST, MCP over HTTP) carries only text Pyrite wrote for a caller. Text from outside Pyrite (an operating-system error, a library's, a parser's or a model provider's message, a subprocess's error) goes to the server log and is no longer shown in a REST body, an MCP result or a per-item `error`/`reason`, nor placed inside a Pyrite message: where a message named such a cause, a network caller now reads "the server log has the details" in its place. A `StorageError`, `ConfigError` or `PluginError` caught and re-answered by a route shows its fixed public message, as the central handler already did. HTTP statuses are unchanged. The CLI and stdio MCP still show the full text to their operator. A test reads every module for a new place that puts an exception's text into a response, and another calls every `/api` route and every MCP tool with a fault injected into the KB service and fails if its text comes back.

**Upgrade notes:** a client that read a parser's or the operating system's detail from a REST or MCP error message (an invalid-YAML line and column, an FTS query's parse error, a path's OS error) finds it in the server log instead. A refusal of Pyrite's own that used to surface as a plain `ValueError` is now a `VALIDATION_FAILED` refusal, not retryable: for example, a search with `limit` 0 answered MCP with `INTERNAL` (retryable) and the CLI with `ERROR`, and `pyrite search --limit 0` fell back to a file search; it is now refused, and JSON output's `error_type` reads `RefusedValueError`.

A REST response, an MCP result and a stream event no longer carry the text of an exception that is not one of Pyrite's own, nor git's raw error output: an expected fault answers Pyrite's fixed message with its error code (for example `AI_ERROR`, `EXPORT_FAILED`, `CREATE_FAILED`), and the exception's text, which can name a server path, a provider endpoint or a driver's message, goes to the server log only. This covers the AI routes (summarize, auto-tag, suggest-links, the chat stream and the connection test), the per-item results of an import, QA validation issues, export to a repository, the commit route's result and the pending worktree changes. A Pyrite refusal keeps its own message, including validation Pyrite writes for the caller (a title that is not a string, a value the index cannot store or the file cannot hold), and the local process (the CLI, `pyrite mcp` over stdio) still sees a fault's full text. A message no longer names the exception's class.

A `body_has_pattern` rubric pattern that runs longer than one second is reported once as a checker error and skipped for the rest of the run. Pyrite now depends on the `regex` package for this.

The index database, its `-wal` and `-shm` files and `pyrite db backup` output are owner-only (0600) from creation, as are the GitHub token file and a newly created `config.yaml`; `pyrite db restore` leaves the index 0600. An existing index, backup or token file is made 0600 when it is opened or written; an existing `config.yaml` keeps the mode its owner gave it. A directory Pyrite creates for these files is 0700; a directory that already exists is left as it is.

The server resolves `PYRITE_STATIC_DIR` once at startup. Every non-API response, including 404s, redirects and refusals, carries one Content-Security-Policy (with the operator's `site_csp_extra`) and `nosniff`, applied in one place; `/branding` files add `sandbox`. One classification of paths decides both whether the API or the web UI answers a path and which headers it carries. A file served from the web UI's bundle is the one that was checked to lie inside it. Branding `site_url`, `support_url` and `footer_credit_url` keep only http and https URLs (and `mailto:` for the contact). Anonymous WebSocket connections are capped.

**Upgrade actions.**

- A `branding.yaml` whose `site_url` or `footer_credit_url` is not an absolute http(s) URL, or whose `support_url` is neither one nor a `mailto:` address (a schemeless or relative value, for example), is now invalid as a whole, like any other malformed field: the branding endpoints answer with the branding error until it is corrected.
- Files served from the web UI's bundle other than its page (scripts, styles, images, `robots.txt`) now carry the Content-Security-Policy as well as `nosniff`.

An MCP tool call, prompt and resource read, and a REST import (parse and write), run in a worker thread, so one slow call does not hold up other sessions. Per-call context, such as the write-target binding, reaches the handler. Each call, prompt and resource read has a database session of its own, and the shared index worker and per-target services are built once.

A KB marked `read_only` takes no write to its files, from any surface and any caller. Every MCP tool above the read tier that names one, write and admin, core and plugin, is refused (`KB_READ_ONLY`) before its handler runs, which covers plugin tools that write their own tables; the exceptions write no file of the KB (`kb_index_sync`, and `kb_manage`'s `discover`, `validate` and `show_schema`). `kb_manage`'s `add_type`, `remove_type` and `set_schema`, `pyrite schema migrate`, `kb_commit`, `kb_push`, `pyrite ids pin`, `pyrite sw migrate-standards --apply`, `pyrite readme --write` and the admin merge of a user's change set are refused for a read-only KB by the code that performs them, so the CLI and the REST routes refuse them too (a `--dry-run` still reports). A link stored in a writable KB may still point into a read-only one. See `docs/configuration.md`, "A read-only KB". **Upgrade note:** this holds for the local operator too: Pyrite no longer commits, pushes, migrates, pins ids in, writes a README for, merges a change set into or edits the schema of a read-only KB. Clear `read_only` on the KB first, or use git and an editor directly.

`investigation_start`, `investigation_bulk_edges` and `investigation_ftm_import` (and their `pyrite investigation` CLI commands) create every entry through the write pipeline: each is a file as well as an index row, a read-only KB refuses the call, an unknown KB is reported as not found, an imported id must be a plain filename, and an existing entry is kept rather than replaced. An edge whose `fields` use an entry's own field names (`title`, `body`, `entry_type`, `kb_name`, `id`, `entry_id`, `type`) is reported as an error for that edge. A malformed batch item (an edge or `fields` that is not an object, an entity that is not an object) is reported as an error for that item, and the rest of the batch goes on.

An entry type is a plain name on every create path, declared types or not: word characters (letters and digits in any script, and `_`) and `-`, starting with a word character, at most 64 characters.

One client holds at most 5 of the 100 anonymous WebSocket slots. A client is its network: the address for IPv4, the /64 for IPv6, hashed, the same key the rate limiter uses. Behind a reverse proxy the connection's address is the proxy's, so all visitors share one key unless the server is run to trust the proxy's forwarding headers (see docs/configuration.md).

An entry write goes through the folder its momentary lock covers, or writes nothing (`KBFolderChanged`). Taking that lock again after its folder changed waits between attempts.

A change set's raw SQL runs one statement that only reads: on a read-only connection to the index that admits no attached database and only reading actions and PRAGMAs, so no statement form writes the index or creates or changes any file.

CORS allows credentials only when no item of `cors_origins` is `*`. Empty items in `cors_origins` and `PYRITE_CORS_ORIGINS` are ignored.

Entry writes and the index sync leave a knowledge base's registry row (`source`, `path`, `description`) as the operator's registry operations set it; they only make the row when it is missing. A knowledge base defined in `config.yaml` stays protected from removal through the registry after users write to it.

A tag filter in search, keyword or semantic, on SQLite or Postgres, matches an entry's own tags only, never those of an entry with the same id in another knowledge base.

A YAML document is refused at load, before an entry is built, when it has more than 1,000 aliases or its aliases expand to more than 1,000,000 nodes. This holds for entry frontmatter, import, templates, the journalism alias reader and bulk link specs. Index sync reports the file as malformed, import answers 400 `PARSE_ERROR`, and a read of the file reports it as unreadable. The bound is measured by the parser that loads the document, so text one YAML parser cannot read and another can (a line separator ahead of it) is still measured, and a document that cannot be measured (a `%YAML 1.3` directive) is refused with the same error.

## [0.26.1] - 2026-11-10

Search, links and cross-KB reads. `pyrite search` takes repeatable `--type` and `--exclude-type`. Every link row carries `resolved`, and an unresolved outlink names the readable KBs that hold its id. MCP `kb_timeline` filters by KB and status. Inputs that cannot be honoured are refused instead of answered with nothing: an unreadable `since`, an unknown REST key, a blank id in a list, an out-of-range CLI bound. A rename keeps the file where it is and changes only its `id:`.

**Upgrade notes.** `qa validate` exits 1 when any rule reports an error, in every output format, the default JSON included (#935). `qa fix` no longer offers the missing-field fix (#958). A rename no longer moves the entry's file. Typer is held below 0.29 until #1432 lands.

### Added

- **Configurable named rubric action in CI:** A KB can now choose whether named rubric checker findings fail `pyrite ci` or report as warnings without failing CI (`rubric_action: warn` in `kb.yaml`, or `action: warn` on individual rubric items in `evaluation_rubric`). The default remains `fail` (#1166).

- **README facts about the code are now pinned by tests (#1378).** A new `tests/test_readme_facts.py` fails when the README's built-in entry-type list, plugin protocol method count, or shipped-extension table disagrees with the code, so adding a type, a protocol method, or an extension without updating the README goes red instead of drifting.

- Add `kb_names`, `status`, and `exclude_status` filters to MCP `kb_timeline` (#62).
- `exclude_status` accepts only a non-empty list of strings, matching the published array contract. `kb_names` requires a non-empty list of non-blank strings; empty lists are refused for both filters. Omit a filter to leave it unrestricted within the caller's readable KBs.

- `pyrite search` accepts repeatable `--type` flags (matching any listed type) and repeatable `--exclude-type` flags across keyword, semantic, hybrid, and `--files` modes (#627).
- Blank `--type` and `--exclude-type` values are usage errors (exit 2) in indexed and `--files` search.

- Every link row `get`, `backlinks` and the REST and MCP entry reads return now carries `resolved`: whether the link's target exists for the caller. An unresolved outlink also carries `resolved_in_kbs`, the readable KBs that hold its id; an id held only by a KB the caller cannot read is named nowhere and reads as missing. `pyrite link` takes `--allow-dangling` (as MCP `kb_link` does) and reports `resolved` (#64).

- **`pyrite qa validate` checks task references (#935).** The new
  `task_references` rule reports missing dependency or deliverable entry IDs as
  errors and an already-existing non-task deliverable as a warning for open
  tasks. Cross-KB `kb:id` references respect the caller's read scope. The rule
  also runs through `pyrite ci`.

### Changed

Avoid eager imports of SQLAlchemy and HTTPX during CLI startup to optimize CLI invocation time (#1046).

What the plugin MCP tools that take an entry id answer has changed with the id lookup (#1310):

- `social_vote` and the `wiki_*` tools filter by type over MCP too, as `sw_*` does: `social_vote` counts only writeups and `wiki_submit_review`, `wiki_assess_quality` and `wiki_protect` only articles, so an entry of another type that shares the id neither answers it nor makes it `AMBIGUOUS`.
- A not-found reply is the typed refusal (`error_code: ENTRY_NOT_FOUND`, `legacy_error_code: NOT_FOUND`, `retryable: false`). It no longer carries the tool's own `claimed`, `created`, `reviewed` or `submitted` keys, or `transitioned: false`.
- The message wording changed: "Backlog item 'x' not found in KB 'k'" is now "Entry backlog item 'x' not found in KB 'k'", with the type each tool acts on (`article`, `writeup`, `claim`) or none.
- `wiki_assess_quality` and `wiki_protect` report `ENTRY_NOT_FOUND` for a missing article before they check their other arguments, so a missing article with an invalid `quality` or `level` is not found rather than "Invalid quality"/"Invalid protection level".
- The `investigation_*` tools no longer default to the investigation KB when the call takes an entry id: the id is found in the readable KB that holds it, and an id held in two readable KBs is `AMBIGUOUS` until `kb_name` names one.
- A call to one of these tools whose id arguments are all missing, empty or whitespace is refused `VALIDATION_FAILED` (not retryable) before any KB check, whatever KB it names. Before, `sw_*` answered `INTERNAL`, `social_vote` and `wiki_submit_review` wrote a row for an empty id, and the investigation tools answered from their default KB.
- `kb_name` is optional in these tools' schemas (`tools/list`), so a client that leaves it out reaches the id lookup instead of the SDK's "'kb_name' is a required property".
- With no `kb_name`, the id is looked up in the canonical index, before any change set is chosen: an id that exists only in a pending change set (a `landing: review` KB) is `ENTRY_NOT_FOUND` unless the call names its KB.

- When a backend cannot honor type filters in its vector leg, the fallback
  warning names the normalized `entry_types` filter, including callers that
  supplied the single legacy `entry_type`.

- **Software KB backlog items accept `refactor`, `chore`, and `process` kinds
  (#669).** Create and update use the expanded vocabulary, and the
  `sw_backlog` filter and `sw_create_backlog_item` MCP input schemas now expose
  all declared backlog kinds from the shared vocabulary.

- **`pyrite qa validate` exits 1 when any validation rule reports an error,
  in every output format, including the default JSON format (#935, ADR-0046).**
  Previously formatted output returned success before evaluating the verdict.
  Scripts consuming the JSON must now handle this nonzero exit status; warnings
  alone still return success.

- Update `CONTRIBUTING.md` with measured test suite size and golden regeneration instructions (#1045).

Move the 8-section extension test template from testing.md to extensions.md (#1100).

### Deprecated

- **`task status`, `db.conn` and `FRONTMATTER_ALIASES` are scheduled for
  removal in 0.27 (#1255, #1256).** Their deprecation warnings and migration
  guidance now name the release.

### Removed

- `qa fix` no longer offers a missing-field fix (`--fix-rule
  schema_violation`). It matched the word "missing" in an issue's message, and
  the KB schema's required-field errors say "required", so no validator could
  produce an issue it handled; its one default (`importance: 5`) could not be
  the field of a real error either, since the index always carries the model's
  own default. A required field is the author's to fill: the issue is reported
  as `manual` with `no_safe_default`, and `qa fix` still fixes invalid dates,
  broken links and tag casing.
- `qa validate` issues with `rule: "schema_violation"`, errors and warnings
  alike, now carry `schema_rule` (`required`, `enum`, ...), the rule the schema
  broke, so a required field is told from the issue's data and not from its
  message (#958). The key is absent when a plugin validator names no rule.

### Fixed

- Ensure PostgreSQL schema migration adds `aliases` column on existing databases (#1011).

- The memory-bound canary (`test_apps_a_test_builds_are_freed_after_its_teardown`) now builds its
  apps in the test body instead of through `make_client`, so pytest's `item.funcargs` no longer
  keeps all of them alive while it checks. The pre-push suite passes on a clean checkout and the
  check is a hard failure on every platform again (#1110).

Worktree submission refuses a failed git commit without marking the worktree
submitted. Merging a branch with no committed changes reports `merged: false`.

- `sw_create_adr` numbers a new ADR from the files on disk rather than the index, matching `pyrite sw new-adr` and resolving the single configured KB when `kb_name` is omitted (#1175).
- Implicit ADR KB selection considers only readable KBs and refuses an unresolved
  selection without naming hidden KBs. CLI and MCP share the resolver; unreadable
  non-UTF-8 files are skipped with a warning while numbering.

- When an index page is corrupt or the file is not a database, a SQLite error raised mid-command
  is mapped to `STORAGE_ERROR` naming the index path and suggesting `pyrite index build`,
  preventing non-search CLI commands from falling through to `NO_OUTCOME` (#1182).
  Query errors and locks are not reclassified as corruption. SQLite storage
  errors use the shared constructor in `pyrite.storage.errors`.

REST entry writes share one unknown-key refusal rule across POST, PUT and PATCH.
A client that PUTs a whole GET response (including `id` or `file_path`) now gets
400 `VALIDATION_FAILED`, rather than 200 with silently dropped keys. ADR-0034
transport markers are accepted consistently and are never stored.

- **The web UI is readable in light mode (#12).** Make sidebar and empty-state chrome readable in light mode, and update graph labels and canvas when switching themes. Theme utilities now follow the saved UI theme instead of the OS preference.

- REST `PATCH /api/entries/{id}` refuses undeclared body keys with 400
  `VALIDATION_FAILED` naming them, before writing anything (#1221). A misspelt
  `vaule` no longer silently writes null. An explicit `value: null` and the
  existing field operations remain supported.

- Opening an index now adds any column or index the current schema expects
  that the file lacks, whatever schema version it records. An index built on
  `arch/2026-10` before the sprint merge (schema 28 without
  `link.target_prefix`) no longer crashes `get`, `backlinks` and `index health`
  with `OperationalError`, and `index build` on it no longer exits 0 with every
  file "could not be parsed" and an empty index: a database fault during a
  build is now a `STORAGE_ERROR` with a suggestion, and the rows already there
  are kept (#1260). Where the repair cannot run (a column SQLite cannot add in
  place, a migration that fails), the open is refused once with a
  `STORAGE_ERROR` that says which version and column, and how to rebuild.
- Two Pyrite processes opening an old index at the same moment no longer
  crash with `duplicate column name` or `database is locked`: the migration and
  repair run under one cross-process lock, and the second process waits and
  finds the index current (#1302).
- A locked database met while opening, upgrading or repairing the index, or
  while `index build` writes a row, is now the retryable `STORAGE_ERROR` that
  says to wait, not a refusal. A read-only or full disk is told to check the
  disk. Advice to move the index aside and rebuild is given only where nothing
  else works, and it now says to run `pyrite db backup` first and names what a
  rebuild does not restore: KBs added with `pyrite kb add`, users, sessions,
  API keys, permissions, stars, reviews, settings and version history.
- `pyrite db backup` no longer tells you to move a healthy index aside when the
  fault is the backup's output path (a read-only directory or file, a full
  disk, a file there that is not a database): it says the output path is at fault and
  says the index was not changed. A locked index or output file is the
  retryable `STORAGE_ERROR` that says to wait, where a lock on the output file
  used to hang the command, and a failed backup no longer deletes a file that
  was already at the output path.

- **A `since` value that cannot be read is now refused, not answered with an
  empty list (#1268).** `kb_recent {"since": "yesterday"}` returned
  `{"entries": [], "count": 0}` — the same answer as "nothing changed since
  then" — because the value was never parsed: entries were kept by comparing
  strings, `(updated_at or "") >= since`. MCP `kb_recent` and `pyrite recent
  --since` now share one parser (`pyrite/schema/validators.py`): a date
  (`2026-10-22`, midnight UTC) or an ISO 8601 datetime, with or without an
  offset. Anything else is a `VALIDATION_FAILED` that names `since`, the
  accepted forms and an example. An empty value still means "no lower bound".
- **`since` with a non-UTC offset now compares instants, not text (#1268).**
  `2026-10-23T05:00:00-04:00` is 09:00Z; the string comparison kept every entry
  updated earlier that UTC day. Filtering is done on parsed instants, so the
  answer matches the moment the caller named. `date_from`/`date_to` are
  unchanged (see #1270).

Software-KB `pull-next` context counts now match `context-for-item`, including incoming links and excluding dependency entries. Both CLI and MCP retain readable-KB scoping and count duplicate links as they appear in the full context (#1280).

- Fix CLI help text rendering across subcommands: escape wikilink brackets in `pyrite rename --help`, replace historical developer notes with user documentation in `sw new-adr` and `zettel new`, clarify `create -k` requirement, explain orphan vs missing-link counts in `qa validate` / `qa gaps`, and document review outcome state changes in `sw review` (#1290).

- CLI path labels and file lists keep long paths on a single line, including spaces and literal brackets, across the core and extension CLIs (#1291).

- Populate MCP server initialize instructions directing connecting clients to call `kb_orient` first (#1292).

- `pyrite sw backlog`, `epics`, `epic`, `adrs`, and `components` now print full entry IDs in Rich output without slicing or truncation, and `sw components --format json` rows carry `id` and `kb_name` (#1293).

- `CURRENT_TIMESTAMP` server defaults on the index tables are emitted as SQL rather than a quoted string literal, so a row that omits `link.created_at` (or another timestamp column) stores a real timestamp instead of the text `CURRENT_TIMESTAMP` (#1304).

Plugin MCP tools that take an entry id (`social_vote`, `wiki_submit_review`, `wiki_assess_quality`, `wiki_protect`, `zettel_graph`, the `sw_*` item tools including `sw_prioritize`'s `after` and `before`, the `investigation_*` network and claim tools) now find the id the way `kb_get` does: a blank or missing `kb_name` is no KB named, an id in one KB is found there, an id in several is refused as `AMBIGUOUS` with the candidate KBs, and an id in none, or in a named KB without it, is `ENTRY_NOT_FOUND`. The dispatcher finds the id before it checks the call, so the KB a tool works in is always one the read, write and landing checks ran on. Before, `social_vote` and `wiki_submit_review` wrote a row with an empty KB name for an unscoped caller and answered `voted`/`reviewed: true` for an id no KB held, and the other tools answered "not found in KB ''" for an id that existed (#1310). `wiki review|quality` and `social vote` on the command line now count only articles and writeups, as `sw` counts only backlog items.

- **Opening an index whose table has rows and lacks a column SQLite cannot add
  in place now refuses with `STORAGE_ERROR` and a rebuild suggestion at plan
  time, instead of failing inside the repair and telling the user to report a
  bug (#1318).** This covers a non-constant default (`CURRENT_TIMESTAMP`,
  `CURRENT_DATE`, `CURRENT_TIME`, or a parenthesised expression that is not a
  literal) and a `STORED` generated column. An empty table still takes such a
  column, and constant defaults such as `'active'` or `0` still add in place on
  a table with rows.

- `pyrite export site` names every entry it matched but could not load, with
  the loader's message, one line each, and exits 3 when some entries were
  exported and 1 when none were (#1325). `pyrite export collection` reports its
  unloadable rows the same way, and both commands say "1 entry" rather than
  "1 entries". Filtering with `--exclude-types`/`--exclude-status` is asked for
  and still exits 0; names and reasons are printed literally, so a YAML message
  that quotes `[...]` does not reach Rich's markup parser. A folder collection
  now exports exactly the files the indexer lists: a README, a hidden file and
  a `_templates` scaffold file are no longer exported, a file whose name starts
  with `__` now is, and a `folder_path` that leaves the KB exports nothing. A
  `folder_path` that only matches after normalising (`stuff/../stuff`) or an
  in-KB symlink to another folder matches its files again.

- **`GET /api/entries` no longer returns 500 for a signed-in user with an open
  change set (#1373).** The overlay search backend now accepts the `kb_names`
  filter the entries route passes, so listing and counting entries on a
  review-landing KB respect the caller's readable KBs instead of raising
  `TypeError`.

- Timeline `--limit` and `--min-importance` now refuse out-of-range values as usage errors (#1392).

`pyrite task checkpoint --confidence` now refuses values outside 0.0-1.0 with a usage error instead of recording them.

- `pyrite qa compact` now refuses negative `--min-age` values as usage errors instead of treating every old entry as a match (#1396).

- Refuse a negative `--depth` on `pyrite export collection` as a usage error (#1398).

- `qa check-urls --sample` refuses a negative value as a usage error — exit 2
  with a single `USAGE_ERROR` JSON document naming `--sample` under
  `--format json` — instead of crashing inside `random.sample` (#1399).
  `--sample 0` (all URLs) and positive samples behave as before.

- `pyrite-read tags` and `pyrite tags` now refuse `--limit 0` and negative limits as usage errors instead of returning nothing or every tag (#1414).

- `pyrite links check` and `pyrite links suggest` now refuse `--limit 0` and negative limits as usage errors instead of silently returning a shortened or empty list (#1431).

- `pyrite links discover` now refuses `--limit 0` and negative limits as usage errors instead of silently returning one result (#1439).

- **Worktree setup gives actionable remote errors (#665).** The default
  `origin/dev` path reports a missing origin or preserves Git's fetch error,
  with a project-remote hint for forks without `dev`. Explicit local branch,
  tag, or commit start-points work without an origin. The affected-test diff
  hint also names `--base <REF>`.

- Plugin commands that take an entry id with an optional `-k` (`pyrite sw epic|claim|submit|transition|review|log|check-ready|prioritize`, `pyrite wiki review|quality`, `pyrite social vote`) now find the id the way `pyrite get` does: an id in one KB is found (registry-only KBs included), an id in several is refused as `AMBIGUOUS` with the candidate KBs, and an absent id is `NOT_FOUND`. Before, some picked the first KB, four missed an id held by only one KB, and `social vote` and `wiki review` wrote rows with an empty KB name (#911).

- `sw_backlog` now resolves an epic filter within readable KBs when no KB is supplied. Ambiguous and missing epic IDs produce errors instead of empty results (#1314).

- **Backlog dependencies and epic filters honor the relation from the queried item’s perspective (#1289).** Links written from either endpoint now appear consistently, and duplicate links do not duplicate results.

- Reading a collection's declared fields no longer inserts them into the entry's undeclared metadata dictionary or changes an earlier projection during a later read (#1220).

- Task updates to `claimed` now share the refusal for parents whose subtasks are all resolved. The refusal gives an open-subtask creation command; after adding new work, ordinary claim succeeds.
- Parents at open whose children are all resolved can also record explicit done without a claim; this exception does not change plugin workflow defaults.

- Editing the title or body of an already-claimed parent remains allowed when its children finish; the claim refusal applies to entering `claimed` (#743, #832).

CSV imports preserve the first column of UTF-8 files with a byte-order mark, including title, id, type and tags, instead of silently substituting defaults.

- Entry deletion now reports the indexed inbound links left dangling, scoped to the caller's readable KBs. CLI deletion supports JSON output and explains `--force` when confirmation is unavailable (#1275).

- KB details, health reports and stats now derive entry counts from the index. Registry health uses the same verdict as `index health`, so writes and non-entry Markdown files no longer produce misleading results (#1267).

- Disk errors now include recovery advice even when the caller supplies no suggestion. Search failures point to file permissions and disk space instead of omitting the advice (#1317).

- QA and CI now report malformed frontmatter as an error for each file. `kb validate` includes those files in its drift report and `index sync` shows KB-relative paths (#1269).

Serialize Markdown export frontmatter as YAML so punctuation, multiline titles, dates and string tags remain parseable and retain their values; include the entry type from API records. Preserve zero and false as data; omit None, empty strings and empty lists. Rendering does not mutate the input record.

- MCP tools that locate entries now reject blank or non-string IDs inside a list, even when other IDs are valid. The error names the argument and element before any KB check or handler runs (#1321).

Enforce `"minimum": 1` on `limit` and `"minimum": 0` on `offset` in the `kb_tags` MCP tool `inputSchema`, matching the REST `/api/tags` endpoint and `kb_orient` (#1421).

Escape values a terminal cannot encode in the rich MCP setup report, so a successful configuration change still prints its full result and restart hint.

- MCP now distinguishes tools that require a higher tier from unknown tool names. Refusals include the required tier and advice suited to local or HTTP connections (#1276).

- **CLI pagination bounds (#1386):** `list-entries` and `recent` now reject negative limits, and `list-entries` rejects negative offsets with a usage error.

The CLI outcome guard includes root-context cleanup, retains a refusal reason when stdout was also written, and refuses the shared format option under a standalone non-Pyrite root. Legacy plugin format and environment fallback limits are documented.

- Typer is held below 0.29: Typer 0.29.0, released 2026-11-09, changed its parameter objects so that `.type` is gone, which broke the CLI contract tests and every CI run that installed it.

- `qa validate --entry ID` now finds the entry's KB when none is supplied. Ambiguous and missing IDs are refused instead of silently validating every KB (#1312).

- **`pyrite init --template research` now declares a `source` type (#1384).**
  A research KB created from the template rejected `create -t source` with
  `UNDECLARED_TYPE`, so the works the research cites had nowhere of their own
  to go. The template now ships the same `source` type as
  `intellectual-biography`, writing to `sources/`.

- `sw log` and MCP `sw_create_adr` now save and index their records before reporting success. New software KBs declare the `work_log` type. Existing enforced schemas that lack it receive an explanation without being changed (#1266).

Cancel obsolete merge-group CI runs after their temporary queue branches disappear, so rebuilt groups do not compete with dead runs.

- The import-cycle and fix-commit hooks now work when only `python3` is on PATH. If no interpreter is available they explain how to set up the checkout (#1264).

- A rename no longer moves the entry's file: it keeps its path and name, and only the `id:` changes, so a file at the KB root stays at the root and a hand-made folder stays put (#488, #489). The new id stays readable, updatable and deletable. A rename of an entry whose file is a symbolic link to a file inside the KB is now written through the link, as an update is. A rename frees its old id: creating an entry whose `<id>.md` is held by a different id gets a fresh filename (`<id>-2.md`), and a `file_pattern` name held by another id is refused naming that id.

Release pooled database connection and close fallback session on thread termination (#1100).

- Updates now apply the same model validation as creates, including event dates and importance. Unchanged violations in hand-edited files produce warnings while new invalid values are refused before writing (#1270).

Usage-error handling counts binary stdout writes and resolves format aliases from the parsed command instead of treating every -f as a format.

## [0.26.0] - 2026-10-22

Your files, exactly. The index tells the truth: it keeps one link row per link a file writes, stores a `[[short:id]]` link under the KB's full name, indexes an entry that carries a YAML timestamp, and reads a field wherever the file spells it. `index health` lists the files it cannot read, the index rows no file holds and the frontmatter Pyrite cannot model, and marks the index unhealthy instead of passing. A write changes only what was asked (ADR-0042, ADR-0051): create, update, link, rename and `schema migrate` are operations on the file's own text, so comments, key order, quoting and line endings stay as written, and a request that changes nothing writes nothing. One resolver answers "which KB" on every surface. For instances with more than one user, which stay experimental: a write to a KB entry stays inside the KB root, one landing rule decides where a signed-in user's write lands on every REST route and MCP tool, and the server bounds the size of a request body. The cascade extension, the built-in public site and the Streamlit UI are removed.

**Upgrade notes.** Run `pyrite index build` once after upgrading; link counts change (#979, #1009). A shortname is link syntax only: `-k`, REST `kb=` and MCP `kb_name=` refuse it with `KB_NOT_FOUND` and name the full KB in `did_you_mean` (#952). Removed (#953): the cascade extension (`pip uninstall pyrite-cascade`), the built-in public site and the Streamlit UI; the `deploy/*/create-user.py` scripts give way to `pyrite-admin user create` (#1066). Writes refuse more than they did: a path that leaves the KB root (`OUTSIDE_KB_ROOT`), a field Pyrite manages, an unknown REST key, one field at two spellings, a request body over `max_request_body_bytes` (`413`, default 32 MiB). A KB's new `landing` setting (`canonical` by default, or `review`) decides where a signed-in user's write lands. A single-entry read puts a declared field at its own key, not under `metadata` (#1025). `index health` exits 1 on files it cannot read (#593). `pyrite export --format`, task `-f`, MCP `legacy_error_code` and the search row `distance` key still work and now go in 0.27. Plugin authors: change an existing entry through `KBService.apply_operations`; `KBRepository.save` refuses one. Every change, with the steps in order, is in [Upgrade Pyrite](docs/upgrading.md#upgrading-from-0258-to-0260).

### Added

- **Add or remove one item, or remove a key, without sending the whole field (ADR-0042 decision 1; #955, B6 P3b).** `pyrite update --append tags=gamma`, `--remove tags=alpha` and `--unset extra`; MCP `kb_update` with `append`, `remove` (`{field: item}`; a list value means each item) and `unset` (a list of keys); REST `PATCH /api/entries/{id}` with `op: append | remove | unset` beside the default `set`. The other items keep their bytes: a hand-written link item keeps its spelling, its comment and its extra keys when a link is appended after it (the "appending to a list" example of *How Pyrite edits your files* now passes). `links` and `sources` take item operations on every surface, with an appended link checked as a link; a set of the whole list is still refused. A `null` value is written as `null`; removal is `unset`. `qa fix`'s link and tag repairs and a task's evidence and audit trail (`link_qa_assessment`, `aggregate_evidence_to_parent`, `task update --comment`) now send one operation each instead of a list read through Pyrite's model, so an item they did not name is never respelled.

- **The entry page has a Delete button (#117).** The entry toolbar now offers Delete beside Edit (same visibility, hidden while editing). Confirming is a separate, deliberate step: it names the entry and the KB, and neither a double-click nor a second Enter can reach Confirm, because Delete stays disabled and focus moves to the inert prompt rather than to the Confirm button. The step is positioned outside the toolbar, so opening it does not reflow the row. Confirm cannot fire a second request once deleting, and a 404 is treated as already deleted. On success the reader lands back in the KB the delete request named (`/entries?kb=...`).

### Changed

- The index keeps one link row per link a file writes (#1009). It used to keep
  the first link to each bare target id and drop the rest, so `[[ka:x]] and
  [[kb:x]]` recorded only the link to `ka:x` (`backlinks x -k kb` was empty),
  a second prefix of one target (`[[ops:x]] [[ops-kb:x]]`) was never checked
  by `index health`, and a body `[[x]]` beside a frontmatter link to `x` was
  lost. Two links are now one row only when they have the same target, KB,
  relation and written prefix. **Backlink and outlink counts change**: a
  source that links one entry in two ways is listed once per link in
  `backlinks`, `get` outlinks, the graph, `links check` and the
  `broken_links` count, and `![[x]]` is now stored as a `transclusion` rather
  than a `wikilink`. Rebuild the index (`pyrite index build`) to see the new
  rows for files that have not changed.
  The web backlinks panel and the `backlinks` table list a source once with
  each of its links' relations, and the graph draws one edge per pair of
  entries. Two spellings of one link (`2024` and `'2024'`) keep the first
  one's note. The overlay backend keeps them apart too: one source's
  `[[ops:x]]` and `[[ops-kb:x]]` are two backlinks and two outlinks, and
  backlink and outlink rows carry the written `prefix` so a merge can tell them
  apart (#1062).

- A create now refuses a field Pyrite or the type manages (a task's
  `status_change_log`, `evidence`, `agent_context`, `assigned_at`; an ADR's
  `adr_number`; `file_path`, `provenance`, `extra_frontmatter`) at every
  spelling (top level, dotted `metadata.k`, under `metadata`; an alias of a
  managed field is folded too, though none is registered today) on every
  create path: MCP `kb_create`/`kb_bulk_create`, CLI `create -f`, `task create`
  and the in-process `create_entry`, instead of writing or silently dropping it
  (#1010). Two rules relax this. An in-process owner sets its own field with
  `create_entry(..., owns=frozenset({...}))` (`sw new-adr` names `adr_number`).
  An import (`pyrite import`, `POST /api/entries/import`) drops the keys an
  export carries about the index and location (`kb_name`, `file_path`,
  `indexed_at`, `content_hash`, `created_at`, `updated_at`, `outlinks`,
  `backlinks`, ...) and a type's
  managed fields, and names every dropped key under `ignored` for its entry,
  so an export imports into another KB and nothing is dropped silently
  (#1091; a create stamps new timestamps). The `Ignored:` label prints without
  Rich markup tags shown as literal text, and the key list is escaped as data
  (#1096).
  `pyrite add FILE` still adopts a hand-written file's own values. REST `POST /api/entries` refuses only the
  `metadata` spelling: its body model ignores a managed field sent as a
  top-level key (200, nothing written).

- An item appended to a list copies the quoting of the item beside it at
  every level: `- target: "foo"` gets `- target: "bar"`, not a bare `bar`,
  in block and flow style alike, for any key (an integer key included). A
  neighbour's spelling is used only where it reads back as the value;
  otherwise the emitter's own rule applies (#1023).
  The same holds for an update that inserts an item into an existing list and
  for the item-wise rebuild used when a narrow edit fails its post-check: a
  new item is spelled like the item beside it (the flow rebuild too), and a
  replaced item in that rebuild is spelled like the item it replaces.
  Not copied, and unchanged: a list rewritten afresh because no old item is
  kept, and a changed or new pair in the item-wise rebuild of a mapping, take
  the emitter's own rule.
  Thanks to @ANO3457, whose #1131 this is.

- **The write pages describe the write path that exists (#1031).** `docs/how-pyrite-edits-your-files.md` no longer says an update re-renders the frontmatter: it names the two examples that still fail, shows what a create writes, and gives the `set`/`append`/`remove`/`unset` spelling per surface. `docs/agent-write-path.md` says an undeclared field is written at the top level of the file and has a runnable step for `--append`, `--remove` and `--unset`. MCP `kb_update`'s `tags` and `metadata` descriptions now say that `append`/`remove` add or drop one tag and that a key in `metadata` is the field of that name (ADR-0051).

- **Storage performance:** `list_entries` batch-fetches tags in a single statement using `_get_tags_for_entries` instead of issuing per-row queries, eliminating N+1 tag lookups and reducing statement count from 51 to 2 for a standard 50-entry page (#1044).

- **For contributors:** `verify-red` stays advisory (it is not in `gate` and never blocks a merge) but grades against the merge commit's first parent, so a PR merged since yours was opened is no longer graded as yours, and it names tests-only, inert-only, mixed and empty changes instead of calling all of them "no code change" (#1074, #671). The release dry run (`scripts/release.py <version>`) names and counts each distinct precondition failure once (#889). Thanks to @masyarakatai and @HarshRajSinghania.

- **`zettel_graph` changes what it returns (#523).** `depth` is capped at 3:
  `1`-`3` are accepted and anything else (0, negative, above 3, non-integer)
  returns `{"error": "depth must be between 1 and 3"}` instead of being
  accepted. Each entry under `neighbors` now carries `id`, `kb_name` and the
  hop `depth` it was found at, and is keyed by the bare entry id when it is in
  the KB you asked about and by `kb:id` when it lives in another KB. Callers
  that looked up neighbours by id alone must use the `kb:id` key for
  other-KB neighbours. Neighbours in KBs the caller cannot read are never
  expanded.

- **Frontmatter Pyrite cannot model is refused for writes and reported, with the line (#760).** A file whose frontmatter holds a tagged key (`!!str flag: 1`), a complex key (`? [a, b]`), a duplicate key, or whose root is not a block mapping (`- a`, one flow-style `{...}`) gets no write through Pyrite, body included: an update is refused with `VALIDATION_FAILED` and the reason, nothing written. Such a file is no longer invisible: `pyrite index health` lists them under `unmodellable_frontmatter` ("N file(s) whose frontmatter Pyrite cannot model", id, path, line and reason; a warning), and `pyrite qa validate` (the KB, or one entry) reports one `frontmatter_unmodellable` warning per file with the same id and line. One rule decides the refusal and the listing, so they name the same files for the same reason at the same line. Fix the key by hand.

A create from fields (CLI `create`, MCP `kb_create`/`kb_bulk_create`, REST `POST /api/entries`, the web clipper, `pyrite import` of JSON, YAML or markdown) now writes every field the type's schema declares (`kb.yaml`, the core type's own, and a plugin's `get_field_schemas()` once a plugin declares one): a declared field the caller left out gets its `default`, else `""`, `[]` or `null` by field type, and is validated, given to hooks and indexed like a sent value. A new `person` carries `role` and `affiliations`; a `backlog_item` in a KB made with `pyrite init -t software` carries `kind`, `effort` and `assignee`. A declared field sent empty (`-f kind=`) is written empty instead of dropped or replaced by its default. An empty value (`""`, `[]`, `null`) is now no value to every optional schema check (field types, `validation.rules`, `schema validate`'s protocol types), on create, update, `qa validate` and `index health` alike; a `required` field still refuses it. `pyrite add` and updates add no keys. An update that fills an empty `""` writes the value plain (`kind: bug`, not `kind: "bug"`). The `research`, `intellectual-biography` and `movement` templates' `person` type now declares `affiliations`, the field the model reads, instead of the unread `affiliation`. **Upgrade:** in a KB made from one of those templates, rename `affiliation` to `affiliations` under `types.person.optional` in `kb.yaml`; otherwise each new person file carries both `affiliations: []` and `affiliation: ""` (#86).

- **Breaking: a shortname is link syntax only.** `[[short:id]]` keeps working,
  but `-k <shortname>`, REST `kb=<shortname>` (and `/api/kbs/<shortname>/...`)
  and MCP `kb_name=<shortname>` are refused with `KB_NOT_FOUND`; the refusal
  names the full name in `did_you_mean` when you can read that KB. Use the full
  name. This reverses the REST shortname mapping 0.25.7 added (#912).
  One resolver now answers "which KB" on every surface (#952): an unknown
  name is refused everywhere, for an operator key and auth-disabled too (REST
  and MCP used to let an unscoped caller's unknown `kb` through to a handler
  that answered an empty result), the permissions and worktree routes
  included; a KB you cannot read answers exactly like an unknown one; a KB
  registered after a server started is found (#925); the refusal carries
  `did_you_mean` (near matches from the KBs you can read) and one hint on
  every surface, naming `kb_orient` (MCP) and `pyrite orient` (CLI). A blank
  KB name names no KB (never "not found"); a command that needs one answers
  `VALIDATION_FAILED`; a blank KB *path segment* is refused. REST's
  `KB_NOT_FOUND` body is the central handler's (`retryable`, `hint`,
  `did_you_mean`), and MCP's `legacy_error_code` for it is `NOT_FOUND` on
  every tool, `kb_orient` included, except `kb_update` for an unscoped
  caller (an operator key, auth off), whose call reached the old handler and
  its own old code, `UPDATE_FAILED` (#761); a scoped caller was refused
  before the handler, with `NOT_FOUND`, and still is. The admin-only KB routes (`PUT`/`DELETE
  /api/kbs/{name}`, `reindex`, `default-role`, `publish`, `commit`, `push`)
  answer the same refusal. A KB resolved from the index registry carries
  every attribute of its config.yaml entry (`read_only`, `shortname`), and a
  plugin's MCP handlers resolve through the server's config, so no write
  surface lands a write in a read-only KB. The web resolves a `[[short:id]]`
  prefix to the full name before building a link or calling the API (the
  read view's embeds included), so shortname wikilinks keep working there,
  and a link prefix is looked up among your readable KBs only, by full name
  and then by shortname: a private KB that shares the shortname, or whose
  full name is your KB's shortname, never changes the answer.
  `PyriteConfig.kb_name_for` and `get_kb_by_shortname` are gone (they
  mapped across every KB); the one lookup is
  `services/kb_resolver.readable_kb_named`. A refused
  `sw_create_backlog_item` carries `error_code`; a `kb` row with no `source`
  is a user row for the CLI's registry merge, as it is for the resolver.

- **A new entry's file is written by the same operations as an update (ADR-0042 decision 13; #955, B6 C2).** Every create (`pyrite create`, `add`, `import`, `task create`, MCP `kb_create`/`kb_bulk_create`, REST `POST /api/entries`, the extensions' creates) now builds the file as `---`, `id:`, `---`, the body, and one operation per key of the type's frontmatter in order, through the same writer an update uses, published only if nothing is at the path (two creates of one id still give one file and one refusal, inside and outside git; outside git the refusal comes from the publishing call itself, `os.link` or `O_EXCL`, not from an earlier existence check). The type decides which values a new file gets, never its bytes: no YAML emitter renders the document. Spelling changes in three places only: `id:` is always the first key; an id YAML would misread (`yes`, `123`, `2024-01-01`) is quoted, so it reads back as the id asked for; and every scalar that needs quoting is double-quoted (`date: "2024-02-03"`, an empty string `""`), where the old emitter wrote single quotes.

- **A link is one appended item (#955, B6 P4).** `pyrite link`, `links bulk-create`, `create --link`, MCP `kb_link` and `KBService.add_link`/`add_links` append the new link to the file's `links:` list as one operation, through the same write every update uses: every other key, and every existing link item, keeps its bytes (a hand-written comment, a legacy `to:`/`type:` item, a `since:` key the model does not read), `updated_at` is stamped only where the file carries it, and the publish is compare-and-replace under the momentary lock, so two writers of one entry cannot lose each other's link. Before, the source entry was re-emitted from the model. A write the filesystem refuses (the lock directory cannot be used, the file is hard-linked) is a `STORAGE_ERROR` whose detail goes to the log, not to the client; a lock held too long is retryable.

- **Every write of an entry file is operations on its own bytes (#955, B6 P4).** The last four whole-file writers now name what they change and leave the rest as written: `pyrite rename` sets the new `id:` (and stamps `updated_at` where the file carries it) and rewrites `[[old]]` wikilinks only where they are, in a body or a frontmatter value, keeping every comment and a CRLF file's line endings; `pyrite schema migrate` writes exactly what the migration changed (a key added, changed or dropped, and `_schema_version`) instead of re-emitting the entry, and now actually writes a migration's result rather than only stamping the version; `pyrite ids pin` takes the entry's momentary lock around its write, so a pin and an update of one file cannot interleave; software-kb's `migrate-standards` sets the type and unsets `enforced` whatever follows them on the line, keeps the file's line endings, and refuses to overwrite a file already at the new path. The model's own `save` and markdown emitter are gone: a create's text is built onto a skeleton, and a write that changed meanwhile is a `CONFLICT`. A `created_at` or `updated_at` sent back in another spelling of the same instant (a read's `2026-01-15` for a bare date) is the file's value and writes nothing. A rename either completes or changes nothing: the entry is moved first (a source that changed or a target already taken leaves every file as it was), then every linking file is rewritten; a linker the rename cannot patch (a hard-linked file, bytes that do not decode, a frontmatter that does not parse) is listed in `files_skipped` with the reason, one whose body was rewritten while a wikilink in a frontmatter that cannot be patched as values (it does not parse, or holds an anchor) still names the old id is listed in `files_partial`, neither is fatal, and `pyrite rename` shows both and exits `partial` (3) when either is non-empty; a `[[old]]` inside a YAML comment is a comment and is no longer rewritten. An id a YAML 1.1 reader takes for a boolean by the spec (`y`, `Y`, `n`, `N`) is written quoted by a create and a rename, as `ids pin` already wrote it. `pyrite schema migrate` stamps `_schema_version` only on a result it wrote: a migration that raises is an error in the result and the file keeps its bytes (it is tried again next time), a migration that changes its input in place is written whole, and the command says to run `pyrite index sync` afterwards. A move (rename to a new path, `migrate-standards` into its new folder) publishes the new file and removes the old one as one write under one lock for both paths, removing the old file only while it still holds the bytes read; a source that changed or a target already taken leaves both files as they are. The model's whole-file text reaches no existing entry: `KBRepository.save` writes a new entry only and refuses an existing one (`ENTRY_EXISTS`); an entry is changed through `KBService.apply_operations` alone.

- **An update changes only the fields it names, byte for byte (ADR-0042; #955, B6 P3a; #178, #638, #640).** `pyrite update`, MCP `kb_update`, REST `PUT`/`PATCH /api/entries/{id}` and every in-process update (tasks, `qa fix`, `sw prioritize`) now apply the request as operations to the file's own text instead of re-rendering the whole frontmatter from Pyrite's model: a title edit changes the title's line and nothing else. Comments, key order, quoting, blank lines, list style, a BOM and CRLF line endings stay as written; an untouched bare `yes` is not re-quoted; an undeclared key is written at the top level where the request names it, never nested under `metadata:` (a key the file already holds under `metadata:` is edited there); a legacy link item keeps its spelling and its extra keys; an alias (`actors`/`participants`) is written under the spelling the file uses. `updated_at` is refreshed only where the file already carries it, in the file's own spelling (the `T` or space separator, a `Z`, an offset or none, the fraction's digits, a date-only value; a quoted string stays quoted and a bare timestamp bare), and never added; a timestamp the request sets (`created_at`, `updated_at`) is written as sent, and one that is no instant is refused. A field refused at the top level (`type`, `id`, `links`, `body`) is refused under `metadata` too, since an update writes such a key at the top level. A request that changes nothing writes nothing: the file's bytes and mtime are untouched and the result says `changed: false`. An update never moves a file (#488): only a file with an `id:` line whose type's folder is templated by a field moves, and an unpinned one reports `not_moved`. Two writers editing different fields at the same moment both land: the file is replaced only if it still holds the bytes the edit was computed on, under the momentary lock in the KB's git directory, and a changed file is re-read and re-applied, up to five times, then refused with `CONFLICT` (409 on REST). A KB outside a git repository is written with compare-before-replace and no lock, and the result says `locked: false`. A `before_save` hook may still refuse an update; what it sets on the entry no longer reaches the file. Frontmatter Pyrite cannot model (a tagged, complex or duplicate key, an anchor on the edited key) is refused with the reason and nothing written (#760); so is a result the index could not store. Dropping a stray `body:` key is no longer a side effect of an update (ADR-0042 decision 7).

- **A timestamp a caller sends is written as sent, and accepted only when YAML reads it as one (#990, #991).** `created_at` and `updated_at`, and no other key (`date` is written as sent, #1027), take, on the CLI (`--field`) and REST, exactly what the loader reads back as a date or timestamp (MCP `kb_update` sets a top-level `created_at`/`updated_at` argument aside and lists it in `ignored`; inside the `metadata` envelope the same rule applies): `2026-10-02`, `2026-10-02T12:00:00Z`, `2026-10-02 12:00:00 +05:00`, `2026-10-02T12:00:00+5:30`, a fraction. Forms 0.25.8 accepted through `parse_datetime` and wrote as something else are refused now: `2026-10-02T12:00Z` and `2026-10-02 12:00` (no seconds), a week date (`2026-W40-1`), a compact date (`20261002`), an hour-only time, a one-digit month (`2026-1-5`), a compact offset (`+0530`), `yesterday`. The one exception is what an HTML `datetime-local` field sends, `2026-10-02T12:00`: it is accepted and written as `2026-10-02T12:00:00`. The `updated_at` stamp keeps every zone form the loader accepts, spacing included (`+5`, `+5:30`, `+0530`, `12:00:00 +05:00`, `12:00:00 Z`), and a fraction's digit count in a CRLF file; an in-process `date` is written as a date. A templated move whose target already holds a file is reported as `not_moved` with the KB-relative target (the update itself is written, at the file's own place), on the CLI's default output as in the machine formats, never as a raw error with an absolute path. `search_by_tag` matches a tag spelled as the file writes it (`2026-01-02 10:00:00`, `2024-01-01T10:00:00Z`) against the one spelling the index stores.

- **`metadata` is not a field (#994, ADR-0051).** ADR-0051 amends ADR-0042 decision 6: `metadata.k`, in a file or a request, is a second spelling of field `k`, one level only, the same as an alias. Every update refusal (a managed field, `type`, `id`, `body` as a key, a link item's shape) is decided on the field a path denotes, whatever its spelling, depth or surface (service, MCP `kb_update`, REST `PATCH`/`PUT`, CLI `--field`/`--append`/`--remove`/`--unset`), and a request path is parsed once at the boundary, so a key such as `status_change_log[0]` or `metadata.id` inside the `metadata` envelope is the field it names. A request that names one field at two spellings with different values is refused (the #720 rule, extended from aliases to every spelling). Create refuses a managed field sent inside the `metadata` envelope, on REST `POST`, MCP `kb_create` and the service; a declared field or an alias sent there lands at its own key, for typed entries too (#1108, #1145). A file that spells a field twice is reported: `index health` gains `double_spellings` (`{kb, id, field, spellings}`, status `warning`) and `qa validate` the rule `field_spelled_twice`; an update of that field is refused until one spelling goes, and `qa fix` merges a pair whose values agree into the field's own top-level spelling. The model and the index row read such a file the same way (the field's own name first). `aliases` is its own index column: a read spells it where the file does (never under `metadata` for a top-level `aliases:`), and a wikilink resolves by a top-level alias.

- **Four deprecations promised for "the next release" are now removed in 0.27.** Each still works in 0.26, and each warning now names 0.27: `pyrite export --format`/`-f` as an alias for `--target` (use `--target`); `-f` as a short form of `--format` on the task commands (use `--format`); the MCP tool responses' `legacy_error_code` (use `error_code`); and the `distance` key on search result rows (use `similarity`).

**For plugin authors:** a `before_save` hook's changes no longer reach an
update's file. Create still persists the returned entry, a known implementation
gap, not a supported way to compute fields. Use hooks to refuse invalid writes;
derive computed values at read or index time under `derived`. The authoritative
lifecycle contract is `PyritePlugin.get_hooks` in `pyrite/plugins/protocol.py`.

- **The merge queue tests on Python 3.13 only; the push to `dev` tests 3.11 and 3.12.**
  Each commit is still tested once on every supported interpreter, but a merge
  group is a third the size, so it finishes inside the queue's check timeout
  when runners are scarce. A failure that shows only on 3.11 or 3.12 now turns
  `dev` red after the merge instead of blocking it. Pull requests still test
  on 3.12 (all three when they touch test infrastructure).

The server now limits the size of a request body, an import upload included,
to `settings.max_request_body_bytes` (default 32 MiB; environment variable
`PYRITE_MAX_REQUEST_BODY_BYTES`). A larger request is answered `413` with
`code: PAYLOAD_TOO_LARGE` and nothing is written; raise the setting or split
the file to import more. An import file that cannot be read in its format now
answers `400 PARSE_ERROR` with a message naming the format; the parser's
detail goes to the server log.

### Removed

- **The cascade extension is gone (#953).** `extensions/cascade/` (the `cascade-research`, `cascade-timeline` and `cascade-solidarity` KB types; the `actor`, `cascade_org`, `cascade_event`, `timeline_event`, `theme`, `victim`, `statistic`, `mechanism`, `scene` and `solidarity_event` types; the `pyrite cascade` commands; the `cascade_*` and `solidarity_*` MCP tools) is deleted. The cascade public site moved to Hugo. Run `pip uninstall pyrite-cascade` in the environment that had it: nothing removes the stale entry point for you, and `pyrite extension list` keeps naming it until you do. A KB still registered with one of those KB types is still a KB: its files read and write as generic entries (a new entry lands at the KB root, since the preset subdirectories such as `events/` and `actors/` were the plugin's; declare `subdirectory:` per type in `kb.yaml` to keep them), and `pyrite orient -k <kb>` (`notices`) and `pyrite index health` (`removed_extensions`) say so in one sentence instead of leaving the types silently undeclared; a KB of any type that still holds `timeline_event`, `actor` or another cascade type gets the same sentence naming them. For investigative types, install journalism-investigation and set `kb_type: journalism-investigation`; the `member_of`/`has_member` and `funded_by`/`funds` relations that journalism-investigation's connection hook writes moved into that extension.

- **The built-in public site is gone (#953).** `/site`, `/site/search`, `/site/sitemap.xml`, `/viewer`, the live `/sitemap.xml` and `/robots.txt`, `POST /api/site/render`, the `site_cache` field of `POST /api/index/sync?wait=true`, the web app's "Render Site" button and `SiteCacheService` are removed, with their templates and the `jinja2` dependency. An instance has no crawlable surface any more (the maintainer's decision on #953): readers use the web app behind `pyrite serve`, and the supported way to make a KB crawlable is a static site built from the KB's files with Hugo or Astro, deployed on its own. A `site-cache/` directory left under `PYRITE_DATA_DIR` by an older version is inert and can be deleted. `PYRITE_SITE_CSP_EXTRA` / `settings.site_csp_extra` stays: it extends the web app's Content-Security-Policy, which it already did.

- **The Streamlit UI (`pyrite/ui`) is gone (#953).** It was never in an extra or a command, and the SvelteKit web app served by `pyrite serve` replaced it. Nothing in a KB or a config referred to it, so nothing to migrate; `pip uninstall streamlit` if you installed it only for Pyrite.

### Fixed

- An extension's command group is registered whichever module the process
  imports first: `pyrite` mounts plugin CLI groups when the app is first used,
  not while `pyrite.cli` is still importing (#1000, #1109).

- The API documentation now shows the package version instead of always showing
  `0.12.0` (#1005).

- `pyrite link`, `add_link` and `add_links` compare a target with a hand
  file's `links:` item as the text the index stores it, so `pyrite link src 1`
  against `target: true` is a no-op instead of writing a second item (#1022),
  and a file's `kb: ops` (a shortname) is the same link as `--target-kb ops-kb`.
  A frontmatter link to a timestamp id (`target: 2024-01-01 10:00:00`) now
  resolves to the entry with that id. The service-level tests are ported from
  @slophisticated's #999.

- `kb_update` (and REST `PUT`) refuse a whole `kb_get` envelope sent back as
  `entry`, and leave the file untouched, instead of writing it into the entry
  (#1024). Send the contents of `result["entry"]` at the top level.

- **A field spelled only under `metadata:` is read (#1025, #51).** ADR-0051 made `metadata.k` a second spelling of field `k`, and every write already landed where the file spells the field; the reader now reads it there too. A file with `metadata: {importance: 8}` and no top-level `importance:` reads 8 in the model, the index row, `pyrite get`, MCP `kb_get`, REST `GET /api/entries/{id}` and search, so `update -f importance=8` then `get` agree; `metadata.links` is indexed as outgoing links and backlinks, and `pyrite link` appends there instead of refusing. The hand-written list of five keys lifted out of `metadata` (`rank`, `effort`, `kind`, `status_reason`, `parked_awaiting`) is replaced by one rule: every field the entry's type declares is read at its own name, and a key the type does not declare stays under `metadata` and is no longer lifted (`rank` on a type that has no such field). `parked_awaiting` is a declared field of a task, so task reads keep it at the top level. `provenance`, which no read carried, is read like every other field.
- **A single-entry read spells each field once, at its own name (#1025).** In `pyrite get`, MCP `kb_get` and REST `GET /api/entries/{id}`, `metadata` now holds only keys the entry's type does not declare: a declared field the row keeps in its `metadata` bag (a task's `evidence`, `status_reason`, `dependencies`, `agent_context`, `status_change_log`, a backlog item's `rank`, an event's `actors`, `provenance`) appears at its own key and no longer under `metadata`. A client that read `metadata.evidence` or `metadata.status_reason` from a single-entry read must read the key at the top level. A read echoed back through REST `PUT` or MCP `kb_update`, with a key added or a field edited, is written as before. A file spelling a field twice keeps the nested value under `metadata` in the read; a field the file spells only under `metadata` leaves it whatever the index column made of the value (`metadata: {importance: '8'}` reads `importance: 8` once). REST `GET /api/entries/{id}` now carries every key the read returns, the same key set as MCP `kb_get` and the CLI (plus its `participants: []` default on a type without that field), for anonymous readers of a public KB too (its fixed field list dropped a field with no slot, so `status_reason`, `evidence`, `rank`, `provenance` and the like would have vanished from REST once they left `metadata`). The index row (`db.get_entry`, `db.list_entries`, the shape the plugins read) is unchanged.

- **Every `--append` and `--remove` pair on `pyrite update` is applied, in order (#1035).** `pyrite update x -k kb --append tags=a --append tags=b` appended only `b`: the CLI kept one value per field and the last pair won. A field named twice now collects each item in the order given, for `--append` and `--remove` alike. As before, a request's appends are applied before its removes.

- **A file whose frontmatter Pyrite cannot model is refused on `get` and `update` alike, on the CLI, MCP and REST (#1035, #760).** A tagged key, a complex key, a duplicate key or a root that is not a mapping answers `VALIDATION_FAILED` with the reason and `(line N)`, where `get` used to print a `TypeError` traceback (CLI, MCP `INTERNAL`, REST 500) and a duplicate key or non-mapping root answered `NOT_FOUND` (and `update` of a tagged or complex key answered `NO_OUTCOME` on the CLI). A read is refused only when the file has no readable fields: a flow-style root still reads, and a `!!set` value is a refusal, not a `TypeError`. A duplicate-key or non-mapping-root file is found by `<id>.md`; nothing is written.

Scope `pyrite search -k X`'s staleness probe to X: it no longer walks or stats files of other KBs (#1041).

- **Wikilinks with `%`, `_`, or backslashes in their titles now resolve only to literal title matches (#1054).**

- The whole-index graph chooses its nodes by entry id *and* KB, as the
  centered walk already did: with `ka/s` linking `[[x]]`, `kb:x` no longer
  appears as an unlinked node and takes a slot of `limit` (#1058).

Pages a 0.26.0 reader follows now work as written: the self-host setup creates its admin with `pyrite-admin user create` (the `deploy/*/create-user.py` scripts, which opened the wrong database, are removed), `deploy/selfhost/seed.sh` and `deploy/ink/seed.sh` pass the KB with `-k`, and the README, getting-started, configuration, upgrading, MCP client, JSON-contract and plugin-tutorial pages are corrected (#1066).

- `POST /api/entries` refuses a top-level key its body does not know, naming it
  with 400 `VALIDATION_FAILED`, instead of dropping it and answering
  `created: true` with no warning: a managed field sent at the top level
  (`evidence`, `status_change_log`, `provenance`) can no longer vanish
  silently (#1090). The `metadata` envelope spelling is refused by the
  service, as before (#1010).
  The web New Entry form now sends its Status input in `metadata`, so it is
  not refused. Thanks to @ANO3457, whose #1124 this is.

- A create or import that asks for `lifecycle: archived` writes the key
  instead of dropping it and answering as if the entry were active: the base
  field is restored when the entry is built, as the loader already did for a
  file (#1097). A file that never had the key still does not grow one.
  This holds for `note`, `event`, `person` and a kb.yaml-only type, for a
  `lifecycle` sent at the top level and for one sent inside `metadata` (the
  REST shape), and a value `update --lifecycle` takes, a create takes too.
  Thanks to @ANO3457, whose #1127 this is.

- Resolve the config file path at call time in `pyrite config`, `pyrite-read config`, and `pyrite-admin config show` (#1100).

- `embedding_service.is_available()` answers from the import system's finder
  instead of importing sentence-transformers and torch: every CLI, server and
  test path that asks saves about 300 MB of work per process. A package the
  finder can see but whose import fails is now named at the first model load,
  with the install line (#1101).

﻿- Editing a KB's description or type through the API is refused when an
  operator defined that KB by hand in `config.yaml`: the change used to answer
  200 and revert on the next save or sync. Edit `config.yaml` and restart
  (`KB_DEFINED_IN_CONFIG`, #1116).

- **CI job timeouts:** All jobs in `.github/workflows/ci.yml` now declare `timeout-minutes` (adding bounds to `changes`, `kb`, `shard-report`, `mypy`, `frontend`, `experimental-issues`, and `gate`) and `test_ci_jobs_have_a_job_timeout` prevents new unbounded jobs from running for GitHub's 6-hour default (#1154).

Report pending git changes relative to KB directory for sub-tree knowledge bases. Fixes #1223.

Look entries up by id without parsing the whole KB: a miss in `create`'s exists check, `delete` and `update` now reads each file's raw text and parses only the files that could hold the id, and a create looks the id up once instead of twice (on 2,013 files, a create went from about 10 s to about 0.1 s). Files whose id comes from their title (no `id:` line) are still parsed on every miss, as is every file in a KB with schema migrations to apply. `get -k <kb>` of an id no index row or file name knows now finds a file renamed by hand before the next sync, as `create` already did; `get` with no KB named still looks only at files named like the id in each KB (#135).

- **`zettel_graph` now honours `depth` (#523).** `depth: 2` or `3` used to
  return only first-hop neighbour links; it now expands readable neighbours hop
  by hop, visiting each entry once, so cycles do not repeat.

- **`index health` reports files it cannot read, and index rows no file holds (#593, #1118, #1119, #1147).** `unreadable_files` lists a file it cannot read (including one in a folder the process cannot search) and a path `index sync` lists but cannot read: a dangling or looping symlink, or a non-regular file. `orphaned_entries` lists index rows whose id no file holds any more. Either marks the index unhealthy instead of silently passing. `pyrite-admin index health` and QA's index check use the same verdict as `pyrite index health`: duplicate ids, content changes and error-severity off-list values no longer read healthy there, and QA reports an index whose only defect is orphaned entries. **Behaviour change:** a file with an encoding or permission failure used to be listed under `malformed_frontmatter` (status warning, exit 0); it now moves to `unreadable_files` (status unhealthy, exit 1). Thanks to @sb123sb123, whose #629 this is.

When the embedding model cannot be loaded, queued entries remain pending and do not consume retry attempts. The embed command reports one actionable recovery message. (#594, #1117) Thanks to @sb123sb123, whose #654 this is.

QA stale and compact reports preserve machine-readable output without terminal wrapping or markup, including empty CSV results. URL checks report database failures in URL collection as structured errors instead of claiming no URLs exist, with database locks retaining retryable status. (#746, #1136) Thanks to @ANO3457, whose #746 this is.

- An update is refused only for a violation it causes: a schema violation
  already in the file (a multi-select holding a scalar, a number out of range, a
  missing required field), in a field the request does not name, is now a
  warning with the write's result instead of a `SCHEMA_VIOLATION`, on every
  surface. A request that sets the field to another bad value, or triggers a new
  finding, is still refused; create stays strict (#676, ADR-0042 decision 8).

- **`pyrite qa validate` reports a file whose `title:` is a list, a mapping or NaN (`non_string_title`) (#711).** Such a title cannot be indexed, so the loader refuses it before an id can be derived; the check reads each file's own frontmatter and names the path to fix. A scalar title (`title: 2024`) is stringified at load and is not reported.

- **Markdown import detects .md files automatically, and stream mode only splits when the next entry key is on the immediately following line (#756).** Edits that refuse malformed or unterminated YAML frontmatter now say why.

- **`pyrite mcp-setup` names the real reason it cannot print a restore command (#841).** After a failed change, the report blamed env or other keys even when the previous entry held a NUL or was not an object. Thanks to @ANO3457, whose #926 this is. (#1114)

- **`pyrite task create` now works in KBs made by `pyrite init -t software` or `-t zettelkasten` (#860).** Those templates now declare the `task` type (deepcopy of `TASK_KB_PRESET["types"]["task"]`, `subdirectory: tasks/`) and ship a `tasks/` directory. If you have an existing software or zettelkasten KB, add the `task` entry under `types:` in your `kb.yaml` (same shape as the preset: `description`, `required: [title]`, `optional`, `subdirectory: tasks/`) and create the `tasks/` directory.

- **`pyrite links discover` and `links batch-suggest` refuse an unknown `--mode` (#867).** They used to answer as keyword with exit 0. The CLI now exits 1, MCP returns a refusal and REST answers 400 (maintainer decision 2026-10-17: REST validation errors answer 400 per `docs/json-contracts.md`), each naming the three valid modes (`keyword`, `semantic`, `hybrid`).

- `pyrite index build --with-attribution --since <commit>` (and a `repo pull`
  that reindexes) re-reads the changed files of a KB that lives in a repo
  subdirectory again. `git diff --name-only` prints repo-root-relative paths,
  so the KB's prefix is now stripped before a path is joined onto the KB, as
  `get_file_log` already did (#898).

- An exclusive save whose `os.link` created the target but reported an error
  (EIO, or EEXIST on an NFS retransmit) now checks whether the target is the
  temp file's inode and treats that as the publish it is, instead of raising
  `FileExistsError` with the new file already at the target (#914).

- **`pyrite search` refuses an unknown `--mode` (#917, #964, #1006, #1123).** It used to answer as keyword with exit 0. Now `SearchService.search` raises `ValidationError` naming the three valid modes (`keyword`, `semantic`, `hybrid`) before any leg runs: the CLI exits 1 in every format (the rich format used to answer a refused mode with a file search and exit 0), MCP answers `VALIDATION_FAILED`, and REST answers 400 (maintainer decision 2026-10-17: REST validation errors answer 400 per `docs/json-contracts.md`).

- **A corrupt or truncated `index.db` now refuses with `STORAGE_ERROR` instead of a traceback (#922).**
  Every CLI command that touches the index (`get`, `create`, `search` in every
  mode, `backlinks`, `index sync`, `index build`, `index health`, `db backup`,
  `kb validate`, and the rest) now exits `1` with a structured `STORAGE_ERROR`
  refusal naming the index path and pointing to `pyrite index build` to
  rebuild from the Markdown source of truth. A healthy index is never
  refused: the page-count check is skipped while a non-empty `-wal` is
  present (a checkpoint in progress) or when the header count is not current.
  `kb validate` is a check command, so an unreadable index exits `1` rather
  than answering `0` from the YAML alone.
  Known limit: damage inside an interior page that the header check does not
  see surfaces as a `sqlite3.DatabaseError` in the middle of a command; only
  `search` maps it to `STORAGE_ERROR`, the others exit `1` with `NO_OUTCOME`.
  Thanks to @aazminu, whose #1017 this is.

- Every CLI command that takes a KB (`-k`/`--kb`, `--target-kb`, a positional
  KB) refuses a name that is not a KB with `KB_NOT_FOUND`, exit 1, before
  reading or writing anything (#924, #952). `tags`, `timeline`, `recent`,
  `list-entries`, `task list`, `qa validate`, `qa checkers`, `index build|sync|embed`,
  `pyrite-read tags`, `sw backlog` and the other extension commands answered an
  empty result and exit 0; `get`, `update`, `delete` and the task commands
  reported the entry, not the KB. A shortname there is refused with the full
  name suggested. The check is one helper in `pyrite.cli.context`
  (`require_kb` and `cli_context(kbs=...)`), and
  `tests/test_kb_walk_cli.py` walks every command of `pyrite`, `pyrite-read` and
  `pyrite-admin` to prove it.

- **Re-indexing a hand file no longer rewrites its links on every pass (#927).**
  A hand file's link fields are whatever YAML read — `target: 2024` is an
  integer, `relation: true` a boolean — while the link index stores them as text.
  The comparison keyed on the raw value, so it never matched the stored row: the
  link was deleted and re-inserted every pass, and a file holding both
  `target: 2024` and `target: '2024'` gained a duplicate row each time (2, 3, 4,
  5...). The index now compares every part of a link the way SQLite stores it, so
  a re-index matches the row it wrote last time, two spellings that store alike
  collapse into one link (the first note wins, as it already did for identical
  string targets), and a duplicate no longer leaves spares behind. A null field,
  or one that is a list or a mapping, is still refused rather than stored. Thanks also to @slophisticated, whose #999 fixed the same issue in parallel.

- **`kb add` no longer scaffolds a KB you already built (#945).** Registering a
  directory that already has a `kb.yaml` left it alone, so a hand-maintained KB
  gained `_templates/` and an empty directory per entry type the moment it was
  registered with `--type`. Scaffolding still happens for a directory that is
  not a KB yet.

- **An entry carrying a YAML timestamp is indexed (#951).** An entry with `date: 2025-06-01T00:00:00+00:00` (an ADR, an event, a task's `start_date`, `end_date`, `due_date` or `assigned_at`), a source whose `date` is a timestamp, or a tag that reads as one, was skipped by `index build` and `index sync` with only a log warning, because the loader's timestamp type could not be bound to the index; the entry was invisible to `get`, search and lists. Every such value is now bound as text in the one form the index has always stored, `2025-06-01` or `2025-06-01T00:00:00+00:00`, whatever the file's spelling, so rows indexed before this fix still sort with the new ones; a tag spelled like a timestamp and a source's date are stored and read in that one form too, so an index built before the upgrade and one built after hold one tag, not two (#987). A read of the entry reports its own fields as the loader keeps the file's spelling (`2025-06-01T00:00:00+00:00` for a file spelled with `T`, `2025-06-01 00:00:00` for one spelled with a space; a `Z` reads back `+00:00`), not the index's; a value under `metadata:` is returned as the index's JSON spells it (`T`).

`pyrite ci` now validates KBs added with `pyrite kb add`, as `qa validate` does, and never passes a KB it did not read. **Behaviour change:** `ci` with no KB in `config.yaml` or the registry now exits 1 with `NO_KBS_TO_VALIDATE` (it exited 0 and printed `pass`). `ci` and `qa validate` also report an `index_out_of_date` error for a KB whose files the index does not match (for example one added with `kb add` and not yet indexed), with the remedy `pyrite index sync -k <kb>` (#960).

- **A model's `confidence` of `NaN`, infinity or a value outside 0 to 1 is
  refused (#1055).** Tier 2 QA accepted it on a failed rubric item, and
  `pyrite ci --format json` then wrote `NaN` or `Infinity`, which strict JSON
  parsers reject. The entry is now `evaluation_failed` with the reason, as for
  a confidence that is not a number.

- A `[[short:id]]` link is indexed under the KB's full name, as ADR-0049 says
  (#952, #979): the index used to store the prefix as written, so backlinks,
  the graph, `index health` and `qa check-links` called every shortname link
  broken while `resolve_entry` found it. A frontmatter `links:` item's `kb`
  resolves the same way. The prefix as written is kept beside the resolved
  name (`link.target_prefix`, index migration v28), and `index health` warns
  with `links_stale_kb`: link rows that point at a different KB than their
  file's prefix names now, so a rebuild would rewrite them. Two causes: a row
  indexed before this change (still naming a shortname), or a shortname
  renamed or added in config since the file was indexed (`index sync` does not
  re-read an unchanged file). **Run `pyrite index build` after upgrading**, and
  after changing a shortname; it re-reads every file and clears the count. A
  prefix that names no KB is stored as written and counted in `broken_links`,
  not `links_stale_kb`: a rebuild would write the same row.
- `pyrite batch-read kb:id ...` resolves the KB in each spec before reading
  anything (#952): an unknown KB or a shortname in any one spec refuses **the
  whole call** with `KB_NOT_FOUND` (exit 1, the full name suggested), where it
  used to read the other specs and list that one under `not_found`.

- MCP `kb_read_body` and `kb_delete` answer a missing entry with
  `ENTRY_NOT_FOUND` and a KB that does not exist with `KB_NOT_FOUND`, both
  `retryable: false`, as `kb_get` and `kb_update` already do (#761). Their old
  codes stay in `legacy_error_code` for one release: `NOT_FOUND` for
  `kb_read_body`, which answered everything with it, and for `kb_delete`,
  whose missing-KB refusal was already `NOT_FOUND`; `UPDATE_FAILED` continues
  for an unscoped `kb_update` (#981, #984).

Honor Accept quality weights and explicit q=0 exclusions, including JSON-first headers and media-type wildcards, instead of sending a representation the client rejected.

- **`pyrite-admin repo fork` works again (#785).** It called a service method that no longer exists. It now forks and subscribes through the fork-and-subscribe service, names the forked repository, and exits 1 with `FORK_FAILED` when the fork fails. Thanks to @ANO3457, whose #800 this is. (#1112)

Run remaining synchronous authentication endpoint database operations in FastAPI worker threads so SQLite write locks do not block unrelated requests. (#812)

Checkout setup verifies core and every extension import from the selected worktree, including before reusing an install stamp.

Core-written transclusion and references relations now declare their inverse names; legacy related is a related_to alias. Backlink queries report declared inverses immediately, without rewriting stored rows.

Extension verification shares the runtime plugin loader, rejects nameless plugins, keeps diagnostic warnings off JSON stdout, moves text-mode verification warnings to stderr too, and documents exit 3 for missing entry points. (#803)

- Declare typed return signature for `GitService.get_status` and resolve hook context typing (#1047).

GraphView initializes once, uses the latest graph during asynchronous loading, and avoids creating an instance after unmount. (#802)

- Investigation events loaded from `participants:` now expose the same people through `entry.actors`. Canonical `actors:` values still take precedence when both keys are present (#698).

- The journalism-investigation MCP tools `investigation_create_entity`, `investigation_create_event`, `investigation_create_claim`, `investigation_log_source` and `investigation_promote_claim` create their entries again; over a server they answered "No KB service available" to every caller. `investigation_start`, `investigation_ftm_import` and `investigation_bulk_edges` called over MCP now write their entries as files, not as index rows only. `investigation_start` links an initial entity that already exists, or is listed twice, instead of failing after the investigation was written: the investigation's body gains an `## Initial Entities` section of `[[links]]`, and an existing entity of another type is linked as it is and reported (`requested_type`, `warning`); and `investigation_bulk_edges` reports a refused edge and goes on with the rest of the batch.

Invite code management verifies the session cookie so admins can create, list and revoke codes; non-admin and anonymous callers remain refused. (#808)

- **`PUT /api/kbs/{name}` no longer erases a KB's metadata field you did not send, and no longer drops what it cannot apply (#521).** Sending only `description` used to fail with a database error, and sending only `kb_type` wiped the description. An omitted field is now left unchanged and `description: null` clears the description. A `kb_type` that is `null` or blank, a key the route does not take (a typo, or `default_role`, which has its own route), a value of the wrong type, or a body that is not an object is refused with `VALIDATION_FAILED` and nothing is written; it used to be stored or silently ignored with `"updated": true`. Thanks to @ANO3457, whose #833 this is. (#1111)

Whole-KB QA validation now runs the named deterministic rubric checkers from
`kb.yaml`, as single-entry validation does. Missing and broken checker bindings
are reported instead of silently passing; existing identical SQL findings are
not repeated. This also applies to `ci`, MCP and REST callers of `validate_kb`.

The uvicorn app entry point configures logging lazily, while imports and create_app leave embedding hosts unchanged.

- CLI `NO_OUTCOME` errors report an exit code only for `SystemExit` or Click `Exit`; arbitrary exception attributes such as SQLAlchemy's documentation code are no longer mislabeled as exit codes (#1014). Thanks also to @HarshRajSinghania, whose #1016 picked up the same issue.

Reading entries with YAML infinity in integer fields uses the existing invalid-value fallback instead of raising OverflowError and losing access to the entry. Source frontmatter is not rewritten.

CLI input paths refuse empty, FIFO and device inputs before reading; init validates schema-file even when the KB already exists. (#1165)

`ids pin` compares the temporary file's owner/group with the original, preserves them or names the group in its refusal, and documents extended attribute, ACL and final rename limits.

- REST entry updates that change no file no longer broadcast `entry_updated`, avoiding unnecessary client refreshes (#1089).

Task claim-release refusals now point to `pyrite task reset`, including a structured suggestion in CLI JSON and MCP errors. Transition rules and reset behavior are unchanged.

URL QA treats malformed or unreadable cache data as cache misses, preserves valid sibling records, and refuses cached values with invalid field types instead of crashing or reporting false success.

Retry source URL liveness checks with GET when a server refuses HEAD with 405 or 501; other HTTP errors remain broken sources and the response body is not downloaded.

Wikilink resolution matches complete alias values instead of substrings or SQL
wildcards. `Sync` no longer collides with `Sync Weekly`; top-level and legacy
metadata alias spellings retain case-insensitive matching and read-scope checks.

- YAML bulk import accepts its documented bare list of entries and treats an empty document as zero entries, without weakening the mapping requirement for entry frontmatter (#1216).

### Security

- Writes to a KB entry whose path leaves the KB root are refused, with the new code `OUTSIDE_KB_ROOT` and nothing written: an entry file, or a folder on its path, that is a symbolic link to somewhere outside the KB's folder, or a configured path that leads outside it. The writer opens each folder beneath the KB root without following a link, so a folder swapped for a link during a write is refused too, and `ids pin` writes through the same code. This covers create, update (and `qa fix`), rename, delete, `schema migrate`, the reconcile move and software-kb's `migrate-standards`. An update used to write through such a link to its target; it is now refused. A link whose target is inside the KB is still written through and stays a link.
- A rename (and `migrate-standards`, and the reconcile move) of an entry whose file is a symbolic link is refused with the reason; the link's target is never removed. Replace the link with the file it points to, then rename.
- A write to an entry file with more than one hard link is refused (`STORAGE_ERROR`, with the reason) in a KB outside git too, as it already was under git: outside git it used to be written in place, through every name. Removing one name of such a file is still allowed. Break the link (copy the file over itself) to write it.

- A KB's `landing` setting in the config file (`canonical`, the default, or `review`) now decides where a signed-in user's write lands, the same way for every REST write route and every MCP tool, core and plugin. On a `review` KB the write lands in that user's change set or is refused (`LANDING_REFUSED`); it never reaches the KB's own files. On a `canonical` KB every authorised write lands on the KB's files, so the four entry routes no longer send a non-admin's write to a per-user worktree on their own. A signed-in global admin is the operator and always lands canonical. On a `review` KB, `sw_review` and `POST`/`DELETE /api/reviews` now answer `LANDING_REFUSED` for a non-operator, because a review verdict is a database record the change set cannot carry through its merge.

## [0.25.8] - 2026-10-16

Commands say what they did, and refuse what they cannot do before acting. The write commands join the outcome contract (ADR-0046): one JSON result by default and an exit code that means it. A usage error is a JSON refusal with exit 2. A malformed request, an unknown `--format`, a directory or missing input file, or an id held by more than one KB is refused before anything is written. A single-entry read returns what the file holds now, not what the index last saw. Search rows are lean and every search says how strong its match is. Index health follows the KB's declared types and reports type-name drift.

**Upgrade notes.** `pyrite search` and `pyrite-read search` return lean rows by default; `--fields '*'` or `PYRITE_SEARCH_FIELDS='*'` brings back the full row (#54). `pyrite create`, `add`, `update`, `rename`, `link` and the `pyrite links` commands print JSON by default; pass `--format rich` for text. Usage errors are now JSON on stdout with exit 2, not text on stderr. `pyrite export collection|site --format` is deprecated in favour of `--target` and goes in 0.25.9. An id that two KBs both hold is refused without `-k`, where it used to answer from the first KB. The Postgres backend is marked experimental. MCP `kb_get` and `kb_update` answer `ENTRY_NOT_FOUND` / `KB_NOT_FOUND`; the old code stays in `legacy_error_code` for this release. **For plugin authors:** an out-of-tree search backend's `search_semantic` now takes `min_similarity` and `kb_names` instead of `max_distance`, and must return `similarity` on each row. There is no shim, so the old signature fails with a `TypeError` on the first semantic search (see Changed).

### Added

One heavy test run at a time per machine (#168): `scripts/test-affected --run` (and so the pre-push hook), `scripts/verify-red.sh` and the new `scripts/e2e.sh` (which `npm run test:e2e` now calls) take one lock per user, `~/.cache/pyrite/heavy.lock`, shared by every worktree. A second run waits in arrival order, naming the holder, instead of running beside it; the lock is let go only when the run's command has ended, and a killed holder never leaves a stale lock (the next run waits for the command it left running, then starts); `PYRITE_SUITE_LOCK_SKIP=1` skips it and CI takes none. `PW_WORKERS` sets local Playwright workers, and `scripts/machine_ok.sh` gives the conductor's health step a load/memory check with an exit code.

Index and KB health report exact case, underscore and space variants of entry type names per KB, with counts and declared spellings. Drift is a warning only and never rewrites content. Reports are bounded to 100 groups and 50 spellings per group and include totals and truncation flags; type aliases and rewriting are not implemented.

Add a documentation index grouped by reader, link the first tutorial and design principles from entry points, and guard documentation coverage and relative links.

### Changed

`links discover`, `links batch-suggest` and the `kb_discover_neighbors` / `kb_batch_suggest` tools (and their REST routes) now leave out entries that have no body and no summary (blank after trimming whitespace), so title-only stubs no longer fill the suggestions (#200). The exclusion is applied inside the search query, so `limit` results still come back when enough entries qualify. Pass `--include-empty` (CLI) or `include_empty` (MCP, REST) to get them back. `kb_search` is unchanged: search hides nothing.

**`pyrite search` and `pyrite-read search` results are lean by default (#54).** Each result row now carries `id`, `kb_name`, `entry_type`, `title`, `snippet` and the score the mode produced (`rank` for keyword, `similarity` for semantic, `rank`, `rrf_score`, `similarity` and `legs` for hybrid); it used to carry every index column (`file_path`, `summary`, `metadata`, `created_at`, `updated_at`, `indexed_at`, `created_by`, `modified_by`, `date`, `importance`, `status`, `location`, `lifecycle`) and, in hybrid, `distance`. The page-level keys (`match`, `match_basis`, `legs_run`, `keyword_match`, `warnings`, `query`, `count`) are unchanged. **To get the old output back: `--fields '*'`, or `export PYRITE_SEARCH_FIELDS='*'`** for every search in that shell; a comma list (`title,date,status`) picks fields, and `--fields` wins over the variable. `--fields '*'` now means every field on every CLI command that takes `--fields` (`get`, `list-entries`, `recent`, `batch-read` too); it used to return only `id` and `kb_name` outside `search`. Field names are case-sensitive; a name no result carries (and no search row is known to have) is skipped with a warning on stderr, for the variable as for the flag, and `search --files` says when it ignored either. An empty `--fields ''` or `--fields ','` now gives the lean row (it used to give the whole row). A script that reads a dropped key now gets a missing key (a `KeyError`), not a wrong value. `--include-body` adds `body` to the lean row. CSV drops its `date` and `importance` columns and gains the score column; Markdown output is unchanged; Rich drops the Date column. MCP `kb_search` and REST `GET /api/search` are unchanged and still return the whole row. ADR-0034 records the changed default as a proposed amendment.

**Every search response says what its page is worth (#668).** `pyrite search` and `pyrite-read search` JSON, MCP `kb_search` and REST `GET /api/search` gain `match` (`strong`, `weak` or `none`) and `match_basis` (the reason, in words), plus `keyword_match` (`all_terms`, `some_terms`, `none`) when a keyword leg ran. `match: none` means the KB does not contain an answer: say so, do not build an answer from the results. **The results are still returned when `match` is `none`**; the verdict tells you what they are worth. `legs_run` at the top level names the legs that ran (`keyword`, `semantic`, both or neither); it is not the per-result `legs`. `none` is only said when the search ran as its mode promises: if the semantic leg did not run (the `[semantic]` extra is not installed, or nothing in the KBs searched is embedded), the verdict is `weak` at worst, `match_basis` says why and `legs_run` shows it. `weak` with no results means the search could not run in full or found nothing strong, not that the KB lacks an answer. Each result the vector leg returned carries `similarity`, the cosine similarity to the query (3 decimal places), the same number on SQLite and Postgres, and each hybrid result carries `legs` (`keyword`, `semantic` or both); a hybrid result both legs returned used to lose its score. `distance` is kept for this release and is backend-specific (L2 on SQLite, cosine distance on Postgres): read `similarity`. The verdict is the same on every page of a query and is computed only from entries the caller may read. Its thresholds are measured for `all-MiniLM-L6-v2`; with another `embedding_model`, `match_basis` says `uncalibrated model <name>` and the vector leg is not judged. The CLI's JSON also gains `warnings` when there are any (they were on stderr only).

Behaviour that changes with it: the query is now embedded by the configured `embedding_model` (it used the default model whatever the config said), and so are entries embedded from the write queue; if you set a non-default model, run `pyrite index embed --force` once. The vector leg's cutoff is a similarity floor of 0.155 on both backends (on Postgres the old cutoff removed nothing). In keyword mode, a page past the end of the matches is now empty instead of being refilled with OR-relaxed results. **Hybrid's keyword leg relaxes to OR when the vector leg cannot run.** Hybrid's keyword leg normally requires every term, because the vector leg supplies the near misses. When the vector leg cannot run (the `[semantic]` extra is not installed, or nothing in the KBs searched is embedded) there is nothing to supply them, so the search is a keyword search in full: if no entry has every term it retries with the terms OR-combined, as `--mode keyword` does. It used to return nothing, on the default mode of `kb_search`, for a query keyword mode answers. A scoped search across all KBs no longer comes back short when nearer entries sit in KBs the caller cannot read: the readable set is applied inside each leg's own query, on SQLite inside the vector search itself, so the rows and the verdict are those of the readable KBs however many nearer entries sit elsewhere. Also on SQLite, candidates are the L2-nearest vectors and are then ordered by cosine, so with an embedding model that does not normalise its output a long vector with a high cosine can be missed (the default model normalises). `pyrite links discover` and the link-suggestion API show a different `score` for a semantic match: it is now the cosine `similarity`, where it was `1 - distance / 2`.

For plugins: **the rows `PluginContext.search_semantic` returns gain `similarity`** (and still carry `distance`). That method now runs a vector search with the configured model; it called a method that did not exist and always fell back to keyword search. **Breaking, for an out-of-tree search backend or a caller of one:** `SearchBackend.search_semantic(embedding, kb_name, limit, max_distance=1.3, ...filters)` is now `search_semantic(embedding, kb_name, limit, min_similarity=0.155, ...filters, kb_names=None)`: `max_distance` is gone (a cosine similarity floor replaces it), `kb_names` is new, every returned row must carry `similarity`, and a backend that could not consider every candidate returns a `SemanticRows` with `capped=True`. `has_embeddings()` is now `has_embeddings(kb_name=None, kb_names=None)`. There is no shim: a backend with the old signatures fails with a `TypeError` on the first semantic or hybrid search, and a caller passing `max_distance=` fails the same way. `EmbeddingService.search_similar` changes in step (`min_similarity`, `kb_names`).

- **`pyrite export collection` and `pyrite export site` name the destination with `--target` (#873).** `--format` is the shared output-format option of the outcome contract (ADR-0046), so the two meanings could not share a spelling. `--target notebooklm` and `--target quartz` behave exactly as `--format` did; the default is unchanged. Passing `--target` and `--format` with different values is a usage error (exit 2).
 An unknown target (for either command, under `--target` or `--format`) is now a usage error, exit 2, naming the valid values, before anything is written: `export collection` used to ignore the value and write NotebookLM files, and `export site` exited 1 with "Unknown site format".

**`pyrite create`, `add`, `update`, `rename`, `link` and the seven `pyrite links` commands are on the outcome contract (ADR-0046, #303): they print JSON by default and one place, the root, prints their result and sets the exit code.** `create`, `add` and `link` used to print text (`Created: <id>`, `Linked: ...`) and the `links` commands (`check`, `bulk-create`, `suggest`, `discover`, `batch-suggest`, `orphans`, `asymmetric`) defaulted to a rich view. Pass `--format rich`, or set `PYRITE_FORMAT=rich` once (these commands now read it), to get the text back; `--format rich` output is unchanged. `pyrite get` and `pyrite delete` are not migrated: `get` keeps `--format markdown` and `csv`, and `delete` asks a question, which a command on the contract may not do.

What else you can observe:
- The shared `--format` takes `json`, `yaml` and `rich`. `update --format yaml` prints YAML (it printed JSON). `--format markdown` or `csv`, or any other value, is a usage error (exit 2) on `update` and `rename` (they printed JSON and exited 0, whatever the value) and on every `links` command (a Python repr and a one-row dump).
- A success carries an additive `outcome` key (`done`, `partial`, `nothing`); a refusal is the error shape plus `"outcome": "error"`. A success document is printed indented, as the `task` commands print theirs, and a refusal compact; both are the root's one serialiser, not chosen per command. `update` and `rename` used to print one compact line.
- A refusal reports its own class's code where these commands printed a bare `ERROR`: a read-only KB is `KB_READ_ONLY` on `create`, `add`, `update`, `rename`, `link` and `links bulk-create` (that one said `READ_ONLY`), and `rename` of a missing entry is `NOT_FOUND` and of a taken or equal id `VALIDATION_FAILED`. `links bulk-create` on an unknown KB keeps its hint (`Run pyrite kb list`). A crash in one of these commands is one `NO_OUTCOME` line naming the exception (for example `add <directory>`), not a traceback.
- `links asymmetric` given both or neither of `-k` and `--kb-a/--kb-b` is a `VALIDATION_FAILED` refusal on stdout, exit 1 (it was a usage line on stderr, exit 2).
- `link --bidi` whose inverse fails: the message is now on stdout in `--format rich` (it was stderr), the outcome is `partial` and the exit is still 3, and the JSON lists the failure under `failed`.
- `create --template` prints `{"template": ...}` in JSON; `--format rich` prints the skeleton as before. `create --link` with a link that does not resolve still keeps the entry and exits 3; the JSON now has `linked` and `failed_links` (each with its `finish_up` command).
- `links bulk-create` accepts `--format`; its JSON has the counts and one entry per spec under `results`. A batch of zero items is `done` (exit 0), every item refused is `nothing` (1) and some refused `partial` (3), as before.
- `rename --format yaml` prints YAML too. A `PYRITE_FORMAT` value these commands do not offer (`markdown`, `csv`, anything else) is a usage error (exit 2) before anything is written; they used to ignore the variable.
- A storage, config or plugin failure inside one of these commands prints that class's code and its fixed public message (`STORAGE_ERROR`: "A storage operation failed. ...") where it printed `ERROR` and the exception's own text; the detail is not printed (#848). `add` of a file that is not UTF-8 is one `ERROR` line, not a traceback.
- `pyrite link --format json` (the default) names the KB a link points into `target_kb`, the name `links bulk-create` uses; one name across the link family. `link` printed only text before this release, so no earlier release emitted a `kb` key here and nothing is renamed for a caller of a released version. `links suggest`, `discover` and `batch-suggest` keep `kb_name` and `source_kb`/`target_kb` as they are: those are search results and a KB pair shared with MCP and REST, not a link's outcome.
- **Breaking:** `pyrite links check` exits 1 when it finds a broken link (it exited 0 with a list). A check exits 1 when it fails (ADR-0046). The JSON still carries `missing_targets`, `total_references` and `targets`, with `"outcome": "nothing"`; with none broken it exits 0 with `"outcome": "done"`. A script that ran `pyrite links check` under `set -e` now stops on a broken link.

The `pyrite-dev` skill now links to `CONTRIBUTING.md` for hooks, branches, pull requests and the heavy-run lock instead of restating them, and the maintainer-only desk docs (`docs/conductor-desk.md`, `docs/desk-schema.yaml`) are removed from the repository; the task-workflow tests keep the schema as `tests/fixtures/desk-schema.yaml`. Scripts, backlog items and topic maps no longer point at the maintainer's loop files, which live outside this repository (#244).

The Postgres backend is marked experimental in 0.25.x: it has no migration for columns added after alembic revision 006, so an existing Postgres database may not upgrade between releases ([#718](https://github.com/pyrite-wiki/pyrite/issues/718)). No 0.25.x code path builds the Postgres backend, and nothing reads `search_backend` or `database_url` yet, so the notice and its variable matter only to code that constructs the backend directly. Building it now says so once per process, on stderr and in the server log, never on stdout, and the notice can never stop the backend being constructed; set `PYRITE_POSTGRES_EXPERIMENTAL_ACK=1` to silence it. SQLite users see nothing new.

### Deprecated

- **`pyrite export collection|site --format`/`-f` is deprecated (#873).** It still works for one release as an alias for `--target`, prints one warning on stderr naming `--target`, and is hidden from `--help`. It goes in the next release.

### Removed

A contributor's agent now loads only the `pyrite-dev` skill (plus `kb`, `software-kb`, `extension-builder` and `kb-lifecycle` for using Pyrite) from this repository. The maintainer's conductor and meta-conductor skills, the loop agents under `.claude/agents/`, and the journalism and research skills are no longer shipped here (#244). `CLAUDE.md` is short and imports `AGENTS.md`; every process fact (setup, hooks, branches, pull requests, the heavy-run lock) lives in `CONTRIBUTING.md`.

### Fixed

Filtered semantic searches on SQLite now apply caller filters (KB, type, tags, dates, `fips`, `state`, status) inside sqlite-vec's KNN query, so unrelated nearby entries no longer use the candidate budget before a selective filter is applied; archived entries that fill the nearest slots no longer empty an unfiltered search either (#194). More than 4,096 matching rows still returns at most 4,096 (sqlite-vec's ceiling on `k`), and the similarity cutoff can remove rows. A caller scoped by readable KBs is filtered inside the KNN as well (#668).
A search that names a KB (or any filter) now applies it inside the vector query, which costs somewhat more on a large KB, and an unfiltered search that hits the archived shortfall may run one extra query (a retry with a subquery, sometimes a size probe) that finds nothing new.

A usage error (unknown option, missing argument, bad choice, unknown command, `-f` with `--format`) is now a JSON refusal on stdout, `error_code` `USAGE_ERROR`, exit 2, on every command, in the format asked for; stderr gets one plain line and never a Rich box (#303, ADR-0046 amendment 2026-10-15). `--help` is unchanged.

A version list no longer offers a version the read refuses: `pyrite index build --with-attribution` deletes an entry's version row only on a positive fact (git read the file at the row's path in that commit and it holds another entry, or the stored path is unsafe), so a stale row such as another entry's commit at a reused path is no longer listed and then refused with a 404. A row git cannot read (a missing or corrupt commit, a shallow-clone boundary, a timeout) is kept, as is one whose path is absent from its commit; the read still refuses those. Reading a version that is not valid UTF-8 now returns not-found instead of failing (#453).

Exclusive entry creation now cleans a failed claim, keeps post-link cleanup errors distinct from collisions, and falls back only when an atomic filesystem operation is unsupported. Behaviour change: when the exclusive (O_EXCL) create itself fails, the save now raises instead of falling back to a plain replace, so a filesystem that rejects O_EXCL (some FUSE mounts answer EINVAL or EPERM) fails every exclusive create rather than risking an overwrite. Thanks to @sb123sb123.

- **Every `--format` that names an output format now refuses a value outside the command's accepted list, before the command acts (#547).** `pyrite list`, `recent`, `orient`, `init`, `kb health|validate|schema ...`, `index health|stats`, `qa ...`, `extension list`, `auth status|whoami`, `ids ...`, `repo list`, `collections ...`, `timeline`, `ci`, all `sw` commands and `pyrite-read list|tags|timeline|get|backlinks` exit 2 with `unknown format 'bogus'; choose one of: ...` before they act. Before, most ended in a traceback (and `pyrite init --format bogus` created and registered the KB first, then crashed), the rest ignored the value and printed rich text or JSON anyway. A command that renders only `json` and `rich` (`sw`, `qa gaps|coverage|checkers|check-urls`) or `text` and `json` (`ci`, `ids`) now says so instead of accepting `yaml` or `csv` and printing something else. The file-format options of `import` and `export` are unchanged.

Index health follows the KB declared type vocabulary: undeclared core types are reported in typed KBs, while schemas with no type declarations become unrestricted.

kb_orient without a KB name now uses one registry query with live entry counts, matching kb_list. Its default 50-KB page can be continued with offset when has_more is true.

ADR listings now sort by numeric ADR number and expose each entry's ID, superseding/superseded-by links, and amendment links in JSON, MCP, and Rich output. Missing or non-positive numbers sort after numbered ADRs.

- **A `title:` that YAML reads as a number, boolean or date is indexed under its own id (#704).** The title is now stringified once, where the file is loaded, so the id, the stored title and `get` agree: `title: true` → id `true`, stored title `"true"` (not SQLite's `"1"`); `title: 2024` → `2024`; `title: 1e3` → `1000-0`. A `title:` that is a list, mapping or NaN gets no id: loading refuses it with a named reason (`title must be a string, got a list`), including when the file has an explicit `id:` line (that case used to crash the index write with a `sqlite3.ProgrammingError`); the index skips the file and `ids missing` lists it as skipped with that reason (#711). Limits: the id comes from the value YAML parsed, not the source text, so spellings that parse equal (`1.10` and `1.1`, `1e3` and `1000.0`, `.inf` and `-.inf`, both `inf`) collide, and `ids missing` reports the collision. A title YAML reads as falsy (`false`, `0`, `0.0`, `-0`) keeps the `entry-da39a3ee` empty-title id it had before, so an upgrade moves no id and breaks no link; its stored title is the stringified value (`"0"`, `"false"`), and two such files share that one id, which `ids missing` reports as a collision. `schema validate` now reports an `id_collision` for two files with falsy titles and no id, since they do share `entry-da39a3ee`. A file with an explicit `id: x` and a refused title is still found by `find_file("x")`, because reading an explicit id does not build the entry, so `create` says the id is taken while `get` says not found; #777 (ENTRY_UNREADABLE) owns that case. Thanks to @makiaveli1 (#762) and to @sb123sb123, whose #714 found the numeric-title case first and was closed as superseded by this change.

- **Index sync skips non-regular `.md` paths instead of opening them (#709).** Directories and special files are reported in sync results; symlinks to regular Markdown files remain indexable.

pyrite index sync --verify hashes files whose size and modification time still match the index, then reindexes content changes. The option is foreground-only and opt-in; ordinary sync keeps its existing fast path.

- **A single-entry read returns what the entry's file holds now, on every surface (#753).** `pyrite get`, `pyrite-read get`, REST `GET /api/entries/{id}`, MCP `kb_get` and `kb_read_body` read the file instead of the index row, so a hand edit, another tool's edit or a `git pull` shows up before the next `index sync`, and a `get` followed by `update --body-file` no longer drops a section written by hand. Body, title, tags and every frontmatter field come from one parse of the file; links, backlinks and `indexed_at` stay the index's. The read carries `content_hash`, the SHA-256 of the bytes it read (ADR-0042 decision 9). An entry whose file is gone, now holds another id, or cannot be parsed (a YAML typo made by hand) answers not-found -- `NOT_FOUND` from `get` and MCP `kb_get`/`kb_read_body`, 404 from REST -- where the index's old copy was returned before; #777 will give an unparseable file its own error code. REST export (`GET /api/entries/export`) reads each entry this way, so it now leaves out entries whose file is missing or unparseable instead of exporting the index's copy. REST `GET /api/entries/{id}` also carries `content_hash`; list routes that return the same shape from index rows carry `"content_hash": null`, meaning not computed for a list result. Thanks to @sb123sb123, whose #754 found the CLI case and its regression test. An update that echoes a read taken before a hand edit now writes over that edit, because the echo is compared with the file, not the stale row; `kb_update` does not check `content_hash` yet (ADR-0042 decision 11).

QA results now record only what ran (#795, #788). `qa assess --tier 2` and MCP `kb_qa_assess` used to write a `tier: 2` assessment from the tier 1 checks alone when no model was configured, or when the model call failed or gave no usable answer. `pyrite ci --tier 2` ignored the tier and passed. Now tier 2 with no model is refused with `AI_NOT_CONFIGURED`, a tier other than 1 or 2 with `INVALID_TIER`, and a model that did not answer every rubric item with `EVALUATION_FAILED`; none of these writes a record. A KB run lists such entries under `failed`. `ci --tier 2` runs the judgment rubric, one model call per entry with judgment items, and its findings count at the gate; `ci --kb` naming a KB that does not exist is refused with `KB_NOT_FOUND` instead of passing on no entries. A model finding is now a `warning` (it was `info`, which no status counted), so `tier: 2` with `qa_status: pass` means the model found nothing. `qa fix` reports a fix as `fixed` only once its write returned; a write that raised, a missing file, or a link with nothing to rewrite is listed under a new `failed` bucket, and one failure no longer stops the run. `--create-tasks` returns the tasks it could not create. Assessments written before this release cannot be told apart: a `tier: 2` record may hold tier 1 checks only. Plain `pyrite ci` (no `--kb`) now validates the KBs registered in the index (`pyrite kb add`) as well as those in `config.yaml`. A KB whose folder is missing or unreadable is reported as one `kb_unreadable` error and the other KBs are still validated; it used to pass or end the run in a traceback. `qa assess` refuses such a KB with `KB_UNREADABLE`.

- **`pyrite qa validate` reports possible frontmatter leaks (#820, items 1 and 2).** A first body line that repeats a scalar frontmatter field, including dates, now produces a `frontmatter_line_in_body` warning for manual inspection. Validation preserves the file; intentional body text is never silently removed. CLI regression tests cover metadata updates and index sync/get, including single-line bodies.

A malformed request is refused before anything is written, with an existing error code (#846). A link with a missing, null or blank target, or an empty relation, is `VALIDATION_FAILED` on `pyrite link`, `pyrite create --link`, `links bulk-create` and MCP `kb_link`, and so is a target that is not text (a number, boolean or date: YAML reads an unquoted `yes` as true and `010` as 8), with a hint to quote it rather than a silent conversion; `links bulk-create` used to write a null-target link into the source file and then report the item failed, and now fails that item alone (with `error_code`) and writes the rest. A spec missing `source` or `target` likewise fails that item and the others are written (exit 3), where the whole batch used to be refused. `--link a:b:c` is refused instead of storing relation `b:c`, and a malformed `--link` refuses the create instead of leaving the entry behind. A create, `add` or `import` whose own `links:` holds a link the index cannot store (a null target or relation, or a list or mapping as target, relation, note or kb) is refused instead of being written and ending in `NO_OUTCOME`: the same files `index sync` reports as malformed. Nothing else about a file's own links is judged, so a hand-written file with `target: 2024`, a blank target or `relation: ''` is still added. Replaying a link a file already holds is a no-op when the targets match as text: `pyrite link src 2024` or bulk-create `target: "2024"` against a hand file's `target: 2024` no longer adds a second link (`pyrite link` did on earlier versions). MCP `kb_link`'s reply gives `target_id` and `relation` as strings, as its schema types them. `links check|orphans|asymmetric|batch-suggest|suggest|discover` (and MCP `kb_batch_suggest`, `kb_discover_neighbors`, REST `/api/links/batch-suggest` and `/api/links/discover-neighbors`) answer `KB_NOT_FOUND` for a KB that does not exist instead of an empty result; `links suggest|discover -k <missing KB>` said `NOT_FOUND` before. `links bulk-create` refuses a `target_kb` that does not exist, as `pyrite link --target-kb` always has. `pyrite update` naming no field is `VALIDATION_FAILED` and leaves the file alone. A directory given to `create --body-file`, `update --body-file`, `add` or `links bulk-create` is `VALIDATION_FAILED` naming the path instead of `NO_OUTCOME`; a missing file stays `NOT_FOUND`. Files that already hold such links are not repaired.

A refused CLI command whose error carries a fixed public message (`StorageError`, `ConfigError`, `PluginError` and the config and branding refusals) now writes the real cause to stderr at the default log level, as REST and MCP already did on their server logs. stdout and every response body are unchanged. One helper, `pyrite.exceptions.public_text`, now decides what a response shows and logs the cause, and a test fails when any other module reads `.public_message` (#848).

- Fix the intermittent `experimental`-job failures of the zettelkasten report
  tests (`test_cli_reports.py` seeing an empty index under xdist):
  `test_mcp_info_is_404_not_the_spa_when_mcp_is_unmounted` set
  `PYRITE_DATA_DIR` with `os.environ.setdefault`, leaking it into later tests
  in the same worker, where `_apply_env_overrides` repointed their
  `load_config()` at the deleted temp dir's empty `index.db`. The test now
  uses `monkeypatch.setenv` (#896).

Every CLI parameter that names an input file now refuses a directory (`VALIDATION_FAILED`) or a missing path (`NOT_FOUND`) before anything is written: `import`, `kb schema set`, `init --schema-file`, `investigation bulk-edges` and `ftm-import` printed a traceback, and `cascade extract-actors --alias-file` ignored a missing file and created the actors without the aliases you asked for (#923).

- Missing or empty rubric parameters and invalid regular expressions now produce `checker_failed` warnings during per-entry QA validation (#957).

- The experimental test ratchet reports a new collection failure even when an open issue mentions the test file; explicitly named test node IDs remain filed (#961).

Allow updates to accept read-shaped JSON objects for sources and links.

The web layout loads knowledge bases and starred entries after client-side sign-in without requiring a page reload.

Virtual collection query caches are isolated by database instance. Results retain the documented 60-second TTL; clear_cache requests immediate freshness.

Creating a collection returns the id of the created CollectionEntry instead of raising an error after the write.

- **An entry or task id indexed in more than one KB is refused, not answered from the first KB in config order (#528).** Given without a KB (or with a blank `-k`/`kb`/`kb_name`), an id the index holds in more than one KB you can read answers `AMBIGUOUS` with the KBs in `candidate_kbs`: CLI `get`, `task get`, `task status`, `pyrite-read get`, and `update`/`links suggest`/`links discover` given `-k ""`; MCP `kb_get`, `kb_read_body`, `task_status` and the task-graph tools; the `summarize_entry` and `find_connections` prompts and the `pyrite://entries/{id}` resource, whose JSON-RPC error carries the same fields in `data`; REST entry, blocks, collections and AI routes given a blank `kb` (`409`). Only indexed copies are counted: an id indexed in one KB, with a not-yet-indexed `<id>.md` in another, is answered from the indexed KB, as #753 reads it. A KB you cannot read is never listed and never makes an id ambiguous. Name the KB to choose: `-k`, `kb`, `kb_name`, the new `kb_a`/`kb_b` arguments of `find_connections`, or the new `pyrite://kbs/<kb>/entries/<id>` resource. `pyrite-read get` now reports a refusal's own code (`KB_NOT_FOUND`, `AMBIGUOUS`, ...) and its `suggestion`, where it said `ERROR` for every refusal. REST `GET /api/entries/{id}` without `kb` is refused the same way (`409`, `candidate_kbs`), and every web link to an entry now carries its KB (#910); `GET /api/entries/resolve` refuses an ambiguous id, title or alias too (and takes `kb`, a full name or a shortname, as `GET /api/entries/{id}?kb=` now does), the Streamlit entry page names the candidate KBs, and `links discover`/`suggest` given a blank KB no longer return the source as its own neighbour. One exception: an id indexed in one KB with a not-yet-indexed file in another is answered from the indexed KB until `pyrite index sync` (#857). Extension commands' own lookups are #911. Thanks to @ANO3457, whose #765 this is (carried by the maintainers from #765).

Investigation start and promote-claim preserve JSON error payloads and exit 1 when the operation is refused.

`pyrite kb discover --add` now registers discovered KBs in every output format, including default JSON, and reports registration failures instead of silently succeeding.

MCP `kb_get` and `kb_update` now report typed, non-retryable missing-entry and missing-KB errors, with their former codes in `legacy_error_code` for compatibility.

A plugin whose CLI commands fail to load is now reported on stderr instead of silently dropping out of `pyrite` (#900).

QA URL checking collects sources from every indexed entry type, including core events and plugin types, while preserving explicit filters and paging through large KBs.

`--fields` is now honoured in CSV, Markdown and Rich output, not only JSON and YAML: `search`, `recent`, `list-entries`, `batch-read` and `get`, and REST search, `GET /entries/{id}` and `POST /entries/batch` with `Accept: text/csv` or `text/markdown`, print the identity columns `id` and `kb_name` first and then the requested fields in the order given, with a column for a field no record has (`text/yaml`, like JSON, omits a key a record lacks). The `fields` list of `POST /entries/batch` is now cleaned like `?fields=` (spaces and duplicates dropped). Two Markdown shapes change under `--fields`: a single entry (`get X --fields title,body --format markdown`, or `GET /entries/{id}?fields=...` as `text/markdown`) is a one-row table with the body flattened instead of a frontmatter block plus body, and an empty result is an empty string instead of `# Search: q (0 results)`. A Rich table is printed only when the `id` and every header fit the console width whole; narrower, each record prints as `field: value` lines (separated by a blank line) instead of cells cut with `…`. Rich takes its width from the console: from the terminal even when stdout is piped, 80 when no standard stream is a terminal, `COLUMNS` overriding both. Scripts should use json, yaml or csv. `search --files` and the Rich file-search fallback still print their own table and now say on stderr that `--fields` is not applied. A `POST /entries/batch` `fields` list that cleans to nothing (`[""]`) still returns `id` and `kb_name` only.

Refuse new KB names that collide with fixed API routes before initialization or registry writes, and guard fixed-route ordering.

- The KB-validation commit hook no longer tries to execute the `./pyrite` package directory when no virtualenv is present. It reports that no `pyrite` executable was found and how to get one.

Declare type-specific software template and preset fields so fresh software KBs expose and enforce their status, kind, priority, effort and category vocabularies.

- **Missing-dependency hints now name an install that works from a source checkout (#775).** There is no PyPI wheel, so `pip install pyrite[semantic]` failed. The hint from `pyrite index embed`, `pyrite-admin index embed` and the semantic-search refusals now targets the installed editable checkout or Git revision (falling back to the Git source), and a missing AI SDK hint names the SDK directly.

- **Task dependency tools handle deep and completed chains (#717).** Dependency reads no longer hit the Python recursion limit, and blocker and critical-path results use derived task completion.

CLI test fixtures isolate inherited forced-terminal settings while allowing tests to explicitly exercise styled output.

Preserve KB context when opening the graph, tapping graph nodes, and following recent changes from Orient; encode entry IDs and KB names in entry links.

- Fix `pyrite zettel inbox` and `pyrite zettel maturity` crashing on an invalid
  full-text query. Both commands now list all indexed zettels, including those
  beyond the first page, and respect the selected KB (#866).

## [0.25.7] - 2026-10-13

The first hour works. Following the README and getting-started on a clean machine, then connecting Claude Code or Claude Desktop with `pyrite mcp-setup`, now does what the docs say: `mcp-setup` writes the config each client reads, at the write tier; default output is the command's result, without log lines; `kb_orient` is true as an agent's first call; and the tutorial is run as a test. This is the alpha release for one operator working locally with a terminal agent. Multi-user stays experimental.

**Upgrade notes.** Run `pyrite index build` once after upgrading: a save could delete a body's first line when it looked like a frontmatter field (#636), and an index built before the fix still serves the shortened body. `pyrite-admin mcp` with no `--tier` now runs the write tier, not admin. The local Docker compose file publishes on 127.0.0.1 only. A parent task is no longer written `done` when its last child resolves; completion is derived where it is read. The `task` commands print JSON by default: pass `--format rich`, or set `PYRITE_FORMAT=rich`, for text. The journalism-investigation tools are marked experimental.

### Added

- `docs/how-pyrite-edits-your-files.md` says what Pyrite promises when it edits one of your files: it changes what it was asked to change and nothing else. Its seven examples run as tests against the real `kb_update`. Today Pyrite keeps none of them: an update re-renders the whole frontmatter, an echo of a read rewrites the file, two concurrent writers lose a change, a read carries no content hash, so a stale replace cannot be refused, and an id-less file is addressed by its title. Each is recorded as an expected failure, and the page says so. (#695)

A type can declare `field_aliases: {participants: actors}` in `kb.yaml` or in a plugin's `get_type_metadata()`, naming the key older files use and the field it stands for. `pyrite schema validate` reports a malformed map, and a target that is not a declared field. The declaration is read and validated now; Pyrite honours a `kb.yaml` alias when it writes a file in a later release (B6), and a plugin's alias is what the type's class already reads. The `FRONTMATTER_ALIASES` class attribute is deprecated and logs a warning; it will be removed after one release.

A create or update that names a field and its alias with different values (`participants` and `actors`, `source` and `source_entity`) is refused with an error naming both keys and writes nothing; equal values are accepted and write one key. An empty value sent counts as given, and one spelling sent at the top level and again in `metadata` is held to the same rule; REST create no longer fills `participants`, `tags` or `metadata` the client did not send (ADR-0042 decision 6, #720).

- `pyrite ids missing -k <kb>` lists every file with no `id:` line, with the id it has today (from its title), files that share an id, and files it could not read. `pyrite ids pin -k <kb>` adds exactly one line, `id: <that id>`, as the last line of each such file's frontmatter, and changes no other byte (CRLF, comments, key order and quoting are kept; the result is re-read and the file refused if anything else would change). `--dry-run` prints the plan and writes nothing. Files that share an id are never resolved for you: the group is left untouched until you keep one and `--rename <path>=<id>` the others. `ids missing` and `--dry-run` write nothing anywhere (no file, no index, no config directory). A symbolic link, a file in a linked folder, a hard-linked or non-regular file, and a file edited after it was read are reported and never written. Both print JSON by default (`--format text` for reading); both exit `0` when nothing is left, `3` when files remain outside the id contract, `1` on an error. **Before the release that switches id-less files to path ids, follow [docs/pinning-entry-ids.md](docs/pinning-entry-ids.md)** so nothing that links to them changes (ADR-0042). (#700)

`atomic_write_text` takes `expect=` (the file's expected bytes, a sha256 hex digest, or `ABSENT`). Under a new momentary lock (`pyrite.utils.file_lock`) it compares the file with `expect` immediately before replacing it, and when they differ it writes nothing and raises `FileChanged`. The lock lives where git locks: in `<git-dir>/pyrite/locks` of the repository whose work tree holds the file (a linked worktree uses its own git dir). It is found by git's own discovery rules, independent of `GIT_DIR` and other environment variables, and created with the git dir's permissions, never wider. One file has one lock whatever path reaches it (symlink, `..`, case or Unicode spelling, the macOS `/System/Volumes/Data` firmlink): the key is the parent directory's identity plus the name. An `expect=` write to a file with more than one hard link is refused (`HardLinked`), and every wait for the lock is bounded (`LockTimeout`; an unbounded timeout is a `ValueError`). A KB that is not in a git work tree is refused for `expect=` writes with `NotInGitRepository`, as is a git dir this user cannot write. Not supported on Windows. Nothing calls it yet (ADR-0042 §10a A1, B6 P2).

- Claude Code on the web sessions set themselves up for Pyrite work: a SessionStart hook in the now checked-in `.claude/settings.json` runs `scripts/cloud-session-start.sh` (venv, extensions, repo-local KB config, index, git hooks). `scripts/setup-checkout.sh` is the one install path it shares with `scripts/new-worktree.sh`. See "Developing in Claude Code on the web" in CONTRIBUTING.md.
- Cloud environments take a one-line setup script, `scripts/cloud-env-setup.sh`, that builds the venv, hook environments and Postgres image once (cached as a snapshot); the session hook then only updates and starts services. Cloud sessions run the Postgres conformance tests against the same `pgvector/pgvector:pg16` container CI uses (`PYRITE_SETUP_POSTGRES=0` opts out).

- **"Pyrite in 20 minutes", a tutorial that is its own acceptance test.** `docs/tutorials/pyrite-in-20-minutes.md` takes a newcomer from nothing to asking Claude about Pyrite's own knowledge base and the 26 demo KBs, to a research KB of their own written by an agent, to building a third. CI and the release check run it with `scripts/run_tutorial.sh docs/tutorials/pyrite-in-20-minutes.md`, which now also reads `<!-- runner: -->` comments for the entries a search must find, a command that must be refused, and a fixture that stands in for the agent's step.

### Changed

- `pyrite-admin mcp`, `python -m pyrite.server.mcp_server` and `pyrite-mcp serve` now default to the `write` tier, like `pyrite mcp` (ADR-0006). `pyrite-admin mcp` was `admin` and the other two were `read`. `pyrite-admin mcp` also rejects an unknown tier with `INVALID_TIER`. A hand-written MCP config that runs `pyrite-admin mcp` with no `--tier` and relied on the admin tools (`kb_push`, `kb_registry_*`, `kb_commit`, ...) must add `"--tier", "admin"` to its args. A config that runs `pyrite-mcp serve` or `python -m pyrite.server.mcp_server` with no `--tier` was read-only and now also gets the create, update and delete tools; add `"--tier", "read"` to its args to keep it read-only. `pyrite-admin mcp-setup` is removed (it now exits 1 and points to `pyrite mcp-setup`): it ignored `--tier` and wrote three servers (`pyrite-read`, `pyrite-write`, `pyrite-admin`) to a file no client reads. Use `pyrite mcp-setup --tier <tier>`. It leaves those three entries where they are and names them in its report; remove them by hand if they are not yours. (#582)

- A command's default output is its result. `pyrite`, `pyrite-admin` and
  `pyrite-read` now log at WARNING by default through one shared function, so
  `init`, `create`, `search` and `index embed` no longer print one
  `Applied migration` line per migration, a `search.query` line per search or
  the sqlite-vec line on stderr; stdio `pyrite mcp` stops filling the MCP
  client's server log the same way. `-v` (INFO) and `-vv` (DEBUG) restore the
  lines from any position on the command line, and `PYRITE_LOG_LEVEL` sets the
  level without a flag. `pyrite serve` and `pyrite-server` keep INFO as the
  operator's log. `pyrite-admin`, `pyrite-read` and `pyrite-server` now print
  warnings, formatted like `pyrite`'s; before, the package's inert handler
  swallowed them. (#584)
- `pyrite search --mode semantic|hybrid` without the `[semantic]` extra (or
  without the sqlite-vec extension) now returns a `warnings` entry naming
  `pip install pyrite[semantic]` on the CLI, REST and MCP, instead of a silent
  empty leg. The "no embeddings yet" warning no longer says "only the keyword
  leg ran" in pure semantic mode, where no keyword leg runs. The CLI prints
  warnings that contain brackets, such as the install line, intact. (#43, #584)
- `pyrite index embed` counts the entries it settled from the embed queue as
  embedded instead of skipped: after writes it printed `Embedded: 0, Skipped: 4`
  for a run that added four vectors. (#584)
- A `-v` that is an option's value (`pyrite create -b -v`) stays the value, as
  before; it is not read as the verbosity flag. `pyrite search --debug` now
  reports the same skip cause as the warning (`reason=semantic_extra_missing`,
  and `actual=none` for a semantic search that did not run). `pyrite index
  embed --kb A` says how many entries in other KBs the queue drain also
  embedded, and its sqlite-vec message no longer suggests installing a package
  that is already installed. `PYRITE_LOG_LEVEL` and `-v` are in
  `docs/configuration.md`. (#584)

- **`kb_orient` / `pyrite orient` is true as the first call** (#66, and the
  declared-types part of #232).
  - **Public shape change, MCP error codes.** A KB name that is not a KB, or
    that the caller may not read, now answers `KB_NOT_FOUND` over MCP, the
    code REST and the CLI already used (ADR-0037). Two older codes are
    replaced: the `NOT_FOUND` every MCP tool, prompt and resource gave a
    caller with per-KB scoping for a KB outside its readable set, and the
    `OPERATION_FAILED` `kb_orient` gave everyone else. The old code is
    carried in `legacy_error_code` for this release only and is removed in
    the next; match on `error_code`. Entry-level `NOT_FOUND` answers and the
    other tools' own not-found answers are unchanged.
  - `kb_orient` with no `kb_name` (and `pyrite orient` with no `-k`, which
    used to be a usage error) lists the knowledge bases the caller may read,
    with the operational contracts and what to call next.
  - A bad name on `kb_orient` and `pyrite orient` carries `did_you_mean`
    (up to three near matches, an empty list when there are none) and a
    `suggestion`; names come only from the KBs the caller may read, never
    from a KB the caller may not read. A scoped caller's refusal (above)
    carries a static hint instead, "Call kb_orient with no kb_name to list the
    KBs you can read.", the same for an absent and an unreadable name, with no
    near matches. A `kb_name` that is not a string is `VALIDATION_FAILED`;
    `null` is accepted for `kb_name` and `detail` and means "not given".
  - New `detail` argument (`--detail`, `?detail=`): `brief` omits
    `ai_instructions`, `evaluation_rubric`, `guidelines` and `goals` from
    `schema` (and the top-level `guidelines`), keeps `relationship_types`, and
    says where to get them (`pyrite orient -k <kb> --detail full`, `kb_schema`); `full`
    is the default and is what a call without `detail` returned before. Any
    other value is `VALIDATION_FAILED` (422 over REST). Blocks a plugin adds
    to orient are returned whole under `brief`, so `brief` does not bound the
    response of a KB whose plugin supplement is large.
  - For a KB whose `kb.yaml` declares types, orient, `kb_schema`,
    `GET /api/kbs/{kb}/schema` and `pyrite-admin schema` list only those
    types: the ones `create` accepts. They used to list every core type as
    well, so a software KB offered `note` and then refused it as
    `UNDECLARED_TYPE`. A KB that declares no types is unchanged.

Every test now has a 600 s default timeout (pytest-timeout), so a hung test ends instead of spinning for hours (#766).

- A parent task is no longer marked `done` in its file when its last child resolves. The `after_save` parent rollup hook is removed; nothing writes a parent's file as a side effect of saving a child. Instead a task's completion is computed from its children wherever it is read: `task list`, `task get`, `task decompose`, the MCP `task_list`, `task_status`, `task_subtree`, `task_ancestors` and `task_decompose` tools, and `GET /api/tasks` return it under `derived` (`derived.completion` with `complete`, `basis`, `children`, `children_complete`; `derived.effective_status`; `derived.parent_missing` when a `parent` names no entry), beside the file's own `status`. **Every status filter now matches the effective status**: a task whose own file says `done`, `cancelled` or `failed` keeps that; otherwise a task whose children are all done or cancelled counts as `done`. So `task list --status open` (and `--status in_progress`, and `status=` on MCP and REST) no longer lists a finished parent, and `--status done` does. The same holds for the generic status filters: MCP `kb_find_by_status`, `kb_find_by_assignee` and `kb_search`, `pyrite search --status`, `GET /api/entries?status=` (and its total), the semantic and hybrid search filters, `kb_find_overdue` (a finished parent is not overdue) and the QA queue. **Claiming a task that counts as done by its children is refused** (`task claim`, MCP `task_claim`, `POST /api/tasks/{id}/claim`, and every other `claim_entry` caller), with a message saying why. A parent's own `status` is only what a person or an explicit command set: one closed by hand counts as complete, and one still `open` keeps saying `open` in its file. Files the old hook already set to `done` keep it. A script that read a parent's `status` field to learn whether its children were finished should read `derived.effective_status`. MCP `task_status` now reports the task's real `status`, `assignee` and `priority` (read as `task list` reads it); it said `open` for every task. (ADR-0042 decision 4, #713)

- MCP tool descriptions now begin with `[read]`, `[write]`, or `[admin]` for each tool's own tier, including plugin tools, so agents can distinguish reads, writes, and administrative operations (#68).

**The `task` commands print JSON by default, `-f` is deprecated there (#303), and nothing but the root decides their output and exit code (ADR-0046).** `pyrite task create|list|get|status|update|claim|reset|decompose|checkpoint|migrate-relaxed-mode` now share one `--format` option: `json` unless you pass `--format rich` or `--format yaml`, and `PYRITE_FORMAT=rich` makes text your default. `--format markdown` and `--format csv` are now a usage error (exit 2) on these commands: they printed a Python `repr` of the result. `-f` still means `--format` on these commands for this release and prints a deprecation line on stderr; use `--format`. Their JSON gains an additive `outcome` key (`done`, `partial`, `nothing`, or `error` on a refusal), so `task decompose` with every child refused now says `"outcome": "nothing"` beside `"decomposed": true`, and exits 1. A refused `--field`, both title forms, or `task update` with nothing to update is printed in the requested format (YAML under `--format yaml`) as `VALIDATION_FAILED` (still exit 1); a refusal reports its own class's code rather than `VALIDATION_FAILED` or `ERROR` for every subclass. These are the first commands on the outcome contract: the command returns what happened, and the root group prints it and sets the exit code. For a command on the contract that is checked on every run: if its own code exits, crashes, returns something else or writes to stdout itself, the answer is one `NO_OUTCOME` error (exit 1) in the format you asked for, what it wrote is moved to stderr, and a crash is one line naming the exception (`-vv` for the traceback), so in a machine format stdout holds exactly one document that agrees with the exit code.

### Fixed

`pyrite index build`, `pyrite index sync` and `pyrite kb reindex` now share one reconcile, so each leaves the index equal to the files: a build retires the rows of deleted or re-id'd files (#486), reindex follows a moved file (#487), and an edit that keeps the file's mtime but changes its size is picked up (#495). A file is re-read when its mtime or size differs from the values recorded at index time; the content hash decides whether it changed, so a `git checkout` that only touches files reports nothing. When two files hold one id, the lexicographically first KB-relative path is indexed every time, and `index sync` and `kb reindex` list the duplicates instead of flipping the row on every sync, and `index health` reports them as unhealthy (exit 1), naming every path and the indexed one (#485). `pyrite delete` removes every file that states the id, including a copy written by hand since the last sync, and refuses when one of them only derives it from its title (#494). A file that stops parsing now loses its row (it is reported as malformed) rather than keeping a stale one. The first sync after upgrading reads each file once to record its size and mtime.

Known limits: a sync now rewrites a row from its file whenever the row's recorded size and mtime are missing, so data a tool added to an index row and not to the file (for example journalism dedup's `same_as` links) is gone after the next sync, as it already was after `index build`. An edit that keeps a file's size and restores its old mtime (`rsync -t`, `cp -p`) is not re-read by sync; `index health` reports it as `content_changed` until the next build. Duplicates and unparseable files are reported on every sync, not only the first.

A command that ran but did only part of what was asked no longer exits 0 (#526). Exit `3` now means "ran, did part, said which" (as `ids missing` and `ids pin` already did) and `1` means nothing was done; this amends the 0/1/2 decision on #303. `create --link` with a link that does not resolve keeps the entry and the good links, names each failed link with the `pyrite link` that finishes it, and exits 3. `index embed`, `pyrite-admin index embed`, `schema migrate`, `index reconcile`, `import`, `links bulk-create`, `init` (KB created, not indexed), `extension install --verify`, `export collection` and `search --files` exit 3 when they did some of the items and skipped or failed others, and 1 when they did none (so an offline `index embed` exits 1). The same holds for `kb commit` (a rejected commit), `task claim` (a lost claim, in JSON too), `task decompose`, `repo sync`, `link --bidi` (3 if only the forward link landed), `batch-read`, `sw prioritize`, `sw migrate-standards`, `investigation network`, `evidence-chain`, `bulk-edges` and `ftm-import`, `social reputation` (exits 1 when it cannot compute the reputation), and `pyrite-admin repo sync`, `repo unsubscribe` and `index health`. `backlinks` on an entry that does not exist is a not-found error (exit 1) in the command's format instead of "No backlinks found" with exit 0; on an entry with none, or one only linked to as `[[ghost-page]]`, it answers (an empty list or the linking entries). `pyrite-admin index embed` crashed with the semantic extra installed (it called a method that does not exist) and exited 0 without it; it now embeds, or exits 1 naming the missing extra. `schema migrate` no longer counts a file it failed to save as checked or says "All entries are up to date" after errors.

Backlinks now report the relation as written: each row carries `forward_relation` (what the source's file says), alongside `relation` (the target's reading) and `inverse_relation` (the declared inverse; `null` when no inverse is declared for that relation, which includes custom relations and a few built-in ones such as `transclusion`, `references` and the legacy `related`). A custom relation such as `informs` is no longer hidden behind `related_to`: the JSON rows carry it, and the backlinks table (`pyrite-read backlinks`, `pyrite backlinks --format rich`) shows it in a new "Written as" column. `pyrite link --bidi` with a relation that has no declared inverse still writes `related_to` on the target, and now says so on stderr. Thanks to @berkay-byte for the diagnosis (#527, #562).

- When the web UI is built, a request to `/api`, `/mcp`, `/auth` or `/ws` itself,
  or to any path under one that no real route handles, answers 404 in the
  API's error shape (`{"detail": {"code", "message", "retryable"}}`) for every
  HTTP method, instead of the web app's page (for example `/mcp/info` when MCP
  is disabled). Real routes under these prefixes still win, a WebSocket upgrade
  to such a path is closed before accept as before, and `/docs-old`-style paths
  still answer 404. Without a web build nothing changes. The guard side of this
  (the static routes a build adds to the access-policy completeness check) is
  #563. (#538)

- **Scalar `tags` and `aliases` in `__collection.yaml` are treated as one-item lists (#567).**

- **`pyrite qa check-urls` no longer crashes on start (#574).** The command used the database context manager as if it were the database. It now reads the source URLs inside the `with cli_context()` block, so the database is open for the read and closed afterwards.

- **`pyrite qa stale` and `pyrite qa compact` no longer crash on start (#574).** Both used the database context manager as if it were the database. They now run inside `with cli_context()`, so the database is open for the report and closed afterwards.

- `pyrite mcp-setup` now points a `pyrite` MCP server entry at this install where each client reads it. Before, it wrote `~/.claude/claude_desktop_config.json`, which no client reads, and registered `pyrite-admin mcp` (the admin tier), or a bare `python` when `pyrite-admin` was not on `PATH`. Claude Code is set up through `claude mcp add -s user` (or `./.mcp.json` with `--project`), Claude Desktop in its own `claude_desktop_config.json`, any other client with `--config PATH`. A new entry runs this install's `pyrite` by absolute path with an explicit `--tier` (default `write`). It is safe to re-run and safe on a config you edited: an entry that already points here is not rewritten; one that points elsewhere has its command path changed, and its tier only if you pass `--tier`; its `env`, extra arguments and other keys are kept; other servers and keys are never touched, and old `pyrite-read`/`pyrite-write`/`pyrite-admin` entries are reported, not removed. When that cannot be done safely (invalid JSON, a duplicate key, a read-only or hard-linked file, a file that changed meanwhile, an entry whose arguments do not begin with `mcp`, a Claude Code entry with `env` whose path must change, an empty `~/.claude.json`) it changes nothing for that client and says why. `--force` discards the existing entry and writes the default one. A config a client wrote comes back byte for byte outside the entry; a hand-formatted one keeps every value but may have arrays opened out and escapes or numbers respelled. Output is one JSON document by default (`--format rich` or `PYRITE_FORMAT=rich` for text), listing each client as created, unchanged, changed, stopped or failed; the exit code is 1 unless every client ended up pointing at this install. (#582)

- **The first-hour docs say what happens, and the tutorial runner now checks it.** `docs/getting-started.md` shows the frontmatter `pyrite create` really writes, searches for "mathematician" (search does not read tags) instead of "mathematics", names only the six templates `pyrite init` accepts and says extensions are separate installs, and tells a clone how to build the web UI (a release-tag install has none; `pyrite serve` now says so instead of suggesting `--build`). "Hosted" became "public demo" and the hand-typed test and ADR counts are gone from the README. The runner (`scripts/run_tutorial.py`) asserts each search on its own (a zero-result search no longer hides behind a sibling), no longer exempts `--mode semantic` and `--mode hybrid` (a semantic search with no results must print the `pyrite index embed` warning), and refuses `a && b` in a block, because `set -e` let a failed `cd` pass. `pyrite --help` now opens with the README's description. `render.yaml`, `fly.toml` and `KNOWN-ISSUES.md` no longer say the first account to register becomes admin: the operator creates it with `pyrite-admin user create <username> --role admin`. (#583, #43)

Type-validation errors now list the current KB declared types when a schema restricts its vocabulary.

Plugin validators now receive the KB schema and the pre-update entry during writes. The contract no longer promises a user identity that every write surface cannot provide.

- Revalidate the value returned by before_save hooks before writing, so schema-invalid hook changes are refused on create and update (#601).

Semantic search and the index embed command now report the sqlite-vec extension load error. SQLite also disables extension loading after each load attempt.

QA gap analysis now uses the KB schema declared-type rule, so typed KBs no longer report undeclared core types as empty.

Preserve body text when its first line resembles a frontmatter field. Loading or saving an entry of any type no longer drops a line such as `title: ...` merely because the same key appears in frontmatter (#636). An index built before this fix still holds the shortened body for such an entry, and `pyrite get`, REST and MCP reads serve it until the index is rebuilt: run `pyrite index build` once after upgrading. A file whose body really does begin with a leaked frontmatter line (for example `type: timeline_event`) now shows that line; Pyrite no longer hides it.

Mark the journalism-investigation MCP tools experimental and unsupported until the 0.28 alpha plugin/API contract.

- `pyrite mcp-setup`: what the report says about Claude Code's user scope is now true of `~/.claude.json` as last read (#690). `created` and `changed` are reported only after the file was read back and holds the entry; a `claude mcp` call that exits 0 and leaves no entry (another Claude Code session wrote over the file) is `CLIENT_COMMAND_FAILED`, not success. `by_hand` is always one sequence of commands to run in order, each of which works on the state the report describes, and `suggestion` says what they do: after a failed change it puts the previous entry back (`remove` first when another `pyrite` entry is in the way, which the report now shows as `entry`), and it is absent when no command can (after `--force` over an entry with `env` or other keys); pointing at this install is `pyrite mcp-setup` again. Before, the two commands of a failed change were alternatives the wording did not match, both failed as duplicates when another entry was present, and an unreadable file was still offered `claude mcp add`, which replaces it. A file that cannot be read now gets no `claude` command anywhere in the report. An entry whose kept arguments, env or other keys `claude mcp add` cannot write back (a NUL in an argument, for one) stops before `claude mcp remove` as `CLIENT_ENTRY_NEEDS_HAND_EDIT`, naming what it carries. Before, the start check stopped an entry with a NUL argument first, as `ENTRY_WOULD_NOT_START`, which did not say why. A NUL only in the command being replaced is still a plain change. A bug after a client was changed no longer ends the command without its report: the notes, the tool counts and the GUI-config hint can fail without losing it. A `--force` over a `pyrite` entry that is a string or null no longer reports `failed` when `claude mcp remove` fails and the file is untouched. After a failed change that left no entry, the suggestion says a re-run writes the write tier and no extra arguments. An existing entry with a stray argument or an invalid tier (`mcp --tier admin bogus`, `mcp --tier nonsense`) stops with `ENTRY_WOULD_NOT_START` instead of being rewritten and reported `changed`: the start check asks this install's `pyrite mcp` to read the arguments, where it used to run them with `--help`. A `pyrite` entry in another Claude Code scope that differs from the user-scope one (a local-scope entry, which `claude mcp add` without `-s user` writes for one project and which takes precedence there, or `./.mcp.json`) is listed in the new `other_scopes` key and a note, and never changed. `docs/getting-started.md` shows a failed report and how to read it.

A plugin's `get_type_metadata()` now takes effect for `protocols`, `guidelines`, `goals` and `evaluation_rubric` as well as `ai_instructions`, `field_descriptions` and `display`; the registry used to drop the four. No bundled plugin supplies them. The core `event` and `relationship` field lists now name the file keys (`actors`, `source_entity`, `target_entity`), so `pyrite create --template` and the schema endpoints show those instead of the old spellings. Create and update accept both spellings on every surface (CLI `-f`, MCP, REST, the web form) and write the same file key: `actors` on an event, `source_entity` and `target_entity` on a relationship. Before, `actors` (and `source`, `target`) landed under `metadata:` where nothing reads them.

Index health now reports an indexed file as missing only when its path is absent. Files with malformed frontmatter or other load errors no longer appear in both categories.

`pyrite extension install --verify` now loads the installed distribution's own `pyrite.plugins` entry points in a fresh interpreter, so a correct editable plugin verifies (exit 0), a plugin whose entry point raises exits 3 naming the entry point and its error, and an unrelated broken plugin no longer changes the answer (#786).

One rule now decides where a file's frontmatter ends, and every reader under `pyrite/` and `extensions/` follows it (the changes page in `web/` and the one-off scripts in `scripts/` still carry their own split, out of scope). The reference is Hugo and YAML, not the old loader.

Files that read differently, for the better: a BOM, leading blank lines, `--- ` or `--- # comment` on the opening line, blanks or a tab after the closing `---`, and an indented `---` inside a block scalar or a `---` inside a quoted value are all read correctly now by `pyrite schema validate`, `create --body-file`, `add_entry_from_file`, templates, the markdown importer, collection export, the cascade and journalism alias readers, `ids pin` and the cascade migration scripts. A typed entry whose file starts with a BOM, or whose closing `---` has trailing blanks, loads as its own type instead of an `event`. The importer no longer invents a second entry from a horizontal rule in the body, and reads an entry with no body and no final newline. `pyrite export` of a collection no longer builds an entry out of prose that has two `---` rules.

Files that are now refused, visibly, with a typed error naming the line: a first line that starts with `---` and is not a valid opener (`----`, `---x`, `---` + a tab or NBSP; dev refused these too), a column-0 line before the closing delimiter that starts with `---` but is not one (`----`, `---x`, `---` + NBSP; Hugo reads these as a closer plus body), TOML (`+++`) and JSON (`{`) frontmatter (Hugo reads them), and frontmatter that never closes. `create --body-file` and `--stdin` exit with an error on these instead of storing the YAML as the body; the importer raises instead of dropping the frontmatter of an entry whose YAML does not parse; `list_templates` skips such a template with a warning instead of failing. A `# comment` after a delimiter now belongs to the delimiter line. The cascade migration scripts still write with LF line endings. `pyrite index build` on files without these shapes gives the same index as before.

A markdown file is one entry: the importer, `pyrite import --format markdown` and `POST /api/entries/import` never split a body into entries by default, so a valid entry whose body has horizontal rules, or a fenced frontmatter example, imports whole. Multi-entry streams are opt-in (`pyrite import --stream`, the `stream=true` query parameter, `import_markdown(..., stream=True)`). With it on, a `---` line directly followed by a `title:`, `type:` or `id:` line starts the next entry, which must close and parse or the file is refused; the limits are that an entry must start with one of those keys and that a `---` inside a code block is not understood. A known limit: a file that starts with blank lines is now read as frontmatter when the text between its first two `---` lines parses as a mapping (Hugo reads it the same way; this reopens the risk Tier A r1030 closed for that shape), and indexes with an empty title.

Overlay backlink and outlink reads preserve distinct relations between the same entries, including custom relations, while still preferring the overlay version of the same link (#623).

Ignore superseded entry-list responses and errors so overlapping KB, filter, or pagination changes keep the latest list and loading state.

Graph node search now highlights matching titles after asynchronous graph loading and data refreshes, and clearing the query restores the original node and edge styles.

### Security

The local Docker compose file now publishes the server on 127.0.0.1 only, so a server with no credential is reachable only from the machine it runs on. **Upgrade note:** if you reached the old container from another machine on your network, that access stops. To restore it deliberately, turn on auth (`PYRITE_AUTH_ENABLED=true`), then publish the port wider and remove `PYRITE_PUBLISHED_ON_LOOPBACK` from the compose file (and from any `docker-compose.override.yml`, since Compose merges port lists).

`pyrite serve` and `pyrite-server` now warn at startup when they act without a credential on a non-loopback address, and name how to bind to loopback or turn on auth. A server started another way, such as `uvicorn pyrite.server.api:app --host 0.0.0.0`, is not covered: the app cannot see its bind address. The new `PYRITE_PUBLISHED_ON_LOOPBACK=true` (set by the compose file) silences the warning only inside a container with auth off.

The container path was verified by parsing the compose file in tests, not by running a container.

## [0.25.6] - 2026-10-01

Fix release for frontmatter integrity. **Upgrade if you run `pyrite update`, `task update`, `link`, MCP `kb_update` or REST `PATCH`/`PUT` on entries with hand-written frontmatter:** 0.25.5 could delete or rewrite keys the request did not name.

**Upgrade note:** enums declared in `kb.yaml` are now enforced. A KB whose data has drifted from its declared values refuses off-list writes after upgrading; the entry under Changed gives the migration (`validation.enforce_enums: false`, clean up, then remove the setting).

### Added

- **`pyrite qa validate` reports a file that uses a Pyrite-reserved key for a field of its own** (#557): rule `reserved_key_collision` (warning), naming the file and the key, when the value does not fit Pyrite's model (`provenance: {source: ...}`, `importance: high`) and suggesting a rename.

### Changed

- The README, SECURITY.md and the configuration docs now say plainly that multi-user use (accounts, per-KB permissions, anonymous readers, the public `/site`, shared servers) is experimental: treat every KB on a shared instance as readable by every user of it. Isolation reports are fixed in regular releases rather than emergency patches.

- **Enums declared in `kb.yaml` are now enforced: a write with an off-list value is refused by default (#555).** Before, a `values:` list was silently ignored, `validation.rules` entries with `enum:` were never evaluated, and `list` fields were never checked, so validators reported clean over real drift. Now `options:` (canonical) and its alias `values:` on `select`, `multi-select` and `list` fields, list `items: {options: [...]}`, and rule-level `enum:` are all checked, the same way by writes, `qa validate`, `ci`, `schema validate` (the pre-commit hook) and `index health`. A new switch, `validation.enforce_enums` (default `true`), decides whether an off-list value is an error that refuses the write (naming the field, the value and the allowed list) or a warning. It is independent of `validation.enforce`, which still governs every other check. `allow_other: true` still makes a field's finding a warning.
- **An entry that is already off-list can be updated again (#47).** An update that leaves an off-list value as it was, including a whole read echoed back, succeeds and returns that value as a warning; this covers plugin vocabularies such as software-kb's `kind` too. Changing the field to another off-list value, or adding an off-list list element, is still refused, and create is always strict. `pyrite update` now prints the write's `warnings` in its JSON, as REST and MCP already did.
- **`pyrite index health` reports off-list values** under a new key, `off_list_values` (`{kb, id, type, field, value, allowed, origin, severity}`), including custom fields kept in an entry's metadata. A kb.yaml enum's rows make the status `unhealthy` (exit 1) when `enforce_enums` is on and `warning` when it is off. Rows from a plugin validator's enum are always `warning`; rows for an `allow_other` field are `info` and leave the status unchanged.
- **Shipped schemas no longer constrain one type's field with a KB-wide rule.** A `validation.rules` enum applies to every entry with the field. `docs/desk-schema.yaml`'s `status` rule now lists every task workflow state (`claimed`, `review`, `failed` and `cancelled` were missing, so claiming a desk task would have been refused); the `software` init template and the software-kb preset no longer carry an ADR-only `status` rule (the software-kb validator checks each type's status for a KB with `kb_type: software`; a KB made by `pyrite init -t software` is registered as generic and has no status check until #572); the `movement` template's `status` enum is now a field enum on `practice`, so events are not refused. `pyrite task create` and `pyrite import` now print the write's schema warnings, as `create` and `update` do. `schema validate` warns when `validation.enforce_enums` is not a boolean (only `false` turns enforcement off).
- **Upgrade note.** A KB that relied on the old behaviour, with data that drifts from its declared enums (including `values:` lists and rule `enum:`s that used to be ignored), now refuses off-list writes, and `index health` and `ci` report it as failing. To migrate: set `validation.enforce_enums: false` in `kb.yaml`, clean up guided by `pyrite qa validate` and `pyrite index health` (`off_list_values`), then remove the line. **A KB created from an older template keeps that template's rules in its own `kb.yaml`:** if it was made with `pyrite init -t software` (or the software-kb preset), delete the `status` rule under `validation.rules` (it lists only ADR statuses and now refuses backlog, design-doc and milestone statuses); with `-t movement`, move the `status` rule to `types.practice.fields.status: {type: select, options: [active, deprecated, evolved]}`; a desk made from `docs/desk-schema.yaml`, replace its `status` rule with the current one.

### Fixed

- **MCP `kb_update` stores keys the entry type does not declare**, the way `pyrite update -f` and REST `PATCH` do (#455); it used to drop them and report `updated: true`. Keys a `kb_get` result carries that no update writes (the id, path, timestamps, managed fields, index columns, and `null`s for fields the entry does not use) are not written and are listed in the result's new `ignored` field. A `null` for a key the type does not declare is also set aside, so `kb_update` can set such a key but not clear it.

- **`pyrite index reconcile` no longer proposes moving every file whose type sets a `file_pattern` (#474).** It now moves only entries whose type has a templated subdirectory (such as `backlog/{status}`), keeps each file's name, and leaves static placements and `__collection.yaml` files where they are. A bad template path is reported for that entry instead of stopping the run.

- **Unknown CLI output formats now return a usage error instead of a traceback (#529).** `pyrite get` and `pyrite search` reject unsupported `--format` values during argument parsing with exit code 2.

- **One task with a word priority no longer fails every task listing** (#554). `pyrite task list` and every cross-KB task listing ended with `invalid literal for int() with base 10: 'medium'` when any task in any KB had `priority: medium`. A task's priority is now read on its 1-10 scale wherever it is read: `low`/`medium`/`high`/`critical` as 3/5/7/9, a whole number however written (`7`, `'7'`, `7.0`) as that number, anything else as the default 5, each with a logged warning naming the task; the file keeps the value as written. `pyrite qa validate` reports a task whose priority is not an integer from 1 to 10 (rule `task_priority`, naming the file), and its schema check now reads the fields a core type keeps outside `metadata` (a task's `priority`, `assignee`, `due_date`...) from the file as written, which it used to report as missing; a `kb.yaml` that retypes a task's `priority` (a select of words, say) is reported once, naming the file and the field (rule `schema_retypes_core_field`). An existing index keeps the old value of an unchanged file, because `pyrite index sync` re-reads only files whose content changed: run `pyrite index build` (or `pyrite index build -k <kb>`) once after upgrading to re-read every file.

- **An update no longer deletes or rewrites frontmatter keys the request does not name** (#557). A key whose value Pyrite's model cannot represent -- a `provenance:` block of a KB's own shape, `sources: a book`, `importance: high`, a `links: [a, b]` shorthand -- used to be dropped or rewritten by every `pyrite update`, REST `PATCH`/`PUT`, MCP `kb_update`, `task update` or `link` on that entry, while the command reported success. The file's value is now written back exactly as it was unless the field itself is changed. Naming a Pyrite-managed key such as `provenance` is still refused, before anything is written, and the message now says to rename the file's key.

- **Sending a `kb_get` result back to MCP `kb_update` changes only what you changed** (#561). A field still at the value the read returned is not written and is listed in the result's new `unchanged` field (apart from `ignored`, which names keys no update writes), so `importance: high` is no longer rewritten as `5` and a task no longer grows `importance: 5` and `priority: '5'`. Updating an event's `status` (echoed or set) no longer fails with `'str' object has no attribute 'value'`; an unknown status is refused with the allowed values. `tags: Foo` (and `aliases: Foo`) is read as one tag instead of its characters, and a bare URL in `sources:` is read as the source's URL. An existing index keeps the character tags and empty source URLs of files that have not changed since, because `pyrite index sync` re-reads only changed files: run `pyrite index build` (or `pyrite index build -k <kb>`) once after upgrading.

- **Frontmatter stays a string for every YAML reader, not only Pyrite's own** (#568). `pyrite update -f decision=yes` used to write `decision: yes` bare; a reader implementing YAML 1.1 (PyYAML's `safe_load`, the most common Python YAML library) resolves that to the boolean `true`, not the string `"yes"` Pyrite itself reads it as. Any string Pyrite writes -- a value, or a frontmatter key, since an undeclared key is stored as given (#407) -- that a YAML 1.1 reader would resolve to something other than a string is now quoted, at any nesting depth and inside list items: `yes`/`no`/`on`/`off` in any case, `true`/`false` in any case, `~`/`null`, and 1.1-only numbers such as sexagesimal `1:30`, `0777`, `0o17`, `1_000`. A real boolean or number stays unquoted, and a value already quoted in the file keeps its own quoting style. **Migration:** the next write of *any* entry re-quotes every such value already bare in that file, not only the field being changed -- a whole-document dump, not a line patch. The value itself does not change, only the bytes that represent it.
  - Known limit: bare `y`/`Y`/`n`/`N` are left unquoted. PyYAML's own bool resolver does not treat them as booleans (`yaml.safe_load("y")` is the string `'y'`), so this still round-trips through PyYAML, but a stricter YAML 1.1 reader -- Go's `yaml.v2`, for one -- does read bare `y`/`n` as booleans, and a Pyrite string with exactly that value will not round-trip there.

- **REST `PUT /api/entries/{id}` no longer rewrites a value a client echoed back unchanged** (#569). Like MCP `kb_update` before #561's fix, a caller that reads an entry and PUTs it back with one field changed rewrote `importance: high` as `5` and `tags: Foo` as `['Foo']`. PUT now routes through the same `KBService.split_echoed_update` comparison MCP uses; a field sent at the value Pyrite's own reading already has is left alone and named in the response's new `unchanged` field (`ignored` names a key a PUT may never set). Both are new fields with a default of `[]`, like the existing `warnings` field, so they always appear in the response -- empty when nothing was set aside -- and only ever name a key the client actually sent.
- **A bare-string `sources:` value is read as a one-item list instead of disappearing** (#569). `sources: https://x.org` or `sources: a book` used to parse to `[]`, silently dropping the source from the index, search and the API; it is now read the way a one-item list would be -- a URL keeping its `url`, a mapping (`sources: {title: x, url: y}`) the way a dict list item already was, any other scalar as a title. Writing the entry back without changing `sources` keeps the file's scalar form.

- **CLI `--field` values preserve commas unless the schema declares a list field.**
  `create`, `update`, and `task create` now keep ordinary text such as `1,600`
  or `Portland, OR` as strings while still splitting comma-separated values for
  declared `list`, `multi-select`, and `tags` fields; JSON string literals are
  also accepted.

## [0.25.5] - 2026-09-26

Security release, from the 0.26 multi-user security review. **Upgrade if you run Pyrite with auth enabled, serve `/site`, or connect MCP clients over HTTP.** An MCP session now acts only for the credential that opened it, and ends when that credential is revoked, logged out or expired. Cookie-authenticated writes must come from an allowed origin. Content from knowledge bases is sanitised in the web app, which now sends a content security policy. Changing a knowledge base's access takes effect everywhere at once. Reads of links, lookups, queries, the graph and QA stay within the knowledge bases the caller can read. Config saves no longer write environment-supplied secrets to disk. This release also carries ADR-0037's single authorization policy point and error contract, entry-identity fixes, crash-safe config saves, and four contributor changes (#462, #471, #502, #505).

**Upgrade notes:**
- **Dependencies:** `fastapi>=0.132` and `mcp>=1.27.2,<2`. With an older MCP library, `/mcp` is not mounted and the server logs the required version.
- **REST errors** from the central handler now use the `{"detail": {"code", "message", ...}}` shape that other endpoints already used. Read `body["detail"]["code"]`.
- **Cookie-authenticated writes need an allowed `Origin`.** Behind a reverse proxy that rewrites `Host`, add the public origin to `cors_origins` (`PYRITE_CORS_ORIGINS`).
- **Access changes on hand-written config KBs:** changing the default access of a KB defined in a hand-written `config.yaml` now returns 409, naming the file. Edit the file instead. KBs the server manages (repo-subscribed and ephemeral) remain editable.
- **Extension authors:** link and lookup reads (`get_backlinks`, `get_outlinks` and related calls) now require `readable_kbs=`. Pass the caller's readable set, or `UNSCOPED` (from `pyrite.services.access_policy`) only when there is no caller.

### Added

- `pyrite links asymmetric -k <kb>` now finds one-way links within a single knowledge base. Passing the same KB with `--kb-a` and `--kb-b` also returns each link once; two-KB checks are unchanged (#465).

### Changed

- `pyrite rename X X` (and `KBRepository.rename`) now refuses a rename to the same id with a validation error instead of silently doing nothing, which left an unindexed entry invisible (#493).

- Error codes now live on the exception classes (`pyrite/exceptions.py`)
  instead of being decided separately per transport, closing the gap where
  the same exception answered a different code on different surfaces.

  **REST.** A `PyriteError` that reaches the central handler now answers
  in the same `{"detail": {"code", "message", "retryable", "hint"?}}` shape
  every `HTTPException(detail={...})` site already used. **Before this
  release the central handler answered a flat `{"code", "message"}` body**,
  so a client reading `body["code"]` from those responses must now read
  `body["detail"]["code"]`. Status codes are unchanged. Most responses are
  unaffected: 91 of 124 `HTTPException` sites already answer their own
  code in the `detail` shape and are untouched. The code string changes
  for these classes when the central handler answers them:
  - `UndeclaredTypeError`, `EntryExistsError`, `SchemaViolationError` and
    `InvalidGitRefError` now answer their own codes (`UNDECLARED_TYPE`,
    `ENTRY_EXISTS`, `SCHEMA_VIOLATION`, `INVALID_REF`) where the central
    handler previously answered the generic `VALIDATION_ERROR` for all
    four (their status codes are unchanged).
  - `ClipperBlockedHostError` now answers `CLIPPER_BLOCKED_HOST` where the
    central handler previously answered `INTERNAL_ERROR` (both 500).
  - A bare `ValidationError` (and any subclass without its own code, e.g.
    `TruncatedBodyError`) answered by the central handler now answers
    `VALIDATION_FAILED` where it previously answered `VALIDATION_ERROR`.
    `VALIDATION_FAILED` is the spelling REST's write pipeline
    (`server/endpoints/write_refusal.py`, bulk per-item results) and MCP
    already used; the central handler's disagreeing second spelling is
    gone.

  **MCP.** Where MCP's code used to differ from REST's (`NOT_FOUND` vs
  `ENTRY_NOT_FOUND`/`KB_NOT_FOUND`, `READ_ONLY` vs `KB_READ_ONLY`,
  `CONFIG_ERROR` vs `CONFIG_CONFLICT`/`CONFIG_SAVE_REFUSED`,
  `REQUEST_REFUSED` vs `STORAGE_ERROR`/`PLUGIN_ERROR`, and
  `VALIDATION_FAILED` vs `INVALID_FRONTMATTER` for `FrontmatterError`
  specifically), MCP now reports REST's code and carries its own previous
  code for one release in a new `legacy_error_code` field, so an existing
  MCP caller matching on the old string keeps working through the
  transition. The next release removes `legacy_error_code` and MCP's code
  becomes the same string REST reports. `kb_bulk_create`'s and
  `POST /api/entries/import`'s per-item results, and every extension's
  `CREATE_FAILED` fallback, now emit the exception class's own code the
  same way — for the common case (a bare `ValidationError`, e.g. a missing
  title) that code is `VALIDATION_FAILED`, unchanged.

  **CLI.** Core CLI write commands have not adopted the class-level codes
  yet (`cli_error_from`, added by this release, has no call site), so their
  output is unchanged; wiring them will emit the exception's own code (e.g.
  `ENTRY_NOT_FOUND`) where several commands today emit the generic `ERROR`
  (`#481`). The **extension** CLI create commands (zettelkasten,
  software-kb) do change: they read the exception's `error_code` and fell
  back to `CREATE_FAILED`, and since every `PyriteError` now carries a code
  (the base's is `INTERNAL_ERROR`), a failed create there now reports the
  exception's own code instead of `CREATE_FAILED`.

  **Server log.** The central handler's Python logger name changed from
  `pyrite.server.api` to `pyrite.server.errors` (the handler moved to its
  own module); anything grepping or filtering server logs by logger name
  for this handler's lines needs to match the new name.

  **`StorageError`, `PluginError` and `ConfigError`** now have a fixed,
  safe `public_message` (ADR-0037 §3) shown over REST and MCP instead of
  `str(exc)`, which could carry server-side detail (a database driver's
  own text, a plugin's traceback fragment, a real filesystem path) at some
  raise sites; the real detail still reaches the server log. Their
  subclasses that already had their own `public_message`
  (`ConfigSaveRefusedError`/`ConfigFileUnreadableError`, #377) are
  unaffected. The fixed message replaces the raw text wherever these
  classes reach a caller:
  - MCP: the `error` of `kb_orient`, `kb_create`, `kb_bulk_create` (whole
    call and each item), `kb_update`, `kb_delete`, `kb_link`,
    `task_decompose`, `task_checkpoint`, schema set, `kb_commit`,
    `kb_push` and `kb_registry_add`; the social create tool, the
    journalism-investigation create/log-source/promote tools, and the
    software-kb reorder and backlog-create tools.
  - REST: each item of `POST /api/entries/import`, publish's
    `push_error`, the batch link write-back's per-position error, and the
    index job `error` field (admin `GET /index/jobs`, MCP
    `kb_index_job_status`).
  - CLI: bulk create (`pyrite import`) prints the fixed message for a bare
    `StorageError`/`PluginError`/`ConfigError`; the raw text still reaches
    the terminal through the log on stderr. `zettel new` and `sw new-adr`
    print `str(e)` unconditionally (#506 -- there is no transport boundary
    to protect on the operator's own terminal, so this release never ships
    with those two masked).

  (ADR-0037 theme 2)

- Web: the New-entry form and the Web Clipper now offer only a KB's declared
  types when it declares any, requiring an explicit choice (auto-selected
  only when the KB declares exactly one) rather than an arbitrary default,
  with an explicit "use a type this KB does not declare" control as the only
  way to reach the rest; the web client no longer sends
  `allow_undeclared: true` unconditionally on every create, clip or import.
  `GET /api/entries/type-schemas` reports the KB's declared types as an
  additive `declared` field. (#392)

### Fixed

- **Extension writes go through the write pipeline (#391).** MCP `social_post` and `pyrite zettel new` used to write entries directly via `KBRepository.save`, bypassing `KBService`'s create pipeline: an existing id was silently overwritten, no validators or before/after-save hooks ran, and neither surface indexed the new entry until a separate `pyrite index sync`. Both now go through `KBService.create_entry`, so an existing id is refused with `ENTRY_EXISTS` (the file is left byte-identical), hooks run, and the new entry is searchable immediately.

- **`sw new-adr` goes through the write pipeline, and `file_pattern` gains entry-field placeholders (#391).** `sw new-adr` used to write the ADR file directly, bypassing `KBService`: an existing ADR number or id was silently overwritten, no validators or before/after-save hooks ran, the new ADR wasn't indexed until a separate `pyrite index sync`, and a KB that failed to resolve silently fell back to writing `./adrs` under the current directory. It now creates through `KBService.create_entry`: an existing id, or a **different** id that would resolve to the same on-disk path (e.g. two ADRs given the same `adr_number`, or two without one at all), is refused with `ENTRY_EXISTS` and the existing file is left byte-identical; no KB resolved refuses with `KB_NOT_FOUND` instead of writing anywhere. `TypeSchema.resolve_filename` (`file_pattern`) now supports the entry's own fields as placeholders, with an optional Python format spec (e.g. `{adr_number:04d}`), alongside the existing `{id}`/`{slug}`/`{date}`/`{title}`/`{type}`; a field the entry doesn't have, or one that is empty/whitespace/`None`/starts with `.`, falls back to the type's default filename rather than refusing the create, while a pattern or data bug (a format-spec mismatch, a positional or attribute/index placeholder, a NUL byte, an over-long resolved name, or a value that would escape the type's folder with a path separator or a `..` path component) is refused with a `ValidationError`. The software-kb `adr` type declares `file_pattern: "{adr_number:04d}-{title}.md"` so new ADRs keep their existing `NNNN-slug.md` filename and `adr-NNNN` id. Updating an existing entry never re-resolves its filename -- only create does -- so a `file_pattern` type's title or field edit no longer renames the file on every save.
- **ADR numbering can still race, but the losing side never overwrites.** `sw new-adr` allocates the next `adr_number` by reading the index's current max, same as before this fix; two concurrent runs can still compute the same number. The resolved-path check above and the write that follows it are two different moments, so the check alone could not close the race -- the create pipeline's actual file write (`KBRepository.save`, `Entry.save`) is now exclusive for a brand-new entry: it refuses with `ENTRY_EXISTS` instead of silently overwriting if another process's write lands first, at the one point a filesystem call can enforce it atomically. It does not retry with the next number -- the losing run must be re-run.
- **Renaming an entry of a `file_pattern` type no longer deletes its file.** `KBRepository.rename` re-resolved the filename after changing the id; a pattern with no `{id}`/`{slug}` placeholder (e.g. the software-kb `adr` type's `{adr_number:04d}-{title}.md`) re-resolved to the SAME path as the source, since neither field changes on a plain rename, and the rename's own `src.unlink()` then deleted the file it had just written -- `renamed: true`, zero files left. A file's name is fixed at creation, so rename now keeps a `file_pattern` type's existing filename (only the frontmatter `id:` changes), matching how an update already keeps the file where it is; the unlink is also now refused whenever the destination and source resolve to the same path, as defense in depth. `IndexManager.sync_incremental` is fixed to match: a file whose id changed without its path changing now retires the old id's index row instead of leaving a stale duplicate, and only when that row still points at the file being processed -- two files swapping ids, or a new file taking over an id an old file gave up, both end with the same rows a full reindex would produce.
- **An entry whose type declares `file_pattern` keeps its filename on rename.** Only the `id:` frontmatter field changes; the on-disk filename never does, for any `file_pattern` type, not just ones without `{id}`/`{slug}`.
- **The exclusive create-time write now falls back on filesystems without hard links.** `os.link` (used to make a create's publish step refuse a concurrent collision instead of silently overwriting) raises a plain `OSError` -- not the collision error -- on FAT/exFAT and some SMB/FUSE mounts, which would have failed every create there. The publish now falls back to claiming the filename with `O_CREAT|O_EXCL` (still exclusive) when hard links are unavailable, and to an ordinary write (guarded only by the write pipeline's own existence check) if neither mechanism is supported.

- Saving `config.yaml` is crash-safe: Pyrite writes a temp file, fsyncs it, renames it over the old one and fsyncs the directory, so a crash can no longer leave a truncated registry. The saved file keeps its mode and owner (a root save restores the original owner). When the directory is not writable, the file has hard links, or the owner cannot be restored, Pyrite writes in place and logs a warning. A symlinked `config.yaml` stays a symlink. A config file whose `knowledge_bases` is `null`/`false`, or that has an entry with no `path`, is now reported as unreadable instead of being overwritten (#405).

- **A login, registration or GitHub sign-in no longer stalls every other request while it waits for a busy database (#440).** These handlers ran their database work inline on the server's event loop; a write blocked behind another connection's write lock (a long index sync, a concurrent login) could stall unrelated requests for up to the busy timeout. Their database calls now run off the event loop. SQLite's write-lock timeout is also now set explicitly in one place (4 s) rather than relying on the driver's own unstated default, and a storage test pins the transaction mode (a read starts no transaction; a write opens a deferred one) that the session-cap fix (#435) depends on.

- **Some safe, useful error messages hidden by ADR-0037 theme 2's fixed `StorageError`/`PluginError`/`ConfigError` messages are unmasked again, without unmasking the whole class (#506).** Each affected raise site now has its own narrow exception subclass (`KBAlreadyExistsError`, `IndexSyncRecoveryHintError`, `DroppedHookRefusedError`, `MissingOptionalDependencyError`), safe by construction, with `public_message = None` so its real text reaches every caller unchanged:
  - `kb_registry_add` over MCP now names a duplicate KB the same way REST already did ("KB 'x' already exists", code `CONFLICT`), instead of the generic "The configuration is invalid...". `CONFLICT` maps to REST status 409 -- both from `server/errors.py`'s `_STATUS_BY_CODE` table directly now (not only via `ConfigError`'s fallback row, which happened to agree) and from `POST /api/kbs`'s own hand-coded `except ConfigError` catch, which already answered 409 before this change. Every current caller of `KBAlreadyExistsError` (REST, MCP) already answers `CONFLICT`/409; nothing else changes status.
  - The "Run `pyrite index sync` to recover" hint after a rename whose index sync failed or left the new id unresolved, the dropped-before-hook write refusal (a plugin's `before_save`/`before_delete` hook was dropped at registration for not matching the `(entry, ctx)` contract), and the `pip install 'pyrite[ai]'` hint for a missing Anthropic/OpenAI SDK all reach REST, MCP and the CLI again instead of only the server log.
  - The two CLI create commands that print an exception's message on the operator's own terminal (`zettel new`, `sw new-adr`) show `str(e)` unconditionally now -- there is no transport boundary to protect on a local terminal, so masking there was pure information loss.

  `pyrite import`'s per-item results are unchanged code: they go through `KBService._refusal_result`/`_safe_message`, the same shared function REST's `POST /api/entries/import` and MCP's `kb_bulk_create` use, which can't tell which transport is asking and so keeps masking a bare `StorageError`/`PluginError`/`ConfigError` there too. The dropped-before-hook refusal above is the one case in a bulk import that's unmasked now, because its raise site itself changed; any other masked error in a bulk import still shows the fixed sentence on the terminal, with the real text reaching only the server's stderr log.

  Every other `StorageError`/`PluginError`/`ConfigError` raise site is unaffected: the base classes still show their fixed, safe sentence for detail that is genuinely unsafe to return (a database driver's text, a plugin's traceback fragment, a real filesystem path).

- **Entries are found by the id their file holds, not by its filename (#483, #484; ADR-0038 step 1).** A file named `alpha.md` that holds id `beta` is no longer returned for `alpha`, so `delete alpha` can no longer remove entry `beta`. An entry with no `id:` line (its id derived from the title) is now findable by `update`, `rename` and `delete`, and a create with that id is refused instead of writing a second file. Lookup now walks the same files as `pyrite index sync` (it used to skip `_`-prefixed folders). **Changed for vaults without `id:` lines:** looking a note up by its *filename* no longer finds it when its title gives a different id. Use the title-derived id (the one `pyrite index sync` indexes), or add an `id:` line; the "not found" error now names the file and the id it holds. Delete removes only files it is certain are the entry: every file whose `id:` states the id among the indexed file and the files named like it. When the id is derived from a title and more than one file derives it (two notes titled "Draft", or untitled notes), delete refuses and lists the files, so you can add an `id:` line to the one you mean. A scalar id (`id: true`, `id: 123`) is now read the way the index stores it (`'1'`, `'123'`).

- CLI create, update, delete, and link errors now retain `NOT_FOUND` and `KB_NOT_FOUND` codes.

- **KB validation and schema writes handle missing index data safely (#458).** `pyrite kb validate` warns and validates YAML-configured KBs when the index database cannot be read, and its structured output reports `drift_checked: false` when content-drift checks are skipped. Schema writes through the CLI and MCP now clearly refuse a missing KB directory instead of recreating it.

- Web: an expired session is now noticed. A 401 on an authenticated request
  clears the signed-in user, which moves the live-update socket's identity
  to anonymous or none as appropriate; the existing `/login` redirect then
  takes over. A 401 from `login`/`getMe` or while already signed out does not
  trigger this, and a 403 never clears the user. (#420)
- Web: `npm run dev`'s Vite proxy now forwards `/ws` to the backend, so the
  live-update socket works under the dev server the way it already did in
  production and in the auth e2e world. (#421)

### Security

- `GET /api/entries/types` and `GET /api/entries/type-schemas` now require read
  access to any `kb` they are asked about, refusing an unreadable KB exactly as
  every other entries route does; with no `kb` named, `/api/entries/types`
  reports only the entry types found in the caller's own readable KBs.

- A change to a KB's access setting now applies on the next request everywhere it is read -- the API, MCP, the public site, its sitemaps and live-update connections -- and removing an entry or a KB now removes it from the public site. The setting of a KB defined by hand in `config.yaml` can no longer be changed through the API or the web UI (the API answers 409 naming the file; the settings page shows the control disabled): edit `config.yaml` and restart. Ephemeral and repository KBs, which the server writes into `config.yaml` itself, stay editable.
- The public site's landing page and a KB's index pages are now re-rendered on the first visit after they go stale, including the first visit after upgrading; no manual re-render is needed. A page below the landing that is not in the cache now answers 404 rather than "not yet rendered".
- Saving `config.yaml` (creating an ephemeral KB, subscribing to a repository, changing a server-managed KB's access setting, `pyrite config set`) now writes back only the file's own content plus the change made; values supplied by environment variables are no longer written into the file, and KB entries that did not change keep the operator's own text.

- A KB-scoped REST write is now authorised against exactly the knowledge bases
  the handler acts on, whatever the request's `Content-Type`; a write that
  names no knowledge base is refused rather than checked against the caller's
  global role. The server extra now requires FastAPI 0.132.0 or later.
- A state-changing request authenticated by the session cookie is now refused
  unless its `Origin` (or `Referer`) is the server's own origin or listed in
  `cors_origins`, in every authentication mode. Requests authenticated with an
  API key in the `X-API-Key` header are unaffected.

- An MCP SSE session now acts only for the principal that opened it: each message is checked against that principal, and one from any other caller is answered as an unknown session. A session also ends when its credential does (logout, a role or KB grant change, or session expiry), so a reconnecting client is served at its current tier and scope. The local rate-limit exemption now applies only to the local stdio transport, and rate-limit buckets key on the principal's kind and id. Requires `mcp` 1.27.2 or later.

- Reads that follow links between knowledge bases now stay within the KBs the
  caller can read, on the REST API and MCP, plugin tools included:
  - backlinks and outlinks;
  - the graph and its link counts;
  - QA validation, assessment and status;
  - link-discovery exclusions;
  - entry and task lookups made without naming a KB.
  A link to an entry the caller cannot read is shown as a link to a missing
  entry, and an entry or task in such a KB is reported as not found. Callers
  without KB-level restrictions see no change.
- An empty or whitespace-only KB name is treated as naming no knowledge base,
  everywhere. A request that sends one is answered within the caller's own
  readable KBs, including the AI summarize, auto-tag and suggest-links
  requests, a collection's metadata, and an entry's blocks.
- For extension authors, a breaking change: the storage and service reads
  that can cross knowledge bases now require a `readable_kbs` keyword and
  raise `TypeError` without it. These include `PyriteDB.get_backlinks`,
  `get_outlinks`, `get_graph_data`, `get_orphans` and `get_related`, and
  `KBService.get_entry`, plus the graph, QA, wikilink, collection-query,
  link-discovery and task-lookup methods. Pass the caller's readable set.
  Pass `pyrite.services.access_policy.UNSCOPED` only from code that has no
  caller identity at all, such as a command-line tool; never from a request
  or tool handler.

- Collection queries, stored query collections, title and wikilink lookups,
  wanted pages and the social reputation score now stay within the knowledge
  bases the caller can read, including a knowledge base named inside the query
  or link text; one the caller cannot read answers as one that does not exist.
  The social plugin now records the knowledge base on each reputation
  adjustment; adjustments recorded before this release, which carry none, count
  only for unscoped callers.
- A repository sync request over the API names exactly one repository.
  `pyrite repo sync` with no name still syncs all of them.

- HTML built from KB content is sanitised before display; the web app is
  served with a Content-Security-Policy; only http(s) links are rendered as
  links.

## [0.25.4] - 2026-09-25

Security release. **Upgrade if you run Pyrite with auth enabled, or if you open Pyrite in directories you did not create** (cloned or downloaded trees). With auth enabled, the instance now stays closed to strangers until its operator decides: sign-up waits for an admin created with `pyrite-admin user create`, self-registered users read only the KBs you open to them, and login and registration are rate-limited. A `.pyrite/config.yaml` found in a working tree is no longer trusted with anything beyond that tree's own KBs and index. See the operator actions below. This release also carries the write-path fixes the investigation workflow depends on, entry version history for server writes, search and site-cache robustness, and three contributor fixes.

### Changed

- **One write pipeline: every create surface refuses the same entry with the same code.** REST, MCP and the CLI now share one create/update pipeline in `KBService` (#378). A refused write reports a stable `error_code` everywhere — `UNDECLARED_TYPE`, `ENTRY_EXISTS`, `SCHEMA_VIOLATION` or `VALIDATION_FAILED` — instead of a per-surface `CREATE_FAILED`/`UPDATE_FAILED`; REST answers a duplicate id with `409`. See docs/json-contracts.md, "Write refusals".
- **MCP `kb_create` no longer exempts core types from the undeclared-type refusal**, matching the CLI (#197): in a KB whose `kb.yaml` declares types, `entry_type: note` is refused with `UNDECLARED_TYPE` unless the type is declared or `allow_undeclared: true` is passed. REST `POST /api/entries` and `/api/entries/import`, `pyrite add` and `pyrite import` apply the same refusal, with an `allow_undeclared` / `--allow-undeclared` override.
- **REST create and update return warnings.** `POST`, `PUT` and `PATCH /api/entries` responses carry a `warnings` list with the schema's non-blocking findings, as MCP already did.
- **`pyrite import` exits 1 when any record is refused**, prints each refusal with its code, and `--dry-run` now reports the records the pipeline would refuse. The JSON importer carries every field of a record through instead of a fixed whitelist, so the fields of core and plugin types (`role`, `kind`, `status`, …) are imported and validated instead of dropped. Together with #386, the fields of a type declared only in `kb.yaml` are kept and validated too.
- **MCP `kb_update` takes its field set from the entry's type** (its model and its `kb.yaml` fields) instead of a fixed core list; a `kb.yaml`-declared field of a custom type is now written instead of silently ignored, and `id`, path and timestamps are never rewritten.
- **Updates refuse fields Pyrite maintains.** REST `PUT`/`PATCH /api/entries/{id}` and `pyrite update --field` refuse `id`, `file_path`, `kb_name`, `links`, `sources` and `provenance` with `VALIDATION_FAILED` (setting `id` used to leave a second file), and so do a task's audit fields (`status_change_log`, `evidence`, `agent_context`, `assigned_at`) and an ADR's `adr_number`; MCP `kb_update` ignores them. Entry types, including plugin types, declare such fields with `managed_fields`.
- **The web app keeps its type behaviour.** The web client sends `allow_undeclared: true` on create, clip and import, so the New-entry form, which offers every core and plugin type, still works in a KB whose `kb.yaml` declares types. `POST /api/clip` now takes `allow_undeclared` like the other create endpoints and reports the pipeline's codes (`ENTRY_EXISTS` is a 409).

- **One plugin validator and hook contract, checked once at registration.** `PluginRegistry` now checks every plugin's `get_validators()` and `get_hooks()` callables against the single supported signature — `(entry_type: str, fields: dict, ctx: dict) -> list[dict]` for validators, `(entry, ctx)` for hooks — the first time that plugin's validators/hooks are needed, and caches the result for the registry's lifetime; a non-conforming callable is refused (logged once, dropped) instead of discovering the mismatch as a `TypeError` swallowed at call time. **A 2-argument `(entry_type, fields)` validator no longer runs at all** — the legacy fallback that used to call it is gone; every validator must accept `ctx` as a third positional argument. A validator that binds the contract but still returns the old `list[str]` shape (instead of `list[dict]`) has its non-dict items dropped with a warning rather than crashing a caller. A `before_*` hook (`before_save`/`before_delete`) that gets dropped as non-conforming now refuses the write for that KB (fail-closed, matching what a raising hook already did) rather than silently proceeding without it; a dropped `after_*` hook only logs a warning, since the operation has already succeeded. `HookRunner` now owns both the core-hook and plugin-hook phases under one raise-before/swallow-after contract.
- **The `cascade` and `journalism-investigation` extensions' validators were on the old, non-conforming signature: their validation was silently disabled** since the 3-argument contract was introduced, so a `cascade-research` or `journalism-investigation`/`known-entities` KB now refuses writes it previously accepted silently — an `actor` with no title, an `asset` with no `asset_type`, an out-of-range `importance`, and similar rules each extension already declared but never actually ran. **Existing entries already in a KB that violate one of these newly-active rules are not touched retroactively — they are refused the next time they are edited**, not flagged automatically. Run `pyrite qa validate -k <kb>` (or `pyrite index health`, which reports the same drift for `status` fields) to find entries that would now fail validation before they're next edited. See `kb/standards/extension-development.md`, "Validator signature".
- **`investigation promote-claim` (CLI) and `investigation_promote_claim` (MCP) accept the promoted edge's endpoint fields.** Promoting a claim to `ownership`/`funding`/`membership` never set the edge type's own required relationship fields (`owner`/`asset`, `funder`/`recipient`, `person`/`organization`), so every promotion was refused once the journalism-investigation validator started actually running (#424). `--owner`/`--asset`/`--funder`/`--recipient`/`--person`/`--organization` CLI options and an `endpoint_fields` MCP argument supply them; a promotion missing the required pair is refused with a clear message (not a raw `SchemaViolationError`), and `--dry-run`/`dry_run` now runs the same endpoint check. The MCP argument accepts only those field names, as strings. A dry run does not yet run the KB's full validation, so a real run can still refuse what it showed (#427).

- **MCP: a locked or busy database is `retryable: true` (#431).** A search that fails because another connection holds the index returns `retryable: true`, so an agent may retry it. Every other storage fault (schema drift, a missing table, a corrupt file) stays `retryable: false`. The `error_code` is unchanged (`REQUEST_REFUSED`), and MCP now logs each storage fault with its traceback. `SearchService.search` takes an optional `semantic_query`, the text the semantic leg embeds when it should differ from the keyword query.
- **Lowercase `and`/`or`/`not` no longer turn off quoting, so write operators in uppercase (#431).** Before, a lowercase operator word made the whole query pass through unquoted. Now the other tokens are quoted as usual, so in `title:foo and bar` or `foo* or bar` the column filter and the prefix match become literal text. Write `title:foo AND bar` or `foo* OR bar` to keep them as FTS5 syntax.

- **`scripts/test-affected --run` and the pre-push hook no longer re-run tests that already passed on the same code.** A pass on a clean tree records a stamp (the tree's SHA, the Python version and the tests run) under the git common directory, shared by every worktree; a later run -- the pre-push hook's, which looks up the tree being pushed -- that the stamp covers prints `already passed on tree <sha> (...); skipping` and exits 0. A dirty tree, a failure and a partial run are never stamped. `--force` or `PYRITE_PUSH_FORCE=1` runs anyway. After a load-caused failure, `scripts/test-affected --run -- --lf` re-runs only the failures. CI's push to `dev` likewise skips the test matrix and the frontend job when the merge queue already passed that exact commit; the smoke layer still runs.

- `verify-red` no longer touches your checkout: it runs a pull request's new and edited tests in a throwaway worktree of the merge base, first with only the PR's test files and then with the whole change, uncommitted work included. It reports one line (`verify-red: 3 red · 0 import-only · 0 unexpected pass · 1 n/a`) and a row only for each test that is not red. `@pytest.mark.control` marks a deliberate negative control. CI also reports advisory diff coverage (80% of changed lines) and keeps both in a `test-evidence` artifact (#368).

### Removed

- **`PluginRegistry.run_hooks` and `PluginRegistry.run_hooks_for_kb` are gone.** Both ran plugin hooks directly; that responsibility moved to `HookRunner`, which now owns the raise-before/swallow-after contract for both core and plugin hooks in one place. `PluginRegistry.get_hooks_for_kb` remains, but it is a pure lookup — it returns the hook-point-to-callables mapping and does not run anything. A caller that ran hooks directly through the registry should construct a `HookRunner(plugin_registry=...)` and call `run_before_save`/`run_after_save`/`run_before_delete`/`run_after_delete` instead.

### Fixed

- **A second relation between the same two entries is now recorded instead of silently dropped (#396).** `pyrite link a b -r implements` followed by `pyrite link a b -r supersedes` used to report `Linked:` for the second call too but write nothing — the duplicate check ignored `relation`. The duplicate key is now `(target, kb, relation)`, normalised so a link written before this fix (or by hand, with no `relation:` key at all) still matches the CLI/MCP default relation rather than looking like a second, distinct relation: an identical link stays a no-op and now prints `Already linked:` rather than `Linked:`; a different relation is appended. The CLI confirmation shows the relation again (it was silently swallowed as Rich markup), including on the `--bidi` line, and now names the stored relation rather than the caller's own — those can differ in spelling on legacy data while still matching under the normalisation above. A legacy link with no `relation:` key is reported as `related`, the value it loads as, though the file itself has no relation line. `add_link` returns `created: bool` and `relation: str` (the stored value), and MCP `kb_link`'s result gains a `created` key (additive); MCP still echoes the caller's relation rather than the stored one (tracked with MCP parity in #455).

- **`pyrite task create` now accepts `--field key=value` (#397).** A KB whose `task` type declares required fields — the desk schema's `project`/`kind` — could not be used with `task create` at all: validation refused the create, and there was no option to supply the fields. `--field` (repeatable, no short flag — `-f` is already `--format` on the task commands) fills them, and is refused for any key that already has its own option, for `status`, for a task's managed audit-trail fields, for the service-level fields `update` already refuses on every entry type (`id`, `links`, `file_path`, `sources`, `provenance`, `extra_frontmatter`), for a key that collides with the create pipeline's own parameters (`kb_name`, `entry_id`, `entry_type`, `allow_undeclared`), and for `type`/`created_at`/`updated_at` — a freshly created task can never actually carry them, so setting them used to report success while writing nothing.

- **CLI `pyrite update -f key=value` and REST `PATCH /api/entries/{id}` no longer silently drop an undeclared key (#407).** A key that was neither a model attribute nor named in the KB's schema — `foo` on a note, `parked_awaiting`/`park_until` on a task — used to be dropped without warning: the command reported `{"updated": true}` (REST: 200) and exited 0, but wrote nothing. Both now store the key wherever `create` would have (metadata, or a top-level frontmatter key), through the same schema validation. `update -f type=...`, `-f entry_type=...` and `-f =value` (an empty key) are refused rather than silently landing under `metadata:` with no effect — `entry_type` previously raised a raw `AttributeError` (a property with no setter). A refusal on one of these keys no longer masks a missing KB, a missing entry or a read-only KB: those still answer their own 404/403 first. MCP `kb_update` is unchanged: it still filters through `updatable_fields` and drops an undeclared key, since #380 is already moving that surface's field handling — MCP parity is tracked in #455.

- Admin user management works again: `GET /auth/users`, `PUT /auth/users/{id}/role` and `GET /auth/users/{id}/permissions` now see the caller's session or API key, so a global admin gets 200 where every caller used to get 403. A non-admin caller still gets 403, and a request with no credential now gets 401. With auth disabled and no API keys configured, these routes answer as admin, the same as every `/api` admin route (#330).
- The last global admin can no longer be demoted, whether by themselves or through `PUT /auth/users/{id}/role`; the request answers `409 LAST_ADMIN` and the role is unchanged. Promote another user to admin first (#330).

- **Bulk create refuses invalid items instead of writing them.** `kb_bulk_create`, `pyrite import` and task decomposition now refuse, per item, an entry the KB schema or a plugin validator rejects (#366), with the message and `error_code` `kb_create` gives. Siblings are still created, in order. Callers that sent off-schema values will now see per-item errors.
- **`pyrite links bulk-create` edits an entry where it lives.** It used to re-derive the source entry's path from its type and write a second copy of any entry kept elsewhere (#375).

- **CLI commands now include knowledge bases added with `pyrite kb add` (#363).** Search and named schema commands resolve database-registered KBs when they are absent from config.yaml. Named lookups use config.yaml first; if index lookup fails, the command warns and continues with the YAML config.

- **Behavior note:** bare `kb validate` also checks `kb add` registrations, so a registration whose directory was deleted now makes it fail. For a registered KB whose directory is missing, `kb schema add-type` and `search -k` can still proceed; `pyrite create` already works this way.

- `pyrite index stats` and `pyrite index health` close the index database; an open handle made Windows temporary-directory cleanup fail (#449).

- **`PYRITE_CONFIG_DIR` now moves the index, and a config save never drops a knowledge base it did not name** (#377).
  - With no `settings.index_path`, the index (`index.db`) and cloned repos (`repos/`) default to the directory holding `config.yaml`. So `PYRITE_CONFIG_DIR=/tmp/x pyrite kb add ...` no longer registers into `~/.pyrite/index.db`. A default `~/.pyrite` install sees no change. `PYRITE_DATA_DIR`, then `settings.index_path`, still take precedence (full order in `docs/configuration.md`).
  - **Check this if you use `PYRITE_CONFIG_DIR` or a repo-local `.pyrite/config.yaml`.** `workspace_path` is neither read from nor written to `config.yaml`, and `index_path` is written only once Pyrite itself saves the file. So a hand-written config there with no `index_path` now uses `<that dir>/index.db` and `<that dir>/repos/` instead of `~/.pyrite/`. Run `pyrite index sync` to rebuild the index in its new place, or add `index_path: ~/.pyrite/index.db` under `settings:` to keep the old one. Subscribed clones in `~/.pyrite/repos` can be moved to `<that dir>/repos/`. (`PYRITE_DATA_DIR=~/.pyrite` would keep both, but it also makes `~/.pyrite` the config directory.)
  - `save_config` now refuses (`ConfigSaveRefusedError`) any write that would remove a KB listed in `config.yaml` unless the caller named it in `removed=[...]`, or passes `allow_drop=True`. It also refuses to overwrite a `config.yaml` it cannot read (`ConfigFileUnreadableError`: unparseable, not a mapping, or an entry with no name). Commands that remove KBs (`kb remove`, `repo remove`, ephemeral expiry, unsubscribe) name what they remove, and they check before deleting anything.
  - On refusal, the CLI prints one error line and exits 1. The REST API returns a generic 409 (`CONFIG_SAVE_REFUSED`) and logs the file and KB names server-side. The advice follows the reason: when the file changed since the process loaded it, restart the server or re-run the command; when the file cannot be read, fix or move it (a restart would fail to load it). The write is still in place, not atomic; see the known limits in `docs/configuration.md`. A write through a symlinked `config.yaml` logs the real path.
  - The test suite now sets `PYRITE_CONFIG_DIR` (and clears `PYRITE_DATA_DIR`) for the whole session. `pyrite` subprocesses spawned by tests can no longer read or write the developer's `~/.pyrite`, including the `ephemeral-*` directories the suite used to leave in `~/.pyrite/repos/ephemeral`.

- Cross-KB investigation search groups results by shared entry ID first, then by normalized title, transitively (#61).

- **Entries wait for the selected knowledge base's list before showing an empty state (#45).** Initial loads and KB switches show a loading state until the list request settles; a genuinely empty list still shows its empty state.

- A server write (REST commit, `KBService.publish`, the CLI's `kb commit`) now records a version for every entry the commit touched, readable immediately through the version list and read endpoints — previously only `index build --with-attribution` and repo sync ever wrote a version row, so most KBs' version history and reads were empty. A renamed entry's pre-rename versions are readable too: each recorded version stores the KB-relative path the entry had *at that commit*. An entry's history holds only its own commits: it starts at the commit that added the entry's file, so a path reused by a different entry does not inherit the earlier entry's commits; a rename counts only when git pairs the files at its default similarity threshold **and** the entry id is the same on both sides; a version whose file states a different `id:` is not served; a stored path must stay inside the KB; and history from outside the KB's directory is never recorded. (#432).
- Known limits of entry version history (#432):
  - A rename bundled with an edit large enough to fall below git's default similarity threshold starts the entry's history at the rename.
  - An entry without an explicit `id:` derives its id from its title, so a rename that also changes the title starts its history at the rename.
  - An entry that is deleted and then restored (a revert, or a checkout of the old file) starts a new history at the restore; its earlier versions are no longer listed (#456).
  - History is walked in commit-date order, not ancestry. When a side branch edits an old entry after its path was reused by a new entry, merging that branch can place the old entry's edit before the new entry's add; that edit can then be recorded as the new entry's version and as its `created_by`/`modified_by`. Skewed or imported commit dates can do the same.

- `PUT /auth/users/{id}/role` now answers `409 LAST_ADMIN` only for the specific refusal to demote the last global admin; any other validation failure from the same call now correctly answers `422 VALIDATION_ERROR` instead of being mislabeled `409 LAST_ADMIN` (#416).

- **`promote-claim`'s dry run refuses what the real run refuses.** A dry run used to check only the edge type's own endpoint fields, so it could show a proposal the real run then rejected -- an existing entry id, an endpoint field outside the KB's schema, or a read-only KB. Both branches now build and submit the same spec, so a dry run and a real run agree on every refusal (#427).

- A schema refusal on a `required` or `enum` field now keeps the validator's own explanation instead of showing only `field: required` or the allowed values -- a conditional rule like journalism's "amount is required for payment transactions" is visible in the error again (#429).
- The journalism-investigation extension's claim-to-edge promotion now treats a whitespace-only endpoint field (e.g. `"   "`) as missing, the same as an empty or absent one.

- **Lowercase `and`, `or` and `not` in a search are plain words (#431).** FTS5 only treats uppercase `AND`/`OR`/`NOT` as operators, but a lowercase one used to switch off auto-quoting, so `how do pre-push hooks and CI interact?` failed with `QUERY_SYNTAX` on REST, MCP and the CLI. It now searches. Uppercase operators behave as before.
- **AI chat retrieval no longer fails silently on ordinary messages (#431).** Chat builds its search from the message's words, quoted and OR-joined like link suggestions, so a message such as `thanks :)`, `1) … 2) …` or one containing `and` always searches, where before it found nothing. Link suggestions keep two-letter words such as `AI` and `UX` and drop common lowercase stop words. In hybrid mode, chat and link suggestions embed the message or title itself, not the OR-joined query.
- **Every search failure keeps the `{code, message}` error contract (#431).** A failure in the semantic leg, or a corrupt index file (`sqlite3.DatabaseError`), used to escape as a plain-text `500`. It is now `500 STORAGE_ERROR` on REST, the structured error on MCP, and logged with its traceback. REST's 5xx log lines now include the traceback (they had none). A quoted, dotted column filter the caller wrote (`x AND "a.b":y`) is `400 QUERY_SYNTAX` instead of a `500`.

- A search that link suggestions or AI chat retrieval derive from a title or a message no longer runs a blank search when there is nothing to search. A query syntax error now answers `400 QUERY_SYNTAX` on REST `GET /api/search` and `POST /api/ai/suggest-links`, matching MCP and the CLI, instead of a raw `500` (#414).
- A genuine search-backend failure (a locked database, a disk I/O error, a missing table, a database file that can't be opened) stays a logged `5xx` instead of being relabeled `400 QUERY_SYNTAX` (#414).
- Link suggestions build their search query from the entry title's own words, quoted and OR-joined, so an ordinary title with `AND`, quotes, a hyphen or a colon (e.g. `The "Big Lie" and e-mail`) can no longer fail to parse (#414).
- A plain multi-word search that finds nothing retries OR-combined, and now quotes each term first: a query like `pre-push selection` or `section 230(c) reform` no longer fails with a syntax error blamed on the user during that retry (#361).

- The per-user session cap (`auth.max_sessions_per_user`) now holds when several logins for one user run at once, whether password, OAuth or both: creating a session and evicting the oldest beyond the cap are one write transaction. Evicted sessions are still announced after the commit, so their live-update sockets close. (#435)

- The site cache render status now means what it says: `rendered` is true when the render ran to completion, and `errors` (always present) counts per-entry page failures separately -- a caller checks `rendered and errors == 0` for "all pages are fresh." `errors` was previously discarded on `POST /api/index/sync?wait=true`, not reported at all; `rendered` itself does not go false just because some entry pages failed (#408).
- `POST /api/site/render` now answers `409 BRANDING_INVALID` for an unreadable or malformed `branding.yaml`, instead of a 500.
- `GET /sitemap.xml` and `/robots.txt` no longer fail at all on a broken `branding.yaml` -- a crawler reading a 5xx there takes it as "don't crawl," so these now degrade to default branding (relative URLs, no `site_url`) instead of erroring. `GET /config/branding` still fails with a named `500 BRANDING_INVALID` (the settings UI already has a fallback for it), with a generic message -- no branding file path or YAML parser text in any of these responses. The MCP `research_topic` prompt gets the same generic, structured refusal instead of a raised exception.
- `branding.yaml` validation is now complete: a list or other non-mapping document, a non-mapping `meta:`/`mcp:` block, and a non-string scalar field (`name`, `site_url`, `tagline`, etc.) are all refused as `BRANDING_INVALID` instead of reaching a route as a bare 500 or a wrong-shaped value (e.g. `site_url: [x]` used to crash the sitemap; `name: [x]` used to serialize out of `/config/branding` as a list). **Behaviour change:** a non-string scalar that YAML happily parses and that used to *load without error* is now refused too -- `name: 2024` or `tagline: 2024-01-01` (an unquoted number or date) previously loaded as an `int`/`date` object with no complaint, silently violating every consumer's assumption that these fields are strings; such a file must now be fixed (quote the value) to load at all.
- `BrandingService.get()` itself now logs a broken `branding.yaml` once per file per modification (a module-level, mtime-and-size-keyed cache), instead of a full traceback on every call -- this covers `GET /sitemap.xml` and `/robots.txt`, which build a fresh `BrandingService` per request. `GET /config/branding` still logs on every request despite that cache: the REST central handler in `pyrite/server/api.py` logs every `PyriteError` it converts to a 5xx response (`logger.error(..., exc_info=exc)`), independent of anything `BrandingService` caches, and that handler runs once per request. Separately, that handler no longer logs the same 5xx exception a second time via its own `public_message` line (unconditional before; now only for a refusal below 500). The cached failure's logged traceback also no longer grows across repeated calls to the same broken file -- a cache hit raises a fresh exception carrying the same message instead of re-raising the same object.

Ignore stale web search responses so older requests cannot overwrite newer results.

- The web client's live-update socket now follows the signed-in user. Logging in or switching user closes the old socket and opens exactly one new one. Logging out closes it and opens none when the server admits no anonymous readers (an anonymous socket otherwise); the sidebar's "Log out" now clears the client's session state. The tab that logged out no longer receives, or toasts, events from the previous user's KBs. Other tabs of the same browser keep their sockets until the server closes them (#411). A handshake that fails without ever opening is retried twice with the backoff, then shown as "Real-time updates unavailable". It is tried once more each time the network comes back or the tab becomes visible, and again when the user changes. A refusal after this user's socket has connected once is indistinguishable from a dropped connection and keeps retrying with the backoff, capped at 30 s. A dismissed connection banner stays dismissed while the client retries, until the connection opens or the user changes. (#336)

### Security

- Turning on auth no longer opens the instance to strangers. With auth enabled, web registration and GitHub sign-up are refused until an admin exists, and nobody becomes admin by signing up first: create the first admin with the new `pyrite-admin user create <name> --role admin`. A self-registered user can read, and never write, KBs whose `default_role` is `read` or `write`, plus KBs an admin grants them; users created with the CLI, an invite code or a GitHub org rule keep their global role on every KB, existing users keep the access they had (a migration marks them), and changing a user's role never widens this -- an admin grants it explicitly, for now only through `PUT /auth/users/{id}/role` (`global_access`), and `GET /auth/users` shows it. Users created by the `deploy/*/create-user.py` scripts get public-KB access only. Migration v26's rollback is a no-op: rolling back and migrating up again grants global access to every user present then. GitHub sign-up obeys `allow_registration` and `require_invite_code` unless the provider's `allowed_orgs` or `org_tier_map` vets the account. A login for an unknown username takes as long as a wrong password. An invite code creates at most one account, however many registrations present it at once. `/auth/login` is rate-limited per client and per username (failed attempts), and `/auth/register` per client; over the limit is 429 with `Retry-After` (`settings.auth.login_rate_limit`, `login_rate_limit_per_username`, `register_rate_limit`, or the matching `PYRITE_AUTH_*` variables). The limits are kept in memory per server process and keyed on the connection's peer address: behind a reverse proxy all clients share one budget, an IPv6 client is keyed per address, and anyone who knows a username can lock its password login for about a minute. `settings.auth.require_invite_code` is now read from `config.yaml`. `pyrite serve` warns when registration is open.

  **Operator action:** on a server with no admin yet, run `pyrite-admin user create <name> --role admin` before anyone can sign up. To share a KB with every signed-in user, set its `default_role` to `read` (this also publishes it on `/site`), or grant it per user.

- A live-update socket (`/ws`) now lives no longer than the credential that opened it: logging out, a session expiring or being evicted, a role change, or a KB grant or revoke closes that user's open sockets, and the client reconnects under its new scope. This covers per-user credential changes made in the server process; KB-wide access changes and changes made from another process are not yet covered and are tracked separately. Proposed as ADR-0036. (#411)

- A `.pyrite/config.yaml` found by searching up from the working directory is no longer trusted: it may come with a cloned or downloaded tree. Pyrite reads only its KB registry (KBs inside that tree, from the file or the tree's own index), `index_path` inside the tree, and a few switches (`auto_embed`, `search_mode`, `summary_length`); a KB's `default_role` is kept only when it is `none`, a `default_role` stored in the tree's own index is ignored unless it is `none` (publishing a KB needs a trusted config), `pyrite kb add` refuses a path outside the tree before creating anything, and saving such a config writes back only those keys -- dropping any others from the file -- never credentials or environment-sourced values; every other key -- the embedding model, editor, AI, server, auth and API-key settings, repositories and subscriptions -- is ignored with a warning, and GitHub credentials are never read from or written to that directory. `~/.pyrite` and an explicit `PYRITE_CONFIG_DIR` or `PYRITE_DATA_DIR` are trusted as before, and the worktree configs `scripts/new-worktree.sh` writes are unaffected. The embedding model loader never enables model-supplied code, refuses a model directory that names code outside sentence-transformers, and refuses a bare model name that is also a directory under the working directory; a local model is named by an absolute path in your own config. The `sentence-transformers` floor is now 2.3.

  **Operator action:** if you relied on a repo-local config for settings beyond the KB registry and index location, point `PYRITE_CONFIG_DIR` at that directory.

- `GET /api/entries/{id}/versions/{commit_hash}` now accepts only a hex git object id (4 to 64 characters, abbreviated or full) that names a commit, and refuses anything else with `400 INVALID_REF`: the format is checked before git runs, and an id that names a tree or blob is refused rather than read. Previously the value reached `git show` unchecked, so a read-tier caller could influence how git ran. `git show` now also ends option parsing before the object name. Symbolic refs such as `HEAD` or a branch name are no longer accepted on this route. No operator action is needed (#333).

- `GET /api/entries/{id}/versions/{commit_hash}` now serves content only when the hash is one of the entry's recorded versions; any other commit id in the KB's repo answers `404`, even if the path happens to exist in that commit's tree. The underlying `git rev-parse` and `git show` calls also now run with the leak-isolated git environment used elsewhere, and a KB that is a subdirectory of its git repo can now have its recorded versions read (previously always `404`).

  **Operator action:** version rows are only written by `pyrite index build --with-attribution` (or a repo the repo service syncs), never by an ordinary `pyrite index sync` or `index_all`. On a KB indexed without attribution, no commit was ever recorded, so this endpoint now answers `404` for every hash where it previously served content from any commit that happened to have the path. Run `pyrite index build --with-attribution` (or re-run it after new commits) to populate `entry_version` rows and restore reads. The web UI is unaffected: it only calls the version-list endpoint, which was already empty for these KBs (#415).

## [0.25.3] - 2026-09-25

Security patch. **Upgrade if your server is reachable by anyone other than you**, and especially if anonymous visitors can read (`anonymous_tier: read`/`write`, or a KB with `default_role: read`). Search queries now have a maximum length of 1,000 characters. A longer query is refused with `QUERY_TOO_LONG` on REST (`422`), MCP and the CLI; it is never truncated. Searches that Pyrite builds from stored content (AI chat retrieval, link suggestions, query expansion) are trimmed to fit instead. It also includes three bug fixes: bulk create no longer overwrites an existing entry, a type declared only in `kb.yaml` keeps its fields on create, and `POST /api/index/sync?wait=true` re-renders the site cache.

### Fixed

- **Bulk create and `pyrite import` no longer overwrite entries with duplicate IDs (#359).** Existing entries and earlier entries in the same batch now fail individually with an “already exists” error; their files remain unchanged while valid siblings are imported.

- **A kb.yaml-only type keeps every field it was given on create.** `build_entry` used to construct a type with no Python model class (declared only in `kb.yaml`) from just `tags`, `summary` and `metadata`, silently dropping every other field -- `pyrite create -f severity=high`, MCP `kb_create`, and bulk/import all lost the value (#386). A field given this way is now honoured the same as `created_at`, `importance`, `links`, `sources` and `id` already were for other entry types: it lands as a top-level frontmatter key (or, for a genuinely unrecognized key, is folded into `metadata` and promoted back to the top level on write) -- not left nested under a `metadata:` block. One consequence for callers who were silently succeeding: a select/enum field on such a type is now visible to schema validation, so a KB with `validation.enforce: true` refuses an off-enum value it previously wrote anyway. That enforcement is only as strong as the surface that calls it: `KBService.create_entry` (CLI `create -f`, MCP `kb_create`) validates before writing, but bulk create and `pyrite import` still skip validation entirely (tracked separately, #366/#381/#395) -- an off-enum value that used to be silently dropped on those two surfaces is now silently written instead, until that gap closes.

- **`POST /api/index/sync?wait=true` now actually re-renders the site cache, and the caller waits for it.** The handler is a plain (sync) route with no running event loop, so the old code's `asyncio.get_running_loop()` always raised, and a broad `except Exception` silently swallowed it; a second bug hid behind it — the config it checked (`request.app.state.config`) was never set anywhere, so the render was skipped even when the loop lookup was patched around. Since `wait=true` already means the caller is blocked on the request, a sync that adds, updates or removes entries now includes a full site render as part of that wait — a real cost, paid once, instead of a silent no-op. The render's own outcome no longer affects the sync's own success (a render failure does not turn a committed sync into an error, and the embed-queue drain and `kb_synced` broadcast still happen either way): `SyncResponse` gains a `site_cache: {rendered: bool, error: string|null}` field so callers can tell the two apart. It is `null` when the sync changed nothing (no render was attempted), and `rendered: true` means the render ran: an entry page that fails on its own is logged and skipped, as `POST /api/site/render` already does.

### Security

- **Search queries have a maximum length.** A query over 1,000 characters is refused with an explicit error on every surface (422 `QUERY_TOO_LONG` on REST, a `QUERY_TOO_LONG` validation error on MCP, a clear CLI error); it is never truncated.

## [0.25.2] - 2026-09-25

Security release, the second batch from the multi-user threat-model pass begun in v0.25.1. It covers five areas: per-KB write checks, anonymous visitors' roles, a Host and Origin guard for credential-free servers, GitHub OAuth sign-in, and ephemeral KB privacy. **Upgrade if you run Pyrite with `anonymous_tier: write`; without a credential (auth off and no API key) on a LAN or behind a reverse proxy; from the Render, Fly.io or Railway deploy templates; or with GitHub sign-in.** A single-user install you reach only at `localhost` sees no change beyond the Host note below.

**Before you upgrade, check these:**

- **Reaching a local, auth-off server by anything other than `localhost`?** That includes a LAN IP, `*.local`, or a proxy hostname. Add that name to `allowed_hosts` (`PYRITE_ALLOWED_HOSTS`) first, or requests get `421`. If the web UI is served from another origin, add it to `cors_origins`. `localhost`, `127.0.0.1` and `[::1]` work unchanged. The CLI, MCP over stdio and agents that send no `Host`/`Origin` headers are unaffected.
- **Deployed from a Render, Fly.io or Railway template?** Those templates now start with auth enabled, and the first account registered becomes admin. **Register your admin account immediately after the first deploy.** Until an admin exists, anyone who reaches the URL first could claim that account. To stop open sign-up afterwards, set `PYRITE_AUTH_ALLOW_REGISTRATION=false`. A later release replaces this with an admin created from the command line. If an existing deployment from these templates ran with auth off, enable auth and register now, or set `PYRITE_ALLOWED_HOSTS` to its public hostname.
- **Running `anonymous_tier: write`?** Review recent writes to KBs with `default_role: none` or `read` for content you did not expect.
- **GitHub sign-in configured?** A sign-in in progress at the moment of upgrade fails once; signing in again works. `/auth/github/status` shows the connected GitHub username.
- **Using ephemeral KBs?** On upgrade, an ephemeral KB whose registry entry has no access policy is treated as private and named in a startup warning. Set `default_role` explicitly if it should be shared.

The details, and the behaviour changes (a KB you cannot read answers `404` on every write route, `anonymous_tier` must be `read`, `write` or `none`, and more), are in the Security and Fixed sections below.

### Added

- CI's new advisory `verify-red` job reverts a pull request's implementation changes to the merge base and reports, test by test in the run summary, whether each changed test fails without the fix; a test that passes anyway gets a warning annotation (#352).

- Pyrite has a logo: a pyrite crystal read as a knowledge graph (an isometric cube inside a hexagonal frame, with nodes and edges along the crystal). It replaces the "Py" placeholder in the web app sidebar, landing page and empty overview, the favicon (a simplified cube that stays legible at 16 px), and heads the README. Light and dark variants follow the theme. The SVGs are generated from exact geometry by `docs/assets/logo/build_logo.py`; `pyrite-icon-512.png` is for avatars.

- `pyrite task create --tags a,b` sets tags on the new task, parsed like `pyrite create --tags` (comma-separated, whitespace stripped) (#308, thanks @ShivanshShukla).

- `pyrite task list --priority N` filters tasks by exact priority and combines with the existing status, assignee, parent, and KB filters (#309).

### Changed

- The pre-push hook now runs `scripts/test-affected --run`: a small `core` smoke set plus every test that imports, directly or transitively, a module the branch changed, on 4 workers (`PYRITE_PUSH_WORKERS`). It falls back to the full suite when a branch touches `conftest.py`, pytest or hook configuration, CI workflows or shared test fixtures; `PYRITE_PUSH_FULL=1` forces it. CI still runs the full suite on every pull request. `scripts/test-affected --explain` says why each test was chosen (#356).

### Fixed

- **MCP bulk create preserves valid entries when a sibling has no title.** Missing or empty titles return per-entry failures in input order instead of rejecting the batch at parameter validation (#95).

- **Neighbor discovery now describes its search scope accurately (#65).** With no target KB, results may include entries from the source KB; the source entry and, by default, existing links are still excluded.

JSON output from investigation commands, admin schema, and QA URL checks remains valid when piped, including long values and forced terminal colors. URL checks emit a JSON report for empty results without mixing in progress messages.

- **MCP `resources/read` now serves content instead of erroring on every call (#217).** The SDK adapter was returning the wrong shape to the installed `mcp` SDK, so every read of a `pyrite://` resource failed; the fix makes `pyrite://kbs`, `pyrite://kbs/{name}/entries` and `pyrite://entries/{id}` work over a real session, with the same private-KB scoping the rest of MCP already enforces.

- **`pyrite schema validate --changed` no longer treats every changed Markdown file as a KB entry when no KB is configured (#346).** With zero KBs registered, it now validates nothing instead of failing on ordinary repo files like `CHANGELOG.md`, `README.md`, or `docs/**` for lacking KB frontmatter.

- **The Postgres backend works with SQLAlchemy 2.1.** SQLAlchemy 2.1 made a bare `postgresql://` URL use the psycopg (v3) driver, which the `postgres` extra does not install, so building a Postgres engine failed with `No module named 'psycopg'`. A bare `postgresql://` or `postgres://` URL now always uses psycopg2; a URL that names its own driver (`postgresql+psycopg://`, ...) is used as given.

- **Live updates now arrive for edits made through the REST API and for index jobs.** `entry_created`, `entry_updated`, `entry_deleted` and `kb_synced` from the sync REST routes, and `index_progress` from background index jobs, were silently dropped before reaching `/ws`; only web clips were delivered. Events are now handed to the server's event loop from any thread. `index_progress` is operator information: it reaches only unscoped sockets (an operator API key, or a server with auth off), whichever KB the job covers (#326, #322).

### Security

- **Ephemeral KBs stay private across restarts.** A user's ephemeral KB is private (`default_role: none`: its creator and global admins only), and that policy is now written to the KB registry and `config.yaml` in the same step that creates the KB, so every process — a restarted server, a second worker, the CLI — applies it. Ephemeral KBs created by an admin or `pyrite kb create --ephemeral` are private by default too. The creator's grant and the KB are created together: if the grant cannot be recorded, the KB is removed. **Operator note:** ephemeral KBs created by earlier versions were readable (and writable, at write tier) by every signed-in user after any restart. On load, an ephemeral KB with no `default_role` is now treated as private and a warning names it; this includes a KB registry entry under the workspace's `ephemeral/` directory whose `config.yaml` entry is gone.

- **`POST /api/kbs/{kb}/push` and the MCP `kb_push` tool accept only names.** `remote` must be the name of a remote configured in the KB's repository — a URL or a path is refused — and `branch` must be a plain branch name: a valid branch name that does not begin with `-` or `+`. The pushed refspec is built by the server (`refs/heads/<branch>:refs/heads/<branch>`), so a branch value never names a tag or requests a forced update. `POST /api/kbs/{kb}/export` applies the same branch rule. A rejected value answers `400 INVALID_REF` on REST and a `VALIDATION_ERROR` result on MCP, and git is not run; `pyrite kb push` refuses it too. Every git call that takes a remote or branch value now passes it after `--end-of-options` (or validates it where git has no such marker), including the per-user worktree, merge and diff calls.

- **Writes are checked against the KB they change, not only the caller's global role.** `POST /api/clip` now requires write access on the target KB, and `DELETE /api/reviews/{id}` checks write access on the review's own KB. On every per-KB write route (entry create/update/patch/delete, review create and delete, collection create, task claim, daily-note create, clip), a KB the caller cannot read answers 404 exactly like a KB that does not exist, and a KB they can read but not write answers 403. `requires_kb_tier` on a route that names no KB is now a test failure.
- **Anonymous visitors are scoped per KB on writes, as they already were on reads.** With `anonymous_tier: write`, an anonymous visitor could write to every KB, including private (`default_role: none`) and public read-only (`default_role: read`) ones. An anonymous visitor's role on a KB is now the lower of `anonymous_tier` and that KB's `default_role`, on reads and writes. `anonymous_tier` is a ceiling: `default_role: write` does not let a `read`-tier visitor write, and `default_role: read` or `none` still refuses a `write`-tier visitor. `anonymous_tier` is also validated when config loads: `read`, `write`, or `none` (no anonymous access). Any other value, including `admin`, stops startup with an error.
- **Starred entries are per user.** Before this, any write-tier user could unstar or reorder everyone's stars. Schema migration v24 adds an owner to each star. **On a multi-user instance, all existing stars become the instance's own list, which only auth-disabled and operator-API-key callers see; every signed-in user starts with an empty personal list.** Starring an entry in a KB the caller cannot read answers 404, and anonymous visitors cannot star.

- **A server that accepts requests without a credential answers only the hostnames it expects and refuses cross-origin writes.** This applies when auth is disabled and no API keys are configured, and when auth is enabled with `anonymous_tier: write`. In those modes, requests must be addressed to `localhost`, `127.0.0.1`, `[::1]`, the bind host if it is not a wildcard, or a name in the new `allowed_hosts` setting (`PYRITE_ALLOWED_HOSTS`). Any other `Host` gets 421. A `POST`, `PUT`, `PATCH` or `DELETE` whose `Origin` (or `Referer`, when there is no `Origin`) is neither the server's own origin nor listed in `cors_origins` gets 403. Both rules cover the whole app, including `/mcp`, `/ws` and `/site`. Clients that send neither header, such as the CLI, `curl` and agents, are unaffected. **Operators:** API-key mode (auth disabled with `api_key` or `api_keys` set) and auth-enabled servers without anonymous writes are unaffected. If you serve a credential-free instance under a LAN or proxy hostname, add that name to `allowed_hosts`. If you serve the web UI from another origin, such as a Vite dev server on a non-default port, add that origin to `cors_origins`. Behind a reverse proxy that rewrites `Host` to the upstream, UI writes (including login) get 403 until the public origin is in `cors_origins` or the proxy keeps the public `Host` (`proxy_set_header Host $host`). The Render, Fly.io and Railway deploy templates now start with auth enabled. On an existing deployment made from one of them with auth disabled, either enable auth and register the first account, which becomes admin, or set `PYRITE_ALLOWED_HOSTS` to its public hostname. See docs/configuration.md.

- **GitHub sign-in and GitHub connect complete only in the browser that started them.** The OAuth `state` is now bound to a short-lived, HttpOnly, `SameSite=Lax` cookie set when the flow starts; the callback refuses a state that arrives without it, clears it whatever the outcome, and consumes each state exactly once even under concurrent callbacks. The connect flow additionally requires the session of the user who started it and otherwise stores no token. **Operators:** users who connected GitHub should open `/auth/github/status` and check that the reported GitHub username is their own; if it is not, disconnect and connect again.

- **Subscribing to or forking a repository never takes over an existing KB or repository.** A KB's name in a subscribed repository comes from that repository's own `kb.yaml`. Subscribe and fork now refuse the whole operation — `400 KB_NAME_CONFLICT` — when a KB in the repository has the name of a KB already registered on the instance, or when two KBs in it share a name; the existing KB's registry entry, path, repository link, permissions and index are unchanged, nothing from the repository is registered, and the clone is removed. A KB name that is not a plain name (1-64 letters, digits, `-` or `_`) is refused with `INVALID_KB_NAME`, and a repository name that is already registered with `REPO_NAME_CONFLICT`. The success body states the access policy of the KBs it registered (`kb_default_role: null`: each user's global role).

- **The pre-rendered `/site` no longer serves private KBs to anonymous visitors.** A site-cache render (`POST /api/site/render`, or an index sync that re-renders) wrote every KB, including `default_role: none` ones, and `/site/*` served the result with no login and CDN-cacheable headers; `/site/sitemap.xml` listed those pages for crawlers. Now only KBs with `default_role: read` are rendered, links and titles from other KBs are left off public pages, `/site/*` answers 404 for any KB that is not public even when a stale cached file exists, and `/site/sitemap.xml` lists only public KBs, by the same rule as `/sitemap.xml`. **Operators:** delete the `site-cache/` directory beside your index (in the containers, `/data/site-cache`), re-render, and purge any CDN or proxy cache in front of `/site`. A KB that should stay on the public site needs `default_role: read`.

- **Stored cross-site scripting in the pre-rendered `/site` pages is fixed.** The site renderer passed raw HTML in entry bodies (and in a `_homepage` entry's intro and sections) straight into the page, and embedded the JSON-LD block with a plain `json.dumps`, so a title containing `</script>` closed the element. Anyone able to write an entry could run script on the application's own origin, where it can call the API as a visiting admin. Entry text is now HTML-escaped before the markdown transforms, link URLs are checked against a scheme allowlist after decoding character references, and the JSON-LD escapes `<`, `>` and `&`. As defence in depth, every `/site` response now sends `Content-Security-Policy` (scripts from the site itself only, no inline script or event-handler attributes) and `X-Content-Type-Options: nosniff`; the pages' scripts moved to `/site/_static/`. **Operators:** re-render the site cache (`POST /api/site/render`) so existing pages pick up the escaping and the new scripts; until you do, pages rendered by an earlier version lose their search box and table of contents under the new policy. If a reverse proxy injects a script into `/site` pages (an analytics snippet, say), the policy blocks it until you allow it with the new `site_csp_extra` setting (`PYRITE_SITE_CSP_EXTRA`), which appends sources in CSP syntax, for example `script-src https://plausible.io 'sha256-…'; connect-src https://plausible.io`; see `docs/configuration.md`.

## [0.25.1] - 2026-09-23

Security release. It fixes authorization gaps in the multi-user path (auth enabled, several users): API-key handling, per-KB checks on export, MCP writes, settings, statistics and repositories, and path handling for entry ids, ephemeral KBs and exports. **If you run Pyrite with auth enabled and more than one user, upgrade**, and read the Security section for what to check on an existing install. Multi-user remains alpha; the 0.26 security review continues (see `kb/roadmap.md`).

### Added

The MCP `task_create` tool now accepts an optional `tags` array and writes it through to the new task, matching the CLI and `TaskService.create_task()`.

### Fixed

- **Concurrent first semantic/hybrid searches on a cold process no longer race to load the embedding model (#207).** `EmbeddingService._get_model()` checked the model cache under a lock but built the (slow, non-thread-safe) `SentenceTransformer` model unlocked, so several concurrent first callers each built their own copy at once — a segfault or hang under real load. The model load now happens inside a double-checked lock: the first caller for a cold model name loads it once, every other concurrent caller waits and reuses the same object, and a failed load leaves the cache empty so the next caller can retry.

### Security

- With auth enabled and no API keys configured (the usual multi-user setup), any `X-API-Key` or `Bearer` value was accepted as an admin key on REST and `/mcp`, giving an anonymous caller read and write access to every KB, private ones included. A key is now accepted only when keys are configured; otherwise the request falls through to the session cookie or the anonymous tier. Installs with auth disabled are unchanged.
  With auth enabled **and** keys configured, every `/mcp` request that was not a valid key (a session cookie, a session-token Bearer, or a bad Bearer) failed with a 500; those now resolve the user or answer 401.
  **Operators:** every release from v0.21.0 through v0.25.0 is affected. If you run a server with auth enabled, upgrade, and check your KBs' git history for entries you did not write.

- **Expiring or removing an ephemeral KB deletes the per-KB permission grants recorded for it.** Garbage collection and forced expiry removed the KB's index rows, files and config but left its `kb_permission` rows — including the admin grant its creator receives — so a KB later registered under the same name inherited them, and the former grantees could read, write or administer a KB nobody had granted them.

- **An ephemeral KB's name can no longer point it at another KB's directory.** `POST /api/kbs/ephemeral` (open to write-role users) used the requested name as a directory under the workspace without validating it, so a name containing `..` or an absolute path created an "ephemeral" KB aliasing an existing directory, including a private KB's, with the caller as its admin. Names are now 1-64 letters, digits, `-` or `_`, starting with a letter or digit, and a name already used by another KB (in config or the KB registry), or whose directory already exists, is refused; both answer 400. A create never overwrites an existing KB registration. Expiring an ephemeral KB (garbage collection or `DELETE /api/kbs/ephemeral/{name}`) now never deletes a directory outside `<workspace>/ephemeral/`.
  **Operators:** if you run a multi-user server, upgrade, then check your config for ephemeral KBs whose `path` is outside `<workspace>/ephemeral/` and remove them; after upgrading they are unregistered on expiry without their directory being deleted.

- **Export and site renderers no longer let a stored `entry_type` or `id` write outside the output directory, or let two distinct unsafe values collide onto the same output file (#221).** `pyrite/services/export_service.py`, `pyrite/renderers/quartz.py`, and `pyrite/renderers/notebooklm.py` each joined a stored, caller-controlled value (an entry's `type` or `id`) directly into a filesystem path. An entry whose `type` or `id` was an absolute path or contained `../` could make `pyrite export` (to a directory, to a repo, `export site`, or `export collection --bundle by-type`) write attacker-controlled content outside the intended directory — reachable via two ordinary write-tier API calls (create an entry, then export) or an id indexed from git frontmatter that was never slugified. A safe `type` or `id` (one that needed no sanitizing) still produces exactly the same file or folder name as before — but a value that needed sanitizing (e.g. `note_`, `note/`, `a/b`) is no longer merged onto the name of another value that sanitizes the same way (e.g. `note`, `a_b`); it now gets a short hash suffix so both survive. `GenericEntry` and plugin types are unaffected functionally, and the exported frontmatter's `type:` still carries the raw value.

- **Exporting a KB to a repository now requires being able to read that KB.** `POST /api/kbs/{kb}/export` checked only the caller's global write tier, so a write-role user with no access to a private KB could push that KB's entries into a repository of their choosing. The route now applies the same per-KB read rule as every read route, and a KB the caller cannot read answers exactly as one that does not exist (404). Admins, operator API keys and installs with auth disabled are unchanged.
  **Operators:** if you run a multi-user server with private KBs (`default_role: none`), upgrade, and review your logs for `POST /api/kbs/*/export` calls by users without access to that KB.

- **An entry id could name a file outside its KB on lookup.** `KBRepository.find_file` turned the id into `<kb>/<id>.md` unvalidated, so the write-tier MCP tool `kb_delete` with `entry_id: "../x"` deleted a `.md` file outside the KB, and an id such as `*` was treated as a glob and deleted whichever entry matched first. Writes were already guarded; lookups (and so delete, load and rename's source) no longer turn a non-plain id into a path, treat an id as a name rather than a glob pattern, and refuse any path that would land outside the KB (including `collection-..`). Ids from frontmatter that are not plain names are still found by the frontmatter scan, inside the KB.
  **Operators:** anyone with write access over MCP could delete `.md` files the server process can reach. Check for missing files outside your KB directories if you exposed `/mcp` with write access.

- **Deleting any KB, or unsubscribing a repository, deletes the per-KB permission grants recorded for its KBs.** Removing a KB through the registry (`DELETE /api/kbs/{name}`, the MCP `kb_registry_remove` tool, `pyrite kb remove`) or unsubscribing a repository (`DELETE /api/repos/{name}`) removed the KB and its entries but left its `kb_permission` rows behind, so a KB later registered under the same name inherited them and the former grantees could read, write or administer it. Grants are now deleted with the KB in the same transaction, on every deletion path. Removing a KB from `config.yaml` alone does not delete it (it stays registered as a user-managed KB), so its grants are kept.

- **The MCP `kb_stats` tool reports only the KBs the connection may read.** Over `/mcp` it returned index-wide statistics to every caller — a private KB's name and row, and totals that counted its entries, tags, links and types — after `GET /api/stats` had been scoped. It now applies the same scoping as the REST route: a scoped connection gets the per-KB map and every total from its readable KBs only; admins, operator API keys and local stdio are unchanged.

- **MCP write tools now enforce the per-KB write permission REST enforces.**
  Over `/mcp`, a session user's global role chose which tools were offered,
  but nothing checked their role on the KB a write tool targeted, so a user
  whose effective role on a KB was `read` (through its `default_role` or an
  explicit grant) could still create, update and delete entries in it --
  `kb_create`, `kb_update`, `kb_delete`, task tools and every write-tier
  plugin tool. The same writes over REST were already refused. A scoped MCP
  connection now resolves the KBs it may write through the same per-KB rule
  REST uses, and every tool registered above the read tier is refused
  (`FORBIDDEN`) unless each KB it names is writable. Operator API keys and
  global admins are unaffected. Plugin read tools are now registered at the
  read tier on write- and admin-tier servers, so they are rate-limited as
  reads, and the journalism-investigation plugin's `investigation_search_all`
  and `investigation_status`, which only read, are now read-tier tools. **Operators:** if you run the HTTP MCP endpoint with users whose
  per-KB role is narrower than their global role, review recent changes to
  those KBs (`git log` in each KB) for writes those users should not have
  made.

- **Operator settings are admin-only, and secret settings are never read
  back.** The settings API let any write-tier caller change instance-wide
  operator settings -- the AI provider, model, base URL and API key -- and
  returned stored credentials such as `ai.apiKey` in plain text to every
  caller who could read settings, including the anonymous tier. Changing an
  `ai.*` setting, or any setting whose name marks it as a credential
  (`apiKey`, `token`, `secret`, `password`, `credential`), now requires the
  admin tier; `GET /api/settings` and `GET /api/settings/{key}` return a
  fixed mask for a secret that is set (listed under `masked`), to every
  caller including admins, and writing the mask back leaves the stored value
  unchanged. Credentials embedded in `ai.baseUrl` (a `user:password@`
  part, or a key or token query parameter) are masked for non-admins. The
  web settings page shows the key as "set on the server", and a change the
  server refuses no longer appears to stick.
  **Operators:** if your instance allowed anonymous or write-tier access and
  an AI API key was stored through the settings page, treat that key as
  exposed and rotate it with your provider, then set the new one as an
  admin. Check that `ai.baseUrl` and `ai.provider` hold the values you
  expect.

- **`GET /api/repos` lists only repositories whose KBs the caller may read.** It listed every subscribed repository to any write-tier user, including those holding a private KB, with their KB names and entry totals. A repository holding a KB the caller may not read is now left out, exactly as if it did not exist — the same rule `GET /api/repos/{name}` applies. Global admins, operator API keys and instances with auth disabled see every repository as before.

- **The `/api/repos/{name}` routes apply per-KB authorization to the KBs a repository contains.** They were guarded by the global `write` tier only, so any write-tier user could read the status of a repository holding a private KB (its KB names, entry count and contributors), sync it, open a pull request from it, or unsubscribe it — which removes its KBs from the instance. Now `GET` requires read on every KB the repository holds, `POST .../sync` and `POST .../pr` require write, and `DELETE` requires admin (the tier `DELETE /api/kbs/{name}` requires, since unsubscribing removes those KBs). A caller who may not read one of the KBs gets exactly the response a nonexistent repository gets on that route; one who may read them but lacks the tier gets 403. A write-tier operator API key can no longer unsubscribe a repository that holds KBs; that now needs an admin key.

- **`GET /api/stats` reports only the KBs the caller may read.** It returned index-wide statistics to every caller, including a logged-in user or anonymous visitor with no grant on a private KB: that KB's name and row in `kbs`, and `total_entries`, `total_tags`, `total_links` and `type_counts` that counted its rows. A scoped caller now gets the per-KB map and every total computed from its readable KBs only (a link counts when both its ends are readable). Global admins, operator API keys and instances with auth disabled see the same index-wide numbers as before.

- The web frontend's transitive `cookie` dependency (under `@sveltejs/kit`) is forced to `^0.7.0` with an npm override, closing CVE-2024-47764 / GHSA-pxg6-pf52-xh8x (low). Pyrite's production web build uses `adapter-static` and never runs SvelteKit's cookie code, so no install was exploitable; this clears the alert and protects `vite dev` / `vite preview`. Even the latest SvelteKit (2.70.3) still pins `cookie ^0.6.0`, so drop the override when it moves.

- **`/ws` now authenticates its handshake and sends each socket only the KBs its
  owner may read (#218).** Before this, anyone who could reach the server could
  open `/ws` with no credential and receive the *names* of private KBs and the
  ids of entries created in them, as they happened (no titles or bodies). The
  handshake now accepts the same credentials as the REST API (an operator API
  key as a header or `?api_key=`, the `pyrite_session` cookie, or the
  anonymous tier when one is configured) and is refused otherwise; a handshake
  whose `Origin` is neither the server's own host nor in `cors_origins` is
  refused too. A socket's readable KBs are fixed when it connects, so a revoked
  grant or a logout takes effect on reconnect. A default local install (auth
  off, no API keys) still needs no credential, but the `Origin` check applies
  there too, so another site open in the same browser can no longer read the
  event stream. If the web UI is served from an origin other than the API's
  host, or a reverse proxy rewrites the `Host` header, add the UI's origin to
  `cors_origins`; a refused handshake is logged as a warning naming both. An
  event that names no KB reaches a scoped socket only if it is a global event
  (`kb_synced`).

## [0.25.0] - 2026-09-22

The community's first release — see the announcement and `kb/roadmap.md`.

### Changed

- **Unreleased changes are now recorded as one file per change under
  `changelog.d/`, not as a bullet in `CHANGELOG.md` (#243).** Every
  `[Unreleased]` bullet was appended at the same spot, so any two pull requests
  in flight conflicted there by construction — five times in one session, three
  of them on first-time contributors' branches, every one resolved by "keep
  both, either order". A fragment is named `<slug>.<section>.md`, so no two
  branches write the same path and neither a rebase nor a merge has anything to
  resolve; `scripts/release.py` assembles the fragments under the version
  heading at release time and deletes them, and refuses an unknown section
  rather than dropping the entry. See `changelog.d/README.md`.

### Fixed

- **The cascade list tools return only rows from KBs the caller may read
  (#223).** `cascade_actors`, `cascade_timeline`, `cascade_capture_lanes`,
  `solidarity_timeline` and `solidarity_infrastructure_types` take `kb_name`
  optionally, and four of them default it to their own KB -- so a scoped caller
  who omitted the name was refused rather than served a KB they may not read.
  Each handler passes the caller's readable set to the storage query alongside
  the name, which means the default KB is served only when it is readable, and
  `cascade_capture_lanes` (which has no default) spans exactly what the caller
  may read rather than the whole index. Unscoped callers are unchanged.

- **A containerised Pyrite now binds `0.0.0.0` and honours the platform's
  `$PORT`, so a Docker or Railway deploy passes its healthcheck (#20).** The
  server defaulted to `127.0.0.1:8088` and ignored `PORT`, so it came up on an
  interface nothing outside the container could reach and the platform killed
  it as unhealthy. Port precedence is now `PYRITE_PORT` > `PORT` >
  config/default, and a non-integer value raises an error naming the variable
  it came from instead of a bare `int()` traceback. Only the image sets
  `PYRITE_HOST=0.0.0.0` — a local `pyrite serve` still binds loopback, so
  nothing on your machine starts listening on every interface because of this
  change. Railway's one-click deploy still needs a volume mounted at `/data`.

- **`pyrite create -t <type>` no longer silently files a different type when the
  KB does not declare the one asked for (#197).** Core types were exempt from
  the CLI's write-side refusal, so `-t note` against a KB whose schema declares
  only `adr | backlog_item | component | standard` skipped the guard, and plugin
  type resolution then promoted it to its most-derived `note` subtype — an ADR
  with `adr_number: 0` under `kb/adrs/`, from a command that asked for a note.
  The refusal now covers every type the KB does not declare; `--allow-undeclared`
  still overrides it.

- **The four protocol finders narrow to the caller's readable KBs in SQL
  (#223).** `find_by_assignee`, `find_overdue`, `find_by_status` and
  `find_by_location` took a single `kb_name`, so the four `kb_find_by_*` MCP
  tools cut the page with `LIMIT` and dropped unreadable rows afterwards -- a
  scoped caller could receive a short page while readable rows existed below
  the cut. Each finder now takes `kb_names` and narrows through the shared
  `kb_names_clause` (a named KB binds, a readable set narrows, an empty set
  matches nothing, `None` is unchanged), and the four handlers pass the
  readable set down. The handler's post-filter stays as the fail-closed
  guard.

- **A `GenericEntry` no longer duplicates its undeclared frontmatter keys into
  a `metadata:` block on save.** `Entry._base_frontmatter` serialized the whole
  `self.metadata` mapping as a nested block while `GenericEntry.to_frontmatter`
  also promoted the same keys to top level, so a no-op load→save grew a
  `metadata:` block the source file never had. Only keys that came from an
  explicit `metadata:` block stay nested now; the rest are promoted once
  (#149). A `metadata:` value that is not a mapping (null, a string, a list, a
  number) is kept verbatim and written back on the next save, with a warning,
  instead of failing the load and saving the file back as a different entry
  type. Deliberate behaviour change: an entry *created* with `metadata={…}` now
  writes those keys top-level only, where `dev` also wrote a nested block --
  except a key the base frontmatter already emits (`title`, `id`, …), which
  stays nested under `metadata:` rather than being dropped.

- **`pyrite index health` no longer reports a `subdirectory_mismatches` false
  positive for every entry of a type whose declared subdirectory ends in `/`.**
  `people/` and `people` are the same directory, but the check compared the
  declared string against a path component, so a KB created exactly as the
  getting-started guide instructs came back `status: warning` with one row per
  entry. Both sides are normalized now, and an entry genuinely in the wrong
  directory is still flagged (#44).

- **`investigation_search_all` and `investigation_find_duplicates` search only
  the KBs the caller may read (#223).** Both take a *list* of KB names, and
  omitting it means "every KB" to the code they delegate to -- so a scoped
  caller who omitted it searched the whole index. Each handler now composes
  what was asked for with what may be read: a list that names KBs keeps the
  readable ones among them, no list means every readable KB, and an empty
  result stays an empty list rather than collapsing back to "every KB".
  Unscoped callers are unchanged. These were the two genuinely cross-KB tools
  in the last extension; the rest resolve to a single KB and are handled
  separately.

- **The single-KB investigation tools serve nothing when the caller may not
  read the KB they resolve to (#223).** Twelve read tools -- `investigation_timeline`,
  `investigation_entities`, `investigation_network`, `investigation_sources`,
  `investigation_claims`, `investigation_evidence_chain`,
  `investigation_export_pack`, `investigation_money_flow`,
  `investigation_qa_report`, `investigation_ownership_chain`,
  `investigation_ftm_export`, `investigation_status` -- settle on one KB when
  none is named: the caller's, or the plugin's own default. A scoped caller was
  refused those calls rather than served a KB they may not read. Each resolves
  through a guard now, which answers with a KB name that matches no entry when
  the resolved KB is not readable, so the tool keeps its normal shape with
  nothing in it. The write-path tools in the same extension keep the
  fail-closed listing, because a caller who may write a KB can read it.

- **Six backlog files no longer carry a folded copy of their own body, or
  another machine's absolute path (#150).** They were committed with a `body:`
  frontmatter key holding the whole entry text as a YAML scalar, and a stray
  `file_path:` key pointing at a worktree on the machine that wrote them. The
  write path already drops both keys on any save, so every load-and-save
  rewrote those files; they have now been re-saved once, deliberately. The
  text is unchanged -- the body section was already the whole entry, and for
  two of them the folded copy was a truncated prefix of it -- and the
  round-trip gate's residual count drops from 69 to 63.

- **`cascade_network` and `investigation_network` page both directions instead of
  returning every neighbour at once (#63).** On a hub node the old response was
  roughly 18k tokens (35 outlinks plus about 130 backlinks for one cascade
  node). Both tools now take `limit` (default 50, `0` means no cap) and `offset`
  per direction, order each direction deterministically so a page never repeats
  or skips a row, and return the true totals plus `truncated` so a caller can
  tell what it did not see. The paging lives in `query_network`;
  `get_outlinks` still has no pagination parameters of its own.

- **The API returned 500s under ordinary concurrent read load: one SQLAlchemy
  `Session` was shared by every request.** `PyriteDB` created a single
  `Session` in its constructor and the server cached one `PyriteDB` on app
  state, so the ~117 plain `def` handlers — which FastAPI runs on anyio's
  40-thread worker pool — all drove one session at once, with
  `check_same_thread=False` silencing SQLite's own guard. The result was
  corrupted result state rather than a clean error, surfacing as
  `IndexError: tuple index out of range`, `InvalidRequestError: This session is
  provisioning a new connection`, `SystemError`, and in CI `This session is in
  'prepared' state` — four messages, one cause. Measured at **75% of 240
  concurrent reads failing** in-process and **9 of 96 requests returning 500**
  at concurrency 8 against a live server; both are now **0**. Each request gets
  its own session via a per-request handle onto the shared engine, closed on
  every exit path, and the connection pool is sized to the threadpool
  (`pool_size=40, max_overflow=20`) so per-request sessions cannot trade the
  corruption for `QueuePool limit ... reached`. `verify_api_key` no longer runs
  synchronous DB work on the event-loop thread, and the shared raw sqlite3
  connection now hands out a private cursor under a lock instead of sharing an
  implicit one. Query results and every endpoint's behaviour are unchanged.
  Fixes #131.

- Postgres: `ensure_schema()` now creates the full-text-search trigger in every schema it sets up. Its guard asked whether a trigger named `trg_entry_fts` existed anywhere in the cluster, so a second Pyrite instance sharing one database in its own schema silently got no trigger — `entry.fts_vector` was never populated and keyword search returned no results, with no error.

- **A `QUERY_SYNTAX` error names the token the caller wrote instead of leading
  with SQLite's fragment (#67).** `detention AND third-party-doctrine` reaches
  MATCH unquoted because the query carries an operator, and SQLite answers
  `no such column: party` (a piece of a token nobody typed), which sent readers
  looking for a schema problem. The message now says the token was read as a
  column reference and shows the quoted form. When the error names a fragment no
  token of the query contains, the previous text is kept unchanged.

- **One field-projection rule for every read surface (#193).** `?fields=` on the
  REST routes, the MCP `fields` argument and `--fields` on the CLI now share
  `pyrite/services/read_shaping.py`: the identity pair (`id`, `kb_name`) is kept
  in every projection, keys the record does not have are never invented, and the
  CLI's `--fields` no longer drops the identity pair (that was #192). A
  parametrised test pins the three surfaces to the same key set for the same
  request, which nothing did before.

- **Release notes credit contributors whose work landed inside someone else's
  pull request (#248).** The notes were built from the authors of *merged* PRs
  only, so a contributor whose PR was closed because another branch carried
  the same fix first was thanked nowhere — #237 fixed a documented-but-missing
  command fourteen minutes before #239 merged the identical line, and shipped
  in 0.24.2 uncredited. `scripts/release.py` now also reads `Co-authored-by:`
  trailers over the release's own commits, which is the form `CONTRIBUTING.md`
  already asks for and the only one that survives the merge queue's squash.

- **A no-op load and save keeps each document's block-sequence indentation
  (#148).** A `links:` block written with its items indented under the key
  (`sequence=4, offset=2`) came back flush with the key, because the single
  shared `YAML()` in `pyrite/utils/yaml.py` never set an indent and ruamel's
  default is `sequence=2, offset=0` -- so a load-and-save with no edit rewrote
  the file. The dumper now reads the numbers out of the parsed tree's own
  line/column records, per document, so nothing is reformatted that was not
  already written that way: hand-written files keep their style, files pyrite
  wrote keep theirs, and new content is emitted exactly as before. A document
  that mixes both styles in one file cannot be reproduced -- the emitter takes
  one setting per document -- and a test says so rather than leaving it
  unsaid.

- **A route's own page title was always overwritten with the brand name.**
  The root layout assigned `document.title = brandStore.name` unconditionally
  in a `$effect`, clobbering whatever `<svelte:head><title>` a route had set,
  regardless of which finished first — a race against when
  `/config/branding` returns. The layout now renders `<svelte:head><title>
  {brandStore.name}</title>` only for the handful of routes that declare no
  title of their own (`UNTITLED_ROUTES` in `web/src/routes/brand-title-routes.ts`,
  pinned against the routes on disk by a structural test); every other route
  never has a layout title effect to be clobbered by. (#49)

- **`social_top` and `social_newest` return only writeups from KBs the caller
  may read (#223).** Both take `kb_name` optionally, so a call that omitted it
  read the whole index. A scoped MCP caller was refused those calls rather than
  served the index (#201) -- safe, but it left the tools unusable for exactly
  the callers they are meant for. Each handler takes the readable set now and
  narrows in SQL, so a scoped caller gets a full page of what they may read,
  and a call that names no KB cannot reach a private one. A named KB binds to
  that KB, an empty readable set matches nothing, and an unscoped caller
  (global admin, operator API key, local stdio) is unaffected. This is the
  first of the six extensions; the rest are still listed in
  `OPTIONAL_KB_TOOLS`.

- **`sw adrs`, `sw components` and `sw standards` are bounded like
  `sw backlog` (#238).** Each returned every matching entry -- no
  `--limit`/`--offset` on the command, no bound on the MCP tool behind it -- so
  on a KB with a few hundred ADRs or components one call could carry the lot
  with no way to page. All six now take the `kb_list_entries` shape: a default
  bound of 50, `--limit 0` (or `limit: null`) for the full list, and `total`,
  `limit`, `offset` and `has_more` on the MCP response. The filter
  (`--status`, `--kind`, `--category`, `path`/`name`) is applied **before** the
  bound, so a filtered page cannot lose a match that sorted past the cut.

- **Every `sw_*` read surface returns only rows from KBs the caller may read
  (#223).** Twelve tools in `extensions/software-kb` take `kb_name` optionally
  -- `sw_adrs`, `sw_backlog`, `sw_board`, `sw_component`, `sw_conventions`,
  `sw_create_adr`, `sw_epics`, `sw_milestones`, `sw_pull_next`,
  `sw_review_queue`, `sw_standards`, `sw_validations` -- so a call that omitted
  it spanned every KB, and a scoped caller was refused such calls rather than
  served the index. Each query now narrows through the same `kb_scope_clause`
  the other extensions use: a named KB binds to it, a readable set narrows to
  itself, an empty set matches nothing, and an unscoped caller (global admin,
  operator API key, local stdio) is unchanged.

- **The task commands can see a KB that is registered in the database (#245).**
  `kb create` and `kb add` register a KB in the database registry, and every
  other CLI path merges that registry into the config before use. The task
  commands read the YAML config directly, so a registered KB answered
  `KB_NOT_FOUND` from `task create` while `kb list` still showed it — success
  and discoverability both lying about write-readiness. They now go through the
  same shared loader as the rest of the CLI.

- **`created_at`/`updated_at`: a file that carried them keeps them, a file
  that did not never grows them.** `_base_frontmatter` re-emits the two keys
  only for entries loaded from a file that had them, as second-precision
  timestamps (`updated_at` only when the caller did not supply one); the
  internal stamp goes through `Entry.touch_updated_at()` so bookkeeping is
  not mistaken for a user edit; and unchanged values keep their source node,
  so a `created_at: 2026-01-15` stays a bare date instead of being rewritten
  as a timestamp, and a value the loader cannot parse (`created_at:` with no
  value, `''`, `Jan 15 2026`) is kept exactly as written rather than replaced
  with the load time (#151).

- **`pyrite update -f` parses its value the same way `create -f` does (#231).**
  The update path coerced ints only, so `-f tags=alpha,beta` wrote the raw
  string; the reader then iterated it as a sequence and tagged the entry with
  the characters of the value, silently dropping it out of tag search,
  `pyrite tags` and every tag-filtered view. Comma-separated lists, JSON arrays
  and objects, floats and booleans now parse identically on both write commands.

- **`wiki_stubs`, `wiki_review_queue` and `wiki_quality_stats` return only
  articles from KBs the caller may read (#223).** All three take `kb_name`
  optionally, so a call that omitted it spanned every KB; a scoped caller was
  refused those calls rather than served the index (#201), which left the tools
  unusable for exactly the callers they are meant for. Each passes the caller's
  readable set into the query -- the same `kb_scope_clause` the social tools
  use -- so the lists and counts describe what the caller may read, and an
  empty set matches nothing instead of everything. Unscoped callers (global
  admin, operator API key, local stdio) are unchanged.

- **`zettel_inbox` returns only notes from KBs the caller may read (#223).**
  `kb_name` is optional on the tool, so a call that omitted it read every KB; a
  scoped caller was refused that call outright rather than served the index
  (#201), which left it unusable for exactly the callers it is meant for. The
  handler takes the caller's readable set now and passes it to
  `list_entries(kb_names=...)`, so the storage query narrows rather than the
  page afterwards -- and an empty set matches nothing instead of everything.
  Unscoped callers (global admin, operator API key, local stdio) are unchanged.

### Security

- **The web clipper re-validates every redirect hop, not just the URL it was
  handed (#219).** `_check_url_safe` refused loopback, link-local, RFC1918 and
  reserved addresses for the first request, and httpx then followed
  `follow_redirects=True` without checking where it landed: a public host could
  answer `302 Location: http://127.0.0.1:8000/api/kbs`, or the cloud metadata
  address, and the clipper returned the internal response to the caller. A
  request hook now runs the same check for every request in the chain, and the
  refusal is the same `ClipperBlockedHostError` a directly blocked URL raises,
  so the two cannot be told apart.

- **The link-discovery routes read every KB a call names, and return
  candidates only from KBs the caller may read (#186).**
  `GET /api/links/discover-neighbors` takes `target_kb` and
  `GET /api/links/batch-suggest` takes `source_kb`/`target_kb`, names the
  per-KB read check in `pyrite/server/api.py` did not look at: a caller could
  name a readable KB and still be served from a private one. Both names are
  resolved like `kb`/`kb_name` now, and
  `LinkDiscoveryService.discover_neighbors`/`batch_suggest` take the caller's
  readable set, so omitting `target_kb` -- which makes the underlying search
  span every KB -- can no longer hand back a private KB's entry as a
  suggestion. The `/mcp` tools `kb_discover_neighbors` and `kb_batch_suggest`
  take the same set, so both surfaces answer alike. Nothing is required of an
  operator.

- **The second, dead `git pull` implementation in `pyrite/github_auth.py` is
  gone, so no unredacted git error text can reach a caller through it (#185).**
  `pull_repo` returned `f"Pull failed: {result.stderr}"` with only the token
  replaced: absolute paths, and whatever else git chose to print, went out
  unredacted, bypassing the path redaction `GitService.sanitize_error` applies.
  Nothing called it — `git grep pull_repo` found only the definition — so there
  is no behaviour change and nothing for an operator to do. A test now pins its
  absence the same way the removed `clone_private_repo` is pinned.

## [0.24.3] - 2026-09-20

"Operational" — see `kb/roadmap.md`.

**The last release from `markramm/pyrite`.** The repository moves to the
`pyrite-wiki` organization next, and 0.25 will be the first release from its
new home. Eight of the 86 pull requests merged into this release came from
outside contributors — @Voyagerroc-Lab, @YaoSong808, @fathirramadhan-web,
@makiaveli1 and @zhongxiao-chang. That is 9%. Of the pull requests open as
this release was cut, 11 of 13 are theirs.

The move is not a rename. It is what makes pull request queues, contributor
permissions and a home for community extensions possible — and the point at
which Pyrite stops being one person's experiment.

### Fixed

- The `pyrite` CLI now configures the package logger at startup, so warnings
  use the standard timestamped stderr format without tracebacks while JSON
  stdout remains parseable. Library imports install only a `NullHandler` and
  leave application and root logging configuration untouched (#196).

### Security

- **Private-KB content was readable over MCP-over-HTTP by any logged-in
  user.** The `/mcp` mount resolved a global tier from the caller's
  credential and applied no per-KB read scoping anywhere in its path — the
  one KB-content surface the REST-side fix did not reach. A plain read-tier
  user could read entry **bodies** from a KB they had no grant on: `kb_get`,
  `kb_read_body`, `kb_list_entries` and `kb_search` all served it, and
  `kb_list` named the KB. MCP now resolves the caller's readable set per
  connection, through the same helper the REST routes use, and enforces it
  at all three content chokepoints: tool dispatch, resources and prompts. A
  KB the caller may not read is reported exactly as one that does not exist,
  so its existence stays private. Anonymous callers were never exposed —
  `/mcp` already rejected them. Operator API keys, global admins and local
  stdio are unscoped, unchanged. Tools that span every KB and cannot yet
  filter (45 extension tools taking an *optional* `kb_name`) are refused for
  a scoped caller rather than served across the whole index; naming a
  readable KB makes them work as before.
  ([#201](https://github.com/markramm/pyrite/issues/201))

- **`web/` dependency bump closes 16 of 19 open Dependabot alerts.** `vite`
  7.3.1 → 7.3.6 (range pinned to `^6.0.0 || ^7.3.5` so it cannot resolve
  below the patched line; GHSA-4w7w-66w2-5vf9, GHSA-v2wj-q39q-566r,
  GHSA-p9ff-h696-f583, GHSA-v6wh-96g9-6wx3, GHSA-fx2h-pf6j-xcff), `svelte`
  5.53.3 → 5.57.0 (direct bump; six SSR/XSS/ReDoS advisories, patched at
  5.53.5 and 5.55.7), `postcss` 8.5.6 → 8.5.28, `picomatch` 4.0.3 → 4.0.7,
  `esbuild` 0.27.3 → 0.28.2 (all three transitive, via `npm update`, no
  direct pin or override needed). `cookie` (GHSA-pxg6-pf52-xh8x) stays open:
  it is pinned to `^0.6.0` by `@sveltejs/kit` 2.x, and the fix needs
  `cookie` ≥0.7.0, which only a breaking `@sveltejs/kit`
  3.x/`adapter-node`/`adapter-static` major would allow.

- CI workflow jobs now declare least-privilege `permissions:` explicitly
  (workflow-level `contents: read`, plus `pull-requests: read` on the
  `changes` job for `dorny/paths-filter`) instead of running with the
  repository's default `GITHUB_TOKEN` scope. Closes the eight CodeQL
  `actions/missing-workflow-permissions` alerts on `ci.yml`.
- **Repo endpoints returned raw git stderr in their *error* bodies, disclosing
  the server's absolute filesystem paths to any write-tier caller.** `POST
  /api/repos/subscribe` on a missing repo answered `400 {"message": "Clone
  failed: Cloning into '/Users/<user>/.pyrite/repos/…'…"}`; `/api/repos/fork`
  and `/api/repos/{name}/pr` had the same shape, and `/api/repos/{name}/sync`
  nested the same text in a 200 body. Every such message is now redacted —
  absolute paths (including ones containing spaces, `~` and Windows drive
  paths) replaced with `<path>`, tokens with `***` — while the full stderr is
  logged at WARNING so the operator loses nothing (CodeQL
  `py/stack-trace-exposure` #51, #52, #53). Clone failures are additionally
  classified into stable, documented codes (`REPO_NOT_FOUND`, `AUTH_REQUIRED`,
  `BRANCH_NOT_FOUND`, `PATH_EXISTS`, `CLONE_TIMEOUT`, `INVALID_REQUEST`,
  falling back to `CLONE_FAILED`); see `docs/json-contracts.md`. Pull and push
  keep returning git's own words, redacted — a merge conflict or a rejected
  push still says so, and remote URLs the caller supplied are preserved.
  Success bodies (`RepoInfo.local_path`, `subscribe`'s `path`) narrowed to
  the workspace-relative form in the entry below.
- **Repo endpoint *success* bodies disclosed the same absolute server paths
  #161 removed from error bodies.** `RepoInfo.local_path` (`GET /repos`, `GET
  /repos/{name}`) and the `path` key in `subscribe`/`fork` responses returned
  the server's real filesystem path (`/Users/<user>/.pyrite/repos/owner/repo`)
  at 200. Both are now relative to the workspace root (`owner/repo_name`) —
  the field stays populated rather than dropped, since `RepoInfo` is public
  REST response shape an external consumer may already read, but discloses
  no server layout or usernames; a path outside the workspace root comes back
  as `"<path>"` rather than leaking the absolute value or raising. Only the
  HTTP boundary changed — the CLI (`pyrite repo list`/`status`) still shows
  the real absolute path for the local operator, and every internal caller
  (fork's `add_remote`, sync, PR, config load) still reads `local_path`
  absolute off the DB row or the service's own dict, unaffected. See
  `docs/json-contracts.md`.
- **Private KBs were readable by any logged-in user, and by anonymous
  visitors on an auth-enabled instance.** Per-KB roles (`default_role: none`,
  explicit grants) were enforced on write routes only; every read route
  returned private content, and search and the KB list disclosed it. Read
  routes now require read on the named KB (404, so a private KB's existence is
  not disclosed either) and cross-KB routes are filtered to the KBs the caller
  may read, in SQL for list, count and keyword search. Operator API keys are
  unaffected (they are the operator's credential). MCP is operator-level and
  unchanged.

  Every route serving KB content is now covered. The first pass reached
  entry by id, list, search, batch read, graph, export and KB
  info/schema/orient; a second pass reached the sixteen endpoint modules
  it had missed — `/tags` and `/tags/tree` (a tag name and its count
  disclose a KB), `/timeline`, `/qa/status`, `/qa/validate`,
  `/qa/validate/{entry_id}`, `/qa/coverage`, both `/entries/{id}/versions`
  routes, `/entries/{id}/blocks`, `/daily/dates` and `/daily/{date}`, all
  four `/collections` reads, `/tasks`, `/starred`, the three
  `/kbs/{kb}/templates*` routes, the three `/reviews` reads, and the four
  `/ai/*` POSTs, whose retrieval now only sees readable KBs. Where a
  route spans KBs the filter is pushed into the query, so `count`,
  `total` and `limit` are computed over readable rows only — a count of
  three for a KB you cannot read is itself a disclosure.

  **A request that names a knowledge base in more than one place is now
  checked against every one of them.** A request can name a KB in its path,
  in either of two query spellings (`kb`, `kb_name`) and in its JSON body,
  and the permission check used to stop at the first place it looked while
  the handler read a different one — so pairing a knowledge base you may
  read with one you may not could return the second one's content, or
  authorise a write to it. Every KB a request names must now be permitted:
  readable for a read route, and at the required tier for a write route.
  A request whose body cannot be parsed is refused rather than treated as
  naming no KB at all.

  `GET /api/kbs/{kb}/changes`, which returns uncommitted entry-level diffs,
  now requires read access to that KB as well as the global read tier.

  `tests/test_read_scoping_is_structural.py` now enforces this: it walks
  the real app's routes and fails for any `/api` route that declares no
  read-scoping dependency and is not on an explicit allowlist where every
  entry carries a reason — and, since a declared check is not the same as a
  check that looked in the right place, it also fails any scoped route that
  reads its KB from somewhere the resolver does not inspect. A new unscoped
  route fails CI with instructions. Meta and admin surfaces (`/stats`,
  `/plugins*`, `/settings*`, `/repos*`, `/worktree*`, the remaining git-ops
  routes, MCP over HTTP) are allowlisted pending the same treatment; they
  are tier-guarded today but not per-KB scoped.

### Fixed

- REST field projections now preserve `id` and `kb_name` (Berkay Byte).

### Added

- **`pyrite --version` (also `-V`), which had never existed.** The CLI
  answered `Error: No such option: --version` for every release up to this
  one. The version itself was never wrong — `pyrite.__version__` reads from
  `pyproject.toml` with an installed-metadata fallback, and a test has pinned
  it since it drifted to `0.12.0` while `pyproject.toml` said `0.24.1`. That
  test covered the package attribute; nothing covered the command line, which
  is the surface a user meets first. Found by the release script's own
  release-layer step on its first real run, against a clean install from the
  release SHA.

- **`scripts/release.py`: a release is one command.** Six ordered steps, with
  every check in front of the first thing that cannot be undone —
  preconditions (clean `dev` at `origin/dev`; `origin` really being the repo
  the `gh` calls name; `vX.Y.Z` existing neither locally, on `origin`, nor as
  a GitHub release, and `origin/main` already an ancestor of the SHA, so the
  publish can only ever fast-forward; the version; a dated CHANGELOG section
  with content; the `release-blocker` label existing, with no open PR carrying
  it), the required CI checks green on that exact SHA (newest run per check
  name, so a rerun to green counts; `--wait-ci` waits, 15 minutes by default),
  the release layer verified *before* the tag exists (install from the SHA
  into a throwaway venv, `pyrite --version`, the getting-started tutorial run
  against that install, a Docker build when docker is present), then `main`,
  the tag and the GitHub release, then reopening `[Unreleased]` on its own
  branch for a PR to `dev`, then a handoff step naming what the release cannot
  do. `--dry-run` is the default and prints every command, writing nothing to
  disk; `--execute` is the only way anything is written. It never passes
  `--no-verify`, never force-pushes, never deletes a ref and never creates a
  label. A failure after the publish step began lists which commands already
  ran rather than claiming nothing was attempted.
  `scripts/run_tutorial.sh` gains `PYRITE_TUTORIAL_VENV` so the tutorial can
  be run against an arbitrary install rather than the checkout's.
- Repo-local configuration: a `.pyrite/config.yaml` in the current directory
  or any parent is used instead of `~/.pyrite` when no `PYRITE_CONFIG_DIR` /
  `PYRITE_DATA_DIR` is set, so a checkout (or a git worktree) can carry its own
  KB registry and index. `scripts/new-worktree.sh` creates one per worktree.
- **A smoke layer: every interface has an end-to-end test in CI.** `tests/e2e/`
  starts `pyrite-server` as a subprocess on a free port against a temp data
  dir and drives it the way a user's client does — REST (`POST /api/kbs`, then
  `POST /api/entries` into it with no restart, then `GET /api/search`), MCP
  over SSE (the advertised `event: endpoint` path, then initialize, tools/list
  and a `kb_search` call over that session), MCP over stdio (`pyrite mcp
  --tier read` as a subprocess speaking JSON-RPC, its tool list asserted equal
  to the SSE one), and embedding prewarm read from `/health` with no write
  issued. `scripts/run_tutorial.sh` runs `docs/getting-started.md` as a test:
  its bash blocks, in order, in one shell session in a temp HOME, against the
  installed package. Each of the three bugs an outside contributor found
  (PRs #3, #4, #5), reintroduced by hand, fails one of these tests while the
  existing 3316 pass. Marked `e2e` and excluded from the default run, so pull
  requests stay at ~3 minutes; a new `smoke` CI job runs it on the push to
  `dev` and on manual dispatch, and is deliberately not a required check
  (ADR-0032 §3a's breadth row).
- `auto_embed` setting (`PYRITE_AUTO_EMBED=0` to disable): embed entries on
  write, on by default. Off means keyword search only, no torch import and no
  model download on the write path; `pyrite index embed` backfills later. The
  first half of #13 (first write on a fresh install blocked on the download).
- `PyriteDB` is a context manager: `with PyriteDB(path) as db:` closes the
  connection on block exit (and on an exception), so callers no longer have to
  remember a manual `db.close()`.
- **The round-trip identity gate.** `tests/test_roundtrip_identity.py` loads
  every entry in a temp copy of the real `kb/` (774 files) through
  `KBRepository`, saves each back untouched, and asserts the bytes are
  byte-identical — the class of bug behind #46, #86 and #87 ("save wrote
  something load did not read") now fails the default suite instead of
  waiting for a human to notice a huge diff in review. Runs in ~1-2s.
  `tests/fixtures/roundtrip/` adds hand-built adversarial shapes (inline vs
  block lists, quoted scalars, a markdown table with `---` dividers, YAML
  anchors/merge keys, a missing trailing newline). 70 real-corpus ids are
  `xfail(strict=True)`, individually and by name, across five classified
  causes: 46 bare-string `links:` items (the residual #69 left, deferred —
  see the fix's own design notes), 11 block-indented `links:` sequences and
  1 `GenericEntry` metadata-duplication case (new findings, filed as #148 and
  #149), 6 files with pre-existing #87 `body:`-fold corruption already
  committed to `kb/` (#150, a data-cleanup issue, not a code bug), and 6
  daily notes normalized by `to_markdown`'s one-trailing-newline rule (not a
  bug). A sixth finding, `created_at`/`updated_at` silently dropped on save
  (issue #151), is pinned by two fixtures rather than a corpus id, since no
  real file uses those keys yet.

### Process

- CI parity: the `ruff check` / `ruff format --check` step now covers
  `extensions/` (54 pre-existing findings fixed: import sorting, unused
  imports/variables, a loop variable, two UP rules), matching the commit-stage
  hook that already lints it — a PR could otherwise go green with lint debt a
  local commit would have blocked. A new `pull_request`-only CI step runs
  `check_fix_commit_has_tests.py --range` over the PR's own commit range, so a
  `fix:` commit without a `tests/` change fails CI even for contributors who
  never ran the local commit-msg hook (all three outside PRs so far were
  fixes without tests). `tests/test_dev_process_config.py` pins both.
- The weekly retrospective: `pyrite-meta-conductor` now says what worked,
  root-causes every failure in its window and fixes what it finds as one
  process change plus one `quality` theme (refactoring, test refactoring) the
  conductor dispatches ahead of features once a week. The conductor leaves a
  tick log in `kb/notes/conductor-log-<week>.md`, files process friction as
  `process` issues as it happens, and stops at the release plan.
- Three skills replace one: `pyrite-dev` is the worker (one theme, one branch,
  one worktree, TDD, a report), `pyrite-conductor` picks work from GitHub
  issues and the roadmap, composes reviewable themes, dispatches a
  `pyrite-worker` agent per theme (Sonnet 5 or Opus 5 by shape of work),
  reviews branches with a `pyrite-reviewer` cold read for risky changes, opens
  and shepherds PRs, and keeps the repo healthy; `pyrite-meta-conductor`
  watches the conductor's loops for the constraint and proposes one measured
  change per run. A PR is one complete theme.
- ADR-0032 is in force: work happens on feature branches, each in its own
  worktree (`scripts/new-worktree.sh <branch>` sets one up with venv and
  hooks); `dev` takes pull requests only, checks green on top of current
  `dev`, no bypass; `main` fast-forwards to CI-verified commits; `v*` tags are
  immutable. Rebase is the default merge. ADR-0033: bugs and requests live in
  GitHub issues, the roadmap in `kb/`.
- The test runner is pinned exactly (`pytest==9.1.1`, `pytest-cov==7.1.0`,
  `pytest-xdist==3.8.0` in the `dev` extra), so every worktree venv and every
  CI leg run the identical version — an unbounded `pytest>=8.0.0` had
  resolved 9.1.1 on 3.12 and 9.0.2 on 3.13, and #81's fixtures passed the
  one-interpreter PR gate under 9.1.1 and broke `dev` on 3.13 under 9.0.2.
  `tests/test_dev_process_config.py` asserts the pins stay `==`. Ruff's `PT`
  (flake8-pytest-style) rule set is now enabled for `tests/` and fixed 14
  mechanical findings (fixture-parentheses, useless-yield, parametrize-tuple);
  the four remaining rule codes need per-call-site judgment and are ignored
  with reasons in `pyproject.toml`. Refresh a worktree venv after this with
  `uv pip install --python .venv/bin/python -e ".[all,dev]"`.

### Documentation

- Six false statements in agent-facing docs, found by a cold read and
  independently re-verified (#229): `CLAUDE.md` documented a `--title` flag
  `pyrite sw new-adr` does not have (title is positional; same fix applied
  to `.claude/skills/kb/SKILL.md` and `.claude/skills/software-kb/SKILL.md`,
  which repeated it) — **@Umar-2026 found and fixed the same `--title` bug
  independently in #237, fourteen minutes before this sweep merged**;
  `docs/json-contracts.md`'s `has_more`/`total` claims
  are replaced with a measured per-surface, per-transport table (`search`,
  `list_entries`, `recent`, `tags`, `backlinks` × CLI/MCP/REST — none of
  them uniform); the 29/11/8 MCP tool-tier counts in `docs/getting-started.md`,
  `README.md` and `pyrite mcp --help` undercounted by 2.4x by omitting 41+
  plugin tools exposed per tier — `pyrite mcp --help`'s counts are now
  generated from the live tool registry (true counts: read 70, write 103,
  admin 112) and the other two docs point to it instead of retyping a
  number; `docs/gemini-mcp-integration.md` and `docs/openai-mcp-integration.md`
  now name which binary (`pyrite mcp` vs `pyrite-server`) each tier default
  applies to, since the two disagree (`write` vs `read`); `kb_bulk_create`'s
  MCP tool description no longer claims best-effort per-entry semantics
  (#95: one malformed entry rejects the whole batch); `AGENTS.md` now says
  `pyrite orient`'s schema block has no field list for plugin-declared
  types (#232) instead of implying it always does.
- `kb/runbooks/setting-up-dev-environment.md` (#212): the troubleshooting
  runbook had drifted from CONTRIBUTING and could not run the suite —
  `pip install -e ".[dev]"` (no `fastapi`, no CLI deps, cannot collect
  tests) is now `.[all]`; the extension install is a `for ext in
  extensions/*/` loop instead of an enumerated list missing `cascade` and
  `journalism-investigation` and naming a nonexistent `task` extension; the
  hard-coded "1780+ tests" is replaced with the `--collect-only` command
  itself, per the counts-drift backlog item.
- CONTRIBUTING: the AI-assisted-contribution note now accepts a git
  `Co-authored-by:` trailer as the declaration (machine-readable, survives
  squash-merge) alongside the existing, still-welcome PR-body mention.
- CONTRIBUTING rewritten for a project with contributors: branch flow and
  required checks (ADR-0032), the three hook stages, where bugs vs roadmap
  items live (ADR-0033), a one-week first-response intent, how to run the
  suite. PR template asks for `Fixes #N` and the failing test; issue templates
  ask for version and install path and route security reports privately.
- README: plugin protocol method names corrected (`get_entry_types`,
  `get_cli_commands`, `get_hooks` incl. `before_index`), eleven built-in types,
  `pyrite/schema/` package, extension list, test and ADR counts, the install
  section shows the git-tag install and its no-web-UI caveat, MCP config uses
  an absolute path, first semantic search notes the model download.
  Contributors credited.
- CODE_OF_CONDUCT names a contact.

### Changed

- **`auto_embed: true` now guarantees that an entry *will be* embedded, not
  that it is embedded when the write returns (ADR-0035).** A write records the
  entry, makes it keyword-searchable immediately, and notes one `pending` row
  in `embed_queue`; it never imports torch and never touches the network.
  The debt is paid on paths that already have a caller willing to wait —
  `pyrite index embed` / `index sync` / `index build`, every `pyrite-server`
  startup, and `POST /api/index/sync?wait=true` — and
  `GET /api/index/embed-status` reports what is outstanding. **Semantic search
  is therefore eventually-consistent:** an entry written a moment ago may not
  be findable by meaning until a drain runs, and a semantic search against a
  KB with no embeddings now says so in `warnings` (naming `pyrite index
  embed`) instead of returning a silent empty list. No background thread is
  introduced (deliberately not copying #102's unjoined daemon thread).
  `auto_embed: false` is unchanged: nothing is enqueued and no embedding code
  is reached at all.
- **MCP reads are bounded by default, and the bound can no longer be
  defeated (ADR-0034 rules 1, 3, 4).** Two behaviour changes for clients
  passing large `body_limit`s: the per-body ceiling drops from **50,000 to
  20,000** characters (92% of measured bodies still fit in one call; the
  rest continue with `kb_read_body`), and multi-entry reads gain a
  **per-response budget of 40,000 body characters** — previously the
  ceiling was per body, so 50 entries at it was a megabyte. Bodies fill in
  request order; an entry reached after the budget is spent comes back in
  place with an empty body, `body_truncated: true` and its true
  `body_length`, never dropped and never reported `not_found`.

  All three numbers are now configuration read at server start —
  `PYRITE_BODY_CHUNK_DEFAULT` (8000), `PYRITE_BODY_CHUNK_MAX` (20000),
  `PYRITE_BODY_RESPONSE_BUDGET` (40000). An invalid value (non-integer,
  ≤ 0, or a default above the max) stops the server with a message naming
  the variable rather than silently falling back, and the MCP tool
  descriptions report the effective values instead of compiled-in ones.

- **A `fields` projection no longer skips body chunking** — the documented
  contract it replaces is retired (ADR-0034 rule 1: a parameter that
  reduces output never disables another bound). `kb_get` and
  `kb_batch_read` with `fields=[..., "body"]` and `body_limit=6000`
  returned 171,189 characters, 28× the explicit cap (#58); the same call
  now returns 12,369. A projection that keeps `body` also keeps
  `body_truncated`, `body_length`, `body_offset` and `body_chunk_size`, so
  a truncated body can still be recognised as one.

  The same hole was open on three read paths the issue did not name, and
  they are closed with it: `kb_search` returned whole bodies for both
  `include_body=true` and `fields=[..., "body"]` (it has no `body_limit`
  at all, so it is bounded at the default chunk within the response
  budget), and `kb_list_entries` and `kb_recent` returned whole bodies for
  up to 200 entries whether or not `fields` was passed.

- Three open process findings fixed: `.claude/THEME.md` is no longer tracked
  (it was gitignored but the already-committed blob kept riding every branch,
  risking add/add conflicts — #122); `scripts/verify-red.sh` now refuses
  (exit 2) when a reverted production file's top-level package resolves
  outside the worktree's interpreter, so a review worktree with a symlinked
  `.venv` can no longer report a suite number measured against the wrong
  checkout — #189; and the PR gate's `changes` classifier gained an `infra`
  output that widens the `test` job's matrix to all three interpreters when a
  PR touches test infrastructure (`conftest.py`, `pyproject.toml`,
  `.pre-commit-config.yaml`, `ci.yml`, `scripts/*`), so a change whose
  behaviour is a property of the interpreter — like #81's `@classmethod`
  fixtures — can't merge green on 3.12 and redden `dev` on 3.13 — #133.
- `web/` dependency bumps (supersedes Dependabot PRs #23-#29, one reviewable
  change): `@sveltejs/kit` 2.53.0→2.70.3 (security fixes — CSRF protection on
  non-production `NODE_ENV` builds, prototype pollution in file-input
  deletion, quadratic-backtracking DoS in `Accept` header negotiation, cookie
  size aligned to RFC 6265bis; also moves `defineEnvVars` to
  `@sveltejs/kit/env`), `@tiptap/core` 3.20.0→3.31.3 (fixes a `mergeAttributes()`
  prototype-pollution advisory and a ReDoS in Markdown attribute parsing;
  pulls `@tiptap/pm` and the prosemirror-* family along in lockstep, and drops
  now-unused transitive deps `linkify-it`/`markdown-it`/`@remirror/*`), vitest
  4.0.18→4.1.11 (with `@vitest/mocker` and the rest of the `@vitest/*`
  family), undici 7.22.0→7.29.1 and nanoid 3.3.11→3.3.19 (both transitive,
  under `jsdom` and `vite`→`postcss` respectively — no direct `package.json`
  entry), devalue 5.6.3→5.9.2 (transitive under `@sveltejs/kit`; also fixes a
  prototype-pollution advisory). `npm audit --omit=dev`: 12 vulnerabilities
  (2 low, 2 moderate, 8 high) before → 8 (4 low, 1 moderate, 3 high) after.
  No source changes required; build, 388 unit tests and `svelte-check`
  (449 files, 0 errors, the 23 pre-existing a11y warnings) all still pass.
- `web/e2e/collections.spec.ts` and `web/e2e/daily.spec.ts` (Package E of the
  Playwright determinism ticket) now assert on the seeded world instead of
  "a list or an empty state": the collection's membership is exactly the
  three seeded people, and `daily.spec.ts` only ever navigates within
  `SEEDED_DAILY_DATES` (auth is disabled in the e2e world, so `GET
  /daily/{date}` creates a note for a date that has none). Found two real
  product bugs in the process (`test.fixme`'d, not papered over): the root
  layout overwrites every route's `<title>` with the bare brand name
  (#49, pre-existing), and `Calendar.svelte`'s month-navigation buttons are
  inert wherever a `selectedDate` is set — an effect immediately snaps the
  view back (#89).
- `web/e2e/search.spec.ts` and `web/e2e/qa.spec.ts` (Package G of the
  Playwright determinism ticket) now assert on the seeded world instead of
  `.or(...)` "results or an empty state" dodges: a seeded query renders the
  seeded entry's title **as a result link** with the loading skeleton gone at
  that moment (`web/e2e/search.spec.ts:44`) — the assertion issue #9 needed to
  be closed, since the "N results" header alone can't distinguish a rendered
  list from one stuck on the skeleton. Removing the `.or()`/`if (count > 0)`
  dodges surfaced that the seeded world is not the zero-issue QA state the
  ticket assumed: `global-setup.ts` creates no links between entries (the
  same fact `graph.spec.ts` already asserts against `/api/graph`), so
  `qa_service.py`'s `orphan_entry` rule fires for every seeded entry, every
  run — `qa.spec.ts` now asserts that deterministic count instead of a
  clean-state dodge. `aria-label` added to the four unlabeled `<select>`s
  (search's KB and type filters, QA's severity filter) and `aria-pressed` to
  the search mode buttons, plus `data-testid` on the search skeleton, the
  search empty state, and the two QA stat cards — additive attributes only,
  no guard logic changed. The two `toHaveTitle` assertions are dropped
  (comment naming #49), following package F's precedent.
- The Playwright e2e suite now seeds and runs against its own KB in a private
  data directory (`web/e2e/global-setup.ts`, contract in `web/e2e/fixtures.ts`)
  with auth explicitly disabled and no server reuse, instead of whatever
  `~/.pyrite` happened to contain — which is why it had been failing
  differently on every run.
- 100 auth tests (`test_auth_endpoints`, `test_auth_service`,
  `test_github_token_storage`, `test_daily_endpoints`, `test_repo_endpoints`,
  `test_ai_quota_enforcement`) now run in CI. Each module carried a stale
  `pytest.importorskip("passlib")` although nothing imports passlib; a fresh
  install never has it, so CI had been reporting those six modules as "1
  skipped" each on every green run.
- The embedding model is loaded once per process and shared by every
  `EmbeddingService` instance (it was loaded per instance; the service is
  constructed in nine places).
- The test suite no longer loads the sentence-transformers model unless a test
  is marked `@pytest.mark.embeddings`. Every entry write in every test had been
  importing torch (~3 s) and calling the Hugging Face hub for metadata; under
  `-n auto` ten workers doing that at once thrashed the machine, and unrelated
  tests showed up at 50+ s.
- CI has one required check, `gate`, so a docs-only PR (matrix skipped) can
  merge; requiring matrix legs by name hung the first such PR.
- CI installs with `uv` (80-130 s of pip resolving per job → ~20 s). A change
  classifier skips the heavy jobs for docs/KB-only pushes and gives KB changes
  a 30 s schema check. Coverage runs in its own job, by manual dispatch only until there is a
  baseline worth enforcing.
  Pull requests test one interpreter (3.12); the push to `dev` after a merge
  runs the full Python matrix (ADR-0032 value chain). Playwright
  runs only by manual dispatch until it is deterministic.
- The test suite runs in parallel (`pytest -n auto`) at pre-push and in CI:
  ~22 min → ~3-5 min. The one xdist-unsafe test (the task-claim race) now uses
  a start barrier and a single group deadline instead of per-process timeouts,
  which also makes it a real race rather than a sequence under load.
- `social`, `zettelkasten` and `encyclopedia` relabelled as example plugins
  (README, `docs/plugins.md`, `docs/getting-started.md`, each extension's new
  `README.md`, `kb/components/*-extension.md`, `pyproject.toml`
  `description`): reference code showing how a Pyrite plugin adds entry
  types, CLI commands, MCP tools and a preset, not supported products.
  Wording only — no package name, entry point, module path, preset name,
  template name, CLI command name, MCP tool name or directory changed.
- CONTRIBUTING: how to claim an issue

### Fixed

- **The first write on a fresh install no longer blocks for over a minute
  downloading the embedding model (#13).** `KBService._auto_embed` took a
  synchronous branch whenever `self._embedding_worker` was unset — and nothing
  in production ever set it, so *every* write on *every* surface imported
  torch and fetched ~90 MB inside the request. Writes now enqueue (see
  ADR-0035 under Changed): measured on a live `pyrite-server` with an empty
  `HF_HOME` and the network blocked, `POST /api/entries` returns in
  milliseconds instead of failing a 2 s budget, and the entry is
  keyword-searchable at once.

- **Writing back a body that a bounded read had truncated silently destroyed
  the rest of the entry.** `kb_get`/`kb_batch_read` return at most the default
  chunk (8,000 characters, `PYRITE_BODY_CHUNK_DEFAULT`) of a long body plus
  `body_truncated: true`; nothing refused that body on the way back in, so an
  agent that edited what it received and saved it replaced a
  170,000-character entry with that fragment — silent, permanent, and produced
  by the safety feature itself. 21% of entries on the maintainer's index are
  long enough to be affected. Every write surface that can receive a
  body now refuses one carrying a truthy `body_truncated` marker, with
  `VALIDATION_FAILED`, `retryable: false` and a message naming `kb_read_body` /
  `body_offset` as the way to assemble the whole body first: MCP's write and
  admin tiers (`kb_create`, `kb_update`, `task_create`, `task_decompose` and
  any plugin write tool, guarded at the dispatcher), `kb_bulk_create`
  per-item, REST `POST`/`PUT`/`PATCH /api/entries` plus
  `POST /api/entries/import` per-record, and the CLI — `pyrite import`
  per-record (exiting 1, so a script cannot read "Imported N" off a run that
  dropped a truncated body), `pyrite create` and `pyrite update`. A write
  without the marker, a write carrying `body_truncated: false`, and a
  metadata-only update that carries the marker but no body are all unaffected.
  ADR-0034 rule 2; the CLI half closes #230.

  `pyrite create --body-file`/`--stdin` lifts a file's YAML frontmatter into
  the entry's fields, so a bounded read saved to a scratch file — the most
  likely way a marker gets persisted before being replayed — is refused too.
  `pyrite update --body-file` does not parse frontmatter and is unchanged: a
  marker there is body content, not a write argument.

  Importer audit: `json` and `markdown` carry the marker through to the
  caller, `yaml` and `csv` strip it through their key whitelists. Both import
  endpoints check every record regardless of format.

- **Extension entry classes silently dropped `aliases` and `_schema_version` on
  every load -> save round trip, and rewrote `importance` back to its default**
  — a `writeup` (social), `zettel`/`literature_note` (zettelkasten), or
  `article`/`talk_page` (encyclopedia) saved at `importance: 9` came back
  `importance: 5` on the next save, because each class's `from_frontmatter`
  hand-rolled its constructor call instead of routing through
  `Entry._base_kwargs`, and `extra_frontmatter` could not rescue the loss since
  all three keys are members of `_BASE_CONSUMED_KEYS`. All six classes now call
  `cls._base_kwargs(meta, body)`; the same hand-rolled-copy pattern in
  `cascade`, `journalism-investigation`, `software-kb` and
  `pyrite/models/task.py` is deleted in favour of the one shared
  implementation. A new registry-wide conformance test in
  `tests/test_frontmatter_round_trip_all_types.py` parametrizes over every
  registered entry type (core + every installed plugin) and pins the
  guarantee for future types automatically.
- **The REST `POST /entries/batch` endpoint now matches the MCP
  `kb_batch_read` contract.** A malformed spec returns a structured
  `VALIDATION_FAILED` (HTTP 400) naming `entries[i]` instead of a 500, a
  `fields` value that is not an array of strings gets the same
  `VALIDATION_FAILED` instead of a near-empty 200, and the `fields` projection
  always keeps `id` and `kb_name`, so `found` can no longer contradict
  `not_found` (#134).

- KBs removed from `config.yaml` become user-managed on the next registry
  sync, so `pyrite kb remove` no longer rejects them indefinitely. Existing
  index data and permissions are preserved; KBs still in the config remain
  protected (#19).
- **`kb_batch_read` no longer crashes on a malformed spec, and every `fields`
  projection keeps the identity pair.** A non-list `entries`, a non-object item,
  or a missing, empty or non-string `entry_id`/`kb_name` used to raise a raw
  `KeyError`, a `TypeError` or a SQL binding error that surfaced as
  `INTERNAL`/`retryable: true`; each now returns `VALIDATION_FAILED` with
  `retryable: false`, naming the offending `entries[i]`. `_project_fields` keeps
  `id` and `kb_name` in every projection (`kb_search`, `kb_get`,
  `kb_list_entries`, `kb_recent`, `kb_batch_read`), so the schema sentence is
  true of all five (#126, #137).
- **A bare YAML date in frontmatter (`created_at: 2026-01-15`) read back as
  the load time instead of the file's date.** The YAML parser produces a
  `datetime.date` for a bare date, and `parse_datetime` only handled
  `datetime`/`str`, so the value fell through to the "now" fallback. Bare
  dates are now anchored to midnight UTC; naive ISO-8601 strings and naive
  datetimes (an unquoted `created_at: 2026-01-15T09:00:00` loads as a naive
  `TimeStamp`) are anchored to UTC as well, so comparisons against `_utcnow()`
  cannot raise `TypeError`. Timestamps are indexed as strings, so an existing
  KB may hold both `2026-01-15T09:00:00` and `2026-01-15T09:00:00+00:00` for
  unchanged files until a full `pyrite index build` makes them uniform;
  ordering and date filters are unaffected ("+" sorts before digits) (#151).
- **Two worktrees running the Playwright e2e suite at once collided on the
  same four ports (8088/5173 base, 8189/5274 auth) and could end up talking
  to each other's world.** Ports and data directories are now derived per
  worktree from a stable hash of its path (`PLAYWRIGHT_E2E_PORT` /
  `PLAYWRIGHT_E2E_VITE_PORT` still override), `strictPort: true` on Vite
  defeats its silent fallback to the next free port, and a preflight in
  `global-setup.ts`/`auth-setup.ts` fails fast — naming the port and the
  owning process — if something outside this worktree already holds it.
  `scripts/new-worktree.sh` records the chosen ports in `.pyrite/e2e-ports`
  for a human running the suite by hand. Side effect worth knowing: `vite dev`
  (including plain `npm run dev`, not just the e2e suite) now also has
  `strictPort: true` — a taken 5173 is a startup error instead of silently
  moving to 5174, which is the same silent-fallback problem this fix exists
  to close, just visible outside the e2e path too.
- **Search filters were silently ignored in semantic and hybrid modes — and
  hybrid is the default.** `entry_type`, `tags`, `state`, `fips` and `status`
  were compiled only into the keyword leg's `WHERE`; the vector leg ran with
  `kb_name` alone and the two were fused, so a filtered search returned
  plausible-looking entries the filter excluded (`--type mechanism` returning
  themes; a bogus type returning a full result set instead of zero). Every
  filter is now applied on every leg in every mode: `SearchBackend.search_semantic`
  takes the keyword leg's filter set, and all backends implement it — SQLite
  escalates sqlite-vec's KNN budget so a selective filter costs no recall,
  Postgres puts the predicates in the same `WHERE` as the distance ordering.
  The backend conformance suite gained the semantic-filter cases. When a leg
  cannot honour a filter it is dropped rather than returning unfiltered rows,
  and the response carries a `warnings` array naming the filters responsible
  (`GET /api/search` and MCP `kb_search`; on stderr for the CLI) — absent, never
  null, when everything was applied, so a caller tests for the key. Whether a
  backend can filter its vector leg is a declared capability
  (`BackendCapability.FILTERED_SEMANTIC`), not a probe: an earlier draft
  inferred it from a `TypeError`, which turned any genuine bug inside the
  vector leg into a silently dropped one. The archived-entry exclusion counts
  as a filter and now holds on the vector leg too. `limit` is validated at the
  service boundary rather than failing as a `TypeError` or a SQLite error deep
  inside a leg. Two notes for operators: SQLite's KNN escalation is capped at
  sqlite-vec's hard ceiling of `k = 4096`, so on an index larger than that a
  filter selective enough to exclude the 4096 nearest neighbours under-returns
  on the vector leg (best-effort recall — the keyword leg has no such ceiling
  and carries hybrid); and the `kb_names` permission allowlist remains a Python
  post-filter (`SearchService._restrict`) rather than a backend predicate,
  unchanged by this work and correct, since it over-fetches before restricting.
  Fixes #56, #53.
- **The New Entry page's Create button could submit before the target KB was
  known.** `kbStore.activeKB` resolves asynchronously on mount; nothing
  disabled Create while it was still empty, so a fast click sent `kb: ''` and
  silently failed (a toast that dismisses in 3s, no navigation) instead of
  creating the entry. The button is now disabled until the KB has resolved,
  same as it already was while saving. Found while rewriting the e2e suite's
  entry-creation coverage against a real, seeded backend.
- **The login and registration forms no longer show the HTTP status to the
  user.** Both rendered `ApiError.message`, the developer-facing string, so a
  mistyped password read "API Error 401: Invalid username or password". They
  now render the server's own `detail`. Found by the new auth-enabled
  end-to-end project, where a real 401 is reachable.
- **The login path is covered end to end.** `web/e2e/auth.spec.ts` runs under
  its own Playwright project against a backend with auth enabled — its own
  data directory, port and dev server — so the gate redirect, the API's 401
  for an anonymous request, a real sign-in, and the redirect away from
  `/login` once signed in are all asserted. Under the auth-disabled world the
  other specs use, 8 of those 18 assertions are false, which is what the
  second world buys.

- `kb_link` now verifies that both endpoints exist before writing a link, so
  a misspelled or deleted target cannot create a dangling outlink. Missing
  source or target entries return a non-retryable `LINK_FAILED`. A caller that
  genuinely wants a forward reference passes `allow_dangling: true`, and the
  response carries `resolved` so it can tell a link that landed from one still
  waiting for its target. `pyrite link` on the CLI goes through the same
  service call and is now strict, with no flag to opt out;
  `pyrite links bulk-create` writes links through the model directly, so it is
  unaffected. The target is looked up in the index first and confirmed on
  disk, so an entry created but not yet indexed still validates. (#97)
- **Typed entries no longer drop frontmatter they do not declare.** A load ->
  save through any typed class (core or plugin) deleted unknown keys —
  `pyrite update -f status=done` stripped `milestone:` and `created:`. The
  base class now round-trips them; every one of the 48 registered types is
  tested. (#15)
- **`pyrite update` no longer rewrites frontmatter it was not asked to touch.**
  Updating one field (`--tags`, `--title`, `-b`) added `body:` (the whole body
  as a YAML string), `file_path:` (an absolute path), `importance: 5` and
  `rank: 0` to the file, and reordered and restyled every remaining key; six KB
  items were corrupted this way in one loop. The loader was injecting two model
  internals into the frontmatter dict that decides which keys are "unknown and
  must be preserved", so they were preserved into the file. A one-field update
  is now a one-line diff, keeping key order, quoting and `tags: [a, b]` flow
  style. The rule holds for every entry type, not just the two originally
  guarded by hand: 32 of the 48 registered types wrote some field at its
  default whatever the file said (`adr_number: 0` and `status:` onto an ADR,
  `maturity:` onto a zettel, `priority: medium` onto a backlog item), and the
  suppression is now applied once at the file-write boundary, so a plugin type
  gets it without declaring anything. Setting such a field to its default on
  purpose still writes it. (#46)
- **`pyrite index health` exits 1 when it reports unhealthy.** It printed
  `"status": "unhealthy"` and exited 0, so every script, CI step and agent
  gating on the exit code read a failure as success; the verdict was also
  skipped entirely on the `--format json` path everyone scripts against.
  `--no-fail` keeps the old behaviour, and new `-k/--kb` scopes every check to
  one KB so another KB's problems cannot decide this project's verdict. (#18)
- **`pyrite db backup` writes beside the index, not into the current
  directory.** The default path was a bare relative filename, so backups landed
  wherever the command was run; the repo root had accumulated 125 of them
  (58 MB), gitignored so nobody noticed. The default is now
  `<data dir>/backups/`; `--output` is unchanged. (#21)
- **Writes are validated.** `create` and `update` refuse a value the KB schema
  or a plugin validator rejects (`status=bogus`, `priority=9999`) and name the
  allowed values, on every surface; the file is not touched. Previously only
  `index health` noticed, afterwards. (#14)
- **Entry ids from any title.** Accents transliterate (`cafe-resume-naive`
  instead of `caf-r-sum-na-ve`), a title with nothing Latin in it gets a
  stable `entry-<hash>` id instead of failing with "Entry must have an ID",
  and ids are capped at 80 characters instead of an `OSError`. ASCII titles
  are unchanged. `sw new-adr` (CLI and MCP) uses the same function, so `/`
  and `:` no longer reach the filename. New entries end with one newline, so
  the end-of-file hook no longer rewrites every freshly created file. (#16, #17)
- Entry files are written atomically (temp file + `os.replace`), preserving the
  file's mode. A concurrent reader could previously see a truncated or empty
  entry while another process was saving it — two agents on one KB (claim vs
  reset, claim vs claim) hit exactly that path.
- Pre-push hooks: every non-pytest hook is pinned to the commit stage, so a
  push runs only the test suite (the file fixers had been running over the
  whole pushed range and aborted the v0.24.1 push of a CI-verified commit)

## [0.24.1] - 2026-09-17

Five months of work across about 250 commits (roughly 175 substantive, 75
KB/docs), from
2026-04-06 to 2026-09-17. Versions 0.21–0.24 were tagged without CHANGELOG
entries; this section covers everything since v0.24.0 and is the first
release note written since 0.20.0.

**Why 0.24.1 and not 0.25.0.** The roadmap defines 0.25 as "Field Hardening &
Shared-Instance Pilot," whose definition of done is *one peer, logged in,
searching the corpus read-only for two weeks with zero operator
interventions.* That has not happened: the epic stands at 7 of 17 subtasks,
with the entire web-UX workstream still open. This release is the accumulated
hardening work, not that milestone. Calling it 0.25.0 would mark a milestone
shipped whose defining goal was never attempted.

**First GitHub release.** None existed before this tag, so nothing was
pinnable and `publish.yml` had never fired.

**No PyPI wheel.** The `pyrite` name on PyPI is held by a pre-2FA account
that is locked. Install from a source checkout (README Quick Start), or
`pip install "pyrite[all] @ git+https://github.com/markramm/pyrite@v0.24.1"`.
The git install gives you the CLI, the REST API and the MCP server, **but no
web UI**: the built frontend is not packaged yet, and the server does not say
so (`installable-from-github-with-a-working-web-ui-package-the-built-frontend`).
For the UI, use a source checkout (`cd web && npm ci && npm run build`) or Docker.

**Frontend caveat.** The Playwright e2e job is currently non-blocking (see
`playwright-e2e-suite-non-deterministic-failures-likely-shared-state-auth-config-gap`),
so CI green means the backend is green. `web-search-results-never-render` is
open and describes the search page showing permanent skeletons for
anonymous/read sessions. Verify the web UI by hand before relying on it.

### Highlights

- **Error handling became a contract** — typed domain errors, a central REST
  exception handler, and a CLI-wide sweep converting every ad-hoc error site
  to a shared helper. Tracebacks no longer leak from CLI commands.
- **Fail-closed sweep** — auth tokens, plugin compatibility checks, index
  drift detection, and push failures stopped converting failure into false
  success at trust boundaries.
- **Index correctness** — read-back verification on rename, content-hash
  staleness detection, DB-registered KBs enumerated in every health loop,
  and warnings for undeclared types and missing `type:` frontmatter.
- **Plugin capability declarations** (ADR-0002 addendum) and **per-entity-type
  state machines** (ADR-0027).
- **KB-type-scoped entry-type resolution** — fixes a per-machine
  nondeterminism where the same code resolved `person` differently depending
  on site-packages enumeration order.
- **White-label branding** across site-cache, web frontend, KB export, and
  MCP prompts.
- **Three community contributions** — first outside PRs to the project.

### Added

- **Task workflow**
  - `pyrite task reset` releases stale claims back to `open`
  - `cancelled` terminal state for obsolete tasks
  - `--comment` flag records why a status transition happened
  - `--reason` / `status_reason` field for relaxed-mode transitions
  - `GET /api/tasks` and a human worklist board at `/tasks`
  - Per-entity-type `state_machine` config with `migrate-relaxed-mode` CLI (ADR-0027)
- **Search & index**
  - `--status` filter wired through CLI, service, all backends, and MCP
  - OR-relax on zero-hit keyword queries to fix brittle recall
  - Observability trace: mode, fallback reason, and latency logged per query
  - Stderr warning when the index is stale, naming the affected KBs
  - `pyrite qa coverage` curation statistics
  - `pyrite rename` for same-KB entry rename with wikilink rewrite
- **Plugins & backends**
  - `BackendCapability` enum with method-capability dispatch
  - Plugin capability declarations with dispatch-skip (ADR-0002 addendum)
  - `HookRunner` extracted as a peer service; `KBService` delegates to it
- **Branding & publication**
  - `BrandingService` with public `/config/branding` and `/branding/{file}`
  - White-label branding in web frontend, site-cache, KB export footer, MCP prompt
  - `sitemap.xml`, `robots.txt`, and complete SEO meta on entry pages
- **Quotas & AI**
  - Per-user LLM usage tracking (`llm_usage` table, REST endpoints)
  - `QuotaService.check_llm_quota`, wired into AI endpoints with tier resolution
  - Anthropic prompt-caching surface on `LLMService`
  - Configurable, visible embedding body truncation
- **CI**
  - Frontend and Playwright e2e jobs
  - pgvector-enabled postgres service exercising both backends
  - mypy strict-ratchet scaffold for `pyrite/storage/`
- **Web**
  - Entry comments panel and submit-for-review flow
  - `fips` and `state` as promoted entry columns with search filters

### Fixed

- **MCP tools that failed on every call** (found by a new smoke test that
  dispatches every registered tool)
  - `task_subtree`, `task_ancestors`, `task_blocked_by`, `task_critical_path`
    (`AttributeError`; also resolve the task's KB when `kb_name` is omitted)
  - `kb_manage` `discover`; zettelkasten's zettel listing (invalid FTS5 `*`
    query); journalism-investigation cross-KB search on hyphenated queries and
    investigation setup against a missing KB (raw `IntegrityError`)
- **Creating an entry whose id already exists silently replaced the existing
  entry** and reported "Created" — on every surface (CLI, REST, MCP, importers).
  Ids come from titles, so two entries with the same title destroyed the first.
  Create now refuses; use update to replace.
- MCP: refused requests (validation, not found, read-only) were reported as
  `INTERNAL, retryable: true`, inviting agents to retry calls that cannot succeed.
  They now return stable codes (`VALIDATION_FAILED`, `NOT_FOUND`, `READ_ONLY`, …)
  with `retryable: false`.
- `pyrite.__version__` reported `0.12.0`; it now reads the packaged version
- `LICENSE` was missing a clause of the MIT text and named no copyright holder
  (GitHub showed the license as "Other")
- `CONTRIBUTING.md` told contributors to install `.[dev]`, which cannot run the
  test suite; it now says `.[all]` plus the extensions
- **Index & storage**
  - New entries of plugin types (e.g. `backlog_item`) were filed under the
    parent core type's directory (`notes/`) when `kb.yaml` declared the type
    without a `subdirectory`; the owning plugin's preset default now applies
  - `index sync` silently skipping modified files
  - Frontmatter delimiter matching inside quoted values; wikilink extractor
    counting code fences and path-like targets as broken links
  - Read-back index verification on rename, hard error on drift
  - Content-hash staleness detection in `check_health()`
  - DB-registered (`kb add`) KBs now indexed by `sync`/`build` and enumerated
    in staleness/health/stats/edge-type loops (#2)
  - Metadata clobbering on partial update; metadata threaded through REST
  - Deliberate subdirectory preserved on update instead of relocating to the
    type default
  - `EventEntry` serializes `actors`, not `participants`
  - `TaskEntry` preserves unknown top-level frontmatter keys across
    load → save. `task claim` / `task update -s` were silently stripping
    conventions like `parked_awaiting:`, turning parked monitors into
    apparently stalled work. `NoteEntry` and `CollectionEntry` still drop
    them (`core-types-silently-drop-unknown-frontmatter-keys`, open)
- **Fail-closed / error handling**
  - Auth fails closed on undecryptable GitHub tokens and API keys
  - Plugin KB-type compatibility check fails closed
  - Real push failures no longer masked as "No remote configured"
  - Invalid-status drift detector and references-extraction fallback now warn
    instead of degrading silently
  - FTS5 syntax errors classified as `QUERY_SYNTAX`, not `INTERNAL`
  - FTS5 terms quoted in `links suggest`/`discover` (fixed `links orphans` crash)
  - Malformed frontmatter, illegal task transitions, and undeclared types
    surface as clean errors rather than tracebacks
  - Malformed files collected as a sync summary instead of traceback spew
- **Type resolution**
  - Entry-type resolution scoped by KB type; most-derived-class tiebreak.
    Previously the first plugin subclass in discovery order won, so `person`
    resolved to `actor` or `user_profile` depending on the host's
    site-packages enumeration (`plugin-type-resolution-scoping` item 1)
- **Auth & web**
  - OAuth CSRF state moved from an in-memory dict to the DB (survives restart)
  - KB store loads after auth init, preventing 401s on protected instances
  - Entry page scroll broken by nested overflow containers
  - Search crash on entries sharing an ID across KBs
  - Checkbox field widget on the new-entry form
  - Daily-notes navigation no longer performs a write for read-tier users
- **Concurrency & tests**
  - `IndexWorker` thread-leak flake root-caused
  - `GitService` subprocess env isolated from a parent git process
  - N-process concurrency race test for the task-claim CAS

### Changed

- CLI error sites converted to a shared `cli_error` helper across all command
  modules; `task status` renamed to `task get`
- `pyrite mcp --tier` flag implemented (previously documented but absent)
- Static renderer path deprecated in favor of the site cache
- `--include-body` contract locked; stdout stays pure JSON in `-f json` mode
- Backlog status vocabulary normalized and enforced at index time

### Security

**If you run `pyrite-server` with a GitHub token configured, or expose it to
more than one user, upgrade.**

- **GitHub token disclosure.** Repo URLs were matched against `github.com` as a
  substring, so `https://evil.example/github.com/a/b` was treated as a GitHub
  repo and the server's token was sent to that host. Reachable by a write-tier
  caller through `POST /repos/subscribe`. The host is now parsed and compared
  for equality; userinfo and non-https schemes are refused; owner and repo
  names are validated.
- **Git argument injection.** `clone` and `git add` passed caller-supplied
  values without `--`, so a value starting with `-` was read as a git option
  (`--upload-pack=<cmd>` executes). Both now use `--` and refuse option-shaped
  input.
- **Mutating routes reachable at read tier.** `POST /kbs/{kb}/export` (clone and
  push a whole KB to a caller-chosen URL), `POST /collections` and
  `POST /ai/test` had no tier guard; all three now require write tier. A new
  test calls every mutating `/api` route with a read-tier key and requires 403,
  so an unguarded route fails CI.
- **Stored XSS in the web UI.** Rendered markdown went into the page
  unsanitized on the entry page and in daily notes, and an entry title could
  break out of the JSON-LD `<script>` block. Rendered HTML now passes through
  DOMPurify; `<` is escaped in JSON-LD.
- **Path traversal through entry ids.** An entry id becomes a filename, and the
  REST import endpoint took `id` from the uploaded file unchecked, so a write-tier
  caller could write a `.md` file outside the KB directory (`../../x`);
  `pyrite rename` had the same hole locally. The repository now refuses ids that
  are not plain filenames and refuses any path that resolves outside the KB root.
- Web clipper SSRF defense: private, loopback, and link-local IPs blocked

### Community contributions

First outside PRs to the project, all from **Ruslan Terekhov (@AsyncLegs)**:

- **#3** — MCP SSE endpoint: pinned `mcp>=1.0.0,<2.0.0` (a fresh install was
  resolving 2.2.0, two majors past the 1.x `Server` API `build_sdk_server()`
  uses) and fixed a doubled `/mcp/mcp/messages/` path where the SSE transport
  was constructed with an endpoint that already included its mount prefix
- **#4** — KB created via `POST /api/kbs` was invisible to entry creation
  until restart: `add_kb()` wrote to the DB without updating the in-process
  `_db_kb_cache`
- **#5** — `EmbeddingService.prewarm()` was never called despite
  `PYRITE_PREWARM_EMBEDDINGS=true`; `/health`'s `embeddings.ready` stayed
  permanently false

### Known gaps at this release

- The former `[Unreleased]` section is now retitled `[0.21.0 – 0.24.0]`: its
  contents all date to 2026-03-23 → 2026-03-26 and shipped in those tags,
  which were cut without CHANGELOG entries. It is not split per-tag, because
  the four versions were cut within days of each other and the log does not
  cleanly attribute features to individual tags.
- `web/package.json` is stranded at `0.20.0`, four minors behind the Python
  package. Whether the frontend versions independently is an open question
  under ADR-0031 (`pyrite-core-ui` as an addressable package), so it was not
  bumped blindly here.
- Stale PyPI claims remain in `kb/designs/launch-staging.md:32` (ticked
  `[x] pip install pyrite works`), `launch-channels.md`, and
  `bhag-self-configuring-knowledge-infrastructure.md`. They describe a path
  that the locked account makes unreachable.

## [0.21.0 – 0.24.0] - 2026-03-23 → 2026-04-06

Reconciled 2026-09-17. This content was written by `ab0707c` ("Document all
post-0.20.0 work in CHANGELOG", 2026-03-26) and sat under `[Unreleased]`
because 0.21.0 through 0.24.0 were tagged without CHANGELOG entries. Every
item below dates to 2026-03-23 → 2026-03-26 and therefore shipped in those
tags; it was never pending work.

Not split per-tag: the four versions were cut within days of each other and
the commit log does not cleanly attribute these features to individual tags.

**Note on the `/site/` cache:** this section records *building* it. The
0.24.1 cycle *deprecated* the static renderer path in favour of custom Hugo
sites (`12d5660`, `3d1d1e1`, 2026-04-23). Both are accurate; they are
different events five months apart.

### Added

- **Static Site Rendering (`/site/`)**
  - Python-served static HTML cache for SEO-friendly KB pages (replaces earlier Node SSR approach)
  - Sitemap.xml generation from cached pages with per-entry lastmod dates
  - robots.txt with crawler directives
  - JSON-LD structured data, Open Graph meta tags, canonical URLs on every page
  - Custom homepage support via `_homepage` KB entries with designed template rendering
  - Progressive JS enhancements: live search widget, auto-generated TOC, heading anchors, back-to-top
  - Editorial dark theme with Source Serif 4 body + DM Sans headings
  - `/site/search` page with live API-backed hybrid search and URL state sync
  - Cache invalidation per-entry and per-KB, auto-render on index sync

- **Web UI Feature Parity (Phase 4-5)**
  - KB orientation page with type breakdown, recent changes, and tag cloud
  - Advanced search filters: date range, tag filter, saved searches with localStorage
  - Daily notes calendar widget
  - User management: list users, role editing, per-KB permission grants/revokes
  - Index management: sync, rebuild, health check, embedding status in settings
  - Entry creation with full metadata fields (type, tags, date, importance, status)
  - Graph centrality sizing (betweenness centrality from API)
  - Review & Publish workflow: pending changes view with entry-level diffs and commit dialog
  - KB landing page at `/` with directory of knowledge bases
  - Dashboard moved to `/overview`

- **Search Improvements**
  - `group_by_kb` and `limit_per_kb` query params for cross-KB result diversity
  - Prevents large-KB dominance by returning top N results per KB with round-robin interleaving

- **Multi-Site Deployment**
  - Shared Docker network (`pyrite-shared`) for multiple Pyrite instances on one VPS
  - Caddy routing for multiple domains (demo.pyrite.wiki + capturecascade.org)
  - Independent container lifecycle per site

- **Export System**
  - NotebookLM renderer with source bundling and manifest generation
  - Quartz static site renderer for KB publishing
  - CLI `export` command group with collection and site subcommands

### Fixed

- **Security**
  - Fix 6 XSS vulnerabilities in site cache (title escaping, search widget, markdown links, ChatSidebar, search highlight)
  - Fix YAML frontmatter injection in export service (string interpolation → proper quoting)
  - Fix path traversal via entry IDs used as filenames (new `sanitize_filename()` utility)
  - Block javascript:/data:/vbscript: URLs in markdown link rendering
  - Add single-quote escaping to HTML `_esc()` function
  - Set `no-cache` on SPA index.html to prevent stale chunk hash errors after deploy

- **Bugs**
  - Fix graph KB filter SQL precedence: `WHERE (A OR B) AND C` not `WHERE A OR (B AND C)`
  - Fix Sidebar.svelte `$derived` value called as function (`{userInitials()}` → `{userInitials}`)
  - Fix QuickSwitcher full page reload (window.location.href → goto())
  - Fix anonymous access when auth not configured (anonymous_tier None handling)
  - Fix editor blank content when switching to edit mode
  - Fix layout clipping issues (flex-col, min-h-0, overflow)
  - Fix graph page zero-height container

- **Performance**
  - Site cache render_all() runs in background thread (asyncio.to_thread) instead of blocking event loop
  - Reduce N+1 queries in site cache: eliminate redundant list_entries and get_entry calls

### Changed

- Decouple `/site` and `/viewer` routes from SPA dist (work without SvelteKit build)
- Update README: MCP tools 14/6/4 → 23/11/8, extension points 15 → 19, tests 1468 → ~2500, ADRs 16 → 22
- Replace `task` with `journalism-investigation` in extensions table

## [0.20.0] - 2026-03-23

First public beta release. This release consolidates 8 milestones of development (0.10–0.18) into a single distributable package with comprehensive documentation, deployment options, and a hardened web UI.

### Highlights

- **GitHub OAuth & per-KB permissions** — multi-user access control with read/write/admin tiers
- **Docker & one-click deploy** — Dockerfile, Docker Compose, Railway, Render, and Fly.io deploy buttons
- **Web UI hardening** — 14 UX fixes, accessibility audit, Playwright E2E tests, mobile responsive
- **Agent DX overhaul** — 8 MCP tool improvements, structured error responses, batch operations
- **Architecture refactors** — KBService decomposed into 4 focused services, schema module split into 6 submodules
- **Two domain plugins** — software-kb and journalism-investigation prove the platform is general-purpose
- **Edge entities** — typed relationships as first-class entities with endpoint schemas
- **Export system** — NotebookLM and Quartz static site renderers

### Added

- **Authentication & Access Control**
  - GitHub OAuth sign-in (`oauth-providers` Phase 1)
  - Per-KB read/write/admin permissions with ephemeral KB sandboxes
  - MCP per-client per-tier rate limiting

- **Deployment**
  - Multi-stage Dockerfile and Docker Compose configuration
  - One-click deploy buttons for Railway, Render, and Fly.io
  - Self-hosted deployment scripts with Caddy reverse proxy
  - Demo site deployment tooling

- **Web UI**
  - Logout button, version history fix, type color consolidation
  - Browser tab page titles, loading state standardization
  - Accessibility fixes (aria-labels, keyboard navigation, screen reader support)
  - Mobile responsive viewport fixes
  - Collection view persistence, first-run onboarding experience
  - Starred entries restoration, dead code cleanup
  - Alpha banner with feedback button and error reporting links
  - Comprehensive Playwright E2E test suite (search, collections, QA, settings, daily, entry CRUD, auth)

- **Agent Developer Experience (MCP + CLI)**
  - `kb_batch_read` — multi-entry retrieval in one call
  - `kb_list_entries` — lightweight KB index browsing
  - `kb_recent` — orientation queries for what changed recently
  - Search `fields` parameter for token-efficient results across CLI, MCP, and REST
  - Smart field routing: top-level vs metadata field mapping clarified
  - Structured JSON error responses with `suggestion` field across all surfaces
  - MCP body chunking with auto-truncation and `kb_read_body` for large entries

- **Architecture**
  - `SearchBackend` protocol — 13-method structural protocol for pluggable storage
  - `SQLiteBackend` — wraps PyriteDB + FTS5 + sqlite-vec (default)
  - `PostgresBackend` — tsvector FTS + pgvector embeddings for server deployments
  - KBService decomposed into `GraphService`, `EphemeralKBService`, `QuotaService`, `ExportService`
  - Schema module split into 6 focused submodules (`enums`, `validators`, `provenance`, `field_schema`, `kb_schema`, `core_types`)
  - `DocumentManager` for write-path coordination
  - Entry protocol mixins for composable field patterns (ADR-0017)
  - Edge entities — typed relationships as first-class entries with endpoint schemas (ADR-0022)
  - Dynamic subdirectory paths with template variables (`{status}`, `{type}`)

- **Export System**
  - `pyrite export collection` — export entries for NotebookLM with bundling and source redaction
  - `pyrite export site` — export KB as Quartz static site for GitHub Pages
  - Quartz renderer with wikilink normalization, frontmatter mapping, project scaffolding

- **KB Quality & Lifecycle**
  - `pyrite schema validate` — frontmatter validation with ID collision detection
  - `pyrite ci` — CI/CD schema and link validation command
  - `pyrite qa fix` — auto-fix safe structural issues
  - `pyrite qa gaps` — structural coverage analysis
  - `pyrite links check` — cross-KB broken link validation
  - `pyrite links suggest` — FTS5-based link suggestions
  - `pyrite links bulk-create` — batch link creation
  - `pyrite db backup` / `pyrite db restore` — database backup and restore
  - `pyrite kb compact` — detect archival candidates with type-aware staleness
  - Entry `lifecycle` field with archive-aware search filtering
  - Intent layer: guidelines, goals, rubrics, deterministic and LLM-assisted evaluation
  - Named rubric checkers with explicit binding and CLI discoverability
  - Source URL liveness checking for QA

- **Agent Workflow (Kanban for Agent Teams)**
  - Milestone entry type with board configuration (`board.yaml`)
  - Review workflow with DoR/DoD quality gates
  - `sw_pull_next`, `sw_claim`, `sw_submit`, `sw_review`, `sw_log` MCP tools
  - `sw_context_for_item` for pulling work context
  - Work session logging with `WorkLogEntry`

- **Plugins**
  - `software-kb` plugin: ADRs, components, backlog items, standards, runbooks, kanban workflow
  - `journalism-investigation` plugin: persons, organizations, events, claims, evidence, sources with reliability tiers, ownership chains, money flow tracking, FtM interop, cross-KB entity correlation
  - `cascade` plugin: timeline events, actors, capture lanes, static JSON export for viewer consumption
  - Plugin preset registration for `pyrite init --template`
  - Init templates: `research`, `software`, `zettelkasten`, `intellectual-biography`, `movement`, `empty`

- **Documentation**
  - Getting Started tutorial
  - Plugin writing tutorial
  - OpenAI / Codex MCP integration guide
  - Gemini CLI / Antigravity MCP integration guide
  - Awesome plugins directory page

- **Infrastructure**
  - Async/queue-based index rebuild with background thread worker
  - Embedding service pre-warming to reduce cold-start latency
  - Import cycle detection guard
  - Plugin discovery strict mode (surfaces load failures during development)
  - Plugin hook atomicity (transactional wrapping for before_save hooks)
  - Bulk import CLI with `--body-file` and `--stdin` support

### Changed
- Default CLI output format changed to JSON for agent-friendly consumption
- Priority field changed from Integer to String across storage and protocols
- API module-level singletons replaced with `app.state` for test isolation
- Plugin registry deduplication on reload
- Factory pattern refactored to open/closed principle
- Incremental link sync (diff-based instead of delete-all/insert-all)
- LanceDB backend evaluated and rejected (49-66x slower indexing — see ADR-0016)

### Fixed
- Entry ID collisions across types (explicit `id` fields added)
- MCP `kb_create` placing entries at KB root instead of type directory
- MCP `kb_update` returning PosixPath serialization errors
- `sw adrs` reading date from metadata instead of DB column
- `sw_*` MCP tools reading status from metadata JSON instead of DB column
- Template filename filter dropping legitimate KB entries
- Duplicate tags and duplicate entry IDs during index sync
- Test suite clobbering `~/.pyrite/config.yaml`
- Collection type safety and endpoint hardening
- `str(None)` safety across enum validation

## [0.12.0] - 2026-03-01

### Added
- **PyPI publishing** — `pip install pyrite` and `pip install pyrite-mcp` now work
- **GitHub Actions publish workflow** — automated PyPI release on GitHub Release creation
- **MANIFEST.in** — controls sdist contents, excludes tests/extensions/web/kb
- **Schema Migration System** (`storage/migrations.py`)
  - Version tracking via `schema_version` table
  - Forward and rollback migration support
  - Auto-migration on database initialization
- **Service Layer** (`services/`)
  - `KBService` for KB operations (CRUD, indexing)
  - `SearchService` for search with FTS5 query sanitization
- **Pre-commit Hooks** (`.pre-commit-config.yaml`)
  - Ruff linting and formatting
  - Basic file checks (trailing whitespace, YAML validation)
  - Pytest quick check on commit
- **GitHub Actions CI** (`.github/workflows/ci.yml`)
  - Python 3.11/3.12/3.13 matrix testing
  - Ruff lint + format, mypy type checking
  - Separate job for full test suite with optional deps
- **Open Source Governance**
  - `CODE_OF_CONDUCT.md` (Contributor Covenant v2.1)
  - `SECURITY.md` (vulnerability reporting policy)
  - GitHub issue templates and PR template
- **SvelteKit Web UI** (`web/`)
  - Entry browser, search, graph visualization
  - Entry editor with live markdown preview
- **Documentation**
  - `CONTRIBUTING.md` with development setup and PR workflow
  - `CHANGELOG.md`, `UPSTREAM_CHANGES.md`

### Changed
- Version bumped from 0.3.0 to 0.12.0
- Python 3.13 classifier added
- Package find excludes `pyrite-mcp/` directory
- Fixed FTS5 query sanitization for hyphenated terms
- Fixed deprecation warnings (`datetime.utcnow()` → `datetime.now(timezone.utc)`)
- Fixed sqlite3 date/datetime adapter warnings for Python 3.12+

### Removed
- Legacy `mcp_server.py` and `setup_mcp.py` root scripts
- Legacy test files importing old `zettelkasten_assistant` package
- Stale `zettelkasten_assistant` references from docs and pyproject.toml

## [0.2.0] - 2025-02-21

### Added
- **Web UI** (`ui/`)
  - Streamlit-based interface with search, timeline, actors pages
  - Entry detail view with links and sources
  - Cached data layer for performance

- **REST API** (`server/api.py`)
  - FastAPI server with OpenAPI documentation
  - Full CRUD endpoints for entries
  - Search, timeline, tags, actors endpoints
  - CORS support for web frontends

- **Agent-Optimized CLIs**
  - `crk-read`: Read-only CLI for AI agents
  - `crk`: Full-access CLI for researchers
  - JSON output format with structured errors
  - Semantic exit codes

- **Claude Code Integration**
  - `.claude/skills/kb/skill.md` for Claude Code discoverability
  - MCP server for Model Context Protocol

### Changed
- Entry points consolidated: `crk`, `crk-read`, `crk-server`, `crk-ui`

## [0.1.0] - 2025-01-15

### Added
- **Multi-KB Architecture**
  - Support for multiple knowledge bases with different types
  - Events KB for timeline entries
  - Research KB for actors, organizations, themes

- **SQLite FTS5 Storage**
  - Full-text search with BM25 ranking
  - Tag and actor indexing
  - Link/relationship storage

- **Entry Models**
  - `EventEntry` for timeline events
  - `ResearchEntry` for research documents
  - YAML frontmatter parsing

- **GitHub OAuth**
  - Private repository access for collaborative research

- **Typer CLI**
  - Rich command-line interface (`pyrite`)

## [0.0.1] - 2024-12-01

### Added
- Initial fork from joshylchen/zettelkasten
- Basic project structure
