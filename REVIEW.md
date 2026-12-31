# Reviewing a Pyrite pull request

This file holds the rules every review of a Pyrite pull request applies: the maintainer's, an automated reviewer's, and your own before you push. `/code-review` in Claude Code reads it, so you can run the same check on your branch before opening a PR.

The rules come from [CONTRIBUTING.md](CONTRIBUTING.md) and [kb/design.md](kb/design.md). Where this file is shorter, CONTRIBUTING governs.

## What a reviewer never does

- **Run the PR's code or tests locally.** The PR's CI is the evidence. A reviewer reads the diff, the issue and the CI results.
- **Set a guard-override variable** (such as `PYRITE_SKIP_CHECKOUT_IMPORTS`) to get past a check. If a guard blocks the review, say so on the PR.
- **Approve or merge.** Reviews are COMMENT reviews that end in a recommendation; who merges is set below.

## What every PR is checked for

1. **It does what its issue asks, and only that.** Read the issue and its latest groom (`## Groom` comment) first; the acceptance there is the bar. Before saying a PR has no issue, search the KB backlog as well (`pyrite search "<topic>" -k pyrite`): a groomed backlog item is its issue. With no issue, the PR body must state the property the change guarantees; that is the bar. Each acceptance bullet maps to a named test; a bullet with no test is a finding. When the issue lists numbered claims, the PR body maps each claim to the line that answers it, so one left unchanged is visible. Work beyond it belongs in another PR.
2. **The design holds.** A KB is files any tool can use, and Pyrite adds to hand maintenance; it doesn't take it over. A read shows what the file says. State lives in the files, and the index can be rebuilt from them. A write never adds values the caller didn't send. See `kb/design.md` and the ADRs in `kb/adrs/`.
3. **A test proves the change**, written to fail before the fix and pass after. A `fix:` commit touches `tests/`. Prefer tests that drive real wiring (a real KB, the CLI or MCP) over mocks. A change that tightens validation says what happens to data already stored and to the oldest dependency version `pyproject.toml` allows. A lookup keyed by a fixed set of values has a test that its keys match the list they come from. An opt-out parameter on a central check (such as `requires_kb_tier`'s, or an exemption list) has a test listing the callers allowed to use it. A storage refactor says which error paths changed: what is rolled back, and what is raised where. A test that injects a fault has a control: the same path without the fault, passing. A key set aside or refused on updates is checked in its dotted and indexed forms (`derived.x`) on every surface that takes a field path. A new field that names KBs says in the PR why a caller scoped to some KBs cannot see one it may not read. A fix that judges only some inputs ("only caller-supplied ids") lists every path that sends one (create, add, bulk create, import, MCP), and its test fails with the check hard-coded on. A change to what a shared field holds, or a split of one field into two, lists every reader of that field (`git grep`) in the PR with what each now does, and has one test per group of readers that asserts the whole output. A decision to skip something (an unloadable file, a bad row) lists every other check that consumed it and says what each now sees. A fallback that substitutes a derived value (a folder name for an id) holds only where the input provably states none. A rule that extracts a fact from text the parser rejected (a key in YAML that does not load) gets an adversarial read before it is coded: a list of a key's spellings is not a proof, and each patched spelling invites the next.
4. **No public option is removed or renamed in one step.** A CLI flag, MCP argument, REST field, error code, JSON key or file format first gets a release that warns: the old form still works, prints a warning naming the replacement and the release that removes it, and has a row in `docs/json-contracts.md` ("Deprecated, still accepted"). CONTRIBUTING, "Removing or renaming a public option".
5. **Protected tests are not weakened.** `tests/pins_surface.py` lists the guards, ratchets, goldens and contract tests, and the one edit each kind allows. A shrink-only ratchet only shrinks, and a comment that cites the table's size or a row count is updated or dropped with the row. A new broad `except` is narrowed to what the code means rather than added to a baseline. If a protected test blocks the change, the PR says so and asks; it doesn't edit the test to pass.
6. **Tests the PR didn't come to change are kept.** Rewriting or deleting one is acceptable only when the issue asks for the behaviour it pins to change, and the PR body says so for each. A test that is renamed, moved to another file or class, or re-parametrized is listed in the PR body as old id -> new id.
7. **Every place an interface is described is updated:** docs, `docs/json-contracts.md`, help text, goldens (CONTRIBUTING, "Regenerating goldens"). A new or changed rate limit is listed in `docs/configuration.md`. An error-code change in `docs/upgrading.md` names the `error_code` transition and, where MCP carries one, the `legacy_error_code` transition.
8. **There is a `changelog.d/` fragment** for any user-visible change.
9. **It was claimed**, and the author is within the open-PR limit (CONTRIBUTING: at most three open PRs until a first merge; a fourth gets a pointer to that rule, not a review). CONTRIBUTING asks for a claim comment on the issue before an hour of work, and a search for open PRs on it. If two PRs fix one issue, the review says which lands and what to credit from the other.

## Whose merge it is

The maintainer merges any PR that touches:
- `pyrite/storage/`, `pyrite/server/`, `pyrite/schema/` or authentication and access control;
- a public interface: a diff that touches a golden or schema snapshot listed under `GOLDENS` in `tests/pins_surface.py`, or a removal or rename under item 4;
- `.github/` or `scripts/release.py`;
- more than 10 files.

Anything else, other changes under `scripts/` included, may be merged once a review on the current head recommends it and CI is green on current `dev`. Say which case applies in the recommendation line.

## How a review is written

- Open by thanking the author; welcome a first-time contributor.
- **Verify before posting.** Each blocking finding is checked against the code at the PR's head and against CI. Don't post a finding you haven't confirmed; mark anything unconfirmed as a question.
- Blocking findings come first. Each names the file, the function and the change wanted, with the error or the CI line quoted.
- A finding that means every instance says so: "every shape in `SHAPES`", not "those shapes", which an author reads as the ones you named.
- Then what holds, against the issue's acceptance.
- Then notes that don't block.
- End with exactly one line, in bold, because the maintainer's tooling looks for the bold form: `**Recommendation: merge**`, `**Recommendation: merge once <x>**`, or `**Recommendation: changes**`, with `(maintainer's merge)` inside the bold when the section above applies.
- Review the current head. When the author pushes again, review the delta, and say which earlier findings it answers.
- **Re-read the head just before posting** (`gh pr view N --json headRefOid`). If it moved while you read, say which head the review covers; it is not a review of the new one.
- **A design call left to the maintainer** is named as such, and the review says the PR waits for it. The author pushes no fix across a pending decision.
- **A PR that enumerates sites** ("pin every X", "convert every Y"): run `git merge-tree` against current `dev` and re-count the sites in the merged tree. Sites added on `dev` after the PR's base are missed otherwise.
- **A PR on a shared lookup or load path:** list `dev`'s pin and contract tests added since the PR's base (`git log <base>..origin/dev -- tests/`) and name those the changed path feeds. A PR that adds a `KBFiles` write or entry-file load is checked for its `CALL_SITES` row; the PR gate may not run that guard.

## Security

Never describe an exploit, an attack path or what an old behaviour allowed in a public review. If a PR looks like it fixes or opens a security problem, say only that it needs the maintainer's attention, and tell the maintainer privately.
