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
levels for what a tool *does*: reads of broken files, writes, refusals and
the error shape, and authorization. Each is data. A tool states the levels
it passes, and Pyrite's own CI runs every level not marked experimental.

## Context

What exists: `conformance/run.py` (stdlib only), `conformance/ADAPTER.md`
(a CLI and JSON adapter protocol), the `pyrite` and `stub` adapters,
fixtures and expected readings, the meta vectors (`hash`, `filename`,
`parse`, `rebuild`, `convert`, `inline`), a shrink-only `known-gaps/` list,
and the `format-conformance` CI job. Levels L0 (reads) and L0+ (pinning
ids) ship. Open: L1 #2580, L2 #2581, L3 #2582, the outside reader #2583,
adapter parse and rebuild #2621.

What is missing: Pyrite's central promise is about writes ("a write does
what was asked, loses nothing, and reports it", principle 3), and the only
statement of which bytes change for a given operation on a given file is
Pyrite's own Python tests. The same is true of refusals, of the error
envelope and exit codes, and of who may do what. A plugin author, or the
author of another tool that reads and writes these files, cannot check
their work against any of it without reading Pyrite's source.

## Decision

**1. Two ladders, one runner.**

Format levels (ADR-0055 decision 8, unchanged):

| Level | What it grades | Issue |
|---|---|---|
| L0 | reads | shipped |
| L0+ | pinning ids | shipped |
| L1 | opening a KB changes nothing | #2580 |
| L2 | the write table | #2581 |
| L3 | two tools round-trip each other's writes | #2582 |
| outside reader | a fifty-line reader that knows only the spec | #2583 |

Operation levels (new):

| Level | What it grades |
|---|---|
| O1 reads | get and list; the broken-file table of #2708 as vectors: each form answers `undetermined` or names the file; no surface answers "free" silently |
| O2 writes | each ADR-0042 operation (`Set`, `Unset`, `Append`, `Remove`, body replace): input file, operation, expected whole file byte for byte, or `noop` |
| O3 refusals and error shape | unreadable file, read-only KB, conflict, unknown KB, validation failure: the error code, the envelope's keys, the exit code (`docs/json-contracts.md`) |
| O4 authorization | caller kind by KB state by operation gives allowed, refused, or indistinguishable from missing: the ADR-0043 matrix (#587) and the operation-to-capability table of ADR-0059, as data |

**2. A vector is data.** A KB fixture, a request, a caller, and an expected
outcome, all JSON, one vector per file. An expected write is a whole file,
never a diff. Search ranking is not part of the contract and has no
vectors.

**3. One hash algorithm.** Every hash in a vector is `sha256:` (ADR-0055):
content hashes, `value_hash`, and body, block, heading and quote anchors
alike.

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

- O1 to O3 go through the CLI adapter and need no engine interface. They
  can start as soon as this ADR is accepted and the test and CI criteria on
  #2695 hold. O4 waits on ADR-0059 and #587 phase 1. Issue #2725.
- O2 freezes byte-level write behaviour. That is the point, and it is real
  design work: a vector that pins an accident becomes a contract. Each O2
  vector cites the ADR-0042 clause it states.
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

1. Are the four operation levels the right cut, and is the `O` naming
   acceptable beside `L`?
2. Should the suite carry a version and a manifest from the first operation
   level, or after O3?
