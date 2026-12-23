---
id: adr-0061
title: "The engine contract is testable from outside: conformance levels, operation vectors, one runner (extends ADR-0055 decision 8)"
type: adr
tags:
- architecture
- conformance
- testing
- format
importance: 4
adr_number: 61
status: proposed
date: "2026-12-23"
---

# ADR-0061: The engine contract is testable from outside: conformance levels, operation vectors, one runner (extends ADR-0055 decision 8)

## Status note

Proposed 2026-12-23 as part of the core-hardening plan (`kb/roadmap.md`,
"Core hardening: the phases", Phase 5). Nothing here is built beyond what
`conformance/` already holds. It extends ADR-0055 decision 8 (the
conformance suite is the mechanism) from the file format to operations. The
maintainer's direction (2026-12-23): build the suite out in this
repository's `conformance/` now, and nail the contract down here.

## In short

`conformance/` can already grade any tool on reading a KB and on the meta
vectors, through a small adapter and a stdlib-only runner. This ADR adds
levels for what a tool *does* beyond the write table ADR-0055 already
defines (L2): reads of broken files, refusals and the error shape, and
authorization. Each is data. A tool states the levels
it passes, and Pyrite's own CI runs every level not marked experimental.

## Context

What exists: `conformance/run.py` (stdlib only), `conformance/ADAPTER.md`
(a CLI and JSON adapter protocol), the `pyrite` and `stub` adapters,
fixtures and expected readings, the meta vectors (`hash`, `filename`,
`parse`, `rebuild`, `convert`, `inline`), a shrink-only `known-gaps/` list,
and the `format-conformance` CI job. L0 (reads) ships and is defined in
ADR-0055 decision 8.2. L0+ (pinning ids) ships and is defined in
`conformance/ADAPTER.md`, not in ADR-0055. Open: L1 #2580, L2 #2581,
L3 #2582, the outside reader #2583, adapter parse and rebuild #2621.

