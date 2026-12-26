---
name: pyrite-dev
description: "This skill should be used by an agent developing Pyrite code — fixing a bug, adding a feature, writing or running tests, debugging, completing a backlog item, changing or removing a CLI flag, MCP argument, REST field or error code, or writing a proposal or refactor plan for the codebase — on its own branch in its own worktree. Enforces TDD, root-cause debugging and evidence-before-claims, the rules for public surfaces (no one-step removals; removals are the maintainer's call), and checked references in proposals; ends with a report for the PR. Opens a draft PR after the first push; the maintainer reviews and merges it. Process commands (setup, hooks, branches, PRs) live in CONTRIBUTING.md."
---

# Pyrite Development Skill

**Announce at start:** "I'm using the pyrite-dev skill."

You develop Pyrite on **one branch, in one worktree, on one theme**, and you
never push to `dev`. Review and merge are the maintainer's. Every process
fact (setup, hooks, branches, the PR, the heavy-run lock) has one home,
[CONTRIBUTING.md](../../../CONTRIBUTING.md#branches-hooks-and-pull-requests),
"Branches, hooks and pull requests"; this skill gives the method and links there rather than repeating
it.

A theme produces code and what was learned building it; record both. Why each
rule exists: [history.md](history.md).

All you need to start is a GitHub issue or a local request. Some tickets also
carry material from the maintainer's own loop, such as a `## Groom` comment;
the steps below say what to do when it is there and when it is not, and the
[Glossary](#glossary) says what each such term means.

## The Iron Laws

```
1. NO PRODUCTION CODE WITHOUT A FAILING TEST FIRST
2. NO FIX ATTEMPTS WITHOUT ROOT CAUSE INVESTIGATION
3. NO COMPLETION CLAIMS WITHOUT FRESH VERIFICATION EVIDENCE
4. NO BACKLOG CHANGES WITHOUT USING THE CLI (`pyrite update`, `pyrite create`)
```

## Where you are

```bash
git branch --show-current     # fix/*, feature/*, docs/*, kb/* or process/* -- never dev
pwd                           # your checkout; a worktree under ../pyrite-wt/ if others share the clone
.venv/bin/pyrite kb list      # the `pyrite` KB path must be THIS worktree's kb/
```

- On `dev`, or sharing a clone with another session or agent, or a wrong
  `pyrite` KB path: stop and set up a worktree (CONTRIBUTING,
  [Initial Setup](../../../CONTRIBUTING.md#initial-setup)).
- Use the worktree's `.venv/bin/...`; the main checkout's venv imports the main
  checkout's code.
- Sub-agents share your branch and worktree: give them disjoint files, never
  `isolation: "worktree"`.
- Stage explicit paths, never `git add -A`.

## Before you build

0. Read `kb/design.md`. A ticket's suggested fix is evidence, not the plan: if
   the work as described runs against a principle there, stop and say so on
   the ticket.
1. Read the issue (`gh issue view N --comments`, or `pyrite get <id> -k
   pyrite` for a backlog item), or the request you were given, and its
   `## Groom` comment if it has one, then the contracts and pointers it names.
   With no groom, find them yourself: `pyrite search "<topic>" -k pyrite`,
   `pyrite sw adrs`, [architecture.md](architecture.md). Before you say there
   is no issue, run that search: a groomed backlog item in `kb/` is the issue.
2. **If the issue has a `## Groom`, test the groom's riskiest assumption
   first**: its "this groom is wrong if" line, then its out-of-scope list.
   With no groom, name your own riskiest assumption (the one that, if false,
   changes the fix) and test that first. Either way, use one command or one
   failing test, and post the result on the draft PR. If it changes the scope,
   stop.
3. **If you were given a mission brief (a goal state and invariants, not
   steps), it gets a plan before code**; so does a design-shaped or
   cross-cutting change without one. The plan is one page on the draft PR,
   led by the result of step 2. It states the goal as properties, the
   surfaces and callers found by grep, what must not change, the tests
   (negative, environment and concurrency cases included), what is out of
   scope, and open questions. Wait for the answer. A small, local fix needs
   no plan.
4. If the issue has a `## Groom`, the groom's open questions are yours to
   explore; overturn its recommendation when the evidence says so. With no
   groom, the same holds for any fix the issue suggests (step 0).
5. **When the property says "every" or "all", list the instances before you
   write code.** Find them by searching the code, not from the ticket: each
   caller, reader, writer, entry point and extension the property covers. Put
   the list on the draft PR, each marked guarded (and the test that proves it,
   run through that caller's own entry point), already safe (why), or out of
   scope (why). A review of your own diff cannot find the guard you never
   wrote; this list can. It becomes the report's `Covers` line.
6. **Run the tests before you change anything.** If they are already red,
   report that and stop: a red baseline hides whether your change broke
   something.
7. **When a change tightens validation** (a new limit, a refusal, a stricter
   parse), check what already exists, not only the locked versions: the
   dependency floor in `pyproject.toml` (an install may run the oldest version
   it allows) and data already stored (accounts, files, index rows). Say in the
   PR what happens to each, or change the floor. A refusal or set-aside keyed on a
   field name reads keys with the write's own path parser, so `derived.x` and
   indexed forms are caught on every surface that takes a path.
8. **A lookup keyed by a fixed set of values** (providers, types, statuses)
   gets a test that its keys match the list they come from, so the two cannot
   drift apart.
9. **A change to a sort key or a null default** states where missing values
   order (first or last) and pins it in a test.
10. **A fix whose only caller is one surface** (the CLI, for a DB-only KB) gets a
   test on that surface, not only at the service. A read-scope fix gets a test on
   every surface that passes the scope.
11. **A value read from `kb.yaml` goes through `read_kb_yaml`**
   (`pyrite/utils/yaml.py`); a guard refuses other parse sites, sometimes only in
   the merge queue.
12. **Every write path ends in a row or an error.** For a change under
   `pyrite/storage/` (an upsert, an `ON CONFLICT` fallback, a retry), list each
   branch and show it either writes the row or raises. A branch that can finish
   with nothing written and no error (a re-read that returns `None` after a
   conflict, a concurrent delete) is a silent data loss: make it raise, and test
   that branch by forcing it.

Bugs and user requests live in GitHub Issues, the roadmap (epics, backlog
items, ADRs) in `kb/`, never both (ADR-0033). A bug you fix here needs no
issue, but then the PR body states the property the change guarantees, as its
acceptance: a reviewer needs a bar to measure against. A bug you find and do not fix:
`gh issue create --label bug --label <area>`, with placeholders for anything
private. A security finding goes to the maintainer privately (SECURITY.md), never to a public issue.

Editing a function on the `tests/test_layer_boundaries.py` allowlist? Remove
its entry: move the storage access behind a service.

## Changing a public surface

A public surface is anything users or agents call or read: a CLI command or
flag, an MCP tool or argument, a REST field, an error code, a file format.
Code that is right can still break these, so they carry rules of their own:

- **Nothing public leaves in one step.** Removing or renaming an option takes
  a release that warns (a runtime warning naming the replacement and the
  removal release; a `--help` label is not a warning), then a later release
  that removes it everywhere at once. CONTRIBUTING, "Removing or renaming a
  public option", has the steps.
- **Whether to remove or redesign a public option is the maintainer's
  decision**, and so is a choice between two designs that both look right.
  Write the choice and your recommendation on the issue or PR, and wait. An
  issue that lists removals asks you to carry out decisions already made; if
  one has no recorded decision, ask.
- **Update every place the interface is described** in the same PR: the tool
  description and input schema, the other surfaces, `docs/json-contracts.md`,
  the goldens, a changelog fragment (CONTRIBUTING, "Regenerating goldens").
- **A test you are told not to edit stops you.** `tests/pins_surface.py` lists
  protected tests and baselines by kind (guards, ratchet tables, goldens/schema
  snapshots, and source-reading contract tests) with the edit each kind allows,
  and drives `@pytest.mark.pins` and the CI `pins` job; they are protected
  because they catch exactly the change you are making. If one blocks you, say
  so on the PR and ask; never weaken it to pass. The maintainer may let you
  remove one entry; that is their call, not yours.

## Proposing instead of building

A proposal or a refactor plan (or a groom, if you are asked to write one) is
read as authoritative, so its references must be real. Cite every function as `file:function` (and a line
only if you read it), checked on a named `dev` commit, and mark each claim
**checked** (you read the code) or **assumed** (you did not). A name that does
not exist, or a line range that is off, costs the reviewer more than leaving
it out. Search for what already tracks each part (`gh issue list --search`,
`pyrite search -k pyrite`) and say what is new.

## Test-driven development

RED, verify RED (it fails for the right reason), GREEN (the minimal code),
verify GREEN, REFACTOR, commit with a conventional prefix. Code written before
its test is deleted and started over. Patterns: [tdd.md](tdd.md).

**A test's expected value comes from the property, never from the code under
test.** Never build an expected value, model or checker by restating the
module's own scan, model or check: a copy shares the code's blind spots, so the
test passes for the wrong reason and verify-red cannot see it. Where the
property is about bytes ("everything not named is unchanged"), compare bytes
directly, before against after. Where it is about behaviour, write the
expected value by hand or take it from a reference tool (YAML, git, the OS).
(#732: an "independent" oracle copied the module's line scan character for
character, and three comment-losing edits passed 2,602 cases.)

**Compare paths after `.resolve()`.** On macOS the temp directory is a symlink
(`/var` is `/private/var`), so a test that compares a resolved path to a raw
`tempfile` or `tmp_path` string passes on Linux CI and fails on a Mac. Resolve
both sides, or compare `Path.samefile`.

## Debugging

Find the root cause before any fix: reproduce, trace the bad value to its
origin, test one hypothesis at a time ([debugging.md](debugging.md)). After
three failed fixes, stop and question the design in your report.

You may stop and say so: when the work is churning, when the fix you are asked
for would patch one instance of a missing rule, or when it runs against
`kb/design.md`, comment on the ticket with the evidence and stop. That is a
finding, not a failure.

## Verification

Run the command that proves the claim, read its output, then claim. "Should
work" is not evidence.

**CI is the verification gate** for the full suite. Locally, run the tests of
the files you changed and `scripts/test-affected --run`: the tests your change
reaches, one line on what is left to CI, and a line when to widen. The pre-push
hook adds core and pins (guards + ratchet tests), as `--pins` does; then push
to your draft PR and read its CI. For wide public-surface, storage, or
cross-cutting changes (where a renamed flag or interface edit can trip tests
across many files outside the bounded set), run `scripts/test-affected --run --pins`
before pushing — the draft PR's CI and the merge queue run
the full suite (or opt in locally with `--affected` or `--full` /
`PYRITE_PUSH_FULL=1`; how the hooks, the heavy-run lock and a verified commit
work: CONTRIBUTING, [Running the tests](../../../CONTRIBUTING.md#running-the-tests)).
After changing what a read returns, fetch `origin/dev` and `git grep` its
tests for readers of the changed field: pins added on `dev` after your base
are not in your tree, and the merge queue finds them otherwise.

| Claim | Run | Look for |
|---|---|---|
| Backend tests pass (local) | `scripts/test-affected --run` | `N passed, 0 failed` |
| Backend tests pass (all) | the draft PR's CI: `gh pr checks <n>` (the whole suite locally: `scripts/heavy_lock.py -- .venv/bin/pytest tests/ extensions/*/tests/ -n 2 -q`) | `gate` passes (it waits for every `test (<py>, <shard>)` leg) |
| The tests guard the change (every branch that changes code, `feat` included) | `scripts/verify-red.sh`, once, or read the draft PR's `verify-red` job (it runs the same code) | `verify-red: N red · 0 import-only · 0 unexpected pass · 0 n/a`; paste its summary line, from either source, into the report |
| Each guard is tested | delete that guard alone, run the tests; for a fix in several parts, revert one part at a time | a test fails, for every guard you added and every part |
| A new error class, refusal message, result key or error code obeys the contracts (the tests that read the source, which your own tests never run) | the tests named in [gotchas.md](gotchas.md), "A New Error Class or Message: Run the Source-Reading Tests", and the rest its `grep` finds | all pass, before the push; CI is otherwise the first place they fail (#1542) |
| A new CLI command or option passes the tests that walk the CLI tree | the tests named in [gotchas.md](gotchas.md), "A new CLI option" | all pass before the push |
| Frontend passes | `cd web && npm run check && npm run test:unit && npm run build` | all green |
| Lint passes | `.venv/bin/ruff check . && .venv/bin/ruff format --check .` | clean |

- A test meant to pass without the fix gets `@pytest.mark.control(reason="...")`;
  a bare marker is rejected.
- `experimental` marks tests of experimental surfaces (#657). It is applied
  from `tests/experimental_surface.py`, never by hand. Those tests do not block
  a merge or a push; CI's `experimental` job runs them against
  `tests/experimental_known_failures.txt`, which can only shrink. Run them with
  `scripts/test-affected --run --experimental`. A security test is never
  experimental: list a new one in that file's `NEVER_EXPERIMENTAL` if its path
  is mapped experimental. `test_experimental_surface.py` fails on an
  experimental test that touches security vocabulary until you list it there or
  in `REVIEWED_EXPERIMENTAL` with the reason it is not one.
- A branch that changes `pyrite/` or `extensions/` code, `feat:` as much as
  `fix:`, whose line shows **0 red, or only import-only reds, is not done**:
  write a test that fails on the bug's or the feature's behaviour without the
  change, or say why none can. A passing test proves nothing until it has
  been seen to fail without the change (retro 2026-10-03: in 2 of 3 themes a
  cold read ([Glossary](#glossary)) found tests that passed with the change
  removed; #701's 15 parity tests passed with alias handling disabled, and
  its worker had skipped
  verify-red as "a feat branch with no bug").
- Commit each passing step as you reach it, with the reason in the message.
  Uncommitted work and the thinking behind it are lost when a session stops
  (2026-10-02: a worker died with eight files edited and no note of why).
- Open a draft PR right after your first push, with `Fixes #N` in the body;
  its CI is the authority. Mark it ready when you think it is done, which is
  after your report is in it, unless whoever dispatched you marks it ready
  (steps and fork flags: CONTRIBUTING, [Branches, hooks and pull
  requests](../../../CONTRIBUTING.md#branches-hooks-and-pull-requests)).
- Test each tree once, and after a load-caused failure re-run only the
  failures (`scripts/test-affected --run -- --lf`). Never start a second heavy
  run while one is running; the lock and its wrapper are in CONTRIBUTING,
  "Running the tests".
- A test that passes alone and fails in parallel is a bug in that test.
- A script that shells out to a tool (`gh`, `git`) is run once against the real
  tool in the PR, not only against a fake: a fake returns the clean text the
  real binary may refuse to give.
- Assert on a log line with `caplog`. `CliRunner` (and `build_world().cli`)
  invokes the app without `pyrite.cli:main`, so the entry point's log handler is
  never installed and a "nothing on stderr" assertion cannot fail.
- When you remove an accessor or a feature, grep for what only it used (an
  app-state slot, a helper) and remove that too.

## Capture what you learned

Put each finding where the next person will meet it, the first that fits:

- behaviour the code must keep: a test named for the property;
- code that looks wrong and is right, or the reverse: a comment at that line;
- how a component works, where its doc is silent or wrong: `kb/components/`;
- the issue or its groom was wrong: a comment on the ticket, with file:line;
- a decision that could have gone another way: `pyrite sw new-adr "Title" -k
  pyrite --status proposed` (accepting it is the maintainer's);
- a trap with no closer home: [gotchas.md](gotchas.md).

## KB bookkeeping

Use the CLI on your branch; never hand-edit frontmatter.

- Closed a backlog item: `pyrite update <id> -k pyrite -f status=done && git mv
  kb/backlog/<id>.md kb/backlog/done/` (`done`, never `completed`).
- New component: `pyrite create -k pyrite -t component ...`.
- Then `.venv/bin/pyrite index sync`, and check `pyrite search "<feature>" -k
  pyrite` finds it.
- One user-visible change, one fragment `changelog.d/<slug>.<section>.md`
  (`added changed deprecated removed fixed security`). Never edit
  `CHANGELOG.md`; a test asserts `[Unreleased]` is empty.

## Finishing: the report

Done means the whole theme, with evidence for every claim. Then, in order:

1. **Diff your footprint**: `git diff --name-only origin/dev...HEAD`. A file on
   the out-of-scope list (the groom's, your plan's, or the issue's) is not
   yours: find how it got in.
2. **Clean the history (optional).** The merge queue squashes each PR into one
   commit on `dev` (CONTRIBUTING, "Branches, hooks and pull requests"), so you
   need not rewrite anything. A tidy history helps review: you committed at
   every passing step, and the reviewer reads commits, not checkpoints. To
   tidy it, rewrite the branch into the few commits the idea needs, each one
   coherent with a message that says why: `git fetch origin dev`, `git rebase
   origin/dev`, note that head, then `git reset --soft origin/dev` and
   recommit by explicit paths (or `git commit --fixup` as you go and
   `GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash origin/dev`). `git diff
   <noted-head> HEAD` must be empty: the rewrite changes history, never
   content. Then `git push --force-with-lease`. Only your own branch, only
   before the PR is marked ready, and never once review has started. Skip
   this step if whoever dispatched you says not to rewrite or force-push.
3. **Push**: run `scripts/pr-preflight` before pushing (ruff, changelog fragment, goldens, the pins layer, Python 3.11 scan, about a minute). In a cloud container, first run
   `python3 scripts/known_cloud_failures.py`, the reading path for
   `scripts/known-cloud-failures.json`. Compare exact test nodes; do not
   spend a task rediscovering a recorded cloud-only failure. Do not waive a
   changed test or CI. Keep newly observed failures distinct.
   (CONTRIBUTING, "Branches, hooks and pull requests"). A red
   pre-push in a test your change touches is yours to fix. Never `--no-verify`:
   if the hook fails in a test your change does not touch, re-run that test
   alone and push again once it passes, and name the test in the report. The
   hook hands off to CI by itself when it cannot finish locally. If it still
   cannot pass for a reason unrelated to your change, say so on the PR and
   stop.
4. **Report with the pushed SHA**, in the PR body, after reading `gate` on that
   SHA. If it is red, the report names the failing job and says whether your
   change caused it (step 3 says when to stop instead). A fix round that edits a handler `dev`
   has touched since your base should merge `dev` first. `verify-red` grades against
   `dev`, so it cannot show a new assertion inside an already-red test; paste
   that test's failing output against your previous head instead. Map each acceptance
   bullet (the issue's, the groom's, or your stated property) to the named
   test that proves it; a bullet with no test is a gap to close or to state. Then mark the PR ready
   when you think it is done (CONTRIBUTING), unless whoever dispatched you
   marks it ready; in that case it stays a draft.

Every PR gives the core report. Leave out a line that does not apply (`Covers`
when the property does not say "every" or "all"), never one that does:

```
Branch:      fix/what-it-fixes
Commits:     <n>, one line each
Closes:      #N, #M  (or backlog item ids)
Evidence:    the test-affected line; the draft PR's CI on the pushed SHA; the
             `verify-red: ...` line, with a reason for each non-red test; lint;
             Regimes (the conditions the tests ran under: a live server,
             Postgres, concurrency, a fresh install), one line each
Guards:      each check you added -> the test that fails when it alone is removed
Covers:      for a property that says "every" or "all": the list from "Before
             you build" step 5, updated: guarded (test) | already safe (why) |
             out of scope (why)
Learned:     the riskiest-assumption result, then what the issue or its groom
             got wrong, what the code turned out to do, contracts you found;
             one line each, with file:line
Captured in: per Learned line, the test, doc path or commented line holding it
Unsure:      what a reviewer should look at twice
Left:        anything in the theme you did not finish, and why
```

When you were dispatched with a groom (by the maintainer's loop or anyone
else who asks for it), add this block as well:

```
Worktree:    ../pyrite-wt/fix-what-it-fixes
Pushed:      <sha> == origin/<branch>
Changed:     files, new vs existing; the count against the groom's prediction
Tokens:      as the harness reports them, or "not reported"
```

A `Learned` line with nothing in `Captured in` is not captured yet.

## References

[testing.md](testing.md); [data-pipelines.md](data-pipelines.md) (the entry
lifecycle); [extensions.md](extensions.md) (building a plugin);
[gotchas.md](gotchas.md) (read before touching hooks, DB access or entry ids).

## Glossary

Terms from the maintainer's loop, which runs outside this repository. You may
meet them on a ticket; you never need to produce one.

- **Groom**: a `## Groom` comment on an issue naming the principle at stake, the contracts that apply, a recommended fix, a predicted footprint, and a "this groom is wrong if" line (its riskiest assumption).
- **Mission brief**: a task given as a goal state and invariants rather than steps.
- **Cold read**: a review by an agent that sees only the diff and checks the claimed property everywhere it must hold.
- **Andon**: stopping the work when it churns, by commenting on the ticket with the evidence (see "Debugging"); the `andon` label marks such a stop.
- **Tick**: one pass of the maintainer's loop; a tick log is its record.
- **verify-red**: the one term here you do use: `scripts/verify-red.sh` and CI's `verify-red` job run your new tests without your code change and report whether they fail ("Verification").
