"""scripts/pr-preflight (#2071): each check fires on a real branch in a real git repo."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "pr-preflight"


def _load():
    loader = importlib.machinery.SourceFileLoader("pr_preflight_script", str(SCRIPT))
    spec = importlib.util.spec_from_loader("pr_preflight_script", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


pf = _load()


# ---------------------------------------------------------------- py311 scanner


@pytest.mark.parametrize(
    ("src", "needle"),
    [
        ("import shutil\nshutil.rmtree(p, onexc=h)\n", "rmtree(onexc=)"),
        ("p.glob('*', case_sensitive=False)\n", "case_sensitive"),
        ("type Alias = int\n", "PEP 695"),
        ("def f[T](x: T) -> T:\n    return x\n", "PEP 695"),
        ("class C[T]:\n    pass\n", "PEP 695"),
    ],
)
def test_scanner_flags_post_311_constructs(src, needle):
    found = pf.scan_py311("pyrite/x.py", src)
    assert found and needle in found[0], found


def test_scanner_accepts_311_code_and_pragma():
    assert pf.scan_py311("pyrite/x.py", "import shutil\nshutil.rmtree(p, onerror=h)\n") == []
    assert pf.scan_py311("pyrite/x.py", "shutil.rmtree(p, onexc=h)  # py311-ok\n") == []


def test_pep695_allowed_in_a_test_that_skips_itself_only():
    src = "import sys\nimport pytest\nskip = sys.version_info < (3, 12)\ntype A = int\n"
    assert pf.scan_py311("tests/test_x.py", src) == []
    assert pf.scan_py311("tests/test_x.py", "type A = int\n")
    assert pf.scan_py311("pyrite/x.py", src)  # not a test: still flagged


def test_scanner_is_clean_on_the_repo_itself():
    out = subprocess.run(
        ["git", "ls-files", "*.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    found = []
    for rel in out.stdout.split():
        found += pf.scan_py311(rel, (ROOT / rel).read_text(encoding="utf-8"))
    assert found == []


# ------------------------------------------------------------------ pure checks


def test_fragment_sections_agree_with_release_script():
    spec = importlib.util.spec_from_file_location("release_script", ROOT / "scripts" / "release.py")
    release = importlib.util.module_from_spec(spec)
    sys.modules["release_script"] = release
    spec.loader.exec_module(release)
    assert tuple(pf.FRAGMENT_SECTIONS) == tuple(release.FRAGMENT_SECTIONS)
    assert pf.FRAGMENT_NON_ENTRIES == release.FRAGMENT_NON_ENTRIES


def test_changelog_warns_for_shipped_code_without_fragment_and_honours_opt_out():
    res = pf.check_changelog(["pyrite/cli/x.py"])
    assert [r.status for r in res] == ["warn"] and "changelog.d/" in res[0].fix
    assert [r.status for r in pf.check_changelog(["pyrite/cli/x.py"], "Changelog: none")] == [
        "pass"
    ]
    assert [
        r.status for r in pf.check_changelog(["pyrite/x.py", "changelog.d/" + "a-b.fixed" + ".md"])
    ] == ["pass"]
    assert [r.status for r in pf.check_changelog(["docs/x.md"])] == ["pass"]


def test_changelog_rejects_a_fragment_with_a_bad_section():
    res = pf.check_changelog(["changelog.d/thing.fixes.md", "pyrite/x.py"])
    assert res[0].status == "fail" and "thing.fixes.md" in res[0].detail


def test_goldens_inputs_select_the_right_command():
    res = {r.name: r for r in pf.check_goldens(["pyrite/server/tool_schemas.py"], run=False)}
    assert res["mcp schema snapshots"].status == "todo"
    assert res["characterization goldens"].status == "todo"
    assert "PYRITE_CHARACTERIZATION_REGENERATE=1" in res["characterization goldens"].detail
    res = {r.name: r for r in pf.check_goldens(["docs/x.md"], run=False)}
    assert {r.status for r in res.values()} == {"skip"}


# ------------------------------------------------------------ end to end in git


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=60,
    )


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo whose `origin/dev` is the first commit; the branch is checked out."""
    _git(tmp_path, "init", "-q", "-b", "dev")
    (tmp_path / "pyrite").mkdir()
    (tmp_path / "pyrite" / "ok.py").write_text("X = 1\n")
    _git(tmp_path, "add", "pyrite/ok.py")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _git(tmp_path, "checkout", "-q", "-b", "process/x")
    monkeypatch.setattr(pf, "ROOT", tmp_path)
    return tmp_path


def _run(repo, capsys, *extra):
    code = pf.main(["--no-run", *extra])
    return code, capsys.readouterr().out


def test_clean_branch_exits_zero(repo, capsys):
    code, out = _run(repo, capsys)
    assert code == 0 and "clean" in out


def test_bad_format_and_311_break_fail_with_fix_commands(repo, capsys):
    (repo / "pyrite" / "bad.py").write_text("import shutil,os\nshutil.rmtree('x', onexc=None)\n")
    code, out = _run(repo, capsys)
    assert code == 1
    assert "[FAIL] ruff format" in out and "fix: ruff format pyrite/bad.py" in out
    assert "[FAIL] ruff check" in out and "fix: ruff check --fix pyrite/bad.py" in out
    assert "[FAIL] python 3.11 compat" in out and "pyrite/bad.py:2" in out
    assert "[WARN] changelog fragment" in out  # shipped code, no fragment


