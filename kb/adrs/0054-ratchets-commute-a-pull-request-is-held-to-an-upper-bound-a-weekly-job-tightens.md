---
id: adr-0054
title: "Ratchets commute: a pull request is held to an upper bound; a weekly job tightens every list to the tree"
type: adr
tags:
- process
- testing
- ratchet
importance: 5
adr_number: 54
status: accepted
date: "2026-12-03"
---

# ADR-0054: Ratchets commute: a pull request is held to an upper bound; a weekly job tightens every list to the tree

## Status note

Proposed 2026-12-03 from the loop retro of that date (process change P2). It
amends the decision recorded on issue #1608 ("a ratchet's pin never makes two
honest pull requests conflict"), carried out by #1614 and #2002 and extended by
#2087.

Accepted by the maintainer, 2026-12-17 (#2122), and built: the workflow
`.github/workflows/ratchet-tighten.yml`, the scripts
`scripts/tighten_ratchets.py` and `scripts/check_ratchets_only_shrink.py`, and the
`ratchet_slack` marker in `pyproject.toml` are on dev.

## Context

A ratchet is a list of exceptions that may only shrink: an allowlist, a
not-yet-migrated list, a per-file baseline of counts (design.md principle 11,
"harden what stabilises into ... a ratchet"). #1608 decided that a ratchet's
growth is refused on the diff, not by a number two people must edit:
`scripts/check_ratchets_only_shrink.py --range BASE HEAD` refuses an added row,
or a raised per-row count, unless a commit carries a `Ratchet-raise:` trailer.
#2087 / PR #2099 remove the last `*_SIZE` pins that duplicated that check.

What #1608 left in place is the other half of each guard: exactness against the
tree. A listed file that no longer violates fails ("remove the row"), and a file
whose count fell fails ("lower your line"), for example
`test_a_file_that_shrank_lowers_its_line` in
`tests/test_production_wiring_guard.py`, `test_the_allowlist_matches_the_tree_exactly`,
`test_listed_counts_are_exact`. So every pull request that removes a site must
also edit the shared list, and two pull requests that remove sites from
adjacent rows still conflict textually, or one resolves the conflict by keeping
its own copy and restores rows the other removed.

The 2026-12-03 retro measured it: 68% of fix rounds on merged outside pull
requests were coordination, not code; shared-file rounds were 13 in 35 merged
outside PRs (0.37 per merge); four baseline merges were resolved wrongly, and
one PR committed conflict markers (#2034). Those are what the exact-line rule
produces in contributors' hands. The missing invariant: **independent pull
requests commute.** If A and B each pass against dev, A+B passes in either
order, without either editing a line the other edits.

## Decision

1. **A per-PR guard asserts only an upper bound.** Against the tree, a guard
   fails when a site is not covered by its list (a new file, a new row, a count
   above the listed one). Against the merge base, the list itself is a subset
   of the merge base's: no new row, and no count above the merge base's. The
   second part is what `scripts/check_ratchets_only_shrink.py` and
   `test_the_baseline_only_comes_down_from_the_merge_base` already check; it is
   unchanged and still refuses any added row without the trailer.
2. **Slack is not a per-PR failure.** A row whose site is gone, or a count
   above what the tree holds, no longer fails a pull request. A pull request
   that removes sites need not touch the list at all. (It may still delete its
   own rows; that remains a subset and passes.)
3. **Exactness moves to a scheduled tighten job.** Each guard's slack check is
   marked `@pytest.mark.ratchet_slack`. A normal run skips these tests. A weekly
   GitHub workflow (`.github/workflows/ratchet-tighten.yml`, plus a manual
   trigger) runs them with `PYRITE_RATCHET_TIGHTEN=<file>`. In that mode each
   writes its slack as JSON lines, and `scripts/tighten_ratchets.py` applies
   them: it deletes rows and lowers counts, never adds or raises anything, and
   re-reads each list to verify that the result is a subset of what it started
   from. The workflow opens one pull request, `ratchet: tighten every list to
   the tree`, against `dev`, and updates the open one if the last is unmerged.
4. **The tighten pull request is reviewed like any other.** Its diff can only
   delete lines or lower numbers. `check_ratchets_only_shrink.py` runs on it in
   CI as on every PR. The body lists each list and row it touched. A
   maintainer, or the conductor under its merge delegation, merges it. It needs
   no judgement beyond "these sites are really gone", which CI's guards confirm
   on the merged tree.

## Alternatives

- **Keep exactness (today).** The list always equals the tree, and slack never
  exists. Rejected: it is the cause of the 0.37 shared-file rounds per merge
  and of the mis-resolutions. Every removal edits a shared line, so honest
  pull requests do not commute.
- **Add the tighten job only, keeping per-PR exactness.** Rejected: the job
  would find nothing to do, because every PR is already forced to tighten. The
  collisions are the cost of exactness at the PR, not the lack of a sweep.
- **Per-file shards** (one baseline file, or one list, per source file or
  surface; #1608's option A). It reduces collisions without removing them: two
  PRs touching the same shard still collide, and the number of files to keep
  in step grows. Not adopted in general. It stays available for a list whose
  rows cannot be read as literals, which none are today.
- **Upper bound per PR with no tighten job.** Rejected: slack would accumulate
  without limit, and a regrowth up to an old count would never be caught. The
  job bounds slack to about a week.

## Consequences

- Two pull requests that remove different sites merge in either order and in
  the same merge group, without touching a shared file. A conflict in a ratchet
  list should now arise only when two PRs *delete the same row*, and taking
  dev's copy resolves it.
- **Slack exists for up to a week.** Between tighten runs a file may regrow up
  to its old listed count without failing. This is the price of commuting. It
  is bounded: the regrowth needs a site that was removed in the same week, and
  the next tighten run removes the room again. A guard whose list must never
  have slack (a security list) can stay exact by not marking its slack check;
  the ADR does not require every guard to convert.
- **The tighten job is a writer on `dev`'s history** (through a PR, never a
  push to `dev`). It needs `contents: write` and `pull-requests: write`. A pull
  request opened with the workflow's `GITHUB_TOKEN` does not start CI runs.
  The workflow therefore uses a `RATCHET_TIGHTEN_TOKEN` secret when one is set.
  Without it, the maintainer starts CI by closing and reopening the PR. That
  choice of token is the maintainer's.
- **Revert condition** (from the retro): if the tighten job falls more than a
  week behind (an unmerged tighten PR older than seven days), the ratchets are
  going slack. Then the job is fixed or this decision is reverted.
- **Measure:** shared-file rounds per merged outside PR from 0.37 to 0.05 or
  fewer, and mis-resolved baseline merges from 4 to 0, checked 2026-12-17.
- Contributor docs change: CONTRIBUTING "Ratchets" says a PR that removes sites
  need not edit the list, and the guard table drops "lower your line".
- Conversion is per guard. The first PR converts the baseline-style guards
  (`production_wiring_baseline.txt`, `failure_shapes_baseline.txt`, the
  `BASELINE` of `tests/test_kb_names_resolve_once.py`). The allowlists that
  #2099 edits convert after it lands, in a sequenced follow-up.
