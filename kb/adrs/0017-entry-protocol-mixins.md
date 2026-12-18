---
id: adr-0017
type: adr
title: "Entry Protocol Mixins"
adr_number: 17
status: accepted
deciders: ["markr"]
date: "2026-03-03"
tags: [architecture, protocols, type-system, mixins]
links:
  - target: "adr-0014"
    relation: "refines"
    note: "Concrete implementation of ADR-0014's abstract protocol vision"
  - target: "adr-0045"
    relation: "amended_by"
    kb: pyrite
    note: "ADR-0045 decision 5 (maintainer, 2026-10-02): where this ADR and ADR-0014 differ, ADR-0014 governs"
---

> **Amended by ADR-0045; [[adr-0014]] governs where the two differ (note
> proposed 2026-12-03).** This ADR "refines" [[adr-0014]] but contradicts it in
> two places. (1) ADR-0014 decides "structural, not nominal ... no inheritance
> or explicit declaration needed"; this ADR composes the protocols by
> inheriting dataclass mixins, and `check_protocol_satisfaction` tries that
> nominal tier first. (2) ADR-0014 makes the schema the implementation; this
> ADR puts serialisation on each mixin (`_<protocol>_to_frontmatter`). ADR-0045
> (accepted 2026-10-03) settled both: decision 5 (maintainer, 2026-10-02,
> question 1) makes satisfaction structural and checked against the schema,
> with the mixins kept as in-Python conveniences; decision 6 says no mixin's
> `_x_to_frontmatter` decides a byte of an existing file. What stands here:
> the six mixins as conveniences (`Parentable` was added after this ADR), the
> promoted indexed columns, `importance` on the base entry, and `protocols:` on
> a `kb.yaml` type.

# ADR-0017: Entry Protocol Mixins

## Context

ADR-0014 established the rationale for structural protocols in Pyrite's extension system. Six extensions independently reinvent the same field patterns: `assignee`, `status`, `priority`, `due_date`, `location`, `date`. This duplication prevents cross-type queries ("all overdue items regardless of type"), complicates DB indexing, and means user-defined types in kb.yaml cannot opt into standardized fields.

Before plugin extraction (milestone 0.17+), we need concrete protocol definitions that extensions compose rather than duplicate.

## Decision

Implement 5 protocol mixins as Python dataclass mixins in `pyrite/models/protocols.py`:

| Protocol | Fields | Purpose |
|----------|--------|---------|
| **Assignable** | `assignee`, `assigned_at` | Entries assigned to people/agents |
| **Temporal** | `date`, `start_date`, `end_date`, `due_date` | Entries with time dimensions |
| **Locatable** | `location`, `coordinates` | Entries with geographic context |
| **Statusable** | `status` | Entries with workflow state |
| **Prioritizable** | `priority` | Entries with priority ranking |

### Not a protocol: Categorizable

Classification vocabulary (capture lanes, review statuses, backlog kinds) is always domain-specific. These stay as FieldSchema `select`/`multi-select` fields defined per-extension or per-kb.yaml.

### Mixin design

Each protocol is a `@dataclass` with:
- Fields with sensible defaults (empty string, 0)
- `_<protocol>_to_frontmatter()` — returns dict of non-default fields
- `_<protocol>_from_frontmatter(meta)` — extracts fields from frontmatter dict

Naming uses underscore-prefixed instance methods to avoid collisions between protocols and with Entry's own `to_frontmatter()`/`from_frontmatter()`.

### Importance promotion

`importance: int = 5` is promoted from 5 independent core types to the base `Entry` class, with `_base_frontmatter()` handling serialization.

### DB column promotion

Protocol fields get dedicated indexed columns in the entry table:
- `assignee TEXT`, `assigned_at TEXT` (new)
- `priority INTEGER` (new)
- `due_date TEXT`, `start_date TEXT`, `end_date TEXT` (new)
- `coordinates TEXT` (new)
- Existing: `date`, `status`, `location`, `importance`

### User-defined type integration

`TypeSchema` gains a `protocols: list[str]` field. When a user-defined type in kb.yaml declares protocols, GenericEntry gains those fields automatically:

```yaml
types:
  meeting:
    protocols: [temporal, locatable, assignable]
    fields:
      agenda: { type: text }
```

### Plugin protocol extension

`PyritePlugin` gains `get_protocols() -> dict[str, type]`. Plugins can define additional protocols beyond the core 5. The registry aggregates them.

## Consequences

- Cross-type queries become possible: "find all overdue assignable entries"
- Extensions compose protocols instead of reinventing fields
- User-defined types can opt into standardized behavior
- DB indexing is consistent across all types using a protocol
- Migration path: extensions gradually adopt mixins, old frontmatter still loads via backward-compatible parsing
