---
id: locatable-as-a-table-with-a-spatial-index-and-identifiable-for-aliases-and
title: locatable as a table with a spatial index, and identifiable for aliases and identifiers
type: backlog_item
tags:
- protocols
- locatable
- identifiable
- index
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

Part of the rollout of ADR-0056 (proposed). Nothing here starts before the maintainer accepts that ADR, except where the item says so. Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.29. **Depends on:** the protocol-table and where-clause items; ADR-0056 decisions D2 and D10.
- **Principles:** 4, 6.

## Problem

`find_by_location` is a `LIKE` on a text column (`pyrite/storage/queries.py:488`); `coordinates` is stored as a `"lat,lon"` string and nothing queries it. `fips` and `state` are two more promoted columns (ADR-0026). `aliases` is a JSON list in one column (`storage/models.py:86`), so "which entry is this name" is a scan, and journalism's duplicate finder rebuilds it per type.

## Acceptance

- [ ] `locatable` projects each bound slot to a row with a kind (`point`, `address`, `area`, `jurisdiction`), a label, lat and lon, a bounding box and a code. Operators: `within(box)`, `near(point, km)`, `in(jurisdiction)`.
- [ ] SQLite uses an R-tree where the build has one and falls back to a scan where it does not; a test runs both paths and compares the rows. Postgres uses built-in `point` and `box` with GiST and needs no extension.
- [ ] The two backends return the same rows for the same boxes, including points on the boundary and a box across the 180th meridian (state the rule, then pin it).
- [ ] `find_by_location` and the `fips` and `state` filters return what they return today.
- [ ] `identifiable` projects aliases and identifiers to rows with a normalised form, a kind and a scheme. Operators: `resolves(text)` and `shares_identifier_with`.
- [ ] `investigation_find_duplicates` is rebuilt on `identifiable` and names no entry type.

## Out of scope

Polygon containment and geocoding.
