"""Protected-tests list and `pins` layer stay complete, real, and wired (#2120, #2113).

``tests/pins_surface.py`` is the single list of protected tests and baseline
files (guards, ratchet tables, goldens/schema snapshots, and source-reading
contract tests), with the edit each kind allows. Root ``conftest.py`` applies
``@pytest.mark.pins`` from the same list. These tests pin:

- every listed file or directory actually exists in the repository;
- every ``@pytest.mark.guard`` file is listed under ``guards``;
- every path registered in ``scripts/check_ratchets_only_shrink.py`` is listed
  under ``ratchet_tables``;
- every characterization golden test and MCP schema snapshot test is listed
  under ``goldens``;
- no test writes ``@pytest.mark.pins`` by hand (only root ``conftest.py`` applies it);
- pytest collection applies ``pins`` from ``tests/pins_surface.py`` and every
  pattern in ``all_test_patterns()`` matches at least one collected test;
- CI's ``pins`` job, ``test`` shards (``not pins``), ``shard-report --with-pins``,
  ``gate``, and ``changes.filter.infra`` stay wired together;
- ``AGENTS.md``, ``.claude/skills/pyrite-dev/SKILL.md``, ``CONTRIBUTING.md``,
  and ``.github/CODEOWNERS`` name ``tests/pins_surface.py``.
"""

from __future__ import annotations

import ast
import fnmatch
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests import pins_surface, tooling_surface

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import check_ratchets_only_shrink as crs  # noqa: E402

TEST_SIDE = pytest.mark.control(
    reason=(
        "tests/pins_surface.py is test-side, so verify-red overlays it on the base "
        "where the list already matches the repository tree"
    )
)


def _files_with_guard_marker() -> set[str]:
    """Every test file carrying `@pytest.mark.guard` (AST-scanned, no imports)."""
    found: set[str] = set()
    for base in (REPO / "tests", *(REPO / "extensions").glob("*/tests")):
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("test_*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr == "guard"
                    and isinstance(node.value, ast.Attribute)
                    and node.value.attr == "mark"
                ):
                    found.add(path.relative_to(REPO).as_posix())
                    break
    return found


class TestPinsSurfaceList:
    @TEST_SIDE
    def test_every_listed_path_exists(self):
        missing = pins_surface.missing_paths(REPO)
        assert not missing, (
            "tests/pins_surface.py lists paths that no longer exist -- "
            "update the list if a file was renamed or removed:\n  "
            + "\n  ".join(f"{kind}: {entry}" for kind, entry in missing)
        )

    @TEST_SIDE
    def test_every_kind_has_rule_and_no_duplicates_within_a_kind(self):
        assert {k.name for k in pins_surface.KINDS} == {
            "guards",
            "ratchet_tables",
            "goldens",
            "source_reading",
        }
        for kind in pins_surface.KINDS:
            assert kind.rule.strip(), f"{kind.name} must state what edits it allows"
            assert kind.paths, f"{kind.name} must list at least one test path"
            all_entries = (*kind.paths, *kind.data_paths)
            assert len(all_entries) == len(set(all_entries)), (
                f"duplicate entry in {kind.name}: {all_entries}"
            )

    @TEST_SIDE
    def test_every_guard_file_is_listed_under_guards(self):
        live_guards = _files_with_guard_marker()
        assert live_guards, "AST scan found no @pytest.mark.guard files"
        listed = {pins_surface.path_part(p) for p in pins_surface.GUARDS.paths}
        assert live_guards == listed, (
            "tests/pins_surface.py GUARDS drifted from live @pytest.mark.guard files:\n"
            f"  missing: {sorted(live_guards - listed)}\n"
            f"  stale:   {sorted(listed - live_guards)}"
        )
        assert "tests/test_production_wiring_guard.py" in listed

    @TEST_SIDE
    def test_every_registered_ratchet_is_listed_under_ratchet_tables(self):
        registered_paths = {path for path, _ in crs.REGISTRY}
        assert registered_paths, "scripts/check_ratchets_only_shrink.py REGISTRY is empty"
        listed = {
            pins_surface.path_part(p)
            for p in (*pins_surface.RATCHET_TABLES.paths, *pins_surface.RATCHET_TABLES.data_paths)
        }
        assert registered_paths <= listed, (
            "a path in scripts/check_ratchets_only_shrink.py REGISTRY is missing from "
            "tests/pins_surface.py RATCHET_TABLES:\n  "
            + "\n  ".join(sorted(registered_paths - listed))
        )
        assert "tests/production_wiring_baseline.txt" in pins_surface.RATCHET_TABLES.data_paths

    @TEST_SIDE
    def test_every_characterization_test_is_listed_under_goldens(self):
        char_tests = {
            p.relative_to(REPO).as_posix()
            for p in (REPO / "tests" / "characterization").rglob("test_*.py")
        }
        assert char_tests, "no characterization test files found under tests/characterization/"
        listed = {pins_surface.path_part(p) for p in pins_surface.GOLDENS.paths}
        assert char_tests <= listed, (
            "a characterization test is missing from tests/pins_surface.py GOLDENS:\n  "
            + "\n  ".join(sorted(char_tests - listed))
        )
        assert "tests/test_mcp_schema_snapshots.py" in listed

    @pytest.mark.control(reason="self-test of missing_paths helper on a synthetic tree")
    def test_missing_paths_reports_nonexistent_file_and_empty_glob(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "exists.py").write_text("", encoding="utf-8")
        synthetic = (
            pins_surface.PinKind(
                name="demo",
                title="Demo",
                rule="Do not weaken.",
                paths=(
                    "tests/exists.py",
                    "tests/gone.py",
                    "tests/gone.py::TestCase::*",
                    "tests/no_match_*.py",
                ),
                data_paths=("tests/missing_baseline.txt",),
            ),
        )
        assert pins_surface.missing_paths(tmp_path, synthetic) == [
            ("demo", "tests/gone.py"),
            ("demo", "tests/gone.py::TestCase::*"),
            ("demo", "tests/no_match_*.py"),
            ("demo", "tests/missing_baseline.txt"),
        ]


