---
id: format-conformance-suite-fixtures-runner-pyrite-s-adapter-and-the-read-level-l0
title: "Format conformance suite: fixtures, runner, Pyrite's adapter, and the read level (L0)"
type: backlog_item
tags:
- testing
- format
- compatibility
importance: 5
metadata:
  milestone: 0.27.2
kind: feature
status: proposed
priority: high
effort: M
rank: 0
links:
- target: adr-0055
  relation: related
  kb: pyrite
---

- **Milestone:** 0.27.2, slips first to 0.28. It adds no public surface, so it can ride any train.
- **Depends on:** ADR-0055 proposed (not necessarily accepted: the suite is how the ADR's claims are tried). L0's "fields as written" cases depend on #2402 slice 2 / #2379 and start on the known-gaps list.
- **Related:** #2469 (an upgrade fixture for task queues) and `tests/fixtures/user-kbs/` use the same idea for one version pair; `tests/fixtures/roundtrip/` seeds the `spellings` fixture.
- **Review:** the maintainer's (it adds a `goldens` row to `tests/pins_surface.py` and a CI job).

## Problem

Pyrite's file format is pinned only by tests that import Pyrite. `tests/test_roundtrip_identity.py`, `tests/test_user_kb_upgrade_fixtures.py` and `tests/test_doc_write_as_patch.py` each prove something about Pyrite's code; none can be run by another tool, and none states the expected reading of a file as data. So "any tool can use the files" has no test a second tool could fail.

## Design (from ADR-0055 decision 8)

- `conformance/fixtures/<name>/`: a small synthetic KB. `conformance/expected/<name>/read.json`: for every `.md` file, `{path, id, type, frontmatter (the mapping as written), body_sha256, links[]}`, or `{path, refuse: "<reason class>"}`.
- `conformance/run.py`: stdlib only, imports nothing from `pyrite`. `run.py --adapter <executable> --level L0 [--fixture name]`. It copies each fixture to a temp directory, initialises git there, calls the adapter, and compares.
- **Adapter protocol:** an executable called as `<adapter> read <kb-dir> <relative-path>`, `<adapter> list <kb-dir>`, printing one JSON document. Exit 0 with `{"refuse": ...}` is a refusal; a non-zero exit is an adapter failure. `conformance/ADAPTER.md` documents it in one page.
- `conformance/adapters/pyrite`: wraps `pyrite get --format json` and `pyrite list-entries`, in a throwaway `HOME`.
- `conformance/known-gaps/pyrite.txt`: `fixture/case  #issue`, shrink-only, registered with `scripts/check_ratchets_only_shrink.py`.

First two fixtures in this item: `hand-written` (no `kb.yaml`) and `typed` (declared types, `links:`, `sources:`, a `claims:` list, and a small `.kb/` of metadata records beside the entries). The runner reads every fixture twice, as given and with `.kb/` deleted: ADR-0055's invariant is that deleting metadata loses records about entries, never entries. No fixture contains real names or real reporting.

## Acceptance

- [ ] `python3 conformance/run.py --adapter conformance/adapters/pyrite --level L0` passes on both fixtures, with any failing case on the known-gaps list beside an open issue number.
- [ ] The L0 content answers for each fixture are equal with `.kb/` present and with it deleted; the runner reports the deleted-`.kb/` pass as its own case.
- [ ] The runner fails when an expected file is edited to a wrong id, type, key or body hash (a red run is shown on the PR; `scripts/verify-red.sh`).
- [ ] `run.py` has no `import pyrite` and no third-party import (a test reads its AST).
- [ ] A CI job `format-conformance` runs L0 on every pull request; it takes under a minute.
- [ ] `conformance/expected/**` is listed in `tests/pins_surface.py` under `goldens`, with the edit that kind allows.
- [ ] `conformance/ADAPTER.md` exists; CONTRIBUTING "Regenerating goldens" says when a manifest changes (only with a format change, in the same PR).

## Non-goals

Levels L1 to L3 and the other six fixtures (separate items, after this one). No change to Pyrite's behaviour: a mismatch found here is filed as its own issue and listed as a known gap.
