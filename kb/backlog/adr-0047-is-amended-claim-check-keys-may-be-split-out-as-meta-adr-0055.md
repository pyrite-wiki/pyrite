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
- **Depends on:** ADR-0055 (proposed, #2565), recorded decisions 12, 17, 20 and 22, and decisions 3a.3 to 3a.4 (the closed split lists; the record key and `value_hash`).
- **Whose merge:** maintainer (an amendment to a proposed ADR).

## Problem

ADR-0047 (proposed) puts each claim's `outcome`, `checked` and `read`, and each correction's `found_by` and `verified_by`, in frontmatter (`kb/adrs/0047-claims-are-content-pyrite-checks-them-deterministically-verifiers-are-callers.md:57-73`). ADR-0055 makes the assertion content that always stays in the file, and lets the KB author split a claim's check keys out as meta records under `.kb/meta/`, keyed by the claim's `id:` and the hash of the claim they checked. A correction is never split: its split list is empty, so it keeps every key in the file and needs no `id:`. ADR-0047 has no open tracking issue (its design landed in #794), so the amendment needs this item to have a home.

## Acceptance

- [ ] ADR-0047 gets a dated amendment, through `pyrite update --body-file`, saying:
  - a claim's `id`, `type`, `value`, `qualifier`, `span` and `url`, and a correction's `date`, `was`, `now` and `why`, are content and never leave the file;
  - a claim's split list is closed: `outcome`, `checked`, `read`, `found_by` and `verified_by` may be declared meta by sub-key (`claims[].outcome`), nothing else; they are then read from `.kb/meta/` records keyed by the claim's `id:`; a claim with no `id:` cannot have them split;
  - the claim's shape gains `found_by` and `verified_by` as optional check keys (today ADR-0047 names them only on a correction), so the split list names keys the claim shape has;
  - a correction's split list is empty: `date`, `was`, `now`, `why`, `found_by`, `verified_by`, `claim` and `finding` all stay in the file, and a correction needs no `id:`;
  - a record about a claim carries `value_hash`, the hash of the claim it checked (ADR-0055 3.2); a record whose hash no longer matches (the claim's `value` was edited under the same `id:`, or the id was reused) is stale, reads as unknown, and is reported, never presented as the claim's current outcome;
  - **absent meta is unknown, not false:** ADR-0047's verification vocabulary (`disputed`, `confirmed`, `reported`) gains `unknown`, and the derived level reads `unknown`, not `reported`, when outcomes are unknown or stale; `status_exceeds_claims` does not fire and `qa fix` does not lower `status` on unknown outcomes; rule 5(a) refuses a verdict when the finding's `found_by` is unknown.
- [ ] KBs that carry the keys in frontmatter keep them there until the owner converts (#2571); nothing in ADR-0047's checks changes for them.
- [ ] The amendment cites ADR-0055 and links it.

## Non-goals

A writer for claim-check records (its own ticket when one exists). Any change to the claim or correction vocabulary.
