---
id: apply-adr-0056-s-accepted-amendments-to-adr-0014-adr-0017-adr-0045-adr-0040-and
title: Apply ADR-0056's accepted amendments to ADR-0014, ADR-0017, ADR-0045, ADR-0040 and kb/design.md
type: backlog_item
tags:
- docs
- protocols
- adr
importance: 5
metadata:
  milestone: 0.28
kind: docs
status: accepted
priority: medium
effort: S
rank: 0
links:
- target: adr-0056
  relation: related
  kb: pyrite
---

ADR-0056 was accepted on 2026-12-25. Its section "Amendments to accepted ADRs" was accepted with it. This item applies that text to the ADRs and the design page it amends, as dated amendment notes in each. It changes no code.

Amendment 2 to ADR-0040 (the "Context" row) is applied only as far as ADR-0056 owns it: `index` gains `query` and `types_satisfying`. What becomes of the unscoped handles is ADR-0060's (its decisions 11 and 12 and question 6), still proposed, and is not applied here.

## Acceptance

- [ ] **ADR-0014** gains a dated amendment carrying ADR-0056's five points: "Platform-backed behavior" (a derived table and a typed operator); "Structural, not nominal" (the schema binds each required slot); the "Primitive protocols" table read as tables and operators; Phase 1 withdrawn (`pyrite protocol list` stays and gains `show`); Phase 2 (`provides` is the slot maps, `requires` an attribute beside `capabilities`).
- [ ] **ADR-0017** gains a dated amendment: the mixins become extension machinery; promoted columns are one layout of a one-row protocol; "Plugin protocol extension" (`get_protocols`) withdrawn.
- [ ] **ADR-0045** gains a dated amendment carrying ADR-0056's five points: the model's parts 1 and 2; decision 4 reworded; decision 5 "through the slot map"; the 2026-10-03 dependency and evidence protocols as bindings; "What must be learned first" question 1 answered in part.
- [ ] **ADR-0040** gains a dated amendment carrying ADR-0056's points 1 and 3 to 10 (the method sort, the Models and Schema rows, sections 3 Types, Storage and Plugin to plugin, section 6 checks, section 8 template, the 2026-11-17 `type_map:` note), and point 2 limited to `query` and `types_satisfying`, with a pointer to ADR-0060 for the rest.
- [ ] **kb/design.md** principle 6: the two middle sentences replaced as ADR-0056 words them; title, first and last sentences kept. The open tension about extension `state` tables points to ADR-0060.
- [ ] Each amended ADR's status stays as it is; each amendment links back to ADR-0056.
- [ ] `pyrite index sync` and `pyrite index health` pass.
