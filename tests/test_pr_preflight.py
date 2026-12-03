"""`scripts/pr-preflight`: the mechanical PR checks, run before a push.

Medium tests: a real temporary git repository with a base branch and a feature
branch, and the script's own `Diff`, so the changed-file and added-line logic
runs against git, not a stand-in. The expected findings are written by hand
from what Python 3.11 lacks, not derived from the script's tables.
"""

import importlib.machinery
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "pr-preflight"


@pytest.fixture(scope="module")
def pf():
    loader = importlib.machinery.SourceFileLoader("pr_preflight", str(SCRIPT))
    spec = importlib.util.spec_from_loader("pr_preflight", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture
def ruff():
    path = REPO / ".venv" / "bin" / "ruff"
    found = str(path) if path.exists() else shutil.which("ruff")
    if not found:
        pytest.skip("ruff not installed")
    return [found]


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, timeout=60)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "README.md").write_text("base\n")
    (tmp_path / "pyrite").mkdir()
    (tmp_path / "pyrite" / "old.py").write_text("import shutil\n\nshutil.rmtree('x', onexc=None)\n")
    _git(tmp_path, "add", "README.md", "pyrite/old.py")
    _git(tmp_path, "commit", "-m", "base")
    _git(tmp_path, "checkout", "-b", "feature")
    return tmp_path


def _commit(repo, path, text):
    full = repo / path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(text)
    _git(repo, "add", path)
    _git(repo, "commit", "-m", f"add {path}")


class TestLint:
    def test_unformatted_file_fails_with_the_fix_command(self, pf, repo, ruff, monkeypatch):
        monkeypatch.setattr(pf, "_ruff_cmd", lambda _repo: ruff)
        _commit(repo, "tests/test_x.py", "x=1\n")
        result = pf.check_lint(pf.Diff(repo, "main"))
        assert result.status == "FAIL"
        assert any(line.startswith("fix: ") and "ruff format" in line for line in result.lines)

    def test_clean_file_passes(self, pf, repo, ruff, monkeypatch):
        monkeypatch.setattr(pf, "_ruff_cmd", lambda _repo: ruff)
        _commit(repo, "tests/test_x.py", "x = 1\n")
        assert pf.check_lint(pf.Diff(repo, "main")).status == "ok"

    def test_unchanged_unformatted_file_is_not_this_prs_problem(self, pf, repo, ruff, monkeypatch):
        monkeypatch.setattr(pf, "_ruff_cmd", lambda _repo: ruff)
        _commit(repo, "docs/note.md", "text\n")
        assert pf.check_lint(pf.Diff(repo, "main")).status == "skip"


class TestChangelog:
    def test_shipped_code_without_fragment_warns_and_does_not_fail(self, pf, repo):
        _commit(repo, "pyrite/new.py", "x = 1\n")
        result = pf.check_changelog(pf.Diff(repo, "main"), changelog_none=False)
        assert result.status == "warn"
        assert any("changelog.d/<slug>.<section>.md" in line for line in result.lines)

    def test_fragment_satisfies_it(self, pf, repo):
        _commit(repo, "pyrite/new.py", "x = 1\n")
        fragment = "entry.added.md"  # not a literal path: see test_changelog_fragments.py
        _commit(repo, f"changelog.d/{fragment}", "- new\n")
        assert pf.check_changelog(pf.Diff(repo, "main"), False).status == "ok"

    def test_readme_in_changelog_dir_is_not_a_fragment(self, pf, repo):
        _commit(repo, "pyrite/new.py", "x = 1\n")
        _commit(repo, "changelog.d/README.md", "docs\n")
        assert pf.check_changelog(pf.Diff(repo, "main"), False).status == "warn"

    def test_opt_out_and_non_shipped_changes_are_silent(self, pf, repo):
        _commit(repo, "pyrite/new.py", "x = 1\n")
        assert pf.check_changelog(pf.Diff(repo, "main"), True).status == "skip"
        _git(repo, "reset", "--hard", "main")
        _commit(repo, "tests/test_y.py", "x = 1\n")
        assert pf.check_changelog(pf.Diff(repo, "main"), False).status == "skip"


class TestGoldens:
    def test_skipped_when_no_input_changed(self, pf, repo):
        _commit(repo, "docs/note.md", "text\n")
        assert pf.check_goldens(pf.Diff(repo, "main")).status == "skip"

    def test_failure_prints_the_regenerate_commands(self, pf, repo):
        # The temp repo has no golden tests, so pytest collects nothing and
        # exits non-zero: the failure path, with CONTRIBUTING's commands.
        _commit(repo, "pyrite/new.py", "x = 1\n")
        result = pf.check_goldens(pf.Diff(repo, "main"))
        assert result.status == "FAIL"
        fixes = [line for line in result.lines if line.startswith("fix: ")]
        assert any("tests/characterization/" in f for f in fixes)
        assert any("test_mcp_schema_snapshots.py" in f for f in fixes)


class TestMinPython:
    @pytest.mark.parametrize(
        "source",
        [
            "type Alias = int\n",
            "def f[T](x: T) -> T:\n    return x\n",
            "class C[T]:\n    pass\n",
            "import shutil\nshutil.rmtree('x', onexc=print)\n",
            "from typing import override\n",
            "from itertools import batched\n",
            "import tempfile\ntempfile.TemporaryDirectory(delete=False)\n",
            "from pathlib import Path\nPath('.').glob('*', case_sensitive=False)\n",
        ],
    )
    def test_flags_what_3_11_lacks(self, pf, source):
        assert pf.min_python_findings(source), source

    @pytest.mark.parametrize(
        "source",
        [
            "import shutil\nshutil.rmtree('x', onerror=print)\n",
            "from typing import Self\n",
            "import tempfile\ntempfile.TemporaryDirectory(prefix='x')\n",
            "import shutil\nshutil.rmtree('x', onexc=print)  # preflight: py311-ok\n",
        ],
    )
    def test_leaves_3_11_code_alone(self, pf, source):
        assert pf.min_python_findings(source) == []

    def test_only_lines_this_branch_added_are_reported(self, pf, repo):
        # pyrite/old.py already uses onexc= on the base; that is not this PR's.
        old = repo / "pyrite" / "old.py"
        _commit(repo, "pyrite/old.py", old.read_text() + "x = 1\n")
        assert pf.check_min_python(pf.Diff(repo, "main")).status == "ok"
        _commit(repo, "pyrite/new.py", "import shutil\n\nshutil.rmtree('x', onexc=None)\n")
        result = pf.check_min_python(pf.Diff(repo, "main"))
        assert result.status == "FAIL"
        assert result.lines[0].startswith("pyrite/new.py:3:")


def test_cli_exits_nonzero_and_names_the_fix(repo):
    _commit(repo, "pyrite/new.py", "def f[T](x):\n    return x\n")
    run = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), "--base", "main"],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert run.returncode == 1
    assert "[FAIL] min-python" in run.stdout
    assert "fix:" in run.stdout
