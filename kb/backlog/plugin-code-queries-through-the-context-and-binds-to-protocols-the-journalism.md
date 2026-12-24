---
id: plugin-code-queries-through-the-context-and-binds-to-protocols-the-journalism
title: "Plugin code queries through the context and binds to protocols: the journalism pilot rebinds its reads"
type: backlog_item
tags:
- plugins
- contract
- journalism
- protocols
- extensions
importance: 5
metadata:
  milestone: 0.29
kind: feature
status: proposed
priority: high
effort: L
rank: 0
links:
- target: adr-0056
  relation: related
  kb: pyrite
---

> **Revised 2026-12-24** (ADR-0056 rewritten to two layers: protocols are the engine, extensions the supported escape hatch). Binding to protocols is preferred, not required: the journalism pilot moves reads onto the algebra where that is simpler, and keeps its own queries (through the narrowed session) where it is not.

Part of the rollout of ADR-0056 (proposed). Nothing here starts before the maintainer accepts that ADR, except where the item says so. Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.29. **Depends on:** #384 and #1529 (the context services); the where-clause, edge-table and quantifiable items.
- **Principles:** 8, 6.

## Problem

Extension code names types. The five validators hold 27 `entry_type == "<name>"` branches, and the five extensions' sources hold 92 comparisons of `entry_type` with a literal. journalism-investigation calls `list_entries(..., limit=5000)` or more at 22 sites and filters in Python. software-kb reads core tables through `_raw_conn` at 25 sites in `plugin.py`, which skip the change-set overlay (#1315). The four core `find_*` reads skip it too (`_READS_FROM_MAIN`, `backends/overlay_backend.py:1068`).

## Acceptance

- [ ] `ctx.index` gains `query(text=, where=, agg=)` and `types_satisfying(*protocols)`, in the façade and its snapshot test.
- [ ] Validators and rubric checkers are told which protocols the type satisfies.
- [ ] journalism-investigation's timeline, network, ownership chain and money-flow reads go through `ctx.index.query`. Each keeps its tool name and result shape; a parity test per tool is named in the PR.
- [ ] A KB with a type the plugin has never heard of, bound to `temporal`, appears in `investigation_timeline`. That is the test that the binding is to the protocol.
- [ ] The conformance kit counts entry-type names in a plugin's source as a list that may only shrink, and reports them; it does not refuse a plugin for them in 0.29.
- [ ] A read made through `ctx.index.query` inside a change set sees the change set.

## Out of scope

Extracting the plugin to its own repository (ADR-0040 section 7).