Writes already have a level. ADR-0055 decision 8.2 defines **L2 Write**: a
table of operations (set, append, remove, unset, replace body, rename,
delete, record meta), each with the expected state afterwards, entry files
compared by bytes. It is specified and not built (#2581). Some write vectors
exist today as data: the L0+ pin goldens, `meta/convert` and `meta/inline`.

What is missing, and has no level: what a read answers for a file that
cannot be read; refusals, the error envelope and exit codes; and who may do
what. Pyrite's central promise ("a write does what was asked, loses nothing,
and reports it", principle 3) is only half stated by L2, because "reports
it" and "refuses without changing anything" are not in it. Today those are
stated only by Pyrite's own Python tests. A plugin author, or the
author of another tool that reads and writes these files, cannot check
their work against any of it without reading Pyrite's source.

## Decision

**1. Two ladders, one runner.**

Format levels (unchanged by this ADR):

| Level | What it grades | Issue |
|---|---|---|
| L0 | reads (ADR-0055 8.2) | shipped |
| L0+ | pinning ids (`conformance/ADAPTER.md`) | shipped |
| L1 | opening a KB changes nothing | #2580 |
| L2 | the write table: each operation, expected bytes afterwards (ADR-0055 8.2) | #2581 |
| L3 | two tools round-trip each other's writes | #2582 |
| outside reader | a fifty-line reader that knows only the spec | #2583 |

Operation levels (new):

| Level | What it grades |
|---|---|
| O1 reads | get and list; the broken-file table of #2708 as vectors: each form answers `undetermined` or names the file; no surface answers "free" silently |
| O2 | **Not a level.** An earlier draft had "O2 writes"; it duplicated L2. Writes are L2 (#2581). The two things that draft added go elsewhere: a request that changes nothing writes nothing (`noop`) is proposed as rows of the L2 table; a write that is refused is O3 |
| O3 refusals and error shape | unreadable file, read-only KB, conflict, unknown KB, validation failure: the error code, the envelope's keys, the exit code (`docs/json-contracts.md`), and that no byte on disk changed |
| O4 authorization | caller kind by KB state by operation gives allowed, refused, or indistinguishable from missing: the ADR-0043 matrix (#587) and the operation-to-capability table of ADR-0059, as data |

**2. A vector is data.** A KB fixture, a request, a caller, and an expected
outcome, all JSON, one vector per file. An expected write is a whole file,
never a diff. Search ranking is not part of the contract and has no
vectors.

**3. One hash algorithm.** Every hash in a vector is SHA-256. ADR-0055
recorded decision 23 fixes this for `value_hash`; the maintainer's ruling of
2026-12-23 extends it to every value hash, including body, block, heading
and quote anchors. ADR-0058 lists the sites in Pyrite that differ today and
asks what the ruling requires of them (its question 6). No vector is written
for a hash whose spelling that question leaves open.

**4. The adapter protocol grows by one subcommand per level family**
(`conformance/ADAPTER.md`). An adapter that lacks one answers "not
supported". That is reported as a gap and never as a pass. This settles
#2621's open question.

**5. Experimental levels and vectors are marked in the vector file.**
Pyrite's CI runs the rest. Vectors that depend on how an id-less file is
named stay experimental until Pyrite's own switch to path ids (#2579).

**6. Known gaps shrink.** A case Pyrite does not pass yet is listed in
`conformance/known-gaps/pyrite.txt` beside an open issue (ADR-0055 8.5).

**7. Two forms, one set of cases.** In-process, the port contract tests
(the pattern of `tests/backends/test_backend_conformance.py`: one
parametrised fixture, widened to every port of ADR-0058) grade an
implementation of the interface, and are what the plugin API's design test
uses (#2723). From outside, the JSON vectors grade any tool through its
adapter. Stable cases are written once as vectors and read by both.

**8. The suite lives in this repository,** under `conformance/`, and stays
copyable: the runner imports nothing from Pyrite (ADR-0055 8.6).

## Alternatives considered

- **Keep the contract in Pyrite's Python tests.** No outside tool can run
  them, and they describe the implementation's shape as much as the
  contract's.
- **A separate repository for the suite now.** It would split the vectors
  from the ADRs and the code that change with them while the contract is
  still moving. `conformance/` is already copyable; moving it later is a
  move, not a build.
- **Grade operations only in-process.** That tests an implementation of the
  ports but not a tool as its users meet it. The CLI is the product for an
  agent; O3 has to drive it.

## Consequences

- O1 and O3 go through the CLI adapter and need no engine interface. They
  can start as soon as this ADR is accepted and the test and CI criteria on
  #2695 hold. O4 waits on ADR-0059 and #587 phase 1. Issue #2725.
- L2 (#2581) freezes byte-level write behaviour. That was ADR-0055's
  decision, not this one's. It is real design work: a vector that pins an
  accident becomes a contract. This ADR asks only that each L2 row cite the
  ADR-0042 clause it states, and that `noop` rows be added.
- `conformance/expected/` files are protected goldens. New vector
  directories join them in `tests/pins_surface.py` (the maintainer's edit).
- The CI workflow change is the maintainer's.

## Not decided here

- Wiring any outside suite into Pyrite's CI.
- A version number and a manifest for the suite as a whole. It needs one
  before any tool can say "passes version N at level M"; proposed as a
  follow-up once O1 to O3 exist.
- Levels for claims and leases: they wait on ADR-0058 question 4.

## Questions for the maintainer

1. Are the three operation levels (O1, O3, O4) the right cut, and is the
   `O` naming acceptable beside `L`? Should they be renumbered O1 to O3 now
   that writes are L2? *Recommended:* renumber at acceptance; the numbers
   are kept here only so that issues already filed (#2725, #587) still read
   correctly while this is proposed.
2. Should the suite carry a version and a manifest from the first operation
   level, or after O3?
