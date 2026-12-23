"""What counts as a test catching a bug in CI, and what does not (#2695)."""

import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import ci_failure_history as history  # noqa: E402

T = "tests/test_a.py::test_x"


def _job(name="test (3.12, 1)", conclusion="failure", attempt=1, failures=()):
    job = {"id": 1, "name": name, "attempt": attempt, "conclusion": conclusion}
    if failures:
        job["failures"] = [list(f) for f in failures]
    return job


def _run(number, *jobs, event="pull_request", sha="s", branch="feature/x"):
    return {
        "id": number,
        "event": event,
        "head_sha": sha,
        "head_branch": branch,
        "created_at": f"2026-12-{number:02}T00:00:00Z",
        "jobs": list(jobs),
    }


def _classes(*runs):
    return {key: e["class"] for key, e in history.classify(list(runs)).items()}


def test_a_failure_is_a_catch_once_per_run_whatever_its_parameters():
    failed = _job(failures=[(T + "[1]", "boom"), (T + "[2]", "boom")])
    assert _classes(_run(1, failed)) == {(T, 1): "regression"}


def test_a_failure_the_same_commit_later_passed_is_flaky():
    failed = _job(failures=[(T, "boom")])
    again = _job(conclusion="success", attempt=2)
    assert _classes(_run(1, failed, again)) == {(T, 1): "flaky"}
    # In another run, every leg of the job must pass: the test may be in any shard.
    passed = [_job(f"test (3.12, {n})", "success") for n in (1, 2)]
    assert _classes(_run(1, failed), _run(2, *passed)) == {(T, 1): "flaky"}
    half = [passed[0], _job("test (3.12, 2)")]
    assert _classes(_run(1, failed), _run(2, *half)) == {(T, 1): "regression"}
    # A new commit that passes is the bug fixed, not a flake.
    assert _classes(_run(1, failed), _run(2, *passed, sha="t")) == {(T, 1): "regression"}


def test_one_cause_that_fails_many_tests_is_not_many_catches():
    broken = [
        (f"tests/test_{f}.py::t[{n}]", "no attribute 'type'") for f in "abc" for n in range(20)
    ]
    assert set(_classes(_run(1, _job(failures=broken))).values()) == {"mass"}
    # One long parametrised test failing everywhere is one test doing its job.
    walk = [(f"{T}[{n}]", "differs") for n in range(100)]
    assert _classes(_run(1, _job(failures=walk))) == {(T, 1): "regression"}


def test_only_this_repositorys_dev_counts_among_pushes():
    failed = _job(failures=[(T, "boom")])
    assert _classes(_run(1, failed, event="push", branch="main")) == {}
    assert _classes(_run(1, failed, event="push", branch="dev")) == {(T, 1): "regression"}


def test_files_are_ranked_by_runs_not_by_failures():
    many = _job(failures=[(f"tests/test_many.py::t{n}", f"why {'x' * n}") for n in range(9)])
    runs = [_run(1, many)]
    runs += [_run(n, _job(failures=[(T, "boom")]), sha=str(n)) for n in (2, 3)]
    table = history.table(history.per_file(history.classify(runs)), {}, top=5)
    assert table.index("tests/test_a.py") < table.index("tests/test_many.py")


@pytest.mark.parametrize(
    ("line", "node", "message"),
    [
        (
            "2026-12-01T00:00:00.1Z FAILED tests/test_a.py::C::t[a - b] - E: x",
            "tests/test_a.py::C::t[a - b]",
            "E: x",
        ),
        ("ERROR tests/test_a.py", "tests/test_a.py", ""),
        ("\x1b[31mFAILED\x1b[0m tests/test_a.py::t - boom", "tests/test_a.py::t", "boom"),
    ],
)
def test_failures_are_read_from_a_log(line, node, message):
    assert history.parse_log(f"noise\n{line}\n") == [[node, message]]


def test_failures_are_read_from_a_junit_report():
    report = b"""<testsuites><testsuite>
      <testcase classname="tests.test_a.C" name="t[1]"><failure message="boom"/></testcase>
      <testcase classname="tests.test_a" name="ok"/>
      <testcase classname="tests.sub.test_b" name="t"><error message="setup"/></testcase>
    </testsuite></testsuites>"""
    assert history.parse_junit(report) == [
        ["tests/test_a.py::C::t[1]", "boom"],
        ["tests/sub/test_b.py::t", "setup"],
    ]
