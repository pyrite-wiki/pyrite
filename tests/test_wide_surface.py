"""Tests for the wide surface-walk tier (`tests/wide_surface.py`, #2114).

The wide tier moves the costliest low-fire-rate "every-command / every-tool /
every-type / every-write-path / read-scoping" walk files off ordinary
`pull_request` pushes while keeping them gating in `merge_group` and on `dev`
pushes (and on `infra` PRs or any PR that edits a wide file or a test helper it
imports).

These tests pin:
- `tests/wide_surface.py` lists real, unique test files, excludes files that
  fired repeatedly in the fire-record scan (`test_experimental_surface.py`,
  `test_requested_effect_exit_code.py`) as well as `@pytest.mark.core` /
  `@pytest.mark.guard` files, and resolves both direct edits and helper imports;
- no test file writes `@pytest.mark.wide` or `@pytest.mark.wide_selected` by
  hand (only root `conftest.py` applies them);
- `pyproject.toml` registers both markers;
- `ci.yml`'s `select_wide` step deselects wide tests ONLY on `pull_request`
  when `infra != true`, re-includes any wide file edited directly or via a
  changed test helper, fails closed if listing PR files fails, and deselects
  nothing on `merge_group`, `push`, `workflow_dispatch`, or `infra` PRs;
- `collect`, `pins`, and `test` all share `WIDE_DESELECT` and
  `PYRITE_WIDE_INCLUDE` so `shard-report`'s exact union holds on every event;
- pytest collection applies `@pytest.mark.wide` / `@pytest.mark.wide_selected`
  from `tests/wide_surface.py`, skips untouched wide tests under the PR
  expression, re-includes selected wide tests, and never drops `@pytest.mark.pins`
  tests from mixed files.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests import pins_surface, tooling_surface, wide_surface

REPO = Path(__file__).resolve().parent.parent
CI_PATH = REPO / ".github" / "workflows" / "ci.yml"
PYPROJECT_PATH = REPO / "pyproject.toml"
CONTRIBUTING_PATH = REPO / "CONTRIBUTING.md"
ADR_0032_PATH = REPO / "kb" / "adrs" / "0032-branch-flow-and-test-progression.md"

_HAND_MARK_RE = re.compile(r"\bmark\.wide(?:_selected)?\b")


@pytest.fixture(scope="module")
def _ci_workflow() -> dict:
    return yaml.safe_load(CI_PATH.read_text(encoding="utf-8"))


class TestWideSurfaceMap:
    """Invariants on `tests/wide_surface.py` itself."""

    @pytest.mark.control(
        reason=(
            "tests/wide_surface.py is test-side, so verify-red overlays it on base; "
            "this invariant guards the wide map itself"
        )
    )
    def test_every_wide_file_exists_and_is_unique(self):
        assert len(wide_surface.WIDE_TESTS) >= 15
        assert len(wide_surface.WIDE_TESTS) == len(set(wide_surface.WIDE_TESTS)), (
            "tests/wide_surface.py contains duplicate entries"
        )
        missing = [p for p in wide_surface.WIDE_TESTS if not (REPO / p).is_file()]
        assert not missing, f"tests/wide_surface.py lists missing files: {missing}"

    @pytest.mark.control(
        reason=(
            "tests/wide_surface.py is test-side, so verify-red overlays it on base; "
            "this invariant pins excluded high-fire, core, guard, and whole-pin files"
        )
    )
    def test_wide_excludes_fired_core_guard_and_whole_pin_files(self):
        wide_set = set(wide_surface.WIDE_TESTS)
        # Dropped from the 20 costliest after reading red PR logs (11-23..12-10):
        # test_experimental_surface.py fired 5 times (and is already pins+tooling);
        # test_requested_effect_exit_code.py fired twice on 2026-12-02.
        assert "tests/test_experimental_surface.py" not in wide_set
        assert "tests/test_requested_effect_exit_code.py" not in wide_set

        # Never hide core smoke tests, guards, or whole-file pins behind `wide`.
        whole_pins = {p for p in pins_surface.all_test_patterns() if "::" not in p}
        assert not (wide_set & whole_pins), (
            f"whole-file pin tests must not be listed in WIDE_TESTS: {sorted(wide_set & whole_pins)}"
        )
        for rel in wide_surface.WIDE_TESTS:
            src = (REPO / rel).read_text(encoding="utf-8")
            assert "mark.core" not in src, f"{rel} carries @pytest.mark.core"
            assert "mark.guard" not in src, f"{rel} carries @pytest.mark.guard"

    @pytest.mark.control(
        reason=(
            "tests/wide_surface.py is test-side, so verify-red overlays it on base; "
            "this unit test guards direct and helper-import resolution"
        )
    )
    def test_affected_wide_files_resolves_direct_and_helper_edits(self):
        # Unrelated production source triggers no wide files on PRs.
        assert wide_surface.affected_wide_files(["pyrite/cli/init_command.py"], REPO) == ()

        # Directly editing a wide file selects it.
        assert wide_surface.affected_wide_files(["tests/test_cli_outcome.py"], REPO) == (
            "tests/test_cli_outcome.py",
        )

        # Editing a shared helper selects every wide file that imports it.
        helper_affected = wide_surface.affected_wide_files(["tests/auth_seed.py"], REPO)
        assert "tests/test_private_kb_read_scoping.py" in helper_affected
        assert "tests/test_no_kb_text_without_a_read_grant.py" in helper_affected
        assert "tests/test_writes_land_in_the_users_worktree.py" in helper_affected

        # Editing one wide file imported by another selects both.
        yaml_affected = wide_surface.affected_wide_files(
            ["tests/test_a_kb_yaml_that_does_not_load.py"], REPO
        )
        assert "tests/test_a_kb_yaml_that_does_not_load.py" in yaml_affected
        assert "tests/test_a_kb_yaml_answers_the_same_everywhere.py" in yaml_affected

    @pytest.mark.control(
        reason=(
            "no test file wrote @pytest.mark.wide at base; this guard prevents "
            "future hand-marking once the marker exists"
        )
    )
    def test_no_test_file_writes_wide_marker_by_hand(self):
        offenders: list[str] = []
        roots = [REPO / "tests", *(REPO / "extensions").glob("*/tests")]
        for root in roots:
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*.py")):
                rel = path.relative_to(REPO).as_posix()
                if rel in {"tests/wide_surface.py", "tests/test_wide_surface.py"}:
                    continue
                if _HAND_MARK_RE.search(path.read_text(encoding="utf-8")):
                    offenders.append(rel)
        assert not offenders, (
            f"Do not write @pytest.mark.wide by hand; list files in tests/wide_surface.py: {offenders}"
        )


class TestWideMarkerRegistrationAndCollection:
    """Markers registered in pyproject.toml and applied solely by root conftest.py."""

    def test_pyproject_registers_wide_and_wide_selected_markers(self):
        text = PYPROJECT_PATH.read_text(encoding="utf-8")
        assert '"wide:' in text, "pyproject.toml must register the `wide` marker"
        assert '"wide_selected:' in text, "pyproject.toml must register the `wide_selected` marker"

    @pytest.mark.control(
        reason=(
            "regression guard: TOOLING_TESTS never contained test_wide_surface.py at base, "
            "so this passes before and after"
        )
    )
    def test_wide_surface_self_checks_are_not_deselected_as_tooling(self):
        assert not tooling_surface.is_tooling(
            "tests/test_wide_surface.py::TestWideSurfaceMap::test_every_wide_file_exists_and_is_unique"
        )

    @pytest.mark.control(
        reason=(
            "tests/tooling_surface.py and tests/pins_surface.py are test-side so verify-red "
            "overlays them on base; ci.yml filter wiring is checked in TestWideCIWiring"
        )
    )
    def test_wide_surface_is_registered_in_tooling_paths_and_pins(self):
        assert "tests/wide_surface.py" in tooling_surface.TOOLING_PATHS
        assert "tests/test_wide_surface.py" in pins_surface.SOURCE_READING.paths

    def _collect(self, expr: str, *files: str, wide_include: str = "") -> list[str]:
        env = {**os.environ, "HF_HUB_OFFLINE": "1"}
        if wide_include:
            env[wide_surface.WIDE_INCLUDE_ENV] = wide_include
        else:
            env.pop(wide_surface.WIDE_INCLUDE_ENV, None)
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
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        # pytest exits 5 when -m deselects every collected test.
        assert proc.returncode in (0, 5), proc.stdout + proc.stderr
        return [line.strip() for line in proc.stdout.splitlines() if "::" in line]

    def test_pr_expression_deselects_wide_keeps_pins_and_re_includes_selected(self):
        # 1. Pure wide file (`tests/test_mcp_setup_reads_back.py`) + mixed pin/wide file
        # (`tests/test_network_calls_borrow_nothing.py`).
        pure_wide = "tests/test_mcp_setup_reads_back.py"
        mixed_file = "tests/test_network_calls_borrow_nothing.py"
        base_expr = "not slow and not e2e and not experimental"
        pr_deselect = f"not ({wide_surface.WIDE_PR_DESELECT})"

        # Full run (merge_group / dev push): both files collect everything.
        full_ids = self._collect(base_expr, pure_wide, mixed_file)
        expected_pins = {
            nid
            for nid in full_ids
            if nid.startswith(mixed_file + "::") and pins_surface.is_pin(nid)
        }
        assert expected_pins
        assert any(nid.startswith(pure_wide + "::") for nid in full_ids)
        assert any(
            nid.startswith(mixed_file + "::") and not pins_surface.is_pin(nid) for nid in full_ids
        )

        # Ordinary PR (wide deselected, nothing in PYRITE_WIDE_INCLUDE):
        # pure wide file collects 0; mixed file keeps ONLY its pins tests.
        pr_collect = self._collect(f"{base_expr} and {pr_deselect}", pure_wide, mixed_file)
        pr_pins = self._collect(f"{base_expr} and pins and {pr_deselect}", pure_wide, mixed_file)
        pr_test = self._collect(
            f"{base_expr} and not pins and {pr_deselect}", pure_wide, mixed_file
        )
        assert not any(nid.startswith(pure_wide + "::") for nid in pr_collect)
        assert set(pr_pins) == expected_pins
        assert pr_test == []
        assert set(pr_pins) | set(pr_test) == set(pr_collect)
        assert not (set(pr_pins) & set(pr_test))

        # PR that edited `pure_wide` (passed via PYRITE_WIDE_INCLUDE):
        # `pure_wide` runs in `test`; `mixed_file`'s non-pin walks remain deselected.
        inc_test = self._collect(
            f"{base_expr} and not pins and {pr_deselect}",
            pure_wide,
            mixed_file,
            wide_include=pure_wide,
        )
        assert any(nid.startswith(pure_wide + "::") for nid in inc_test)
        assert not any(nid.startswith(mixed_file + "::") for nid in inc_test)


class TestWideCIWiring:
    """Acceptance 2, 4, 5 (#2114): per-event selection in ci.yml and exact union."""

    def _run_select_wide(
        self,
        ci: dict,
        *,
        event: str,
        infra: str,
        changed_files: list[str] | None,
        tmp_path: Path,
        gh_exit: int = 0,
    ) -> tuple[str, str]:
        steps = ci["jobs"]["changes"]["steps"]
        (step,) = [s for s in steps if s.get("id") == "select_wide"]
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(exist_ok=True)
        fake_gh = bin_dir / "gh"
        payload = "\n".join(changed_files or [])
        fake_gh.write_text(
            f"#!/bin/sh\nif [ {gh_exit} -ne 0 ]; then exit {gh_exit}; fi\n"
            f"cat <<'EOF'\n{payload}\nEOF\n",
            encoding="utf-8",
        )
        fake_gh.chmod(fake_gh.stat().st_mode | stat.S_IXUSR)
        out = tmp_path / "github_output"
        out.write_text("", encoding="utf-8")
        env = {
            "EVENT": event,
            "INFRA": infra,
            "PR_NUMBER": "42",
            "GITHUB_REPOSITORY": "pyrite-wiki/pyrite",
            "GH_TOKEN": "dummy",
            "GITHUB_OUTPUT": str(out),
            "PATH": f"{bin_dir}:{Path(sys.executable).parent}:/usr/bin:/bin",
        }
        subprocess.run(
            ["bash", "-euo", "pipefail", "-c", step["run"]],
            cwd=REPO,
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        kv = dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)
        return kv["wide_deselect"], kv["wide_include"]

    @pytest.mark.parametrize(
        ("event", "infra", "changed", "gh_exit", "want_deselect", "want_include"),
        [
            (
                "pull_request",
                "false",
                ["pyrite/cli/init_command.py"],
                0,
                wide_surface.WIDE_PR_DESELECT,
                "",
            ),
            (
                "pull_request",
                "false",
                ["tests/test_cli_outcome.py"],
                0,
                wide_surface.WIDE_PR_DESELECT,
                "tests/test_cli_outcome.py",
            ),
            (
                "pull_request",
                "false",
                ["tests/auth_seed.py"],
                0,
                wide_surface.WIDE_PR_DESELECT,
                "tests/test_no_kb_text_without_a_read_grant.py,"
                "tests/test_private_kb_read_scoping.py,"
                "tests/test_writes_land_in_the_users_worktree.py",
            ),
            # Fail closed when gh api cannot list PR files.
            ("pull_request", "false", [], 1, "", ""),
            # Infra PRs run all wide tests.
            ("pull_request", "true", ["conftest.py"], 0, "", ""),
            # Merge queue (even with infra=false), dev pushes, and manual dispatches run all wide tests.
            ("merge_group", "false", [], 0, "", ""),
            ("merge_group", "true", [], 0, "", ""),
            ("push", "false", [], 0, "", ""),
            ("workflow_dispatch", "false", [], 0, "", ""),
        ],
    )
    def test_select_wide_per_event(
        self,
        _ci_workflow,
        event,
        infra,
        changed,
        gh_exit,
        want_deselect,
        want_include,
        tmp_path,
    ):
        deselect, include = self._run_select_wide(
            _ci_workflow,
            event=event,
            infra=infra,
            changed_files=changed,
            tmp_path=tmp_path,
            gh_exit=gh_exit,
        )
        assert deselect == want_deselect
        assert include == want_include

    def test_collect_pins_and_test_all_apply_wide_selection(self, _ci_workflow):
        jobs = _ci_workflow["jobs"]
        outputs = jobs["changes"]["outputs"]
        assert outputs["wide_deselect"] == "${{ steps.select_wide.outputs.wide_deselect || '' }}"
        assert outputs["wide_include"] == "${{ steps.select_wide.outputs.wide_include || '' }}"

        for job_name, step_name in (
            ("collect", "Count the selection"),
            ("pins", "Run pins tests"),
            ("test", "Run tests"),
        ):
            (step,) = [s for s in jobs[job_name]["steps"] if s.get("name") == step_name]
            assert step["env"]["WIDE_DESELECT"] == "${{ needs.changes.outputs.wide_deselect }}"
            assert step["env"]["PYRITE_WIDE_INCLUDE"] == "${{ needs.changes.outputs.wide_include }}"
            assert (
                'if [ -n "$WIDE_DESELECT" ]; then marks="$marks and not ($WIDE_DESELECT)"; fi'
                in (step["run"])
            )

        (cost_step,) = [
            s
            for s in jobs["shard-report"]["steps"]
            if s.get("name") == "PR test cost vs dev base (advisory)"
        ]
        assert cost_step["env"]["WIDE_DESELECT"] == "${{ needs.changes.outputs.wide_deselect }}"
        assert cost_step["env"]["WIDE_INCLUDE"] == "${{ needs.changes.outputs.wide_include }}"
        assert "--exclude-wide" in cost_step["run"]
        assert "--wide-include" in cost_step["run"]

    def test_wide_surface_is_tooling_not_infra(self, _ci_workflow):
        (flt,) = [s for s in _ci_workflow["jobs"]["changes"]["steps"] if s.get("id") == "filter"]
        filters = yaml.safe_load(flt["with"]["filters"])
        # #2736: a map of tests to tiers runs a PR on one interpreter.
        assert "tests/wide_surface.py" not in filters["infra"]
        assert "tests/wide_surface.py" in filters["tooling"]

    def test_docs_name_wide_tier_and_where_it_gates(self):
        contrib = CONTRIBUTING_PATH.read_text(encoding="utf-8")
        assert "tests/wide_surface.py" in contrib
        assert "No pull request merges until the full backend suite" in contrib or (
            "no pull request merges until the full backend suite" in contrib
        )
        assert "bypasses the queue" in contrib
        assert "CI runs the full suite on the PR" not in contrib
        adr = ADR_0032_PATH.read_text(encoding="utf-8")
        assert "#2114" in adr
        assert "tests/wide_surface.py" in adr
