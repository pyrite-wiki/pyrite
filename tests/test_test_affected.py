"""Tests for scripts/test-affected: local test selection (#356).

Local runs are a fast feedback loop, not the gate -- CI on the PR runs the
full suite. So the selector may be lean, but it must never silently drop a
test that imports what the branch changed, and it must fall back to the full
suite when the branch touches something every test depends on (conftest,
pytest config, the hook config, CI).

Every case builds a tiny repo in tmp_path with the same shape as this one
(pyrite/, extensions/*/src, tests/, extensions/*/tests, scripts/) and asks
the selector about a changed-file list; the git tests make real commits.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.cli_help import plain

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "test-affected"


def _load():
    loader = importlib.machinery.SourceFileLoader("test_affected_script", str(SCRIPT))
    spec = importlib.util.spec_from_loader("test_affected_script", loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules["test_affected_script"] = module
    loader.exec_module(module)
    return module


ta = _load()


@pytest.fixture(autouse=True)
def _not_under_a_push(monkeypatch):
    # The pre-push hook runs this file with PRE_COMMIT_*_REF naming commits
    # of the real repository (and maybe PYRITE_PUSH_FULL); the CLI
    # subprocesses here must not inherit them.
    monkeypatch.delenv("PRE_COMMIT_FROM_REF", raising=False)
    monkeypatch.delenv("PRE_COMMIT_TO_REF", raising=False)
    monkeypatch.delenv("PYRITE_PUSH_FULL", raising=False)
    monkeypatch.delenv("PYRITE_PUSH_EXPERIMENTAL", raising=False)


def _write(root: Path, rel: str, text: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    files = {
        "pyrite/__init__.py": "",
        "pyrite/a.py": "from . import b\n\nTEMPLATE = 'page.html'\n",
        "pyrite/b.py": "def func():\n    return 1\n",
        "pyrite/c.py": "VALUE = 3\n",
        "pyrite/d.py": "def lazy():\n    from pyrite import c\n    return c\n",
        "pyrite/gone_user.py": "import pyrite.gone\n",
        "pyrite/templates/page.html": "<p></p>\n",
        "pyrite/pkg/__init__.py": "from .impl import Thing\nfrom .other import Other\n",
        "pyrite/pkg/impl.py": "class Thing:\n    pass\n",
        "pyrite/pkg/other.py": "class Other:\n    pass\n",
        "tests/test_pkg_reexport.py": "from pyrite.pkg import Thing\n",
        "tests/test_pkg_direct.py": "from pyrite.pkg.impl import Thing\n",
        "tests/test_pkg_other.py": "from pyrite.pkg import Other\n",
        "extensions/foo/src/pyrite_foo/__init__.py": "",
        "extensions/foo/src/pyrite_foo/plugin.py": "from pyrite.b import func\n",
        "extensions/foo/tests/test_foo.py": "from pyrite_foo.plugin import func\n",
        "scripts/tool.py": "print('tool')\n",
        "conftest.py": "",
        "pyproject.toml": "[project]\nname = 'x'\n",
        "tests/__init__.py": "",
        "tests/conftest.py": """
            import pytest

            from pyrite.c import VALUE


            def _helper():
                return VALUE


            @pytest.fixture
            def thing():
                return _helper()


            @pytest.fixture
            def other_thing(thing):
                return thing


            @pytest.fixture(autouse=True)
            def _auto():
                from pyrite import b
                yield b
        """,
        "tests/helpers.py": "from pyrite import b\n",
        "tests/test_a.py": "import pyrite.a\n\ndef test_a():\n    pass\n",
        "tests/test_b.py": "from pyrite import b\n\ndef test_b():\n    pass\n",
        "tests/test_c.py": "def test_c(thing):\n    assert thing\n",
        "tests/test_c2.py": "class TestC:\n    def test_c(self, other_thing):\n        pass\n",
        "tests/test_d.py": "import pyrite.d\n\ndef test_d():\n    pass\n",
        "tests/test_patch.py": (
            "from unittest.mock import patch\n\n"
            "def test_p():\n    with patch('pyrite.b.func'):\n        pass\n"
        ),
        "tests/test_helper_user.py": "from tests.helpers import b\n",
        "tests/test_tool.py": "from pathlib import Path\n\nTOOL = Path('scripts') / 'tool.py'\n",
        "tests/test_gone.py": "import pyrite.gone_user\n",
        "tests/test_unrelated.py": "def test_u():\n    pass\n",
        "tests/test_core.py": """
            import pytest

            @pytest.mark.core
            def test_smoke():
                pass

            def test_not_core():
                pass

            @pytest.mark.core
            class TestCoreClass:
                def test_x(self):
                    pass
        """,
        "tests/test_core_module.py": "import pytest\n\npytestmark = pytest.mark.core\n",
        "tests/test_core_bare_mark.py": (
            "from pytest import mark\n\n@mark.core\ndef test_bare():\n    pass\n"
        ),
        "tests/test_core_annotated.py": (
            "import pytest\n\npytestmark: list = [pytest.mark.core, pytest.mark.cli]\n"
        ),
        "tests/test_guards.py": """
            import pytest

            @pytest.mark.guard
            @pytest.mark.parametrize("p", ["a", "b"])
            def test_scan_per_file(p):
                pass

            def test_not_a_guard():
                pass

            class TestScans:
                @pytest.mark.guard
                def test_scan(self):
                    pass
        """,
        "extensions/foo/tests/test_ext.py": "def test_ext():\n    pass\n",
    }
    for rel, text in files.items():
        _write(tmp_path, rel, text)
    return tmp_path


def _select(repo: Path, *changed: str, **kw):
    kw.setdefault("affected", True)
    return ta.select(repo, list(changed), **kw)


class TestAffectedByImports:
    def test_direct_and_transitive_importers_are_selected(self, repo):
        sel = _select(repo, "pyrite/b.py")
        assert sel.full is None
        assert {
            "tests/test_a.py",  # pyrite.a imports b (relative import)
            "tests/test_b.py",
            "tests/test_patch.py",  # mock.patch target string
            "tests/test_helper_user.py",  # via a test helper module
            "extensions/foo/tests/test_foo.py",  # via an extension module
        } <= set(sel.files)
        assert "tests/test_unrelated.py" not in sel.files
        assert "tests/test_c.py" not in sel.files

    def test_function_level_imports_count(self, repo):
        sel = _select(repo, "pyrite/c.py")
        assert "tests/test_d.py" in sel.files

    def test_fixture_from_conftest_carries_its_imports(self, repo):
        sel = _select(repo, "pyrite/c.py")
        assert "tests/test_c.py" in sel.files
        # other_thing depends on thing, which depends on pyrite.c via a helper
        assert "tests/test_c2.py" in sel.files
        assert "tests/test_unrelated.py" not in sel.files

    def test_a_fixture_chain_across_conftests_carries_imports(self, repo):
        # tests/sub/conftest.py's sub_thing requests tests/conftest.py's
        # `thing`, which imports pyrite.c: the dependency crosses files.
        _write(repo, "tests/sub/__init__.py")
        _write(
            repo,
            "tests/sub/conftest.py",
            "import pytest\n\n@pytest.fixture\ndef sub_thing(thing):\n    return 1\n",
        )
        _write(repo, "tests/sub/test_sub.py", "def test_s(sub_thing):\n    pass\n")
        sel = _select(repo, "pyrite/c.py")
        assert "tests/sub/test_sub.py" in sel.files

    def test_autouse_fixture_imports_do_not_select_everything(self, repo):
        # _auto (autouse) imports pyrite.b and wraps every test; a test that
        # does not name it is not selected by it.
        sel = _select(repo, "pyrite/b.py")
        assert "tests/test_unrelated.py" not in sel.files
        assert "tests/test_c.py" not in sel.files

    def test_an_autouse_fixture_requested_by_name_is_attributed(self, repo):
        _write(repo, "tests/test_names_auto.py", "def test_x(_auto):\n    pass\n")
        sel = _select(repo, "pyrite/b.py")
        assert "tests/test_names_auto.py" in sel.files

    def test_usefixtures_counts_as_using_the_fixture(self, repo):
        _write(
            repo,
            "tests/test_usefixtures.py",
            "import pytest\n\n@pytest.mark.usefixtures('thing')\ndef test_x():\n    pass\n",
        )
        sel = _select(repo, "pyrite/c.py")
        assert "tests/test_usefixtures.py" in sel.files

    def test_a_file_that_does_not_parse_is_skipped_not_fatal(self, repo):
        _write(repo, "tests/test_broken.py", "def (:\n")
        _write(repo, "pyrite/broken.py", "import pyrite.b\nclass :\n")
        sel = _select(repo, "pyrite/b.py")
        assert "tests/test_b.py" in sel.files

    def test_content_trees_match_by_basename_not_directory(self, repo):
        # kb/backlog/x.md must not select every test that says "backlog".
        _write(repo, "tests/test_backlog_words.py", "KIND = 'backlog'\n")
        sel = _select(repo, "kb/backlog/some-item.md")
        assert "tests/test_backlog_words.py" not in sel.files

    def test_a_changed_test_file_is_not_matched_by_its_directory_name(self, repo):
        # tests/test_x.py must not select every test that says "tests"
        # (#362 evaluation: 109 extra files for a one-test PR).
        _write(repo, "tests/test_says_tests.py", "ROOT = 'tests'\n")
        sel = _select(repo, "tests/test_unrelated.py")
        assert "tests/test_says_tests.py" not in sel.files

    def test_an_unreferenced_script_is_not_matched_by_the_scripts_directory(self, repo):
        _write(repo, "scripts/lonely.py", "print('x')\n")
        _write(repo, "tests/test_says_scripts.py", "ROOT = 'scripts'\n")
        sel = _select(repo, "scripts/lonely.py")
        assert "tests/test_says_scripts.py" not in sel.files

    def test_other_trees_fall_back_to_the_directory_name(self, repo):
        _write(repo, "tests/test_fragments.py", "DIR = 'changelog.d'\n")
        sel = _select(repo, "changelog.d/some-change.fixed.md")
        assert "tests/test_fragments.py" in sel.files

    def test_changed_test_file_is_always_selected(self, repo):
        sel = _select(repo, "tests/test_unrelated.py")
        assert "tests/test_unrelated.py" in sel.files

    def test_deleted_module_selects_its_former_importers(self, repo):
        (repo / "pyrite" / "gone.py").unlink(missing_ok=True)  # never existed on disk
        sel = _select(repo, "pyrite/gone.py")
        assert "tests/test_gone.py" in sel.files

    def test_non_python_file_selects_modules_that_name_it(self, repo):
        sel = _select(repo, "pyrite/templates/page.html")
        assert "tests/test_a.py" in sel.files
        assert "tests/test_b.py" not in sel.files

    def test_an_extension_change_selects_tests_that_load_plugins(self, repo):
        # Core tests reach extensions through entry points, not imports.
        _write(repo, "tests/test_registry.py", "def test_r():\n    get_registry()\n")
        _write(repo, "tests/test_eps.py", "from importlib.metadata import entry_points\n")
        sel = _select(repo, "extensions/foo/src/pyrite_foo/plugin.py")
        assert {"tests/test_registry.py", "tests/test_eps.py"} <= set(sel.files)
        sel = _select(repo, "pyrite/c.py")
        assert "tests/test_registry.py" not in sel.files

    def test_an_extension_change_selects_tests_reaching_plugins_through_helper(self, repo):
        # Core tests reach extensions through helpers or conftest fixtures (#1886)
        _write(repo, "tests/helpers/world.py", "def make_world():\n    get_registry()\n")
        _write(
            repo,
            "tests/test_via_helper.py",
            "from tests.helpers.world import make_world\ndef test_w():\n    make_world()\n",
        )
        _write(
            repo,
            "tests/conftest.py",
            "import pytest\n@pytest.fixture\ndef plug():\n    PluginRegistry.set_context()\n",
        )
        _write(
            repo,
            "tests/test_via_fixture.py",
            "def test_f(plug):\n    pass\n",
        )
        sel = _select(repo, "extensions/foo/src/pyrite_foo/plugin.py")
        assert {"tests/test_via_helper.py", "tests/test_via_fixture.py"} <= set(sel.files)
        sel = _select(repo, "pyrite/c.py")
        assert "tests/test_via_helper.py" not in sel.files
        assert "tests/test_via_fixture.py" not in sel.files

    def test_a_name_matches_whole_words_only(self, repo):
        # "x.md" must not select a test that mentions "index.md"
        _write(repo, "tests/test_index.py", "NAME = 'index.md'\n")
        _write(repo, "tests/test_x.py", "NAME = 'docs/x.md'\n")
        sel = _select(repo, "docs/x.md")
        assert "tests/test_x.py" in sel.files
        assert "tests/test_index.py" not in sel.files

    def test_script_selects_tests_that_name_it(self, repo):
        sel = _select(repo, "scripts/tool.py")
        assert "tests/test_tool.py" in sel.files
        assert "tests/test_unrelated.py" not in sel.files

    def test_a_package_reexport_resolves_to_the_defining_module(self, repo):
        # pyrite/pkg/__init__.py re-exports Thing and Other. A test that uses
        # only Thing does not depend on other.py, though importing the
        # package executes both: an import-time break in other.py is caught
        # by other.py's own tests, a behaviour change only by its users.
        sel = _select(repo, "pyrite/pkg/other.py")
        assert "tests/test_pkg_other.py" in sel.files
        assert "tests/test_pkg_reexport.py" not in sel.files
        assert "tests/test_pkg_direct.py" not in sel.files
        sel = _select(repo, "pyrite/pkg/impl.py")
        assert {"tests/test_pkg_reexport.py", "tests/test_pkg_direct.py"} <= set(sel.files)
        assert "tests/test_pkg_other.py" not in sel.files

    def test_a_changed_package_init_selects_every_importer_of_the_package(self, repo):
        # Importing any submodule executes the package's __init__.
        sel = _select(repo, "pyrite/pkg/__init__.py")
        assert {
            "tests/test_pkg_reexport.py",
            "tests/test_pkg_direct.py",
            "tests/test_pkg_other.py",
        } <= set(sel.files)
        assert "tests/test_b.py" not in sel.files

    def test_explain_gives_the_import_chain(self, repo):
        sel = _select(repo, "pyrite/b.py")
        why = sel.files["tests/test_a.py"]
        assert "pyrite.a" in why and "pyrite/b.py" in why

    def test_docs_only_change_selects_only_core(self, repo):
        _write(repo, "docs/guide.md", "hello\n")
        sel = _select(repo, "docs/guide.md")
        assert sel.full is None
        assert sel.files == {}
        assert sel.core  # core always runs


class TestFullSuiteFallback:
    @pytest.mark.parametrize(
        "path",
        [
            "conftest.py",
            "tests/conftest.py",
            "pyproject.toml",
            "extensions/foo/pyproject.toml",
            "pytest.ini",
            "setup.cfg",
            "tests/fixtures/roundtrip/entry.md",
            "tox.ini",
        ],
    )
    def test_infrastructure_changes_take_the_reduced_set(self, repo, path):
        # #2166: the trigger never means the full suite locally; CI has it.
        # (#2112 moved .pre-commit-config.yaml and .github/workflows/ci.yml to
        # tooling selection, tested in TestBoundedDefault.)
        sel = _select(repo, path)
        assert sel.full is None
        assert sel.reduced is not None and path in sel.reduced

    def test_helper_imported_by_many_tests_takes_the_reduced_set(self, repo):
        sel = _select(repo, "tests/helpers.py", helper_threshold=1)
        assert sel.full is None
        assert sel.reduced is not None and "tests/helpers.py" in sel.reduced

    def test_helper_imported_by_few_tests_selects_its_importers(self, repo):
        sel = _select(repo, "tests/helpers.py", helper_threshold=5)
        assert sel.full is None
        assert "tests/test_helper_user.py" in sel.files


class TestCore:
    def test_core_node_ids_are_collected_statically(self, repo):
        sel = _select(repo, "docs/x.md")
        assert set(sel.core) == {
            "tests/test_core.py::test_smoke",
            "tests/test_core.py::TestCoreClass",
            "tests/test_core_module.py",
            "tests/test_core_bare_mark.py::test_bare",  # from pytest import mark
            "tests/test_core_annotated.py",  # pytestmark: list = [...]
        }

    def test_core_ids_inside_a_selected_file_are_not_run_twice(self, repo):
        sel = _select(repo, "tests/test_core.py")
        args = ta.pytest_args(sel, workers=4)
        assert "tests/test_core.py" in args
        assert not any(a.startswith("tests/test_core.py::") for a in args)


class TestGuards:
    """#1075: a guard scans test sources, so it runs whenever one changes."""

    GUARDS = {
        "tests/test_guards.py::test_scan_per_file",  # the whole function, not one case
        "tests/test_guards.py::TestScans::test_scan",
    }

    def test_a_changed_test_selects_the_guards(self, repo):
        sel = _select(repo, "tests/test_unrelated.py")
        assert set(sel.guards) == self.GUARDS

    def test_a_source_only_change_selects_no_guard(self, repo):
        assert _select(repo, "pyrite/b.py").guards == []

    def test_a_deleted_test_file_selects_the_guards(self, repo):
        assert set(_select(repo, "tests/test_deleted_long_ago.py").guards) == self.GUARDS

    def test_an_extension_test_change_selects_the_guards(self, repo):
        assert set(_select(repo, "extensions/foo/tests/test_ext.py").guards) == self.GUARDS

    def test_a_changed_non_test_helper_in_a_test_root_selects_the_guards(self, repo):
        assert set(_select(repo, "tests/helpers.py", helper_threshold=5).guards) == self.GUARDS

    def test_guards_are_run_and_listed(self, repo):
        args = ta.pytest_args(_select(repo, "tests/test_unrelated.py"), workers=4)
        assert self.GUARDS <= set(args)

    def test_a_guard_in_a_selected_file_is_not_run_twice(self, repo):
        args = ta.pytest_args(_select(repo, "tests/test_guards.py"), workers=4)
        assert "tests/test_guards.py" in args
        assert not any(a.startswith("tests/test_guards.py::") for a in args)

    def test_explain_says_why(self, repo):
        out = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--root",
                str(repo),
                "--explain",
                "--files",
                "tests/test_unrelated.py",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert "guard (a test path changed: tests/test_unrelated.py)" in out.stdout

    def test_list_names_the_guards_for_a_changed_test(self, repo):
        out = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--root",
                str(repo),
                "--list",
                "--files",
                "tests/test_unrelated.py",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert self.GUARDS <= set(out.stdout.split())


