---
id: a-type-pack-with-no-python-zettelkasten-re-expressed-as-files-passing-its-tests
title: "A type pack with no Python: zettelkasten re-expressed as files, passing its tests through the CLI"
type: backlog_item
tags:
- plugins
- extensions
- type-pack
- zettelkasten
importance: 5
metadata:
  milestone: 0.29
kind: feature
status: proposed
priority: medium
effort: M
rank: 0
links:
- target: adr-0056
  relation: related
  kb: pyrite
---

> **Revised 2026-12-24** (ADR-0056 rewritten to two layers: protocols are the engine, extensions the supported escape hatch). Moved to 0.29. The pack is the proof that the pack route works; it is not a requirement that other extensions convert.

Part of the rollout of ADR-0056 (proposed). Nothing here starts before the maintainer accepts that ADR, except where the item says so. Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.28. **Depends on:** the slot-map item; the edge-table item for `zettel_graph`.
- **Principles:** 6, 1.

## Problem

ADR-0056 claims a domain can be added as files only. Nothing proves it. zettelkasten is the smallest extension (768 source lines, 2 entry classes with no method beyond serialisation, 2 read tools, 4 CLI commands, no table, no hook) and is the reference example ADR-0040 keeps in tree.

## Acceptance

- [ ] A directory of files (a `kb.yaml` fragment with the two types, their fields, slots and relationship types, and a `SKILL.md`) installs by copy or by `pyrite init`, with no Python imported from it.
- [ ] The extension's current behaviour tests pass against the pack through the CLI, or each one that cannot is listed with the reason. Tests are moved, not deleted.
- [ ] A parity test shows the pack's types index to the same rows as the classes do (ADR-0045, "What must be learned first", question 1).
- [ ] What still needs code is written down as a list: each `zettel` CLI verb and each tool, marked "a saved view over the algebra" or "stays code, because".
- [ ] The layout of a type pack is documented in one page, which the journalism pilot then follows.

## Out of scope

Deleting the Python extension. It stays until the maintainer decides its removal, with the two releases that needs.
