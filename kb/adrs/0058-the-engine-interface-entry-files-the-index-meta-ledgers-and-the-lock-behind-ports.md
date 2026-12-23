---
id: adr-0058
title: "The engine interface: entry files, the index, meta ledgers and the lock behind ports; values in, values out"
type: adr
tags:
- architecture
- storage
- services
- testing
importance: 5
adr_number: 58
status: proposed
date: "2026-12-23"
---

# ADR-0058: The engine interface: entry files, the index, meta ledgers and the lock behind ports; values in, values out

## Status note

Proposed 2026-12-23 as part of the core-hardening plan (`kb/roadmap.md`,
"Core hardening: the phases", Phase 3). Nothing here is built. No code moves
until this ADR and ADR-0059 are accepted. Figures were measured on `dev` at
`fab18175`; issue #2711 (the storage-reach inventory) replaces them with a
classified table, and this ADR's Context is updated from it before
acceptance.

It amends no accepted ADR. It gives a home to a question
`kb/maps/code-layers.md` leaves open: "The target layering for the inner
packages is not decided in an ADR."

## In short

Pyrite has a fence between its surfaces and its services, and a fence that
stops storage importing services. It has none between the services and the
insides of storage. This ADR draws that line and names what crosses it: four
ports (entry files, the index, meta ledgers, the lock), plain values as
arguments and results, errors as codes, and a caller on every call. A test
fails when a service goes around it.

## Context

"The engine" in this ADR means the part of Pyrite beneath the services that
reads and writes a KB's files, keeps the derived index, appends and rebuilds
meta, and holds the lock: `pyrite/storage` and the file helpers in
`pyrite/utils` today. `kb/design.md` also calls the whole of Pyrite "an
engine" (as opposed to a workflow prescription). That sense is not the one
used here.

What the code does today:

1. **Half of the interface exists.** The index sits behind a `Protocol`
   (`SearchBackend`, `pyrite/storage/backends/protocol.py`, about 45 methods)
   with a conformance suite that runs once per backend
   (`tests/backends/test_backend_conformance.py`, 134 tests). The file half
   has no interface: `KBRepository`, `file_operations.py` and `index.py` are
   concrete classes.
2. **Services reach beneath storage's public classes, and nothing forbids
   it.** 40 of 63 modules under `pyrite/services` import `pyrite.storage`.
   Inside `pyrite/services`: `execute_sql` 100 uses, `PyriteDB` 87,
   `KBRepository` 74, `KBFiles` 65, `sqlite3` 40, `_raw_conn` 38. Rule 1 of
   `tests/test_layer_boundaries.py` scans surfaces only.
3. **`KBService` is not far from the line.** It has 9 storage imports (3 of
   private names), 6 `execute_sql` uses, 4 of `self.db.session`. Its other
   `self.db.*` calls, about 40, are named reads `SearchBackend` already
   declares.
4. **One database handle holds the derived index and the application's own
   state.** `pyrite/storage/models.py` declares users, sessions, grants,
   settings, stars, worktree rows and reviews beside entries, tags, links and
   blocks. By type they cannot be told apart.
