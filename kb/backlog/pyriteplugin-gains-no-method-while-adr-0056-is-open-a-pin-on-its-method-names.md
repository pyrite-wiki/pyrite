---
id: pyriteplugin-gains-no-method-while-adr-0056-is-open-a-pin-on-its-method-names
title: "PyritePlugin gains no method while ADR-0056 is open: a pin on its method names"
type: backlog_item
tags:
- plugins
- contract
- testing
- protocols
importance: 5
metadata:
  milestone: 0.28
kind: chore
status: proposed
priority: high
effort: S
rank: 0
links:
- target: adr-0056
  relation: related
  kb: pyrite
---

Part of the rollout of ADR-0056 (proposed). Nothing here starts before the maintainer accepts that ADR, except where the item says so. Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.28. **Depends on:** nothing. This one does not wait for the ADR's acceptance: it holds the contract still while the ADR is decided.
- **Principles:** 8 (a rule is a test), 9 (a small supported surface).

## Problem

`PyritePlugin` (`pyrite/plugins/protocol.py:31`) has 21 methods (20 at `4c0f57c3`; `get_meta_field_defaults` arrived with #2620). ADR-0056, as rewritten on 2026-12-24, keeps 19 supported, `get_db_columns` native only, and withdraws `get_protocols`. Until that is decided, a method added to the protocol is a method that has to be sorted, documented and possibly deprecated again. Nothing fails today when one is added.

## Acceptance

- [ ] A test lists the 21 method names and fails when `PyritePlugin` has a method that is not on the list, with a message that points to ADR-0056.
- [ ] The test is in `tests/pins_surface.py` under the kind that fits (a contract test that reads the source), with the edit it allows: removing a name is allowed only with a warned release naming the removal, as ADR-0056's migration section describes (today only `get_protocols`, D13).
- [ ] `kb/maps/plugins-protocols-and-extensions.md` names the test.

## Out of scope

Removing or deprecating any method. That is the item "The extension contract is written down: the method sort, the native capability, get_protocols warned, ADR-0040 amended".