class TestProtectedListIsNamedInDocsAndCodeowners:
    """Acceptance 2 & 3 (#2120): AGENTS.md, pyrite-dev skill, CONTRIBUTING, and CODEOWNERS."""

    @pytest.mark.parametrize(
        "doc_path",
        [
            "AGENTS.md",
            ".claude/skills/pyrite-dev/SKILL.md",
            "CONTRIBUTING.md",
        ],
    )
    def test_guidance_doc_names_pins_surface(self, doc_path):
        text = (REPO / doc_path).read_text(encoding="utf-8")
        assert "tests/pins_surface.py" in text, (
            f"{doc_path} must name tests/pins_surface.py as the protected-tests list"
        )

    def test_codeowners_lists_pins_surface(self):
        lines = [
            line.split("#", 1)[0].strip()
            for line in (REPO / ".github" / "CODEOWNERS").read_text(encoding="utf-8").splitlines()
        ]
        assert any(
            line.startswith(("/tests/pins_surface.py", "tests/pins_surface.py")) for line in lines
        ), ".github/CODEOWNERS must include a rule for /tests/pins_surface.py"


def _collect_nodeids(*args: str) -> list[str]:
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
            *args,
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert proc.returncode in (0, 5), proc.stdout[-2000:] + "\n" + proc.stderr[-2000:]
    return [ln for ln in proc.stdout.splitlines() if "::" in ln]


class TestPinsMarkerAndCollection:
    """Acceptance 1 & 2 (#2113): marker is applied by conftest only, every pattern matches."""

    @TEST_SIDE
    def test_no_test_file_writes_pins_marker_by_hand(self):
        hand_marked: list[str] = []
        for base in (REPO / "tests", *(REPO / "extensions").glob("*/tests")):
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    if (
                        isinstance(node, ast.Attribute)
                        and node.attr == "pins"
                        and isinstance(node.value, ast.Attribute)
                        and node.value.attr == "mark"
                    ):
                        hand_marked.append(path.relative_to(REPO).as_posix())
                        break
        assert hand_marked == [], (
            "Never write `@pytest.mark.pins` by hand; add the test path or node id to "
            f"tests/pins_surface.py instead: {hand_marked}"
        )

    @pytest.mark.control(
        reason=(
            "regression guard against adding test_pins_surface.py to TOOLING_TESTS "
            "(already absent at base, so verify-red expects it to pass there)"
        )
    )
    def test_pins_surface_self_checks_are_not_deselected_as_tooling(self):
        # S1 (#2113): a PR that renames or deletes a pinned test touches tests/**
        # without touching a tooling path, so CI deselects `tooling and not guard`.
        # Keeping test_pins_surface.py out of TOOLING_TESTS ensures missing-path
        # and every-pattern-matches checks always run on every backend PR.
        assert not tooling_surface.is_tooling(
            "tests/test_pins_surface.py::test_every_pattern_matches_at_least_one_collected_pin_test"
        )

    def test_the_marker_is_applied_by_collection_including_mixed_files(self):
        # Full pin file, non-pin file, and mixed file (only ratchet node ids pinned).
        ids = set(
            _collect_nodeids(
                "-m",
                "pins",
                "tests/test_layer_boundaries.py",
                "tests/test_task.py",
                "tests/test_index_rows_have_one_shape.py",
            )
        )
        assert any(i.startswith("tests/test_layer_boundaries.py::") for i in ids)
        assert not any(i.startswith("tests/test_task.py::") for i in ids)
        mixed_ids = {i for i in ids if i.startswith("tests/test_index_rows_have_one_shape.py::")}
        assert mixed_ids == {
            "tests/test_index_rows_have_one_shape.py::test_every_storage_reader_of_entry_rows_returns_through_the_shaper",
            "tests/test_index_rows_have_one_shape.py::test_the_shaper_guard_fails_a_reader_that_returns_something_else",
            "tests/test_index_rows_have_one_shape.py::test_every_services_reader_of_entry_rows_is_listed_with_a_reason",
        }

    def test_every_pattern_matches_at_least_one_collected_pin_test(self):
        # Collect only the files referenced by pins_surface (fast, <10s) with `-m pins`
        # so we prove both conftest marker application and non-empty pattern match.
        target_files = sorted({pins_surface.path_part(p) for p in pins_surface.all_test_patterns()})
        collected = _collect_nodeids("-m", "pins", *target_files)
        assert collected, "no tests were collected under -m pins"
        unmatched = [
            pattern
            for pattern in pins_surface.all_test_patterns()
            if not any(pins_surface.matches(nid, pattern) for nid in collected)
        ]
        assert unmatched == [], (
            "tests/pins_surface.py pattern(s) matched zero collected `-m pins` tests:\n  "
            + "\n  ".join(unmatched)
        )


