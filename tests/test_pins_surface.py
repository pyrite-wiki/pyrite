"""Protected-tests list stays complete, real, and named where agents look (#2120).

``tests/pins_surface.py`` is the single list of protected tests and baseline
files (guards, ratchet tables, goldens/schema snapshots, and source-reading
contract tests), with the edit each kind allows. These tests pin:

- every listed file or directory actually exists in the repository;
- every ``@pytest.mark.guard`` file is listed under ``guards``;
- every path registered in ``scripts/check_ratchets_only_shrink.py`` is listed
  under ``ratchet_tables``;
- every characterization golden test and MCP schema snapshot test is listed
  under ``goldens``;
- ``AGENTS.md``, ``.claude/skills/pyrite-dev/SKILL.md``, ``CONTRIBUTING.md``,
  and ``.github/CODEOWNERS`` name ``tests/pins_surface.py``.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from tests import pins_surface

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
