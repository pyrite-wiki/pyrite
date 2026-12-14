---
id: event-driven-cloud-review-of-outside-prs-with-a-public-review-md-one-week
title: Event-driven cloud review of outside PRs, with a public REVIEW.md (one-week experiment)
type: backlog_item
tags:
- process
- review
- contributors
importance: 5
kind: process
status: proposed
priority: high
effort: M
rank: 0
---

## The problem

Outside contributors are the engine of the contributor-growth experiment, and its key metric is the time from a new head to its first review. The review loop that serves that metric today is a 15-minute local poll from one Mac, and the poll itself depends on that one machine. On 2026-12-12 to 12-14, four local review ticks stalled for hours with nothing posted, because the Mac slept and its connection to GitHub kept resetting. Six outside PRs went more than a day without a review. Reviewers also apply Pyrite's review rules from a long private brief that contributors never see, so findings a contributor could have caught before pushing come back as fix rounds.

## What we'd borrow (Anthropic's PR tooling, read 2026-12-14)

- **Event-triggered cloud tasks.** Cloud scheduled tasks can fire on GitHub events (a PR opened, a new push). (code.claude.com/docs/en/routines.md)
- **`REVIEW.md`.** The file that `/code-review`, ultrareview and managed Code Review all read for a project's review rules. (code-review.md, code-review-local.md)
- **A verify stage.** Find, then verify, then rank, then post. Ultrareview and managed review reproduce a finding before it is posted. (ultrareview.md, code-review.md)
- **Approvals in observe mode** (later, not in this experiment). A path-based policy says whose approval a PR needs. Team/Enterprise only; never `claude: approves` for outside PRs, since the PR text can steer it. (approvals.md, approvals-policy.md)

What does not fit: the managed PR Steward skips forks (most of our contributors), and the managed review and Approvals need a Team or Enterprise plan.

## Proposal: a one-week experiment

1. **`REVIEW.md` at the repo root.** Pyrite's review rules in public form, from the conductor brief and CONTRIBUTING:
   - the claim before a PR;
   - run no PR code; never set guard overrides;
   - which surfaces make a PR the maintainer's merge (storage, server, schema, auth, public interface, more than 10 files);
   - deprecations need a warning release (CONTRIBUTING, "Removing or renaming a public option");
   - a changelog fragment;
   - protected tests (`tests/pins_surface.py`) are never weakened;
   - one recommendation line at the end.

   Contributors can run `/code-review` locally with the same rules before they push. CONTRIBUTING gets one line pointing at it.
2. **An event-triggered cloud review.** A cloud scheduled task fires on `pull_request` opened, synchronize and ready_for_review for outside authors. It runs one review per head: read the diff and the issue's groom, apply `REVIEW.md`, verify each blocking finding before posting (re-read the code at the head and check the claim against CI), then post one COMMENT review with one recommendation line. Opus for PRs that touch the maintainer's-merge surfaces, Sonnet otherwise. It runs alongside the current loop; the loop stops reviewing heads the task has already reviewed.
3. **Measure for one week:**
   - median time from a new head to its first review;
   - heads left without a review for more than 4 hours;
   - blocking findings later withdrawn (a verify-stage miss);
   - fix rounds per outside PR;
   - cost per review.

   Compare with the week of 2026-12-07.

## Acceptance
- `REVIEW.md` is merged, and CONTRIBUTING points at it.
- The cloud task is configured, and its prompt is in the repo or the conductor state.
- After a week, a short report with the five numbers above and a recommendation: keep, change, or drop. If kept, retire the local review step from the conductor tick.

## Later, if this works
- Approvals in observe mode, encoding the maintainer's-merge paths as a check (needs the plan check).
- `/steward` on the loop's own PRs instead of the conductor re-checking gates.

## Not in scope
- Merging. Merges stay the maintainer's or follow the existing three-condition delegation.
- `claude: approves`.
- Running PR code anywhere.
