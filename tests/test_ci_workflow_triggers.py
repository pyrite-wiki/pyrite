"""`ci.yml` must gate a merge group, and must fail CLOSED when it cannot classify it.

GitHub's merge queue needs a `merge_group:` trigger before it can be switched
on: a queued PR waits on the required check (`gate`), and a workflow that does
not trigger on `merge_group` never produces one. See GitHub issue #273.

The hazard this module exists for is not "CI breaks loudly" -- it is `gate`
going GREEN on a merge group where every job skipped:

`changes` classifies the diff with `dorny/paths-filter`, which reads the PR's
changed-file list only for the events in its own `prEvents` list
(`pull_request`, `pull_request_target`, `pull_request_review`,
`pull_request_review_comment`). `merge_group` is NOT one of them (upstream
issue dorny/paths-filter#280), so on a merge group the action falls through to
`getChangedFilesFromGit(base, ref)` with `base` unset -- which resolves to
`github.context.payload.repository.default_branch` (`dev` here) and diffs the
`gh-readonly-queue/...` ref against it, over a checkout whose default
`fetch-depth: 1` does not contain that history. That path either errors or
yields an arbitrary classification.

Whatever it yields, the downstream failure is the same shape: every heavy job
is `if: needs.changes.outputs.<x> == 'true'`, a skipped job satisfies a
required check, and `gate` is `if: always()` failing only on
`failure|cancelled`. An all-false classification therefore skips the entire
matrix and reports the one required check GREEN having tested nothing -- which
is strictly worse than having no merge queue at all.

So `changes` must not depend on that action's merge_group behaviour. On
`merge_group` it reports EVERYTHING changed, so every gated job runs. Running
too much for a queued group is correct and cheap; running nothing and saying
so in green is not.

The interpreter *matrix* is a separate decision from which jobs run. It was
narrow on a merge group (maintainer, 2026-09-21), on the reasoning that the
push to `dev` after the queue's merge still runs all three, so breadth was
delayed by one step rather than lost. That delay is exactly what let #388
land through PR CI and the (narrow) merge queue on 3.12 alone, then redden
`dev`'s post-merge matrix on 3.13 (`Path.resolve()` no longer raises on a
symlink loop in non-strict mode) -- `dev` stayed red for about an hour and
blocked a release cut (#400). The merge queue runs on the exact commit that
is about to land, at the cost of queue runner minutes rather than wall time
(the legs run in parallel), so as of #400 (maintainer approved 2026-09-25) it
runs the full matrix too. `pull_request` alone stays narrow.
`TestTheMatrixNarrowsWhereItShould` evaluates that expression per event
instead of grepping it.
"""

import json
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
CI_PATH = REPO / ".github" / "workflows" / "ci.yml"

# `on:` is the YAML 1.1 boolean `true`, so PyYAML parses the key as True, not
# the string "on". Every read of the trigger block goes through this.
ON = True


@pytest.fixture(scope="module")
def ci() -> dict:
    return yaml.safe_load(CI_PATH.read_text())


@pytest.fixture(scope="module")
def triggers(ci: dict) -> dict:
    block = ci.get(ON, ci.get("on"))
    assert isinstance(block, dict), f"unexpected `on:` block: {block!r}"
    return block


@pytest.fixture(scope="module")
def changes_job(ci: dict) -> dict:
    return ci["jobs"]["changes"]


class TestMergeGroupTrigger:
    """The trigger itself. Without it the merge queue cannot be enabled at all."""

    def test_ci_triggers_on_merge_group(self, triggers):
        assert "merge_group" in triggers, (
            "ci.yml must trigger on merge_group or GitHub's merge queue cannot be "
            f"enabled -- a queued PR waits forever for `gate`. Triggers: {sorted(map(str, triggers))}"
        )

    def test_existing_triggers_are_kept(self, triggers):
        # Adding merge_group must not cost the events the gate already runs on.
        assert {"push", "pull_request", "workflow_dispatch"} <= set(map(str, triggers))

    def test_push_and_pull_request_still_target_main_and_dev(self, triggers):
        assert set(triggers["push"]["branches"]) == {"main", "dev"}
        # Pull requests into an architecture sprint's integration branch
        # (arch/**, #952) get the same checks before the branch lands on dev.
        assert set(triggers["pull_request"]["branches"]) == {"main", "dev", "arch/**"}