class TestThisRepositoryGuards:
    # The guards, pinned by file (#1075). A scan of test sources that loses its
    # mark silently stops running before a push; add a guard here on purpose.
    GUARDS_IN = {
        "tests/test_experimental_surface.py",
        "tests/test_tests_drive_the_surface_not_the_mock.py",
        "tests/test_test_rules.py",
        "tests/test_cli_help_assertions_are_plain.py",
        "tests/test_production_wiring_guard.py",
    }

    def test_the_acceptance_command_lists_the_guards(self):
        root = SCRIPT.parent.parent
        sel = ta.select(root, ["tests/test_llm_rubric_evaluator.py"])
        assert {g.split("::")[0] for g in sel.guards} >= self.GUARDS_IN

    def test_every_guard_file_is_in_the_contributing_table(self):
        root = SCRIPT.parent.parent
        table = (root / "CONTRIBUTING.md").read_text()
        guard_files = {g.split("::")[0] for g in ta.Graph(root).guards}
        assert guard_files == self.GUARDS_IN | {"tests/test_changelog_fragments.py"}
        missing = sorted(f for f in guard_files if f not in table)
        assert not missing, f"add a row to the Guards table in CONTRIBUTING.md: {missing}"

    def test_a_source_change_lists_none(self):
        root = SCRIPT.parent.parent
        assert ta.select(root, ["pyrite/storage/database.py"]).guards == []


