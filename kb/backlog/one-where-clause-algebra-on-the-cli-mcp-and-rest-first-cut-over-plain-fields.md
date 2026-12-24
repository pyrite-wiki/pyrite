---
id: one-where-clause-algebra-on-the-cli-mcp-and-rest-first-cut-over-plain-fields
title: "One where-clause algebra on the CLI, MCP and REST: first cut over plain fields and temporal"
type: backlog_item
tags:
- search
- protocols
- cli
- mcp
- rest
- query
importance: 5
metadata:
  milestone: 0.28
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

> **Revised 2026-12-24** (ADR-0056 rewritten to two layers: protocols are the engine, extensions the supported escape hatch). 0.28 is the CLI only, experimental. MCP and REST move to 0.29 with their encoding decided there (string or structured clauses, one clause tree, one error). `or` and `not` are reserved keywords, refused until added.

Part of the rollout of ADR-0056 (proposed). Nothing here starts before the maintainer accepts that ADR, except where the item says so. Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.28, marked experimental. **Depends on:** the protocol-table item; ADR-0056 decision D5.
- **Principles:** 10 (one primary user per surface), 9, 8.

## Problem

Search takes a fixed list of filters (`pyrite/storage/queries.py:24-42`), each protocol query has its own tool (`server/tool_schemas.py:503-586`), and anything else is rebuilt by an extension in Python or raw SQL: the journalism timeline loads up to 5,000 rows per type and filters in a loop (`pyrite_journalism_investigation/queries.py:38-58`). ADR-0028's in-query filters were deferred and never built.

## Acceptance

- [ ] One parser for the grammar in ADR-0056 decision 4, and one compiler per backend. Clauses in this cut: comparisons on a plain field and on `metadata.<k>` (ADR-0051), `statusable`, `assignable`, `prioritizable`, and `temporal.overlaps`, `before`, `after`, `during`.
- [ ] `pyrite search` and `pyrite list` take `--where` (repeatable); `kb_search` and `kb_list` take `where`; the REST search and list routes take `where`. The same clause gives the same rows on all three, shown by one table-driven test.
- [ ] Full text and a where-clause run as one statement.
- [ ] A bad clause is refused with one new error code and the position of the fault, listed in `docs/json-contracts.md`. A clause naming a protocol that no type in the KB satisfies returns no rows and says so.
- [ ] The compiler applies the caller's read scope and the change-set overlay at one point; the scoping gates (`test_mcp_read_scoping.py` and its siblings) cover `where`.
- [ ] Existing options (`--type`, `--tag`, `--status`, the date range) and the `kb_find_*` tools keep their shapes and compile to the algebra. None is removed or deprecated here.
- [ ] The surface is listed experimental (`tests/experimental_surface.py`), with the security tests kept out of that list.

## Out of scope

Aggregates (`--agg`) and graph operators; they arrive with `quantifiable` and the edge table.
