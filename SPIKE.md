# Spike: a Pyrite engine interface, protocols as the query layer, and a second engine behind it

Experimental. Not for merge. Branch `feature/experimental-pyrite-engine-rewrite-spike`, cut
from `origin/dev` at `06f7bef`. The evidence is the code; the product is `SPIKE-REPORT.md`
(written last) and `LESSONS.md` (written as I go).

After a restart: read this file, `LESSONS.md`, then `git log --oneline origin/dev..`.

**The brief.** The revision agreed by the maintainer on 2026-12-29. The first commit on this
branch (`17d3a70`) was written against an earlier draft; what the revision changed is in S1, S5
and "Tests changed". That commit was also pushed before the git hooks were installed in this
checkout. They are installed now and stay on.

## Status

| # | Brief item | State | Evidence |
|---|---|---|---|
| 0 | Baselines | done | "Baselines" below |
| 1a | Slot maps in `kb.yaml`, protocol tables, one clause algebra, both databases | done | `pyrite/protocols/`, `tests/protocols/`, `tests/backends/test_protocol_tables.py` |
| 1b | `--where` and `--agg` on the CLI, MCP and REST | done | `tests/protocols/test_surfaces.py` |
| 1c | One edge table; `origin` on CLI `backlinks`, MCP `kb_backlinks`, REST `/graph` (outlinks and orphans: the service only) | done; D19's warning is on the CLI only | `tests/protocols/test_link_origin.py`; on this repo's KB `all` adds nothing yet, no type binds an edge |
| 1d | `protocol check`, `orient`, `schema validate` read slots; parity of `find_overdue`, `get_timeline` | done | `tests/protocols/test_satisfaction.py`, `test_parity.py` (each difference named) |
| 1e | Pin on plugin method names; `get_protocols` warning; extension contract | done | `tests/test_plugin_contract_is_closed.py`; `pyrite/plugin_api.py` |
| 1f | zettelkasten as a pack | done | `packs/`, `tests/packs/`: same stored rows, records, refusals and reports as the classes |
| 1g | journalism and software-kb reads through protocols | done: software-kb 15 of 15 read tools; journalism 7 (sources, claims and evidence have no protocol that fits) | `extensions/{software-kb,journalism-investigation}/.../on_engine.py`, each compared with today's tools; L25, L27 |
| 2 | Engine interface, native engine behind it | done, first version | `pyrite/engine/`, `tests/engine/` |
| 3 | fes2 behind the same interface | done: 16 of 17 operations | `pyrite/engine/fes.py`, `tests/engine/test_fes.py`, `spike/fes-notes.md`; set `PYRITE_FES` to a fes2 binary; L26 |
| 4 | Conformance: writes, protocol queries, refusals, authorization | done, 173 cases, both engines | `conformance/operations/`, `conformance/adapters/engine`, `side_by_side.py`; L24 |
| 5a | An extension on the interface alone | done: `social`, the one most tied to the database | `extensions/social/.../on_engine.py`, equal to the original over 4 grant sets |
| 5b | Core surfaces on the interface alone | CLI: 13 commands; MCP: 10 core read tools (`orient` among them) for every caller; REST: 17 read requests, in a test only. Bodies unchanged, on either engine | `PYRITE_ENGINE=native` or `fes`; `pyrite/engine/surface.py`, `tests/engine/test_surface.py`, `test_mcp_on_the_line.py`, `test_rest_on_the_line.py`; L19, L30 |
| 6 | ADR-0060 questions 6 to 10 | evidence for all five | S13, S14, S16, `tests/engine/test_host.py`, `test_plugin_state.py`, L12, L13 |
| - | Measurements; invariant tests; two fresh reviews (32 findings: fixed, in "Known limits", or withheld) | done | "Measurements" and "What fails when ..." below; L34 to L42 |
| - | Report | done | `SPIKE-REPORT.md`; its commands were run from a clean clone |

**Try it:** `echo '{"op":"kb.list","caller":{"grants":null}}' | .venv/bin/python -m pyrite.engine <folder of KBs>`

