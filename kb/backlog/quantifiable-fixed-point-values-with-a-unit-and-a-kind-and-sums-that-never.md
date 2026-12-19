---
id: quantifiable-fixed-point-values-with-a-unit-and-a-kind-and-sums-that-never
title: "quantifiable: fixed-point values with a unit and a kind, and sums that never cross units"
type: backlog_item
tags:
- protocols
- quantifiable
- index
- journalism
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

- **Milestone:** 0.29. **Depends on:** the protocol-table and where-clause items; ADR-0056 decisions D2 and D9.
- **Principles:** 4, 6.

## Problem

Money flow in journalism-investigation loads up to 5,000 transactions (`money_flow.py:17`), converts each amount to a float (`:231`) and adds the totals with no partition by currency (`:261-263`), although each transaction records one (`:38`). A KB with dollars and euros gets one number. No other type can ask for a total at all.

## Acceptance

- [ ] `quantifiable` projects each bound quantity to a value in integer minor units with a scale, a unit, a kind, a `summable` flag, `as_of` and an optional period. A type may bind several quantities.
- [ ] Operators: comparisons, and `sum`, `avg`, `min`, `max`, `count`, always grouped by `(unit, kind)`. A sum across units, or of a kind declared not summable, is refused with a message that says why.
- [ ] `--agg` on the CLI and `agg` on MCP and REST; the number of groups returned is bounded and a truncated answer says so.
- [ ] Sums are exact on both backends against a decimal reference in the test (the spike: exact for 100,000 rows on each).
- [ ] A value that does not parse, or has no unit, yields no row and one report.
- [ ] `investigation_money_flow` returns totals per currency, computed by the operator. Its result shape gains keys and loses none; if a total's meaning changes for a mixed-currency KB, the changelog fragment says so.

## Out of scope

Currency conversion. A rate is content somebody has to assert, not something the index derives.
