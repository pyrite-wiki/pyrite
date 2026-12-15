---
id: map-surfaces-and-output-contracts
title: "What do the CLI, MCP, REST and web return, and how large? Topic map: surfaces and output contracts"
type: note
tags:
- map
- design
- cli
- mcp
- rest
- web
- output
- contracts
- errors
- surfaces
---

# What do the CLI, MCP, REST and web return, and how large?

Answers "what does this command, tool or endpoint return, and how large?",
"what does a refusal look like?", "which surfaces are supported?". Layer 2
under [[design]] (P8, P9).

## The design today

1. One backend serves the CLI, the MCP server, REST and the web UI; AI and
   other features are services, not per-surface code. **decided** [[adr-0007]].
2. MCP tools come in read, write and admin tiers; plugins register tools per
   tier; MCP also offers prompts and resources. **decided** [[adr-0006]],
   [[adr-0007]]. For the local process a tier is a tool filter, not
   authorization. **decided** ADR-0043.
3. Every agent-reachable read has a bound and a continuation. MCP caps bodies
   (8,000 default, 20,000 ceiling, 40,000 per response; environment-tunable);
   the CLI is complete by default with `--body-limit` or `PYRITE_BODY_LIMIT`;
   REST is opt-in. Truncation always carries `body_truncated`, `body_length`,
   `body_offset`, `body_chunk_size`. **decided** [[adr-0034]].
4. A truncated body is never valid input to a write. **decided** [[adr-0034]].
5. Output format follows `Accept` or `--format` (json, markdown, yaml, csv,
   toon); formats are an output layer, never the file's format. **decided**
   [[adr-0010]].
6. Refusals share one contract: a code on the exception class, a public
   message, one mapping per transport. REST answers `{"detail": {"code",
   "message", ...}}`; MCP and CLI answer a canonical shape; for one release MCP
   also sends `legacy_error_code`. **decided, partly built** [[adr-0037]].