**The full suite on the final code** (`7459c21`, 41 min, 4 workers, Postgres and `sqlite-vec`):
46,535 passed, 3 failed, 400 skipped. The run before it, the first on this branch, had failed 64
tests that pass on `dev` (L42). Two of the three are not this branch's:
`test_doc_agentic_teammate_clone.py` wants `pyrite` on the PATH, and
`test_git_service.py::TestClone::test_clone_success` passes only when an earlier call has filled a
cache of the process. Both pass in CI. **The third was mine**, and this file said otherwise at
first: `test_kb_meta_read_invariant.py` failed here on `dev` too, but for a package this container
lacks; in CI it failed for the `bindings` this branch adds to `orient`.

**CI, first run** (draft PR 3032, at `e6ab147`), the same on Python 3.11, 3.12 and 3.13: the golden above, and
85 tests of plugin tables, on an SQLite older than the one here (L43). Both are fixed. The job `pins` stopped before its
tests, at a list that may only shrink: `ALLOWED` of `test_response_text_is_pyrites.py` has a new
row for fes2's refusals, now with its reason in a commit, as the check asks. Its tests, run here on
CI's versions, failed eight times on what a start of `pyrite` loads; the engine and the query
compiler are loaded when used now, and the ceiling is as it was. CI's second run (`4555019`) failed on the
same count for `get`, `search` and `create`, by 2 to 4 modules: it has packages this container
lacks, so its margin is smaller. Those three load no query compiler now unless a clause is given. Its
third (`550a658`) passed `pins`, and `postgres` and `experimental` ran for the first time and passed; the
advisory `mypy` job counted 54 findings that `dev` does not have. They are gone, 19 below `dev`'s count.
One led to a small fault: a file taken away between two reads was a type error, and is not found now. CodeQL reports nine
alerts: eight on lines this branch does not change, and one on the pattern for a quoted value in
`pyrite/protocols/where.py`, which it calls slow. It is not: it is tried at one place only, and its
time grew about in step with the length, up to a million characters (75 ms).

**Next:** CI's answer to those fixes.

## What fails when code goes round an invariant

| North-star rule | The test that fails |
|---|---|
| 1. Nothing above the line touches a KB file or the index | `tests/engine/test_invariants.py` `test_1_*` watches every file open and every SQL statement while core commands and plugin tools run; the same test without the line is caught, and so are three ways round it. `test_the_line.py` holds the imports |
| 2. The suite is the definition; gaps are listed | `conformance/run.py`: a case that fails and is not in the engine's gap file fails the run, and so does a gap that passes |
| 3. A write is a value-level operation with no unasked bytes | `conformance/operations/L2/` (whole file bytes after each edit), `test_session.py::test_an_edit_changes_only_what_it_names` |
| 4. Derived state is derived | `test_invariants.py::test_4_after_writes_the_index_is_what_a_rebuild_makes`; `tests/protocols/` for the stamp and the fingerprint |
| 5. Protocols are the query capabilities | `test_invariants.py::test_5_*` (only `pyrite/protocols` and the store name the tables), `conformance/operations/Q/` |
| 6. A plugin sees a narrowed session | `test_host.py::test_a_call_carries_no_database_config_or_path`, `test_a_plugin_never_sees_past_the_caller`; `tests/test_plugin_contract_is_closed.py`; `test_1_a_plugin_that_goes_round_the_line_is_caught` |
| 7. One point decides who may | `conformance/operations/O4/`, `test_session.py::test_a_kb_out_of_reach_answers_like_one_that_is_not_there` for every operation |
| 8. One envelope, one set of exit codes | `conformance/operations/O3/` on both engines, `test_session.py::test_a_fault_of_the_engines_own_is_one_failed_request` |

## Baselines (before any change)

- Conformance, Pyrite's CLI adapter, L0+: 235 passed, 12 known gaps, 0 failed, 1m40s wall.
- Conformance, fes2 `3e96491` through its own adapter, L0+: 222 passed, 10 failed
  (3 `pin` not implemented; 7 `rebuild/*:meta`), 3.7s wall.
  The seven `rebuild` failures are what fes2's open PR #61 is meant to fix: not findings of this
  spike.
- fes2 is built here with `cargo build --release -p fes2 --no-default-features` (no semantic
  search: the ONNX runtime host is not reachable from this container).
