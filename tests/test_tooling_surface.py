"""The `tooling` marker is applied by path, in one place, and CI's selection
matches it (#2066).

The process-tooling tests read ``scripts/``, ``.github/``, hooks and test
configuration. A pull request that changes none of those paths skips them in
the gating job; the merge queue and the push to dev always run them. These
tests hold that rule in place:

- every pattern in ``tests/tooling_surface.py`` still matches a file (a rename
  cannot quietly drop a test out of the marker, and so into every PR run);
- ci.yml's `tooling` path filter is exactly ``TOOLING_PATHS`` plus
  ``TOOLING_TESTS`` (a changed tooling file always runs its tests);
- the `select` step deselects on a pull request only, keeps the ``guard``
  tests when a test file changed, and deselects nothing on the merge queue,
  the push to dev or a dispatch;
- `test` and `collect` use the same selection, or the shard union check fails;
- the marker pytest applies is the one the mapping decides.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests import tooling_surface as surface

REPO = Path(__file__).resolve().parent.parent
CI = REPO / ".github" / "workflows" / "ci.yml"


def _workflow() -> dict:
    return yaml.safe_load(CI.read_text())


def _changes_steps() -> list[dict]:
    return _workflow()["jobs"]["changes"]["steps"]


def test_every_tooling_pattern_matches_a_test_file():
    files = [p.relative_to(REPO).as_posix() for p in (REPO / "tests").glob("test_*.py")]
    for pattern in surface.TOOLING_TESTS:
        assert any(surface.matches(f, pattern) for f in files), f"{pattern} matches no test file"


def test_every_tooling_path_exists_or_is_a_glob():
    for pattern in surface.TOOLING_PATHS:
        if "*" in pattern:
            continue
        assert (REPO / pattern).exists(), f"{pattern} is not in the repository"


def test_the_issue_list_is_marked():
    """The files #2066 names are tooling tests, by the mapping."""
    for name in (
        "test_test_rules",
        "test_experimental_surface",
        "test_experimental_ratchet",
        "test_release_script",
        "test_release_rehearsal",
        "test_release_private_fixes",
        "test_verify_red_ci",
        "test_test_affected",
        "test_test_affected_verified",
        "test_test_affected_stamps",
        "test_check_ratchets_only_shrink",
        "test_ratchet_lists_are_registered",
        "test_mypy_ratchet",
        "test_shard_union",
        "test_ci_command",
        "test_ci_workflow_triggers",
        "test_workflow_actions_pinned",
        "test_publish_workflow_separation",
    ):
        assert surface.is_tooling(f"tests/{name}.py::test_x"), name
    assert not surface.is_tooling("tests/test_task.py::test_x")


def test_ci_tooling_filter_is_the_mapping():
    (filt,) = [s for s in _changes_steps() if s.get("id") == "filter"]
    filters = yaml.safe_load(filt["with"]["filters"])
    assert filters["tooling"] == list(surface.TOOLING_PATHS) + list(surface.TOOLING_TESTS)
    assert filters["tests_changed"] == ["tests/**"]


def test_every_tooling_path_makes_the_backend_job_run():
    """A tooling-only change must not skip `test` altogether (a skipped job
    is a green check that ran nothing)."""
    (filt,) = [s for s in _changes_steps() if s.get("id") == "filter"]
    backend = yaml.safe_load(filt["with"]["filters"])["backend"]
    for p in ("scripts/**", ".github/**", "conftest.py", "pyproject.toml", "uv.lock"):
        assert p in backend or p.replace(".github/**", ".github/workflows/**") in backend, p


def _select(event: str, tooling: str, tests_changed: str, tmp_path: Path) -> str:
    (step,) = [s for s in _changes_steps() if s.get("id") == "select"]
    out = tmp_path / "out"
    out.write_text("")
    env = {
        "EVENT": event,
        "TOOLING": tooling,
        "TESTS_CHANGED": tests_changed,
        "GITHUB_OUTPUT": str(out),
        "PATH": "/usr/bin:/bin",
    }
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", step["run"]],
        env=env,
        check=True,
        capture_output=True,
        timeout=60,
    )
    (line,) = [ln for ln in out.read_text().splitlines() if ln.startswith("deselect=")]
    return line.split("=", 1)[1]


@pytest.mark.parametrize(
    ("event", "tooling", "tests_changed", "expected"),
    [
        ("pull_request", "false", "false", "tooling"),
        ("pull_request", "false", "true", "tooling and not guard"),
        ("pull_request", "true", "false", ""),
        ("pull_request", "true", "true", ""),
        ("merge_group", "", "", ""),
        ("push", "false", "false", ""),
        ("workflow_dispatch", "false", "false", ""),
    ],
)
def test_select_step(event, tooling, tests_changed, expected, tmp_path):
    assert _select(event, tooling, tests_changed, tmp_path) == expected


def test_merge_group_never_reaches_the_filter():
    """The queue's classification is the `all` step; `select` must still give
    it an empty deselect, so the filter's absence cannot deselect."""
    (flt,) = [s for s in _changes_steps() if s.get("id") == "filter"]
    assert flt["if"] == "github.event_name != 'merge_group'"
    outputs = _workflow()["jobs"]["changes"]["outputs"]
    assert outputs["deselect"] == "${{ steps.select.outputs.deselect || '' }}"


def test_test_and_collect_use_the_same_selection():
    jobs = _workflow()["jobs"]
    expected_marks = {
        ("collect", "Count the selection"): 'marks="not slow and not e2e and not experimental"',
        ("pins", "Run pins tests"): 'marks="not slow and not e2e and not experimental and pins"',
        ("test", "Run tests"): 'marks="not slow and not e2e and not experimental and not pins"',
    }
    for (job, step_name), marks_line in expected_marks.items():
        (step,) = [s for s in jobs[job]["steps"] if s.get("name") == step_name]
        assert step["env"]["DESELECT"] == "${{ needs.changes.outputs.deselect }}"
        assert marks_line in step["run"]
        assert 'marks="$marks and not ($DESELECT)"' in step["run"]
        assert '-m "$marks"' in step["run"]


def _collect(expr: str, *files: str) -> list[str]:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "-m",
            expr,
            *files,
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    return [ln for ln in proc.stdout.splitlines() if "::" in ln]


def test_the_marker_is_applied_by_collection():
    ids = _collect("tooling", "tests/test_shard_union.py", "tests/test_task.py")
    assert ids and all(i.startswith("tests/test_shard_union.py") for i in ids)


def test_guard_tests_survive_when_a_test_file_changed():
    """`tooling and not guard` leaves the source-scanning guards in the run."""
    rules = "tests/test_test_rules.py"
    guards = _collect("tooling and guard", rules)
    assert guards, "test_test_rules.py has guard-marked tests"
    kept = set(_collect("not (tooling and not guard)", rules))
    assert set(guards) <= kept
    assert len(kept) < len(_collect("tooling", rules))