class TestPullRequestEventTypes:
    def test_a_body_edit_does_not_restart_ci(self, triggers):
        # `edited` fires on every title or body edit and cancels and restarts all of
        # CI. verify-red is advisory, so it does not need a retitle to re-run (#1074).
        types = set(triggers["pull_request"].get("types", ["opened", "synchronize", "reopened"]))
        assert "edited" not in types


class TestGateIsReachableOnAMergeGroup:
    """`gate` is the one required check; the queue blocks until it reports."""

    def test_gate_has_no_event_condition_that_excludes_merge_group(self, ci):
        # `if: always()` and nothing else -- an event allowlist here would make
        # the required check never arrive for a queued group.
        assert str(ci["jobs"]["gate"].get("if", "")).strip() == "always()"

    def test_gate_still_needs_every_gating_job(self, ci):
        assert set(ci["jobs"]["gate"]["needs"]) >= {"changes", "kb", "test", "frontend"}

    def test_gate_needs_lint(self, ci):
        # #2071: a lint failure must turn the one required check red.
        assert "lint" in ci["jobs"]["gate"]["needs"]

    @pytest.mark.parametrize("name", ["changes", "kb", "test", "frontend", "gate"])
    def test_no_gating_job_is_switched_off_for_merge_group(self, ci, name):
        # A job whose `if:` names merge_group only to exclude it would skip the
        # proof while still satisfying the required check.
        cond = str(ci["jobs"][name].get("if", ""))
        assert "!= 'merge_group'" not in cond.replace('"', "'"), cond


class TestChangesFailsClosedOnAMergeGroup:
    """The dangerous case: a classification of NOTHING would pass `gate` green.

    `dorny/paths-filter` has no merge_group support (upstream #280). Rather
    than depend on what it does there, the job must classify a merge group
    itself, as everything-changed.
    """

    def test_paths_filter_does_not_run_on_merge_group(self, changes_job):
        # The action's merge_group path is undefined-by-upstream; it must not
        # be the thing deciding whether the matrix runs for a queued commit.
        filter_steps = [s for s in changes_job["steps"] if "paths-filter" in str(s.get("uses", ""))]
        assert filter_steps, "the classifier still needs paths-filter for PR/push events"
        for step in filter_steps:
            cond = str(step.get("if", "")).replace('"', "'")
            assert "merge_group" in cond, (
                "the paths-filter step must be guarded so it does not run on "
                f"merge_group events (upstream dorny/paths-filter#280): if={cond!r}"
            )
            assert "!=" in cond, f"the guard must EXCLUDE merge_group, not require it: {cond!r}"

    def test_a_step_classifies_a_merge_group_as_everything_changed(self, changes_job):
        """Fail closed: when the paths cannot be determined, report everything."""
        merge_group_steps = [
            s
            for s in changes_job["steps"]
            if "merge_group" in str(s.get("if", "")).replace('"', "'")
            and "!=" not in str(s.get("if", ""))
        ]
        assert merge_group_steps, (
            "no step runs ON merge_group -- with paths-filter guarded off, every "
            "output would be empty, every heavy job would skip, and `gate` would "
            "report GREEN having tested nothing"
        )
        body = "\n".join(str(s.get("run", "")) for s in merge_group_steps)
        for name in ("backend", "web", "kb", "infra"):
            assert f"{name}=true" in body.replace(" ", ""), (
                f"the merge_group fallback must set {name}=true (everything changed); "
                f"anything else lets a queued group skip the matrix. Got:\n{body}"
            )

    @pytest.mark.parametrize("output", ["backend", "web", "kb", "infra"])
    def test_every_classifier_output_is_set_by_the_merge_group_step_too(self, changes_job, output):
        """An output only paths-filter sets is empty on a merge group -> skip -> green."""
        expr = str(changes_job["outputs"][output])
        ids = {
            part.split("steps.", 1)[1].split(".", 1)[0]
            for part in expr.split("||")
            if "steps." in part
        }
        step_ids = {s.get("id") for s in changes_job["steps"]}
        assert len(ids) >= 2, (
            f"output {output!r} reads from a single step ({expr!r}); on merge_group "
            "that step is guarded off and the output is empty, which reads as "
            "'not changed' and skips the job"
        )
        assert ids <= step_ids, f"output {output!r} references unknown step ids: {ids - step_ids}"

    def test_a_merge_group_still_runs_every_gated_job(self, ci):
        # Fail-closed is about WHICH JOBS run, and that is not negotiable: the
        # classifier reports everything changed so nothing skips. How many
        # interpreters the `test` job then uses is a separate, reversible
        # decision -- narrow as of 2026-09-21, pinned in
        # TestTheMatrixNarrowsWhereItShould.
        #
        # The risk that buys: #133's bug passed on 3.12 and reddened dev on
        # 3.13, and a narrow queue finds that class one step later, on the
        # push to dev, rather than before the merge. Accepted deliberately;
        # the remedy if it bites is one clause in the matrix expression.
        for job in ("kb", "test", "frontend"):
            cond = str(ci["jobs"][job]["if"])
            assert "needs.changes.outputs" in cond, (job, cond)

    @pytest.mark.parametrize("job", ["kb", "test", "frontend"])
    def test_every_gated_job_runs_on_a_merge_group(self, ci, job):
        # Each reads `needs.changes.outputs.<x> == 'true'`, and the fallback
        # step sets all four to "true" -- so none of them skips on a queued
        # group. This is the assertion that "gate green on a skipped matrix"
        # cannot happen.
        cond = str(ci["jobs"][job]["if"])
        outputs = ci["jobs"]["changes"]["outputs"]
        referenced = [name for name in outputs if f"needs.changes.outputs.{name}" in cond]
        assert referenced, f"{job} is not gated on the classifier at all: {cond}"
        for name in referenced:
            assert "steps.all.outputs" in str(outputs[name]), (
                f"{job} gates on {name!r}, which has no merge_group fallback: {outputs[name]!r}"
            )

    def test_the_pr_only_fix_commit_check_stays_pr_only(self, ci):
        # It walks github.event.pull_request.base.sha, which does not exist on
        # a merge group; left ungated it would fail the matrix on every queued
        # commit. The PR gate already enforced the rule before queueing.
        step = next(
            s
            for s in ci["jobs"]["test"]["steps"]
            if "check_fix_commit_has_tests.py" in str(s.get("run", ""))
        )
        # shard 1 only (tests Q2): the test job is a 3-way shard matrix
        assert (
            str(step["if"]).strip() == "github.event_name == 'pull_request' && matrix.shard == 1"
        ), step["if"]

    def test_outputs_do_not_silently_default_to_false(self, changes_job):
        # `x == 'true'` on an empty string is false -- a skip. The merge_group
        # branch must be reached by the expression, not fall off the end.
        for name, expr in changes_job["outputs"].items():
            assert "||" in str(expr), (
                f"output {name!r} has no fallback: {expr!r}. With paths-filter "
                "guarded off on merge_group this evaluates empty and the job skips."
            )