- Full suite on untouched `dev` (37 min, 4 cores): 44,356 passed, 76 failed, 12 errors, 944
  skipped. The failures sampled are this container's: no semantic search extra
  (`vec_available` is false). The 12 errors are mine (LESSONS L7). Later runs are compared with
  this list; none of it is caused by the spike.
- What surfaces and extensions call today (AST count over `pyrite/cli`, `pyrite/server`,
  `extensions/*/src`): 64 public `KBService` methods, 53 of them called from above it;
  extensions make 78 calls on `ctx.db` (9 methods) and touch `_raw_conn` 51 times.

## Plan

1. **Protocols** (`pyrite/protocols/`): slot maps in `kb.yaml`; one registry of protocols, each
   with slots, a table, a pure projection and operators; `temporal`, then the columnar three,
   `quantifiable`, `connective`/`parentable`, `identifiable`, `locatable`.
2. **Algebra**: one parser to a clause tree (JSON), one compiler per dialect; CLI `--where`,
   `--agg`; then MCP and REST.
3. **Engine** (`pyrite/engine/`): a table of operations with JSON values, a `Caller`, a bound
   session, one operation-to-verb table; `native` behind it.
4. **Rust adapter** (`pyrite/engine/fes.py`) over the same table.
5. **Conformance**: vectors for writes (L2), protocol queries (proposed new level), refusals,
   authorization; one adapter per engine.
6. **On top**: core surfaces and extensions on the interface alone; zettelkasten as a pack;
   journalism-investigation and software-kb reads through protocols.
7. **Measure**: rebuild and query time, before and after, SQLite and Postgres.
8. **Invariant tests**, one per north-star invariant.

At each milestone: conformance on both engines, the full suite once, and a fresh reviewer that
has not seen my reasoning tries to break it.

## Decision log

Each: options, evidence, choice, cost to reverse.

**S1. Where the engine line goes.** Start from ADR-0058's four ports (entry files, index, meta,
lock). Options: (a) callers hold the four ports and compose a write from them; (b) the four ports
group the operations, but a write is *one* operation that locks, checks, splices, publishes and
indexes. Hypothesis to test by building both: the native engine can be split as (a), and a Rust
engine cannot, because its write does all of it atomically. **Working choice: every operation is
named by its port (`entry.write`, `index.query`, `meta.append`, ...), and each is whole by
itself.** The lock port is built last, and only if something needs it. Reversal: cheap; the native
engine is a facade.

**S2. The interface is data.** Options: a Python ABC with ~50 typed methods; or a table of
operations `{name, verb, params, result}` called as `session.call(op, params)`, with thin typed
helpers. Vectors, authorization (one table), a socket adapter and gap reports all want data.
**Choice: the table.** Reversal: cheap; helpers hide it.

**S3. Protocol tables are not migrated; they are rebuilt.** They are derived, so a shape change is
"drop, create, re-project". A stamp holds the layout version and, per KB, a fingerprint of its
bindings. **Choice: registry-owned DDL plus a stamp, not ORM models plus a numbered migration.**
Risk: something in the suite may insist on migration/ORM parity. Reversal: medium.

**S4. One-row protocols.** ADR-0056 lets `statusable`, `assignable`, `prioritizable` stay columns
of `entry`. Once a slot can bind another field (`statusable: {status: stage}`), the column cannot
carry it: reads return the column as the file's `status`. **Choice: a table each**, and measure
whether that costs anything. Reversal: cheap, behind the operators.

**S5. Rust transport.** Start from fes2's own `scripts/conformance-adapter.py` (CLI). CLI per call, `fes serve --socket`, or bindings. Decide after measuring
the first two; bindings need a crate change in fes2 and are described, not built.

**S6. Written links are read where they are.** The edge table is `link`'s rows plus the derived
ones, as a table expression in each statement (LESSONS L4). Not a view, not a copy.

**S7. Graph operators cover every origin by default**; `origin=` narrows. ADR-0056 D19's default
(`wikilink`) is kept for the reads that existed before: backlinks, outlinks, graph, orphans.

**S8. What crosses the line is a neutral record, and Pyrite's row is rendered above it.** Options:
pass today's flat row through; or `{kb, id, type, title, path, fields, body, content_hash}` with a
`native` remainder. **Choice: the record.** The remainder is measured, not guessed: index times,
who wrote it, which values are defaults, a task's `""` for null, and its priority as a number.
Reversal: cheap, two pure functions.

