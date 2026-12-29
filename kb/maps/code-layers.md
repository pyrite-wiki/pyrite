---
id: map-code-layers
title: "Which layer is this package in? Topic map: pyrite/ packages, layers and the two enforced import rules"
type: note
tags:
- map
- design
- architecture
- layers
- imports
importance: 5
---

# Which layer is this package in?

Answers "which layer is a `pyrite/` package in, and what rule applies to it?".
Layer 2 under [[design]] (P8). For where a surface may open the database see
[[map-surfaces-and-output-contracts]]; for plugin seams see
[[map-plugins-protocols-and-extensions]].

## The design today

Two import rules are enforced today and no others. Every other relation in the
table is a description of the code, not a rule. **decided** by the two tests
below; anything else is a gap, not a rule (design P8).

1. **Surfaces reach storage only through services.** A surface is `cli`,
   `server`, `admin_cli`, `read_cli`. A surface may not import `pyrite.storage`
   or `sqlite3`, or take a database handle, except where a counted entry lists
   it. Enforced by `tests/test_layer_boundaries.py`: `COMPOSITION_ROOTS`
   (where a surface opens the database and wires services; its size is pinned
   in `COMPOSITION_ROOTS_SIZE`) and `ALLOWLIST` (reaches not yet moved, each
   with its ticket; pinned in `ALLOWLIST_SIZE`, which only goes down). Each
   entry pins an exact count. Modules under `pyrite/services` and
   `pyrite/storage` are not scanned by it.
2. **Storage never imports services.** Enforced by
   `tests/test_storage_never_imports_services.py` (its `ALLOWLIST` is empty and
   pinned at 0).

The "Layer" column groups packages by what they do. It is a reading aid. The
"Rule that applies" column says which enforced rule, if any, binds the row.
Counts below come from an AST walk of every `import` / `from` in the package
(relative imports resolved, lazy imports inside functions included), counted at
the commit that wrote this page.

