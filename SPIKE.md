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
| 1c | One edge table; `origin` on backlinks, graph, orphans | done | `tests/protocols/test_link_origin.py`; on this repo's KB `all` adds nothing yet, no type binds an edge |
| 1d | `protocol check`, `orient`, `schema validate` read slots; parity of `find_overdue`, `get_timeline` | to do | |
| 1e | Pin on plugin method names; `get_protocols` warning; extension contract | to do | |
| 1f | zettelkasten as a pack; journalism and software-kb on protocols | to do | |
| 2 | Engine interface, native engine behind it | done, first version | `pyrite/engine/`, `tests/engine/` |
| 3 | fes2 behind the same interface | to do | `python -m pyrite.engine --engine fes` |
| 4 | Conformance: writes, protocol queries, refusals, authorization | to do | |
| 5 | Core surfaces and an extension on the interface alone | to do | |
| 6 | ADR-0060 questions 6 to 10 | to do | |
| - | Measurements, invariant tests, reviews, report | to do | |

**Try it:** `echo '{"op":"kb.list","caller":{"grants":null}}' | .venv/bin/python -m pyrite.engine <folder of KBs>`

**Next:** the fes engine, the conformance levels, and hooks above the line.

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
runs with `hooks=False`. fes2 has `dry_run` and `--expect-hash` already, so it works for both.

**S11. An edge counts when the caller can read the entry that asserts it**, as well as both ends
(LESSONS L3).

**S12. Smaller choices.** `QUERY_CLAUSE` answers 422 over REST (`QUERY_SYNTAX` is 400; they should
agree, later). A clause has one error code. An aggregate over a search is keyword only. `title`
counts as a name in `identifiable.resolves`. A sum over a plain field is refused: only a quantity
has a unit. `statusable` compares the effective status (an archived entry is `archived`). A request
to an engine with no `caller` is refused, not read as the operator.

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
| `test_kb_reads_are_one_function.py` | the engine's scan, read through `KBFiles` | a new reader; list size 68 to 69 |
| `test_server_paths_are_placed_by_one_constructor.py` | 9 sites named `path` | clause paths and KB-relative paths; size 85 to 94 |
| `characterization/goldens`, MCP schema snapshots | new options, one new code each | additions only |

## Access

Pyrite: read and push work. fes2: read works; push not tried yet (if refused, Rust changes go to
`spike/fes2-patches/`). Other ecosystem repositories are private and are not used here.
