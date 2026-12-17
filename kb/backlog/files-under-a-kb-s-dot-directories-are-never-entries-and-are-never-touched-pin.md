---
id: files-under-a-kb-s-dot-directories-are-never-entries-and-are-never-touched-pin
title: "Files under a KB's dot-directories are never entries and are never touched: pin it, and say it in the docs"
type: backlog_item
tags:
- testing
- format
- docs
- good-first-issue
importance: 5
metadata:
  milestone: 0.27.2
kind: improvement
status: proposed
priority: medium
effort: S
rank: 0
links:
- target: adr-0055
  relation: related
  kb: pyrite
---

- **Milestone:** 0.27.2. Good first issue.
- **Depends on:** nothing. Feeds the `sidecar` conformance fixture (ADR-0055 decision 8.1).

## Problem

Other tools keep their own files inside a KB's folder: an editor's `.obsidian/`, a tool's `.kb/` of JSON Lines records. Pyrite's entry scan skips any path with a dot-prefixed part (`pyrite/storage/entry_paths.py:10-20`, code at 250-271), which is right. But:

- nothing in `docs/` tells a tool author that a dot-directory is the safe place for their files;
- no test asserts that those files survive what Pyrite does around them: `index build`, an update, `rename`, `delete`, `kb schema add-type`, `qa fix`.

**Principle 2** and the standard `pyrite-is-a-guest-in-state-it-does-not-own`.

## Acceptance

- [ ] One test builds a KB with `.kb/meta/some-entry.jsonl`, `.kb/notes.txt` and `.obsidian/app.json`, then runs index build and sync, an update, a rename and a delete of `some-entry`, and a schema edit. It asserts each dot-file is byte-identical, none is indexed, and `index health` reports none of them as stray or unreadable.
- [ ] The test goes through the CLI (medium size, real wiring).
- [ ] `docs/kb-format.md` (or, until it exists, `docs/how-pyrite-edits-your-files.md`) gains a short section: what Pyrite skips (dot-prefixed parts, `_templates/`, `README.md`, non-`.md` files), and that `.kb/` is the conventional home for another tool's records.
- [ ] If any step does touch a dot-file, the PR stops at the failing test and files the bug; it does not fix it in the same PR.

## Non-goals

Reading or displaying anything under `.kb/`. Moving or deleting a tool's record when its entry is renamed or deleted: Pyrite does not know the tool's naming rule and leaves the file where it is.
