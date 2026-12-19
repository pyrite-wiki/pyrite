---
id: protocol-tables-are-registered-and-declared-derived-temporal-is-the-first
title: Protocol tables are registered and declared derived; temporal is the first projection
type: backlog_item
tags:
- protocols
- index
- storage
- temporal
- derived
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

Part of the rollout of ADR-0056 (proposed). Nothing here starts before the maintainer accepts that ADR, except where the item says so. Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.28. **Depends on:** the slot-map item; #1487 (every table declared derived or state).
- **Principles:** 4 (derive; do not write), 5 (the index is a cache), 8.

## Problem

The index promotes a field to a column of `entry` because of its name (`pyrite/storage/index.py:775`). A column cannot hold an interval with a precision, and `find_overdue` and `get_timeline` each compare one text column (`storage/queries.py:401`, `backends/base_backend.py:1570`). "Everything that overlaps the first quarter of 2024" has no query. There is no place where a protocol's table is declared, so #1487's registry would have nothing to read for one.

## Acceptance

- [ ] One registry names each protocol's table, its projection function and its operators. Each table is declared `derived` in #1487's table registry; a table in neither fails that test.
- [ ] A projection is a pure function of one entry, its declared meta and the KB schema. A test rebuilds a fixture KB twice and compares the rows; another runs the projection with the clock and the database made unavailable.
- [ ] `temporal` projects each bound slot to a half-open interval `[start, end_excl)` with a precision (`year`, `month`, `day`, `timestamp`), an open-ended flag and a role (`span` or `due`). `2024` is `[2024-01-01, 2025-01-01)` at precision `year`; an unparseable value yields no row and one report.
- [ ] Parity: on the same KB, `find_overdue` and `get_timeline` return what they return today, computed from the table. The parity tests are named in the PR.
- [ ] Both backends pass the same tests. The projection is written under the same transaction as the entry's index row, so the change-set overlay sees it.
- [ ] A rebuild of this repository's KB is no more than 5 percent slower (the spike estimated under 0.2 percent; measure it inside `IndexManager`).
- [ ] No file is written, and no key is added to any read's file fields; a derived value is returned under the derived key (ADR-0045 decision 3).

## Out of scope

A where-clause on any surface (the next item). Removing the promoted columns.
