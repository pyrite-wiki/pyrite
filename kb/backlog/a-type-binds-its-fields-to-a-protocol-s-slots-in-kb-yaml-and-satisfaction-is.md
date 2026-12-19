---
id: a-type-binds-its-fields-to-a-protocol-s-slots-in-kb-yaml-and-satisfaction-is
title: A type binds its fields to a protocol's slots in kb.yaml, and satisfaction is checked through the binding
type: backlog_item
tags:
- protocols
- schema
- types
- kb-yaml
importance: 5
metadata:
  milestone: 0.28
kind: feature
status: proposed
priority: high
effort: M
rank: 0
links:
- target: adr-0056
  relation: related
  kb: pyrite
---

Part of the rollout of ADR-0056 (proposed). Nothing here starts before the maintainer accepts that ADR, except where the item says so. Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.28. **Depends on:** ADR-0056 accepted (decisions D3 and D4).
- **Principles:** 6 (types give structure; protocols give behaviour), 2 (the contract with the files is explicit).

## Problem

A protocol's field names are fixed by a mixin class (`pyrite/models/protocols.py:43-51`: `temporal` is `date`, `start_date`, `end_date`, `due_date`), and a type satisfies it only when it has every one of them under that name. A type whose date is `filed_on` cannot be `temporal`. `check_protocol_satisfaction` (`protocols.py:244`) tries inheritance first (`:291`), although ADR-0045 decision 5 makes the schema the authority. No `kb.yaml` and no preset in this repository declares `protocols:`.

## Acceptance

- [ ] `TypeSchema` reads an optional per-type `slots:` mapping, `{protocol: {slot: field-or-constant}}`, through `read_kb_yaml`. `protocols: [...]` keeps its shape.
- [ ] With no `slots:` entry, a protocol binds its default slots, which are today's field names. A test shows a KB with no `protocols:` key indexes exactly as before.
- [ ] A binding that names a field the type does not declare, or a field of an incompatible field type, is reported by `pyrite schema` and `pyrite protocol check`, naming the type, the protocol, the slot and the field.
- [ ] `pyrite protocol check` reports the schema binding first. A type satisfied only by inheriting a mixin still passes, with a warning that names the declaration to add.
- [ ] `to_agent_schema` (orient, `kb_schema`, REST schema) shows each type's bindings.
- [ ] `docs/kb-format.md` (ADR-0055) lists `slots:` as an optional key; an older reader reports it as unknown and reads the KB.
- [ ] A plugin may give the same mapping for its own types from `get_type_metadata()`; no plugin method is added.

## Out of scope

Any new table or operator. This item changes what is declared and checked, not what is indexed.