class TestPullRequestAndPushBehaviourIsUnchanged:
    """Regression guard: the merge_group work must not widen the PR gate."""

    def test_docs_only_pr_still_skips_the_backend_matrix(self, ci):
        # `test` remains gated on the classifier, so a docs-only PR (backend
        # false) still skips it. If this ever became unconditional, every
        # docs PR would pay for the matrix again.
        cond = str(ci["jobs"]["test"]["if"])
        assert "needs.changes.outputs.backend == 'true'" in cond, cond
        assert "always()" not in cond, cond

    def test_a_backend_pr_still_runs_the_matrix(self, ci):
        filters = yaml.safe_load(
            next(
                s["with"]["filters"]
                for s in ci["jobs"]["changes"]["steps"]
                if "filters" in s.get("with", {})
            )
        )
        assert "pyrite/**" in filters["backend"]

    def test_pr_matrix_is_still_one_interpreter(self, ci):
        matrix = str(ci["jobs"]["test"]["strategy"]["matrix"]["python-version"])
        assert "github.event_name == 'pull_request'" in matrix, matrix
        assert '["3.12"]' in matrix and '["3.11", "3.12", "3.13"]' in matrix

    def test_smoke_runs_on_pull_request_only_when_smoke_filter_matches(self, ci):
        # #2214: smoke runs on pull_request only when `changes.outputs.smoke`
        # matches (advisory, out of `gate`), so unrelated PRs and merge_group
        # runs still skip it.
        cond = str(ci["jobs"]["smoke"]["if"])
        assert "pull_request" in cond and "needs.changes.outputs.smoke == 'true'" in cond, cond
        assert "merge_group" not in cond, cond


