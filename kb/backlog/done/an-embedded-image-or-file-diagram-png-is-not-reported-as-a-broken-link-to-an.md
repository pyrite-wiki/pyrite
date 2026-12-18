---
id: an-embedded-image-or-file-diagram-png-is-not-reported-as-a-broken-link-to-an
title: An embedded image or file (![[diagram.png]]) is not reported as a broken link to an entry
type: backlog_item
tags:
- bug
- links
- qa
- good-first-issue
importance: 5
metadata:
  milestone: 0.27.2
kind: bug
status: superseded
priority: medium
effort: S
rank: 0
links:
- target: adr-0055
  relation: related
  kb: pyrite
github_issue: 2595
---

- **Milestone:** 0.27.2. Good first issue / help wanted.
- **Depends on:** nothing. Related: #936 (one mapping from wikilink text to `(kb, id)`), #2511, `docs/links.md`.
- It changes which links are indexed, so the PR runs the pins and regenerates any golden that lists links.

## Problem, to be reproduced first

A KB kept in an Obsidian-style editor embeds images and PDFs with `![[name.ext]]`. By reading the code (not run):

- `_TRANSCLUSION_RE` (`pyrite/storage/index.py:117-121`) matches every `![[...]]` and indexes it as a link with relation `transclusion` (`index.py:934-960`).
- `_is_valid_link_target` (`index.py:346-355`) drops a target containing `/`, `\`, a backtick or whitespace. So `![[assets/diagram.png]]` produces no link, and `![[diagram.png]]` produces a link to an entry called `diagram.png`.
- `_check_broken_links` (`pyrite/services/qa_service.py:1257`) reports every link whose target is not an entry, so the second form is a `broken_link` warning, and `index health` counts it.

So the false positive is expected for a **slash-less** embed of a file, and the path form is dropped silently (neither checked nor reported). The first step is to confirm both with a command and its output.

**Principles 1 and 2:** a file another tool wrote is first-class; Pyrite does not require it to be spelled its way.

## Acceptance

- [ ] The reproduction on the PR: a KB with `assets/diagram.png`, entries embedding `![[diagram.png]]`, `![[assets/diagram.png]]`, `![[missing.png]]` and `![[some-entry]]`; the output of `pyrite qa validate --format json` and `pyrite index health` before the change.
- [ ] An embed whose target has a file extension other than `.md` is an **asset embed**: it is not indexed as an entry link and never yields `broken_link`.
- [ ] An asset embed whose file does not exist inside the KB yields a distinct warning, `missing_asset`, naming the path searched. Resolution: relative to the entry's folder, then the KB root; the PR states the rule and `docs/links.md` carries it.
- [ ] The path check never leaves the KB: a target with `..`, an absolute path, or a symlink that resolves outside the KB root is reported as `asset_outside_kb` and its existence is not tested. One test per case. (No file outside a KB is read, and no answer depends on one: principle 7.)
- [ ] `![[some-entry]]` and `![[some-entry#heading]]` behave exactly as before; `[[missing-entry]]` is still `broken_link`.
- [ ] The rule is added to the QA rule list wherever rules are enumerated (a QA rule table if one has landed, else `qa_service.py` beside `broken_link`), with severity `warning`.

## Non-goals

Rendering or serving assets. Upload routes. Changing wikilink resolution (#936).

Tracked as #2595 on GitHub (2026-12-18).