def test_fixed_branch_with_fragment_passes(repo, capsys):
    (repo / "pyrite" / "good.py").write_text("Y = 2\n")
    (repo / "changelog.d").mkdir()
    (repo / "changelog.d" / "good.changed.md").write_text("- good\n")
    code, out = _run(repo, capsys)
    assert code == 0, out
    assert "[PASS] ruff check" in out and "[PASS] changelog fragment" in out


def test_unreachable_base_exits_two_with_a_fix(repo, capsys):
    code = pf.main(["--no-run", "--base", "origin/nope"])
    assert code == 2
    assert "git fetch origin dev" in capsys.readouterr().err


def test_lintable_includes_scripts_and_root_conftest():
    got = pf.lintable(["scripts/helper.py", "conftest.py", "pyrite/a.py", "docs/readme.md"])
    assert got == ["scripts/helper.py", "conftest.py", "pyrite/a.py"]


def test_check_pins_selects_backend_and_skips_docs_only():
    from tests import pins_surface

    assert pf.PINS_MARKER_EXPR == pins_surface.PINS_MARKER_EXPR
    res = pf.check_pins(["pyrite/cli/init_command.py"], run=False)
    assert len(res) == 1
    assert res[0].name == "pins"
    assert res[0].status == "todo"
    assert f'-m "{pins_surface.PINS_MARKER_EXPR}"' in res[0].detail
    assert "heavy_lock.py" in res[0].detail

    skipped = pf.check_pins(["docs/getting-started.md", "web/src/app.ts"], run=False)
    assert [r.status for r in skipped] == ["skip"]


def test_check_pins_runs_and_reports_pass_and_fail(tmp_path):
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    pins: x\n    experimental: x\n    slow: x\n    e2e: x\n"
    )
    (tmp_path / "test_pin_demo.py").write_text(
        "import pytest\n@pytest.mark.pins\ndef test_ok():\n    assert True\n"
    )
    ok = pf.check_pins(["pyrite/x.py"], run=True, cwd=tmp_path)
    assert [r.status for r in ok] == ["pass"], ok[0].detail

    (tmp_path / "test_pin_demo.py").write_text(
        "import pytest\n@pytest.mark.pins\ndef test_boom():\n    assert False\n"
    )
    bad = pf.check_pins(["pyrite/x.py"], run=True, cwd=tmp_path)
    assert [r.status for r in bad] == ["fail"]
    assert pf.PINS_MARKER_EXPR in bad[0].fix


def test_check_import_cycles_passes_and_catches_cycle(repo):
    import shutil

    (repo / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts" / "check_import_cycles.py", repo / "scripts")
    (repo / "pyrite" / "__init__.py").write_text("")
    (repo / "pyrite" / "a.py").write_text("from pyrite import ok\n")
    ok = pf.check_import_cycles(["pyrite/a.py"], cwd=repo)
    assert [r.status for r in ok] == ["pass"], ok[0].detail

    (repo / "pyrite" / "a.py").write_text("import pyrite.b\n")
    (repo / "pyrite" / "b.py").write_text("import pyrite.a\n")
    bad = pf.check_import_cycles(["pyrite/a.py", "pyrite/b.py"], cwd=repo)
    assert [r.status for r in bad] == ["fail"]
    assert "check_import_cycles.py" in bad[0].fix


def test_check_fix_commits_passes_and_catches_fix_without_tests(repo):
    (repo / "pyrite" / "bug.py").write_text("X = 2\n")
    _git(repo, "add", "pyrite/bug.py")
    _git(repo, "commit", "-q", "-m", "fix: patch bug without test")

    bad = pf.check_fix_commits("origin/dev", cwd=repo)
    assert [r.status for r in bad] == ["fail"]
    assert "check_fix_commit_has_tests.py" in bad[0].fix

    (repo / "tests").mkdir()
    (repo / "tests" / "test_bug.py").write_text("def test_bug():\n    assert True\n")
    _git(repo, "add", "tests/test_bug.py")
    _git(repo, "commit", "-q", "-m", "test: cover bug fix")

    ok = pf.check_fix_commits("origin/dev", cwd=repo)
    assert [r.status for r in ok] == ["pass"], ok[0].detail


def test_check_ratchets_passes_and_catches_unjustified_row_add(repo):
    import re

    (repo / "scripts").mkdir()
    src = (ROOT / "scripts" / "check_ratchets_only_shrink.py").read_text(encoding="utf-8")
    narrowed = re.sub(
        r"REGISTRY: list\[tuple\[str, str\]\] = \[.*?\]",
        'REGISTRY: list[tuple[str, str]] = [("tests/test_argument_bounds_have_one_source.py", "ALLOWLIST")]',
        src,
        count=1,
        flags=re.DOTALL,
    )
    (repo / "scripts" / "check_ratchets_only_shrink.py").write_text(narrowed, encoding="utf-8")

    (repo / "tests").mkdir()
    target = repo / "tests" / "test_argument_bounds_have_one_source.py"
    target.write_text('ALLOWLIST = {\n    "a",\n}\n')
    _git(repo, "add", "tests/test_argument_bounds_have_one_source.py")
    _git(repo, "commit", "-q", "-m", "seed ratchet")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")

    ok = pf.check_ratchets("origin/dev", cwd=repo)
    assert [r.status for r in ok] == ["pass"], ok[0].detail

    target.write_text('ALLOWLIST = {\n    "a",\n    "b",\n}\n')
    _git(repo, "add", "tests/test_argument_bounds_have_one_source.py")
    _git(repo, "commit", "-q", "-m", "chore: grow ratchet")

    bad = pf.check_ratchets("origin/dev", cwd=repo)
    assert [r.status for r in bad] == ["fail"]
    assert "check_ratchets_only_shrink.py" in bad[0].fix
