"""scripts/check_shard_union.py and scripts/merge_test_durations.py (tests Q2)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


union = _load("check_shard_union")
durations = _load("merge_test_durations")


def _junit(path: Path, tests: list[tuple[str, str, float]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cases = "".join(f'<testcase classname="{c}" name="{n}" time="{t}"/>' for c, n, t in tests)
    path.write_text(f"<testsuites><testsuite>{cases}</testsuite></testsuites>")


def _tree(tmp_path: Path, shards: dict[int, list], collected: int | None, py="3.12") -> Path:
    for k, tests in shards.items():
        _junit(tmp_path / f"junit-test-{py}-{k}" / f"junit-test-{py}-{k}.xml", tests)
    if collected is not None:
        d = tmp_path / f"collected-{py}"
        d.mkdir()
        (d / f"collected-{py}.txt").write_text(f"{collected}\n")
    return tmp_path


A, B, C, D = ("t", "a", 1.0), ("t", "b", 1.0), ("t", "c", 1.0), ("t", "d", 1.0)


class TestCount:
    @pytest.mark.parametrize(
        ("text", "n"),
        [
            ("tests/a.py: 3\n8143/8200 tests collected (57 deselected) in 20.1s\n", 8143),
            ("172 tests collected in 0.05s\n", 172),
            ("1 test collected in 0.01s", 1),
        ],
    )
    def test_reads_the_collected_count(self, text, n):
        assert union.count_collected(text) == n

    def test_refuses_output_without_a_count(self):
        with pytest.raises(ValueError):
            union.count_collected("ERROR collecting")


class TestUnion:
    def test_a_clean_partition_passes(self, tmp_path):
        shards, collected = union.load(_tree(tmp_path, {1: [A, B], 2: [C], 3: [D]}, 4))
        assert union.check(shards, collected, 3) == []

    def test_a_test_in_two_shards_fails(self, tmp_path):
        shards, collected = union.load(_tree(tmp_path, {1: [A, B], 2: [B], 3: [C]}, 4))
        problems = union.check(shards, collected, 3)
        assert any("ran in shard 1 and shard 2" in p for p in problems)

    def test_a_dropped_test_fails(self, tmp_path):
        shards, collected = union.load(_tree(tmp_path, {1: [A], 2: [B], 3: [C]}, 4))
        assert any("shards ran 3 tests" in p for p in union.check(shards, collected, 3))

    def test_a_missing_shard_fails(self, tmp_path):
        shards, collected = union.load(_tree(tmp_path, {1: [A, B], 3: [C, D]}, 4))
        assert any("shard(s) [2]" in p for p in union.check(shards, collected, 3))

    def test_no_collection_count_fails(self, tmp_path):
        shards, collected = union.load(_tree(tmp_path, {1: [A], 2: [B], 3: [C]}, None))
        assert any("no unsplit collection" in p for p in union.check(shards, collected, 3))

    def test_an_interpreter_with_a_count_but_no_shard_reports_fails(self, tmp_path):
        tree = _tree(tmp_path, {1: [A], 2: [B], 3: [C]}, 3)
        d = tree / "collected-3.13"
        d.mkdir()
        (d / "collected-3.13.txt").write_text("3\n")
        shards, collected = union.load(tree)
        assert any(p.startswith("3.13:") for p in union.check(shards, collected, 3))

    def test_no_reports_at_all_fails(self):
        assert union.check({}, {}, 3)


class TestBalance:
    def test_a_lopsided_split_says_the_durations_are_stale(self, tmp_path):
        slow = [("t", str(i), 10.0) for i in range(5)]
        shards, _ = union.load(_tree(tmp_path, {1: slow, 2: [A], 3: [B]}, None))
        assert "stale" in union.balance(shards)

    def test_an_even_split_is_quiet(self, tmp_path):
        shards, _ = union.load(_tree(tmp_path, {1: [A], 2: [B], 3: [C]}, None))
        assert "stale" not in union.balance(shards)


class TestMergeDurations:
    def test_a_durations_file_lacking_a_test_still_places_it_in_one_group(self):
        from types import SimpleNamespace

        from pytest_split.algorithms import Algorithms

        items = [SimpleNamespace(nodeid=f"t::{i}") for i in range(7)]
        known = {f"t::{i}": 1.0 for i in range(5)}  # t::5 and t::6 are new
        groups = Algorithms.least_duration.value(splits=3, items=items, durations=known)
        placed = sorted(i.nodeid for g in groups for i in g.selected)
        assert placed == sorted(i.nodeid for i in items)

    def test_fresh_timings_from_each_shard_win_over_the_old_file(self):
        old = {"a": 1.0, "b": 1.0, "c": 1.0}
        s1 = {"a": 2.0, "b": 1.0, "c": 1.0}  # shard 1 ran `a`
        s2 = {"a": 1.0, "b": 3.0, "c": 1.0, "new": 0.5}  # shard 2 ran `b` and `new`
        assert durations.merge(old, [s1, s2]) == {"a": 2.0, "b": 3.0, "c": 1.0, "new": 0.5}

    def test_an_unreadable_old_file_is_an_empty_one(self, tmp_path):
        assert durations._load(tmp_path / "nope.json") == {}


class TestGzippedDurations:
    def test_round_trip_through_gzip(self, tmp_path):
        out = tmp_path / "d.gz"
        durations.write(out, {"a": 1.23456, "b": 2.0})
        assert durations._load(out) == {"a": 1.235, "b": 2.0}

    def test_a_corrupt_gzip_is_an_empty_file(self, tmp_path):
        bad = tmp_path / "d.gz"
        bad.write_bytes(b"not gzip")
        assert durations._load(bad) == {}

    def test_read_durations_is_gzip_aware(self, tmp_path):
        gz = tmp_path / "d.gz"
        durations.write(gz, {"a": 1.5})
        plain = tmp_path / "d.json"
        plain.write_text('{"a": 1.5}')
        assert durations.read_durations(gz) == durations.read_durations(plain) == {"a": 1.5}

    def test_read_durations_leaves_failure_handling_to_its_caller(self, tmp_path):
        with pytest.raises(OSError):
            durations.read_durations(tmp_path / "missing.json")


class TestCost:
    def test_cost_reports_added_removed_seconds_and_net_change(self, tmp_path):
        base_cases = [
            ("tests.test_a", "test_plain", 1.5),
            ("tests.test_a.TestCls", "test_method[one]", 2.0),
            ("extensions.social.tests.test_social", "test_removed[old]", 3.0),
        ]
        head_cases = [
            ("tests.test_a", "test_plain", 1.0),
            ("tests.test_a.TestCls", "test_method[one]", 2.0),
            ("tests.test_a.TestCls", "test_method[two]", 4.5),
            ("extensions.social.tests.test_social", "test_added[new]", 2.5),
        ]
        base_shards, _ = union.load(_tree(tmp_path / "base", {1: base_cases}, None))
        head_shards, _ = union.load(_tree(tmp_path / "head", {1: head_cases}, None))

        report = union.cost(head_shards, base_shards, base_label="run 12345 (abc1234)")
        assert "run 12345 (abc1234)" in report
        assert "+2" in report  # test_method[two] and test_added[new]
        assert "-1" in report  # test_removed[old]
        assert "+7.0s" in report or "7.0s" in report  # 4.5 + 2.5 added seconds
        assert "+3.5s" in report  # net: 10.0 - 6.5 = +3.5s
        assert "over 200" not in report.lower() or "none" in report.lower()

    def test_cost_counts_renamed_parameter_ids_as_removed_and_added_and_reports_pairs(
        self, tmp_path
    ):
        base_cases = [
            ("tests.test_p", "test_case[old-1]", 1.0),
            ("tests.test_p", "test_case[old-2]", 1.0),
        ]
        head_cases = [
            ("tests.test_p", "test_case[new-1]", 1.2),
            ("tests.test_p", "test_case[new-2]", 1.3),
        ]
        base_shards, _ = union.load(_tree(tmp_path / "base", {1: base_cases}, None))
        head_shards, _ = union.load(_tree(tmp_path / "head", {1: head_cases}, None))

        report = union.cost(head_shards, base_shards)
        assert "+2" in report
        assert "-2" in report
        assert "renamed" in report.lower()
        assert "2" in report

    def test_cost_flags_functions_over_200_ids_added_or_grown_for_core_and_extensions(
        self, tmp_path
    ):
        def _many(cls: str, fn: str, count: int, sec: float = 0.1):
            return [(cls, f"{fn}[p{i}]", sec) for i in range(count)]

        base_cases = [
            *_many("tests.test_big", "test_grown", 190),
            *_many("tests.test_big", "test_already_big_grown", 205),
            *_many("tests.test_big", "test_unchanged_big", 205),
            *_many("tests.test_big", "test_shrunk_big", 210),
        ]
        head_cases = [
            *_many("tests.test_big", "test_new_big", 201),
            *_many("tests.test_big", "test_grown", 210),
            *_many("tests.test_big", "test_already_big_grown", 206),
            *_many("tests.test_big", "test_unchanged_big", 205),
            *_many("tests.test_big", "test_shrunk_big", 205),
            *_many("extensions.social.tests.test_social", "test_ext_big", 202),
        ]
        base_shards, _ = union.load(_tree(tmp_path / "base", {1: base_cases}, None))
        head_shards, _ = union.load(_tree(tmp_path / "head", {1: head_cases}, None))

        report = union.cost(head_shards, base_shards)
        assert "tests.test_big::test_new_big" in report
        assert "tests.test_big::test_grown" in report
        assert "tests.test_big::test_already_big_grown" in report
        assert "extensions.social.tests.test_social::test_ext_big" in report
        assert "test_unchanged_big" not in report
        assert "test_shrunk_big" not in report

    def test_cost_with_missing_base_prints_pr_totals_only_and_never_fails(self, tmp_path, capsys):
        head_dir = _tree(tmp_path / "head", {1: [A, B], 2: [C]}, None)
        rc = union.main(["check_shard_union.py", "cost", str(head_dir)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "3" in out
        assert "3.0s" in out
        assert "no base" in out.lower() or "unavailable" in out.lower()

    def test_cost_falls_back_to_available_base_interpreter_with_note(self, tmp_path):
        base_shards, _ = union.load(_tree(tmp_path / "base", {1: [A]}, None, py="3.13"))
        head_shards, _ = union.load(_tree(tmp_path / "head", {1: [A, B]}, None, py="3.12"))

        report = union.cost(head_shards, base_shards, base_label="run 99")
        assert "3.12" in report and "3.13" in report
        assert "+1" in report


class TestFindBaseRun:
    def test_selects_most_recent_ancestor_run_with_junit_artifacts(self):
        runs = [
            {"id": 300, "head_sha": "future", "head_branch": "dev"},
            {"id": 200, "head_sha": "docs_only", "head_branch": "dev"},
            {"id": 150, "head_sha": "expired_sha", "head_branch": "dev"},
            {"id": 100, "head_sha": "good_sha", "head_branch": "dev"},
            {"id": 50, "head_sha": "older_sha", "head_branch": "dev"},
        ]
        ancestors = {"docs_only", "expired_sha", "good_sha", "older_sha"}
        artifacts = {
            200: [{"name": "kb-check", "expired": False}],
            150: [{"name": "junit-test-3.12-1", "expired": True}],
            100: [{"name": "junit-test-3.12-1", "expired": False}],
            50: [{"name": "junit-test-3.12-1", "expired": False}],
        }
        chosen = union.select_base_run(
            runs,
            is_ancestor=lambda sha: sha in ancestors,
            list_artifacts=lambda run_id: artifacts.get(run_id, []),
        )
        assert chosen == {"id": 100, "head_sha": "good_sha", "head_branch": "dev"}

    def test_returns_none_when_no_ancestor_run_has_non_expired_junit(self):
        runs = [{"id": 10, "head_sha": "sha1", "head_branch": "dev"}]
        chosen = union.select_base_run(
            runs,
            is_ancestor=lambda _sha: True,
            list_artifacts=lambda _run_id: [{"name": "junit-test-3.12-1", "expired": True}],
        )
        assert chosen is None


class TestCostWorkflowWiring:
    def test_shard_report_grants_actions_read_and_runs_advisory_cost_step(self):
        import yaml

        text = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        ci = yaml.safe_load(text)
        job = ci["jobs"]["shard-report"]
        assert job.get("permissions", {}).get("actions") == "read"
        assert job.get("permissions", {}).get("contents") == "read"

        step = next(
            (s for s in job["steps"] if "check_shard_union.py cost" in str(s.get("run", ""))),
            None,
        )
        assert step is not None, "shard-report has no `check_shard_union.py cost` step"
        assert step.get("continue-on-error") is True
        assert "pull_request" in str(step.get("if", ""))


class TestPinsUnion:
    """#2113: `pins` + 3 `test` shards partition the unsplit collection exactly."""

    def _tree_with_pins(
        self,
        tmp_path: Path,
        shards: dict[int, list],
        pins: list | None,
        collected: int | None,
        py: str = "3.12",
    ) -> Path:
        _tree(tmp_path, shards, collected, py=py)
        if pins is not None:
            _junit(tmp_path / f"junit-pins-{py}" / f"junit-pins-{py}.xml", pins)
        return tmp_path

    def test_clean_partition_of_pins_and_shards_passes(self, tmp_path, capsys):
        tree = self._tree_with_pins(tmp_path, {1: [A], 2: [B], 3: [C]}, [D], 4)
        rc = union.main(
            ["check_shard_union.py", "check", str(tree), "--shards", "3", "--with-pins"]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "1 pins + 3 shards" in out

    def test_duplicate_between_pins_and_shard_fails(self, tmp_path, capsys):
        tree = self._tree_with_pins(tmp_path, {1: [A, B], 2: [C], 3: [D]}, [B], 5)
        rc = union.main(
            ["check_shard_union.py", "check", str(tree), "--shards", "3", "--with-pins"]
        )
        out = capsys.readouterr().out
        assert rc == 1
        assert "ran in shard 1 and pins" in out

    def test_missing_pins_junit_fails_when_with_pins_is_required(self, tmp_path, capsys):
        tree = self._tree_with_pins(tmp_path, {1: [A], 2: [B], 3: [C]}, None, 3)
        rc = union.main(
            ["check_shard_union.py", "check", str(tree), "--shards", "3", "--with-pins"]
        )
        out = capsys.readouterr().out
        assert rc == 1
        assert "no pins junit" in out

    def test_dropped_test_across_pins_and_shards_fails(self, tmp_path, capsys):
        tree = self._tree_with_pins(tmp_path, {1: [A], 2: [B], 3: []}, [C], 4)
        rc = union.main(
            ["check_shard_union.py", "check", str(tree), "--shards", "3", "--with-pins"]
        )
        out = capsys.readouterr().out
        assert rc == 1
        assert "shards + pins ran 3 tests" in out

    def test_balance_includes_pins_row_without_distorting_shard_spread(self, tmp_path, capsys):
        tree = self._tree_with_pins(tmp_path, {1: [A], 2: [B], 3: [C]}, [("t", "p", 50.0)], None)
        rc = union.main(["check_shard_union.py", "balance", str(tree)])
        report = capsys.readouterr().out
        assert rc == 0
        assert "| pins | 1 | 50 |" in report
        assert "stale" not in report

    def test_cost_includes_pins_testcases_for_head_and_base(self, tmp_path, capsys):
        base_dir = self._tree_with_pins(tmp_path / "base", {1: [A, B]}, [C], None)
        head_dir = self._tree_with_pins(tmp_path / "head", {1: [A, B]}, [C, D], None)
        rc = union.main(["check_shard_union.py", "cost", str(head_dir), "--base", str(base_dir)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "+1 added, -0 removed" in out
        assert "total: 4" in out

    def test_cost_exclude_wide_omits_untouched_wide_from_base_and_keeps_included_and_pins(
        self, tmp_path, capsys
    ):
        # Base dev run has: ordinary test A, untouched wide test, edited wide test,
        # and a mixed wide file's behavioral walk (in shards) + static pin (in pins).
        untouched_wide = ("tests.test_cli_outcome", "test_walk", 50.0)
        edited_wide = ("tests.test_mcp_setup_reads_back", "test_setup", 20.0)
        edited_wide_new = ("tests.test_mcp_setup_reads_back", "test_setup_new", 5.0)
        mixed_walk = ("tests.test_network_calls_borrow_nothing", "test_walk_channel", 30.0)
        mixed_pin = ("tests.test_network_calls_borrow_nothing", "test_known_leaks_is_empty", 1.0)

        base_dir = self._tree_with_pins(
            tmp_path / "base",
            {1: [A, untouched_wide, edited_wide, mixed_walk]},
            [mixed_pin],
            None,
        )
        # Non-infra PR that edited test_mcp_setup_reads_back.py (adding 1 test):
        # untouched_wide and mixed_walk skipped; mixed_pin still ran in pins.
        head_dir = self._tree_with_pins(
            tmp_path / "head",
            {1: [A, edited_wide, edited_wide_new]},
            [mixed_pin],
            None,
        )
        rc = union.main(
            [
                "check_shard_union.py",
                "cost",
                str(head_dir),
                "--base",
                str(base_dir),
                "--exclude-wide",
                "--wide-include",
                "tests/test_mcp_setup_reads_back.py",
            ]
        )
        assert rc == 0
        out = capsys.readouterr().out
        # Only the 1 real added test in the edited wide file; 0 false removals.
        assert "+1 added, -0 removed" in out
        assert "Wide tier excluded from base:" in out
        assert "2 untouched wide test id(s) (80.0s)" in out