class TestPytestArgs:
    def test_selected_run_uses_n_workers(self, repo):
        sel = _select(repo, "pyrite/b.py")
        args = ta.pytest_args(sel, workers=4)
        assert args[:2] == ["-n", "4"]
        assert "tests/test_b.py" in args
        assert "tests/test_core_module.py" in args

    def test_full_run_is_tests_and_extensions(self, repo):
        sel = ta.Selection(files={}, core=[], full="--full")
        args = ta.pytest_args(sel, workers=2)
        assert args[:2] == ["-n", "2"]
        assert "tests/" in args and "extensions/" in args
        assert not any(a.endswith(".py") for a in args)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    ).stdout


class TestChangedFiles:
    @pytest.fixture
    def git_repo(self, repo):
        _git(repo, "init", "-q", "-b", "dev")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "base")
        _git(repo, "checkout", "-qb", "feature/x")
        return repo

    def test_branch_commits_working_tree_and_untracked_files(self, git_repo):
        (git_repo / "pyrite" / "b.py").write_text("def func():\n    return 2\n")
        _git(git_repo, "commit", "-qam", "change b")
        (git_repo / "pyrite" / "c.py").write_text("VALUE = 4\n")  # unstaged
        _write(git_repo, "pyrite/new.py", "")  # untracked
        changed = ta.changed_files(git_repo, "dev")
        assert {"pyrite/b.py", "pyrite/c.py", "pyrite/new.py"} <= set(changed)

    def test_committed_only_ignores_the_working_tree(self, git_repo):
        (git_repo / "pyrite" / "b.py").write_text("def func():\n    return 2\n")
        _git(git_repo, "commit", "-qam", "change b")
        (git_repo / "pyrite" / "c.py").write_text("VALUE = 4\n")
        changed = ta.changed_files(git_repo, "dev", committed_only=True)
        assert changed == ["pyrite/b.py"]

    def test_diff_is_against_the_merge_base_not_the_base_tip(self, git_repo):
        (git_repo / "pyrite" / "b.py").write_text("def func():\n    return 2\n")
        _git(git_repo, "commit", "-qam", "change b")
        _git(git_repo, "checkout", "-q", "dev")
        (git_repo / "pyrite" / "c.py").write_text("VALUE = 9\n")
        _git(git_repo, "commit", "-qam", "dev moved on")
        _git(git_repo, "checkout", "-q", "feature/x")
        assert ta.changed_files(git_repo, "dev", committed_only=True) == ["pyrite/b.py"]

    def test_non_ascii_paths_are_not_quoted(self, git_repo):
        # Without -z, git prints "tests/test_caf\303\251.py" in quotes and
        # the path matches nothing.
        _write(git_repo, "tests/test_café.py", "def test_x():\n    pass\n")
        _git(git_repo, "add", ".")
        _git(git_repo, "commit", "-qm", "unicode")
        assert "tests/test_café.py" in ta.changed_files(git_repo, "dev", committed_only=True)
        assert "tests/test_café.py" in ta.changed_files(git_repo, "dev")

    def test_renames_report_both_paths(self, git_repo):
        _git(git_repo, "mv", "pyrite/c.py", "pyrite/c_new.py")
        _git(git_repo, "commit", "-qm", "rename")
        changed = ta.changed_files(git_repo, "dev", committed_only=True)
        assert {"pyrite/c.py", "pyrite/c_new.py"} <= set(changed)


