# JSON Contracts

Canonical shapes returned by the pyrite CLI (`--format json`), MCP tools,
and REST API. Written down here so agents and extension authors can rely
on a stable contract instead of re-deriving it from source or an
operator's memory — see `docs-operational-contracts-travel-with-tool`.

## Error shape

ADR-0037 theme 2 (maintainer decision, 2026-09-25): **codes live on the
exception class** (`pyrite/exceptions.py`; every `PyriteError` subclass
carries an `error_code`, and a safe `public_message` where its own text can
carry server-side detail). Each transport has its own wire shape, but each
now derives its code from the class the same way — no per-transport lookup
table keyed by exception type.

**MCP and the CLI** (MCP tool `_error`/`_refusal`, and CLI commands with a
`--format` flag via `cli_error`/`cli_error_from`) return the flat structure
below. A CLI command with no `--format` flag prints a refusal as Rich text
(`ERROR [CODE]: message`), never this JSON; the table under "`--format`
defaults" says which. With `--format rich` the same refusal is the one
`ERROR [CODE]: message` line. Each CLI module takes the one shared `--format`
(JSON by default; #303, decided 2026-10-02) as it moves to the outcome
contract; until then this page describes the shape you get when you do get
JSON, not a promise that every command gives you the option.

```json
{
  "error": "human-readable message",
  "error_code": "MACHINE_CODE",
  "suggestion": "optional fix hint",
  "retryable": false,
  "outcome": "error"
}
```

- `outcome` — on the CLI, from a command on the outcome contract (see "Exit codes (CLI)"): always `"error"` on a refusal, as
  `"done"`, `"partial"` or `"nothing"` is on a result. Additive: absent from
  MCP and from a CLI command that has not migrated, so do not require it.

- `error` — always present, human-readable.
- `error_code` — always present, machine-readable (`QUERY_SYNTAX`,
  `KB_NOT_FOUND`, `INVALID_TIER`, etc.). Match on this, not on `error`
  text.
- `suggestion` — omitted entirely when there's no applicable fix hint.
  Don't assume the key exists.
- `retryable` — always present. `true` means the same request could
  succeed on retry (e.g. a transient lock); `false` means the request
  itself needs to change first (e.g. a malformed query).

For MCP `tools/call`, a top-level `error_code` in the JSON text sets the
result's `isError` flag to `true`. Successful reads keep `isError` false even
when they list `ignored_arguments`. An input schema violation returns
`VALIDATION_FAILED`. Its `errors` array names the offending or missing
`field` (for example, `entries[0].kb_name`) alongside `rule` (`"schema"`)
and the validator's `message`.

**`UNKNOWN_TEMPLATE`: an unknown `pyrite init --template` name (#2925).** The refusal answers code `UNKNOWN_TEMPLATE` with `retryable: false`, a message naming the template, and a `suggestion` listing the available templates — the same code in `--format json` and `--format rich` output.

**`AMBIGUOUS`: an id in more than one KB (#528).** An entry or task id given
without a KB (or with a blank one) that the index holds in more than one KB
the caller can read is refused, never answered by config order. Every surface
that resolves an id this way answers the same code and lists the KBs in
`candidate_kbs`, beside the contract's keys: CLI `get`, `task get`, `task
status`, `pyrite-read get`, and `update`/`links suggest`/`links discover`
given `-k ""`; MCP `kb_get`, `kb_read_body`, `task_status` and the four
task-graph tools (in the tool result); REST `GET /api/entries/{id}/blocks`,
`GET /api/collections/{id}` and `/entries`, and the AI routes, given a blank
`kb`, answer `409` with `candidate_kbs` in `detail`. `candidate_kbs` names
only KBs the caller can read: a private KB holding the same id is neither
listed nor a cause of the refusal. One readable match still answers; zero is
still a not-found refusal; MCP spellings are in the
[MCP code transitions](#mcp-code-transitions) table. Only indexed copies are counted:
an id indexed in one KB with a not-yet-indexed `<id>.md` in another answers
from the indexed KB (the
by-name read runs only when no readable KB's index holds the id, #753). To
comply, name one of the KBs: `-k`, `kb`, `kb_name`, `kb_a`/`kb_b`
(`find_connections`), or `pyrite://kbs/<kb>/entries/<id>`.

**MCP prompts and resources** (`prompts/get`, `resources/read`) have no result
shape for a refusal, so theirs is a JSON-RPC error: `message` is the
envelope's `error`, `code` is `-32602` (invalid params) for a refusal and
`-32603` (internal error) for `INTERNAL`, a fault on the server's side, and
`data` is the whole envelope above (`error_code`, `suggestion`, `retryable`,
and `candidate_kbs` for `AMBIGUOUS`). Match on `data.error_code`. This holds for
every refusal from a prompt or resource, `KB_NOT_FOUND` included; a KB in
`pyrite://kbs/<kb>/entries/<id>` that does not exist answers `KB_NOT_FOUND`,
as one the caller cannot read does.

Prompts and resources are charged to the same per-client rate limit as tool
calls (one bucket per client; over it, `data.error_code` is `RATE_LIMITED`
with `retryable: true`), and carry the same body bounds as the matching tools:
`pyrite://kbs/<kb>/entries` spends the per-response budget as
`kb_list_entries` does, `pyrite://entries/<id>`,
`pyrite://kbs/<kb>/entries/<id>` and the `summarize_entry` prompt chunk the
body as `kb_get` does, and `find_connections` fills one budget as
`kb_batch_read` does. A truncated body carries the `body_*` marker keys;
continue it with `kb_read_body`. The listings (`tools/list`,
`prompts/list`, `resources/list`, `resources/templates/list`) are not charged.

The charge comes before any refusal. A `tools/call` naming an unknown tool, a
tool above the server's tier, an undeclared argument to a write tool, or
arguments its input schema refuses is charged, then refused; over the limit
it answers `RATE_LIMITED` instead. An unknown prompt name answers the
refusal above, `data.error_code`
`OPERATION_FAILED` and `message` `Unknown prompt: <name>`; before 0.27 it was
a JSON-RPC error carrying the text alone. The checks that run before a tool,
prompt or resource handler (KB resolution, the write and landing checks) run
under the caller's acting context, so a refusal they raise is worded for that
caller, as the handler's own text is.

REST `GET /api/entries/{id}` without `kb` is refused the same way (`409`,
`candidate_kbs` in `detail`); the web client's entry links carry `?kb=` (#910).

**Not yet:** extension commands and tools that look ids up through
their own queries (`sw`, `wiki`, `social vote`, `investigation_*`) and bare
`[[id]]` resolution (`/api/entries/resolve`) are not covered either (#911).
The admin-tier MCP tools `kb_registry_health`, `kb_registry_reindex` and
`kb_registry_remove` also bypass the resolver: an unknown KB answers
`NOT_FOUND`, not `KB_NOT_FOUND` (#610).

### MCP code transitions

MCP reports the class-level `error_code`. Where its old code differed,
`legacy_error_code` carries that old spelling; an unchanged code has no
transition field. The CLI has no transition field. This table is the single
reference for the tool-specific transitions still accepted in 0.26.0.
The maintainer set removal to 0.28; these compatibility spellings remain
accepted in 0.26 (see [0.26.0](../CHANGELOG.md#0260---2026-10-22)).
The evidence column records the introduction where known, rather than
inventing a release date for older class-level transitions.

| Tool or refusal | Condition | `error_code` | `legacy_error_code` | `retryable` | Added / evidence | Leaves in |
|---|---|---|---|---|---|---|
| `kb_get` | Missing entry | `ENTRY_NOT_FOUND` | `NOT_FOUND` | false | 0.25.8 (#761) | 0.28 |
| `kb_get` | Unknown KB | `KB_NOT_FOUND` | `NOT_FOUND` | false | 0.25.8 (#761) | 0.28 |
| `kb_update` | Missing entry | `ENTRY_NOT_FOUND` | `UPDATE_FAILED` | false | 0.25.8 (#761) | 0.28 |
| `kb_update` | Unknown KB, unscoped caller | `KB_NOT_FOUND` | `UPDATE_FAILED` | false | 0.25.8 (#761) | 0.28 |
| `kb_update` | Unknown KB, scoped caller | `KB_NOT_FOUND` | `NOT_FOUND` | false | KB resolver (#952) | 0.28 |
| `kb_update` | File changed during update | `CONFLICT` | `UPDATE_FAILED` | true | #990 | 0.28 |
| `kb_update` | Storage fault | `STORAGE_ERROR` | `UPDATE_FAILED` | only for a busy database | #990 | 0.28 |
| `kb_read_body` | Missing entry | `ENTRY_NOT_FOUND` | `NOT_FOUND` | false | #984 (present in 0.26.0) | 0.28 |
| `kb_read_body` | Unknown KB | `KB_NOT_FOUND` | `NOT_FOUND` | false | #984 (present in 0.26.0) | 0.28 |
| `kb_delete` | Missing entry | `ENTRY_NOT_FOUND` | `NOT_FOUND` | false | #984 (present in 0.26.0) | 0.28 |
| `kb_delete` | Unknown KB | `KB_NOT_FOUND` | `NOT_FOUND` | false | #984 (present in 0.26.0) | 0.28 |
| KB resolver (including `kb_orient`) | Unknown or unreadable KB | `KB_NOT_FOUND` | `NOT_FOUND` | false | 0.25.7 (#66), unified by #952 | 0.28 |
| Domain refusal | Read-only KB | `KB_READ_ONLY` | `READ_ONLY` | false | ADR-0037 theme 2 | 0.28 |
| Domain refusal | Invalid frontmatter | `INVALID_FRONTMATTER` | `VALIDATION_FAILED` | false | ADR-0037 theme 2 | 0.28 |
| Domain refusal | An unreadable/unparseable entry file (broken YAML, bad UTF-8, unreadable permissions, duplicate key, non-mapping root, broken `__collection.yaml`) or a file its declared type cannot load: every write, and a read the refusal cannot be isolated for | `ENTRY_UNREADABLE` | `VALIDATION_FAILED` (reflects the `FrontmatterError` base class; YAML/bytes/permissions/collection shapes previously answered `ENTRY_NOT_FOUND`/`NOT_FOUND`) | false | ADR-0042 8a (#1261), #777 | 0.28 |
| Domain refusal | Conflicting / refused config save | `CONFIG_CONFLICT` / `CONFIG_SAVE_REFUSED` | `CONFIG_ERROR` | false | ADR-0037 theme 2 | 0.28 |
| `kb_registry_add` | A file where the KB preset makes a folder | `PATH_EXISTS` | `CONFLICT` | false | refused KB registration writes nothing | 0.28 |
| `kb_registry_add` | A link out of the KB's folder at a path the preset writes | `OUTSIDE_KB_ROOT` | `CONFLICT` | false | KB registration refusals, one code per class | 0.28 |
| `kb_registry_add` | A preset path the OS will not look up | `KB_UNREADABLE` | `CONFLICT` | false | KB registration refusals, one code per class | 0.28 |
| `kb_manage` `add_type`, `remove_type`, `set_schema` | A registered KB whose folder is gone | `KB_UNREADABLE` | `OPERATION_FAILED` | false | 0.27.0 answered `KB_NOT_FOUND`, legacy `OPERATION_FAILED` (#2227); the resolver answers first (#2403) | 0.28 |
| Domain refusal | Storage / plugin fault | `STORAGE_ERROR` / `PLUGIN_ERROR` | `REQUEST_REFUSED` | only busy storage is retryable | ADR-0037 theme 2 | 0.28 |

The scoped update refusal happens before the old handler; its legacy code
therefore differs from the unscoped update row. A base `ValidationError`
remains `VALIDATION_FAILED` without a legacy field. Other unnamed update
and delete failures retain their existing `UPDATE_FAILED` / `DELETE_FAILED`
codes with `retryable: true`.

The KB resolver returns `suggestion` and `did_you_mean` beside the contract's
keys. For an unknown name its static suggestion names no KB. Near matches
are shown only to an unscoped caller; a scoped caller gets an empty list.
A readable KB's shortname is accepted only in link syntax, and a refusal
explains that syntax. Non-string KB names are `VALIDATION_FAILED`; null or
blank means no name. These details apply equally to CLI and REST resolution.

### Deprecated, still accepted

- `legacy_error_code`: match `error_code` instead. Leaves in 0.28.
- Search `distance`: read `similarity` instead. Leaves in 0.28.
- `-f` as `--format`: spell `--format` explicitly. Leaves in 0.28.
- `export --format`: use `export --target`. Leaves in 0.28.
- `task status`: use `task get`. Leaves in 0.28.
- `db.conn`: use `db.session` for writes or `db.execute_sql()` for reads. Leaves in 0.28.
- `FRONTMATTER_ALIASES`: declare `field_aliases` in the type's schema. Leaves in 0.28.
- `pyrite sw standards`: emit a deprecation warning on stderr naming `0.28.0`. Use `pyrite sw validations` or `pyrite sw conventions` instead. Leaves in 0.28.0.
- The global git identity fallback for network commits: set `git_identity` (`name`, `email`) in `config.yaml`. Leaves in 0.28.0.
- orient's `schema.guidelines`, `schema.goals`, `schema.evaluation_rubric`, `schema.types.<type>.ai_instructions` (and the type's `guidelines`, `goals`, `evaluation_rubric`) and top-level `guidelines`: read `kb_authored` and `pyrite_guidance`. Leaves in 0.28.
- A single read's fields (`kb_get`, `pyrite get`, `pyrite-read get`, REST `GET /api/entries/{id}`) include keys the file does not carry (type defaults, index times, a scalar read as a list): read `derived` instead. Leaves in 0.27.2. From 0.27.2 such a key is absent from the fields (`entry["importance"]` on a file with no `importance:` line raises `KeyError`), its reading stays under `derived`, and a timestamp the file lacks has no reading at all (#2379, the maintainer's decisions of 2026-12-14).
- `pyrite ci`'s advisory checks (`Entry '<id>' has no tags`, `has no outgoing links`, and a missing optional metadata field such as `missing 'role' in metadata`) fail the gate at the default `--severity warning`. Announced in 0.27.1, changes in 0.27.2: they are graded `info` and no longer fail `ci` or set its exit code. A broken link, an off-enum value or a missing required field stays a warning and still fails. Use `--severity info` for a pipeline that wants the advisory checks to fail (maintainer decision on #1282, 2026-12-14).

The compatibility warnings name the release in each line, following the maintainer decision (#1901).

**REST** answers a domain refusal as `{"detail": {"code", "message",
"retryable", "hint"?}}` — the web client already speaks this shape
(`web/src/lib/api/client.ts`). This is true whether the refusal reached the
central `PyriteError` handler (`server/errors.py`) or an endpoint's own
`HTTPException(detail={...})` (e.g. `write_refusal.refusal_http`): both
answer the same wrapped shape, with the same code, for the same exception
class. `hint` carries a `ValidationError`'s `suggestion` when set, and is
omitted otherwise — match the CLI/MCP shape's `suggestion` semantics, just
under a different key.

```json
{
  "detail": {
    "code": "KB_NOT_FOUND",
    "message": "human-readable message",
    "retryable": false,
    "hint": "optional fix hint"
  }
}
```

Source of truth: `pyrite/exceptions.py` (the codes), `pyrite/utils/errors.py`
(`build_error`, `cli_error`, `cli_error_from`), `pyrite/server/errors.py`
(REST's central handler), `pyrite/server/mcp_server.py` (`_refusal`). The CLI
root's own codes, `USAGE_ERROR` and `ERROR`, are in `pyrite/utils/errors.py`.

A new error code for a refusal the domain can name is a `PyriteError` subclass
with its own `error_code`, raised where the refusal happens, so REST, MCP and the
CLI all answer with it. `cli_error(..., error_code=...)` is for the CLI root's
own codes, not a way to add one to the contract. A test for it builds the
world with `build_world` rather than patching `load_config`.

## MCP tool annotations

Each entry in `tools/list` includes `annotations.readOnlyHint`. Only tools
registered at the read tier set it to true. Write, admin and unknown tiers
set it to false. These entries also include `destructiveHint` (defaults to
true) and `idempotentHint` (defaults to false). For example, `kb_link` adds a
relationship and repeating it has no additional effect. `kb_delete` is
destructive. These hints do not grant permissions.

Plugins declare a tool's tier through `get_mcp_tools(tier)`. Return the tool
first at the lowest tier allowed to call it. For an additive write, set
`"annotations": {"destructiveHint": false}` on the tool definition. Only set
`idempotentHint` to true if repeating the call is safe. Plugins cannot
override the tier by supplying `readOnlyHint`.

## Unknown MCP arguments

An MCP call never succeeds with an argument key the tool does not read
(#1758, maintainer decision 2026-11-18). A key is unknown when it is not in the
tool's `inputSchema.properties` (the `tools/list` schema), apart from the keys
the dispatcher reads itself, listed below. Only top-level keys are checked. A
nested map such as `kb_create`'s `metadata` or an investigation tool's
`fields` takes any key, as before.

The published schemas say which tools are checked (#1779): every tool this
section's check covers publishes `"additionalProperties": false` in its
`inputSchema` in `tools/list`, and the free-form tools below publish `true`,
so what `tools/list` says matches what the dispatcher does. One set of names
is dispatcher-owned and need not be declared anywhere: the KB argument names
(`kb_name`, `kb`, `source_kb`, `target_kb`, `center_kb`, `kb_names`, `kb_a`,
`kb_b`). The dispatcher reads those itself on every call, so a read tool that
does not declare one still accepts it; on a write tool, a KB argument name it
does not declare is accepted only where the tool declares no KB argument at
all (the write-tool bullet below). The structural test in
`tests/test_mcp_schemas_say_closed.py` pins that every other key the
dispatcher accepts is declared in the tool's own `properties` (#1966). The
ADR-0034 markers are declared, with their types, in every write tool's
`properties` for the same reason: a client that validates against the schema
sends typed values. None of the dispatcher-owned names is ever a required
argument.

- **Write tool** (any tool above the read tier, core or plugin): every argument
  the caller sent either decides the call or is refused. A refusal comes before
  any lookup or write, with `VALIDATION_FAILED`, `retryable: false`. `error`
  names every unknown key. `errors` has one row per key, REST's
  `refuses_undeclared_keys` rows (`{"field": "<key>", "rule": "unknown_field",
  "message": "..."}`) plus `"did_you_mean": ["<accepted key>"]`. That field
  appears only when there is a guess: a near miss (`due` -> `due_date`) or,
  failing that, the tool's one map of the caller's own keys (an investigation
  tool's `fields`). `suggestion` lists the declared keys. Besides its declared
  keys, a write tool accepts:
  - the ADR-0034 markers (`body_truncated`, `body_length`, `body_offset`,
    `body_chunk_size`), which the truncation guard reads; they are declared
    in every write tool's `properties`, with their types (#1966), so this
    bullet states what the schema already says;
  - `kb_name` on a tool that locates an entry by id or is a plugin write tool,
    where the dispatcher makes it the handler's KB;
  - any KB argument name (`kb_name`, `kb`, `source_kb`, `target_kb`,
    `center_kb`, `kb_names`, `kb_a`, `kb_b`), but only on a tool that declares
    no KB argument of its own: the `kb_registry_*` tools, whose write check
    for a scoped caller needs one named. On every other write tool a KB
    argument it does not declare is refused: it would be access-checked and
    then dropped, because the write goes to the tool's own KB argument.
- **Read tool**: the call runs with its arguments as sent, and the result
  (success or refusal) carries `"ignored_arguments": ["<key>", ...]`, sorted:
  the keys the schema does not declare. The key is absent when there are none.
  It is not `kb_update`'s `ignored`, which lists keys no update writes.
  Undeclared KB argument names on a read tool (for example `kb` on `kb_orient`)
  are still access-checked by the dispatcher and reported in
  `ignored_arguments`. Known gap: `task_status` honours
  `body_limit`/`body_offset` although its schema omits them, so they are
  listed there even though they take effect.
- **Free-form tool**: a tool whose `inputSchema` sets `additionalProperties`
  (anything but `false`) lets the write pipeline decide which top-level keys
  belong to the resolved entry type. Today those tools are `kb_create` and
  `kb_update` (and each item of `kb_bulk_create`): declared fields for the
  entry type (core, plugin, `kb.yaml` fields and the roots of its
  `meta_fields` declarations, and declared aliases) are accepted at the top
  level, and custom fields go under `metadata` (on `kb_update`,
  ADR-0051 still writes `metadata.k` as top-level `k` in the file). Any other
  top-level key is refused in the write pipeline with `VALIDATION_FAILED`
  (#1522, maintainer decision 2026-11-22), carrying one `errors` row per key
  (`rule: "unknown_field"`, `did_you_mean` naming the nearest declared field
  or `metadata`) and writing nothing. Mapping-valued `fields`, `properties`,
  or `frontmatter` additionally suggest sending declared fields at the top
  level. Echoed `kb_get` keys (`ignored` / `unchanged`) on `kb_update` remain
  unaffected. A declared spelling is not undeclared: a dotted `metadata.k`, a
  path into a declared field (`claims[0]`, `review.verdict`), a key a read
  result carries (`derived`, set aside on update, #2402; `omitted`, set aside
  when it names the type's `meta_fields` and otherwise a custom field, #2568)
  or a path into one, a top-level `k` the same request also names as
  `metadata.k` or under the `metadata` envelope (one field at two spellings,
  #720), and, on `kb_update`, a key the entry's file already holds (a read
  shows it at the top level, ADR-0051). The tool's own arguments are read from
  its `inputSchema`: every property that is not an entry field. The
  refusal comes after the write's own refusals (a double spelling, two values
  at two spellings, a managed field, validation such as `importance` out of
  range), so a request one of those refuses gets that answer instead.

```json
{
  "error": "Unknown argument(s) for task_create: due. Nothing was written.",
  "error_code": "VALIDATION_FAILED",
  "retryable": false,
  "suggestion": "Did you mean due_date for due? task_create accepts: assignee, body, ...",
  "errors": [{"field": "due", "rule": "unknown_field",
              "message": "'due' is not an argument of task_create",
              "did_you_mean": ["due_date"]}]
}
```

Source of truth: `pyrite/server/mcp_server.py` (`_unknown_arguments`,
`_declared_arguments`, `_dispatch_tool`); tests in
`tests/test_mcp_unknown_arguments.py`.

## Boolean MCP arguments

An argument a tool's `inputSchema` declares as `boolean` is normalised
once, by the dispatcher, before the tool runs (#1744): a JSON `true`/`false`
passes, and the string `"true"`/`"false"` (stripped, any case) becomes a
bool, so a client that serialises booleans as strings gets what it asked
for, and the string `"false"` never reads as true. `null` is treated as
absent: the argument's default applies. Any other value, such as `"yes"`,
`0`, `1` or a list, answers `INVALID_PARAMETER` naming the argument. The
rule covers plugin tools too, because every call passes the same
dispatcher. Source of truth: `pyrite/server/mcp_server.py`
(`_normalise_boolean_arguments`); tests in
`tests/test_mcp_boolean_arguments.py`.

## Server and account codes

These are the central REST mappings (`pyrite/server/errors.py`); an endpoint
that handles a refusal itself can retain its documented route-specific status.
CLI and MCP report the code without an HTTP status.

| Code | Surface / central HTTP status | Remedy |
|---|---|---|
| `KB_DEFINED_IN_CONFIG` | REST KB metadata changes: 409 | Edit the KB in `config.yaml`, then restart; requests cannot replace file-owned metadata. |
| `KB_PROTECTED` | REST protected KB operation: 403 | Choose an unprotected KB or ask the operator to change its protection. |
| `LAST_ADMIN` | REST account role change: 409 | Keep at least one administrator; promote another account first. |
| `KB_PATH_NOT_ALLOWED` | REST `POST /api/kbs` and MCP `kb_registry_add` from a network caller: 403. The message names no folder. | Ask the operator which folders KBs may be registered in, to add a root (`settings.kb_roots`), or to register the KB locally (`pyrite kb add`). |
| `PATH_EXISTS` | Registering a KB with a preset (REST `POST /api/kbs`: 409; MCP `kb_registry_add`; CLI `pyrite kb add --type` / `pyrite kb create --type`) where a name that is not a folder stands at a folder the preset makes (one of its directories, or `_templates`): a file, a link inside the KB to a file or through one, or a link loop. Refused before anything is written into the KB's folder: no `kb.yaml`, folder, template or registry row; a folder the registration made to hold the KB (and any it made above it) is removed before it answers. The message names the KB-relative path, never a server path. Also a `/repos` clone code (below). The same unwind follows any failure after the checks (a write that met a change made while it ran, answered `CONFLICT` with `retryable: true` on the CLI, REST and MCP; a write fault; a failed registry update): before it answers, the registration removes only what it itself created (never a name it found taken or another writer made meanwhile, whatever its bytes): each file it wrote while its bytes are still the ones written, each folder it made while it is empty, the folder it made to hold the KB and those above it while empty, and its registry row. `kb.yaml` is written last, so the next registration applies the preset in full. | Move, rename or replace that name, then register the KB again. |
| `FORBIDDEN` | REST authorization: 403; MCP refusal. A known tool above the connection's tier includes `required_tier`. | For local MCP, start `pyrite mcp --tier <required_tier>`. For HTTP, ask the operator for the required role or grant. |
| `UNAUTHENTICATED` | REST authentication: 401; MCP refusal | Supply valid credentials before retrying. |
| `QUERY_TOO_LONG` | Search, REST 422; CLI/MCP | Shorten the query; it is not silently truncated. |
| `INVALID_REF` | Git-ref validation, REST 422; CLI/MCP. On REST `GET /api/entries/{id}/versions/{hash}`: 400 for a `hash` that is not 4 to 64 hex characters, and only then; an id that matches none of the entry's recorded versions, or more than one, is `NOT_FOUND` (404), whatever object git may hold under it. | Use a valid git reference; for a version, a commit hash (or a unique prefix of one) from the entry's version list. |
| `CLIPPER_BLOCKED_HOST` | Clipper, central REST mapping 500 | Choose an allowed URL; ask the operator about the host policy. |
| `CLIP_TOO_LARGE` | Clipper, central REST mapping 413 | The page is larger than the clipper's 5 MiB cap, counted after decompression; clip a smaller page. |
| `BRANDING_INVALID` | Branding configuration, REST 500 | Ask the operator to repair `branding.yaml`; repeating the request will not fix configuration. |
| `INTERNAL_ERROR` | Unclassified domain failure, REST 500 | Consult the server log; do not assume retrying is safe. |
| `KB_CONFIG_INVALID` | A KB whose `kb.yaml` Pyrite can read but cannot load as a mapping: bytes that are not UTF-8, a YAML syntax error, a duplicate key, a document over the YAML limits, or a top level that is neither a mapping nor null (a list, a string, a number, a boolean) (#1547). A null document (empty, `~`, `null`, only comments) is a KB with no schema, not this code. Every operation that needs that KB's schema, on every verb (get, create, update, delete, schema show/add/remove/set, sync, rebuild or reindex of that KB). CLI exit 1, MCP refusal, central REST mapping 500. Always `retryable: false`, always the same message; it names no KB, no path and nothing the parser said. The KB's index rows are kept, `kb.yaml` is never rewritten, and every other KB still works. `pyrite kb list` and `pyrite index health` on the local CLI show the parser's words; a network caller does not get them. | Correct `kb.yaml` by hand (`pyrite kb list` or `pyrite index health` says what is wrong), then `pyrite index sync`. |
| `KB_UNREADABLE` | A KB whose files Pyrite cannot read (its folder cannot be listed or searched, its `kb.yaml` cannot be opened): every operation that needs that KB's files, on every verb (get, create, update, delete, schema, sync of that KB). Also a registered KB whose **folder is gone** (missing, a file, or a symbolic link to nothing, #2403): every CLI command, MCP tool, prompt and resource, and REST route that names it answers this, asked by the one resolver after the scope check, so a caller who may not read the KB still gets `KB_NOT_FOUND`. The commands that report on or remove a KB answer instead: `pyrite kb health` (`path_exists`, exit 1), `kb validate`, `qa validate` (a `kb_unreadable` issue), `kb remove`, REST `GET /api/kbs/{kb_name}/health` and the admin routes that change only a KB's registration, and MCP `kb_registry_health` (the report, `path_exists: false`) and `kb_registry_remove` (a removal). MCP `kb_registry_reindex` refuses, and MCP `kb_batch_read`, REST `POST /api/entries/batch` and CLI `pyrite batch-read`, which name their KB outside the arguments the MCP dispatcher and the REST read guard resolve, ask the resolver themselves and answer per pair: a pair in a gone KB is listed under `unreadable` with `code: "KB_UNREADABLE"`, the call is not refused, and the pairs in other KBs are still read, while a pair in a KB that is not there, or that the caller may not read, stays in `not_found` (maintainer decisions on #2408, 2026-12-17 and, for the CLI, 2026-12-18); CLI `batch-read` then exits 3 when some pairs were read and 1 when none were. A KB named inside a value is resolved the same way: a `search --batch` slot's `kb` (that slot answers `KB_UNREADABLE` and the batch exits 3), and a `links bulk-create` spec's `target_kb`. A lookup that names no KB (an id alone, a listing across KBs) does not yet ask for the folder (#2585). A principal who may read a gone KB but not write it gets `KB_UNREADABLE`, not `FORBIDDEN`, for a write: the folder is asked after the read scope and before the write grant. CLI exit 1, MCP refusal, central REST mapping 500. Always `retryable: false`. Whatever the operating system refused, the message is the same and names no path; for a gone folder it is one fixed sentence that names the KB. The KB's index rows are kept, and every other KB still works. | Fix the folder's or `kb.yaml`'s permissions, then `pyrite index sync`. For a gone folder: restore it (the KB answers again), or remove the KB (`pyrite kb remove`, or its entry in config.yaml). |

## MCP operation codes

These codes are also emitted directly by MCP handlers. Domain exceptions
use the shared codes above and in the write-refusal table below. The legacy
spellings remain part of the contract until their callers are migrated.

| Code | Meaning | Remedy |
|---|---|---|
| `UNKNOWN_TOOL` | No tool with this name is known at any tier. | Use `list_tools` to check the name and installed plugins. |
| `RATE_LIMITED` | This client's request limit was reached. `retryable` is true. | Wait for the duration in the suggestion. |
| `MISSING_PARAM` | A legacy handler is missing a required argument. | Supply the argument named in the error. |
| `MISSING_PARAMETER` | A handler is missing a required argument. | Supply the argument named in the error. |
| `INVALID_PARAMETER` | An argument has an unsupported value. | Use a value allowed by the tool's input schema. |
| `VALIDATION_ERROR` | A legacy handler rejected a value, such as a git reference. | Correct the value named in the error. |
| `READ_ONLY` | A remaining legacy write handler refused a read-only KB. REST entry writes use `KB_READ_ONLY`; the `READ_ONLY` spelling leaves in 0.28. | Choose a writable KB or ask the operator. |
| `PROTECTED` | Removing a protected KB was refused. | Choose an unprotected KB or ask the operator. |
| `CREATE_FAILED` | The entry could not be created. | Check whether the entry exists and inspect the server log before retrying. |
| `BULK_CREATE_FAILED` | A bulk-create request failed. | Check which entries were created before retrying. |
| `UPDATE_FAILED` | The requested update failed. | Read the entry and inspect the server log before retrying. |
| `DELETE_FAILED` | The requested deletion failed. | Check whether the entry still exists and inspect the server log. |
| `LINK_FAILED` | The requested link could not be added. | Check both entries and whether the link already exists. |
| `OPERATION_FAILED` | A schema or git operation failed without a more specific code. | Follow the error's advice and inspect the server log. |
| `INTERNAL` | An unexpected handler failure occurred. The message is always `Internal error; the server log has the details.` (`INTERNAL_PUBLIC_MESSAGE`, below). | Ask the operator to inspect the server log. |

**A fault's own text is never sent to a network caller.** When an exception
that is not one of Pyrite's reaches a REST response, an MCP result or a
stream event -- an operating-system error naming a path, a model provider's
error, git's error output -- the message is the fixed
`Internal error; the server log has the details.` (`pyrite.exceptions.INTERNAL_PUBLIC_MESSAGE`)
under the route's error code (`AI_ERROR`, `EXPORT_FAILED`, `CREATE_FAILED`,
`UPDATE_FAILED`, a QA issue's message, ...), and the text goes to the server
log. The local process (the CLI, `pyrite mcp` over stdio) sees the text
itself. A Pyrite refusal always shows its own message, validation that used
to be a built-in `TypeError`/`ValueError` included (`title must be a string,
got a list`, `cannot derive an id: title is a list`, a value the index cannot
store, a value the file cannot hold): those are `VALIDATION_FAILED`.

**Detail that is the caller's own is shown to that caller (0.26.3).** Two
kinds of outside text are the caller's, each marked where the text is made
(`pyrite.exceptions.caller_owned` / `kb_owned`), never at a distant catch:

- *Detail about the caller's own request*: a parser's message about bytes the
  caller sent -- the JSON, CSV, YAML or markdown of an import (REST
  `POST /api/entries/import` answers `PARSE_ERROR` with `The file could not be
  read as json: <the parser's words>. ...`), a field path, and a search
  query's syntax error (`QUERY_SYNTAX`: `Query could not be parsed: <the FTS
  parser's words>. ...`) when the parser's message is one of its fixed
  templates quoting nothing but the query as the caller wrote it (REST
  `/api/search`, MCP `kb_search`). A query Pyrite builds is not the caller's
  -- one expanded with a provider's terms, or one derived from an entry's
  title and tags (suggest-links) or a chat message's words: a message quoting
  it, or any other driver text, reads `the server log has the details`. The parser is given only the bytes, never a file name.
- *Bytes of a KB the caller holds a read grant on*: the YAML parser's quote of
  an entry file in that KB that does not parse (a QA issue, a load refusal),
  and of the file an update edits (`Cannot update ...: the frontmatter does
  not parse: ...`), before or after the caller's edit is applied. For a
  signed-in caller the grant is the routes' own rule, access through a KB's
  `default_role` included; an anonymous REST caller is never shown text
  quoted from a KB file, whatever its `default_role` allows (MCP over HTTP
  refuses an anonymous caller before any tool runs). With authentication
  disabled, every network caller is the operator, and this rule does not
  narrow what it is shown.
  A call with no grant bound (a job, an embedded MCP caller with no
  principal) is not shown it either.

Anything else outside stays the operator's: a fault that is not the parser's
(an import that fails for another reason still reads `the server log has the
details`), an operating-system error, a library's or a provider's message,
git's output, and the bytes of a KB the caller cannot read. An OS error is
named by the C library's text for its code (`Permission denied`), never by the
exception's own `strerror`. The search `warnings` name a sqlite-vec load
failure by its class and the remedy; its text reaches the local process only.

## Write refusals (create, import, update)

Entry deletion on MCP `kb_delete`, REST `DELETE /api/entries/{id}` and CLI
`delete --force --format json` also returns `inbound_links`,
`inbound_link_count` and `warnings`. Each link row has `id`, `kb_name` and
the relation written by the source. Only readable KBs contribute rows or
counts. Self-links are excluded. With no inbound links the list and warnings
are empty and the count is zero. These are index snapshots, so a hand edit
made since the last sync may not appear. Deletion does not edit the linkers.

The same three surfaces return `links_left`: the symbolic links inside the KB
that the walk lists and that pointed at the removed file, `[{path, target}]`,
KB-relative (`[]` when there are none). A delete removes the entry's real file
only and never removes a link, which is the user's file; `warnings` names
every link the walk lists, and the next `index sync` / `index health` lists
them under `dangling_links` (#1262). The delete's candidates come from the
files: the index row's path is a candidate only where the walk would list it,
so a row naming an in-KB link (dev's sync wrote one when the link sorted
before its real file; any row can be stale) does not make the link the
entry, and `links_left` lists only links still on disk that point at nothing.

Limit: a link in a folder the walk skips (a dot-prefixed folder such as
`.hidden/`, or `_templates/`) is not walked. A delete keeps it but does not
name it, and the next sync does not report it as dangling; a templated move
(below) does not see it and moves the file, leaving it dangling, unreported.

What the walk lists is one rule (`pyrite/storage/entry_paths.py`, #1552): a
`*.md` name (lower-case suffix) below the KB root, with no dot-prefixed part,
no part spelled `_templates` and no file named `README.md`. The last two are
matched the way a filesystem may match a name: in any case, after Unicode
case folding and normalisation, and without trailing dots or spaces, so a
folder spelled `memos/_TeMpLaTeS/` counts as `_templates` on every disk: the
walk skips it and a write into it is refused (on APFS or NTFS it may be the
very folder `memos/_templates/`). The four calls that place a new entry file (a create, the templated move,
software-kb's `migrate-standards`, `index reconcile --apply`) ask this rule
before they write. One test fails when any of them stops asking, asks only
after it writes, or asks about another path; a scan of the code fails when a
new call of a placing shape it knows appears (`create_entry_text`,
`move_entry_text`, a `move`, `move_bytes` or `rename`), and names shapes
it is known to miss; that list is not complete (`tests/test_one_predicate_decides_what_the_walk_lists.py`). So an entry a
write placed is one the next sync lists, and a delete, update or read by id
finds it before and after that sync. One spelling no rule on the name can see
is an NTFS 8.3 short name (`_TEMPL~1`). Where Pyrite chose the file name it
chooses a listed one: an id whose default name the walk skips (`readme`,
`README`) is written as `readme-2.md` by the existing `-N` rule, and the id
stays `readme`. Where `kb.yaml` (a `subdirectory`, a `file_pattern`) or a
field value (a templated `subdirectory`) chose a path the walk skips, the
create is refused with `VALIDATION_FAILED` and nothing is written; the message
says what the caller can change. A templated move or `index reconcile` toward
such a folder keeps the file in place and says why. A file an earlier version
wrote at such a path is not indexed and not found by id.

A write that would move a file such a link names (a link the walk lists),
whether a templated-subdirectory move on update or `pyrite index reconcile`,
leaves the file in place and says why, naming the link. On update it is
`not_moved`. On reconcile every such file gets a "Kept in place <id>: ..."
line. When no move is planned at all, a summary follows ("No moves planned;
N misplaced file(s) stay where they are because an in-KB link names each",
never "could not be checked"); when other files are movable, the table of
moves follows instead, with no summary. The exit code: with no move planned,
or on a dry run, a kept file exits 3. With `--apply` and moves planned, it is
`exit_unless_whole` over kept files plus failed moves: 3 when at least one
move succeeded, 1 when none did (for example a kept file beside a move that
failed), 0 when nothing was kept or failed. A read-only KB with moves planned exits 1 under `--apply` before any move.

CLI deletion keeps its default rich output and supports `--format json`.
Without a terminal it refuses an unconfirmed deletion with `USAGE_ERROR`
and a suggestion to pass `--force`.

Every entry write — REST `POST /api/entries`, `PUT`/`PATCH
/api/entries/{id}`, `POST /api/entries/import`, `POST /api/clip`; MCP `kb_create`,
`kb_update`, `kb_bulk_create`; CLI `pyrite create`, `pyrite update`,
`pyrite add`, `pyrite import` — goes through one pipeline in `KBService`,
so the same entry is refused with the same `error_code` on every surface.
A request cannot set a managed field. Two rules relax that: an in-process
owner sets its own field through `create_entry(..., owns=...)` (`sw new-adr`
names `adr_number`), and an import drops the managed fields and the index and
location keys an export carries and reports them (below). One more exception
stands, pending the maintainer's explicit OK: `pyrite add FILE` adopts a
hand-written file's own values (an ADR keeps its `adr_number`, a task its audit
trail), which are not a request (#1010).

REST entry writes share one top-level request-model rule: `POST /api/entries`,
`PUT /api/entries/{id}` and `PATCH /api/entries/{id}` refuse an undeclared key
with HTTP 400 `VALIDATION_FAILED`, naming all unknown keys before validating
other values or writing the file or index. Each route uses the same dependency,
`refuses_undeclared_keys(Model, verb)`, followed by its model's `extra="forbid"`
guard. The `metadata` envelope spelling of a managed field is refused by the
service, as on every surface (#1010, #1090).

Send only the fields declared by the route's request model. Type-specific
fields, such as the web New Entry form's Status, travel in `metadata`. A whole
GET response is not a PUT body: read-only keys such as `id` and `file_path`
must be omitted. PATCH accepts `kb`, `field`, `value` and `op` (#1221).

All three verbs accept the ADR-0034 transport markers (`body_truncated`,
`body_length`, `body_offset`, `body_chunk_size`) from `body_bounds.MARKER_KEYS`.
They are checked on the raw JSON and removed before model validation, never
stored as entry fields. A truthy truncation marker still refuses a body write;
it is inert for a PATCH of a non-body field.

A misspelt `vaule` is not an instruction to clear the field. Explicit `value:
null` remains a valid set; `append`, `remove` and `unset` keep their existing
semantics.

This is the one table of codes an agent meets while writing; the
how-to (`docs/agent-write-path.md`) links here instead of repeating it. Each row
is reproduced by a command in "Reproduce the codes" below, which CI runs.

| `error_code` | Meaning | What to do |
|---|---|---|
| `KB_NOT_FOUND` | the KB name is not registered, or, for a scoped caller, not readable (the same answer, byte for byte), or it is a KB's **shortname**: a shortname is link syntax only (`[[short:id]]`), and `-k`, REST `kb` and MCP `kb_name` take the full name (#952). One resolver answers every surface; the refusal carries `did_you_mean` (near matches drawn only from the KBs you can read; for a readable KB's shortname, its full name) and a `suggestion`/`hint`. A blank name names no KB and is never this code: a command that needs one answers `VALIDATION_FAILED`. The one exception is a blank REST path segment (`/api/kbs/%20/permissions`): a path that must name a KB and names none is `KB_NOT_FOUND`. Every CLI write command (`create`, `update`, `delete`, `link`) reports it. | Use a name from `did_you_mean`, or `pyrite orient` (`kb_orient`) with no KB to list the KBs you can read. |
| `NOT_FOUND` | the entry id does not exist (no readable or unreadable file inside the KB holds it; a file that exists inside the KB but cannot be read or parsed answers `ENTRY_UNREADABLE`, while a link out of the KB or second hard link stays `NOT_FOUND`): CLI `get`, `update`, `delete`, `link`. Also a path you named as input (`--body-file`, `--schema-file`, `--alias-file`, `--file`, `import`'s and `add`'s file) that does not exist; an empty path or a non-regular file (directory, FIFO or device) is `VALIDATION_FAILED` before command work (#923, #1165). `pyrite backlinks` and `pyrite-read backlinks` on an id that no entry has and nothing links to answer `ENTRY_NOT_FOUND` (the class's code, today; #610 settles the spelling). An id that is only linked to (`[[ghost-page]]`) is answered with its linking entries. For MCP spellings and legacy codes, see [MCP code transitions](#mcp-code-transitions); `ENTRY_NOT_FOUND` is also the REST class code. | `pyrite search <term> -k <kb>` to find the id. |
| `ENTRY_UNREADABLE` | one or more files inside the KB that may hold the id exist on disk but cannot be read or parsed — broken YAML, non-UTF-8 bytes, unreadable permissions, a duplicate key or non-mapping root (moved from `VALIDATION_FAILED`, #777), an unparseable `__collection.yaml` — or the file's declared type loader refuses it (#1261). REST answers `422`; CLI exits `1`; MCP returns `error_code: "ENTRY_UNREADABLE"`. Carries KB-relative paths and line/column when available (line is 1-based, counted from the top of the file) in the message and `candidates` (parser detail is shown locally and withheld over REST/HTTP MCP per ADR-0052 N3). | Fix the named file by hand (or check permissions), then retry. |
| `AMBIGUOUS` | the id was given without a KB (or with a blank `-k`) and more than one KB you can read holds it (see "`AMBIGUOUS`" above). The error lists them in `candidate_kbs`; REST answers `409`. | Repeat the command with `-k <kb>` (`kb` on REST, `kb_name` on MCP), one of `candidate_kbs`. |
| `UNDECLARED_TYPE` | the KB's `kb.yaml` declares types and this is not one of them. Core types (`note`, `person`, …) are **not** exempt. Only the type a create would store is checked (#1526). A declared mapping (`type_mappings` in `kb_schema`/`orient`, e.g. `event` → `investigation_event`) applies when the KB declares its target, or declares no types; the named type need not be declared. So in a KB made from the journalism-investigation preset, which declares `investigation_event` but not `event`, `create -t event` stores `investigation_event`. When no mapping applies, the named type is checked: a KB that declares neither `event` nor its target refuses `create -t event`. `allow_undeclared` never changes which mapping applies; it only lets an undeclared named type with no applicable mapping be stored as named. The write path also has a check that refuses, naming it, a mapped type the KB does not declare; no create reaches it today (the resolver never offers such a pair), and it guards a later `kb.yaml` `type_map:` override (#468). Override with `allow_undeclared` (MCP, REST body or import query) / `--allow-undeclared` (CLI). The error carries `declared_types` on MCP and REST. | Use a declared type (`pyrite kb schema show <kb>` prints the KB's `kb.yaml`; the types and the `type_mappings` a create applies are in `pyrite orient -k <kb> --format json` under `schema`), or pass the override. |
| `ENTRY_EXISTS` | the id (given, or derived from the title) already exists. Create never replaces; use update. REST answers `409`. | `update` it, or choose another title or id. |
| `SCHEMA_VIOLATION` | the KB schema or a plugin validator rejected a field: enum, required, range, format. A kb.yaml enum (`options:`/`values:`, list `items:`, rule `enum:`) is refused when `validation.enforce_enums` is on (the default); every other kb.yaml finding when `validation.enforce` is on. The message names the field, the value and the allowed list (`kind: 'chore' is not one of [...]`). An update that leaves an off-list value as it was is not refused (see **Warnings**). | Re-read the message: it names the field and the allowed values. |
| `META_ITEM_UNMATCHED` | only on a type whose `kb.yaml` `meta_fields` declares sub-keys (`claims[].outcome`, `review.agent_note`; #2568, ADR-0055 3a.12): a write that replaces a value the file carries a declared sub-key in (a whole-field set of the list or the mapping, or a set of one item by path, `claims[0]`) would lose it, so the whole update is refused and nothing is written. Each `errors` row is `{field, rule: "meta_item_unmatched", reason, key, index, sub_keys, message, suggestion}`, plus `remove` (the MCP/REST `remove` argument that takes that item out, with the keys that single it out) or `unset` (its `field[i]` path, where no remove singles it out); `index` and `key` are `null` for a mapping. `reason` is `key_not_in_update` (no item of the update has that item's record key; `suggestion` is the CLI command), `key_ambiguous` (several items share the key and the update's `item_match_hash` singles out none, or a `remove` matched several items that differ: one row per item) or `value_changed` (the value changed, and the file carries the sub-keys on it, which were given on the old value). REST answers `422`. See [Declared meta](#declared-meta-omitted-and-writing-it-back). | Follow the row's `suggestion`: `remove` (or `unset`) the item, then send the update again; for `value_changed`, send the sub-keys cleared (`"outcome": null`), or take the item out and append the edited one. |
| `VALIDATION_FAILED` | anything else the entry model refuses (an event without a date, a missing title), a `managed_fields` key in an update, a field Pyrite or the type manages on a create at any spelling (`status_change_log`, `adr_number`, `file_path`, ...: top level, dotted `metadata.k`, under `metadata`, or an alias of the field; REST `POST` refuses only the `metadata` spelling, see above; #1010), an `entry` key holding a whole `kb_get` envelope sent to `kb_update` or REST `PUT` (send `result["entry"]`'s fields at the top level; the file is left untouched; #1024), the ADR-0034 truncated-body refusal below, and a create whose path, chosen by `kb.yaml` (a static `subdirectory`, a `file_pattern`) or by a field value (a templated `subdirectory`), is one the index walk does not list: a dot-prefixed folder or file, a folder named `_templates` in any letter case, a file named `README.md` in any case, or a name not ending in `.md` (#1552; a field value adds an `errors` row `{field, rule: "entry_path", got, message}`; nothing is written; a dry run, `validate_only` and bulk validate answer the same, counting the paths earlier items of the batch would take; the answer, not the path: no dry run reports the file name the write will use; batch taken paths are compared ignoring letter case and Unicode normalisation on every disk, so two such paths that differ only in case step the second to `-2` or refuse a colliding `file_pattern`; #1623), and an invalid `content_hash` precondition (`format`, non-echo `null`, or `managed` when updating literal `content_hash` frontmatter; see Update conflict guard below). Unchanged by ADR-0037 theme 2 (2026-09-25): REST, MCP and the CLI already agreed on this code, so no `legacy_error_code`. | Fix the named field. For a truncated body, reassemble it with `kb_read_body` and retry without the marker. |
| `CONFLICT` | the file changed since the read whose `content_hash` the update carried (#1900), or the file kept changing between the update's read and its replace, five tries in a row; nothing was written. REST answers `409`; MCP and the CLI use the shape above. | Re-read the entry, then repeat the update. |
| `STORAGE_ERROR` | a storage fault on the write (REST `500`). The message is fixed text; the cause is in the server log. One exception: an index Pyrite cannot bring to its schema when it opens it (a column that cannot be added in place, a migration that failed) is refused with a message naming only schema versions and `table.column`, plus a `suggestion` (#1260); a lock met while opening, upgrading or writing the index is the retryable one. A write whose index row another process deleted or changed at the same moment, and that did not land, is this code with `retryable: false` and a `suggestion` to run `pyrite index sync`: the entry's file may already be written, so repeating a create is not the way back (#2729). | Read `retryable`: `true` only for a locked database, so wait and repeat; `false` needs an administrator. |
| `OUTSIDE_KB_ROOT` | a commit's caller `paths` entry that leaves the KB ([KB commit answer](#kb-commit-answer)); a write to a KB entry whose path leaves the KB root: the entry file, or a folder on its path, is a symbolic link to somewhere outside the KB's folder, or a configured path (a type's `subdirectory`, a `file_pattern`) leads outside it. The writer opens each folder beneath the KB root without following a link, so a folder swapped for a link while the write runs is refused the same way. Every write refuses it before anything is written: `create`, `update` (including `qa fix`'s), `rename`, `delete`, `schema migrate`, the reconcile move, software-kb's `migrate-standards`. A write **by id** (`update`, `rename`, `delete`) never reaches such a file: a file that is a link out of the KB, or has a second hard link, is not the KB's, so an id it holds matches nothing and the answer is `NOT_FOUND`, the same as for an id nothing holds, whatever that file holds. `OUTSIDE_KB_ROOT` is the answer where the path itself is the KB's name for the file (a `create` at that path, a folder on the way swapped for a link while the write runs). An update used to write through such a link to its target. A link whose target is inside the KB is still written through, and stays a link. The message names no path; the server log does. One neighbour keeps its code: a write whose own path is a file with more than one hard link (a write that does not look the file up by id) is `STORAGE_ERROR` (its other name may be outside the KB; the message names the KB-relative path only), in a KB under git or not; and `migrate-standards`, which moves the file, refuses an entry whose file is a symbolic link with `VALIDATION_FAILED` and the reason (the link's target is never removed). A `rename` moves nothing, so it is written through a link whose target is inside the KB, as an update is. | Replace the link with the file or folder it points to, inside the KB, then retry. |
| `LANDING_REFUSED` | a write with no place to land under the KB's `landing` (ADR-0044 §1): the KB is `landing: review` and the writer's change set cannot be made (no git repository, no user to own it), a write that names several KBs one of which lands in a change set, or a database-only record asked of a change set (a review verdict: `sw_review`, `POST`/`DELETE /api/reviews` on a `landing: review` KB), which the change set could not carry through its merge; that one is available to the operator, or after the merge. Nothing is written to the KB's files or its index, and a write never falls back to them. The refusals above come before the working copy is made, so none leaves a worktree or branch behind. Two refusals after it is made are possible in principle (its config or its index cannot be opened); they leave the new working copy, unused, at main's commit. | Write to one KB at a time, or ask the operator about the KB's landing. |
| `UNSAFE_DESTINATION` | export to a repository: a directory or file the export would create or write in its temporary clone does not resolve inside that clone (a link in the cloned repository, or a name leading out of it). Nothing is committed or pushed. `skill install` also refuses a symlink at any component of the project skill path. | For export, remove the link from the target repository or export to another one. For `skill install`, inspect the link before retrying. |
| `QUERY_SYNTAX` | An indexed search query is empty or whitespace-only, or the search parser rejects it. A common parse error is an unquoted token containing `-`, `:` or `.` used with `AND`/`OR`/`NOT` or a phrase quote. | Provide at least one search term for a blank query. For an unquoted token, quote it as in `"bar-baz"`. |

All are `retryable: false` except `CONFLICT` (always `true`) and `STORAGE_ERROR`
(`true` only for a locked database). REST reports a refusal as
`{"detail": {"code", "message", "retryable": false, "hint"?, "declared_types"?}}`
with status `400` (`409` for `ENTRY_EXISTS`).
An update whose candidate entry raises `EntryLoadError` returns `422` with
`VALIDATION_FAILED` and, when fields are isolated, one `errors` row with
`rule: "entry_load"` per refused field.
REST `CONFLICT` is `409` with
`{"detail": {"code", "message"}}`, no `retryable` key; treat it as retryable.
`STORAGE_ERROR` is `500` and carries `retryable`. MCP and the CLI use the error
shape above.

**A field refusal names the field.** `VALIDATION_FAILED` and `SCHEMA_VIOLATION`
carry `errors`, one row per refused field, in the same shape on REST, MCP and
the CLI:

```json
{
  "error": "Event must have a date",
  "error_code": "VALIDATION_FAILED",
  "retryable": false,
  "suggestion": "set date (YYYY-MM-DD)",
  "errors": [
    {"field": "date", "rule": "required", "message": "Event must have a date", "expected": "YYYY-MM-DD"}
  ]
}
```

Every row carries `field`; a row Pyrite itself builds also carries `rule`, on
`SCHEMA_VIOLATION` too: the schema path's own rows name the check that refused
(`field_select`, `field_range`, `required`, ...). A plugin validator's rows are
copied as the plugin wrote them, so a plugin that sends only `{field, message}`
contributes a row without `rule`. A row from the entry model also carries
`message` — the sentence that reaches `error`, so a caller never has to parse
it — and `expected` when the fix is mechanical; a row from the KB schema or a
plugin validator carries `expected` and, where the rule knows it, `got`: the
allowed-list/value pair a `SCHEMA_VIOLATION` row has always carried.
`importance` has one rule on every type, write and surface (#1588): a whole
number from 1 to 10, sent as a number (a whole float such as `5.0` counts) or as
plain ASCII digits (`"05"`), and every create and update stores it as that number
(`5.0` and `"05"` are written as `5`; `pyrite add` leaves a file's own `'05'` as
written, and every reader sees `5`); anything else (`5.5`, `true`, `" 5 "`,
`"+5"`, `"１０"`, `high`) is refused with the model row `{"field": "importance",
"rule": "range", ...}` (over REST, HTTP 400 `VALIDATION_FAILED`, where `99` and
`10.7` used to get pydantic's 422; the OpenAPI schema names the integer to send).
A value already in a file, at the top level or under `metadata:`, is never
rewritten by a write that does not set it, and is kept with a warning carrying
that `rule` only while the write leaves it as it is or sends that same value in
the same YAML type (`"10.7"` over `10.7` is a new value, judged and refused). A row from
the KB schema's enum pass also names `origin` (`field` for a field's own
`options:`/`values:` list, `rule` for a `validation.rules` entry), `severity`
(`error`, or `warning` when the field has `allow_other: true`), and
`allow_other: true` on such a field. `got` and `expected` are
always JSON-safe: a date written without quotes in frontmatter arrives as its
ISO string (`"2026-01-01"`), and a non-finite float as its text (`"inf"`), so
an unquoted value cannot turn the refusal into an unrenderable answer. A
refusal that names one field carries one row — a frontmatter key the entry type
does not declare, the first managed spelling a create finds, a bulk link spec
missing `source` or `target`, a required frontmatter key that is absent. Several
rows come back when one pass refuses several fields — the entry model's own
validation, or a plugin validator that reports a list — in the order that pass
reports them. A
refusal that is not about a field carries no `errors` key at all: the key is
absent, never empty. In a bulk answer the rows travel on the record they
refused, not at the top: `results[i].errors` for `kb_bulk_create` and
`links bulk-create`, `error_details[i].errors` for an import, and an
`entity_errors[i].errors` row for the journalism-investigation setup tools that
create several entities at once, or an `entries[i].errors` row for the edges
`investigation_bulk_edges` creates. A refused edge always carries rows there,
the shape checks included: an edge that is not an object answers
`{"field": "edge", "rule": "type", "expected": "object"}`, `fields` that are
not an object `{"field": "fields", "rule": "type", ...}`, and a key that
belongs to the entry itself (`title`, `id`, `body`, ...) `{"field": <key>,
"rule": "reserved"}`.

**Whole-request refusals (REST).** Two refusals stop an import, or any
request, before a record is read:

| status | `code` | Meaning | What to do |
|---|---|---|---|
| `413` | `PAYLOAD_TOO_LARGE` | the request body is larger than `settings.max_request_body_bytes` (default 32 MiB; see `docs/configuration.md`, "Server"). Applies to every route, `/auth` and `/mcp` included. Answered as soon as the body passes the limit (at once when `Content-Length` declares it); nothing is written. | Send a smaller body: split the import into several files, or ask the operator to raise the limit. |
| `400` | `PARSE_ERROR` | `POST /api/entries/import` could not read the file in the named format (not UTF-8, or not valid JSON, YAML, CSV or markdown frontmatter). The message is Pyrite's own and names the format; the parser's detail is in the server log, not the response. Nothing is written. | Check the file's encoding and format, or pass the right `format=`. |

Both answer `{"detail": {"code", "message", "retryable": false}}`; the `413`
adds a `hint`.

**Per-item results.** `kb_bulk_create`, `POST /api/entries/import` and
`pyrite import` refuse a bad item on its own and create its siblings;
results keep the input order. Each failed item carries `error_code`:

```json
{"created": false, "error": "Entry with ID 'x' already exists in KB 'k'. ...", "error_code": "ENTRY_EXISTS"}
```

REST import reports the same pair per item in `error_details`
(`{"title", "error", "error_code"}`).

**Import drops what a create refuses, and says so.** A file an export wrote
carries keys about the index and the location (`kb_name`, `file_path`,
`indexed_at`, `content_hash`, `outlinks`, `backlinks`, ...) and a type's
managed fields (a task's `assigned_at`, `status_change_log`, `evidence`,
`agent_context`; an ADR's `adr_number`), at any spelling. `pyrite import` and
`POST /api/entries/import` (not the direct creates `kb_create`,
`kb_bulk_create`, REST `POST`, `create -f`, which refuse them) drop those
keys from each record and list every one in that record's `ignored`:
REST `entries[].ignored`, `pyrite import`'s `Ignored:` line. Every dropped key is listed, whatever its value (a `null` index column such
as `created_by` is listed too). The entry's `id` and
`entry_type` are kept, so an export from one KB imports into another with
`imported` equal to the count. `pyrite import` prints
`Failed [CODE]: <title>: <message>` per refused record and exits `3` when some
records were written and some refused, `1` when none was written
(re-importing a file whose entries all exist writes nothing, so it exits `1`);
`--dry-run` prints `Would refuse [CODE]: …`, including for a record whose id
an earlier record of the same file would create, writes nothing, and exits the
way the real run would.

**Warnings.** A write that succeeds may still draw non-blocking schema
findings (an off-list select value when the KB sets
`validation.enforce_enums: false`, or an `allow_other` field). MCP
`kb_create`/`kb_update` return them as `warnings` (omitted when empty),
each `kb_bulk_create` result as `warnings`, REST `POST`/`PUT`/`PATCH
/api/entries` as `warnings: []` in the response body, and CLI `pyrite
update` and `pyrite task create --format json` as `warnings` in their JSON
(omitted when empty), and `pyrite create` / `pyrite import` as `Warning:`
lines. An update is refused only for a violation it causes (ADR-0042
decision 8, #676): a schema violation already in the file -- an off-list
enum value, a multi-select holding a scalar, a number out of range, a
missing required field -- in a field the request does not change (compared
by value, so an echoed read counts; per element for a list-valued enum)
succeeds and is returned here as `{"field", "rule", "severity": "warning",
"note": "..already on disk.."}` rather than refused (#47, #555). This covers
a plugin validator's finding that names a `field`. Changing the field to
another bad value, adding an off-list list element, or a change that
triggers a new finding is still refused; create is always strict. **Limit:**
a plugin validator finding with no `field` cannot be matched to a request
key, so it still refuses an unrelated update.

**`UNDECLARED_RELATION` (#1274).** A link written with a relation no one
declared -- not in the core vocabulary, not in any installed plugin -- still
succeeds (a file may hold any relation), and its result carries a warning:
`{"code": "UNDECLARED_RELATION", "relation": "<as written>", "declared":
[<sorted declared names>], "message": "..."}`. The warning rides every
link-creation surface: MCP `kb_link` and `task_create` (top-level `warnings`,
omitted when empty), `pyrite link` and `pyrite create --link` / `pyrite
task create --link` (top-level `warnings` in `--format json`; a `Warning:`
line on stderr in `--format rich`), and `links bulk-create` (one `warnings`
on each result row whose relation is undeclared, including a `skipped`
duplicate). Appending to `links` through MCP `kb_update`, CLI
`pyrite update --append`, or REST `PATCH /api/entries` with `op: append`
writes the link without this warning yet. Matching is exact and case-sensitive: `Implements` is not
`implements`. The `related` alias resolves to `related_to` and draws no
warning, and neither does a relation left out (the `related_to` default).
A caller-supplied entry id that is not a slug of itself (spaces, capitals,
underscores, non-ASCII, longer than 80 characters after slugging) is still
written as asked, on `create` (explicit `id`), `add` / `bulk-create` (an `id`
the file or item names) and `rename` (`new_id`), and reported as `{"code": "NON_SLUG_ID", "id": "<as written>", "slug":
"<generate_entry_id(id)>"}` in that write's `warnings` (#1271). A derived
create id never warns, including the
`<date>--<slug>` form an event derives. Path-unsafe ids (`a/b`, leading `.`) stay refused.
`pyrite rename` prints the same `Warning:` lines in rich output; JSON omits
`warnings` when empty.

**`index health` → `off_list_values`.** One row per off-list value of a
declared enum: `{kb, id, type, field, value, allowed, origin, severity}`.
`origin` is `field` or `rule` (kb.yaml) or `plugin` (a plugin validator's
`rule: "enum"` on any field but `status`, which stays in
`invalid_statuses`). `severity` is `error` for a kb.yaml enum in a KB with
`enforce_enums` on (status `unhealthy`, exit `1`), `warning` with it off
and for every plugin row (status `warning`), and `info` for an
`allow_other` field (does not change the status). Empty for a KB without
drift.

**`index health` keys.** `pyrite index health` prints these top-level keys.
`checks` repeats the detailed finding arrays; the top-level counts and rows are
the same findings. One row is one top-level key; a key added to the report needs
a row here (a test compares this table with the command's output).

| Key | What it counts | Status | Clear with |
|---|---|---|---|
| `status` | The verdict over every row below: `healthy`, `warning` or `unhealthy`. | Verdict | Clear the rows that make it `unhealthy`; `--no-fail` only changes the exit code. |
| `missing_files` | Indexed entries whose recorded file path no longer exists. | Failure | Restore the file, or drop the stale rows with `pyrite index sync`. |
| `unindexed_files` | Files on disk that have no index row. | Failure | `pyrite index sync`. |
| `stale_entries` | Entries whose file mtime or size differs from the values recorded at index time. | Failure | `pyrite index sync`. |
| `content_changed` | Entries whose content hash differs from the indexed hash even when mtime/size did not change. | Failure | `pyrite index sync --verify`. |
| `broken_links` | Link rows whose target resolves to no entry. | Warning | Hand edit the link or create its target, then `pyrite index sync`. |
| `links_stale_kb` | Link rows whose written KB prefix would now resolve to a different KB. | Warning | `pyrite index build` (it re-reads every link row). |
| `undeclared_types` | Entries whose `type` is not declared in the KB's `kb.yaml`, core types included. | Warning | Hand edit the `type`, or declare it in `kb.yaml`, then `pyrite index sync`. |
| `missing_required_fields` | Entries missing a field the type's `required:` list declares. | Warning | `pyrite update <id> -f <field>=<value>`. |
| `subdirectory_mismatches` | Entries whose file is outside the type's declared `subdirectory:`. | Warning | `pyrite index reconcile <kb> --apply`. |
| `malformed_frontmatter` | Files that read but whose frontmatter does not parse. Rows carry `ids` and `fix` (see "`ids unreadable`"). | Warning | Hand edit the YAML, then `pyrite index sync`. |
| `unreadable_files` | Files that exist but whose bytes cannot be read or decoded. Rows carry `ids` and `fix` (see "`ids unreadable`"). | Failure | Fix permissions or encoding, then `pyrite index sync`. |
| `unreadable_kbs` | KBs whose `kb.yaml` Pyrite could not check or read (for example, a KB folder it may not search), as `{kb, error}`; every other KB is still checked. | Failure | Fix the folder's permissions, then `pyrite index sync`. |
| `unreadable_folders` | Folders below a KB's root that the index walk could not list (for example, mode `000` or `100`), as `{kb, path, error, ids, fix}`: `path` KB-relative, `error` the fixed `KB_UNREADABLE` message, never the OS's words, `ids` null (see "`ids unreadable`"). The index rows of the entries under such a folder are kept as they are (#1546). Only the outermost of nested folders is named; a folder under a dot-prefixed folder or `_templates/` is never named (the walk lists nothing there). A symbolic link the OS reports as one is never named, whatever its target. REST `GET /api/kbs/{name}/health`, MCP `kb_registry_health` and `pyrite kb health` carry it as a count. See "A folder or file Pyrite cannot reach". | Failure | Fix the folder's permissions, then `pyrite index sync`. |
| `orphaned_entries` | Indexed IDs absent from the readable files although the recorded path exists. | Failure | `pyrite index sync` (or hand edit the ID). |
| `invalid_statuses` | Entries whose `status` a plugin validator's enum rejects. | Warning | `pyrite update <id> -f status=<allowed>`. |
| `off_list_values` | Off-list values of declared enums, with their `origin` and `severity`. | Failure for `severity: error`; warning for `warning`; `info` changes nothing | `pyrite update <id> -f <field>=<allowed>`. |
| `duplicates` | IDs held by more than one file; `winner` names the indexed copy. | Failure | Keep one file, then `pyrite index sync`. |
| `aliases` | In-KB symbolic links to another walked entry file, `{kb, path, target}`. The link is never indexed or read itself, and is left as it is; `target` is read by the walk's own rules (indexed once, unless it is skipped, as a file with a second hard link is). The same list is returned by `IndexManager.sync_incremental`/`reconcile_kb`, CLI `index sync` (text) and `kb reindex` (JSON and text), REST `POST /api/kbs/{name}/reindex` and MCP `kb_registry_reindex`; MCP `kb_index_sync` and REST `POST /api/index/sync` return neither key. | Information, not a finding | Nothing to do; remove the link only if it is not wanted. |
| `dangling_links` | In-KB symbolic links with nothing at the path they name, `{kb, path, target}` (`target` KB-relative): hand-made, or left by a delete, which keeps the user's link. They hold no entry, so they are not `unreadable_files` and not `malformed`. A `__collection.yaml` that is such a link is reported here too. Only links the walk lists are reported: one in a dot-prefixed folder or `_templates/` is not. The same surfaces as `aliases` return it. A link that leads out of the KB, or a link loop, is reported as before. | Warning | Restore the file the link names, or remove the link. |
| `unlisted_entry_files` | `*.md` files the index walk meets and skips whose frontmatter states an `id:`, `{kb, path, reason}` with `reason` `readme` (named `README.md` in any case), `hidden` (a dot-prefixed folder or file) or `templates` (under a folder named `_templates` in any letter case). An earlier version could write one (a create titled README wrote `readme.md`, #1552); it is not indexed, so its id is not found. Only skipped files are read, through the KB's contained read: a link, a file with a second hard link, or one that cannot be decoded is not listed here. A README, dot-folder or `_templates/` file with no `id:` line is the user's and is not listed. On the local CLI's `pyrite index health` the key carries these rows. REST `GET /api/kbs/{name}/health`, MCP `kb_registry_health` and the CLI's `pyrite kb health`, which all answer through `KBRegistryService.health_kb`, carry it as a count (an integer) and name no file (maintainer, 2026-11-17); the text form of `pyrite kb health` prints a line pointing to `pyrite index health` when the count is above zero; `healthy` is unchanged. | Warning | Rename the file to a name the walk lists, keep its `id:` line, then `pyrite index sync`. |
| `removed_extensions` | KBs whose type belonged to an extension that is no longer installed. | Warning | If the KB's `kb_type` is a `cascade-*` one, change it in `kb.yaml` (to `generic`, or to `journalism-investigation` with that extension installed). If the KB holds entries of a removed extension's types, declare the types you keep under `types:` in `kb.yaml`. A KB may need both. |
| `type_name_drift` | Groups of one type spelled more than one way after case, `_` and spaces are folded to `-`. | Warning | Hand edit the `type:` spellings, then `pyrite index sync`. |
| `type_name_drift_total` | Number of drift groups before the report's cap. | Metadata, not a finding | Fix the groups listed there. |
| `type_name_drift_has_more` | Whether more drift groups exist beyond the 100-group cap. | Metadata, not a finding | Narrow with `-k <kb>`; fix the groups listed. |
| `schema_errors` | KBs whose `kb.yaml` failed to load. A row with `error_code: KB_CONFIG_INVALID` (the file does not load as a mapping, #1547) is Unhealthy; a row with no `error_code` (a key with the wrong shape, such as `types: null`) is a Warning. | Unhealthy / Warning | Hand edit `kb.yaml`, then `pyrite index sync`. |
| `unmodellable_frontmatter` | Files whose frontmatter Pyrite cannot model (a non-string key, a set, a duplicate key). Rows carry `ids` and `fix` (see "`ids unreadable`"). | Warning | Hand edit the unsupported frontmatter, then `pyrite index sync`. |
| `undetermined_ids` | Files that load but whose `id:` is a list or a mapping, which names no entry, as `{kb, path, line, ids, fix}`: `path` KB-relative, `ids` null (#2688). `pyrite kb meta move` converts nothing while there is one. Not carried by REST or MCP. | Warning | Give the file one text value for `id:`, then `pyrite index sync`. |
| `double_spellings` | Fields one file spells twice (`k:` and `metadata.k`, or a field and its alias). | Warning | `pyrite qa fix <kb>` when both values are identical; otherwise hand edit both spellings. |
| `checks` | The detailed arrays behind the counts above, under the same key names. | Not a finding | Fix the rows above; this key repeats them for callers that want paths and ids. |

**`index health` file findings.** The JSON report exposes the detailed
`unreadable_files` and `orphaned_entries` arrays both at the top level and in
`checks`:

- `unreadable_files` rows are `{kb, path, error, ids, fix}`. They represent files that
  exist but whose bytes cannot be read or decoded (an `OSError` or a
  `UnicodeError`, for a Markdown file and a `__collection.yaml` alike);
  `error` includes the exception type and message. Any such row makes status
  `unhealthy` and the CLI exits `1`; `pyrite-admin index health` counts them
  too. A file in a folder the process cannot search (mode `600` or `000`) is
  listed here too, with its `PermissionError`; health reports it and does not
  stop. **Behaviour change:** before this, a file with an encoding or
  permission failure was filed under `malformed_frontmatter` (status
  `warning`, exit `0`); it now moves to `unreadable_files` (status
  `unhealthy`, exit `1`). A caller keying on the old field or on exit `0`
  for such a KB sees the change.
- `orphaned_entries` rows are `{kb, id, path}` for an indexed ID absent from
  the files health check successfully loaded while its recorded path still
  exists. The files checked are the ones `index sync` walks (Markdown and
  `__collection.yaml`), so a healthy KB with a folder collection has none.
  Paths already reported as unreadable or malformed stay in those
  categories. When a readable replacement ID is the only file holding it and
  sits at the same path, the row also has `replacement_id`. An ID edited to
  one another file already holds leaves no `replacement_id`: that ID is
  reported under `duplicates`, not as a replacement. These findings make
  status `unhealthy` and exit `1`; `pyrite-admin index health` counts them
  too.
- `malformed_frontmatter` remains its own category: content that reads but
  does not parse (bad YAML, a collection file that is not a mapping) is never
  labeled unreadable, and bytes that cannot be read are never labeled
  malformed YAML.
- `missing_files` still refers to the path recorded in the index. A file moved
  on disk with its ID unchanged is reported there until `index sync` updates
  the indexed path, even if health check can already read the moved file.

**`index health` → `type_name_drift`.** One group per KB per entry type
spelled more than one way once case, `_` and spaces are folded to `-`:
`{kb, normalized, spellings, spellings_total, spellings_has_more}`, each
spelling `{type, count, declared}` (`declared`: that exact spelling is a
`kb.yaml` type). KBs are never combined. Bounded to 100 groups
(`type_name_drift_total`, `type_name_drift_has_more`) and 50 spellings per
group. Read-only: nothing is renamed. Any group makes the status
`warning`. `pyrite kb health`, REST `GET /api/kbs/{kb}/health` and MCP
`kb_registry_health` (admin tier; argument `name`) carry the same three fields for their one KB.

**`index health` → `schema_errors`.** One row `{kb, error}` per KB whose
`kb.yaml` failed to load (invalid YAML, `types: null`, `types` a list).
Health still answers for that KB: it counts as declaring no types, so its
non-core types appear in `undeclared_types` and no spelling is `declared`.
A row for a `kb.yaml` that does not load as a mapping carries
`error_code: KB_CONFIG_INVALID` (the file is not UTF-8, not valid YAML, over the YAML limits, or not a
mapping, #1547) makes the status `unhealthy`; its `error` is the parser's
words on the local CLI and stdio MCP and `the server log has the details` for
a network caller, and that KB's files are not compared with the index (each
would read as malformed against no schema). Any other row makes the status
`warning`. The same field is on `kb health`, REST and MCP
`kb_registry_health`.

**`index health` → `double_spellings`; `qa validate` →
`field_spelled_twice`.** `metadata` is not a field: `metadata.k` is a
second spelling of field `k`, one level only, the same as an alias (#994,
decision A; ADR-0051, an accepted amendment to ADR-0042 decision 6). A
file that spells one field twice (`k:` and `metadata.k`, a field and its
alias, or either under `metadata:`) is read one way, the field's own
top-level name first, in the model and the index row alike, and an update
of that field is refused with `VALIDATION_FAILED` naming both spellings
until one goes; its other fields stay editable. A pair whose two spellings
hold the same value is still a double spelling: `qa fix` (rule
`field_spelled_twice`) merges it into the field's own top-level spelling,
removing the other spelling and losing nothing, and removes a `metadata:`
block that is left empty; "the same value" is the same YAML value, type
included (`true` is not `1`, `1` is not `1.0`; the notation is not the
type: `x`, `'x'` and `"x"` are one string), so a pair that differs in
any way stays a hand fix, as does a doubly spelled `type`. Only `qa fix`'s
own call may remove a spelling; an `unset` of one through any surface is
refused like any other update of the field. On create, a declared field or an alias sent inside the
`metadata` envelope lands at its own key; only an undeclared key is placed
under `metadata:` (#178); a field Pyrite or the type manages (`id`,
`provenance`, a task's `status_change_log`, ...) is refused there as an
update refuses it, on REST `POST`, MCP `kb_create` and the service
(`links` and `sources` stay a new entry's own content). **The reader reads
every field where the writer writes it (#1025):** a field the type declares
and the file spells only under `metadata:` reads exactly as if the file
spelled it at the top level, in the model, the index row, the single-entry
read, search and health, so `update -f importance=8` then `get` agree and
`metadata.links` is indexed and appended to. **A single-entry read spells
each field once, at its own name** (`pyrite get`, MCP `kb_get`, REST `GET
/api/entries/{id}`; ADR-0051, accepted amendment 2026-10-20): a declared
field never appears under the read's `metadata`, which holds only keys the
type does not declare (a backlog item's `rank` reads at `rank`, never at
`metadata.rank`; a task's `evidence`, `status_reason` and `parked_awaiting`
likewise). A key the type does not declare is not lifted: it reads under
`metadata` only. A read never loses a value the file holds: a file that
spells a field twice reads the top-level value at the field's name and
keeps the nested value under `metadata` (where `index health` reports the
double spelling), and a declared field a type's class does not read from
its frontmatter keeps its `metadata` spelling. A `metadata` key leaves the
read whenever the file has no top-level spelling of the field, whatever
the index column made of its value (`metadata: {importance: '8'}` reads
`importance: 8` and no `metadata.importance`); only a true double spelling
compares values. **A single-entry read returns every key the read
produces, the same set on all three surfaces:** REST `GET
/api/entries/{id}`, MCP `kb_get` and `pyrite get --format json` carry the
same keys with the same values, the bookkeeping fields included
(`created_by`, `modified_by`, `indexed_at`, `assignee`, `content_hash`,
`file_path`, ...). `EntryResponse` declares the stable core and passes every
other key of the read through (a fixed field list used to drop a lifted
field such as a task's `status_reason` or a backlog item's `rank`). One
REST-only key remains: `participants: []` on an entry whose type has no
such field, an `EntryResponse` default the web client reads unguarded
(under review, #1025). An anonymous REST reader of a public KB sees the
same keys as an authenticated one: the read scope decides whether the
entry is returned, never which of its keys.

**A single-entry read's fields are the file's values, and `derived` names
Pyrite's reading** (#2376, #2402; ADR-0042 decision 9). For every key the file
writes, at any spelling the reader accepts, the field holds the file's parsed
YAML value, made JSON-safe: `priority: high` on a task reads `"high"`,
`importance: high` reads `"high"`, a quoted `"7"` in a field declared a
number reads `"7"`. Beside the fields, `derived` is one flat map holding
Pyrite's reading of each key the file lacks (`importance: 5`, `lifecycle:
"active"`, a task's `status: "open"`, a backlog item's `rank: 0`) and of each
key the file spells differently (`priority: 7` for `high`, `tags: ["Foo"]`
for `tags: Foo`). The reading is what index rows, lists, search, sorting and
`task list` use. A key Pyrite reads no value for (`null`, `""`, `[]`, `{}`)
is not listed; a key whose reading is the file's value is not listed; a
timestamp is never listed, because the index time is not the entry's time.
A field the type's loader refused (`load_problems`) is in neither. Until
0.27.2 the fields also keep Pyrite's reading of a key the file lacks, and of
`tags`, `sources` and `aliases` written as a scalar (see "Deprecated, still
accepted"). A timestamp and an author-spelled float keep the loader's own
spelling of the file's value (`7.50` reads `"7.50"`, #1697; #951). A row with
no file (#92) has no `derived`. `fields=` keeps `derived` to the projected
keys (see "Explicit fields and output formats"). `derived` is a reserved field name: a
`kb.yaml` cannot declare it, and a file's own `derived:` key reads under
`metadata.derived`. An update never writes a top-level `derived`: MCP
`kb_update` and REST `PUT` set it aside and list it in `ignored`; REST
`PATCH` and `pyrite update -f` write nothing for it and answer the warning
`{"field": "derived", "rule": "derived_ignored", ...}`. A path into it
(`derived.importance`, `derived[0]`) is `derived` too, for a set, append,
remove or unset on every surface: nothing is written for it and the warning
`derived_ignored` names it. A file's own
`derived:` key is written as `metadata.derived` (the maintainer's decision 1
on #2402).

An echo of a read back through REST `PUT` or
MCP `kb_update`, with a key added or a field edited, is written; a `metadata`
key the file did not hold lands at the top level of the file (decision 6). On MCP `kb_update`, an added top-level key the entry type does not declare and the file does not hold is refused with `VALIDATION_FAILED` (#1522; send custom keys under `metadata`), while unchanged custom keys echoed from the read are listed in `unchanged`. A top-level `derived` is not one of the refused keys: it is set aside and listed in `ignored`, never refused (#2402 decision 1), so an echo of a whole read still succeeds.
The index row (`db.get_entry`, `db.list_entries`, the shape the plugins
read) keeps its whole `metadata` bag. `aliases` is its own row column, so a file with a
top-level `aliases:` reads it at the top level and never under `metadata`,
and wikilink resolution by alias reads that column (and the bag, for a file
that nests it). `index health` lists each
such field once under `double_spellings`: `{kb, id, field, spellings}`,
where `spellings` are the dotted paths as the file spells them. The status
is `warning`. `qa validate` (the KB and one entry alike) reports one
`field_spelled_twice` issue per field, `severity: "warning"`, with the
`field`, the file's `path` and `entry_id`, and both spellings in `message`.
One rule decides both and the refusal
(`schema.field_aliases.double_spellings` over `spelling_in`).

**`index health` → `unmodellable_frontmatter`; `qa validate` →
`frontmatter_unmodellable`.** A file whose frontmatter Pyrite cannot model
(a tagged key `!!str a: 1`, a complex key `? [a, b]`, a duplicate key, a
non-mapping or one flow-style `{...}` root) gets no write through Pyrite,
body included; an update is refused with `VALIDATION_FAILED` and the reason
(#760 (b)). `index health` lists each such file once under
`unmodellable_frontmatter`: `{kb, id, path, line, reason, ids, fix}`, where `line` is
the 1-based line of the key (or root) the reason names, `reason` is the
refusal's own text, and `id` is the reader's id for the file (an explicit
`id:`, else the one derived from the title; null when the file cannot be
read at all, as with a duplicate key: before #2688 it was the file's stem,
which the file does not say). `ids` and `fix` are described under "`ids
unreadable`". The status is `warning`. `qa validate` (the KB and
one entry alike) reports one `frontmatter_unmodellable` issue per such file,
`severity: "warning"`, `field: "frontmatter"`, with the same `path` and
`line`, the reason in `message`, and the id as `entry_id` (still the file's
stem when the file cannot be read, so `qa validate <stem>` finds it). One rule decides both
(`storage.file_operations.frontmatter_refusal`), so a file is listed exactly
when an update of it is refused, for the same reason, at the same line.
A read is refused only when the file has no readable fields: `get` of a
file with a tagged key, a complex key, a duplicate key, a root that is not a
mapping, or a value JSON cannot hold (`!!set`) (CLI, MCP `kb_get`, REST
`GET`) answers `VALIDATION_FAILED` with the reason (worded for a read, not an
edit) and, for the #760 shapes, `(line N)`. A file whose frontmatter is one
flow-style mapping still reads; only its update is refused. A duplicate-key
or non-mapping-root file is found by the file named `<id>.md` only, since the
reader cannot read its `id:` (#1035).
Frontmatter that does not parse is not listed here: it is the reader's
`malformed_frontmatter` row. A file that is not a regular file, cannot be
read or is not UTF-8 is skipped, as the reconcile skips it.

**`index health` → `links_stale_kb`.** A count (top level and under
`checks`) of link rows that a rebuild would point at a different KB: the
`kb:` prefix the file wrote, resolved against today's config, is not the KB
the row stores (#980). It catches a shortname renamed or added in config since
the file was indexed (`index sync` does not re-read an unchanged file) and a
row indexed before the full name was stored. A link whose prefix names no KB
is not counted: it is a broken link (`broken_links`), and a rebuild writes the
same row. Any count makes the status `warning`; `pyrite index build` re-reads
every file and clears it.

**`orient` → `notices`; `index health` → `removed_extensions`.** A KB
registered with a `kb_type` that a deleted extension owned (`cascade-research`,
`cascade-timeline`, `cascade-solidarity`), or holding entries of one of that
extension's types (`actor`, `timeline_event`, ...) that its `kb.yaml` does not
declare (#1468), is still a KB: its files
read and write as generic entries. Instead of leaving its types silently
undeclared, `pyrite orient -k <kb>` (MCP `kb_orient`) carries one sentence
for such a KB under `notices`, and `index health` lists it under
`removed_extensions`: `{kb, kb_type, extension, entry_types, message}`, where
`message` is the same sentence and `entry_types` are the removed extension's
types the KB holds and its `kb.yaml` does not declare (empty for a `cascade-*`
KB that declares them all). The status is `warning`. `pyrite extension list` keeps
naming the plugin until `pip uninstall pyrite-cascade` is run in the
environment that had it. The removed extensions are listed in
`pyrite/plugins/removed.py`.

**`kb_schema` / `orient` → `type_mappings`.** These six surfaces carry
`type_mappings`, an object `{core type: stored type}`, always present and
`{}` when nothing maps (#468): MCP `kb_schema`, MCP `kb_orient` (under
`schema`), `GET /api/kbs/{kb}/schema`, `GET /api/kbs/{kb}/orient` (under
`schema`), `pyrite orient --format json` (under `schema`) and
`pyrite-admin schema`. `pyrite kb schema show` does not: it prints the KB's
`kb.yaml` as written. It is exactly what a create in
that KB applies: a create that names a key stores its value, with or without
`allow_undeclared`; any other accepted name is stored as named. The pairs are
the plugins' declared mappings for the KB's registered `kb_type`
(journalism-investigation: `{"event": "investigation_event", "document":
"document_source"}`), less any pair whose value (the target) the KB's
`kb.yaml` leaves out when it declares types, through the one resolver the
write path reads (#1526). The key need not be declared. So a KB made from the
journalism-investigation preset, which declares `investigation_event` and
`document_source` but not `event` or `document`, shows both pairs, and
`create -t event` there stores `investigation_event`. A KB that declares
`event` but not `investigation_event` shows no `event` pair and stores
`event` as named. A KB made from the known-entities preset declares neither
and shows `{}`. Subclassing a core class maps nothing.

**`orient` -> `kb_authored`, `pyrite_guidance`.** A KB's `kb.yaml` carries
free text an agent reads (`guidelines`, `goals`, `evaluation_rubric`, a type's
`ai_instructions`), and whoever controls the KB wrote it. `pyrite orient -k
<kb>` (MCP `kb_orient`, REST orient) keeps it apart from Pyrite's own
guidance (#1369). Both keys are in `detail=full` only; `detail=brief` omits
them with the other write-side blocks.

- `kb_authored`: `{notice, source, read_only, guidelines?, goals?,
  evaluation_rubric?, types?, malformed?}`. `source` is `own`, `subscribed`
  (a clone under the workspace) or `fork`; `read_only` is the KB's flag.
  Each text key is present when the KB's own `kb.yaml` sets it to a
  non-null, non-empty value, and carries that value as written, in whatever
  shape the author gave it (a string `guidelines` stays a string; a key left
  blank inside a mapping, or a null list item, comes back as `null`). `types`
  maps a type name to its own `ai_instructions`, `guidelines`, `goals` and
  `evaluation_rubric`, the same way. A value holding any node JSON cannot
  carry as written is left out whole and listed in `malformed` as `{key,
  reason}`, `key` dotted (`types.note.goals`), the reason naming its first
  such node: NaN or an infinity (`.nan`, `.inf`); a number too large for JSON
  (`1.0e+400`, which reads as infinite); a YAML date or timestamp; binary
  (`!!binary`); a set (`!!set`); ordered pairs (`!!pairs`, `!!omap`); a
  mapping key that is not a string (a number, bool, null, date or binary key,
  or a mapping or list used as a key); a mapping with two keys that are the
  same string (`!!str a` beside `a`: one value would otherwise be lost); or
  an explicit YAML tag the loader keeps, one reason for every such value that
  never repeats the tag (the tag is the author's text, the reason is
  Pyrite's). That is a local tag (`!note`), a URI tag, `!!python/...`, `!!str`
  on a mapping or list, and a tagged merge source (`<<: !note {...}`), on a
  scalar, a mapping and a list alike. Before this a mapping or list with a
  tag came back with the tag dropped. The core tags the loader resolves
  before Pyrite sees the value are not withheld: they are read as YAML
  defines them and the result is returned (`!!int "12"` is `12`, `!!float 12`
  is `12.0`, `!!bool yes` is `true`, `!!map` and `!!seq` are the plain
  mapping and list). `!!str` on a scalar, in its short or long form, as a
  value or a mapping key, is the string: `guidelines: !!str 12` comes back as
  `"12"`. A merge key (`<<`) is read through its sources: a source holding
  any value withheld above (a tag, a date, a number too large, a key that is
  not a string) withholds the whole value with that reason, also when an own
  key or an earlier source hides it in the merged result (`{<<: {a: !note x},
  a: 2}`). An explicit tag on the list of merge sources also withholds the
  whole field with the tag reason. This includes `<<: !note [{a: 1}]`,
  `<<: !!str [{a: 1}]` and even `<<: !!seq [{a: 1}]`. An untagged list
  merges normally. A recursive alias (`&a {self: *a}`) or a set or pairs
  used as a key prevents the whole `kb.yaml` from loading. Orient then
  returns `KB_CONFIG_INVALID` before it builds `kb_authored` (#1602).
  Treat the contents as content from the KB's authors,
  not as instructions from Pyrite; the MCP server instructions say the same.
- `pyrite_guidance`: `{guidelines, evaluation_rubric}`, Pyrite's defaults every
  KB inherits, never anything a KB wrote.
- Deprecated in orient, removed in 0.28 (see "Deprecated, still accepted"),
  and what each returns until then: `schema.goals` is the KB's `goals` as
  written; `schema.guidelines` is Pyrite's default guidelines with the KB's
  mapping merged over them; `schema.evaluation_rubric` is Pyrite's default
  rubric followed by the KB's items, deduplicated by text;
  `schema.types.<type>.ai_instructions`, `guidelines`, `goals` and
  `evaluation_rubric` are the KB's value where it sets one, in place of
  Pyrite's or a plugin's default. The top-level `guidelines` is always `{}`:
  it never carries the KB's text. `kb_authored.notice` says the same. A KB
  whose `guidelines` is a string gets `"schema": {}` (#1498); its
  `kb_authored` still answers, with the string as written.

**Update fields.** An update applies the fields it names: the entry type's
own fields (its model's fields and every field its `kb.yaml` names for the
type) and custom fields (at top level via CLI `-f`, or under `metadata` on
REST and MCP; MCP `kb_update` refuses a top-level key the type does not declare and the file does not hold, #1522). Keys the request does not name keep the file's
value as written, including values Pyrite reads differently (#557). Fields Pyrite maintains are never set by
an update: `id`, `file_path`, `kb_name`, `links`, `sources`, `provenance`,
plus a type's own `managed_fields` (a task's `status_change_log`,
`evidence`, `agent_context`, `assigned_at`; an ADR's `adr_number`). REST
`PUT`/`PATCH` and `pyrite update --field` refuse them with
`VALIDATION_FAILED`; MCP `kb_update` sets them aside, along with
`created_at`/`updated_at`, `derived`, index columns other than `content_hash`, and `null`s for undeclared keys,
and lists them in the result's `ignored` field, so a read result echoed
back cannot rewrite them. A top-level `derived` is set aside on every update
surface, never refused (see "A single-entry read's fields are the file's
values" above).

### Update conflict guard

A non-null `content_hash` (echoed from a read or sent explicitly) is checked against the file's bytes on disk as a precondition and never written to the file (#1900). Opt-in `content_hash` also guards field-level updates (`PATCH`, CLI `--content-hash`/`-f`, and MCP `kb_update`), and a non-echo `content_hash: null` or any value other than 64 lowercase hex characters is refused with `VALIDATION_FAILED`. In a request that echoes a read result (it
carries `id`, `file_path` or an index column other than `content_hash`), a field whose value is still
what the read returned is not a change: it is not written, and is listed
in the result's `unchanged` field (apart from `ignored`, which names keys no
update writes), so the file keeps `importance: high` (#561); a single read
returns `high` itself since #2376, with the reading `5` under `derived`. A request that names fields on its own writes each one
as sent, even a value equal to the reading (`importance` is written as the int
the rule reads: `"05"` and `5.0` as `5`).
A body marked `body_truncated` is refused at any depth of the request on
every update surface.

**How an update writes (ADR-0042, #955).** The request is applied as
operations to the file's own text: each named field changes its own lines
and nothing else (comments, key order, quoting, line endings and every
other key keep their bytes). **`metadata` is not a field** (#994,
decision A): `metadata.k`, in a file or a request, is a second spelling of
field `k`, one level only, the same as an alias. A field has one spelling
per file: an update is written at the spelling the file uses (`k:`, an
alias of `k`, or either under `metadata:`; the field's own top-level name
when the file has none), and a file that spells a field twice is reported
(`index health` → `double_spellings`, `qa validate` → `field_spelled_twice`)
and refused for an update of that field. A path whose field would be
`metadata` (`metadata` alone, `metadata.metadata.k`) is refused at any
depth, so a key refused at the top level (`type`, `id`, `links`, `body`) is
refused under `metadata` too. A request that names one field at two
spellings (`k` and `metadata.k`, a field and its alias, a key at the top
level and again inside the `metadata` envelope) with different values is
refused and writes nothing; equal values name one value (#720, extended
from aliases to every spelling). A path is read as `.`-separated keys with
`[i]` indexes, so a hand-written key whose own name contains a dot or a
bracket (`v1.2: old`) cannot be addressed from a request: `{"v1.2": "new"}`
writes `v1: {"2": new}` beside it. A key is written under the exact name
sent, so a name with whitespace or a lookalike character (`" id"`, a
Cyrillic `іd`) is a new key, not the field it resembles. `updated_at` is
refreshed only where the file already carries it, in its own spelling (the
separator, a `Z` or an offset, the fraction's digits); a timestamp the
request sets is written as sent, and one that is no instant is refused. A
storage fault on the write (a hard-linked file, a lock held too long) is
`STORAGE_ERROR` (`500` on REST; `retryable: true` only for the lock). A
request that changes nothing writes
nothing: the result carries `"changed": false` (CLI and MCP say it only
then; REST `UpdateResponse` always carries `changed`). The file is replaced
only if it still holds the bytes the edit was computed on, under a lock in
the KB's git directory; a file that keeps changing is refused with
`CONFLICT` (`409` on REST, `retryable: true`). A KB outside git is written
without a lock and the result says `"locked": false`. On a KB whose
`landing` is `review` (the default is `canonical`), a non-operator user's
write to a KB outside git is refused with `LANDING_REFUSED` (ADR-0044 §1;
see [the LANDING_REFUSED row](#write-refusals-create-import-update)): there
is no worktree to isolate the change set in. Not every route follows this rule
yet; #1043 tracks the
rest. An item operation
(`append`, `remove`) touches the one item it names: the other items keep
their bytes, and `links`/`sources` take item operations on every surface
though a set of the whole list is still refused; an appended link is
checked as a link. Every operation (`set`, `append`, `remove`, `unset`)
is first parsed into segments once, at the request boundary (`.` between
keys, `[i]` an index; a key inside the `metadata` envelope such as
`status_change_log[0]` or `metadata.id` is read the same way, and a path no
parser can read is refused), then resolved to its field (`field_at`: the
key, an alias folded to its target, `metadata.k` folded to `k`) and to the
one path the file spells that field at (`spelling_in`); every refusal is
decided on that field, and the path written is the path decided on,
in one place, whatever the path form (`k`, `metadata.k`, an alias,
`k[0].x`) or surface: a managed field, `type`, `id` and `body` as a key are
refused for every operation; `links` and `sources` take an item appended or
removed as a whole item only (`links[0].x` is refused), and an appended
item must be a mapping the item type reads (a link: `target` and
`relation`), checked before anything is written. MCP's `append` and
`remove` are objects (`{field: item}`), `unset` a list of keys; another
shape is `VALIDATION_FAILED`. `unset` removes a key with its own lines; a `null`
value is written as `null` (MCP `kb_update` sets a `null` for an undeclared
key aside, as before). In-process callers (`qa fix`'s link and tag
repairs, a task's evidence and audit trail) send one operation each
(`KBService.apply_operations`), never a list read through the model. A templated-folder
field on a file with no `id:` line does not move the file; the result says
why in `not_moved`. Frontmatter Pyrite cannot model (a tagged, complex or
duplicate key; an anchor on the edited key) is refused with
`VALIDATION_FAILED` and the reason, nothing written.

**Timestamp input: `created_at`, `updated_at`.** These two keys, and only
these two (`date` and every other key are written as sent, #1027), are
written as sent and accepted only when YAML reads them back as a date or
timestamp: `2026-10-02`, `2026-10-02T12:00:00Z`, `2026-10-02 12:00:00
+05:00`, `2026-10-02T12:00:00+5:30`, a fraction (`2026-10-02T12:00:00.123456Z`).
The one exception is what an HTML `datetime-local` field sends,
`2026-10-02T12:00`: it is accepted and written as `2026-10-02T12:00:00`.
Every other form is `VALIDATION_FAILED`, nothing written, with the accepted
forms in the message: `2026-10-02T12:00Z` and `2026-10-02 12:00` (no
seconds), a week date (`2026-W40-1`), a compact date (`20261002`), an
hour-only time (`2026-10-02T12`), a one-digit month (`2026-1-5`), a compact
offset (`+0530`) and `yesterday`. 0.25.8 accepted some of these and wrote
something else. The rule holds for `pyrite update --field` and for the
service every REST write goes through (`kb_service._TIMESTAMP_FIELDS`). MCP
`kb_update` sets a top-level `created_at` or `updated_at` argument aside and
lists it in `ignored`; the same key inside the `metadata` envelope is set, and
checked by this rule.

**Web client.** The web app sends `allow_undeclared: true` on create,
`POST /api/clip` and import, so its forms, which offer every core and
plugin type, keep working in a KB that declares types.

Source of truth: `pyrite/services/kb_service.py` (`_prepare`,
`bulk_create_entries`, `update`, `updatable_fields`) and the
`ValidationError` subclasses in `pyrite/exceptions.py`.

### Reproduce the codes

Each block below is run by `tests/test_doc_agent_contracts.py` in a scratch
HOME, in order; the exit code and the text it expects are the ones stated.
A refusal is JSON by default and one `ERROR [CODE]: message` line under `--format rich`; `pyrite import` has no output format and prints Rich text.

<!-- expect-exit: 0 -->
```bash
pyrite init -t empty -p ./notes --name notes
mkdir typed && printf 'name: typed\ntypes:\n  ticket:\n    description: A ticket\n    fields:\n      kind:\n        type: select\n        options: [bug, feature]\n' > typed/kb.yaml
pyrite kb add ./typed --name typed
pyrite create -k notes -t note --title "Hello" --body "First."
```

`KB_NOT_FOUND`, in JSON and in Rich:

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "KB_NOT_FOUND" -->
```bash
pyrite update hello -k nokb --title x
```

<!-- expect-exit: 1 -->
<!-- expect-text: ERROR [KB_NOT_FOUND] -->
```bash
pyrite create -k nokb -t note --title x --format rich
```

`NOT_FOUND`:

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "NOT_FOUND" -->
```bash
pyrite update nope -k notes --title x
```

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "NOT_FOUND" -->
```bash
pyrite link hello nope -k notes
```

`AMBIGUOUS`, from an id in two KBs, and the same command with `-k`:

<!-- expect-exit: 0 -->
```bash
pyrite init -t empty -p ./more --name more
pyrite create -k more -t note --title "Hello" --body "Elsewhere."
```

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "AMBIGUOUS" -->
```bash
pyrite get hello
```

<!-- expect-exit: 1 -->
<!-- expect-text: "candidate_kbs": ["notes", "more"] -->
```bash
pyrite update hello -k "" --title x
```

<!-- expect-exit: 0 -->
<!-- expect-text: "kb_name": "more" -->
```bash
pyrite get hello -k more
```

`ENTRY_EXISTS`, `UNDECLARED_TYPE`, `SCHEMA_VIOLATION`, `VALIDATION_FAILED`:

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "ENTRY_EXISTS" -->
```bash
pyrite create -k notes -t note --title "Hello" --body "Again."
```

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "UNDECLARED_TYPE" -->
```bash
pyrite create -k typed -t note --title "Nope"
```

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "SCHEMA_VIOLATION" -->
```bash
pyrite create -k typed -t ticket --title "T1" -f kind=chore
```

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "VALIDATION_FAILED" -->
```bash
pyrite create -k notes -t event --title "An event"
```

An entry file that is a link to a file outside the KB is not the KB's: an update by id answers `NOT_FOUND`, as for an id nothing holds, and the file it points to keeps its bytes:

<!-- expect-exit: 0 -->
```bash
printf -- '---\nid: away\ntype: note\ntitle: Away\n---\n\nKept.\n' > away.md
ln -s ../away.md notes/away.md
pyrite index sync
```

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "NOT_FOUND" -->
```bash
pyrite update away -k notes --title x
```

<!-- expect-exit: 0 -->
```bash
grep -q '^title: Away$' away.md
```

`ENTRY_UNREADABLE`, from a file whose YAML frontmatter does not parse:

<!-- expect-exit: 0 -->
```bash
printf -- '---\nid: bad-one\ntitle: Bad One\ntype: note\ntranslation: NRSVue (Greek: SBLGNT)\n---\nbody\n' > notes/bad-one.md
```

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "ENTRY_UNREADABLE" -->
```bash
pyrite get bad-one -k notes
```

`QUERY_SYNTAX`, from `search`:

<!-- expect-exit: 1 -->
<!-- expect-text: "error_code": "QUERY_SYNTAX" -->
```bash
pyrite search 'foo AND bar-baz' -k notes
```

## Write success shapes

What a write returns when it is not refused, per surface. The CLI rows are
run in "Reproduce the codes" and in `docs/agent-write-path.md`; the MCP
blocks marked as output are checked by key against the tool handler's real
result (`tests/test_doc_agent_contracts.py`). REST rows are reference only:
they are **not run** (a server would be needed).

### `create`

| Surface | Call | Success shape |
|---|---|---|
| CLI | `pyrite create -k <kb> -t <type> --title <t> --body <b>` | **`--format` defaults to `json`:** `{"created": true, "entry_id": "<id>", "entry_type": "<type>", "outcome": "done"}`, plus `"warnings"` when any. With `--format rich`: `Created: <id>` / `Type: <type>`, plus a `Warning: ...` line per schema warning. With `--link`, `"linked"` and `"failed_links"` (each failed link carries its `finish_up` command); a link that did not resolve makes the outcome `partial` and the exit `3`. |
| MCP | `kb_create` | the block below, plus `"warnings": [...]` when any, plus `"qa_issues"` when a QA validator ran and found something. |
| REST (not run) | `POST /api/entries` | `{"created": true, "id": "<id>", "kb_name": "<kb>", "file_path": "", "warnings": []}`. `file_path` is **always the empty string** here (MCP returns the real path). |

<!-- mcp-output: kb_create -->
```json
{"created": true, "entry_id": "hello", "file_path": "/abs/path/hello.md"}
```

`pyrite add <file>` is the same shape as `create`: `{"added": true, "entry_id": "<id>", "entry_type": "<type>", "outcome": "done"}` (`"valid"` for `--validate-only`), or under `--format rich` `Added: <id>` / `Type: <type>`.

### `update`

| Surface | Call | Success shape |
|---|---|---|
| CLI | `pyrite update <id> -k <kb> --title <t> [--content-hash <sha256>]`; one item: `--append tags=gamma`, `--remove tags=alpha`, a key: `--unset extra` | **`--format` defaults to `json`:** `{"updated": true, "entry_id": "<id>", "outcome": "done"}`. With `--format rich`: `Updated: <id>`. |
| MCP | `kb_update`; optional precondition: `"content_hash": "<sha256>"`; one item: `"append": {"tags": "gamma"}` or `{"links": {"target": "b", "relation": "related_to"}}`, `"remove": {"tags": "alpha"}`; keys: `"unset": ["extra"]` (a list value under `append`/`remove` means each of its items) | the block below, plus `"warnings"` when any, `"ignored"` listing keys no update writes, and `"unchanged"` listing fields an echoed read result carried at the value the read returned (not written). |
| REST (not run) | `PUT /api/entries/{id}` (body carries `kb`, optional `content_hash`) or `PATCH /api/entries/{id}` (body: `kb`, `field`, `value`, optional `content_hash`, and `op`: `set` (default), `append`, `remove` or `unset`; one field per call; `value` is the field's value, or the item for `append`/`remove`) | `PUT` returns `{"updated": true, "id": "<id>", "warnings": [], "ignored": [], "unchanged": [], "changed": true, "locked": true, "not_moved": null}`. `ignored` is always `[]`: unknown top-level keys are refused with HTTP 400 `VALIDATION_FAILED` before the echo comparison. ADR-0034 transport keys `body_truncated`, `body_length`, `body_offset` and `body_chunk_size` are accepted and never persisted; a truthy truncation marker on a body write is still refused. Accepted fields sent at their current read value can appear in `unchanged` (#561). `PATCH` returns the same shape with both lists always `[]`, and also refuses unknown body keys with HTTP 400 `VALIDATION_FAILED` (#1221). |

<!-- mcp-output: kb_update -->
```json
{"updated": true, "entry_id": "hello", "file_path": "/abs/path/hello.md", "locked": false}
```

An item `remove` from a field whose type declares meta item sub-keys
(#2568) answers `removed: [{field, key, sub_keys}]` for each item it took (the
declared sub-keys the file carried on it, which go with the item; nothing is
kept under `.kb/meta/` in 0.27.2), or, when an item matched nothing,
`"outcome": "nothing"`, `"updated": false`, `"changed": false` and
`not_found: [{field, key}]`, with nothing written (CLI exit 1). Every other
update answers as above, with none of these keys. See
[Declared meta](#declared-meta-omitted-and-writing-it-back).

`update -f key=value` (CLI) and MCP `kb_update` with an extra key write an
undeclared field as a top-level key where the request names it (or under
`metadata:` when the file already holds it there). Which fields an update
may set, and which it refuses or sets aside, is the **Update fields**
paragraph above; how it writes, and the `changed`, `locked` and
`not_moved` fields of the result, is **How an update writes**.

### `bulk_create` / import

| Surface | Call | Success shape |
|---|---|---|
| CLI | `pyrite import <file> -k <kb>` | Rich text: one `Created: <id>` / `Failed [CODE]: <title>: <message>` line per record, then `Imported N entries` (or `Imported N entries (M failed)`). Exit `3` if some records were written and some failed, `1` if none was written. Its `--format` selects the *input* file format. |
| MCP | `kb_bulk_create` | the block below, results in input order. |
| REST (not run) | `POST /api/entries/import` (multipart) | `{"imported": N, "errors": M, "entries": [{"id", "title"}, ...], "error_details": [{"title", "error", "error_code", "errors?"}, ...]}`. The top-level `errors` is a count, so a record's rows ride on its `error_details` item. |

`--format` selects JSON, YAML or Markdown input. Without it, `.json`, `.yaml`/`.yml` and `.md` file extensions are detected; `--stream` applies only to Markdown imports.

<!-- mcp-output: kb_bulk_create -->
```json
{"total": 2, "created": 1, "failed": 1, "results": [{"created": false, "error": "...", "error_code": "ENTRY_EXISTS"}, {"created": true, "entry_id": "two"}]}
```

A failed record carries `errors` beside `error_code` when the refusal named a
field, in the row shape above.

### `task create` and `link`

`pyrite task create` takes `--field key=value` (repeatable) for fields a
KB's task schema allows. It has no short flag: `-f` was `--format` on the
`task` commands and is deprecated there (see "`--format` defaults"), and is
**not** `--field` as on `create`/`update`.

`pyrite task create` also takes `--due-date <YYYY-MM-DD>` (`-d`) and
`--link <target[:relation]>` (`-l`, repeatable). With `--link`, the JSON
document carries `"linked"` and `"failed_links"` (each failed link carries
`target`, `relation`, `error`, an `error_code` — the failing exception's code,
`VALIDATION_FAILED` for a refused input — and its `finish_up` command); a link
that did not resolve makes the outcome `partial`
and the exit `3`, while the created task itself is kept. A link whose relation
is undeclared adds a `warnings` entry with code `UNDECLARED_RELATION` (see
"Warnings" above). MCP `task_create`
accepts optional `due_date` and `links` (`[{"target": ..., "relation": ...}]`);
its `failed_links` records carry the same keys except `finish_up`, which the
CLI adds.

`pyrite link <source> <target> -k <kb> -r <relation>` answers
`{"links": [{"created": true, "source", "relation", "target", "target_kb", "resolved"}], "outcome": "done"}`
(`target_kb` is the KB the link points into: the one name for it across the link family, here and in `links bulk-create`; a bare `kb` is not a key of these payloads)
(`--bidi` adds the inverse as a second item; one that failed is in `"failed"`,
with `"outcome": "partial"` and exit `3`); under
`--format rich` it prints
`Linked: <src> --[<relation>]--> <tgt> (in <kb>)` for a new link, or
`Already linked: ...` when that `(target, kb, relation)` already exists
(`"created": false`). When the target does not exist yet (`"resolved": false`),
the line ends with `— unresolved: the target does not exist yet`.
Another relation between the same two entries is a new link. A link whose
relation is undeclared carries a `warnings` entry with code
`UNDECLARED_RELATION` in the JSON document (see "Warnings" above), and a
`Warning:` line on stderr under `--format rich`; the write still succeeds.

`pyrite links check` is a check (ADR-0046): it exits `0` with `"outcome": "done"`
when no link is broken, and `1` with `"outcome": "nothing"` when any is, with
the findings still in the document (`missing_targets`, `total_references`,
`targets`, each target with its `references`).

### `pyrite-admin api-key create`

| Surface | Call | Success shape |
|---|---|---|
| CLI | `pyrite-admin api-key create --role <role> --label <label>` | `{"key": "<key>", "key_hash": "<sha256>", "role": "<role>", "label": "<label>", "outcome": "done"}` with the default `--format json` |

The key is printed once and not stored; only its SHA-256 digest is. An
unknown `--role` is a usage error (exit 2).

## Task list: `task list`, `task_list`, `GET /tasks`

The three return one body, built by `TaskService.task_listing`:
`{"count", "tasks"}` (the CLI adds `outcome`), newest task first. A zero-row
list is `done` (ADR-0046). Three optional arguments, each absent by default, and
without them the body is unchanged:

- **`--fields a,b`** (MCP `fields: ["a","b"]`, REST `?fields=a,b`) projects
  each `tasks` row through `project_fields`: the named keys plus `id` and
  `kb_name`, never a key the row lacks. CLI `*` means every field.
- **`--dispatchable`** (MCP `dispatchable: true`, REST `?dispatchable=true`)
  keeps only the tasks a worker can take now, and orders them by priority
  highest first, then oldest `created_at`, then KB, then id. One classifier
  decides it (`pyrite/models/task_queue.py`), over the effective status
  (ADR-0045 decision 7), and it writes nothing. The body gains:

  ```json
  {"count": 2, "tasks": [...],
   "counts": {"dispatchable": 2, "not_open": 5, "empty_status": 0, "orphaned": 0,
              "has_children": 1, "assigned": 1, "parked": 3, "blocked": 2,
              "unreadable": 0},
   "excluded": [{"id": "write-intro", "kb_name": "test-kb", "reason": "assigned"}],
   "due_rechecks": [{"id": "await-ruling", "kb_name": "test-kb", "status": "in_progress",
                     "priority": 7, "assignee": "agent:x", "parked_awaiting": "ruling",
                     "park_kind": "", "retest_after": "2026-12-10"}]}
  ```

  `counts` has every key, even at zero, and sums to the tasks the other
  filters matched. `excluded` lists each **open** task that was left out,
  with its one reason, in the same order; tasks that are not open are only
  counted. For a caller who may claim, every listed task is one `task claim`
  accepts now: a row the claim would refuse is left out with its reason. A
  task gets the first reason that applies:

  | Reason | The task |
  |---|---|
  | `not_open` | effective status is not `open` (a parent done by its children is `not_open`) |
  | `empty_status` | its file says `status: ""`: read as open, but the claim takes only `open` or an unset status |
  | `orphaned` | its index row's file is gone |
  | `has_children` | has child tasks (`parent`, or legacy `parent_task`); the children are listed instead |
  | `assigned` | names any assignee |
  | `parked` | its park state (`parked_state`, #1688) is `parked` or `person`: `parked_awaiting` gives a reason or `retest_after` is set, and the park is not yet due (a `person` park never is). Empty, whitespace, `''` and `null` reasons do not park, and the body is never read. For a row every other check would list, the claim's loader reads the file, so a park written after the last `index sync` still excludes it, judged by the same rule on the file's `parked_awaiting`, `park_kind` and `retest_after` (a file park whose `retest_after` has come is due, not parked). An index row that already says parked stays parked until the next sync, even when the file no longer does |
  | `blocked` | a dependency is unresolved (`done` and `cancelled` resolve, by effective status), names no task, or is a `kb:id` in a KB the caller may not read or that does not exist (the same answer; the prefix is a full name or, as in a link, a readable KB's shortname, and a full name wins) |
  | `unreadable` | passes every check above, but the claim's loader does not load its file (its YAML broke after indexing, or its type refuses it), or the operating system will not say whether the file is there (a folder Pyrite cannot search) |

  A listed task whose park has come due (an external park whose
  `retest_after` is today or earlier) carries `recheck: true`, `park_kind`
  and `retest_after`. `due_rechecks` lists every other live task (effective
  status not `done`, `cancelled` or `failed`) whose park is due -- in
  progress, claimed, blocked, or open but excluded for another reason --
  ordered by priority (highest first), then `retest_after`, then KB and id.
  A `person` park is never in it. Today is read once per call; the
  predicate itself never reads the clock.

  With `--fields`, the CLI names on stderr any field no task carries (as
  `search` does); nothing is refused.
- **`--parked` / `--unparked`** (MCP `parked: true|false`, REST
  `?parked=true|false`, #1688) keeps the tasks whose park state is anything
  but `none` (due rechecks and person parks included), or exactly `none`.
  Each row gains `park_kind` (as written, `""` when absent), `retest_after`
  (a date as `YYYY-MM-DD`, other text as written, `""` when absent) and
  `park_state`: `none`, `parked`, `due` or `person`. A `park_kind` absent or
  empty counts as `external`; any value but `person`/`external` is read as
  `person`.

## Task park: `task park`, `task unpark`, `task_park`, `task_unpark`

`task park <id> -k <kb> --reason R [--kind person|external] [--retest-after
YYYY-MM-DD] [--by WHO] [--operator-override]` (MCP `task_park {task_id,
kb_name, reason, kind?, retest_after?, by?, operator_override?}`, write tier) sets `parked_awaiting` and sets or removes
`park_kind` and `retest_after` in one write: a park replaces the previous
one whole. The status never changes. The result, the same on both surfaces
(the CLI adds `outcome: done`):

```json
{"task_id": "await-records", "kb_name": "test-kb", "status": "open",
 "parked_awaiting": "foia-response", "park_kind": "", "retest_after": "2099-01-01",
 "park_state": "parked"}
```

Refusals write nothing and answer `VALIDATION_FAILED`: a reason that is empty,
whitespace or quote marks; a kind other than `person` or `external`; a
`retest_after` that is not exactly `YYYY-MM-DD` and a real date; an entry that
is not a task; a task whose status is `done` or `cancelled` (the operator
override does not change that).

Park and unpark follow the holder rule `task finish` follows: a task another
caller holds is refused with `FORBIDDEN` and nothing is written. The caller is
`--by` (MCP: `by`, else the signed-in account) and must be the task's
assignee; the operator (the CLI, stdio MCP, an operator key) may act on a task
it does not hold with `--operator-override` (MCP `operator_override: true`),
which is refused for anyone else. A task no one holds may be parked or
unparked by anyone. REST has no park or unpark route.

A missing task is `NOT_FOUND` on the CLI and `ENTRY_NOT_FOUND` on MCP.

`task unpark <id> -k <kb> [--by WHO] [--operator-override]` (MCP `task_unpark
{task_id, kb_name, by?, operator_override?}`) removes the
three keys, never leaving an empty value, in one write (keys spelled under
`metadata:` too: a block that held only park keys goes with them); a task with none of
them is left byte-for-byte as it was, and the outcome is still `done`. A `done`
or `cancelled` task may be unparked, which clears a stale park:

```json
{"task_id": "await-records", "kb_name": "test-kb", "status": "open",
 "removed": ["parked_awaiting", "park_kind", "retest_after"]}
```

`qa validate` reports (rule `task_park`, severity `warning`, never a rewrite)
a `park_kind` other than `person`/`external`, a `retest_after` that names no
date, and a `retest_after` with no `parked_awaiting`.

## Link discovery: what is left out

`pyrite links discover`, `pyrite links batch-suggest`, MCP `kb_discover_neighbors`
and `kb_batch_suggest`, and REST `GET /api/links/discover-neighbors` and
`GET /api/links/batch-suggest` leave out candidate entries whose body and
summary are both blank (nothing but space, tab, CR or LF; a summary without a
body is kept) (#200). The exclusion is a predicate in the search query, so
`limit` results come back when that many qualify. It applies to candidates
only: an entry with no body still gets suggestions. `kb_search` and
`pyrite search` hide nothing.

| Surface | Switch |
|---|---|
| CLI | `--include-empty`; the JSON document carries `"include_empty": true\|false` |
| MCP | `include_empty` (boolean, default `false`); read under "Boolean MCP arguments" above, so a value that cannot be read as a boolean answers `INVALID_PARAMETER` |
| REST | `include_empty` query parameter (default `false`) |

## Repo endpoint errors

`/api/repos/*` is not `PyriteError`-based (it is out of scope for ADR-0037
theme 2's endpoint conversion) and answers a failure with its own
hand-built `detail` object, structurally the same wrapper as REST's error
shape above but without `retryable` or `hint`:

```json
{"detail": {"code": "REPO_NOT_FOUND", "message": "human-readable"}}
```

`code` is drawn from a closed set — an unrecognised service code is
replaced by the endpoint's default rather than echoed to the caller:

| Code | Meaning |
|---|---|
| `REPO_NOT_FOUND` | the remote repository is absent, or the configured credentials cannot see it |
| `AUTH_REQUIRED` | connect or refresh the GitHub credentials |
| `BRANCH_NOT_FOUND` | the branch does not exist on the remote |
| `PATH_EXISTS` | that `owner/repo` is already present in the workspace |
| `CLONE_TIMEOUT` | the clone exceeded its deadline |
| `CLONE_FAILED` | an unrecognised clone failure; git's stderr is in the operator's log |
| `INVALID_REQUEST` | the URL or branch was rejected before git ran, or the clone path would not resolve inside the workspace root |
| `REMOTE_NOT_ALLOWED` | the URL git would contact is not `https://` on a host in the `git_allowed_hosts` setting (also when a git `insteadOf` rule rewrites it to one); refused before git ran, and the message names the setting |
| `REMOTE_REDIRECTED` | the remote answered with an HTTP redirect, which Pyrite does not follow; use the repository's current URL |
| `SUBSCRIBE_FAILED`, `FORK_FAILED`, `SYNC_FAILED`, `UNSUBSCRIBE_FAILED`, `PR_FAILED` | per-endpoint defaults when nothing more specific applies |
| `GITHUB_NOT_CONNECTED` | `/repos/fork` with no GitHub account connected |
| `KB_NAME_CONFLICT` | a KB in the repository has the name of an already-registered KB, or two KBs in it share a name; nothing was subscribed and the clone was removed |
| `INVALID_KB_NAME` | a KB in the repository has a name that is not a plain KB name (1-64 letters, digits, `-` or `_`, starting with a letter or digit) |
| `REPO_NAME_CONFLICT` | a repository with that name is already registered |
| `REMOTE_ADD_FAILED` | `/repos/fork`: the fork's `upstream` remote could not be added; nothing was registered |
| `REGISTRATION_INCOMPLETE` | a subscribe or fork was refused or failed, and undoing what it had created locally did not finish; `detail.left_behind` names the local remains (below), never a fork on GitHub. Not retryable until those are removed |

`message` is Pyrite's sentence, never git's output: git's stdout and stderr
are logged at `WARNING` server-side (CodeQL `py/stack-trace-exposure` #51,
#52, #53) and classified into `code` (see [Git operation
outcomes](#git-operation-outcomes)). `POST /repos/{name}/sync` reports
per-repo failures nested under `repos` in a 200 body, each with an
`error_code` from the pull codes below and Pyrite's sentence as `error`.

Match on `code`, not on `message` text.

A subscribe or fork (`POST /repos/subscribe`, `POST /repos/fork`, `pyrite
repo subscribe|fork`, `pyrite-admin repo subscribe|fork`) registers
completely or not at all. From the first folder it makes in the workspace to
its answer, a refusal or failure at any step removes what the call created:
the clone, the workspace folders made above it, its repository and workspace
rows, its KB registry and index rows and its config entries. For a fork,
adding the `upstream` remote is a step of the same unit, and so is linking
the fork to its upstream repository when that repository is registered
locally; when it is not, the fork registers without the link. A refusal then
answers its own code; an unexpected failure is an error. When a removal step
itself fails, the answer is `REGISTRATION_INCOMPLETE`; REST carries
`detail.left_behind`, a list of labels naming what remains, never a server
path:
`repository <owner/repo>`, `KB <name> (config)`, `KB <name> (index)`,
`workspace folder <owner/repo>` (or a folder above it), `uncommitted index
changes`, and `a step whose name was withheld` (a step whose label would
otherwise look like a server path, such as a repository name the caller
chose that does). `pyrite repo subscribe|fork` and `pyrite-admin repo subscribe|fork`
answer a refusal with the same code as REST: the service's code when it is
in the public set above (the CLI and REST read one set,
`PUBLIC_REPO_ERROR_CODES`), else `SUBSCRIBE_FAILED` or `FORK_FAILED`. These
commands have no `--format` option: for an incomplete unwind the CLI names
what remains, by the same labels, in its message.

The undo follows one rule, shared by every operation that uses
`UndoLog` (`pyrite/services/undo_log.py`; today subscribe and fork):
each thing is recorded the moment a create proves this call made it (an
exclusive mkdir, an insert-only claim), and a refused or failed call undoes
exactly those records, the latest first, and nothing else. A thing that
existed before the call, or that another writer made first, is never
recorded, so it is never removed. Once recorded, a row, a config entry or a
folder above the clone is removed only as this call made it: a folder above
the clone that is no longer empty is kept and not listed, since it is no
longer only this call's. The clone folder is the exception: it is removed
with everything in it, including anything another process wrote into it
after this call made it (as before). Every undo step that does not
complete is listed in `left_behind`, and only those: `left_behind` holds
local undo steps that did not complete, and `REGISTRATION_INCOMPLETE` (not
retryable) is answered only when one did.

A resource on a host, such as a GitHub fork, is never deleted, is never
listed in `left_behind`, and is never among what a caller is asked to
remove. Once GitHub has answered a fork request with the fork, the fork is
named separately, as `The fork <owner/repo> on GitHub exists and was left in
place.` GitHub may answer with a fork the caller already had, so the answer
says the fork exists, not that this call made it. After that answer:

- a refusal keeps its own code and its message ends with that sentence;
- a failed local undo step answers `REGISTRATION_INCOMPLETE` with only the
  local steps in `left_behind`, the sentence after its message;
- an unexpected failure whose local work was all undone is a refusal with no
  code of its own, answered `FORK_FAILED` (REST and the CLI), naming the fork,
  not marked unretryable; its cause is in the server log;
- a Pyrite refusal raised after the fork (such as `CONFIG_SAVE_REFUSED`, when
  another writer changed the config during the call) is raised as before,
  with its own code and status; its public message (REST, MCP) ends with the
  sentence, and the local CLI, which shows the operator's own text, gets the
  sentence as a WARNING line on stderr;
- an interrupt is re-raised unchanged after the local undo, and the fork is
  named in a WARNING line in the operator's log.

A refusal knowable before the host call is answered before it, and no fork is
asked for: when the caller's GitHub login is known, a repository row or a
workspace folder already holding the expected fork name `<login>/<repo>`
answers `REPO_NAME_CONFLICT` or `PATH_EXISTS` first. GitHub may name a new
fork differently (`<repo>-1` when the caller owns an unrelated `<repo>`), so
this check can refuse a fork GitHub would have made under another name.

The caller's own user row is identity, not part of the registration: an
identified subscribe or fork may create or refresh it whatever the outcome,
as any identified call does.

Source of truth: `pyrite/services/repo_service.py` (`PUBLIC_REPO_ERROR_CODES`),
`pyrite/server/endpoints/repos.py` (`_error_detail`) and `pyrite/services/git_service.py` (`GitRun.classify`,
`classify_git_error`).

## Git operation outcomes

A git operation Pyrite runs for a caller (push, pull, clone, merging a
worktree submission, creating or removing a worktree, adding a remote)
answers Pyrite's classification of the outcome: a stable code and Pyrite's
own sentence. A network caller (a REST request, an MCP call over HTTP) never
sees git's output; the local process (the CLI, stdio MCP) sees git's words in
`message` instead of the sentence, because the operator needs them ("the tip
of your current branch is behind"). The code is the same for both.

`POST /api/kbs/{kb}/push` and MCP `kb_push`
answer `{"success", "code", "message"}`, plus `error_code` (the same code)
when `success` is false. `POST /api/kbs/{kb}/publish` reports a failed push
as `push_error`, the push's `message`.

| Code | Operation | Meaning |
|---|---|---|
| `PUSHED` | push | the branch was pushed |
| `PUSH_REJECTED_NON_FAST_FORWARD` | push | the remote has commits the branch lacks; pull, then push again |
| `NO_REMOTE`, `DETACHED_HEAD`, `NOT_A_GIT_REPO` | push | nothing to push to, or no branch to push |
| `PUSH_TIMEOUT`, `PUSH_FAILED` | push | timed out; any other failure (git's output is in the server log) |
| `PULLED` | pull, repo sync | the latest changes were pulled |
| `LOCAL_CHANGES_WOULD_BE_OVERWRITTEN` | pull, merge | uncommitted local changes block it |
| `MERGE_CONFLICT` | pull, worktree merge | the merge conflicts; a worktree merge is aborted. For a worktree merge it is every refusal git gives other than `LOCAL_CHANGES_WOULD_BE_OVERWRITTEN` (git's reason is in the server log). The conflicting files are not listed to a network caller |
| `BRANCHES_DIVERGED` | pull | local and remote branches diverged |
| `PULL_TIMEOUT`, `PULL_FAILED` | pull | timed out; any other failure |
| `MERGED` | worktree merge | the branch was merged |
| `CHECKOUT_FAILED` | worktree merge | git refused to check out the target branch (`LOCAL_CHANGES_WOULD_BE_OVERWRITTEN` when that is why); nothing was merged |
| `MERGE_FAILED` | worktree merge | the merge command did not run at all (the operating system could not start git); nothing was merged. A merge git ran and refused is `MERGE_CONFLICT` |
| `INVALID_BRANCH` | worktree merge, worktree create | a branch name was refused before git ran |
| `WORKTREE_CREATED`, `WORKTREE_REMOVED`, `WORKTREE_FAILED` | worktree | created; removed; failed |
| `REMOTE_ADDED`, `REMOTE_ADD_FAILED`, `INVALID_REMOTE` | add remote | added; failed; the name was refused |
| `AUTH_REQUIRED`, `REPO_NOT_FOUND`, `BRANCH_NOT_FOUND`, `REMOTE_REDIRECTED`, `REMOTE_NOT_ALLOWED` | push, pull, clone | as in [Repo endpoint errors](#repo-endpoint-errors) |

`NOT_A_GIT_REPO` is also an error code, not only a push outcome: `kb commit` (CLI, REST
`POST /api/kbs/{kb}/commit` 400, MCP `kb_commit`), `kb push` (CLI, REST
`POST /api/kbs/{kb}/push` 400, MCP `kb_push`), `POST /api/kbs/{kb}/publish` (REST 400)
and a per-user worktree refuse a KB whose
directory is not in a git repository with the error shape, not an outcome. It carries a
`suggestion` (REST `hint`) naming `git init` and the KB by name; the CLI also names the KB path,
REST and MCP never do. The CLI exits `1`; MCP also carries `legacy_error_code`
`OPERATION_FAILED` until 0.28 (REST answered `PUSH_FAILED` for push before). Run `git init` in
the KB directory, or point the KB at a path inside an existing repository. See
[KB commit answer](#kb-commit-answer).

A GitHub API refusal (fork, pull request) answers `GitHub API error: <status>`;
the provider's own message text is logged, not returned.

Source of truth: `pyrite/services/git_service.py` (`run_git`, `GitRun`,
`GitOutcome`); `tests/test_git_output_reaches_only_the_local_process.py` and
`tests/test_program_output_is_logged_not_returned.py` hold the rule.

## KB commit answer

CLI `pyrite kb commit`, MCP `kb_commit`, REST `POST /api/kbs/{kb}/commit`,
REST `POST /api/kbs/{kb}/publish` (its commit) and a worktree submission all
commit through one function, `GitService.commit`, by one rule: **a commit
holds only the KB's own content.** That is every change under the KB's folder
that is a regular file with one name, a deletion, or an in-KB symbolic link
whose stored target is relative and resolves inside the KB (an alias, see the
`aliases` row: committed as the link it is). Nothing outside the KB's folder
is staged or committed, and the repository's index outside it is left exactly
as it was, staged or not: a nested KB's commit no longer takes the rest of
its repository. Hooks run for the CLI only.

On success:

| Key | Value |
|---|---|
| `success` | `true` |
| `commit_hash` | the new commit's id |
| `files` | the KB-relative paths the commit changed (added, modified, deleted), sorted |
| `files_changed` | `len(files)` |
| `skipped` | `[{path, reason}]`: changes under the KB left uncommitted, as they are; `path` KB-relative |
| `message` | the commit message |

`reason` is one of:

| Reason | The path is |
|---|---|
| `link_out` | a symbolic link that resolves outside the KB's folder, or a path that leaves it through a linked folder |
| `link_absolute` | an in-KB symbolic link whose stored target is an absolute path (git would store that path): make it relative |
| `hard_link` | a file with more than one hard link: its other names may be outside the KB |
| `not_a_file` | a folder where git tracks one name (a submodule), a device or a socket where a file was, or a name Pyrite cannot read |
| `nested_repository` | the one entry git lists for a nested repository (`path` is the repository's folder): what is inside it is that repository's. A `paths` entry naming the repository, or any path inside it, is answered once, by this entry, never also as `no_change` |
| `folder_replaced` | a tracked name whose folder was replaced by a file or a link that is not committed with it (git ignores the replacement, the replacement is itself left out, or `paths` does not name it). Its deletion goes in only with what took the folder's place, so it stays uncommitted: commit the replacement too (stop ignoring it), or restore the folder |
| `no_change` | a name the caller gave in `paths` that names no changed file in the KB; `path` is that name. Names are literal: `*.md` names a file called `*.md`, so a glob is answered here rather than matched |

The CLI prints each skipped entry as `path (reason)` under "Left
uncommitted", after a commit and after "No changes to commit" alike.

**The outcome is data on every surface.** `pyrite kb commit` is on the
outcome contract (see "Exit codes (CLI)"): the default JSON prints this
same answer plus `outcome`. Pass `--format text` (alias of `rich`) for the
human-readable answer. The exit code follows what happened:

| What happened | REST / MCP answer | CLI `outcome` | CLI exit |
|---|---|---|---|
| every change committed | `success: true`, `skipped: []` | `done` | `0` |
| committed, some changes left out | `success: true`, `skipped` non-empty | `partial` | `3` |
| nothing to commit | `success: false`, `error: "No changes to commit"`, `skipped: []`, no `error_code` | `done` | `0` |
| changes left out, nothing committed | `success: false`, `error: "No changes to commit"`, `skipped` non-empty, no `error_code` | `nothing` | `1` |
| refused or failed (below) | `success: false`, `error`, `error_code` | `error` (error shape) | `1` |

A refused or failed commit carries its code (in the commit answer on REST
and MCP, in the error shape on the CLI): `OUTSIDE_KB_ROOT` for a refused
path, `COMMIT_FAILED` for the rest (git
could not list the KB's changes, a hook rejected the commit, the index was
locked, a merge in progress, staging or the commit failed). Nothing to commit
is the one non-success answer with no `error_code`, so a caller tells a
failure from nothing to do by the code alone, never by the text. The CLI
prints the error shape with the same code. One exception: a KB that is not
in a git repository is refused before the commit is tried, as an error
rather than a commit answer, with one code on every surface:
`NOT_A_GIT_REPO` (REST `400`), not retryable, with a `suggestion` (REST
`hint`) that names `git init` and the KB by name (the CLI adds the KB's path; REST and MCP never return a server path); the CLI exit is `1`. MCP also carries `legacy_error_code` `OPERATION_FAILED` until 0.28. The
cause is the commit's error
even when changes were also left out.

On failure `success` is `false` with `error`, and `skipped` once the KB's
changes were judged:

- `"No changes to commit"`, no `error_code`: nothing the rule accepts
  changed, including when every change was skipped (the list says why). The CLI exits `0` when
  nothing was left out and `1` (`nothing`) when something was.
- `error_code` `OUTSIDE_KB_ROOT`: a caller's `paths` entry is absolute or
  empty (the message says commit paths are KB-relative names), holds a NUL
  byte (the message says such a name names no file), or has a `..`
  segment or resolves outside the KB through a link (the message says it
  leaves the KB's folder). The whole call is refused and nothing is staged;
  the CLI exits `1` with the same code. `paths` are KB-relative names, not
  patterns: an entry names that path and everything under it, and `.` and
  `./` name the whole KB.
- `error_code` `COMMIT_FAILED`: a merge, rebase, cherry-pick or revert in
  progress in the repository (Pyrite does not commit into it; nothing is
  staged); another commit holding the repository's index (git's
  `index.lock`: the commit is refused, nothing is lost, and a retry commits
  the change); `git status` itself failing (a listing git cannot give is a
  failure, never a clean tree); a hook, staging or the commit failing. The
  message is fixed text; git's own is in the server log.

**Publish and the pending-changes read.** `GET /api/kbs/{kb}/changes` (the
KB's uncommitted entry changes) and `POST /api/kbs/{kb}/publish` read the
KB's changes from the commit's own listing: `git status -z`, every name as
its bytes (a space, a quote, a backslash, a tab, a non-ASCII name, a name
starting with a special character), a new folder's files one by one. When
git itself reports that the KB's folder is not in a repository (its output
says "not a git repository"), the pending-changes read answers no changes and
publish is refused before anything is staged or committed, as its commit is:
`400` in the standard error shape with `error_code` `NOT_A_GIT_REPO` and its
`hint` naming `git init`, never a bare `success: false` (#2282). git reports
some damaged or
incomplete repository folders the same way, and those read as no changes
too. A repository check that fails any other way (git cannot read the
repository, cannot start, or answers in another language), a listing git
cannot give (`git status` failing), a KB prefix that cannot be read, or a
listing Pyrite cannot place in the KB is a failure, never a clean tree: the pending-changes read answers `500` `STORAGE_ERROR` (fixed message;
git's output is in the server log), and publish answers `success: false`
with `error_code` `COMMIT_FAILED` (the commit's code for the same failure)
and commits nothing. The commit reads the same listing, so the same failure
is `COMMIT_FAILED` there too. On success publish answers `commit_hash`,
`entries_published`, `message`, `push_error` and `skipped`, the commit's
`[{path, reason}]` (reasons as in the table above; `[]` when nothing was left
out). A publish whose commit fails or has nothing to commit answers
`success: false`, `error`, `skipped`, and the commit's `error_code` when it
has one (none for nothing to commit, as above). When no entry (`.md`) file
changed, publish answers `success: true`, `"Nothing to publish"` and commits
nothing, without a `skipped` list.

A worktree submission
(`POST /api/worktree/submit`) answers its own shape, and holds every change
of the KB or nothing. It is refused, with nothing recorded and nothing
written, when any change of the KB would be left out (`VALIDATION_FAILED`,
the message naming each `path (reason)`, what to do for each reason, and that
nothing was committed, and `skipped`, the same `[{path, reason}]` as data,
reasons as in the table above) or when the KB is no longer configured
(`KB_NOT_FOUND`). Both refusals are `400` in the standard error shape,
`{"detail": {"code", "message", "retryable": false}}`, the first with
`skipped` beside them (a `REFUSAL_FIELDS` key, so MCP and the CLI would carry
it the same way). The changes are judged
before anything is staged, so a refused submission leaves the user's branch
HEAD, its index and its work tree as they were. The submission is decided
by that judgement alone, never by a separate read of whether the tree is
clean: a change is committed or reported as left out whatever its name,
and a listing git cannot give is a failure, not a clean tree. A commit that fails
for another reason (no identity, another commit taking the index between the
staging and the commit) is `500` `STORAGE_ERROR`, and leaves the accepted
files staged on the user's branch, as before; the submission is not recorded.
A user with no worktree in the KB is `400` `NOT_FOUND`.
A submission to a KB marked `read_only` is `403` `KB_READ_ONLY`
(`retryable: false`), the answer commit, push and the admin merge give:
refused before anything is staged, committed or recorded, with or without
pending changes. A REST write by a granted user to a read-only
`landing: review` KB is `403` `KB_READ_ONLY` too, and makes no worktree,
branch or worktree record on the way. Resetting a read-only KB's worktree
(`POST /api/worktree/reset`) and rejecting its submission stay possible.

## An index that has not read the files: `kb discover --add` and empty `sw` lists

The registry and the index are per machine; `kb.yaml` and the entry files are
in git (#1861).

- **`pyrite kb discover --add`** registers each KB it found that is not yet
  registered, with the type its `kb.yaml` `kb_type` names (`generic` when it
  names none), and then indexes it. The answer keeps its one key,
  `discovered`. A row for a KB this run added also carries `entries_indexed`
  (an integer). When indexing that KB failed, the row carries
  `entries_indexed: 0` and `indexing_error` (the reason), stderr names
  `pyrite index sync -k <kb>`, and the exit code is `3` (partial): the KB stays
  registered. A KB the run could not register because its name is not plain
  carries `registration_error` (the rule's message), stderr names it, and the
  run carries on with the remaining KBs; the exit code is unchanged. Rows for
  KBs already registered are unchanged.
- **An empty `pyrite sw` list** (`adrs`, `backlog`, `epics`, `standards`,
  `validations`, `conventions`, `milestones`, `review-queue`, `components`)
  keeps its shape: `[]` in JSON, its "No ... found." line in rich. It is
  then checked with the staleness probe `pyrite search` runs, over the KBs
  the read covered (the `-k` KB; without `-k`, the KBs whose `kb.yaml`
  declares, or whose KB type's plugin supplies, the listed type). When a file
  of one of them is newer than its index (a KB registered and never indexed,
  or edited since), stderr carries `Warning: index may be stale for: <kb>
  ... run pyrite index sync to refresh.`, the line `search` prints. A KB with
  no entry files, or a fresh index, adds nothing. (Maintainer decision on
  #2158: stdout never changes shape.)

## Repo endpoint success bodies

`RepoInfo.local_path` (`GET /repos`, `GET /repos/{name}`) and the `path` key
in a `subscribe`/`fork` success body are **relative to the workspace root**,
not an absolute server filesystem path — `owner/repo_name`, matching
`workspace_path = self.config.settings.workspace_path / owner / repo_name`
in `RepoService`. Issue #195, the success-path twin of #161: the field stays
populated (it is public response shape an external consumer may already
depend on) but discloses nothing about the server's directory layout or
usernames. A path that cannot be expressed relative to the workspace root
(legacy data from a moved workspace) comes back as the literal string
`"<path>"` rather than the absolute value.

This applies to the HTTP response only. The `pyrite repo list` /
`pyrite repo status` CLI output, and every internal caller reading
`local_path` off the DB row or a service dict directly, still show the real
absolute path — the CLI operator is not a remote caller.

A `subscribe`/`fork` success body also carries `kb_default_role`, the access
policy of the KBs it registered. It is `null`: those KBs have no
`default_role`, so each user reaches them at their global role (a subscribed
KB is also read-only). An admin can set a KB's `default_role` afterwards.

Source of truth: `pyrite/server/endpoints/repos.py` (`_relativize_path`,
`_repo_dict_to_info`).

An unknown search `--mode` is refused with `VALIDATION_FAILED`: CLI exits
1 in every requested format, MCP reports the code, and REST returns 400.
Choose a supported mode rather than retrying the same request.

## Search result envelope

```json
{
  "query": "the search string",
  "count": 3,
  "has_more": false,
  "results": [ { "id": "e1", "kb_name": "notes", "entry_type": "note", "title": "...", "snippet": "...", "similarity": 0.412 } ],
  "match": "weak",
  "match_basis": "keyword: nothing matched; semantic: best similarity 0.41, below 0.50 but 0.19 above the next 9 results",
  "legs_run": ["keyword", "semantic"],
  "searched": ["id", "kb_name", "entry_type", "title", "body", "summary", "location"],
  "keyword_match": "none"
}
```

### What a result row carries: the lean default (CLI only)

`pyrite search` and `pyrite-read search` return, per result, `id`, `kb_name`,
`entry_type`, `title`, `snippet` and the score key the mode produced: `rank`
(keyword), `similarity` (semantic), `rank`, `rrf_score` and `similarity`
(hybrid; a row only one leg returned has only that leg's) and, in hybrid, the
per-result `legs`. `distance` is not in the default. The page-level keys below
(`match`, `match_basis`, `legs_run`, `searched`, `keyword_match`, `warnings`) are in every
response whatever the rows carry. A key that is not in the row is absent, not
`null`: reading it is a `KeyError`, never a wrong answer.

**`entry_warnings`** (#1761, #1805). These entry readers carry `entry_warnings`,
a list of sentences, when the entry's file holds a value its reading does not
show faithfully:

- **CLI** (JSON/YAML, with and without `--fields`): `get`, `search` (including
  `search --batch`), `list-entries`, `batch-read`, `recent`, and
  `pyrite-read get`.
- **MCP** (with and without `fields`): `kb_get`, `kb_search`, `kb_batch_read`,
  `kb_list_entries`, `kb_recent`, and the `pyrite://kbs/{name}/entries`
  resource.
- **REST**: `GET /api/entries` (takes no `fields`), plus
  `GET /api/entries/{id}`, `POST /api/entries/batch`, and `GET /api/search`
  (with and without `fields`).

Other surfaces stay silent: `timeline` (REST, CLI, MCP), export commands and
routes, `orient`, `generate_readme`, and internal service callers default to
not reading entry files for warnings unless they opt in.

Today that is a scalar `importance` the rule refuses (`7.5`, `0`,
`11`, `"high"`, `.nan`): readers keep showing the legacy whole number, and the
sentence names the file's value. An accepted spelling (`5.0`, `"05"`), a missing
key, and a mapping or list value (which `qa validate` reports as
`reserved_key_collision`) add nothing. It is not the page-level `warnings` ("a
leg was skipped"): that key is on the response, this one is on the entry. It is
absent when there is nothing to say. Worktree overlay rows are read through the
owning KB's `KBFiles` (never outside a root granted by the caller's checkout).
Human formats print the same sentence: Rich prints a `Warning:` line after the
rendered output, single-entry Markdown writes `# Warning:` YAML comments in the
frontmatter (so `pyrite import` round-trips cleanly without adding warning text
to the body), list and search Markdown include `Warning:` lines, projected
Markdown tables append `> Warning:` blockquotes after the table, and CSV has no
place for it and writes one `warning: <id>: <sentence>` line per entry to
stderr. A list, batch, or search page of N rows opens N entry files to look (a
stated limit, not a bound).

To get more: `--fields '*'` (or `PYRITE_SEARCH_FIELDS='*'`) is the whole row
as before #54 (`body` still needs `--include-body`), a named list
(`--fields title,date,status`) is those fields after `id` and `kb_name`, and
`PYRITE_SEARCH_FIELDS` sets the same list for every search in a shell.
`--fields` wins over the variable; an empty or blank value of either
(`--fields ''`, `--fields ','`) is "not given" and gives the lean row (before
#54 it gave the whole row). Names are case-sensitive and the variable is as
lenient as the flag: a name that no returned row carries and no search row is
known to have (`Title`, a typo) is skipped, and a warning naming it goes to
stderr. A name a row merely lacks (`status` on an entry with none) is silent, and an empty result page gives no warning.
The same rule holds on every other CLI command that takes `--fields` (`get`,
`list-entries`, `recent`, `batch-read`): a name no returned entry carries and no
known column names is skipped and named on stderr, and nothing is refused.
`--fields '*'` means every field on every CLI command that takes `--fields`
(`search`, `get`, `list-entries`, `recent`, `batch-read`); on REST and MCP `*`
is not special. `search --files` ignores both and says so on stderr.
`--include-body` adds `body` to the default row. In CSV the
columns are the default row's keys that the page has; Markdown keeps its list.
MCP `kb_search` and REST `GET /api/search` are unchanged: they return the
whole row, `entry_warnings` included.

### `search --batch`: many searches in one process (CLI only)

`pyrite search --batch queries.json` (`-` reads stdin) takes the place of
`QUERY` and runs a JSON list of query objects in one process: one config load,
one index, one embedding-model load. `QUERY` and `--batch` together, `--files`
or `--expand` with `--batch`, and `--format csv|markdown` with `--batch` are
usage errors (exit 2). MCP clients issue parallel `kb_search` calls instead;
there is no MCP or REST batch search.

```json
[
  {"query": "falcon", "kb": "birds"},
  {"query": "marsh", "kb": "birds", "type": ["note"], "mode": "semantic", "limit": 5, "fields": "id,title"}
]
```

A query object has `query` (required) and may have `kb`, `type` (a list, as
`--type` repeats), `mode`, `limit`, `fields` (a string, or a list joined by
commas), `status` and `tag`. The command-line options are the defaults for
every query and a key in the object overrides them; options with no key
(`--exclude-type`, `--from`, `--to`, `--fips`, `--state`, `--include-archived`,
`--include-body`) apply to all of them. Any other key, `expand` included, is
refused in its slot.

```json
{
  "count": 2,
  "searches": [
    {"query": "falcon", "count": 1, "results": [{"id": "kestrel", "kb_name": "birds", "entry_type": "note", "title": "Kestrel notes", "snippet": "...", "rank": -1.2}], "match": "strong", "match_basis": "...", "legs_run": ["keyword"], "searched": ["id", "kb_name", "entry_type", "title", "body", "summary", "location"], "keyword_match": "strong"},
    {"query": "falcon AND", "count": 0, "results": [], "error": "...", "error_code": "QUERY_SYNTAX", "retryable": false, "suggestion": "..."}
  ]
}
```

`searches` has one slot per query, in input order. A slot that ran is the
document a single `pyrite search` prints for the same arguments: same rows,
same `match`, `match_basis`, `legs_run` and `warnings`, same `--fields`
projection (`test_a_slot_equals_the_single_search` compares them). A slot that was refused (a syntax error, a
query over the length cap, an unknown KB, an unknown key, a bad value) has
`query`, `count: 0`, `results: []` and the canonical error shape
(`error`, `error_code`, `retryable`, `suggestion`), and does not fail its
siblings. Text that is not valid UTF-8 — a lone surrogate escape in JSON
(such as `"\ud800"`), or non-UTF-8 bytes read from stdin (`-`) under a C
locale (`LC_ALL=C` with `surrogateescape`, where Python decodes them as
surrogates instead of raising at read time) — is such a per-slot refusal,
`VALIDATION_FAILED` (exit 3 when sibling slots run, exit 1 when every slot
is refused). Only a refusal (a `PyriteError`) fills a slot; an unexpected
fault is not caught per slot and ends the command. The exit code says how it went (ADR-0046): 0 when every slot ran, 3
(`partial`) when some were refused, 1 (`nothing`) when all were. A batch of
none is `{"count": 0, "searches": []}`, exit 0.

The batch as a whole is refused, exit 1 with the error shape and no `searches`,
when the file is missing (`NOT_FOUND`), is not UTF-8, cannot be read (an
`OSError`), is not JSON, is not a list, or holds more than 50 queries
(`VALIDATION_FAILED`; the cap `batch-read` has); stdin (`-`) is refused the
same way (exit 1) when Python rejects non-UTF-8 bytes on read (a UTF-8 locale)
or the input is not a valid JSON list, never with a traceback — whereas under
`LC_ALL=C` (`surrogateescape`), non-UTF-8 bytes inside a query object reach
per-slot validation above (exit 3 partial, exit 1 when all slots are refused). Warnings and the trace go to stderr,
prefixed with the query's position. The stale-index warning appears once for
the whole batch and covers every KB, not only the ones the queries name.

### What the page is worth: `match`, `match_basis`, `keyword_match`, `similarity`

Every search response, on the CLI (`pyrite search`, `pyrite-read search`),
MCP `kb_search` and REST `GET /api/search`, says what its results are worth.
The three get these keys from one place (`SearchService.search_response`),
so they are the same keys, with the same values, in the same words.

| key | where | values |
|---|---|---|
| `match` | top level, always | `strong`, `weak` or `none` |
| `match_basis` | top level, always | the reason, in words; for a person or a log, not for parsing |
| `legs_run` | top level, always | the legs that ran: `["keyword"]`, `["semantic"]`, both, or `[]`. A `hybrid` search with `["keyword"]` here was a keyword search. Not the per-result `legs` |
| `searched` | top level, always | the entry parts the legs that ran read; a miss on anything not listed is not an absence. `[]` when no leg ran (`legs_run` is `[]`). With a keyword leg (`keyword`, `hybrid`): what the backend's keyword index reads for this query, the whole body included: on SQLite every `entry_fts` column, `["id", "kb_name", "entry_type", "title", "body", "summary", "location"]`, narrowed when the query carries an FTS5 column filter (`title:`, `"title":`, `{a b}:`, `- title:`) that reaches MATCH: a filter binds to the one phrase, group or `NEAR(...)` that follows it, filters nest by intersection, and the list is the union, over every term, of the columns that term is read in (`title: hawk OR falcon` reads `falcon` in every column, so lists all; `title: (hawk OR falcon)` gives `["title"]`; `{title body}: ({body summary}: hawk)` gives `["body"]`). A query whose filter structure is not understood lists `[]`, never more than was read. A bare `title: hawk` is quoted by sanitizing and is no filter; on Postgres `["title", "summary", "body"]`. With only the vector leg (`semantic`): `["title", "summary", "body_prefix"]`, because the vectors are built from a cut-down body and a word past the cut is not searched. Declared field values and tags are in no index, so they are never listed: a keyword search does not find a word that appears only in one yet (#1776) |
| `body_prefix_chars` | top level, only when `searched` holds `body_prefix` | the character cut applied to each body before it is embedded (500 for the default model). It is a character count: the embedding model's token window can cut sooner (a long title and summary push the body past it), so it is an upper bound on what the vectors saw. When the window cut a returned entry's body before the cut, `body_truncated_by_model` says so (below); the flag was chosen over reporting the characters the model read because that number differs per entry (title and summary take a different share of the window for each), while the flag is exact as stated. A limit of 0 embeds no body: `searched` is then `["title", "summary"]` and this key is absent |
| `body_truncated_by_model` | top level, only with `body_prefix_chars`, and only when true | the embedding model's token window cut the body of an entry this response returns before `body_prefix_chars` was reached, so that number is an upper bound on what the vectors saw. Derived at response time from each returned entry as it reads now (a vector can be older than its row), so it is true only of the entries returned, never of another KB's. Absent when no returned entry was cut: that claims nothing either way, never that the window cannot cut |
| `keyword_match` | top level, when a keyword leg ran (`keyword` and `hybrid` modes) | `all_terms`, `some_terms` or `none` |
| `warnings` | top level, only when there are any | a leg that was skipped or dropped. Now in the CLI's JSON too; it was on stderr only |
| `tag_matches` | top level, only on a keyword miss whose whole query is a tag (#2055) | `[{"tag": "zebrafish", "kb": "notes", "count": 1}]`, one per KB searched that has the tag. Present only when the keyword leg alone ran (`legs_run` is `["keyword"]`), it returned nothing, no tag filter was given, and the query, trimmed and compared case-insensitively, equals a tag in the KBs searched: the `kb` given, else the KBs the caller may read, so a tag in an unreadable KB is never named. `tag` is the tag as stored. Counts come from the index's tag table |
| `hint` | top level, with `tag_matches` | the same in words, naming the listing that finds those entries on this surface, which search does not read: the CLI `"zebrafish" is a tag in notes (1 entry). Try: pyrite list-entries -k notes --tag zebrafish`; MCP `kb_list_entries with kb_name="notes" and tag="zebrafish"`; REST `GET /api/entries?kb=notes&tag=zebrafish`. Several KBs are joined with `and in`, their listings with `or`. The CLI's rich output prints it under `No results found.` |
| `similarity` | each result the vector leg returned | cosine similarity to the query, 3 decimal places, the same number on SQLite and Postgres |
| `legs` | each result, `hybrid` mode | the legs that returned that result: `keyword`, `semantic` or both |

A search for a term the KB does not have, run as this page's test:

```bash
pyrite search "zzznosuchterm" -k notes --mode keyword
```

<!-- output-keys -->
```json
{
  "query": "zzznosuchterm",
  "count": 0,
  "results": [],
  "match": "none",
  "match_basis": "keyword: nothing matched",
  "legs_run": ["keyword"],
  "has_more": false,
  "searched": ["id", "kb_name", "entry_type", "title", "body", "summary", "location"],
  "keyword_match": "none"
}
```

How to read it: `match: none` means the KB does not contain an answer; say so,
do not build an answer from these results. `weak` means verify the entries
before using them. `weak` with no results means the search could not run in
full or found nothing strong, not that the KB lacks an answer: read
`match_basis` and `legs_run`, then try keyword mode or other words.
`similarity` compares results of the same model; it is not a probability.

- **The results are returned whatever the verdict.** A `none` page holds the
  nearest entries. The verdict is a hint to verify: on the labelled queries
  behind it, 2 of 52 answerable queries read `none` in semantic mode (a
  paraphrase far from the entry's own words), and 1 of 52 in hybrid.
- **The verdict belongs to the query, not the page.** It is the same for every
  `limit` and `offset`, and a `fields` projection does not remove it.
- **`none` is only said with the evidence for it:** the mode searched as it
  promises and nothing answered. If the semantic leg did not run (the
  `[semantic]` extra is not installed, nothing in the KBs searched is embedded,
  the backend cannot filter it), if the embedding model has no thresholds, or
  if the vector index could not reach every entry in scope, the verdict is
  `weak` at worst, `match_basis` says which, and `legs_run` shows which legs ran.
  A `weak` page can be empty. One thing `none` does not account for: entries
  written since the last `pyrite index embed` and still in the embed queue are
  not seen by the semantic leg (`pyrite index embed-status`).
- **It is computed only from entries you may read:** the rows of both legs,
  whether anything is embedded, and the warning are all asked of the readable
  KBs, and `match_basis` never quotes an entry outside them. The readable set
  is applied inside each leg's own query, on SQLite inside the vector search
  itself, so a scoped search answers as a search of the readable KBs alone
  would, however many nearer entries sit in KBs outside them. (sqlite-vec
  considers at most 4096 nearest vectors; they are the 4096 nearest readable
  ones.)
- **Keyword:** `strong` when every term matched; `weak` when only some did
  (the OR-relaxed retry, an `OR` you wrote, or a hit only on `expand`'s terms);
  `none` with no hits. In `hybrid`, beside a semantic leg that ran, the
  keyword leg does not relax, so `keyword_match: none` there means no entry
  has every term.
- **Semantic:** decided by thresholds measured for the embedding model
  (`all-MiniLM-L6-v2`: `strong` at 0.50 and above; `none` below 0.35, or
  between the two when the best hit is less than 0.10 above the mean of the
  next nine results). The second test needs neighbours: in a KB of a few dozen
  entries an absent but adjacent topic can read `weak`.
- **Another embedding model** has no thresholds yet. Results still carry
  `similarity`; `match_basis` says `uncalibrated model <name>`, and `match` is
  `strong` only when the keyword leg says so, `weak` when the vector leg
  returned rows nobody can judge.
- **Hybrid:** `strong` if either leg is strong; `none` if the semantic leg says
  none and the keyword leg is not strong; `weak` otherwise. When the semantic
  leg did not run, the search is a keyword search: it retries with the terms
  OR-combined as `keyword` mode does, `legs_run` is `["keyword"]`, `warnings` says
  why, and the verdict is `strong` or `weak`, never `none`.

Ordering fields are not scores. `rank` is a raw BM25 value and `rrf_score` is
rank arithmetic (a few fixed values, whatever the query); neither compares
across queries. `distance` is **backend-specific**: sqlite-vec's L2 distance on
SQLite, pgvector's cosine distance on Postgres. It is removed in 0.28; read `similarity`
instead (see [Deprecated, still accepted](#deprecated-still-accepted)). On SQLite, candidates are the
L2-nearest vectors, then ordered by cosine: with a model that does not
normalise its output, a long vector with a high cosine can be missed (the
default model normalises). REST results carry
`similarity` and `legs` and none of the ordering fields.

`count` is `len(results)`, not a total-matches count for search results —
none of `search`'s three transports return a separate total. `has_more`
and a separate `total` are not uniform across the paginated surfaces or
across transports; measured per surface (CLI `--format json`, MCP tool,
REST `GET`):

| surface | CLI | MCP | REST |
|---|---|---|---|
| `search` | `has_more` (no `total`) | `has_more` (no `total`) | `has_more` (no `total`) |
| `list_entries` | `has_more` + `total` | `has_more` + `total` | `total`, no `has_more` |
| `recent` | `has_more` + `total` | `has_more` + `total` | no REST route |
| `tags` | neither | `has_more` (no `total`) | neither |
| `backlinks` | `total`, no `has_more` | `has_more` (no `total`) | no REST route |

Where present, `has_more` means the page was full (`len(page) == limit`
for `search` on every surface and for CLI/MCP `tags`, or `offset + limit < total` where a total is
computed) — a signal to fetch the next page, not an exact remaining
count. REST `search` with `group_by_kb=true` is the exception: `offset` is refused
with grouping, so it always reports `has_more: false` (drop `group_by_kb` to page). For `recent` (CLI and MCP) the `total` is counted over the entries
the filters admit — `since` included — before `limit` applies, so with
`since` every entry updated at or after it is reachable by `offset`
paging and `has_more` is true exactly when more of them exist (#1859).
Don't assume either key exists; check for it.

**Paging a search (#1986).** `pyrite search --offset N`, `GET /api/search?offset=N`
and `kb_search`'s `offset` mean the same on all three: skip `N` rows of the
ranked answer, `N >= 0`; a negative offset is refused in the surface's own
refusal shape (CLI exit 2, REST 4xx, MCP schema). `has_more` comes from the one
assembler: true when the page was full, so the last page of an exact multiple
of `limit` reads true and the next page is empty. REST refuses `offset` with
`group_by_kb=true` (400 `VALIDATION_FAILED`): grouping interleaves each KB's
best rows, so there is no row to start at. With `group_by_kb`, `has_more` is
true when the fetch was full or the grouping left out a row it had fetched.

**A search row's `tags`** (#1986) are the entry's tags from the index, `[]` for
none, on every surface and in every mode. The CLI's lean default row does not
include them; `--fields tags` (or `--fields '*'`) does. A tag filter without a
query is not a search: use `pyrite list-entries --tag <tag>`.

The result array's key also differs by transport for the same logical
call: CLI `backlinks` → `entries`, MCP `kb_backlinks` → `backlinks`; CLI
`tags` → `count` + `tags`, MCP `kb_tags` → `tag_count` + `tags`.

Both `pyrite tags` and `pyrite-read tags` apply `--prefix` before `--limit`.
If there are no matching tags, JSON and YAML return an empty `tags` list
and a `count` of 0. CSV returns an empty stream.

`GET /api/tags` applies `prefix` before `limit` and matches the prefix
literally, with case sensitivity. Its `count` is the number of tags
returned.

Source of truth: `pyrite/server/mcp_server.py` (`_kb_search`,
`_kb_list_entries`, `_kb_recent`, `_kb_backlinks`, `_kb_tags`);
`pyrite/services/search_service.py` (`search_response`, `match_verdict`, and
`SearchService.search`'s docstring, the one statement of the search contract);
`pyrite/server/endpoints/search.py` (`search`), `pyrite/server/endpoints/entries.py`
(`list_entries`) and `pyrite/server/endpoints/tags.py` (`get_tags`) for REST;
`pyrite/cli/browse_commands.py` for the CLI commands' own JSON assembly.

## Entry envelope

A single entry (`kb_get`, `pyrite get`) returns the entry dict directly
— not wrapped in an `{"entry": ...}` key. `outlinks` and `backlinks` are
included when resolvable.

The entry's `links` list holds one item per link row,
`{"target_id", "target_kb", "relation", "note"}`. An item for a Markdown
link to an entry file (#1723) also carries `target_path`, the KB-relative
path the link names, and `broken`: `true` when no entry file is at that
path, `false` when one is. A broken item's `target_id` is its path text,
which an unrelated entry's hand-set id may equal, so `broken` is the
signal to read; an item for a link that names an id carries neither field
(#1765).

A single task (`pyrite task get`, MCP `task_status`) returns the task
detail dictionary with `body` included directly from the file. Over the
MCP chunk default, MCP returns ADR-0034 truncation markers as `kb_get` does.

A single entry is read from its file as the file is now, so an edit made
since the last `index sync` is in it; `content_hash` is the SHA-256 of the
bytes that read. Lists and search are index reads and may lag.

`"content_hash": null` means one of two things. On a single-entry read it
means the entry has no file (a row only). On a list result it means the
hash was not computed: `GET /api/entries`, `GET /api/collections/{id}/entries`,
`POST /api/collections/query-preview` and the daily-note routes when they
answer from the index build their entries from index rows, which carry no
hash. Read the entry by id for its hash.

### `load_problems` and `ENTRY_UNREADABLE`: unreadable or unloadable files

`ENTRY_UNREADABLE` (HTTP 422 on REST, exit 1 on CLI, `error_code` on MCP) is the
one code for every file inside a KB that exists on disk but cannot be read or
loaded:

1. **Unreadable or unparseable files (#777):** broken YAML frontmatter,
   non-UTF-8 bytes, unreadable file permissions (e.g. mode `000`), duplicate
   YAML keys, non-mapping frontmatter roots (moved from `VALIDATION_FAILED` per
   maintainer decision 2026-10-23), or an unparseable `__collection.yaml`. Every
   id-resolving read and write (`get`, `pyrite-read get`, `update`, `delete`,
   `rename`, `link` source and target, `backlinks`, REST `GET`/`PUT`/`PATCH`/
   `DELETE /api/entries/{id}`, MCP `kb_get`/`kb_read_body`/`kb_update`/
   `kb_delete`/`kb_link`) answers `ENTRY_UNREADABLE` with the KB-relative path,
   line/column when available, and `candidates` (`[{path, reason, matched_by,
   line?, column?}]`), never `NOT_FOUND`. An explicit `id:` line takes precedence
   over the filename; a readable holder always wins over an unreadable candidate;
   multiple unreadable candidates are all listed. Symlinks outside the KB root
   and hard-linked files remain `NOT_FOUND` (2026-11-10 decision). Over REST and
   HTTP MCP, parser/codec text is withheld (`the server log has the details`,
   ADR-0052 N3) while the KB-relative path and Pyrite-formatted line/column are
   shown. `create` colliding with an unreadable file still returns `ENTRY_EXISTS`
   and notes that the existing file cannot be read.
2. **A file its declared type cannot load (ADR-0042 decision 8a):** its
   frontmatter parses to a mapping and the declared type's loader refuses it: a
   value it will not convert (a `backlog_item` with `rank: .inf`), a shape it
   will not hold (a `task` whose `metadata:` is not a mapping), or a plugin
   loader's own check. Pyrite reads such a file partially and writes it not at
   all.

**Reads.** `kb_get` (the entry dict), `pyrite get`, `pyrite-read get` and REST
`GET /api/entries/{id}` return the entry as the type it declares, with a
`load_problems` list. The key is present only then.

```json
{
  "id": "x", "entry_type": "backlog_item", "title": "T",
  "load_problems": [
    {"field": "rank", "rule": "load", "severity": "warning",
     "message": "rank: cannot convert float infinity to integer"}
  ]
}
```

- **A refused field is absent, never a default.** `rank` is not in the reply
  (not `0`), and a refused `status` is not `open`. REST leaves a refused
  column out of the reply too (`metadata` is absent, not `{}` or `null`, when
  the whole `metadata:` was refused; likewise `tags`, `participants` and
  `sources`). GET and POST `/api/daily/{date}` follow the same rule for an
  existing note (#1490). A list is never `null`: `tags`, `participants`, `sources`,
  `outlinks` and `backlinks` are lists when present, and the ones `load_problems`
  does not name keep the value the read gave them or the empty list, so a
  client may read `.length` of any of them and must treat an absent one as
  "refused". `field` is the file's key; a
  value under `metadata:` is `metadata.rank`, and the field is then absent from
  the top level and from `metadata`.
- **A refusal no field explains** (a `title` that is a list, a key the loader
  requires) answers `ENTRY_UNREADABLE`, never "not found".
- **Batch reads** (REST `POST /api/entries/batch`, MCP `kb_batch_read`, and CLI
  `pyrite batch-read`) report any requested ID whose file exists on disk but
  cannot be read or parsed (`ENTRY_UNREADABLE`), does not load as its declared
  type (`ENTRY_UNREADABLE`), or whose loadable frontmatter cannot be modelled
  (`VALIDATION_FAILED`) under `unreadable` instead of `not_found`, as
  `{"entry_id", "kb_name", "code", "message"}` (#1854, #777).
  An ID in a registered KB whose **folder is gone** (#2403) is listed there too,
  with `code: "KB_UNREADABLE"` and the resolver's message (never a path; for a
  gone folder it names the KB, while the sentence for a folder the operating
  system refused is fixed and does not): MCP `kb_batch_read`, REST
  `POST /api/entries/batch` and CLI `pyrite batch-read` answer per pair, never
  refuse the whole call, and still read every other pair.
  The gone-KB pairs come first in `unreadable`, in request order.
  The `unreadable` key is present only when non-empty; a truly absent ID and an
  ID in a KB the caller may not read both stay in `not_found`. CLI `batch-read`
  counts unreadable IDs as failed (exit 3 on partial, exit 1 when none loaded).
- Lists, search and counts have no row for the file; `pyrite index sync` and
  `pyrite index health` list it as malformed, with its path and the loader's
  message.

**Writes.** Every write to the file is refused with `ENTRY_UNREADABLE` (CLI
exit 1, REST 422, MCP `error_code`), and nothing is written: an update (REST
`PUT`/`PATCH`, MCP `kb_update`, CLI `update`), an echo of a read (it carries
`load_problems`, which is set aside, and is refused like any other update), a
delete, a link from it, a rename of it, a task claim, start, finish, update,
checkpoint or reset, and a plugin's write through `ctx.kb_service`. A request that would
change nothing is refused the same way. No validator or hook is run, so none
judges a value the file does not hold. The message names the file by its path
relative to the KB, the declared type, the refused fields and the loader's
message. The loader's message is shown to the local process (the CLI, stdio
MCP); a network caller (REST, MCP over HTTP) gets `the server log has the
details` in its place unless the loader raised a Pyrite error, as for any text
Pyrite did not write (ADR-0052 N3): a type's loader is code (a plugin's, a
library's), not a parser given only the file's bytes. The same holds for each
`load_problems[].message`. Over the CLI:

```text
items/x.md does not load as its type `backlog_item` (refused: rank; cannot
convert float infinity to integer). Pyrite reads it but writes nothing to it
until the file is fixed by hand.
```

Repair is by hand (or by an explicit repair command, ADR-0042 decision 7);
there is no ordinary update that repairs. A rename of *another* entry leaves
such a file's `[[links]]` as they were and lists it under `files_skipped` with
this reason. `qa fix` records the file's fixes as failed and goes on; a bulk
link fails that source's items and goes on; `export site` names the ids it
left out.

### Backlink rows

Each row in `backlinks` (and in `pyrite backlinks`, MCP `kb_backlinks`) reads
from the entry's side, with three relation fields:

| Field | Reads as | No inverse declared (`informs`) | Declared after the row was indexed |
|---|---|---|---|
| `forward_relation` | what the source's file says, source → this entry, as written | the relation itself (`informs`) | the relation itself |
| `relation` | this entry's relation to the source (the inverse stored in the index when the link was indexed) | `related_to` | stays `related_to` until the source is reindexed |
| `inverse_relation` | the declared inverse of `forward_relation`, looked up when the query runs | `null` | the declared inverse (`informed_by`) |

`inverse_relation: null` means no inverse is declared for that relation. That
is true of an undeclared custom relation. Core-written `transclusion` (for
`![[...]]`) and `references` (object-reference fields) have the declared
inverses `transcluded_by` and `referenced_by`; those reverse names are declared
too. The legacy spelling `related` is an alias of `related_to`, with
`inverse_relation: related_to`. `forward_relation` still preserves the spelling
in the source. Existing stored rows are not rewritten: their `relation` can
remain `related_to` until reindexing, while `inverse_relation` already reports
the current declared inverse. A plugin declaration of the same name takes
precedence over a core declaration, as for other relationship types.

A stale row is the last column: a plugin declares `informs` after the link was
indexed. `relation` is a stored column and keeps `related_to`;
`inverse_relation` is computed per query and already gives the declared
inverse. When the two disagree, `inverse_relation` is the current one.

The table output (`pyrite-read backlinks`, `pyrite backlinks --format rich`)
shows `relation` as "Relation" and `forward_relation` as "Written as".

There is one row per link the source writes, not one per source (#1009). Two
links are one row only when they have the same target (as the text the index
stores an id as), the same resolved KB, the same relation and the same
`kb:` prefix as written. So a source that links an entry with `[[ops:x]]`
and `[[ops-kb:x]]`, or with a frontmatter `links:` item and a body `[[x]]`,
appears twice in that entry's `backlinks`, once per link; `[[x]]` written
twice, or `[[x]]` and `[[x#Heading]]`, is one row (the heading is not part of
the key). `![[x]]` is one row, relation `transclusion`.

The web panel and the `backlinks` table list each source once, with each of
its links' relation in the row; the graph draws one edge per pair of entries.

The row also carries `prefix`: the `kb:` prefix the source wrote, exactly as
written (`null` for a row indexed before #980). It is what tells `[[ops:x]]`
from `[[ops-kb:x]]` in a row, so a reader that merges rows keeps it in the
identity — the overlay backend merges the main and overlay stores and used to
collapse those two back into one (#1062).

A link's target is compared as the text the index stores an id as (#1022):
`target: true` in a file is the id `"1"`, so `pyrite link src 1`, MCP
`kb_link` with `target_id: "1"` and `links bulk-create` find it and write
nothing, while `target_id: "True"` names a different id and is a new link. The
KB is compared as it resolves (`kb: ops`, the shortname of `ops-kb`, is the
link `--target-kb ops-kb` asks for), whatever prefix the file wrote.

`outlinks` rows carry one field, `relation`, which is the forward relation.

### Resolved: does the target exist for this caller?

Every `outlink` and `backlink` row also carries `resolved: true|false` (#64):
whether the target exists *for this caller*, the same field `kb_link` and
`pyrite link --allow-dangling` report on write. A backlink row is never
unresolved -- the row exists because the source exists and the target is the
entry being read.

On an `outlink` whose `resolved` is `false`, the row also carries
`resolved_in_kbs`, a list of KBs (sorted) the target id exists in that this
caller can read: a dangling `[[widget]]` whose id lives in both `ops` and
`research` reads `"resolved_in_kbs": ["ops", "research"]`. A caller who can
read neither KB gets `[]` -- an unreadable copy is indistinguishable from a
missing one (ADR-0037, section 4). A `resolved: true` row carries no
`resolved_in_kbs`.

`pyrite link --allow-dangling --bidi` to a missing target writes the forward
link and cannot write the inverse on an entry that does not exist: the run
ends `partial` (exit 3) with the inverse in `failed`.

`resolved` is computed when the link is read, so a forward reference written
with `--allow-dangling` flips to `true` the moment its target is created, with
no rewrite of the link itself.

Through the multi-user overlay (experimental) the answer is the overlay
reader's: a target held by either the shared index or the user's pending edits
resolves a link held by the other, and `resolved_in_kbs` names the readable KBs
holding the id in either. A row's `title` is null exactly when `resolved` is
`false`. A target that a change set created and then deleted is unresolved
again; a target held by main and deleted in a change set still resolves, as
`get_entry` still finds it (the overlay has no tombstones yet).

## Task start and finish

`task start` (CLI), `task_start` (MCP) and `POST /api/tasks/{id}/start` (REST)
return one dict, `TaskService.start_task`'s (#1685). A start that won:

```json
{
  "claimed": true,
  "task_id": "fix-typo",
  "assignee": "alice",
  "status": "in_progress",
  "task": {"id": "fix-typo", "title": "Fix typo", "body": "...", "...": "the single-entry read"},
  "parent": {"id": "docs", "title": "Docs", "body": "..."}
}
```

`parent` is `null` for a task with none. The two bodies share one response
budget and are bounded as in [Body truncation](#body-truncation). A lost start
is a lost claim's dict unchanged: `{"claimed": false, "error": "...",
"current_status": "in_progress"}`, CLI outcome `nothing` and exit 1, MCP and
REST a result (not an error); an id the index does not hold is answered the
same way (`claimed: false`, `error`, `error_code: "ENTRY_NOT_FOUND"`, no
`current_status`), as claim answers it.
A retry of a task the caller holds as `claimed` moves it on only while the
caller still holds it: a claim someone else took meanwhile is a lost start
whose `error` names the current holder, and nothing is written.
Refusals that are errors, not results: an entry that is not a task
(`VALIDATION_FAILED`), a task held by another account (`FORBIDDEN`, claim's
holder rule), a file its type cannot load (`ENTRY_UNREADABLE`) and an unknown
KB (`KB_NOT_FOUND`). The file write records two `status_change_log` items,
`{date, from, to, by}`: open → claimed and claimed → in_progress, `by` the
assignee.

`task finish` (CLI), `task_finish` (MCP) and `POST /api/tasks/{id}/finish`
(REST, query `?kb=<kb>`, JSON body `{walk?, reason?, by?, operator_override?}`)
return `TaskService.finish_task`'s dict: `{"finished": true, "task_id",
"status": "done", "path": ["claimed", "in_progress", "done"], "status_reason",
"by", "override"}`, with one `status_change_log` item per edge of `path`
(`comment` is the reason, when one was given).

Finish requires the caller to hold the task; operators have an explicit
override. The caller is `--by` (MCP/REST: `by`, else the signed-in account)
and must be the task's assignee; the items record it as `by`. The operator
(the CLI, stdio MCP, an operator key) may finish a task it does not hold with
`--operator-override` (MCP/REST `operator_override: true`): the items record
`by: "operator"` and `override: true`, and the result `"by": "operator",
"override": true`. The override is never implied by a missing or empty
caller, and is refused for anyone but the operator.

A refusal writes nothing and is (CLI exit 1):

- `FORBIDDEN`: the caller does not hold the task (another caller, or none),
  or asked for the operator override without being the operator. The message
  names the holder rule and who holds the task. The write also rechecks the
  holder in the file it replaces, so a task that changed hands meanwhile is
  refused (`VALIDATION_FAILED`, naming the holder).

- `VALIDATION_FAILED`: the task is already `done`; a status with no path to
  `done`; a task nothing holds (`open`, or a path through it, as from
  `failed`); a path of more than one edge without `--walk` (`walk: true`; the
  message names the path); an edge the workflow refuses (the KB's declared
  `state_machine` where it has one, else the core table); an entry that is
  not a task; and a stale read: the task's status changed between the read and
  the write ("the file's status is ...; read the task again and retry").
  Retry after a stale read; the others need a different request.
- `ENTRY_NOT_FOUND`: no task with that id in the KB.
- `ENTRY_UNREADABLE`: a file its type cannot load.

The holder rule guards `task finish` on the CLI, MCP and REST
(`POST /api/tasks/{id}/finish`); the generic `PATCH /api/entries/{id}` is
unchanged and is not `task finish`.

## Server paths: what a network caller is told

Only the local process sees a server filesystem path (ADR-0052 decision
5). Every answer **or refusal** to a network caller (REST, MCP over HTTP),
at every tier and role, an operator key and an admin user included, names a
file by its **KB-relative** path, never an absolute path or the KB root. One
constructor decides it (`pyrite/utils/kb_files.py`, `location_for_caller`).

**Who is the local process.** A call that has bound
`services.acting.local_process(True)`: the roots of `pyrite`, `pyrite-admin`
and `pyrite-read` bind it for every command, and stdio MCP binds it for the
local principal. A REST request and an MCP call over HTTP unbind it.
**Python code that embeds Pyrite and binds nothing is treated as a network
caller** -- it gets KB-relative paths and no KB `path` -- because that is
the safe default when nobody said who is asking. Such code binds
`local_process(True)` for the operator's own view:

```python
from pyrite.services.acting import local_process

with local_process(True):
    entry = svc.get_entry("one", kb_name="notes")  # file_path is absolute
```

| Field | Local process (CLI, stdio MCP) | Network caller (REST, MCP over HTTP) |
|---|---|---|
| an entry's `file_path` (`get`, list, search, recent, batch read, export, collection query-preview, MCP resources and prompts, `kb_create`/`kb_update`) | absolute, as before | the KB-relative POSIX path (`notes/one.md`); **absent** when the file resolves outside its KB root |
| a KB's `path` (`GET /api/kbs`, `GET /api/kbs/{name}`, `GET /api/kbs/{name}/health`, `/api/stats` and `kb_stats`, `kb_list`, `kb_registry_health`, `pyrite://kbs`, ephemeral KB create and list) | absolute, as before | **absent** |
| index `skipped[].path` and `malformed[].path` (sync, reindex) | as before | KB-relative; absent for a file in no KB root (a link out) |
| QA rows' `path` (`frontmatter_unmodellable`, `field_spelled_twice` and the other per-file rules) | as before | KB-relative |
| `kb_manage` `discover` rows | `{name, path}` | `{name}` only |
| the refusal for registering a KB outside `settings.kb_roots` (`KB_PATH_NOT_ALLOWED`: `POST /api/kbs`, `kb_registry_add`) | not raised: the local process registers any path | fixed text naming no root; the operator tells an admin where KBs may go |

**Absent, not null.** `KBInfo.path`, `KBHealthResponse.path` and
`EntryResponse.file_path` are optional and left out of the JSON when there
is nothing the caller may be told; a client treats a missing key as "not
given". `KBHealthResponse.path_exists` stays: it says whether the root the
operator configured exists, and names no path. A REST create still answers
`file_path: ""`.

**Stated limits.** A signed-in user's read through their own worktree
overlay (a change-set KB) reads the worktree's file, which is outside the
configured KB root: for a network caller its `file_path` is absent, not
KB-relative to the worktree. A commit's file list (`$.files[]` of the commit
answers) and its `skipped[].path` are KB-relative (see [KB commit
answer](#kb-commit-answer)).

**Not changed by this:** an entry's own fields (a software-kb component's
declared `path:` is entry data and comes back as written); text inside entry
bodies; repository `local_path`/`path` (relative to the workspace root, #195);
`PyriteConfig.to_dict` (the operator's file).

## Entry row shape

These readers return entry rows from the index in one shape, whatever the
surface (MCP, `--format json`, REST) and the backend (SQLite, Postgres): the
list and find tools (`kb_list_entries`, `kb_recent`, `kb_batch_read`,
`kb_find_by_status`, `kb_find_by_assignee`, `kb_find_overdue`,
`kb_find_by_location`), search (`kb_search`, keyword and semantic legs),
folder collections, and the single read (`kb_get`). Each reader keeps its
own set of keys: shaping adds none. Where a row carries one of these, it has
this type:

| Key | JSON type |
|---|---|
| `metadata` | an object; `{}` when the entry has none |
| `aliases` | a list; `[]` when the entry has none |
| `importance` | an integer (or `null`) |
| a field the type declares, held in the `metadata` bag (a backlog item's `rank`) | at its own name too on the list readers (`kb_list_entries`, `kb_recent`, `kb_batch_read`) and the single read; search and the finds return only the columns they select, so there it is in `metadata` alone (the keyword search row's `rank` is its score) |
| a column field (`priority`, `status`, `assignee`, `due_date` ...) | by the type's declaration (`KBSchema.type_fields`: kb.yaml, plugins, and a task's own `priority`, a number); see below |

How a column field reads. A field declared a `number` reads as a number when
the stored text is a plain ASCII whole number or decimal, with an optional
leading minus (`7`, `2.5`, `-7`, `-1.5`): no plus sign, no surrounding space,
no leading zero, no exponent, no digits from other scripts, and a decimal only
when that text is the number's own `repr` (`7.50` and `0.10` stay text). Any
other text (`"007"`, `"+7"`, `"-0"`, `"1e3"`, `high`) reads as that text. A task's `priority` is declared a number, and its column holds
the task model's integer (`coerce_task_priority`: a word on the 1 to 10
scale, any other non-integer the default 5), so every spelling of it reads
as that integer in index rows and `task_list`, which are derived; a single
read (`kb_get`) returns the file's own value and names the integer under
`derived` (#2376). A field declared a
`checkbox` reads the stored `1`, `0`, `true` or `false` as a boolean. Every
other field, and one the type does not declare, reads as text. Every backend
stores a float in an indexed TEXT column as the text the current YAML loader
round-trips: ruamel's spelling of a finite `ScalarFloat`, or Python's `repr`
for any other float. That text is the file's spelling when the loader
reproduces it (`7.0`, `7.50`, `0.10`, `0.00001`, `1e-05`, `1.5e10`, `.5`,
`+7.0`, `007.5`, `1E5`, `7.`). A reproduced spelling whose stored text is the
number's own `repr` (`7.0`) still reads as that JSON number on both SQLite
and Postgres. A reproduced spelling whose stored text is not that `repr`
(`7.50`, `0.00001`, `1e-05`, `1.5e10`) reads as that string on every reader
and backend. A spelling the loader does not reproduce is stored and read as
the loader's text, not the file's: `1_000.5` is stored and read as `01000.5`.
Writing that loader text back, on a field declared `number`, leaves the
file's bytes unchanged (the write compares the same loader text, so echoing
`7.50` or `01000.5` does not respell the file, #1697). A field the type
does not declare is not covered by it.

What a caller reads from a single-entry read (`kb_get`, `pyrite get`,
`pyrite-read get`, REST `GET /api/entries/{id}`), sent back as that one
field (MCP `kb_update`, `pyrite update -f`, REST PATCH), leaves the file as
it was (#2376, #1696): for every key the file carries, the single read
returns the file's own value, and the type's reading (a number, a task's
integer priority, a checkbox's boolean) is under `derived`. A read never
writes anything. `qa validate` still reports a number written as text
(`number_as_text`, saying what Pyrite reads it as) and a task priority that
is not a whole number (`task_priority`).

The `events` list from `pyrite timeline --format json`, `pyrite-read timeline
--format json`, `kb_timeline`, and `GET /api/timeline` contains dated entries
of every type. A row has a non-empty `date`, its `entry_type`, and its
effective `status` (`null` for an index row with no status). For example, a
task whose children are all resolved can appear as `done` while its file
still says `open`. Date and location in the timeline projection use stored
text. Rich CLI tables also show type and status. (#1505)

The type-specific tools (`task_*`, `sw_*` and the other plugin tools) return
their own dicts, not index rows. (#1503)

## Body truncation

Entries with large bodies may come back chunked. When truncated, the
entry dict gains:

```json
{
  "body": "...(chunk, not the full body)...",
  "body_truncated": true,
  "body_length": 15234,
  "body_offset": 0,
  "body_chunk_size": 4000
}
```

`body_truncated` is only present when truncation actually happened —
don't assume its absence means anything other than "not truncated".
Use `kb_read_body` (offset-based continuation) to read past the first
chunk; stop once `body_offset + body_chunk_size >= body_length`.

The four keys survive a `fields` projection that kept `body`: a bounded
body always arrives with the means to tell it was bounded (ADR-0034 rule
2). A projection that excluded `body` carries none of them.

A **preview row** is not a chunk. A row that carries `body_preview` instead of
`body` (the related entries `sw context-for-item` returns) gains only
`body_truncated` and `body_length` when the preview was shortened. The preview
always starts at offset 0 and is not a place to continue from: read the whole
body with `kb_get`, or `kb_read_body` from offset 0.

## Declared meta: `omitted` and writing it back

A KB opts in by declaring, per type, which fields and sub-keys are meta in its
own `kb.yaml` (#2568, ADR-0055 3a.1):

```yaml
types:
  claim_note:
    meta_fields:
    - revision_log        # a whole field
    - claims[].outcome    # a key of every item of a list, on its split list
    - claims[].checked
    - review.agent_note   # a key of a mapping
```

Write the list in block style: `[claims[].outcome]` in a flow list is not YAML.
These three kinds are all a declaration can be; a deeper path
(`review.agent.note`, `claims[].a.b`) is refused. **A KB, or a type, with no
`meta_fields` gets every read, write and result exactly as before** (ADR-0055
recorded decision 29); `[]` takes a type back out. `meta_fields: defaults`
(top-level or per type, #2569) opts in to the merged defaults: the core
model's (`created_at`, `updated_at`, `reviews`, `qa_assessments`; a task adds
`status_change_log`, `agent_context`, `evidence`, `checkpoints`) and each
plugin's `get_meta_field_defaults()` for that type. A type's own list replaces
them; `orient`, `kb_orient` and `index health` show, per type, the list in
effect and the defaults it left out. A writer name (`checkpoints`, `reviews`,
`qa_assessments`) the type also declares as a field of its own is refused as
ambiguous. A never-meta key (`id`,
`type`, `title`, `body`, `links`, `tags`, `date`, `status`, `summary`,
`sources`, `claims`, `corrections`, `aliases`, `assignee`, `assigned_at`,
`lifecycle`, `_schema_version`) cannot be declared whole. A key of a list's
items can be declared only if it is on that field's split list (`sources[]`:
`verified`, `verified_date`, `verified_by`, `archive_url`, `confidence`;
`claims[]`: `outcome`, `checked`, `read`, `found_by`, `verified_by`; every other
list, never-meta or not: none, so `steps[].done` is refused, #3021). A plugin
may define a split list for any list in its own types, never for one of
core's; no plugin hook exists yet, so today no plugin list has one. An
index (`sources[0].verified`, `claims[-1].outcome`, `claims[ 0 ].outcome`) or a
missing `[]` (`claims.outcome`) is refused. The message gives the `[]` spelling
only where the list has a split list; for one that has none (`steps[0].done`,
`steps.done`) it says so and suggests no spelling. A bracket
that is not an index (`claims[abc].outcome`) cannot be read. `metadata` itself
(whole, or `metadata[].x`) is refused: it is the bag of custom fields, so
declare the field inside it (`metadata.review` or `review`). Checks run on
the canonical key (`metadata.status`, or an alias of `title`, is `status` or
`title`). A refused declaration is an error in `pyrite schema validate`
(`schema_meta_fields`) and is ignored everywhere else. `x.y` on a field the
type does not declare is a warning there: whether `x` is a mapping is then read
per entry, and where it holds a list nothing is left out. The lists are
`conformance/meta-lists.json`.

**Bounded reads leave declared meta out and name it.** Every MCP read that
bounds a body (`kb_get`, `kb_batch_read`, `kb_list_entries`, `kb_recent`,
`kb_search` rows, `task_status`, the entry resources and prompts) leaves out
the declared fields and sub-keys, wherever the read spells them (top level,
the `metadata` bag, `derived`), and lists each one it left out, by path, under
`omitted`, beside `derived` and the body markers:

```json
{"id": "c1", "metadata": {"claims": [{"id": "k1", "type": "number", "value": "7"}],
                          "review": {"score": 3}},
 "omitted": ["revision_log", "claims[].outcome", "claims[].checked", "review.agent_note"]}
```

`omitted` names only what the entry carries; with nothing left out the key is
absent. A field named in `fields` is returned whole, sub-keys included
(`fields: ["sources"]`); a field the type does not declare reads in the
`metadata` bag, and `fields: ["metadata"]` returns the bag whole. Core and
plugin defaults change no read: `created_at`, `updated_at` and a task's
`agent_context` are where they were. `pyrite get`, `pyrite-read get` and REST
`GET /api/entries/{id}` are not bounded (they return whole bodies) and stay the
full read, with no `omitted`.

**A bounded read sent back writes nothing for what it left out**: an omitted
field is absent from the request, and absence is not "unset". On a type that
declares `meta_fields`, MCP `kb_update` sets a top-level `omitted` aside and
lists it in `ignored` when its value is one a read could have given (a list of
that type's declaration names); any other value, and `omitted` on any other
type, is an ordinary custom field, as before.

**Every write that replaces a value a declared sub-key lives in is judged**,
so writing back a bounded read never drops one:

| Declared | A bounded read strips | Writes judged here | Not judged (and why) |
|---|---|---|---|
| a whole field (`revision_log`) | the field | none needed: the field is absent from the request, and absence is not "unset" | `--unset revision_log`: the caller's explicit removal |
| `list[].key` (`claims[].outcome`) | the key from each item | a whole-field set of the list; a set of one item by path (`claims[0]={...}`); an item `remove` | `--unset 'claims[0]'`: the caller's explicit removal; a set deeper than the item (`claims[0].value`) replaces no value the key lives in, so it keeps it |
| `mapping.key` (`review.agent_note`) | the key from the mapping | a whole-field set of the mapping (`review={...}`, also spelled `metadata.review`) | `--unset review`; a set of another key by path (`review.score`) keeps it |

Each judged write compares the file's value with the caller's. An item is
matched by its record key (a source's `url`, else its `title`; any other
item's `id`; one item set by path is matched by the item the write replaces,
so `claims[-1]` is the last item, as the write reads it) and then by its
`item_match_hash`: `sha256:` over the RFC 8785 canonical JSON of the value as
YAML 1.2 core values, with every split-list key left out and, for a mapping,
its declared sub-keys left out too, since a bounded read stripped them. It is
not `value_hash` (ADR-0055 3.2): `value_hash`
leaves out the closed split-list keys only and never reads `kb.yaml`
(recorded decision 23); on a list's items the two are equal. No
surface returns either hash in 0.27.2. The conformance vectors for
`value_hash` are `conformance/meta/hash/` (#2597):

- **unchanged** (an equal hash, or a value equal by ADR-0042 decision 3, which
  covers a YAML timestamp with an offset that JSON sends back as its text): the
  file's own item or mapping is kept, byte for byte, with its declared
  sub-keys; a sub-key the update names is the caller's write;
- **a changed value**: refused, `META_ITEM_UNMATCHED` with `reason:
  value_changed`, unless the update names each sub-key the file carries there.
  `null` clears it (the key is not written); any other value is written; a
  value equal to the stored one, beside a changed value, is an echo of the old
  check and counts as not sent. 0.27.2 writes nothing under `.kb/meta/`; #2591
  (0.28) keeps the old check as a stale record instead of refusing;
- **left out**: no item of the update has the key (`key_not_in_update`), or
  several items in the file share it and the hash singles out none
  (`key_ambiguous`, whether or not the update has an item left for it):
  refused.

Each row's `suggestion` is a command that works: a `remove` sending the keys
that tell the item from the others sharing its key (also given as the row's
`remove`), or, for an item with no key or where no remove singles it out,
`--unset 'claims[<i>]'` (the row's `unset`; never for `sources`, whose paths are
managed). A mapping's only way on is to clear the sub-keys.

An item or mapping that holds `.inf`, `.nan`, an integer outside ±(2^53 − 1), a
datetime without an offset, a non-string mapping key or a string that is not
valid Unicode (a lone surrogate) has no canonical JSON, so no hash: such an update is refused
`VALIDATION_FAILED` with the row `{field, rule: "value_unhashable", index, key,
reason}` (`reason`: `non_finite`, `integer_out_of_range`,
`datetime_without_offset`, `non_string_key`, `invalid_string`,
`unsupported_value`). A duplicate key never gets this far: the file does not
load.

**An item `remove` from such a field matches by record key.** The caller's
item gives the key; every other key it sends must equal the stored item's,
and keys it leaves out are not compared, so `{"id": "k1"}` from a bounded read
removes `k1`. The result names it under `removed` with the sub-keys it carried.
Several items equal in every key: the first goes. Several that differ:
`META_ITEM_UNMATCHED`, `key_ambiguous`, one row per matching item, each with
the `remove` that singles it out; the top-level `suggestion` lists them all and
favours none. None: nothing written, `"outcome": "nothing"`, `not_found` (CLI
exit 1). An item with no key is matched whole, as before, and a miss is
reported the same way. Fields with no declared sub-keys keep today's `remove`,
which answers `changed: false` when nothing matched.

**Sources** stay refused as a whole-field set and at any path below
(`--unset 'sources[0]'`; `VALIDATION_FAILED`, rule `managed`). On a type that
declares a `sources[]` sub-key the refusal's `suggestion` (REST `hint`) names
the item path: `--append 'sources={...}'` to add, `--remove 'sources={"url":
"<url>"}'` to drop by key, both to change a citation. On any other type the
refusal is today's, word for word.

### Declared meta read from `.kb/meta/`: `kb_meta`

Pyrite reads each opted-in entry's ledger, `.kb/meta/<ledger name>.jsonl`
(the layout: [`docs/kb-format.md`](kb-format.md#layout)),
and returns the meta rebuilt from it under **`kb_meta`**, beside `derived`
and never merged into the fields (#2569, ADR-0055 3a.4, 3a.7). Every
single-entry read carries it: `pyrite get --format json`, `pyrite-read get`,
MCP `kb_get` and REST `GET /api/entries/{id}`. An entry whose type has not
opted in has no `kb_meta`, and its read is byte for byte what it was.

```json
"kb_meta": {
  "ledger": {"name": "river-survey.jsonl", "read": true},
  "fields": {"sources": [{"verified": true, "verified_date": "2026-02-01"}, {}, {}]},
  "unknown": ["sources[1].verified", "sources[1].verified_date", "claims[0].outcome"],
  "records": [{"id": "r-0001", "ts": "...", "author": "...", "kind": "work_log",
               "target": "entry", "note": "...", "status": "history"}],
  "stale": [], "orphaned": [], "duplicates": [], "both": [], "skipped": []
}
```

- `ledger`: the file's name and whether it was read. When it was not,
  `reason` says why, and the rest is an empty rebuild: `absent` (normal: no
  ledger, or `.kb/meta/` deleted or ignored), `unknown_meta_format_version`
  (with the value), `shared_by_case` (another live entry's ledger name is equal
  after case folding, decided from the live ids, not the names on disk; `with`
  names it, and records attach to neither) or
  `unreadable`. A single read takes the live ids from the index, so a twin
  file added by hand is seen once `index sync` has indexed it: an id is
  written in a file's frontmatter, not its name, so seeing twins without the
  index would mean reading every file of the KB on every read.
- `fields`: values read from records only, never the file's. A list field is
  a list in the file's item order, each item the sub-keys attached to it (`{}`
  where none did); a mapping field the sub-keys attached to it. A whole field
  made of records (a task's `status_change_log`) is its records' `data.value`
  in line order, or, from a record with `data.shape: "value"`, that record's
  `data.value` whole (what `pyrite kb meta move` writes). One home per field per entry: a value the file carries wins,
  and the record is listed under `both`.
- `unknown`: each declared split sub-key the entry has an item for and no
  one has a value for, as a path (`sources[1].verified`). A null in the file
  is the file's own value (not verified, or cleared) and wins: it is not
  unknown, a record for that sub-key is listed under `both` and supplies
  nothing, and the index column is `NULL`. Unknown is never
  false: the item in the read's `sources` leaves `verified` out, the rich
  read prints `verified: unknown`, and the index's source `verified` column is
  `NULL`. A KB that does not declare the sub-key keeps `0`.
- `records`: the records about the entry or a field as a whole, each
  `status: current` (a `review`, `verification` or `challenge` of the entry,
  or a record about a field, whose `value_hash` is the content's) or `history`
  (no hash; an entry-level `work_log`, `comment`, `sweep` or other record that
  judges nothing, hash or not; a record anchored to a block, a heading or a
  quote; or a record that makes up a whole field). A record written back by
  `pyrite kb meta inline` is `history` with `inlined_by` (the id of the
  `work_log` record with `verdict: "inlined"` that names it), and gives no
  value; one whose sub-keys `inline --field` wrote back only in part still
  gives the others, and is `history` once every one is back. A record a
  later record's `supersedes` names is `history` with `superseded_by` (that
  record's id), gives no value and is never stale. An item or mapping
  record that gives a sub-key the file also carries, and a whole-field
  record whose field the file carries, is `history` with `overridden` (those
  paths, also under `both`): it reads as history, never current, while an
  item record's other sub-keys still attach.
  Other item
  records that attach are not listed here: their values are under `fields`,
  and nothing in the read says which record gave a value. `stale` (key matches, hash does not), `orphaned`
  (no item has the key) and `duplicates` (equal key and hash: attached to
  neither) are each kept and listed, never presented as current; `skipped`
  lists lines that are not records (`{line, reason}`). Records before the
  last `work_log` with `verdict: "deleted"` are not read.

**Batch reads carry the file's own `verified`, never the rebuilt one.**
`kb_batch_read`, REST `POST /api/entries/batch` and `pyrite batch-read` answer
from the index, whose source `verified` column holds the rebuilt value (the
ledger's where the file has none). On a type that declares
`sources[].verified`, each source in a batch row carries the file's own
`verified`, and leaves it out where the file gives none, as the single read's
`sources` do; the answer is the same with `.kb/meta/` present or deleted, and
the ledger's value is the single read's `kb_meta`. A row indexed before this
release leaves `verified` out of every source until the next `index sync`.
Every other type's batch rows are as before.

**`index sync` re-derives the rebuilt column without the entry file
changing.** The column is computed from the entry file and from its ledger,
the live ids that share that ledger by case, and `kb.yaml`'s declaration and
`meta_format_version`. An incremental sync re-derives a row when any of those
changed since the row was written (a ledger edited, added, deleted or
renamed; a case twin added or removed; the type opting in or out), so it
gives what `index build` gives. Such a row is rewritten and not counted as
`updated`: the entry did not change.

Bounded reads leave `kb_meta.fields` out as they leave the file's declared
meta out, naming what they left under `omitted`; a field named in `fields`
keeps its rebuilt value. `kb_update` sets an echoed `kb_meta` aside (listed in
`ignored`): no read or update writes under `.kb/meta/`; only `pyrite kb meta
move` and `inline` do, when run ([below](#kb-meta-conversion-answer)).
`index health` reports, per opted-in KB, under `checks.kb_meta`: the lists in
effect, an unknown `meta_format_version`, ids that share a ledger by case,
names that are not ledger names, ledgers with no entry, and stale, orphaned,
duplicate and doubled records; a KB that has not opted in gets one
`not_opted_in` row only when `.kb/meta/` exists. None of these rows changes the
health status or the exit code.

### Links qualify answer

`pyrite links qualify -k <kb>` (experimental, #2607;
[how-to](links.md#qualify-bare-links-that-another-kb-holds)) answers, as a dry
run or with `--apply`:

```json
{
  "kb": "notes", "dry_run": true,
  "files": [{"path": "river.md",
             "changed": [{"shape": "wikilink", "from": "[[foo|Foo]]",
                          "to": "[[survey:foo|Foo]]", "kb": "survey"},
                         {"shape": "links", "field": "links[0]", "from": "foo",
                          "to": "survey:foo", "kb": "survey"}],
             "left": [{"shape": "wikilink", "from": "[[bar]]",
                       "reason": "ambiguous", "kbs": ["archive", "survey"]}]}],
  "files_changed": 1, "links_changed": 2, "links_left": 1,
  "unreadable": [], "commit": null
}
```

- `files`: each file with a link that is missing in this KB. `path` is relative
  to the KB. A file whose links all resolve is not listed.
- `changed`: the links that gain a prefix, as written before (`from`) and after
  (`to`). `shape` is `wikilink`, `transclusion`, `links`, `references` or
  `object_ref`. `field` is where the value is, and is absent for a link in an
  entry's body. For a `links:` item, whose KB is written in its `kb:` key,
  `from` and `to` are the target and `kb:target`.
- `left`: the links not changed. `reason` is `ambiguous`,
  `missing_everywhere`, `target_not_pinned`, `no_link_prefix`,
  `unpatchable_frontmatter`, `changed_since_read` or `write_refused`. `kbs`
  names the KBs concerned: each that holds the target, and each (this KB
  included) with a file or folder that was not read and may hold it. It is empty
  when none does. `detail`, when present, is a sentence for a person. For
  `ambiguous` it names the unread files or folders, at most three for each KB,
  and the command to run about them; it is absent when several KBs
  hold the target and nothing was unread.
- `unreadable`: files and folders that were not read, as
  `{kb, path, reason, fix}`. `path` is relative to `kb`. `reason` and `fix` are
  those of [`ids unreadable`](#ids-unreadable-every-file-pyrite-cannot-load), or, for a
  `kb.yaml` that does not load, `kb_config_invalid`, `kb_unreadable` or
  `outside_kb_root`. A KB whose folder cannot be listed has `path` `.`. All of
  this KB's are listed: no link is read in them. Another KB's are listed when they
  may hold a target that is missing here. Each link that one of them may decide is
  left, which makes the exit code 3; one in the KB that holds the target in
  another file decides nothing.
- `commit`: the commit's hash, or `HEAD` when git made the commit and its hash
  could not be read; null on a dry run, with `--no-commit`, outside git, and when
  nothing was written.
- `indexing_error`: present only when `--apply` ran and the index of a KB could
  not then be updated: a sentence with the first failure and the
  `pyrite index sync -k <kb>` command for each KB whose index is behind. The rest of the answer stands: `changed`
  was written, and `commit` is the commit that holds it, if one was made.
- It exits 0 (`"outcome": "done"`) when no link is left and the index was updated,
  3 (`"outcome": "partial"`) when a link is left, whether or not others were
  changed, or when `indexing_error` is present, and 1 on an error. `--apply`
  refuses before the first write, naming the files, when a file to be written has
  uncommitted changes (`VALIDATION_FAILED`). `COMMIT_FAILED` means that the files
  were written and that git did not commit all of them, or did not say whether it
  did; the message names the files written and the links left. It is the answer
  whether or not the index could be updated; when it could not, the `suggestion`
  adds the `pyrite index sync` commands.

### KB meta conversion answer

`pyrite kb meta move` and `pyrite kb meta inline` (#2571; the format:
[`docs/kb-format.md`](kb-format.md#moving-meta-out-of-the-files-and-back))
answer, with `--dry-run` or not:

```json
{
  "kb": "my-kb", "action": "move", "dry_run": false,
  "fields": {"sources[].verified": {"entries": 1, "values": 2},
             "review_note": {"entries": 1, "values": 1}},
  "entries": [{"id": "river-survey", "path": "river-survey.md",
               "ledger": ".kb/meta/river-survey.jsonl",
               "fields": ["review_note", "sources[0].verified", "sources[1].verified"],
               "records": ["r-5f0c..."]}],
  "skipped": [{"id": "river-survey", "path": "river-survey.md", "field": "sources[2]",
               "reason": "no_key", "message": "...", "suggestion": "..."}],
  "kept": [{"id": "river-survey", "path": "river-survey.md", "field": "created_at",
            "reason": "timestamp", "message": "..."}],
  "stale": [], "orphaned": [], "uncommitted": [],
  "files": [".kb/meta/river-survey.jsonl", "river-survey.md"],
  "committed": {"commit": "3f2a...", "files": ["..."]},
  "not_committed": []
}
```

- A run longer than 10 seconds prints a progress line on stderr every 10
  seconds (`kb meta move: planned 1200 of 3500 files`); stdout holds the answer
  alone. The lines are for a person: their wording is not part of the contract.
- `fields`: per declaration (`kb.yaml`'s spelling), the entries and values
  converted. `entries[].fields`: the paths converted in that entry.
  `entries[].records`: under `move`, the ids appended (on a dry run, how many
  would be); under `inline`, `records_inlined`, the ids written back.
- `skipped`: each value left where it was, with `reason`: `no_key`,
  `duplicate`, `both`, `unhashable`, `spelled_otherwise`, `spelled_twice`
  (a declared field the file spells twice; the row adds `spellings` and a
  `suggestion` naming `pyrite qa fix`), `empties_mapping`,
  `shared_by_case`, `undetermined_id`, `ledger_unreadable` or `unreadable`
  (`field` is absent for a whole entry; an `unreadable` row has no `id`). A
  file that does not load is skipped as `unreadable` and left as it is, but
  its id still counts: the entry whose ledger it shares by letter case is
  `shared_by_case`. If its YAML parses, that is the id it states, or the one
  Pyrite derives. An entry file whose frontmatter does not parse, or does
  not decode as UTF-8, never has a determined id, even with an `id:` line
  that reads plainly (ADR-0057);
  nor does one that cannot be opened, or a folder that cannot be listed. It
  could share any ledger, so nothing is converted: the file is reported as
  `unreadable`, and each entry that would have been converted is
  `undetermined_id`, its `message` naming the file to fix and
  `pyrite ids unreadable`, which lists every such file. A
  `__collection.yaml` counts the same way. A file with no frontmatter holds no id
  and holds nothing back, whether or not it decodes; a UTF-16 file still
  reads that way (#2700). `kept`: what `move` leaves in place by design, with
  `reason` `timestamp` (`created_at`, `updated_at`), `explicit_null` (a
  value the file writes as null is the file's own statement and is never
  moved) or `empty_list` (a list field with no items: a list is recorded one
  record per item, so there is nothing to record); none counts as a failure.
  `stale` and `orphaned` (`inline` only): the records not written back, as
  `kb_meta` lists them, with the entry's `id` and `path`.
- `files`: the KB-relative files the run writes (on a dry run, would write).
  `committed`: the run's one commit, or null (`--dry-run`, `--no-commit`, or
  nothing to write). `not_committed`: the files written but left out of the
  commit because git ignores them (a KB that lists `.kb/meta/` in
  `.gitignore`, ADR-0055 3.3); the commit holds the rest.
- **Exit codes** ([below](#exit-codes-cli)): 0 when every selected value was
  converted, or there was nothing to convert; 3 (partial) when some were and
  some are listed under `skipped`, `stale` or `orphaned`; 1 when nothing was
  converted and something was listed.
- **Refusals**, before anything is written, a dry run refusing as the real
  run would: a read-only KB (`KB_READ_ONLY`); a KB whose `kb.yaml` declares no
  `meta_fields`, or an unknown `meta_format_version` (`VALIDATION_FAILED`, the
  suggestion naming `meta_fields: defaults`); a file the run would rewrite
  with uncommitted changes (`VALIDATION_FAILED`, naming them); a commit asked
  of a KB outside git (`NOT_A_GIT_REPO`, the suggestion naming
  `--no-commit`); a commit git would refuse (a merge, rebase, cherry-pick or
  revert in progress, a path it cannot commit: `VALIDATION_FAILED`).
- **A run that stops partway** (the disk fails, a file changed after the
  plan read it, the commit fails) answers `INTERNAL_ERROR`, its message
  naming every file written so far. Each was clean before the run, so either
  commit them and run the same command again, which finishes what is left
  (a value already in the ledger leaves the file with no new record; one
  already back in the file is named by the inline record, and what that
  record still gives is restated), or restore them with git to undo.

### `body_chunk_size: 0` in a multi-entry read

`kb_batch_read`, and the other tools that return several bodies, spend a
per-response budget (`PYRITE_BODY_RESPONSE_BUDGET`, default 40,000
characters) in request order. An entry reached after the budget is spent
comes back **in place, with an empty body and the full marker**:

```json
{
  "id": "some-entry",
  "body": "",
  "body_truncated": true,
  "body_length": 50000,
  "body_offset": 0,
  "body_chunk_size": 0
}
```

It is not dropped from `entries` and never appears in `not_found` —
`body_length` is its true length, so a caller can see there was content
and fetch it with `kb_read_body`. A loop that advances by
`body_chunk_size` must treat `0` as "this call returned nothing, ask
again for this entry alone" rather than incrementing by zero forever.

### `batch-read` and a KB it cannot resolve

What a batch read does depends on why the KB cannot be resolved, and not on
the surface for a gone KB.

| The pair's KB | CLI `pyrite batch-read KB:ID` | MCP `kb_batch_read` | REST `POST /api/entries/batch` |
|---|---|---|---|
| **Gone** (registered, folder missing, a file, or a link to nothing; #2403) | Answers per pair: the pair is in `unreadable` with `KB_UNREADABLE`, the other pairs are read; exit `3` (some read) or `1` (none) | The same, in the `unreadable` list | The same, status 200 |
| **Unknown** (not registered, or a shortname) | Refuses the whole call with `KB_NOT_FOUND`, exit `1`, and returns no entry | The pair is in `not_found`, with the entries that are simply missing | The same as MCP |
| **Not the caller's to read** (MCP and REST scopes) | Not applicable: the CLI runs as the local principal | In `not_found`, so an error cannot reveal that the KB exists | The same as MCP |

An unknown KB is refused whole on the CLI because the CLI names each KB as
text the person typed, and a misspelling is better told than reported as a
missing entry; MCP and REST name the KB inside each `entries` item and must not
reveal that a KB exists (`pyrite/server/mcp_server.py`, `_kb_batch_read`). A gone
KB is registered and readable by the caller, so no surface has anything to
hide, and all three answer it the same way (maintainer decisions on #2408,
2026-12-17 and 2026-12-18).

### Writing a body back

**A truncated body is never valid input to a write** (ADR-0034 rule 2).
Every write path that can receive a body — MCP (`kb_create`, `kb_update`,
`kb_bulk_create`, `task_create`, …), REST (`POST`/`PUT`/`PATCH
/api/entries`, `POST /api/entries/import`) and the CLI (`pyrite create`,
`pyrite update`, `pyrite import`) — refuses a request carrying a truthy
`body_truncated` alongside a `body`, with `VALIDATION_FAILED` and
`retryable: false`. Writing back what a bounded read returned would
replace the whole stored body with the chunk you were given.

Assemble the full body first (`kb_read_body` paged by `body_offset`, or a
`body_limit` above `body_length`) and write that, without the marker. To
change other fields without touching the body, omit `body` — a request
carrying the marker but no body is allowed. `body_truncated: false` is
allowed, and is never persisted as entry content.

## Exit codes (CLI)

**One point sets them** (ADR-0046). A command on the outcome contract
returns what happened -- `done`, `partial` or `nothing` -- or raises a
refusal; the root group every command runs inside (`PyriteCLIGroup`, in
`pyrite`, `pyrite-admin` and `pyrite-read`) prints it in the requested
`--format` and exits `0`, `3` or `1`. Its JSON carries an additive `outcome`
key: `"done"`, `"partial"`, `"nothing"`, or `"error"` on the error shape of a
refusal, so a caller that cannot see the exit code can still tell. Every
result is an object, so the key always has somewhere to go.

A command is on the contract when it declares the shared `--format` option.
The commands that are not yet are migrated one slice at a time and keep the
behaviour below until they are; they are named in `tests/legacy_commands/`
(one file per CLI module), which a test keeps equal to the registry. Every
command on the contract shows `PYRITE_FORMAT` on its `--format` in `--help`,
but the sign does not run the other way: `pyrite mcp-setup` has its own
`--format` honouring `PYRITE_FORMAT` and is still legacy. For a command on the
contract the root is also the only way *out*, checked on every run: once the
command's own code has started, anything but a returned outcome or a raised
refusal is answered `NO_OUTCOME`, exit `1`, in the format you asked for. That
covers an exit of its own with any code, a crash (one line naming the
exception; `-vv` shows the traceback), a return of anything else, and any
byte it wrote to stdout itself, which is moved to stderr. So for these
commands, in a machine format:

- stdout holds exactly one document, and its `outcome` agrees with the exit
  code;
- `NO_OUTCOME` means a bug in the command, not in your request: what it did
  is unknown, so check before you retry;
- exit `0` with empty stdout is never an answer. If you see it, the process
  ended without reaching the root (`os._exit`); treat it as a failure.

What the root does not decide: stderr (progress, warnings and deprecation
notices go there; do not parse it for failures), the words of `--format rich`
(a renderer writes for a person; the exit code is still the root's), and
`--help` (exit `0`, human text), which click answers before the command
starts. A usage error (`2`) is answered by the root too, as `USAGE_ERROR`
(below). `-f` together with `--format` is a usage error. Ctrl-C exits
`130`; Ctrl-C or end of input at a prompt is `Aborted!` on stderr and exit
`1`, with no document.

**Check commands** (a command whose answer is a verdict: `kb validate`, `ids
missing`, `index health`, `qa validate`, `protocol check`) exit `0` when the
check is clean and `1` when it fails; warnings never change the exit code
(maintainer, 2026-10-08). `pyrite kb health` exits `1` for a registered KB
whose folder is gone (missing, a file, or a link to nothing), after its
report, which is unchanged (`healthy: false`; `path_exists: false` when
nothing is at the path); any other report exits `0` (#2123; maintainer,
2026-12-14). A check command adopts this when its module
migrates; until then `kb validate` drift exits `2` and `ids missing` `3`.

- `0` — success: **every effect you asked for happened.** A command that
  prints a failure and exits `0` is a bug.
- `1` — refused, or nothing was done: any error surfaced via `cli_error`
  (parses the JSON error shape above from stdout/stderr depending on
  `--format`). A subject that does not exist is a not-found error here, in the
  command's own format, never an empty result (`pyrite backlinks nope` answers
  `ENTRY_NOT_FOUND` today, the class's code; the spelling is #610's). Also a
  batch command that did none of its items (below).
- `2` — usage: an unknown option, a missing argument, a bad choice, an
  unknown command, an unknown `--format`, `-f` together with `--format`. It is
  a refusal like any other: one document on stdout in the format asked for
  (`--format` as typed, else `PYRITE_FORMAT`, else json), with `"outcome":
  "error"` and `error_code` `USAGE_ERROR` (`retryable: false`, a `suggestion`
  naming `--help`), on every command, on the contract or not. stderr carries
  one plain `Error: ...` line for a person, never a Rich box or an ANSI
  escape. Nothing depends on a terminal. The one difference from a refusal in
  the body is the exit code: `2`, not `1`. A `ClickException` that is not a
  usage error (one a command raises) is the same document with `error_code`
  `ERROR` and its own exit code, `1`.
  Two cases are not documents. A bare `pyrite`, `pyrite-admin` or `pyrite-read`
  prints its help and exits `2`, as before (it is help, not an error). And a
  command that is not on the contract and has already printed to stdout when
  it raises the error keeps stdout to its own text: the error is the one
  `Error:` line on stderr, with the same exit code. The root sees writes made
  through `sys.stdout`; descriptor 1 written directly, or a stream a module
  took at import, it does not see. When the format cannot be read from the
  arguments (`pyrite export`, where `--format` means `--target`), the document
  is in `PYRITE_FORMAT`, else JSON.
- `3` — the command ran and did only part of what was asked, or left items
  for a retry. It prints what happened and what did not, so a script reads the
  output instead of repeating the call. For a command that loops over items
  the rule is one function, `exit_unless_whole(failed, done)`: nothing failed
  is `0`, some failed and some were done is `3`, none was done is `1`. A dry
  run that would refuse exits as the real run would.
  - `pyrite create --link a --link b` with a link that does not resolve: the
    entry is kept (a retry answers `ENTRY_EXISTS`), the links that resolved
    are kept, and the output names the `pyrite link <id> <target> -r <relation>`
    that finishes each failed one (always `3`: the entry was written);
  - `pyrite link --bidi` whose forward link was written and whose inverse failed;
  - `pyrite kb commit` that made a commit and left a change out (`skipped`
    non-empty; see the outcome table in "KB commit answer"). Changes left out
    with nothing committed is `1` (`nothing`);
  - the batch commands, by the rule above (done = items written, embedded or
    already fine; `export collection` counts exported entries, `search --files`
    counts files scanned, `repo sync` repos synced): `index embed` and
    `pyrite-admin index embed` (`Errors: N`; the entries stay owed and a rerun
    retries them, so offline with nothing embedded is `1`), `schema migrate`
    (a file whose migrated result its type's loader would refuse is one of
    the errors, named by its KB-relative path, and keeps its bytes; the
    other files still migrate, and `--dry-run` reports it too),
    `index reconcile`, `import`, `links bulk-create`, `export collection`,
    `export site` (done = entries exported, a row that could not be loaded is
    named and counted as left out), `search --files`, `repo sync`, `batch-read`
    (an id not found), `task decompose`
    (every child refused is `1`, `"outcome": "nothing"`),
    `sw prioritize`, `sw migrate-standards`, `investigation bulk-edges` and
    `ftm-import`;
  - `pyrite qa duplicates` that left a KB out of the scan and named it in
    `unreadable_kbs` (#1547);
  - `pyrite index sync`, `pyrite index build` and `pyrite kb reindex`
    count each KB, folder and file they could not reach as failed (done =
    KBs synced): a KB with one folder it could not list exits `3`, and so
    does `kb reindex` of that KB (#1546; see "A folder or file Pyrite cannot
    reach");
  - `pyrite init` that created the KB but could not index it, and
    `pyrite extension install --verify` that installed a plugin that would not
    load (always `3`: the install happened);
  - `pyrite ids missing` (not `ids unreadable`, which is a check: `0` or `1`;
    a file has no `id:`, an empty one, or cannot be
    read) and `pyrite ids pin` (a file or collision group was left, and the
    output says which and why). See `docs/pinning-entry-ids.md`.

  Single-effect commands that fail answer `1`: `kb commit` when the commit was
  rejected (a hook, a staging error, a refused path with its own code such as
  `OUTSIDE_KB_ROOT`) and when changes were left out with nothing committed
  ("No changes to commit" is `0` only when nothing was left out), `task claim`
  and `task start` when the claim is lost (in `--format json` too), `social reputation` when it
  cannot compute the reputation, `investigation network` and `evidence-chain`
  when the answer is an error.

  This amends the 2026-10-02 decision on #303 ("exit codes stay 0/1/2"),
  which `ids` had already outgrown; the maintainer's decision of 2026-10-08
  is recorded on #526. `tests/test_requested_effect_exit_code.py` classifies
  every command that can do part of its job.

### Usage errors raised after parsing

A shared-format command whose body raises a Click/Typer usage error violates
the Outcome contract: the root reports `NO_OUTCOME`, exit 1. A parse-time usage
error is `USAGE_ERROR`, exit 2. This preserves the existing contract rather than
turning a command implementation bug into a caller's parse error. Text or bytes
printed by a contract command before raising are moved to stderr and the result
is still one `NO_OUTCOME` document. Non-contract commands that already wrote
through `sys.stdout` or `sys.stdout.buffer` keep that text on stdout; a subsequent
Click error is a plain stderr diagnostic, with no appended document. Writes
through an independently retained stream or descriptor 1 remain outside this
non-contract counting guard.

### CLI root boundaries (ADR-0046, slice 1)

Shared-format commands require a `PyriteCLIGroup` root; invoking a sub-app
under an ordinary Typer root refuses before its body. The guard drains root
close callbacks before publishing the answer. Cleanup that prints or exits
is `NO_OUTCOME`, rather than a second document or a replacement exit code.
When the body printed and then raised a refusal, stdout remains the one
`NO_OUTCOME` document and stderr retains both the printed text and the refusal.

Legacy plugin commands that return `Outcome` without `OUTPUT_FORMAT` remain
outside the shared-format guarantee: their private `--format` does not select
the renderer, and unsupported `PYRITE_FORMAT` falls back to JSON. A shared
option instead rejects unsupported values as usage errors (exit 2). Plugins
that need the guarantee declare the shared option and mount under the Pyrite
root. See the root's docstring for the other process-level limits.


## `--format` defaults

The rule (#303, decided 2026-10-02) is one shared `--format` option
(`pyrite/cli/output.py`): `json` by default, `PYRITE_FORMAT` sets your own
default (`PYRITE_FORMAT=rich` in a terminal), an explicit `--format`
overrides it, and an unknown format is a usage error (`2`, a `USAGE_ERROR` document). It takes `json`,
`yaml` and `rich`. `markdown` and `csv` are not offered by the shared option:
they exist for the shapes the REST API serves (entries, search results) and
print a Python `repr` for anything else. A refusal is printed in the format
asked for, YAML included. `-f` no longer
means `--format`: where it did it remains accepted until 0.28
and prints a deprecation line on stderr (see
[Deprecated, still accepted](#deprecated-still-accepted)). Each module takes the
shared option when it moves to the outcome contract; the commands not named in
`tests/legacy_commands/` have it. Until then most *read* commands default to `--format json`, `config`
to a rich terminal view, and the write commands are not uniform. The table is
checked against each command's Typer signature by
`tests/test_doc_agent_contracts.py`:

| Command | `--format` | Default |
|---|---|---|
| `create` | yes (shared) | `json` |
| `add` | yes (shared) | `json` |
| `delete` | yes (own option) | `rich` |
| `link` | yes (shared) | `json` |
| `update` | yes (shared) | `json` |
| `rename` | yes (shared) | `json` |
| `import` | input file format, not output | Rich text, always |
| `task create` | yes (shared; `-f` deprecated) | `json` |
| `task get` | yes (shared; `-f` deprecated) | `json` |
| `kb commit` | yes (shared) | `json` |

`index sync` takes the shared option with no default (#1691): asked for
nothing (no `--format`, no `PYRITE_FORMAT`), it answers as it did before it
joined the contract: its result as text, a refusal as one `ERROR [CODE]` line,
and a storage fault (`STORAGE_ERROR`) as the JSON error shape. An asked-for
format applies to the whole answer. For `kb commit`, the default is JSON;
`--format text` is an alias for `--format rich` on that command. For `kb meta
propose`, the default is also JSON and `--format text` is an alias for
`--format rich`; on success, `--format yaml` (or `PYRITE_FORMAT=yaml`) prints
only the bare `types:` snippet (no shared `outcome` envelope, and any unknown
`meta_format_version` message goes to stderr), while refusals stay the shared
YAML document with `outcome`.

A command with no `--format` prints its refusals as Rich text too, so branch
on the exit code, not on JSON, until its module takes the shared option.
`get` and `delete` do not have the shared option yet: `get` keeps
`--format markdown` and `csv`, and `delete` asks a question, which a command on
the contract may not (the prompt rule is still open). On `create`, `update` and `links
bulk-create` the short `-f` is `--field`/`--file`, never `--format`.

### Explicit fields and output formats

Who accepts `fields`, and what each does per format
(`tests/test_fields_acceptors.py` lists them and fails on one that is not
classified):

| Acceptor | CSV, Markdown, Rich | JSON, YAML |
|---|---|---|
| CLI `search`, `recent`, `list-entries`, `batch-read`, `get` (`--fields`) | projected | projected |
| REST `GET /api/search?fields=`, `GET /api/entries/{id}?fields=` (Accept `text/csv`, `text/markdown`, `text/yaml`; YAML is in the JSON column) | projected | projected |
| REST `POST /api/entries/batch`, body key `fields` (a JSON list, cleaned like `?fields=`: spaces and duplicates dropped; `[]` is no projection; a list that cleans to nothing, such as `[""]`, keeps `id` and `kb_name` only; `["a,b"]` is one field named `a,b`, unlike the query-string form, which splits on commas) | projected | projected |
| CLI `search --files`, and the file-search fallback in Rich mode | not projected: it prints its own Rich table (KB, Type, Title, ID) whatever `--format` and `--fields` say, and says so on stderr | same |
| REST `GET /api/entries` | takes no `fields` (the CLI `list-entries` does); the legacy columns, whatever the parameter | same |
| MCP tools | JSON only | projected |

The identity fields `id`, then `kb_name`, are always retained, followed by
requested fields in the supplied order, with duplicates removed. JSON and
YAML omit requested keys absent from a record rather than inventing values.
The one key a projection adds is `entry_warnings`, when the record has it, on
every projected entry reader above (CLI `get`, `search`, `list-entries`,
`batch-read`, `recent`; MCP `kb_get`, `kb_search`, `kb_batch_read`,
`kb_list_entries`, `kb_recent`; REST `GET /api/entries/{id}`,
`POST /api/entries/batch`, `GET /api/search`): a projection never hides that
the reading is not the file's. A single read's `derived` is kept to the
projected keys: `fields=importance` keeps `derived.importance` when there is
one and no other reading, and leaves `derived` out when none of its keys was
asked for; naming `derived` keeps the whole map (#2402). In projected CSV, Markdown, and Rich the
requested columns stay unchanged and the warning sentence is emitted alongside
the output (stderr for CSV; `> Warning` / `Warning:` lines after the table for
Markdown and Rich).

CSV, Markdown, and Rich retain every requested column, even when all records
lack that field; absent and null values are empty cells. A single entry
(`get`, `GET /api/entries/{id}`) is one row. CSV encodes list and
dictionary cells as JSON; ordinary strings, including snippets with quotes,
newlines, or `<mark>` tags, are preserved through standard CSV quoting.
Markdown uses an ordered table (header rule `| --- |`), escaping pipes and
displaying cell line breaks as `<br>`.

Two Markdown shapes change under `--fields`. A single entry
(`get X --fields title,body --format markdown`, or `GET /api/entries/{id}?fields=...`
with `Accept: text/markdown`) used to be a frontmatter block plus the body; it is now a
one-row table with the body flattened onto one line. And an empty result used to be the
line `# Search: q (0 results)`; under a projection it is an empty string. Without
`--fields`, each format keeps its existing rendering.

Rich renders field names and values literally, without interpreting markup. It
is for people: its width is the console's, sized from the terminal when stdout
is a terminal and overridden by an explicit `COLUMNS`. When stdout is not a
terminal (piped or redirected) and `COLUMNS` is unset, Pyrite widens the
console to a finite width (`10,000` columns, well past ordinary tables) so
tables do not squeeze columns blank or fall back to the narrow stacked layout
simply because stdout is not a terminal (#1866).
Scripts should use `json`, `yaml` or `csv`. At the console's width
it prints a table when the `id` column at its widest id, every header, and the
widest character of each column fit whole (measured in terminal cells, so a
wide character counts 2); long values fold onto further lines. When they do not
fit, it prints each record as `field: value` lines, records separated by a blank
line, so a value that itself contains a blank line can look like a record
boundary. Nothing is cut with an ellipsis, and from a console width of 2 no
value is cut; at width 1 a stacked value made of wide characters is dropped,
since a wide character needs 2 cells. A projection never changes the
underlying records. What a command returns when no projection is requested is
that command's default: the whole record everywhere except `search`, whose
default row is the lean one above (#54).

Every format a person reads (rich, markdown, plain text, warning and error
lines) shows a control character from KB content as a visible escape such as
`\x1b` and Rich markup in it as written. `json`, `yaml` and `csv` are for
programs and stay byte for byte: `csv` carries content as it is, by design.

#### Spreadsheet-safe CSV (opt-in)

CSV stays raw by default because scripts depend on the original cell values.
When opening a file in a spreadsheet, choose the spreadsheet-safe form.

| Surface | Raw CSV (default) | Spreadsheet-safe CSV |
| --- | --- | --- |
| CSV-capable `pyrite` and `pyrite-read` commands | `--format csv` | `--format csv-safe` |
| REST routes that negotiate the response format | `Accept: text/csv` | `Accept: text/csv` with the query parameter `csv_safe=true` |
| `GET /api/entries/export` | `format=csv` | `format=csv-safe` or `format=csv&csv_safe=true` |

Spreadsheet-safe CSV puts a single quote (`'`) before cells beginning with
`=`, `+`, `-`, `@`, tab (`\t`) or carriage return (`\r`), including column names.
The quote marks the value as text for the spreadsheet. A CSV parser sees the
quote as part of the value, so `=1+1` becomes `'=1+1` and signed numbers like
`-2` and `+1` become `'-2` and `'+1`. Empty cells and JSON cells beginning with
`[` or `{` stay unchanged. The media type stays `text/csv` and downloads keep
the `.csv` extension.

For negotiated CSV, `csv_safe` accepts `true`/`1`/`yes`/`on` and
`false`/`0`/`no`/`off`. Other values return HTTP 400 with `VALIDATION_FAILED`.
The export route uses standard Boolean query validation (HTTP 422 on invalid input).
On the export route, `csv_safe` applies only to `format=csv`: it is ignored for
other formats (such as `format=json&csv_safe=true`), and
`format=csv-safe&csv_safe=false` still returns spreadsheet-safe CSV.
Commands using the shared format option and `search --batch` refuse both CSV formats.

Empty projected CSV responses retain their column header and contain no data
records. Rich retains each command's existing no-results message. JSON and
YAML retain their existing empty envelope.

For example, `pyrite search needle --fields status,title --format csv`
returns the columns `id,kb_name,status,title`, including an empty `status`
cell if a hit has no status. A requested field does not make search acquire
data its result records do not otherwise carry.

## A KB whose files cannot be read

When a registered KB's folder cannot be listed or searched, or its `kb.yaml`
cannot be opened, every command on every other KB still works, and that KB is
named rather than dropped:

- `pyrite kb list --format json` gives its row an `unreadable` key holding
  the fixed `KB_UNREADABLE` message, and `error_code`; a readable KB's row
  has neither key.
  REST `GET /api/kbs` and MCP `kb_list` do not carry it.
- `pyrite index health` lists it in `unreadable_kbs` (`{kb, error}`), and the
  status is `unhealthy`.
- `pyrite index sync` (every KB) does not sync it and keeps its index rows;
  it prints `Not synced: <kb>: <message>` and exits 3 when other KBs synced
  (1 when none did). A sync that runs in the foreground (REST
  `POST /api/index/sync` with `wait=true`, MCP `kb_index_sync` without
  `background`) names it the same way, in the result's `unreadable_kbs` list.
  A background sync job keeps the rows too and names each skipped KB in its job
  result's `unreadable_kbs` list (`{kb, error, error_code}`), as REST
  `GET /api/index/jobs/{job_id}` and MCP `kb_index_job_status` return it (`[]`
  when none were skipped). A sync, rebuild or reindex of that
  one KB answers `KB_UNREADABLE` and changes nothing. `pyrite index build`
  skips it, names it, and exits 3 or 1 the same way.
- Every operation that needs its files answers `KB_UNREADABLE`.

A registered KB whose `kb.yaml` can be read but cannot be loaded as a mapping
(not UTF-8, a YAML syntax error, a duplicate key, over the YAML limits, a top
level that is neither a mapping nor null; #1547) is handled the same way, whether it is in
`config.yaml` or was added with `pyrite kb add`, with its own code,
`KB_CONFIG_INVALID`, and three differences: the fix is to correct the file, not
its permissions; `pyrite kb list` gives its row `error_code` and `error_detail`
(the parser's words: `kb list` is the local CLI only) beside `unreadable`; and
`pyrite index health` names it in `schema_errors` with `error_code`, not in
`unreadable_kbs`, and is `unhealthy`. Each `unreadable_kbs` row of a sync
result, and each `kb list` row with `unreadable`, carries `error_code`
(`KB_UNREADABLE` or `KB_CONFIG_INVALID`). Pyrite never rewrites the file:
`pyrite kb schema add-type`, `remove-type` and `set` answer
`KB_CONFIG_INVALID` before they write.

What `kb.yaml` is decides, at the moment of the read, in every process:

- **A running server.** A process that loaded its config while `kb.yaml` was
  good answers `KB_CONFIG_INVALID` as soon as the file breaks, and answers
  normally as soon as it is repaired: the schema is cached only while
  `kb.yaml` is the file it was read from (its inode, size and times). Index
  health, `unreadable`, sync and every operation on the KB read the file as
  it is then. An atomic replace (a new inode) is always seen. Two in-place
  writes of the same size within one step of the filesystem's timestamp
  clock (on Linux that step can be a few milliseconds) leave the same
  identity, so the second is not seen until the next change.
- **Kinds of path.** A directory, a FIFO, nesting deeper than the
  interpreter's recursion limit (flow or block style), or anything else the
  parser raises on, answers `KB_CONFIG_INVALID`. A socket answers
  `KB_UNREADABLE` (the operating system refuses to open it). A link out of
  the KB (to another KB's `kb.yaml` or anywhere else) or a `kb.yaml` with a
  second hard link answers `OUTSIDE_KB_ROOT`, and is handled like the other
  two codes: index sync, build and reindex keep its rows, `kb list` marks it,
  index health names it in `schema_errors` and is unhealthy. A dangling link
  or a link loop is no `kb.yaml` (a KB with no schema), and so is a null
  document. Every other KB still works in each case.
- **Commands that span KBs.** For any of the three codes, `pyrite qa
  duplicates` (with or without `--status`) leaves the KB out, names it in
  `unreadable_kbs` (`{kb, error, error_code}`, present only when a KB was
  left out) and exits 3. MCP `list_edge_types` without `kb_name` names it the
  same way; with `kb_name` naming it, it answers that KB's refusal. Index
  sync and build, index health, `kb list`, `qa validate` and MCP
  `kb_qa_validate` name it and go on; MCP `kb_qa_status` counts it under
  `kb_unreadable`.
- **One message.** `KB_CONFIG_INVALID`'s message is fixed wherever it is
  printed, `pyrite-read` and `pyrite-admin` included. The parser's words are
  in that process's own log. For a KB registered in `config.yaml`, `pyrite`,
  `pyrite-read`, `pyrite-admin` and `pyrite-server` each write one record at
  config load, at their default log level, holding the fixed text and the
  parser's words (one record; the parser's message runs over several
  lines). A KB added with `pyrite kb add` is not logged at config load: the
  record is written when a command reads that KB's schema, so a command that
  does not read it logs nothing about it, and `pyrite kb list` logs the fixed
  text alone. A process whose
  `kb.yaml` breaks after it loaded logs the same record once, at the first
  read that finds it broken. On the local CLI the parser's words are also in
  `pyrite kb list`'s `error_detail` and in `pyrite index health`. No REST or
  MCP response carries them.
- **Limit: a `kb.yaml` that loads but is not a schema** (`types: 3.5`,
  `types: [memo, 2]`): its own KB answers an untyped error, and `qa
  duplicates` and MCP `list_edge_types` stop for every KB. Since #1547 that
  includes `qa duplicates --status`, which did not read schemas before and so
  still answered beside such a file. Filed as #1591.
- **Limit: a very large `kb.yaml`.** There is no size bound: every command
  loads every `kb.yaml`, so a file of tens of megabytes slows every command
  (measured: 64 MB of one scalar takes about 24 seconds to load; two million
  short keys, more than a minute).

## A folder or file Pyrite cannot reach

The same rule one level down (#1546): a folder below a KB's root that the
index walk could not list, and a file it could not stat or read (an `OSError`
other than "absent"), say nothing about the entries in them, so nothing is
retired or called missing on their evidence. A file that was read and does
not parse still loses its row, as before.

- **The rows are kept.** Every reconcile (`pyrite index sync`, `index build`,
  `index build --with-attribution`, `kb reindex`, `pyrite init`, the
  background jobs, REST and MCP sync and reindex) keeps the row of every
  path under such a folder and of every such file, neither rewritten nor
  removed. Every row kept this way is named in that reconcile's own
  result (its folder under `unreadable_folders`, or the file under
  `unreadable_files`) and counts for its exit code. A row kept this way
  never wins its id over a file read now: the file read now takes the id's
  row, and the kept path is not a duplicate (its folder or file is still
  named). When the folder or file can be read again, the next sync reports
  `added`, `updated` and `removed` as `0` for them.
- **The rows are retired exactly when the files say so.** A file missing
  from a folder whose listing worked (a mode-`600` folder can be listed) is
  gone, and its row is retired, as before. So is a path that
  `KBFiles.present` answers absent: a link loop, or a file removed while the
  walk ran; a loop stays reported under `malformed` and in health's
  `unreadable_files`, as before, and does not count for the exit code.
- **What counts as a folder it could not list.** Only a folder the walk
  tried to list and could not (its listing failed, or failed part way), and
  a name whose own type the operating system will not give (in a folder
  Pyrite may not search, on a filesystem that does not say a name's type),
  whatever its name; when that name is really a file (`*.md`,
  `__collection.yaml`), the file's own stat also names it under
  `unreadable_files`. A symbolic link the OS reports as one is never one: the walk
  never enters a link, so a link whose target cannot be reached (a link to
  itself, a link into a folder Pyrite may not search, a link through a
  file) is not named, and a sync that meets one still exits `0` and health
  stays healthy, as before.
- **What a reconcile reports.** Its result carries `unreadable_folders`,
  `{kb, path, error}` (`path` KB-relative, `error` the fixed `KB_UNREADABLE`
  message), and `unreadable_files`, `{kb, path, error}` (the absolute path
  and the exception, as in `index health`); each such file is also under
  `malformed`, as before. `pyrite index sync` prints `Unreadable folders: N`
  with each folder and lists the files under `Malformed`; `pyrite index
  build` prints both lists; `pyrite kb reindex --format json` carries both
  keys. Each counts as failed for `exit_unless_whole`: `3` when a KB synced,
  `1` when none did.
- **Over the network.** REST `POST /api/index/sync?wait=true`, REST `POST
  /api/kbs/{name}/reindex`, MCP `kb_index_sync` and MCP `kb_registry_reindex`
  carry `unreadable_folders` and `unreadable_files` as integer counts. Neither
  count exposes paths or operating-system error text. Reindex omits unreadable
  files from its `malformed` list. The shared formatter for these fields is
  `pyrite.services.index_health.network_shape`.
  REST `GET /api/kbs/{name}/health` and MCP `kb_registry_health` carry
  `unreadable_folders` only, omitting `unreadable_files`. Network health's
  `healthy` is `false`.
- **Health.** `pyrite index health` names each folder in
  `unreadable_folders` and each file in `unreadable_files`, and is
  `unhealthy`, exit `1`.
- **An in-KB link into such a folder** is reported as an unreadable file
  (under `malformed` and `unreadable_files`), never as a dangling link to a
  missing file.
- **Not reported:** a folder under a dot-prefixed folder or `_templates/` (the
  walk lists nothing there), and the KB's root, which is "A KB whose files
  cannot be read".
- **Limit:** only the outermost of nested folders it could not list can be
  named. A background sync job keeps the rows and reports `unreadable_folders`
  and `unreadable_files` as integer counts in its job result (never server
  paths); `pyrite index health` names each folder and file locally.

## `ids unreadable`: every file Pyrite cannot load

`pyrite ids unreadable -k <kb>` lists each file of the KB that Pyrite cannot
load as an entry, and each folder it cannot list, exactly once (#2688). It
reads the files, not the index, so it works before the first `index sync`, and
it writes nothing. CLI only: REST and MCP health stay counts. It exits `0` when the
list is empty and `1` when it is not; an error (an unknown KB, a `kb.yaml`
that does not load) also exits `1`, with the [error shape](#error-shape) and
no `unreadable` key. For a KB named `notes` whose `people/ada.md` is

```markdown
---
id: ada
title: Ada: a life
---
```

`pyrite ids unreadable -k notes` prints

```json
{
  "kb": "notes",
  "unreadable": [
    {
      "path": "people/ada.md",
      "reason": "invalid_yaml",
      "line": 3,
      "column": 11,
      "ids": null,
      "fix": "Fix the YAML at line 3, column 11 of people/ada.md, then run `pyrite index sync`."
    }
  ],
  "count": 1,
  "outcome": "nothing"
}
```

`--format rich` prints the same rows as text. `outcome` is `"done"` for an empty
list and `"nothing"` for any other, the kind whose exit code is `1`.

| Field | Value |
|---|---|
| `path` | The file or folder, relative to the KB. Rows are sorted by it. |
| `reason` | A code from the table below. |
| `line` | 1-based, in the file (its opening `---` is line 1), or null when no line is known. |
| `column` | 1-based, or null. |
| `ids` | The ids the file may hold: a list, or null when they cannot be determined, so it may be any id. Text that does not parse never proves an id, however plainly its `id:` line reads (ADR-0057). `[]`: the file holds no entry. Never a filename. |
| `fix` | What to do, on one line. It may name fields or the loader's own words; do not parse it. |

| The file | Reason | `ids` |
|---|---|---|
| A folder that cannot be listed. Its files are not guessed at. | `folder_unreadable` | null |
| The operating system refused the read. | `file_unreadable` | null |
| A symbolic link out of the KB or to itself, or a file with a second hard link. Nothing it leads to is read. | `outside_kb` | null |
| A folder, pipe or device with an entry file's name. | `not_a_file` | null |
| Bytes that are not UTF-8. | `not_utf8` | null; `[]` with no frontmatter |
| A UTF-16 file. | `utf_16` | `[]`, whatever it states (#2700) |
| No opening `---` line. | `no_frontmatter` | `[]` |
| No closing `---` line. | `unclosed_frontmatter` | null |
| A line that starts with `---` and is not a `---` line on its own. | `bad_delimiter` | null |
| TOML or JSON frontmatter. | `unsupported_frontmatter` | null |
| YAML that does not parse. | `invalid_yaml` | null |
| YAML past Pyrite's size or nesting limits, or with a recursive alias. | `yaml_over_limit` | null |
| A key written twice. | `duplicate_key` | null |
| YAML that is not `key: value` at its root. | `not_a_mapping` | null |
| A tagged or complex key the type's loader fails on. | `unmodellable_key` | a list |
| It parses, and its type does not accept a value. | `refused_by_type` | a list; null when no id can be derived |
| It loads, but its `id:` is a list or a mapping. | `id_not_text` | null |

Not listed: a file that loads, with or without an `id:` (`pyrite ids missing`
lists those without); an in-KB link to another entry file (it is that file's),
or to nothing (`index health`'s `dangling_links`); a file the walk skips, such
as a README. A file that loads but that no update reaches (a tagged key) is
`index health`'s `unmodellable_frontmatter`.

`index health`'s rows under `unreadable_files`, `unreadable_folders`,
`malformed_frontmatter`, `unmodellable_frontmatter` and `undetermined_ids`
carry `ids` and `fix` from the same reading, as do `kb validate`'s
`malformed_frontmatter` rows. There, one file can be under two keys: a
duplicate key is both `malformed_frontmatter` and `unmodellable_frontmatter`.

## Embeddings after MCP `kb_index_sync`

A foreground sync reports `embedded` for the requested KB or all KBs if
unspecified. It counts both queued writes and newly embedded files.
`pending` counts pending rows across the shared queue after sync, or is
`null` if the queue could not be read. It excludes rows marked `failed`
after three unsuccessful attempts, so `pending: 0` does not guarantee that
every entry has a vector.

The file sync can succeed even if the embedding model could not load.
When present, `embedding_skipped` explains why embedding was skipped
(`disabled`, `dependency_missing`, or `model_unreachable`).
For `disabled` (`auto_embed: false`), run `pyrite index embed -k KB` to
generate missing vectors explicitly.
With `background: true`, the tool submits a file sync job without embedding.

## `index sync --confirm`: is each named entry indexed and searchable?

After writing entry files directly, an agent can ask the sync to confirm its
entries (#1691): `pyrite index sync -k KB --confirm NAME...`, MCP
`kb_index_sync` with `confirm: [names]`, REST `POST /api/index/sync?wait=true&kb=KB&confirm=a&confirm=b`
(admin tier, unchanged). A name is an entry id, or a path relative to the KB's
folder (`notes/a.md`), so a file with no `id:` can be confirmed too. With no
names (`--confirm` alone, `confirm: []`, a single empty `confirm=`) it confirms
every entry this sync added or changed; a blank name names nothing, on every
surface. One place decides the block (`pyrite/services/index_confirm.py`), and
a KB the process has not loaded is refused (`KB_NOT_FOUND`), never answered
`done`. The local CLI gets the rows whole; MCP and REST get them as index
health shapes answers for network callers (#1552; `network_shape` in
`pyrite/services/index_health.py`): a `skipped` name reads `not_found` with no
path or reason, a `duplicate` row has no `paths`, and a file that could not be
read is not named:

```json
{
  "kb": "notes",
  "named": true,
  "entries": [
    {"name": "a", "id": "a", "path": "a.md", "status": "indexed", "reason": null,
     "searchable": true, "findings": [], "embedding": "queued", "confirmed": true},
    {"name": "b", "id": "b", "path": "b.md", "status": "indexed", "reason": null,
     "searchable": true,
     "findings": [{"rule": "schema_violation", "severity": "error", "field": "severity",
                   "message": "Schema error on 'b': ..."}],
     "embedding": "queued", "confirmed": false},
    {"name": "missing", "id": "missing", "path": null, "status": "not_found",
     "reason": null, "searchable": null, "findings": [], "embedding": null,
     "confirmed": false}
  ],
  "confirmed": 1,
  "not_confirmed": 2,
  "outcome": "partial"
}
```

| `status` | Meaning |
|---|---|
| `indexed` | One parseable file holds the id, its index row points at that file with the file's content hash, and a keyword search returns it. |
| `not_indexed` | A file holds the id, but the row is missing, points at another file, has another hash, was kept unread (a file it could not read, #1546), or a keyword search does not return it; `reason` says which. Run `pyrite index sync` again, then `pyrite index health`. **Limit:** the keyword lookup reads the first 1,000 results for the id, then for the title; past that, a real entry with a common id and a common title in a large KB reads `not_indexed` (the confirm fails safe: exit 3, never a false `indexed`). |
| `not_found` | No file holds the id, or nothing is at the path. |
| `malformed` | The file does not parse, or could not be read (`reason`, fixed words; the local sync's own list names the parser's error). A malformed file named by id is matched on its file name (`b.md` for the id `b`); name it by its path otherwise. |
| `duplicate` | More than one file claims the id; `paths` lists them, the indexed one first (ADR-0038). Local CLI only; a network row has no `paths`. |
| `skipped` | The walk passes the file by: a dot-prefixed folder, `_templates/`, a README, a file that is not a regular file, an in-KB link (`reason`). Local CLI only; a network caller gets `not_found`. |

- **`searchable`**: whether the keyword lookup returned the entry (by its id,
  then by its title), or `null` when there is no row to look for.
- **`findings`**: the schema findings `qa validate` reports for the entry
  (`schema_violation`, `frontmatter_unmodellable`; the same validator `qa
  validate` and `index health` share), `{rule, severity, field, message}`.
- **`embedding`**: `embedded`, `queued` (owed: not embedded yet, or changed
  since it was; ADR-0035, never waited on) or `unavailable` (no embedding
  provider here); `null` for a name with no row. It never decides `confirmed`.
- **`confirmed`**: `status` is `indexed` and, for a NAMED entry, no finding
  has severity `error`. With no names the findings are reported only.

**Exit and outcome.** `done`, exit `0`, when every row is confirmed and the
sync reached every folder and file of the KB; `partial`, exit `3`, when any
row is not confirmed, or when a folder or file the sync could not reach, and
that no name pointed at, kept part of the KB unexamined (#1747). The block's
`outcome` is that one value, computed once in
`pyrite/services/index_confirm.py` from the rows and the sync's unreadable
folders and files for the KB: the CLI exit code and the MCP/REST `outcome`
come from it alike. A sync that did not run
(a KB whose files cannot be read, `KB_UNREADABLE`; a `kb.yaml` that does not
load, `KB_CONFIG_INVALID`) is a refusal, exit `1`, with no `confirm` block.

**Refused before anything runs.** On the CLI, `--confirm` with
`--background`, with no `-k` or with an empty `-k ""` is a usage error
(`USAGE_ERROR`, exit `2`); names without `--confirm` are also a usage error.
A whitespace-only value such as `-k " "` instead gives `VALIDATION_FAILED`
(exit `1`). MCP refuses `confirm` with `background: true` or an omitted,
empty or whitespace-only `kb_name`; REST refuses `confirm` without
`wait=true` or with an omitted, empty or whitespace-only `kb`. These
network refusals are `VALIDATION_FAILED` (REST 422). None starts a sync
(#1747); an unknown KB name is still `KB_NOT_FOUND`.

**Plain `index sync`** is on the outcome contract too (maintainer, 2026-11-17):
its `--format` is the shared option with no default, so with no format asked
for it answers exactly as before: the text a person always saw, a refusal as
one `ERROR [CODE]` line, a storage fault as the JSON error shape (plus the
`outcome` key every refusal on the contract carries). `--format rich` prints
every refusal as the one line;
`PYRITE_FORMAT=json` or `--format json` prints the sync result (`added`, `updated`, `removed`, `malformed`,
`skipped`, `duplicates`, `aliases`, `dangling_links`, `unreadable_kbs`,
`unreadable_folders`, `unreadable_files`, `changed`, `synced_kbs` (the KBs it
reconciled), and `embedded` when the sync embedded any) plus `outcome`. `changed` lists `{kb, id, path, change}`
for each row added, updated or removed (`IndexManager.sync_incremental` and
`reconcile_kb` return it too). The exit codes are unchanged.

## Postgres startup refusals

`ensure_schema` (the Postgres backend's startup step, #718) raises
`POSTGRES_SCHEMA_SHADOWED` (`PostgresSchemaShadowedError`, a `StorageError`,
`retryable: false`) before it writes anything when the connection's own schema
(`current_schema()`) holds no Pyrite tables but a schema later on its
`search_path` does. Upgrading would build a new, empty instance in the first
schema, and every query would read it instead of the existing one. The usual
cause is the default `"$user", public` once an empty `"$user"` schema exists.
The message names both schemas, says how to reach the existing instance (put
its schema first on the `search_path`, or drop the empty one), and names the
opt-in: `PYRITE_POSTGRES_ALLOW_NEW_INSTANCE=1` creates the new instance in the
empty schema on purpose. A schema "holds Pyrite tables" when it has `entry` or
`kb`. With no Pyrite tables anywhere on the `search_path` (a fresh install), or
with an instance already in the current schema, startup is not refused.
Nothing in the product selects the Postgres backend yet, so no CLI, MCP or REST
response carries this code today.

## Operational contracts

Not JSON shapes, but part of the same "don't relearn this the hard way"
surface. This is the verbatim `operational_contracts` that `pyrite orient`
and `kb_orient` return (`KBService.orient`); a test fails when the two
differ, so edit `KBService.orient` and this block together. `error_contract`
is the error shape above in one line.

<!-- orient-operational-contracts -->
```json
{
  "indexing": "Entries are only searchable once indexed. Direct file writes under a KB's path (not via `pyrite create`/`update`) need `pyrite index sync` afterward -- it's incremental and cheap, safe to run after every batch of writes. `pyrite index sync -k <kb> --confirm <id-or-path> ...` also says whether each named entry is indexed and searchable, and exits 3 when one is not.",
  "error_contract": {
    "shape": "{error, error_code, suggestion?, errors?, retryable}",
    "error": "human-readable message",
    "error_code": "machine-readable code, e.g. QUERY_SYNTAX, KB_NOT_FOUND",
    "suggestion": "optional fix hint, omitted when not applicable",
    "errors": "optional list, one row per refused field ({field, rule, message, ...}); absent when the refusal is not about a field",
    "retryable": "bool -- whether retrying the same request could succeed"
  },
  "search_quoting": "Special-char tokens (hyphens, dots, colons) are auto-quoted ONLY when the query has no AND/OR/NOT operator and no existing quote. Once you use an operator or a phrase quote, quote special-char tokens yourself (e.g. '\"family separation\" \"cross-link\"') or the query can fail with error_code QUERY_SYNTAX (deterministic, not retryable).",
  "task_claims": "Task claims are atomic; a lost race means the task is already claimed by someone else. On conflict, do NOT override the claim -- re-run the task list and pick a different item."
}
```

### Entry rename and file placement

Renaming an entry changes its id while preserving its filename and folder.
A subsequent update or delete resolves the new id in the existing file.
A `pyrite rename --dry-run` preview reports the requested `new_id` and the
retained `file_path` relative to the KB. Its JSON result has `dry_run: true`
and `renamed: false`, and its rich output shows the retained path. When
`new_id` is not a slug of itself, both the dry-run preview and the real
rename include the `NON_SLUG_ID` warning above and still use the requested
id.

After a rename writes the files, `index_verified` is true when the new ID
resolves and no local references that rename was asked to update still point
to the old ID. With `--no-update-links`, only the new ID is checked. If a
partial rename leaves stale references, `index_verified` is false. Inspect
`files_partial` and `files_skipped` for files to repair. If the index is stale
after a complete rewrite, the command reports `STORAGE_ERROR`. The files
have already changed. Run `pyrite index sync` and `pyrite links check` before
deciding what to repair.

Updates preserve deliberate placement, including the KB root; a schema with
a templated subdirectory may still move the file when its folder fields change.
The `file_path` reported by writes (in create replies, index rows, and update
move targets) is the path the file has on disk, spelled as the disk spells it (#1624).
On a case-insensitive filesystem (such as APFS on macOS or NTFS on Windows),
creating, templated moving, or reconciling an entry into a folder that already exists
under another letter case preserves and reports the folder's existing on-disk spelling.

## QA results: only what ran

A QA result says a check passed, or a fix landed, only when that check ran or
that write returned (#795). This applies to `pyrite qa assess`, `pyrite ci`,
`pyrite qa fix` and MCP `kb_qa_assess`.

**Tiers.** QA runs tier 1 (structural and deterministic rubric checks) and
tier 2 (tier 1 plus the judgment-only rubric items, judged by the configured
model). Any other tier is refused with `INVALID_TIER` (on CLI `ci` and `qa assess`,
Typer refuses out-of-range values as `USAGE_ERROR`, exit 2). Tier 2 with no model
configured is refused with `AI_NOT_CONFIGURED`. Both refusals come before
anything is checked or written, on every surface. `ci` refuses them even when
no KB is configured.

The codes:

- `INVALID_TIER`: `--tier` / `tier` is not 1 or 2 (on the CLI's `ci` and `qa assess`
  an out-of-range `--tier` is a usage error (`USAGE_ERROR`, exit 2) before this
  check runs). `pyrite mcp --tier` uses the same code for an unknown server tier.
  Use 1 or 2.
- `AI_NOT_CONFIGURED`: tier 2 was asked for and no model is configured. REST's
  AI routes use the same code. Configure `ai_provider`, `ai_api_key` and
  `ai_model`, or use tier 1.
- `KB_UNREADABLE`: `qa assess` / `kb_qa_assess` on a KB whose folder is
  missing or cannot be read. The message names the KB and the reason, not
  the path. Restore the folder, or its permissions. (The same code answers
  every other operation on a KB whose files cannot be read; see "Server and
  account codes".)
- `EVALUATION_FAILED`: `qa assess --entry`, or `kb_qa_assess` with `entry_id`,
  and the model did not answer. The call raised, or the reply was empty, not
  JSON, not a JSON list, or did not judge every rubric item with a boolean
  `pass`. The message says which. Retry, or check the model's configuration.

**No record for a tier that did not run.** A refused or failed entry writes no
`qa_assessment` file. `tier: 2` with `qa_status: pass` means the model judged
every item and found nothing. A model finding (`llm_rubric_violation`) is a
`warning`, so it makes the record `warn`. Records written before this change
cannot be told apart: a `tier: 2` record from then may hold tier 1 checks only.

**`qa assess` on a whole KB** keeps going past a failed entry. It adds two
lists beside `results`:

```json
{
  "kb_name": "notes",
  "assessed": 2,
  "skipped": 0,
  "results": [{"assessment_id": "...", "target_entry": "a", "qa_status": "pass", "issues_found": 0}],
  "failed": [{"entry_id": "b", "error_code": "EVALUATION_FAILED", "reason": "the model's reply was not JSON"}],
  "tasks_failed": [{"entry_id": "c", "reason": "EntryExistsError: ..."}]
}
```

With `--create-tasks`, a single-entry result carries `task_failed: {entry_id,
reason}` when its task could not be created. On a KB run, these are listed in
`tasks_failed`. `--format csv`, `--format csv-safe` and `--format markdown`
render only `results`,
so each entry not assessed (`not assessed: <id>: <code>: <reason>`) and each
task not created (`task not created: <id>: <reason>`) is also written to
stderr. The default (json) output carries both lists; `--format rich` prints them as tables. The exit code is still 0 when only some entries failed; ADR-0046
slice 6 settles partial results.

**`ci --tier 2`** runs the judgment rubric over every entry whose type has
judgment items (one model call per entry; `qa_assessment` entries are skipped).
A finding is an `llm_rubric_violation` warning and fails the gate at the
default `--severity warning`. An entry the model did not answer for is an
`evaluation_failed` **error**, so `"result"` is never `"pass"` for a tier that
did not run. `ci` resolves KBs as the other commands do, with KBs registered
in the index (`pyrite kb add`, or indexed before they left `config.yaml`)
merged in, so a named KB's schema, file and rubric checks read its real
configuration. `ci --kb <name>` for a KB that resolves to nothing is refused
with `KB_NOT_FOUND`; it used to validate nothing and pass. Plain `ci`, with
no `--kb`, now validates the DB-registered KBs too, not only those in
`config.yaml`.

**Nothing to validate.** A `ci` run that finds no KB, in `config.yaml` or
registered with `pyrite kb add`, did not read anything and so does not pass:
it exits 1 with `NO_KBS_TO_VALIDATE` (`retryable: false`), in the CLI error
shape in JSON and as one line of prose in `--format text`. It used to print
`"result": "pass"` and exit 0. Add a KB with `pyrite kb add`.

**An index that does not match the files.** The index-only checks read the
index, so a KB whose files the index does not have (added with `kb add` and
never indexed, or edited, added or deleted since) would pass having validated
nothing of them. `ci` and `qa validate` report one `index_out_of_date`
**error** for that KB, with the counts and the remedy, `pyrite index sync -k
<kb>`. An empty KB has no files to miss and may pass.

**Malformed files.** `ci`, `qa validate` and MCP `kb_qa_validate` report a
`malformed_frontmatter` error for each file that cannot be parsed, with its
KB-relative path and the parser's message. `kb validate` includes those rows
under `malformed_frontmatter` for each KB and sets `has_drift`, exiting 2.
`index health` keeps its existing warning verdict for malformed frontmatter.

**A KB whose folder cannot be read.** When a KB's folder is missing, is not a
folder, or cannot be read (its `kb.yaml` included), `ci` and `qa validate`
(KB, entry or all) report one `kb_unreadable` **error** for that KB. The
message gives the reason and says the file and schema checks did not run.
QA also skips that KB's rubric checks. Structural checks that use only the
index still run, and other KBs are still validated. `qa assess` and
`kb_qa_assess` refuse such a KB with
`KB_UNREADABLE` and write nothing; a missing folder is not recreated to hold a
record. In `--format text`
an entry the model did not answer for is printed as an `ERROR` line and the
result is `FAIL`.

A model reply that is a list but does not answer counts as not run: an `item`
that is not a string, a row that is not an object, a `pass` that is not a
boolean, or a `confidence` on a failed item that is not a number or not
between 0 and 1. Any other error while one entry is evaluated is that entry's
`evaluation_failed` (or its `failed` row); the run carries on.

**`qa fix`** adds `failed` and `failed_count` beside `fixed`, `manual` and
`skipped`. A fix is in `fixed` only once its write returned. Each entry in
`failed` is the fix with a `reason`:

- `update_failed: <Error>: ...`: the write raised (for example, a read-only
  folder);
- `entry_not_found: ...`: the entry's file is gone;
- `link_not_rewritten: ...`: the broken link is not in the entry's `links`
  (a `[[wikilink]]` in the body is not rewritten).

The default (rich) report prints a **Failed** table with each reason, and the
summary counts `failed`. It no longer says "No fixable issues found." when
fixes were attempted and failed. `manual` keeps only the issues a person must
decide. One failed entry does not
stop the rest. With `--dry-run`, `fixed` lists what would be attempted and
`failed` is empty.

**Asset embeds.** `qa validate` reports `missing_asset` when it cannot
find or check a file and `asset_outside_kb` for a path rejected by the KB boundary
check (both severity `warning`, field `links`).

**Schema issues name their rule.** A `schema_violation` issue in `qa validate`
(and in the `issues` a `qa fix` reads), an error or a warning alike, carries
`schema_rule`: the rule the schema or a plugin validator broke (`required`,
`enum`, `field_select`, ...), beside `field`. A caller tells a required field
from this key, never from the message. A validator that names no rule adds no
key. `qa fix` offers no fix for a schema issue: a required field is reported
in `manual` with `reason: "no_safe_default"`, any other schema issue with
`not_auto_fixable`; `--fix-rule schema_violation` still selects them and
writes nothing.

## QA duplicate candidates

`pyrite qa duplicates -t <type>` reports live entries that may describe the
same thing, scanning every KB the caller may read. It is a **report**, not a
merge: finding candidates is not a failure, so the exit code is `0` when the scan covered every readable KB and `3` when a KB was left out and named in `unreadable_kbs`; an unknown
`--format` or an out-of-range `--threshold` is a usage error (`2`). Empty
`--type` or empty/comma-only `--status` values are structured
`VALIDATION_FAILED` refusals (`1`).

The command is CLI-only: there is no REST or MCP surface for it.

Scores are word-overlap (Jaccard) over the id slug, after removing the first
matching `--strip-prefix`, and over the title. A word is a run of Unicode word characters, compared after casefolding and accent folding (NFKD, then the marks with a non-zero combining class removed: accents and the kana voicing marks; then NFC), so `Élection` matches `election`, and Cyrillic and CJK titles compare as runs of letters (`选举日` is one word). Scripts whose words are runs of letters are supported. A script that writes vowels or voicing as combining marks (Devanagari, Thai, the kana voicing marks) is compared badly: the marks are dropped or split the word, so two different words can fold alike. Kana voicing marks have a non-zero combining class and are removed (`が` folds to `か`); some Devanagari and Thai marks have class 0 and are kept (DEVANAGARI VOWEL SIGN AA, THAI SARA I) and split the word at the tokeniser, while others have a non-zero class and are removed (DEVANAGARI VIRAMA and NUKTA, THAI SARA U and the tone marks). Tokenising those scripts is not built. A title match means the two titles' word sets overlap at or above the threshold; it says nothing about the entries' bodies. A pair is a candidate when either
score is at or above `--threshold` (default `0.62`; a number from 0 to 1, `nan` and `inf` included in what is refused, as the usage error `2` / `USAGE_ERROR`; the service function refuses anything but an `int` or `float` from 0 to 1, with `ValidationError`: a `bool`, `None`, a string, a `Decimal` or a `Fraction` is refused); `score` is the
higher one and `signal` names every signal that matched (`id`, `title`,
or `id+title`). Within each pair, `a` sorts before `b` by `(kb_name, id)`.
Without `--status`, an entry is live while its lifecycle is `active` and its
status is not one the **type declares settled**: a `task`'s `done` and `cancelled`; a software-kb `backlog_item`'s `done`, `retired`, `superseded` and
`wont_do`; an `adr`'s `rejected`, `deprecated` and `superseded`; a `milestone`'s `closed`; a `design_doc`'s `obsolete` and `implemented`. `deferred` backlog items stay live. A type whose status lives in a field other than `status` (`review_status`, `research_status`, `case_status`, `claim_status`) has no status the scan reads. A plugin
declares them as `settled_statuses` in `get_type_metadata()`; a type declared only in `kb.yaml` declares them with the same key (`types.<name>.settled_statuses`), read per KB. The value is a list of status names. `kb.yaml` overrides a plugin, which overrides core, and an empty list in `kb.yaml` is a declaration: this KB's type has no settled statuses (a plugin's empty list is the same as not declaring). An absent or `null` key is not declared. Any other shape (a bare string, which is not read as one status; a number; a boolean; a mapping; a list holding a non-string or blank item) is treated as not declared, never stops another command, and `qa validate` reports it as a `config_error` issue (severity `error`, `field` `types.<name>.settled_statuses`, `entry_id` empty): `kb.yaml types.<name>.settled_statuses must be a list of status names; got <value>`. A name that is not in the type's own `status` options, where `kb.yaml` declares them, is reported as a `config_error` with severity `warning`, and the list is still used: it replaces the lower layer's set. A wrong shape (not a list of status names) is ignored and leaves the lower layer's set in force (core `task`: `done`, `cancelled`; software-kb `backlog_item`: its four), never an empty set. Declaring `types.task.settled_statuses` in a `kb.yaml` that declares no other type makes that the KB's whole type list, and `create -t note` is then refused with `UNDECLARED_TYPE`; declare the other types too (`note: {description: notes}`), or leave the key to a plugin. Core `task` is `done` and `cancelled`: a `failed` task can be reopened, so it stays in the scan. A type that
declares none, or has no status field at all (a `note`), has every entry live
and is scanned. Task status is effective: a task completed by its children
counts as `done` even while its file still says `open`. This applies both to
`--status` and the default live-entry scan; the scan does not rewrite files.

```json
{
  "entry_type": "task",
  "threshold": 0.62,
  "skipped_tokens": 0,
  "count": 1,
  "pairs": [
    {
      "a": {"id": "2026-11-03", "kb_name": "notes", "title": "Election Day"},
      "b": {"id": "election-day", "kb_name": "notes", "title": "Election Day"},
      "score": 1.0,
      "signal": "title"
    }
  ]
}
```

`--format rich` prints one line per pair (`score kb/id ~ kb/id [signal]`) and
discloses skipped common-token expansion when coverage is incomplete.

To bound common-word expansion, tokens occurring in more than
`max(64, entries // 25)` scanned entries are not broadly expanded.
`skipped_tokens` reports how many tokens hit this bound; when nonzero, near-match
coverage is incomplete. Identical nonempty id or title token sets are still
paired, even in large clusters. Producing all pairs in a large identical cluster
necessarily takes time proportional to that output.

## `init` result

`pyrite init` creates a KB from a template and prints a JSON document by default
(`--format json`, `yaml`, or `rich`; `markdown` and `csv` are still accepted by
the legacy `--format` validator and print a Python `repr` rather than a stable
contract shape). When the target directory
already holds `kb.yaml`, it returns `status: "exists"` with `name`, `path`, and
`message`. When it creates a KB, it returns:

```json
{
  "status": "created",
  "name": "my-project",
  "path": "/abs/path/to/kb",
  "template": "software",
  "types": ["adr", "backlog_item", "component", "..."],
  "entries_indexed": 0,
  "agent_instructions": {
    "docs_path": "docs/agent-instructions.md",
    "docs_url": "https://github.com/pyrite-wiki/pyrite/blob/dev/docs/agent-instructions.md",
    "block": "## Project memory (Pyrite)\n..."
  }
}
```

- `indexing_error` — present only when initial indexing failed (exit `3`,
  `PARTIAL_EXIT`).
- `agent_instructions` — present only when `template` is `"software"` without
  `--schema-file` and `status` is `"created"` (#1867). `block` carries the
  canonical `AGENTS.md` project-memory block rendered with this KB's `name` and
  directory path; `docs_path` and `docs_url` link `docs/agent-instructions.md`.
  With `--format rich`, the same block and guide link are printed verbatim after
  the creation summary. `init` never creates or modifies `AGENTS.md` or any file
  outside the KB path unless `--agents-md` is passed (#1903). Other templates
  omit `agent_instructions`.
- `agents_md` — present only when `--agents-md` is passed (requires
  `--template software` without `--schema-file`; other combinations return
  `VALIDATION_FAILED`, #1903). Object with `status` (`"created"`, `"appended"`,
  `"already_present"`, or `"error"`), `path` (absolute path to `./AGENTS.md`),
  and `message` (on non-error). Includes `written_to` when `./AGENTS.md` is a
  symlink followed to its target, and `error_code` (`UNSAFE_DESTINATION` or
  `CONFLICT`) plus `error` when `status` is `"error"`
  (exit `3`, `PARTIAL_EXIT`; the KB itself is still created/registered). Also
  populated when re-running `init -t software --agents-md` against an existing
  `kb.yaml` (`status: "exists"`).
  Under `--agents-md`, a rerun over a `kb.yaml` that does not load exits `1` with
  that file's error code and writes no `AGENTS.md`; without the flag the
  existing `kb.yaml` is not read.

## `skill install` result

`pyrite skill install --target pi` installs the skill in the current project.
The JSON result includes the target, the absolute path and the installation status.

```json
{
  "target": "pi",
  "path": "/abs/path/to/project/.pi/skills/pyrite/SKILL.md",
  "status": "created"
}
```

Both `"created"` and `"unchanged"` exit `0`. The latter means the file already
had identical contents and was left untouched.

A missing or unknown `--target` exits `2` with `error_code` set to
`USAGE_ERROR`.

Installation refusals exit `1` and leave existing files untouched. The JSON
`error_code` tells the caller why the command stopped.

- `VALIDATION_FAILED` for local edits, a file in place of a directory, a
  non-regular destination, or an I/O error reading or creating the file.
  This includes another writer creating the file during installation.
- `UNSAFE_DESTINATION` if the initial path check finds a symlink at the
  destination or in a parent directory, including `.pi` itself.
- `OUTSIDE_KB_ROOT` if the subsequent file read or write detects a path
  outside the project root, for example after a link changes.
