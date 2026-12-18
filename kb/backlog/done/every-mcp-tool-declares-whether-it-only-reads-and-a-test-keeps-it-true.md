---
id: every-mcp-tool-declares-whether-it-only-reads-and-a-test-keeps-it-true
title: Every MCP tool declares whether it only reads, and a test keeps it true
type: backlog_item
tags:
- mcp
- enhancement
- help-wanted
importance: 5
metadata:
  milestone: 0.27.2
kind: enhancement
status: superseded
priority: medium
effort: M
rank: 0
links: []
github_issue: 2596
---

- **Milestone:** 0.27.2. Help wanted.
- **Depends on:** nothing. Related: #788 (misclassified `READ_ONLY` commands), #1515 (about 100 tools listed), #2119 (a shared read-only MCP server for tests), #2330.
- **Review:** the maintainer's (it changes every tool's listed definition, so the MCP principal goldens regenerate; `tests/pins_surface.py` kind `goldens`).

## Problem

Checked by grep on `dev`, 2026-12-17: tools are built as `Tool(name=..., description=..., inputSchema=...)` (`pyrite/server/mcp_server.py:4181-4185`). `readOnlyHint`, `destructiveHint`, `idempotentHint` and `ToolAnnotations` appear nowhere in `pyrite/`, `extensions/` or `tests/`.

An MCP client uses these hints to decide which calls need a person's approval. With none declared, a client must treat `kb_search` and `kb_delete` alike: either it prompts for every read, or the operator allows everything. Pyrite already knows the answer for each tool, because the tier (read, write, admin) decides who may call it.

**Principle 10** (MCP is for agents: lean schemas, predictable behaviour) and **8** (the tier and the hint must be one fact, not two lists).

## Acceptance

- [ ] Every core tool and every plugin tool lists `annotations` with `readOnlyHint`. Write tools also carry `destructiveHint` (true for delete, overwrite and bulk replace; false for additive writes) and `idempotentHint` where it holds.
- [ ] `readOnlyHint` is **derived from the tier** at the one place tools are listed, not typed per tool. A read-tier tool is read-only; a write- or admin-tier tool is not. Where a tool's tier and its real effect disagree (#788's cases), the PR lists each one and files or links the issue rather than papering over it with a hint.
- [ ] A plugin tool with no declared tier is listed as not read-only (the safe default), and the contract doc for plugin tools says how to declare it.
- [ ] A test walks the real server's tool list (`tests/_surface_inventory.py`) and fails when a tool has no annotations, or when a tool marked read-only can reach a write: it calls every read-only tool against a KB registered `read_only: true` and asserts none is refused with `READ_ONLY`.
- [ ] `docs/json-contracts.md` (MCP section) and `docs/mcp.md` (or the page that lists tools) describe the hints. A changelog fragment.

## Non-goals

Removing, renaming or merging tools. A smaller tool set is a separate question (#1515) and a public-surface decision.

Tracked as #2596 on GitHub (2026-12-18).