class TestBaseFallback:
    def test_default_base_falls_back_to_local_dev_without_a_remote(self, repo):
        _git(repo, "init", "-q", "-b", "dev")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "base")
        _git(repo, "checkout", "-qb", "feature/x")
        (repo / "pyrite" / "b.py").write_text("def func():\n    return 2\n")
        _git(repo, "commit", "-qam", "change b")
        out = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--root",
                str(repo),
                "--list",
                "--affected",
                "--committed",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert out.returncode == 0, out.stderr
        assert "tests/test_b.py" in out.stdout.split()

    def test_missing_base_diff_hint_suggests_base_option(self, repo):
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "base")
        out = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--root",
                str(repo),
                "--list",
                "--base",
                "nonexistent/ref",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert out.returncode == 2
        assert "pass --base <REF>" in out.stderr


class TestPushedRange:
    """Under the pre-push hook, select from what is being pushed.

    pre-commit exports PRE_COMMIT_FROM_REF / PRE_COMMIT_TO_REF. The working
    tree is not what is pushed: an uncommitted edit, a committed change
    reverted in the tree, or a push of another branch all differ from it.
    """

    @pytest.fixture
    def pushed(self, repo):
        _git(repo, "init", "-q", "-b", "dev")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "base")
        base = _git(repo, "rev-parse", "HEAD").strip()
        _git(repo, "checkout", "-qb", "feature/x")
        (repo / "pyrite" / "b.py").write_text("def func():\n    return 2\n")
        _git(repo, "commit", "-qam", "change b")
        return repo, base, _git(repo, "rev-parse", "HEAD").strip()

    def _list(self, repo, **env):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(repo), "--list", "--affected"],
            capture_output=True,
            text=True,
            env={**os.environ, **env},
            timeout=120,
        )

    def test_selects_the_pushed_range_not_the_working_tree(self, pushed):
        repo, base, head = pushed
        (repo / "pyrite" / "b.py").write_text("def func():\n    return 1\n")  # reverted in tree
        (repo / "pyrite" / "c.py").write_text("VALUE = 4\n")  # not being pushed
        out = self._list(repo, PRE_COMMIT_FROM_REF=base, PRE_COMMIT_TO_REF=head)
        assert out.returncode == 0, out.stderr
        selected = out.stdout.split()
        assert "tests/test_b.py" in selected
        assert "tests/test_c.py" not in selected

    def test_a_branch_other_than_the_checked_out_one(self, pushed):
        repo, base, head = pushed
        _git(repo, "checkout", "-q", "dev")
        out = self._list(repo, PRE_COMMIT_FROM_REF=base, PRE_COMMIT_TO_REF=head)
        assert out.returncode == 0, out.stderr
        assert "tests/test_b.py" in out.stdout.split()

    def test_an_all_zero_from_ref_diffs_against_the_base(self, pushed):
        repo, _, head = pushed
        out = self._list(repo, PRE_COMMIT_FROM_REF="0" * 40, PRE_COMMIT_TO_REF=head)
        assert out.returncode == 0, out.stderr
        assert "tests/test_b.py" in out.stdout.split()


