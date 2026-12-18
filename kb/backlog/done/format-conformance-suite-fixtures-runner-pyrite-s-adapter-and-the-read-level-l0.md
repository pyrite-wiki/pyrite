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
status: superseded
priority: high
effort: M
rank: 0
links:
- target: adr-0055
  relation: related
  kb: pyrite
github_issue: 2593
---

- **Milestone:** 0.27.2, slips first to 0.28. It adds no public surface, so it can ride any train.
- **Depends on:** ADR-0055 proposed (not necessarily accepted: the suite is how the ADR's claims are tried). L0's "fields as written" cases depend on #2402 slice 2 / #2379 and start on the known-gaps list.
- **Related:** #2469 (an upgrade fixture for task queues) and `tests/fixtures/user-kbs/` use the same idea for one version pair; `tests/fixtures/roundtrip/` seeds the `spellings` fixture.
- **Review:** the maintainer's (it adds a `goldens` row to `tests/pins_surface.py` and a CI job).

## Problem

Pyrite's file format is pinned only by tests that import Pyrite. `tests/test_roundtrip_identity.py`, `tests/test_user_kb_upgrade_fixtures.py` and `tests/test_doc_write_as_patch.py` each prove something about Pyrite's code; none can be run by another tool, and none states the expected reading of a file as data. So "any tool can use the files" has no test a second tool could fail.

## Design (from ADR-0055 decision 8)

- `conformance/fixtures/<name>/`: a small synthetic KB. `conformance/expected/<name>/read.json`: for every `.md` file, `{path, id, type, frontmatter (the mapping as written), body_sha256, links[]}`, or `{path, refuse: "<reason class>"}`. `conformance/expected/<name>/declarations.json`: the `meta_fields` declarations the fixture's `kb.yaml` makes, as JSON, each with its expected answer, `accepted` or `{refused: "<reason class>"}`. This JSON copy is how the runner knows the declarations without parsing YAML.
- `conformance/run.py`: stdlib only, imports nothing from `pyrite`. `run.py --adapter <executable> --level L0 [--fixture name]`. It copies each fixture to a temp directory, initialises git there, calls the adapter, and compares.
- **Adapter protocol:** an executable called as `<adapter> read <kb-dir> <relative-path>`, `<adapter> list <kb-dir>` and `<adapter> declarations <kb-dir>` (each declaration in the fixture's `kb.yaml` and the tool's answer to it), printing one JSON document. Exit 0 with `{"refuse": ...}` is a refusal; a non-zero exit is an adapter failure. `conformance/ADAPTER.md` documents it in one page.
- `conformance/adapters/pyrite`: wraps `pyrite get --format json` and `pyrite list-entries`, in a throwaway `HOME`.
- `conformance/known-gaps/pyrite.txt`: `fixture/case  #issue`, shrink-only, registered with `scripts/check_ratchets_only_shrink.py`.

First two fixtures in this item: `hand-written` (no `kb.yaml`) and `typed` (declared types, `links:`, `sources:`, a `claims:` list, and a small `.kb/meta/` of meta records beside the entries). The runner reads every fixture twice, as given and with `.kb/meta/` deleted: ADR-0055's invariant is that the never-meta keys, and every key the KB has not declared meta, are always in the file. Declarations are checked in two parts, and the runner parses no YAML for either. The runner checks every declaration a manifest marks `accepted` against ADR-0055's never-meta list (3a.2) and the closed split lists (3a.3), and fails the suite if one breaks them: a fixture may not rely on a declaration the contract refuses. Then it compares the adapter's `declarations` answer with the manifest: a declaration marked `refused` passes when the tool refuses it and fails when the tool accepts it. Manifests are JSON and record the frontmatter mapping under ADR-0055 decision 2's YAML reading. A case a tool may refuse (an anchor, a merge key) is marked "may refuse" and passes either way. No fixture contains real names or real reporting.

## Acceptance

- [ ] `python3 conformance/run.py --adapter conformance/adapters/pyrite --level L0` passes on both fixtures, with any failing case on the known-gaps list beside an open issue number.
- [ ] The L0 content answers for each fixture are equal with `.kb/meta/` present and with it deleted; the runner reports the deleted-`.kb/meta/` pass as its own case.
- [ ] Red cases for declarations, each shown on the PR: a manifest that marks `meta_fields: [status]` (a never-meta key whole) or `sources[].url` (off the split list) as `accepted` fails the runner's manifest check; and an adapter that accepts a declaration the manifest marks `refused` fails the comparison. Neither red case needs a fixture whose own expected answers are wrong: a fixture that carries a declaration the tool must refuse (the `kb-yaml` fixture, #2580) marks it `refused` in its manifest, and passes.
- [ ] The `typed` fixture carries a `meta_fields` declaration with a sub-key on the split lists, and a case that a reader which does not know the key ignores it and a rewrite of `kb.yaml` preserves it (moved here from #2568, so #2568 in 0.27.2 needs nothing from this item).
- [ ] `run.py` reads the never-meta list and the split lists from `conformance/meta-lists.json` (ADR-0055 3a.3, added by #2568), the one machine-readable copy that Pyrite's own check also pins against; no test parses the ADR's or the spec page's Markdown table. If this item lands before #2568, it adds the file and #2568 reuses it.
- [ ] The runner fails when an expected file is edited to a wrong id, type, key or body hash (a red run is shown on the PR; `scripts/verify-red.sh`).
- [ ] `run.py` has no `import pyrite` and no third-party import (a test reads its AST).
- [ ] A CI job `format-conformance` runs L0 on every pull request; it takes under a minute.
- [ ] `conformance/expected/**` is listed in `tests/pins_surface.py` under `goldens`, with the edit that kind allows.
- [ ] `conformance/ADAPTER.md` specifies the adapter interface; a stub adapter that answers from the manifests passes L0 when `run.py` is run from a copy of `conformance/` outside the repository with only the stdlib (ADR-0055 acceptance 8). CONTRIBUTING "Regenerating goldens" says when a manifest changes (only with a format change, in the same PR).

## Non-goals

Levels L1 (#2580, with the other six fixtures), L2 (#2581) and L3 (#2582), and the outside-reader check (#2583). No change to Pyrite's behaviour: a mismatch found here is filed as its own issue and listed as a known gap.

Tracked as #2593 on GitHub (2026-12-18).
