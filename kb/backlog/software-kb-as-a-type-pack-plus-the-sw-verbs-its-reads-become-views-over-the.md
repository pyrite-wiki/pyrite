---
id: software-kb-as-a-type-pack-plus-the-sw-verbs-its-reads-become-views-over-the
title: "software-kb as a type pack plus the sw verbs: its reads become views over the algebra"
type: backlog_item
tags:
- plugins
- software-kb
- type-pack
- extensions
importance: 5
metadata:
  milestone: 0.29
kind: refactor
status: proposed
priority: medium
effort: L
rank: 0
links:
- target: adr-0056
  relation: related
  kb: pyrite
---

> **Revised 2026-12-24** (ADR-0056 rewritten to two layers: protocols are the engine, extensions the supported escape hatch). software-kb is not required to stop implementing the data methods or to reach zero `_raw_conn`: it moves types into a pack and reads onto the algebra where that is simpler, and keeps its own tables and queries through `ctx.plugin_db` and the narrowed session where it is not (ADR-0056 section 1; how those handles are held to the caller is ADR-0060 decisions 10–14, moved there 2026-12-25). The acceptance below was rewritten to that scope.

Part of the rollout of ADR-0056 (accepted 2026-12-25, with D1–D13 and D18–D20; its D14–D17 and D21 moved to ADR-0060, proposed). Evidence was read on `dev` at `4c0f57c3`.

- **Milestone:** 0.29. **Depends on:** the type-pack proof; the context-query item; #1288 (one workflow rule for the CLI and MCP).
- **Principles:** 6, 8.

## Problem

software-kb's `plugin.py` is 3,454 lines. It defines 10 entry classes, none with a method beyond serialisation; 23 MCP tools, 15 of them reads; and 25 raw reads of core tables, the first being `SELECT * FROM entry WHERE entry_type = 'adr'` (`plugin.py:892`). Its board, backlog, epics, ADR and component lists are filters and groupings over `status`, `priority`, `kind` and `parent`. It stays in tree (ADR-0040 section 1), so it is the extension that shows what a plugin reduces to.

## Acceptance

- [ ] The ten types, their fields, slots, the two state machines and the relationship types move into a type pack where that is simpler than the code; the PR names each one that stays in code and why. The data methods may keep returning what the pack does not declare.
- [ ] Each read tool is sorted in the PR: a saved view over the algebra, or code that stays, with the reason. `sw_board`, `sw_backlog`, `sw_epics`, `sw_adrs` and `sw_components` are expected to be views.
- [ ] No read or write goes through core's database handle (`ctx.db`, `_raw_conn` on core's tables, `PyriteDB(`).
- [ ] Every remaining custom read goes through the narrowed session (`ctx.kb`, `ctx.index`) or `ctx.plugin_db`. Once the escape-hatch kit test exists (defined over the fixture extension in ADR-0056 section 1, property 2), software-kb's custom reads are added to it as cases and pass.
- [ ] The workflow verbs (`claim`, `submit`, `transition`, `review`, `log`) stay code, one implementation each for the CLI and MCP (#1288).
- [ ] `get_orient_supplement` is decided here (ADR-0056 decision D12): what is static text in the pack, what is a view, what stays computed.
- [ ] Every `sw` command and tool keeps its name and result shape; the legacy-command files under `tests/legacy_commands/` do not change.
- [ ] The PR states the line count of `plugin.py` before and after.

## Out of scope

Moving software-kb out of tree.