**S9. ADR-0058 is missing a port.** Nobody can use an index without knowing the KBs, their types
and slots, so `kb.list` and `kb.schema` are operations.

**S10. Hooks above the line, through a dry run.** The write service asks for `entry.edit` with
`dry_run`, runs the hooks on the entry it returns, then commits under `if_hash`. The native engine
runs with `plugins=False`: plugin hooks and validators run in `pyrite/engine/host.py`; core's own
rule (a task's state machine) stays in the engine. fes2 has `dry_run` and `--expect-hash` already, so it works for both.

**S11. An edge counts when the caller can read the entry that asserts it**, as well as both ends
(LESSONS L3).

**S12. Smaller choices.** `QUERY_CLAUSE` answers 422 over REST (`QUERY_SYNTAX` is 400; they should
agree, later). A clause has one error code. An aggregate over a search is keyword only. `title`
counts as a name in `identifiable.resolves`. A sum over a plain field is refused: only a quantity
has a unit. `statusable` compares the effective status (an archived entry is `archived`). A request
to an engine with no `caller` is refused, not read as the operator.

**S13. What a plugin is handed is a `Call`** (`host.py`): the caller's session narrowed to the
plugin's declared verbs, an index port over it, its own tables, who is acting, the KB and the
operation. No `db`, no `config`, no service. It is passed to each hook and handler, never kept and
never ambient (ADR-0060 question 7: explicit). Reversal: medium, it is the extension contract.

**S14. A plugin's own tables: option (i) of ADR-0060 question 10, in a file of their own.**
Per call, the plugin's names are temporary views filtered to the caller's KBs, `INSTEAD OF`
triggers check writes, a change set writes to shadow rows, and SQLite's authorizer refuses
everything else. The plugin writes plain SQL and nothing parses it. Because the tables sit above
the line, in a file and not in the index, they work with either engine: ADR-0060 calls them native
only. Price: no SQL join to entries (LESSONS L13) and no `ON CONFLICT` (L12). Reversal: cheap for
the engine, medium for a plugin.

**S15. `social` is ported beside the original, not over it.** Its tests drive a fake database
connection, so replacing it would mean rewriting them. The two are held to the same answers
instead (`extensions/social/tests/test_social_on_engine.py`).

**S16. The unscoped handles (ADR-0060 question 6): narrow `kb_service`, withdraw the rest.**
Measured by running four extensions' own tests with `ctx.kb_service` replaced by the caller's
session (`spike/narrow_kb_service.py`):

| Handle | Uses in the five extensions | With the caller's session in its place |
|---|---|---|
| `ctx.kb_service`, its methods | create, update, get, on 37 handles | 804 of 804 tests pass |
| `ctx.kb_service.db` and `.config` | 5 lines, one extension: "is this KB writable", "does this entry exist" | 15 tests fail when refused. Both questions are operations already: `kb.list` (`read_only`), `entry.get` |
| `UNSCOPED` | 5 calls, all in extensions' CLI commands | not needed: the CLI's session is the operator's (`Caller.operator()`) |
| `search_semantic` with no KB | none | withdraw |
| `ctx.config`'s KB listing | 4 places, to choose a default KB | `kb.list`, which lists only what the caller may see. Today the first *configured* KB wins even when the caller cannot read it (L27) |

So the ADR's recommendation holds, and can be stricter: narrow `kb_service` and take `.db` and
`.config` off it. Those two are the whole leak. Reversal: cheap.

**S17. Exit codes are ADR-0046's.** The engine's process answered 2 for every refusal of a query.
ADR-0046 keeps 2 for a wrong use of the command; a refused clause is 1. 25 expectations in this
branch's own new vectors changed with it, before anything rested on them. Reversal: cheap.

**S18. `now` and `today` are times only where a protocol says so.** `due_date < now` compared text
with the word "now", and every date is before it: a full, wrong answer. Options: bind the clock for
plain fields too, or refuse. **Choice: refuse, naming `temporal.due.before(now)`.** A plain field has
no type the index knows. Reversal: cheap.

**S19. A value that makes no row is kept as a report** (`proto_report`: entry, protocol, field,
reason), and a total says so: "leaves out `amount` of 2 entries: it has no unit". Options: log at
index time, or a table. A sum that is short and silent is a wrong number, and the reader is not
there at index time. Reversal: cheap.

**S20. All names of an inverse count.** A plugin renamed the inverse of `depends_on`, and every file
that used the old name stopped blocking anything. Declarations are now merged by the edge they name,
not by the last one read. Reversal: cheap.

**S21. A claim is judged on the file, inside the write.** Options: ask the index first, as today, or
compare in the file under the lock. The index can be behind, and a type that declares no `assignee`
has none there. `contract.claims()` is the one rule for both engines; what the holder has already is
no change and no error. Reversal: cheap, one function.

**S22. The right to write is decided before any hook runs, and a delete is tried first.** Hooks can
have effects, so a request that will be refused must not reach one. That needs `dry_run` on
`entry.delete` and `entry.claim`: the price is a second look at the file. Reversal: medium, the host
is built round it.

**S23. The meta ledger moves with a rename and is closed by a delete**, only where the KB has a ledger
or opted in to meta. Copy, move the entry, remove the old one, so that a stop leaves two and never
none. An id used again starts after the boundary. Reversal: cheap.

## Measurements

`spike/bench.py`, a synthetic KB of 20,000 entries (jobs, payments, notes; dates, amounts, links), one
machine with 4 cores, other work running beside it, so differences under a tenth are noise. "By
hand" is what a caller does on `dev`: list everything and filter in Python.

**SQLite** (medians, ms, unless it says otherwise)

| | `dev` | this branch, no slots | this branch, slots |
|---|---|---|---|
| rebuild, s, first run | 145.6 | 157.9 | 159.3 |
| rebuild, s, on the finished branch | 151.7 | - | 159.9 |
| sync, nothing changed / 1 file / 1%, s | 1.58 / 1.72 / 2.75 | 1.67 / 1.69 / 3.16 | 1.71 / 1.78 / 3.19 |
| index size, MB | 47.3 | 49.9 | 51.0 |
| listing of 50 / by type / count | 25 / 22 / 9 | 25 / 20 / 9 | 24 / 19 / 8 |
| text search, 20 | 56 | 54 | 53 |
| one entry with its links / backlinks / timeline | 4.5 / 0.1 / 16 | 4.3 / 0.1 / 16 | 4.0 / 0.1 / 14 |
| overdue and open, 50 | 1,139 by hand | 22 | 21 |
| open jobs by assignee | 1,128 by hand | 22 | 21 |
| total by unit and purpose | 535 by hand | no slots, no rows | 13 |
| payments by payer | - | - | 26 |
| two hops from an entry | - | 94 | 92 |
| text search among the overdue | - | 47 | 45 |

The first run was before the projection stopped deleting rows of entries that are new. Its own share
of a rebuild's CPU was 7.4% and is 2.7% since (this repository's KB: 2.3%). The second run had both
rebuilds side by side and one test process beside them; its reads are within a tenth of the first's,
but for a sync of 1%: 2.78 on `dev`, 3.69 here. The report has the second run's numbers.