class TestTheMatrixNarrowsWhereItShould:
    """Which events pay for all three interpreters, evaluated not grepped.

    The other tests in this file assert that substrings appear in the matrix
    expression, which a logic inversion would survive: swapping the two JSON
    arrays leaves every one of them green. This one evaluates the condition
    the way GitHub would and checks the interpreter list that comes out.
    """

    #: (event_name, infra_output, queue_passed) -> the interpreters that run.
    #: A merge group forces every classifier output to 'true' (fail closed),
    #: so `infra != 'true'` cannot narrow it -- the event must be named. A
    #: pull request (non-infra) runs 3.12; a merge group runs 3.13 (narrowed
    #: on 2026-10-21, maintainer, after queue timeouts); the push to dev that
    #: follows a passed queue runs the other two. Anything else runs all three.
    ALL = ["3.11", "3.12", "3.13"]
    CASES = [
        ("pull_request", "false", "false", ["3.12"]),
        ("pull_request", "true", "false", ALL),  # #133 exception
        ("merge_group", "true", "false", ["3.13"]),
        ("push", "true", "true", ["3.11", "3.12"]),  # after a passed queue run
        ("push", "true", "false", ALL),  # no queue run: a direct push, a failed run
        ("workflow_dispatch", "false", "false", ALL),
    ]

    @staticmethod
    def _evaluate(
        expression: str, event: str, infra: str, queue_passed: str = "false"
    ) -> list[str]:
        """Evaluate the `fromJSON(...)` matrix expression for one event."""
        inner = expression.strip()
        assert inner.startswith("${{") and inner.endswith("}}"), inner
        inner = inner[3:-2].strip()
        assert inner.startswith("fromJSON(") and inner.endswith(")"), inner
        inner = inner[len("fromJSON(") : -1]

        python = (
            inner.replace("&&", " and ")
            .replace("||", " or ")
            .replace("github.event_name", repr(event))
            .replace("needs.changes.outputs.infra", repr(infra))
            .replace("needs.changes.outputs.queue_passed", repr(queue_passed))
        )
        # GitHub's `a && b || c` is Python's, and every JSON array is a
        # truthy literal, so the expression evaluates directly.
        return json.loads(TestTheMatrixNarrowsWhereItShould._eval_boolean_literals(python))

    @staticmethod
    def _eval_boolean_literals(python: str):
        """Evaluate and/or/==/!= over literals without `eval`.

        Only the node types the translated expression needs are accepted; any
        other node (a call, a name, an attribute) raises, so a workflow edit
        cannot smuggle code into the test process.
        """
        import ast

        def walk(node):
            if isinstance(node, ast.Expression):
                return walk(node.body)
            if isinstance(node, ast.Constant):
                return node.value
            if isinstance(node, (ast.List, ast.Tuple)):
                return [walk(e) for e in node.elts]
            if isinstance(node, ast.BoolOp):
                # Python's and/or return an operand, as GitHub's &&/|| do.
                if isinstance(node.op, ast.And):
                    result = None
                    for v in node.values:
                        result = walk(v)
                        if not result:
                            return result
                    return result
                if isinstance(node.op, ast.Or):
                    result = None
                    for v in node.values:
                        result = walk(v)
                        if result:
                            return result
                    return result
            if isinstance(node, ast.Compare):
                left = walk(node.left)
                for op, comparator in zip(node.ops, node.comparators, strict=True):
                    right = walk(comparator)
                    if isinstance(op, ast.Eq):
                        ok = left == right
                    elif isinstance(op, ast.NotEq):
                        ok = left != right
                    else:
                        raise ValueError(f"unsupported operator {type(op).__name__}")
                    if not ok:
                        return False
                    left = right
                return True
            raise ValueError(f"unsupported expression node {type(node).__name__}")

        return walk(ast.parse(python, mode="eval"))

    @pytest.mark.parametrize("job", ["test", "collect"])
    @pytest.mark.parametrize(("event", "infra", "queue_passed", "expected"), CASES)
    def test_the_matrix_for_each_event(self, ci, job, event, infra, queue_passed, expected):
        expression = str(ci["jobs"][job]["strategy"]["matrix"]["python-version"])
        assert self._evaluate(expression, event, infra, queue_passed) == expected

    def test_the_queue_and_the_dev_push_test_each_interpreter_once(self, ci):
        # Each commit is tested once on every interpreter: the queue runs what
        # the push to dev then skips, and the push runs the rest. #388 broke
        # on 3.13, so 3.13 is the one the queue keeps; a 3.11/3.12-only
        # failure now reddens dev after the merge (the #400 trade-off).
        expression = str(ci["jobs"]["test"]["strategy"]["matrix"]["python-version"])
        queue = self._evaluate(expression, "merge_group", "true")
        push = self._evaluate(expression, "push", "true", "true")
        assert not set(queue) & set(push), (queue, push)
        assert sorted(queue + push) == self.ALL, (queue, push)

    @pytest.mark.control(
        reason="pins an invariant that already holds; red if a step skips the push"
    )
    def test_no_test_or_frontend_step_is_skipped_by_event(self, ci):
        # The push to dev relies on the queue's `frontend` and on its own
        # `test` legs; neither may hide a step behind the event name.
        for job in ("test", "frontend"):
            for step in ci["jobs"][job]["steps"]:
                cond = str(step.get("if", "")).replace('"', "'")
                assert "'push'" not in cond and "merge_group" not in cond, (job, step)