5. **The engine calls up.** Storage imports the plugin registry in four
   places; one of them creates plugin tables whenever the database handle is
   constructed, so a read can create tables (#1042, ratchet 2).
6. **The caller crosses invisibly.** Who is acting and where the call comes
   from travel in context variables that code beneath the services reads.
   ADR-0059 is about this.

ADR-0057 (accepted) already decides the file half's shapes: a read returns a
loaded entry or an `Unreadable`, and only a loaded entry can be written.
ADR-0055 (accepted) decides the meta ledger's format. ADR-0042 decides the
write operations. This ADR does not redesign any of them. It names them as
one interface and fences it.

Why now: principle 11 (explore, then compile). The write path, the reach
rules, the file format and the file boundary have each stabilised into an
ADR (0042, 0052, 0055, 0057). The plugin API (ADR-0040, accepted and
unbuilt) needs something stable to stand on; without this line a plugin
handle would wrap internals that keep moving.

## Decision

**1. Four ports, one package.**

| Port | What it offers | Where its shape is decided |
|---|---|---|
| Entry files | `read`, `scan`, `write`, `delete`, `move`, create | ADR-0057 |
| Index | the named reads and searches of `SearchBackend`; sync; health | `SearchBackend` as it is, renamed or wrapped |
| Meta | append a record to an entry's ledger; read a ledger; rebuild an entry's meta from file and ledger | ADR-0055 decisions 3 and 3a; `meta_append` |
| Lock | the per-KB lock | `utils/file_lock.py` |

One package re-exports them. Nothing outside the engine imports anything
else from `pyrite.storage`.

**Meta is core.** Where meta is stored, the ledger format, appending,
reading and rebuilding, and the conformance vectors for them are the
engine's and are part of this interface (maintainer, 2026-12-23). What is
built *on* meta (verifying claims, checkers, staleness, ledger-heavy review
flows) is behaviour and belongs above the line, in a plugin (ADR-0060). The
Meta port is tuned for the ordinary case: a KB with some declared metadata
and no checkers. A KB that declares no meta opens no ledger on a read or a
write.

**2. Values cross the line.** Arguments and results are plain data: ids, KB
names, KB-relative paths, operations (ADR-0042's `Set`, `Unset`, `Append`,
`Remove`), dicts, bytes, hashes. No connection, cursor, ORM session, open
file, absolute path or plugin class crosses. A read that can be large is
paged or streamed. Every hash that crosses is `sha256:` (ADR-0055): content
hashes, value hashes, and body, block, heading and quote anchors alike. One
algorithm.

*The test of this decision:* every port method's signature can be written
as JSON, and a contract test serialises each call and each result.

**3. Errors cross as codes.** The engine raises the error classes of
`docs/json-contracts.md` with their codes. No SQLite, OS or YAML exception
type escapes (ADR-0052 N3 already requires this of text).

**4. The engine does not call up.** It imports nothing from services,
plugins or surfaces. Types reach it as declared data: the merged schema
`pyrite orient` reports (core, then a plugin's field schemas, then
`kb.yaml`). A plugin loader that turns frontmatter into a class runs above
the line, on a loaded value. Hooks and validators run in the write service
before the engine is asked; they may refuse, never change (ADR-0045
decision 9). Issue #2717.

**5. A caller is on every call.** No port is reachable without an engine
session, and a session is opened with a caller. ADR-0059 decides what the
caller is.

**6. Application state is not the engine's.** Users, sessions, grants,
settings, stars, worktree rows and review rows get their own handle and
their own operations. Whether they also get their own file is ADR-0039's
question. Issue #2719.

**7. What the interface may not assume.** That the engine shares a process
with its caller. That it is backed by SQLite. That a query is SQL
(ADR-0028's query form is the query form). That a plugin can add a table to
it. That identity can be read from process state.

Plugin-owned index tables remain, as a capability of Pyrite's native engine
only (maintainer, 2026-12-23): `get_db_tables`, `get_db_columns` and
`get_migrations` keep working and are not deprecated. They are outside the
interface: a plugin that uses them declares it (ADR-0060), and the
interface is meant to reduce the need for them over time.

**8. The fence.** `tests/test_services_reach_storage_through_the_engine.py`:
a shrink-only allow list keyed by (module, symbol), seeded from the
inventory, in the `pins` set (ADR-0054). Issue #2716. `KBService` moves
first (#2720); the other services follow by family, counted down by the
fence (#2721).

## Alternatives considered

- **One `execute(request)` entry point instead of ports.** A smaller
  surface and one place for the caller check. But every call site changes at
  once, and Python callers lose their types. Decision 2 keeps this a
  mechanical step later: if every call is already a serialisable value, one
  entry point is a wrapper.
- **A facade over today's classes with no value rule.** Cheap. It assumes
  one process for ever, and it does not stop a connection leaking through a
  return value.
- **Do nothing below the services and fence only plugins.** The plugin
  handle then wraps internals that keep moving, and the plugin API's promise
  ("a change inside the core does not break you") rests on review.

## Consequences

- `SearchBackend` keeps its 134-test suite, which becomes the Index port's
  contract tests. Wiring the Postgres backend (#2615) becomes a config choice
  among Index implementations, still experimental.
- `ctx.db` leaves the plugin contract, with a warning first (ADR-0060,
  #2722).
- A second, in-memory implementation of the ports exists in the test tree
  as the design test of the plugin API (#2723). It is a test fixture. It
  also makes it possible for implementations other than Pyrite's to be
  graded on the same contract (ADR-0061).
- Cost: a wide, mostly mechanical change over about 20 modules for
  `KBService` and the fence, then about 30 service modules in the long tail.
  The estimate is low-confidence until #2711 and the spikes on #2717, #2718
  and #2719 report.
- `kb/design.md` gains a "does not match yet" bullet for the missing middle
  fence when this is accepted. It does not gain a twelfth principle: this is
  principle 8 applied to the storage layer.

## This ADR is wrong if

- The file half cannot be expressed as values: ADR-0057 slice 1 (#2712)
  shows that a loaded entry must carry a live object (an open handle, or a
  plugin class instance the index depends on). Decision 2 then fails.
- Hooks cannot run above the line. `kb/design.md` says a create still takes
  a hook's changes; the create path has not been read for this.

## Questions for the maintainer

1. **The package name.** `pyrite.engine` (recommended), `pyrite.storage.api`
   or another. `kb/design.md` uses "engine" for all of Pyrite; this ADR's
   Context says which sense it means.
2. **Ports, or one entry point?** Recommended: ports as Python protocols
   whose arguments and results are values.
3. **May `scan` be lazy across the line, or must it page?**
4. **Is a claim an engine operation?** Today a claim is a compare-and-set
   write to the entry's frontmatter (`KBService.claim_entry`), serialised by
   the file lock. Recommended for now: it stays a write in the task service,
   with no behaviour change, and the Lock port offers only the lock. It
   becomes an engine operation the day a lease that is not a file edit is
   wanted.
5. **Hooks and validators above the line** (decision 4): confirm after the
   spike on #2717.
