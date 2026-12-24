---
id: one-edge-table-for-links-references-and-relationship-entries-with-descendants
title: One edge table for links, references and relationship entries, with descendants and reachability
type: backlog_item
tags:
- protocols
- graph
- links
- index
- parentable
importance: 5
metadata:
  milestone: 0.29
kind: feature
status: proposed
priority: medium
effort: L
rank: 0
links:
- target: adr-0056
  relation: related
  kb: pyrite
---

> **Revised 2026-12-24** (ADR-0056 rewritten to two layers: protocols are the engine, extensions the supported escape hatch). Moved to 0.29. The change is visible to users (backlinks, outlinks, graph and orphans gain references and relationship entries): ship a parity test naming every difference on this repository's KB, a changelog entry, and an `origin = wikilink` filter that gives today's answer.

Part of the rollout of ADR-0056 (proposed). Nothing here starts before the maintainer accepts that ADR, except where the item says so. Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.28. **Depends on:** the protocol-table item; ADR-0056 decision D2 (including the protocol's name).
- **Principles:** 4, 8.

## Problem

Edges are in three tables: `link` (wikilinks and typed links), `entry_ref` (typed references) and `edge_endpoint` (relationship entries) (`pyrite/storage/models.py:159`, `:203`, `:226`). Backlinks, outlinks, the graph and orphans read `link` only (`backends/base_backend.py:1155-1470`), so a reference field or an ownership entry is invisible to them. ADR-0045 asked for a dependency protocol and a References derivation; neither exists. journalism's one hook writes links at save time (`enrich_connection_links`), which ADR-0045 decision 9 no longer allows on an update.

## Acceptance

- [ ] One projection holds every edge: source, target, relation, origin (`wikilink`, `reference`, `relationship entry`), the asserting entry, and the relation's topology (`tree`, `dag`, `network`, `symmetric`), declared with the relationship type.
- [ ] Operators: `links_to`, `linked_from`, `descendants_of`, `ancestors_of`, `reachable(from, relation, hops)`; for a `dag` relation, `blocked` and `ready`. Hops have a documented default and maximum, and a cycle terminates (the spike's recursive query did on both backends).
- [ ] `parentable` is a binding into this table (relation `parent`, topology `tree`); `derive_completion` is unchanged and reads it.
- [ ] Parity: backlinks, outlinks, the graph and orphans return what they return today for the `wikilink` origin; a flag or operator argument includes the other origins. Existing result shapes do not change.
- [ ] An edge to an entry the caller cannot read reads as an edge to a missing one, on every operator.
- [ ] A reference to an entry in another KB resolves across the KBs the caller can read (ADR-0045 decision 7, cross-KB paragraph).
- [ ] The three old tables stay until every reader has moved; removing them is a later item.

## Out of scope

Weighted paths and graph algorithms beyond reachability.