**Postgres** (the same KB, rows written one by one by the backend, without the parse)

| | `dev` | this branch, slots |
|---|---|---|
| 20,000 rows written, s | 325 | 338 |
| listing of 50 / count / text search / backlinks | 91 / 18 / 51 / 1.0 | 89 / 15 / 50 / 1.0 |
| overdue and open, 50 | - | 21 |
| open jobs by assignee | - | 23 |
| total by unit and purpose | - | 14 |
| payments by payer | - | 32 |
| two hops from an entry | - | 18 |
| text search among the overdue | - | 26 |

Payments by payer was 394 ms, 15 times SQLite's, until the two halves of the edge table had one text
type (L37). The branch's column is the finished branch, measured with nothing heavy beside it.

## Known limits

- **A parent task whose children are partly in a change set.** Main and the change set each say which
  parents all their children settle, and the two lists are joined, as `status=` does on `dev`. A
  parent stays done though the change set reopens a child, and is not done though the change set
  settles the last one.
- **`get_orphans` is quadratic** (0.45 s on 1,250 entries, 7.7 s on 5,000). Its SQL is `dev`'s,
  unchanged; not measured there.
- **`ids pin` and `kb meta move|inline` write files themselves** and are not on the interface; with
  `PYRITE_ENGINE` set they are refused before a file changes.
