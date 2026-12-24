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
status: superseded
priority: medium
effort: S
rank: 0
links:
- target: adr-0055
  relation: related
  kb: pyrite
github_issue: 2594
---

- **Milestone:** 0.27.2. Good first issue.
- **Depends on:** nothing. Feeds the `meta` conformance fixture (ADR-0055 decision 8.1).

## Problem

Other tools keep their own files inside a KB's folder: an editor's `.obsidian/`, for example. Under ADR-0055, `.kb/meta/` is where meta records about entries live (work logs, check and review records), Pyrite's and any conforming tool's, and a KB owner may commit it or list it in `.gitignore`; the rest of `.kb/` is reserved and preserved. Pyrite's entry scan skips any path with a dot-prefixed part (`pyrite/storage/entry_paths.py:10-20`, code at 250-271), which is right. But:

- nothing in `docs/` tells a tool author that a dot-directory is the safe place for their files;
- no test asserts that those files survive what Pyrite does around them: `index build`, an update, `rename`, `delete`, `kb schema add-type`, `qa fix`.

**Principle 2** and the standard `pyrite-is-a-guest-in-state-it-does-not-own`.

## Acceptance

- [ ] One test builds a KB with `.kb/meta/some-entry.jsonl`, `.kb/notes.txt` and `.obsidian/app.json`, then runs index build and sync, an update, a rename and a delete of `some-entry`, and a schema edit. It asserts each dot-file is byte-identical, none is indexed, and `index health` reports none of them as stray or unreadable.
- [ ] A second run of the same steps on the same KB with `.kb/` deleted (as after a fresh clone of a KB that ignores it) succeeds, reports no error, warning or lost content for the missing directory, and indexes the same entries.
- [ ] The tests go through the CLI (medium size, real wiring).
- [ ] `docs/kb-format.md` (or, until it exists, `docs/how-pyrite-edits-your-files.md`) gains a short section: what Pyrite skips (dot-prefixed parts, `_templates/`, `README.md`, non-`.md` files), that `.kb/meta/` is the home for meta records about entries (content stays in the entry file; a meta record is never the only copy of content), and that committing `.kb/meta/` or ignoring it is the owner's one-line choice, which Pyrite works with either way.
- [ ] If any step does touch a dot-file, the PR stops at the failing test and files the bug; it does not fix it in the same PR.

## Non-goals

Reading or displaying anything under `.kb/`. Moving or deleting a tool's record when its entry is renamed or deleted: Pyrite does not know the tool's naming rule and leaves the file where it is. Pyrite's own meta records under `.kb/meta/` (ADR-0055 decision 3a, phase 2, #2570) do not exist yet. When they do, a rename carries `some-entry`'s ledger and a delete appends a deletion record to it (ADR-0055 decision 4.3), so #2570 changes this test's expectation for `.kb/meta/some-entry.jsonl` only; every other file under `.kb/` stays pinned byte-identical.

Tracked as #2594 on GitHub (2026-12-18).