@pytest.fixture(scope="module")
def _ci_workflow() -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))


class TestPinsCIWiring:
    """Acceptance 3 & 4 (#2113): `pins` job in CI, exact partition with `test` shards, in `gate`."""

    def test_pins_job_is_gated_unsharded_and_runs_pins_marker(self, _ci_workflow):
        ci = _ci_workflow
        assert "pins" in ci["jobs"], "ci.yml must define a `pins` job"
        pins = ci["jobs"]["pins"]
        assert "pins" in ci["jobs"]["gate"]["needs"]
        assert "shard" not in pins["strategy"]["matrix"]
        assert (
            pins["strategy"]["matrix"]["python-version"]
            == ci["jobs"]["test"]["strategy"]["matrix"]["python-version"]
        )
        run = "\n".join(str(s.get("run", "")) for s in pins["steps"])
        assert f'marks="{pins_surface.PINS_MARKER_EXPR}"' in run
        assert "junit-pins-${{ matrix.python-version }}.xml" in run
        assert "check_import_cycles.py" in run
        assert "pyrite schema validate kb/" in run
        assert "check_fix_commit_has_tests.py" in run
        assert "check_ratchets_only_shrink.py" in run
        assert "check_changelog_fragment.py" in run
        # Runs on merge_group (backend output has merge_group fallback) and
        # uploads junit for 30 days even when red.
        assert "needs.changes.outputs.backend == 'true'" in str(pins["if"])
        (up,) = [
            s
            for s in pins["steps"]
            if str(s.get("uses", "")).startswith("actions/upload-artifact")
            and "junit" in str(s.get("with", {}).get("name", ""))
        ]
        assert up["with"]["retention-days"] == 30
        assert up["with"]["if-no-files-found"] == "ignore"
        assert "!cancelled()" in str(up["if"])

    def test_test_shards_deselect_pins_and_shard_report_checks_the_union(self, _ci_workflow):
        ci = _ci_workflow
        test_run = "\n".join(str(s.get("run", "")) for s in ci["jobs"]["test"]["steps"])
        assert 'marks="not slow and not e2e and not experimental and not pins"' in test_run
        report = ci["jobs"]["shard-report"]
        assert {"pins", "test", "collect"} <= set(report["needs"])
        downloads = [
            s.get("with", {}).get("pattern", "")
            for s in report["steps"]
            if str(s.get("uses", "")).startswith("actions/download-artifact")
        ]
        assert "junit-pins-*" in downloads
        check_step = next(
            s for s in report["steps"] if "check_shard_union.py check" in str(s.get("run", ""))
        )
        assert "--with-pins" in check_step["run"]

    def test_pins_surface_does_not_widen_the_matrix(self, _ci_workflow):
        ci = _ci_workflow
        filt = yaml.safe_load(
            next(s for s in ci["jobs"]["changes"]["steps"] if s.get("id") == "filter")["with"][
                "filters"
            ]
        )
        # #2736: a map of tests to tiers runs a PR on one interpreter.
        assert not any(
            fnmatch.fnmatch("tests/pins_surface.py", g.replace("**", "*")) for g in filt["infra"]
        )


def test_the_per_file_shortlist_changes_no_answer():
    """`is_pin` and `is_experimental` try only the patterns that fit a test's
    file (#2695). The answer is the one every pattern would give."""
    from tests import experimental_surface as experimental

    security = experimental.NEVER_EXPERIMENTAL
    surfaces = [p for s in experimental.EXPERIMENTAL for p in s.paths]
    pins = pins_surface.all_test_patterns()
    named = [p.replace("*", "x") for p in (*security, *surfaces, *pins)]
    for node in [form for n in named for form in (n, f"{n}::C::t[a::b]", f"{n}[z]", f"x/{n}")]:
        assert pins_surface.is_pin(node) == any(pins_surface.matches(node, p) for p in pins), node
        secure = any(experimental.matches(node, p) for p in security)
        assert experimental.is_security(node) == secure, node
        assert experimental.is_experimental(node) == (
            not secure and any(experimental.matches(node, p) for p in surfaces)
        ), node
