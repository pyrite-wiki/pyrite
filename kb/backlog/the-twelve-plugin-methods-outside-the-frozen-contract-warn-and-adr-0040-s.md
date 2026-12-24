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

> **Revised 2026-12-24** (ADR-0056 rewritten to two layers: protocols are the engine, extensions the supported escape hatch). This item no longer deprecates twelve methods. Under the rewrite, 18 methods stay supported as the extension API, `get_db_columns` is native only, and only `get_protocols` (no implementer) warns for one release before it is withdrawn. The acceptance below is superseded where it says otherwise: warn only for `get_protocols`; write the method sort and the "native" capability into ADR-0040's amendment and the plugin docs; the kit reports native use and entry-type names without failing.

Part of the rollout of ADR-0056 (proposed). Nothing here starts before the maintainer accepts that ADR, except where the item says so. Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.29. **Depends on:** ADR-0056 decision D6 (the sort and the removal release, both the maintainer's); the type-pack proof; every in-tree extension converted first.
- **Principles:** 9; CONTRIBUTING, "Removing or renaming a public option".

## Problem

ADR-0056 sorts `PyritePlugin`'s 20 methods: 8 stay code and freeze in 0.29; 10 return data that a type pack declares; `get_db_columns` is replaced by projections and `get_protocols` is withdrawn. Four of the twelve have no implementer in tree (`get_db_columns`, `get_collection_types`, `get_migrations`, `get_protocols`); `get_rubric_checkers` has none either, and stays. An out-of-tree plugin may implement any of them, so none can leave in one step.

## Acceptance

- [ ] Each of the twelve warns once per plugin at registration, naming the type-pack key that replaces it and the release that removes it. The release is the one the maintainer's decision names.
- [ ] A `DeprecationWarning` shim covers the window ADR-0040 section 4 sets; `docs/json-contracts.md` and a `changelog.d/` fragment record it.
- [ ] No in-tree extension triggers a warning: a test loads all of them with warnings as errors.
- [ ] ADR-0040 gains "Amendment (proposed): type packs and protocol-bound plugins", carrying the ten amendments ADR-0056 names, worded as proposed until the maintainer accepts the text.
- [ ] ADR-0014, ADR-0017 and ADR-0045 gain a dated note pointing at their amendments; `kb/maps/plugins-protocols-and-extensions.md`, `kb/design.md` principle 6 and the roadmap's 0.29 paragraph are updated.
- [ ] Contributors with an open plugin or extension pull request are told on that pull request what changes for them and what does not.
- [ ] The repository is searched for each method name (`docs/`, `kb/`, `README*`, `AGENTS.md`, `extensions/*/README*`, `.claude/`) and every mention is updated or dated.

## Out of scope

Removing any method. That is a later release and a separate item.