class TestNoBase:
    def test_a_missing_base_fails_closed_with_a_hint(self, repo):
        _git(repo, "init", "-q", "-b", "main")  # neither origin/dev nor dev
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "base")
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(repo), "--run", "--dry-run"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert out.returncode != 0
        assert "Traceback" not in out.stderr
        assert "fetch origin dev" in out.stderr and "PYRITE_PUSH_FULL=1" in out.stderr


class TestCLI:
    def _run(self, repo: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_list_prints_selected_paths(self, repo):
        out = self._run(repo, "--list", "--affected", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        lines = out.stdout.split()
        assert "tests/test_b.py" in lines
        assert "tests/test_unrelated.py" not in lines

    def test_explain_prints_reasons(self, repo):
        out = self._run(repo, "--explain", "--affected", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        assert "tests/test_a.py" in out.stdout and "pyrite.a" in out.stdout
        assert "core" in out.stdout

    def test_explain_names_the_fallback(self, repo):
        out = self._run(repo, "--explain", "--files", "tests/conftest.py")
        assert "reduced set" in out.stdout and "tests/conftest.py" in out.stdout

    def test_run_dry_run_shows_the_pytest_command_with_two_workers(self, repo):
        out = self._run(repo, "--run", "--dry-run", "--affected", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        assert "pytest -n 2" in out.stdout
        assert "tests/test_b.py" in out.stdout

    def test_run_uses_the_repository_venv_not_the_shebang_python(self, repo):
        # `scripts/test-affected --run` from a shell runs under whatever
        # `python3` the shebang finds, which may have no pytest (or another
        # checkout's). The worktree's .venv is the interpreter under test.
        venv_python = repo / ".venv" / "bin" / "python"
        _write(repo, ".venv/bin/python", "#!/bin/sh\n")
        venv_python.chmod(0o755)
        out = self._run(repo, "--run", "--dry-run", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        assert out.stdout.startswith(f"{venv_python} -m pytest"), out.stdout

    def test_workers_accept_auto(self, repo):
        # PYRITE_PUSH_WORKERS=auto must not turn into an argparse error that
        # blocks the push.
        out = self._run(repo, "--run", "--dry-run", "-n", "auto", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        assert "pytest -n auto " in out.stdout

    def test_workers_reject_nonsense(self, repo):
        out = self._run(repo, "--run", "--dry-run", "-n", "lots", "--files", "pyrite/b.py")
        assert out.returncode != 0
        assert "auto" in out.stderr

    def test_run_deselects_experimental_tests_by_default(self, repo):
        """#657: the pre-push hook runs the core; experimental tests do not
        block a push any more than they block a merge."""
        out = self._run(repo, "--run", "--dry-run", "--files", "pyrite/b.py")
        assert "-m 'not slow and not e2e and not experimental'" in out.stdout

    def test_run_says_how_many_experimental_tests_it_left_out(self, repo):
        """A change under extensions/ can select only experimental tests; the
        run must say so and how to run them, not pass quietly on nothing."""
        _write(
            repo,
            "tests/experimental_surface.py",
            "def is_experimental(nodeid):\n    return nodeid.startswith('tests/test_b.py')\n",
        )
        out = self._run(repo, "--run", "--dry-run", "--affected", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        assert "1 experimental test" in out.stderr and "1 file" in out.stderr
        assert "--experimental" in out.stderr

    def test_with_experimental_there_is_nothing_to_report(self, repo):
        _write(
            repo,
            "tests/experimental_surface.py",
            "def is_experimental(nodeid):\n    return True\n",
        )
        out = self._run(repo, "--run", "--dry-run", "--experimental", "--files", "pyrite/b.py")
        assert "experimental test" not in out.stderr

    def test_no_mapping_no_report(self, repo):
        out = self._run(repo, "--run", "--dry-run", "--files", "pyrite/b.py")
        assert out.returncode == 0 and "experimental test" not in out.stderr

    @pytest.mark.control(
        reason="with the variable, the base also runs everything: it never filtered"
    )
    @pytest.mark.parametrize("how", [("--experimental",), ()])
    def test_experimental_tests_are_one_flag_or_variable_away(self, repo, how, monkeypatch):
        if not how:
            monkeypatch.setenv("PYRITE_PUSH_EXPERIMENTAL", "1")
        out = self._run(repo, "--run", "--dry-run", "--affected", *how, "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        assert "not experimental" not in out.stdout
        assert "tests/test_b.py" in out.stdout

    def test_full_flag_forces_the_full_suite(self, repo):
        out = self._run(repo, "--run", "--dry-run", "--full", "-n", "3", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        assert "pytest -n 3 tests/ extensions/" in out.stdout


class TestReducedFallback:
    """#2166: the local check finishes or hands off to CI; it is never the
    full suite unless asked for."""

    def _run(self, repo: Path, *args: str, **env) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(repo), *args],
            capture_output=True,
            text=True,
            env={**os.environ, **env},
            timeout=120,
        )

    def test_own_conftest_change_runs_collection_core_and_selection(self, repo):
        out = self._run(
            repo, "--run", "--dry-run", "--affected", "--files", "tests/conftest.py", "pyrite/b.py"
        )
        assert out.returncode == 0, out.stderr
        commands = out.stdout.strip().splitlines()
        assert len(commands) == 2, out.stdout
        collect, run = commands
        assert (
            "--collect-only" in plain(collect) and "tests/" in collect and "extensions/" in collect
        )
        assert "--collect-only" not in plain(run)
        assert "tests/test_b.py" in run and "tests/test_core_module.py" in run
        assert "tests/ extensions/" not in run

    def test_the_left_to_ci_line_is_printed(self, repo):
        out = self._run(repo, "--run", "--dry-run", "--files", "tests/conftest.py")
        assert "left to CI" in out.stderr
        assert "tests/conftest.py" in out.stderr

    def test_push_full_env_still_selects_everything(self, repo):
        out = self._run(repo, "--run", "--dry-run", "--files", "pyrite/b.py", PYRITE_PUSH_FULL="1")
        assert out.returncode == 0, out.stderr
        assert "tests/ extensions/" in out.stdout
        assert "--collect-only" not in plain(out.stdout)
        assert "left to CI" not in out.stderr

    def test_a_plain_selection_prints_no_left_to_ci_line(self, repo):
        out = self._run(repo, "--run", "--dry-run", "--affected", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        assert "left to CI" not in out.stderr
        assert "--collect-only" not in plain(out.stdout)


class TestMergeFromDev:
    """A merge of dev into a branch is judged by the branch's own change."""

    @pytest.fixture
    def merged(self, repo):
        _git(repo, "init", "-q", "-b", "dev")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "base")
        _git(repo, "checkout", "-qb", "feature/x")
        (repo / "pyrite" / "b.py").write_text("def func():\n    return 2\n")
        _git(repo, "commit", "-qam", "own change")
        old_tip = _git(repo, "rev-parse", "HEAD").strip()
        _git(repo, "checkout", "-q", "dev")
        (repo / "tests" / "conftest.py").write_text(
            (repo / "tests" / "conftest.py").read_text() + "\n# dev changed this\n"
        )
        _git(repo, "commit", "-qam", "dev changes conftest")
        _git(repo, "checkout", "-q", "feature/x")
        _git(repo, "merge", "-q", "--no-edit", "dev")
        return repo, old_tip, _git(repo, "rev-parse", "HEAD").strip()

    def _hook_run(self, repo, from_ref, to_ref, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(repo), "--run", "--dry-run", *args],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "PRE_COMMIT_FROM_REF": from_ref,
                "PRE_COMMIT_TO_REF": to_ref,
            },
            timeout=120,
        )

    def test_conftest_that_came_from_dev_runs_no_full_suite(self, merged):
        repo, old_tip, tip = merged
        out = self._hook_run(repo, old_tip, tip)
        assert out.returncode == 0, out.stderr
        assert "--collect-only" not in plain(out.stdout)
        assert "tests/ extensions/" not in out.stdout
        assert "left to CI" not in out.stderr

    def test_conftest_changed_by_the_branch_itself_still_triggers(self, merged):
        repo, _, _ = merged
        conftest = repo / "tests" / "conftest.py"
        conftest.write_text(conftest.read_text() + "\n# branch edit\n")
        _git(repo, "commit", "-qam", "own conftest change")
        tip = _git(repo, "rev-parse", "HEAD").strip()
        out = self._hook_run(repo, _git(repo, "rev-parse", "HEAD~1").strip(), tip)
        assert "left to CI" in out.stderr


class TestThisRepository:
    """The real tree: the selector parses it and the core set exists."""

    def test_the_real_mapping_loads_and_counts(self):
        tests, files = ta.experimental_left_out(SCRIPT.parent.parent, ["extensions/social/tests"])
        assert tests > 0 and files == 1

    def test_selector_parses_the_repository(self):
        root = SCRIPT.parent.parent
        sel = ta.select(root, ["pyrite/storage/database.py"], affected=True)
        assert sel.full is None
        assert any(p.startswith("tests/") for p in sel.files)

    # The core set, pinned by surface (#356). Dropping a mark silently drops a
    # surface from every local run, so this list changes only on purpose.
    CORE = {
        # storage
        "tests/test_storage.py",
        "tests/test_storage_health_fields.py",
        "tests/test_storage_health_types.py",
        "tests/test_entry_lifecycle.py",
        # the KB service
        "tests/test_services.py::TestKBService",
        # authentication, including refusal and session verification
        "tests/test_auth_service.py::TestLogin::test_login_success",
        "tests/test_auth_service.py::TestLogin::test_login_wrong_password",
        "tests/test_auth_service.py::TestSessions::test_verify_session_valid",
        # auth / read scoping, and every entry point passing the policy (ADR-0037 §5)
        "tests/test_read_scoping_is_structural.py",
        "tests/test_every_entry_point_passes_the_policy.py",
        # the REST app factory
        "tests/test_api_state_isolation.py",
        "tests/test_rest_api.py::TestKBEndpoints",
        "tests/test_rest_api.py::TestEntryEndpoints",
        # MCP dispatch
        "tests/test_mcp_tool_dispatch_smoke.py",
        # the CLI entry point
        "tests/test_cli_commands.py::TestTyperListCommand",
        "tests/test_cli_commands.py::TestTyperGetCommand",
        "tests/test_cli_commands.py::TestTyperCreateCommand",
        "tests/test_cli_commands.py::test_index_sync_verify_finds_same_size_edit_with_restored_mtime",
        "tests/test_cli_commands.py::test_index_sync_verify_rejects_background_mode",
        "tests/test_cli_commands.py::TestTopLevelHelpAdvertisesOrient",
    }

    def test_core_set_is_exactly_the_named_surfaces(self):
        root = SCRIPT.parent.parent
        assert set(ta.select(root, []).core) == self.CORE


class TestBoundedDefault:
    """#2112: default selection is bounded (core + pins + changed tests);
    import-affected moves behind --affected; workflows select tooling."""

    def _run(self, repo: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=120,
        )

    @pytest.fixture
    def shaped_repo(self, repo: Path) -> Path:
        """Extend `repo` with a ratchet registry file, a tooling surface map,
        and a docs/kb file so all 9 commit shapes from #2112 can be tested."""
        _write(
            repo,
            "scripts/check_ratchets_only_shrink.py",
            """
            REGISTRY = [
                ("tests/test_ratchet_pin.py", "ALLOWLIST"),
                ("tests/some_baseline.txt", "some_baseline.txt"),
            ]
            """,
        )
        _write(repo, "tests/test_ratchet_pin.py", "ALLOWLIST = set()\ndef test_pin():\n    pass\n")
        _write(
            repo,
            "tests/tooling_surface.py",
            """
            TOOLING_TESTS = ("tests/test_ci_*.py", "tests/test_tooling_pin.py")
            """,
        )
        _write(repo, "tests/test_ci_triggers.py", "def test_ci():\n    pass\n")
        _write(repo, "tests/test_tooling_pin.py", "def test_tp():\n    pass\n")
        _write(repo, "docs/guide.md", "# Guide\n")
        _write(repo, "kb/note.md", "# Note\n")
        _write(repo, ".github/workflows/ci.yml", "name: CI\n")
        _write(repo, ".pre-commit-config.yaml", "repos: []\n")
        _write(
            repo,
            "extensions/foo/tests/test_foo.py",
            "from pyrite_foo.plugin import func\n\ndef test_foo():\n    assert func()\n",
        )
        _write(
            repo,
            "tests/test_tool.py",
            "from pathlib import Path\n\nTOOL = Path('scripts') / 'tool.py'\n\ndef test_tool():\n    pass\n",
        )
        return repo

    @pytest.mark.parametrize(
        ("shape", "changed", "must_include", "must_exclude", "expect_reduced", "expect_left"),
        [
            (
                "product_source",
                ["pyrite/b.py"],
                {"tests/test_ratchet_pin.py", "tests/test_guards.py::test_scan_per_file"},
                {"tests/test_b.py", "tests/test_a.py", "tests/test_unrelated.py"},
                False,
                True,
            ),
            (
                "docs_kb_only",
                ["docs/guide.md", "kb/note.md"],
                {"tests/test_ratchet_pin.py", "tests/test_guards.py::test_scan_per_file"},
                {"tests/test_b.py", "tests/test_unrelated.py"},
                False,
                False,
            ),
            (
                "test_helper_small",
                ["tests/helpers.py"],
                {"tests/test_helper_user.py", "tests/test_ratchet_pin.py"},
                {"tests/test_b.py", "tests/test_unrelated.py"},
                False,
                False,
            ),
            (
                "test_files_only",
                ["tests/test_unrelated.py"],
                {"tests/test_unrelated.py", "tests/test_ratchet_pin.py"},
                {"tests/test_b.py", "tests/test_a.py"},
                False,
                False,
            ),
            (
                "scripts",
                ["scripts/tool.py"],
                {"tests/test_ratchet_pin.py"},
                {"tests/test_b.py", "tests/test_unrelated.py"},
                False,
                True,
            ),
            (
                "conftest_or_pyproject",
                ["tests/conftest.py"],
                {"tests/test_ratchet_pin.py"},
                {"tests/test_b.py", "tests/test_unrelated.py"},
                True,
                False,
            ),
            (
                "workflow_config",
                [".github/workflows/ci.yml"],
                {"tests/test_ci_triggers.py", "tests/test_tooling_pin.py"},
                {"tests/test_b.py", "tests/test_unrelated.py"},
                False,
                False,
            ),
            (
                "hook_config",
                [".pre-commit-config.yaml"],
                {"tests/test_ci_triggers.py", "tests/test_tooling_pin.py"},
                {"tests/test_b.py", "tests/test_unrelated.py"},
                False,
                False,
            ),
            (
                "deleted_test_file",
                ["tests/test_deleted_long_ago.py"],
                {"tests/test_ratchet_pin.py", "tests/test_guards.py::test_scan_per_file"},
                {"tests/test_deleted_long_ago.py", "tests/test_b.py"},
                False,
                False,
            ),
            (
                "extension_source",
                ["extensions/foo/src/pyrite_foo/plugin.py"],
                {"tests/test_ratchet_pin.py"},
                {"extensions/foo/tests/test_foo.py", "tests/test_b.py"},
                False,
                True,
            ),
        ],
    )
    def test_bounded_selection_across_commit_shapes(
        self,
        shaped_repo,
        shape,
        changed,
        must_include,
        must_exclude,
        expect_reduced,
        expect_left,
    ):
        sel = ta.select(shaped_repo, changed)
        args = set(ta.pytest_args(sel, workers=4)[2:])
        assert sel.full is None, shape
        assert (sel.reduced is not None) is expect_reduced, (shape, sel.reduced)
        assert set(sel.core) <= args, shape
        assert must_include <= args, (shape, must_include - args, args)
        assert not (must_exclude & args), (shape, must_exclude & args)
        assert (sel.left_to_ci_tests > 0) is expect_left, (
            shape,
            sel.left_to_ci_tests,
            sel.left_to_ci_files,
        )

    def test_affected_flag_restores_import_graph_selection(self, shaped_repo):
        out = self._run(shaped_repo, "--list", "--affected", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        selected = set(out.stdout.split())
        assert {"tests/test_a.py", "tests/test_b.py", "tests/test_patch.py"} <= selected
        assert "tests/test_unrelated.py" not in selected

    def test_dry_run_prints_left_to_ci_line_for_source_changes(self, shaped_repo):
        out = self._run(shaped_repo, "--run", "--dry-run", "--files", "pyrite/b.py")
        assert out.returncode == 0, out.stderr
        assert "left to CI:" in out.stderr
        assert "affected test" in out.stderr
        assert "--affected" in out.stderr
        assert "tests/test_b.py" not in out.stdout

    def test_missing_tooling_surface_warns_on_stderr(self, shaped_repo):
        (shaped_repo / "tests" / "tooling_surface.py").unlink()
        out = self._run(shaped_repo, "--list", "--files", ".github/workflows/ci.yml")
        assert out.returncode == 0, out.stderr
        assert "warning:" in out.stderr and "tooling_surface.py" in out.stderr

    def test_real_repo_source_change_is_bounded_to_core_and_pins(self):
        root = SCRIPT.parent.parent
        sel = ta.select(root, ["pyrite/cli/init_command.py"])
        args = set(ta.pytest_args(sel, workers=4)[2:])
        assert sel.full is None and sel.reduced is None
        assert "tests/test_cli_commands.py" not in args
        assert sel.pins, "bounded mode must include the pins layer"
        # Every @pytest.mark.guard test is always in sel.pins (prepended by _pins_items).
        assert "tests/test_test_rules.py::test_no_test_call_can_wait_forever" in sel.pins
        # #2113: pins come directly from tests/pins_surface.py (guards, ratchets,
        # goldens, source-reading contracts), with mixed-file node-id wildcards
        # expanded to runnable pytest node ids.
        assert "tests/test_test_rules.py" in args
        assert "tests/test_layer_boundaries.py" in args
        assert "tests/test_mcp_schema_snapshots.py" in args
        assert (
            "tests/test_reader_reads_where_the_writer_writes.py::"
            "test_the_unread_fields_are_exactly_these"
        ) in args
        assert not any("*" in a for a in args), f"wildcards leaked into pytest args: {args}"
        assert sel.left_to_ci_tests > 0
        # Adding a changed test file includes that file too.
        sel_with_test = ta.select(
            root, ["pyrite/cli/init_command.py", "tests/test_init_agents_block.py"]
        )
        args_with_test = set(ta.pytest_args(sel_with_test, workers=4)[2:])
        assert "tests/test_init_agents_block.py" in args_with_test

    def test_pins_surface_all_test_patterns_and_nodeid_wildcards_expand(self, shaped_repo):
        (shaped_repo / "tests" / "test_mixed.py").write_text(
            "def test_pin_one(): pass\ndef test_pin_two(): pass\ndef test_other(): pass\n"
        )
        (shaped_repo / "tests" / "pins_surface.py").write_text(
            "import re\n"
            "def matches(nid, pat):\n"
            "    t = nid if '::' in pat else nid.split('::', 1)[0]\n"
            "    return re.match('^' + '.*'.join(re.escape(p) for p in pat.split('*')) + '$', t) is not None\n"
            "def all_test_patterns():\n"
            "    return ('tests/test_mixed.py::test_pin_*', 'tests/test_mixed.py::test_missing_*')\n"
        )
        sel = ta.select(shaped_repo, ["pyrite/a.py"])
        args = set(ta.pytest_args(sel, workers=4)[2:])
        assert "tests/test_mixed.py::test_pin_one" in args
        assert "tests/test_mixed.py::test_pin_two" in args
        assert "tests/test_mixed.py::test_other" not in args
        # S5 (#2113): an unmatched ::name* wildcard returns nothing instead of
        # passing a fabricated node id that would make pytest error.
        assert "tests/test_mixed.py::test_missing_" not in args
        assert not any("*" in a for a in args)

    def test_broken_pins_surface_warns_on_stderr_and_falls_back(self, shaped_repo, capsys):
        # S4 (#2113): a broken tests/pins_surface.py warns on stderr instead of
        # silently shrinking the pre-push pins layer.
        (shaped_repo / "tests" / "pins_surface.py").write_text("def broken(:\n")
        sel = ta.select(shaped_repo, ["pyrite/a.py"])
        err = capsys.readouterr().err
        assert "warning:" in err and "pins_surface.py" in err
        assert sel.pins  # fell back cleanly to guards + REGISTRY

    def test_real_repo_workflow_change_selects_tooling_not_reduced(self):
        root = SCRIPT.parent.parent
        sel = ta.select(root, [".github/workflows/ci.yml"])
        args = set(ta.pytest_args(sel, workers=4)[2:])
        assert sel.full is None and sel.reduced is None
        assert "tests/test_ci_workflow_triggers.py" in args
        assert "tests/test_dev_process_config.py" in args
        assert "tests/test_search.py" not in args

    def test_process_docs_agree_on_bounded_pre_push_hook(self):
        root = SCRIPT.parent.parent
        contributing = (root / "CONTRIBUTING.md").read_text(encoding="utf-8")
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        skill = (root / ".claude" / "skills" / "pyrite-dev" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        standards = (root / "kb" / "standards" / "testing-standards.md").read_text(encoding="utf-8")
        adr = (root / "kb" / "adrs" / "0032-branch-flow-and-test-progression.md").read_text(
            encoding="utf-8"
        )
        # All four contributor/agent docs name the bounded default (core + pins +
        # changed tests), the --affected / PYRITE_PUSH_FULL=1 opt-ins, and CI as the gate.
        for name, text in (
            ("CONTRIBUTING.md", contributing),
            ("AGENTS.md", agents),
            ("SKILL.md", skill),
            ("testing-standards.md", standards),
        ):
            lower = text.lower()
            assert "bounded" in lower and "pins" in lower, name
            assert "--affected" in text and "PYRITE_PUSH_FULL=1" in text, name
        assert "#2112" in contributing
        assert "A source-only change selects none of them" not in contributing
        assert "Run the full suite before you push" not in agents
        assert "CI is the gate" in agents and "CI is the verification gate" in skill
        assert "#2112" in adr and "amended 2026-12-08" in adr