- **Two writers in one instant, outside a git work tree:** no lock is held, so both can be told they
  wrote. The answer's `locked` says which case it was (L38).
- **`locatable` on Postgres** uses a GiST index on `box`, without PostGIS: distances are computed on
  the sphere for the rows the index leaves.

## Open questions for Mark

(with the assumption I am working under)

- Which engine's quantity rule wins where they differ: Pyrite's ADR says no unit means no row and
  a report; fes2 gives the unit `UNIT`. *Assumed: the ADR.*

## Tests changed because they pin a detail the design replaces

Old behaviour, new behaviour, and why, per test. Existing vectors under `conformance/` are never
edited.

No behaviour a test pins has been replaced. Classifications added, as those tests ask for:

| Test | Added | Why |
|---|---|---|
| `test_layer_boundaries.py` | `pyrite/engine/native.py` below the surfaces | it is the engine; the rest of the package may not (`tests/engine/test_the_line.py`) |
| `test_kb_reads_are_one_function.py` | the engine's scan, read through `KBFiles` | a new reader; list size 68 to 73, with the two places a KB is opened by folder alone, one whole entry, and the other engine's own scratch files |
| `test_index_rows_have_one_shape.py` | four methods of the `SearchBackend` protocol: `aggregate`, `protocol_stamp`, `set_protocol_stamp`, `stamp_first` | every backend had them, and the protocol did not say so; none returns an entry row |
| `test_server_paths_are_placed_by_one_constructor.py` | sites named `path` | clause paths and KB-relative paths; size 85 to 117. A clause's key is called `path`: a poor name in this repository |
| `test_every_entry_point_passes_the_policy.py` | `Host.tool` reads a tool's handler | reached by no surface; access is asked of the caller's grants below the plugin (ADR-0059). ADR-0060 would make this the one chokepoint |
| `experimental_surface.py` | `extensions/*/tests/test_*_on_engine.py` are security tests | they hold what each grant set may see |
| `test_create_refuses_managed_fields.py` | the native engine's create | the same pipeline |
| `test_entry_file_writers_are_one_function.py` | the other engine's configuration file | not an entry |
| `test_response_text_is_pyrites.py` | fes2's refusals passed on, with folders cut out; two calls with `origin=` | the second is a name clash: `origin` already means whose text an error quotes (ADR-0052 N3), and ADR-0056 D19 uses it for which links count |
| `test_cli_numeric_options_declare_a_range.py` | `backlinks --origin` is text | a choice |
| `test_corrupt_index_refusal.py` | the two places a plugin's own table file is opened | not the index |
| `test_index_schema_drift.py` | a plugin's SQL refused, and the other engine's socket; `_db_search` is now `_classified` (a search and its total share it) | not faults of the index |
| `test_read_grant_is_the_callers.py` | the native engine binds the grant, for the session's KBs | one place, with a deny-side test (`tests/engine/test_session.py`) |
| `test_service_rows_leave_placed.py` | two `aggregate` methods | groups, a count and a total; called by `file_path` too, which is no field |
| `test_unloadable_file_is_never_written.py` | the engine's scan and its delete's dry run | a reader that lists what it cannot load; a load that writes nothing |
| `test_alembic_upgrade_path.py` | tables named `proto_` are not compared | derived: made by the open, never migrated |
| `test_csv_spreadsheet_safe.py`, `test_cli_output_is_inert.py` | an aggregate as CSV and as a table | new output, with a formula case |
| `test_requested_effect_exit_code.py` | `protocol show`, `collections entries` are read-only; `backlinks` answers though its warning cannot | new commands; an engine without derived edges |
| `characterization/goldens`, MCP schema snapshots | new options, one new code each; `bindings` in `kb_schema` and `kb_orient` | additions only |
| `golden_kb_meta_read_invariant.json` | `bindings` in the four orient answers | additions only: with that key taken out, every answer is the golden's, compared key by key. Its file says to regenerate on `dev` alone, so the key was put in and nothing else |

## Security

Two security findings withheld.

## Access

Pyrite: read and push work. fes2: read works; no Rust change was needed to compare, so nothing was
pushed there and no push was tried. Other ecosystem repositories are private and are not used here.
