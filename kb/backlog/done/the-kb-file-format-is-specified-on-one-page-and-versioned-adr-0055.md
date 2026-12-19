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
status: superseded
priority: high
effort: M
rank: 0
links:
- target: adr-0055
  relation: related
  kb: pyrite
github_issue: 2592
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
- [ ] `docs/kb-format.md` states, for format 1: the design rule (content in the entry file; meta about it under `.kb/meta/`; a meta record is never the only copy of content), the never-meta keys, the entry file (which `.md` files are entries, frontmatter split, the YAML reading, contract keys, links, sources), id and type rules, `kb.yaml` keys and the version rule, how meta fields and sub-keys are declared (`meta_fields`: the opt-in, decision 3a.1; a KB that declares no `meta_fields` behaves exactly as today; top-level `meta_fields: defaults` takes the core and plugin defaults for every type; a type's own list replaces them and restates the ones it keeps, and `[]` takes a type back out; the writer names `checkpoints`, `reviews` and `qa_assessments`; the closed split lists of never-meta fields; declarations judged on their canonical key), including the `meta_fields` key as #2568 defines it in 0.27.2 (that line moved here from #2568, which ships before this page), that committing or ignoring `.kb/meta/` is the owner's one-line git choice, and what a conforming tool must not do.
- [ ] **One owner per section.** The `.kb/meta/` section (ledger naming and the case-only rule, record envelope, `value_hash`, record key, rebuild rules with stale and orphaned records and the deletion boundary) is written by #2569, before any code reads a ledger; this item writes the rest of the page and links that section. Neither writes the other's half.
- [ ] The page follows ADR-0055's recorded decisions 8 to 33 (2026-12-17): every meta behaviour is opt-in, and opting in is the consent, so the page is also the opt-in docs that say, for an opted-in KB, where a task's bookkeeping, QA assessments and reviews are read (decisions 29, 30 and 33); on an opted-in type, review records, task bookkeeping and QA assessments are meta records under `.kb/meta/`; claim-check and source-check keys may be split out by the author; `status`, `assignee` and `assigned_at` stay in the file; lease state stays in the database; timestamps stay where present; the meta layout has its own version, `meta_format_version`; the declaration key is `meta_fields`; only a closed list of check sub-keys of a never-meta field may be split (decision 20); writing back a bounded read never drops them (decision 21); a record about a value that changed is stale (decision 22); `value_hash` is SHA-256 over RFC 8785 (JCS) canonical JSON under a stated YAML 1.2 mapping, leaving out the closed split-list keys (decision 23); a split sub-key with no value reads as unknown, never false (decision 26); the deletion boundary is ordered by ledger line, and the hash decides what is current after a merge or a hand delete (decision 28); the page recommends `.kb/meta/*.jsonl merge=union` in `.gitattributes`. The rollout is #2568 (0.27.2), then #2591, #2569, #2570 and #2571 (0.28), and #2587; each changes nothing for a KB that has not opted in. The `version:` refusal is one change in 0.28 (#2573). The page states the id-less path rule and points to `docs/pinning-entry-ids.md` for 0.27.2's notice and `pyrite ids pin` (decision 31).
- [ ] Every example on the page is a file in a conformance fixture, and a test fails when the page and the fixture differ (the pattern of `tests/test_doc_write_as_patch.py`).
- [ ] `kb/design.md` "Where to read next" and `docs/README.md` link the page; `kb/maps/types-and-schema.md` and `kb/maps/links-blocks-collections-and-formats.md` cite the ADR.
- [ ] A changelog fragment: "ADR-0055 (proposed): the KB file format as a versioned contract any tool can read and write; content lives in the entry file and meta about it beside it, under `.kb/meta/`. No existing KB changes."

## Non-goals

No behaviour change in this item: each behaviour change ADR-0055 names has its own ticket (#2573 to #2579, and #2591). No meta reader, writer or conversion (ADR-0055 decision 3a, phases 1 to 3: #2569, #2570, #2571). No change to any existing KB.

Tracked as #2592 on GitHub (2026-12-18).