| Package or module | Layer | Purpose | Rule that applies |
|---|---|---|---|
| `pyrite/cli` | surface | Typer CLI (`pyrite`) | Rule 1 |
| `pyrite/server` | surface | FastAPI REST app, MCP server, web serving | Rule 1 |
| `pyrite/admin_cli.py` | surface | `pyrite-admin` entry point | Rule 1 |
| `pyrite/read_cli.py` | surface | `pyrite-read` read-only entry point | Rule 1 |
| `pyrite/services` | business logic | Search, KB operations, QA, schema, auth and the rest of the behaviour surfaces ask for | none (it is the only layer surfaces may use to reach storage) |
| `pyrite/storage` | persistence | Markdown repository, SQLite/Postgres database, index, backends, Alembic chain (modules listed below) | Rule 2 |
| `pyrite/models` | domain | Entry model, core types, factory | none |
| `pyrite/schema` | domain | `kb.yaml` schema, field schemas, enum checks | none |
| `pyrite/protocols` | domain | Protocol slots, projections, the clause parser and the SQL compiler (ADR-0056); reads no database itself | none |
| `pyrite/engine` | engine line | The operations an engine offers as data, a session per caller, and the engines behind it (experimental spike, ADR-0058 to 0060) | only `native.py` reaches storage and services (`tests/engine/test_the_line.py`) |
| `pyrite/plugins` | extension seam | Plugin protocol, registry, context (dependency injection) | none |
| `pyrite/formats` | output | Content negotiation: JSON, Markdown, CSV, YAML | none |
| `pyrite/renderers` | output | Entry renderers | none |
| `pyrite/utils` | foundation | Shared helpers (modules listed below) | none |
| `pyrite/config.py` | foundation | Config load, registry of KBs, settings | none |
| `pyrite/plugin_api.py` | extension seam | The names an extension may import, re-exported and nothing else (ADR-0060 decision 10) | none |
| `pyrite/exceptions.py` | foundation | The exception hierarchy and error codes | none |
| `pyrite/logging.py` | foundation | Logging setup | none |
| `pyrite/migrations.py` | foundation | Frontmatter migration registry (not the SQLite one, see below) | none |
| `pyrite/github_auth.py` | foundation | GitHub token and auth helpers | none |
| `pyrite/arguments.py` | foundation | The argument spec: one declaration per bounded CLI, MCP and REST argument, which each surface derives from (#2046; alpha plugin-facing, ADR-0040). Imports only the standard library | none (its adapters live in `cli/arguments.py` and `server/arguments.py`) |
| `pyrite/__init__.py` | foundation | Package version | none |

**Name clash.** `pyrite/migrations.py` is the frontmatter migration registry.
`pyrite/storage/migrations.py` is the SQLite schema `MigrationManager`.

### Inside `pyrite/storage`

`__init__`, `alembic/` (Postgres revisions) and `alembic.ini`,
`alembic_chain.py`, `backends/` (search backends), `connection.py`, `crud.py`,
`database.py` (`PyriteDB`), `document_manager.py`, `effective_status.py`,
`entry_paths.py`, `entry_writer.py`, `errors.py`, `file_operations.py`,
`index.py` (`IndexManager`), `kb_ops.py`, `markdown_links.py`,
`migrations.py` (SQLite `MigrationManager`), `models.py`, `queries.py`,
`repository.py` (`KBRepository`), `review_ops.py`, `schema_repair.py`,
`user_ops.py`, `virtual_tables.py`.

### Inside `pyrite/utils`

Not only "shared helpers": `errors.py` holds `PyriteCLIGroup`, the CLI error
contract, and the hardening helpers live here too. Modules: `__init__`,
`atomic_write`, `containment`, `egress`, `errors`, `field_path`, `file_lock`,
`frontmatter`, `git_hardening`, `hashing`, `install_hints`, `json_utils`,
`kb_files`, `markdown_blocks`, `metadata`, `no_follow`, `parse`,
`private_files`, `public_destination`, `sanitize`, `yaml`.

## Invariants a test could check

- Every package and top-level module under `pyrite/` has one row above
  (`tests/test_code_layers_map.py`; `__pycache__` ignored).
- No surface reaches storage except through a counted entry, and no storage
  module imports services (the two tests above).
- Not pinned, deliberately: the imports-today relations in "Known gaps". They
  are described, not enforced; pinning each would make every new cross-package
  import edit this page.

## ADRs in reading order

[[adr-0031]] (the API is the product surface; why surfaces go through
services) and [[adr-0037]] (the shared entry-point inventory the layer test
uses). The target layering for the inner packages is not decided in an ADR.

## Where the code starts

`tests/test_layer_boundaries.py` (`_absolute` and `_within` resolve relative
imports), `tests/test_storage_never_imports_services.py`,
`tests/_surface_inventory.py` (`REPO_ROOT`). CONTRIBUTING "Architecture"
states the direction: `cli`/`server` to `services` to `storage`.

## Tests that pin it

`tests/test_layer_boundaries.py`, `tests/test_storage_never_imports_services.py`,
`tests/test_cli_surfaces_through_services.py` (the migrated CLI surfaces),
`tests/test_code_layers_map.py` (this page lists every package and module).

## Known gaps

Inner packages import upward today. Nothing forbids it; none of this is a rule
decided by the maintainer. All are lazy imports inside functions unless noted.
Counts are `from -> to` import statements.

| From | To | Count | Examples |
|---|---|---|---|
| `utils` | `cli` | 15 | `utils/errors.py` (`cli.output`, `cli.outcome`): the CLI error contract |
| `utils` | `services` | 5 | `services.acting.is_local_process`: `utils/egress.py`, `utils/git_hardening.py`, `utils/kb_files.py` |
| `utils` | `formats` | 1 | |
| `exceptions` | `services` | 3 | `exceptions.py` (`services.acting`) |
| `config` | `services` | 1 | `services.acting` |
| `config` | `server` | 2 | `config.py` (`server.request_guard`) |
| `plugins` | `services` | 7 | |
| `plugins` | `server` | 1 | `plugins/registry.py` (`CORE_TOOL_NAMES`) |
| `plugins` | `storage` | 1 | `plugins/context.py` |
| `formats` | `services` | 2 | `formats/tabular.py` (`read_shaping`) |
| `renderers` | `services` | 1 | |
| `storage` | `plugins` | 4 | |
| `migrations` | `plugins` | 1 | |
| `schema` | `plugins` | 10 | mutual: `plugins` imports `schema` 2 times |
| `models` | `plugins` | 2 | mutual: `plugins` imports `models` 3 times |

- `services/acting.py` is reached from `utils`, `exceptions` and `config`: it
  behaves as a foundation module that lives in `services/`. Moving it is a
  separate ticket.
- Surfaces also import each other (`read_cli` -> `cli` 5, `admin_cli` -> `cli`
  13, `cli` -> `server` 3). Rule 1 does not cover that.
- Rule 1 scans only modules outside `services` and `storage`, so a service
  that opens a handle is not checked by it.
- Target layering (for example "utils may not import cli") is the
  maintainer's call, and would be an ADR, not an edit to this page.
