---
id: the-kb-file-format-is-specified-on-one-page-and-versioned-adr-0055
title: The KB file format is specified on one page and versioned (ADR-0055)
type: backlog_item
tags:
- docs
- format
- architecture
importance: 5
metadata:
  milestone: 0.27.2
kind: documentation
status: proposed
priority: high
effort: M
rank: 0
links:
- target: adr-0055
  relation: related
  kb: pyrite
---

- **Milestone:** ADR-0055 proposed in the 0.27.2 window; `docs/kb-format.md` in 0.28.
- **Depends on:** nothing to propose. The spec page depends on the conformance suite (its examples are fixtures).
- **Folds in:** #1485 (a `kb.yaml` reference page). Keep #1485 open as the `kb.yaml` half of this page and link it here; do not write two pages. An outside draft for #1485 is open (#2190); its content should feed the `kb.yaml` half rather than become a second page.

## Problem

Nothing says what a tool other than Pyrite may rely on in a KB's files. The format is "what Pyrite's code accepts". Checked on `dev`, 2026-12-17:

- no page specifies an entry file or `kb.yaml` (#1485);
- a top-level `version:` in `kb.yaml` is ignored silently (`pyrite/schema/kb_schema.py:193` reads only `schema_version`, and only displays it);
- an entry with no `id:` is identified by its path in ADR-0042 decision 5 and by its title slug in `read_entry_id` (`pyrite/models/core_types.py:596`).

A reader who publishes a KB with a static site generator, or writes a script against it, has no statement of which keys will still be in the file after Pyrite, or a later Pyrite, has touched it.

**Principles:** 1 (the files are the KB), 2 (the contract with your files is explicit), 9 (what is supported is listed).

## Acceptance

- [ ] ADR-0055 is in `kb/adrs/` as `proposed`, created with `pyrite sw new-adr`, then accepted or amended by the maintainer. The decisions recorded on 2026-12-17 are written into it.
- [ ] `docs/kb-format.md` states, for format 1: the design rule (content in the entry file; metadata about it under `.kb/`; a file under `.kb/` is never the only copy of content), the entry file (frontmatter split, contract keys, links, sources), id and type rules, `kb.yaml` keys and the version rule, how metadata fields are declared (core defaults plus `kb.yaml`), the `.kb/` layout and that committing or ignoring it is the owner's git choice, and what a conforming tool must not do.
- [ ] The page follows ADR-0055's recorded decisions 8 to 15 (2026-12-17): review records, task bookkeeping, lease bookkeeping, claim-check records and QA assessments are metadata under `.kb/`; `status` and `assignee` stay in the file; timestamps stay where present; `.kb/` has its own layout version; the declaration key is `metadata_fields`. The rollout is #2569, #2570 and #2571.
- [ ] Every example on the page is a file in a conformance fixture, and a test fails when the page and the fixture differ (the pattern of `tests/test_doc_write_as_patch.py`).
- [ ] `kb/design.md` "Where to read next" and `docs/README.md` link the page; `kb/maps/types-and-schema.md` and `kb/maps/links-blocks-collections-and-formats.md` cite the ADR.
- [ ] A changelog fragment: "ADR-0055 (proposed): the KB file format as a versioned contract any tool can read and write; content lives in the entry file and metadata about it beside it, under `.kb/`. No existing KB changes."

## Non-goals

No behaviour change. No metadata reader, writer or conversion (ADR-0055 decision 3a, phases 1 to 3, each its own ticket). No change to any existing KB.
