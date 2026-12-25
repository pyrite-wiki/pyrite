---
id: the-twelve-plugin-methods-outside-the-frozen-contract-warn-and-adr-0040-s
title: "The extension contract is written down: the method sort, the native capability, get_protocols warned, ADR-0040 amended"
type: backlog_item
tags:
- plugins
- contract
- docs
importance: 5
metadata:
  milestone: 0.29
kind: chore
status: proposed
priority: medium
effort: M
rank: 0
links:
- target: adr-0056
  relation: related
  kb: pyrite
---

> **Revised 2026-12-24** (ADR-0056 rewritten to two layers: protocols are the engine, extensions the supported escape hatch). This item no longer deprecates twelve methods. Under the rewrite, 19 methods stay supported as the extension API, `get_db_columns` is native only, and only `get_protocols` (no implementer) warns for one release before it is withdrawn. The acceptance below was rewritten to that scope.

Part of the rollout of ADR-0056 (accepted 2026-12-25, with D1–D13 and D18–D20; its D14–D17 and D21 moved to ADR-0060, proposed). Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.29. **Depends on:** ADR-0056 decisions D6 and D13 (the sort; `get_protocols`'s removal release), and ADR-0060 questions 6 and 7 (the narrowed handles and the per-call session; formerly ADR-0056 D14 and D15, moved to ADR-0060 on 2026-12-25 and open there).
- **Principles:** 9; CONTRIBUTING, "Removing or renaming a public option".

## Problem

The first draft sorted 20 methods into 8 that freeze and 12 that leave. The rewrite sorts 21: 19 supported (9 code, 10 data a pack can also declare), `get_db_columns` native only, `get_protocols` withdrawn. An out-of-tree plugin may implement `get_protocols`, so it warns for a release before it goes.

## Acceptance

- [ ] `get_protocols` warns once per plugin at registration, naming its removal in 0.30 (ADR-0056 D13). No other method warns.
- [ ] A `DeprecationWarning` shim covers the window ADR-0040 section 4 sets; `docs/json-contracts.md` and a `changelog.d/` fragment record it.
- [ ] ADR-0040 carries the amendments ADR-0056 names, including the method sort (19 supported, `get_db_columns` native only, `get_protocols` withdrawn) and the "native" capability. They were accepted with ADR-0056 on 2026-12-25 and are applied by [[apply-adr-0056-s-accepted-amendments-to-adr-0014-adr-0017-adr-0045-adr-0040-and]]; this item checks that the extension contract it writes down matches them.
- [ ] The plugin docs and the extension template state the same method sort and how an extension declares the "native" capability.
- [ ] The kit reports an extension's native use and the count of entry-type names in its code, and fails on neither.
- [ ] The in-tree extensions load with warnings as errors: a test loads all of them and none warns.
- [ ] `kb/maps/plugins-protocols-and-extensions.md` and the roadmap's 0.29 paragraph are updated (the amendments to ADR-0014, ADR-0017, ADR-0045 and `kb/design.md` principle 6 are applied by [[apply-adr-0056-s-accepted-amendments-to-adr-0014-adr-0017-adr-0045-adr-0040-and]]).
- [ ] Contributors with an open plugin or extension pull request are told on that pull request what changes for them and what does not.
- [ ] The repository is searched for each method name and for "twelve methods" (`docs/`, `kb/`, `README*`, `AGENTS.md`, `extensions/*/README*`, `.claude/`), and every mention is updated or dated.

## Out of scope

Removing `get_protocols` in 0.30, or removing any other method. Each is a later release and a separate item.