class TestNoNewDependencies:
    """Hard project rule: new deps need prior discussion on a ticket."""

    @pytest.mark.control(reason="the allow-list only widened: it passes either way")
    def test_classifier_uses_only_actions_already_in_the_workflow(self, ci):
        allowed = {
            "actions/checkout",
            "actions/setup-python",
            "actions/setup-node",
            "actions/cache",
            "actions/upload-artifact",
            # upload-artifact's first-party pair: verify-red files the test
            # job's diff coverage with its verdicts (0.26 test-evidence item).
            "actions/download-artifact",
            "astral-sh/setup-uv",
            "dorny/paths-filter",
        }
        used = {
            str(step["uses"]).split("@", 1)[0]
            for job in ci["jobs"].values()
            for step in job["steps"]
            if step.get("uses")
        }
        assert used <= allowed, f"new action dependency introduced: {used - allowed}"


class TestWorkflowStillParses:
    def test_ci_yaml_is_valid(self, ci):
        assert ci["name"] == "CI"
        assert "gate" in ci["jobs"]


class TestPullRequestComparisonBase:
    def test_changelog_check_uses_the_merge_ref_parent(self, ci):
        steps = ci["jobs"]["test"]["steps"]
        checkout = next(
            step for step in steps if step.get("uses", "").startswith("actions/checkout")
        )
        check = next(
            step for step in steps if "scripts/check_changelog_fragment.py" in step.get("run", "")
        )
        depth = checkout["with"]["fetch-depth"]

        assert depth == 0 or depth >= 2
        assert '--base "HEAD^1"' in check["run"]

    def test_experimental_ratchet_uses_the_correct_base_for_each_event(self, ci):
        steps = ci["jobs"]["experimental"]["steps"]
        checkout = next(
            step for step in steps if step.get("uses", "").startswith("actions/checkout")
        )
        check = next(
            step for step in steps if step.get("name", "").startswith("Compare with the known")
        )

        assert checkout["with"]["fetch-depth"] == 0
        assert check["env"]["BASE_REF"] == (
            "${{ github.event_name == 'pull_request' && 'HEAD^1' || github.event.before }}"
        )
        assert 'git show "$BASE_REF:tests/experimental_known_failures.txt"' in check["run"]


class TestMatrixEvaluatorRefusesCode:
    @pytest.mark.parametrize("expr", ["__import__('os').getcwd()", "x", "1 < 2", "'a'.upper()"])
    def test_anything_beyond_literals_and_equality_raises(self, expr):
        with pytest.raises(ValueError):
            TestTheMatrixNarrowsWhereItShould._eval_boolean_literals(expr)


class TestLintJob:
    """Lint is its own fast job that the shards wait for (#2071)."""

    def test_the_shards_wait_for_lint(self, ci):
        assert "lint" in ci["jobs"]["test"]["needs"]

    def test_lint_runs_on_every_event_and_installs_only_ruff_at_the_lock(self, ci):
        job = ci["jobs"]["lint"]
        assert "if" not in job and "needs" not in job
        runs = "\n".join(str(step.get("run", "")) for step in job["steps"])
        assert "lock-constraints.sh" in runs and "ruff" in runs
        assert "ruff check pyrite/ tests/ extensions/" in runs
        assert "ruff format --check pyrite/ tests/ extensions/" in runs
        assert ".[all" not in runs  # no full dependency install

    def test_shards_do_not_lint_again(self, ci):
        runs = "\n".join(str(step.get("run", "")) for step in ci["jobs"]["test"]["steps"])
        assert "ruff" not in runs.replace("ruff==", "")