7. A live-update socket closes with its credential. **decided** [[adr-0036]].
8. Anonymous surfaces show only what the policy lets the anonymous
   principal read. **decided** ADR-0043 decision 8. (The `/site/` static
   HTML cache of [[adr-0023]] was removed in #953; publishing is an export.)
9. The API is the only security boundary; frontends are scoped clients that
   enforce nothing. **withdrawn** [[adr-0031]] (status `superseded` by ADR-0043).
10. A small surface is supported (files, index, search, CLI, a core of MCP
    tools); the rest is marked experimental; a doc that teaches a command runs
    as its test. **proposed** `kb/designs/alpha-supported-surface.md`; [[design]]
    P9. The CLI contract is alpha (#303).
11. A bounded argument is declared once. See "Bounded arguments" below.
    **decided, partly built** (#2046; the maintainer's decisions of
    2026-12-02).

## Bounded arguments

A bounded argument limits what it accepts: a numeric range, a closed choice
set, a value format, a string length or a list's item count. The same
argument usually reaches one operation through the CLI, MCP and REST, and
each surface used to declare the bound itself, so a limit added on one was
missing on the others (#2046, #1541).

- **One declaration.** The bound is an `Arg` in `pyrite/arguments.py`
  (`SEARCH_LIMIT`, for example). A plugin builds its own `Arg`s from the same
  class; the module is plugin-facing and alpha (ADR-0040).
- **Each surface derives its own.** MCP splats `ARG.json_schema("mcp")` into
  the property; REST splats `query_bounds(ARG)` into `Query`/`Field`, or
  annotates with `choice_type(ARG)` (`pyrite/server/arguments.py`); the CLI
  splats `typer_bounds(ARG)` into `typer.Option` (`pyrite/cli/arguments.py`).
- **Each surface keeps its own refusal.** Click's usage error (exit 2,
  ADR-0046), the MCP SDK's schema check, FastAPI's 422. The spec decides the
  value, never the shape (`docs/json-contracts.md`; #1508 and #1987 are the
  shape work).
- **Which surface may differ, and why.** One value everywhere is the default.
  A surface may differ when that serves its own primary user (P10): the CLI is
  complete by default and bounds a row count only at `ROW_COUNT_MAX`, SQLite's
  integer maximum; MCP reads are bounded for agents' context ([[adr-0034]]);
  REST pages for coding agents. A difference is written in the same entry
  (`per_surface={"cli": {"max": ...}}`), and the entry must say `why`. A bound
  that one surface has and another lacks is allowed, not required to be
  listed in a parity map: the guard enforces where a bound comes from, not
  that every surface has one.
- **Not covered.** A choice set that comes from a KB's own `kb.yaml`
  (`search --status`) is dynamic per KB and is validated by the service
  against the KB's schema. Python API callers of a service bypass all three
  surfaces; service-level checks stay where they are.

## Invariants a test could check

- Every REST operation and MCP tool is dispatched through the policy once;
  tool descriptions state the effective body bounds ([[adr-0037]],
  [[adr-0034]] decision 4).
- A parameter that reduces output (`fields`, `limit`) never disables another
  bound; `kb_batch_read` stays inside its per-response budget ([[adr-0034]]).
- A `body_truncated` input to `update` or `create` is refused on every surface
  ([[adr-0034]] decision 2).
- The same exception maps to the same code on REST, MCP and CLI, and a
  transport uses `public_text` for its public text and cause logging; see the
  [API error-handling standard](../standards/api-design.md#error-handling)
  ([[adr-0037]] section 3).
- Concealment answers are byte-identical to not-found on every surface
  ([[adr-0037]] section 4).
- No surface writes a bound keyword of its own (typer `min`/`max`, pydantic
  `ge`/`le`/`pattern`/`Literal`, JSON Schema `minimum`/`maximum`/`enum`/...):
  it splats the adapter of an `Arg`. The sites that predate #2046 are a
  shrink-only allowlist (`tests/test_argument_bounds_have_one_source.py`).

## ADRs in reading order

[[adr-0007]], [[adr-0034]], [[adr-0037]] (sections 3 and 4), [[adr-0006]],
[[adr-0010]], [[adr-0036]], [[adr-0023]]; the alpha supported-surface entry
(proposed). Withdrawn (status `superseded`): [[adr-0031]]. History only: [[adr-0018]].

## Adding a surface

### CLI command

1. Put the command in its `pyrite/cli/*_commands.py` module. Existing Typer
   groups already have a parent. Mount a new core group with `app.add_typer()`
   in `pyrite/cli/__init__.py`. For a new root command, follow
   `register_search_command(app)` or `register_entry_commands(app)`. A plugin
   supplies groups through `get_cli_commands()` in `pyrite/plugins/protocol.py`.
2. Invoke the command by its public name in a CLI test. An unmounted command
   never enters the registry, so the inventory cannot discover it. Once
   registered, it must have exactly one effect classification in
   `tests/test_requested_effect_exit_code.py`. That test also rejects stale
   classifications.
3. Exercise a refusal through the CLI as well as a successful invocation.
   Follow the exit codes and JSON error envelope in `docs/json-contracts.md`.
   `PyriteCLIGroup` in `pyrite/utils/errors.py` renders the shared errors.
   `tests/test_cli_errors.py` covers the renderer. The command's own test
   covers its inputs and output.

### MCP tool

1. Add the core schema to `READ_TOOLS`, `WRITE_TOOLS` or `ADMIN_TOOLS` in
   `pyrite/server/tool_schemas.py`. Implement `PyriteMCPServer._<tool_name>`
   in `pyrite/server/mcp_server.py`. Registration looks up that exact method.
   `tests/test_mcp_tiers.py` constructs the live servers at each tier.
2. Pick the tier the operation requires. The dispatcher gets it from
   registration. `pyrite/services/access_policy.py` defines the corresponding
   KB actions. If an admin operation writes no KB file and should work on a
   read-only KB, check the narrowly defined `_READ_ONLY_KB_SAFE` cases and
   `tests/test_mcp_write_check_refuses_read_only_kbs.py`. Check whether the
   schema or handler places the tool in the KB access cases derived by
   `tests/characterization/surfaces.py`. Account for a tool outside those
   cases with a reason. `test_surface_completeness.py` checks that coverage
   and pins the live tool count.
3. Update the core tool names and count in the `README.md` tier table.
   `tests/test_readme_mcp_tool_table.py` compares it with the schemas and
   verifies that `docs/getting-started.md` points to the generated counts.
   `tests/test_mcp_help_tool_counts.py` compares the actual `pyrite mcp --help`
   with the registry, including plugin tools.

### REST endpoint

1. Define the operation on the appropriate `APIRouter` under
   `pyrite/server/endpoints/`. For a new router, import it into
   `pyrite/server/endpoints/__init__.py` and put it in `all_routers`.
   `pyrite/server/api.py` mounts those routers under `/api`. Put fixed paths
   before competing dynamic paths, as for `/kbs/ephemeral` and
   `/kbs/{kb_name}`. Exercise the actual URL so a missing mount or the wrong
   route order fails the endpoint's own test.
2. Add the operation's access requirement and test it through the mounted
   app. `tests/test_api_authorization_coverage.py` checks mutating routes
   with a read-tier caller. `tests/characterization/test_surface_completeness.py`
   checks the live route count and the characterized or explicitly excluded
   operations in `tests/characterization/surfaces.py`.

## Where the code starts

Components [[rest-api]], [[mcp-server]], [[mcp-tool-schemas]], [[cli-system]],
[[web-frontend]], [[websocket-server]],
[[static-file-server]], [[format-system]], [[llm-service]]. Paths:
`pyrite/server/mcp_server.py`, `pyrite/server/tool_schemas.py`,
`pyrite/server/errors.py`, `pyrite/services/body_bounds.py`, `pyrite/cli/`,
`docs/json-contracts.md`, `docs/agent-write-path.md`.

## Tests that pin it

`tests/test_body_bounds.py`, `tests/test_read_shaping_parity.py`,
`tests/test_truncated_body_refused_on_write.py`,
`tests/test_truncated_body_refused_on_cli_write.py`, `tests/test_mcp_tiers.py`,
`tests/test_api_tiers.py`,
`tests/characterization/test_error_bodies.py` (goldens in
`tests/characterization/goldens/error_bodies.json`),
`tests/test_mcp_refusal_error_codes.py`, `tests/test_cli_errors.py`,
`tests/test_readme_mcp_tool_table.py`, `tests/test_mcp_help_tool_counts.py`
(the last two pin README counts; no ADR states them),
`tests/test_argument_bounds_have_one_source.py` and `tests/test_arguments_spec.py`
(bounded arguments), `tests/test_cli_numeric_options_declare_a_range.py`
(every numeric CLI option refuses outside a range, #1541).

## Known gaps

- Most bounded arguments still declare their bounds per surface: the
  guard's `ALLOWLIST` holds them (182 rows when #2046 slice 0 landed), and
  #2046 slices a-g migrate them. The guard does not see a choice set declared
  by a Python `Enum` annotation on a typer parameter or by a `callback=`
  validator.

- REST emits several error body shapes until the endpoint conversions of
  [[adr-0037]] themes 3b and 3c land. Theme 2 was to correct
  `docs/json-contracts.md` and the `api-design` standard; not verified.
- [[adr-0006]]'s tier contents are stale (72 / 103 / 112 tools); [[adr-0007]]
  lists eight AI endpoints and four exist (`/generate`, `/assist` and
  `/expand-query` were not built). The CLI starts the server at the write tier
  while the class defaults to read.
- Plugins cannot contribute to the frontend ([[adr-0031]], withdrawn, status `superseded`); a public
  reader surface is open there.
- The alpha entry marks REST, the web UI, `/ws` and AI endpoints
  experimental; the web UI needs a build step and has open defects.
- Not decided: where `--force` applies in commands that already prompt
  (ADR-0041 question 1); whether the web UI should request bounded bodies for
  read-only views ([[adr-0034]]).
