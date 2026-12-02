---
id: a-cross-kb-task-dependency-resolves-only-through-the-caller-s-read
title: A cross-KB task dependency resolves only through the caller's read
type: backlog_item
tags:
- tasks
- security
- access-control
importance: 5
kind: bug
status: done
priority: high
effort: S
rank: 0
---

Dispatchability, its reason, counts, order and due_rechecks depend on another KB only through a read the caller may make. Without that read, every answer equals the answer for an unregistered KB. A KB name in a dependency resolves once, through the one resolver (kb_resolver.resolve_kb, ADR-0049), with the caller's readable set; a shortname prefix resolves as a link prefix does, and a full name wins over another KB's shortname. task_listing takes readable_kbs as a required keyword; the local CLI passes UNSCOPED, MCP and REST pass the caller's set. With this, task list --dispatchable resolves a kb:id dependency in the KB it names (#1739).
