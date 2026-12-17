---
id: adr-0047-is-amended-claim-check-keys-may-be-split-out-as-meta-adr-0055
title: "ADR-0047 is amended: claim-check keys may be split out as meta (ADR-0055)"
type: backlog_item
tags:
- architecture
- format
- meta
importance: 5
kind: documentation
status: proposed
priority: high
effort: S
rank: 0
links:
- target: adr-0055
  relation: related
  kb: pyrite
- target: adr-0047
  relation: related
  kb: pyrite
---

- **Milestone:** before ADR-0047 is accepted; with ADR-0055's acceptance PR at the latest.
- **Depends on:** ADR-0055 (proposed, #2565), recorded decisions 12 and 17, and decision 3a.3 to 3a.4 (splitting a field by sub-key; the record key).
- **Whose merge:** maintainer (an amendment to a proposed ADR).

## Problem

ADR-0047 (proposed) puts each claim's `outcome`, `checked` and `read`, and each correction's `found_by` and `verified_by`, in frontmatter (`kb/adrs/0047-claims-are-content-pyrite-checks-them-deterministically-verifiers-are-callers.md:57-73`). ADR-0055 makes the assertion content that always stays in the file, and lets the KB author split those check keys out as meta records under `.kb/meta/`, keyed by the claim's or correction's `id:`. ADR-0047 has no open tracking issue (its design landed in #794), so the amendment needs this item to have a home.

## Acceptance

- [ ] ADR-0047 gets a dated amendment, through `pyrite update --body-file`, saying:
  - a claim's `id`, `type`, `value`, `qualifier`, `span` and `url`, and a correction's `date`, `was`, `now` and `why`, are content and never leave the file;
  - `outcome`, `checked`, `read`, `found_by` and `verified_by` may be declared meta by sub-key (`claims[].outcome`), and are then read from `.kb/meta/` records keyed by the item's `id:`; a claim or correction with no `id:` cannot have them split;
  - **absent meta is unknown, not false:** the derived verification level reads as unknown, not `reported`, when outcomes are unknown; `status_exceeds_claims` does not fire and `qa fix` does not lower `status` on unknown outcomes; rule 5(a) refuses a verdict when the finding's `found_by` is unknown.
- [ ] KBs that carry the keys in frontmatter keep them there until the owner converts (#2571); nothing in ADR-0047's checks changes for them.
- [ ] The amendment cites ADR-0055 and links it.

## Non-goals

A writer for claim-check records (its own ticket when one exists). Any change to the claim or correction vocabulary.
