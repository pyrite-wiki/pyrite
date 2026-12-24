"""The coverage map: recorded by real tests, found, and used by test-affected (#2695)."""

import gzip
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
SELECT = SCRIPTS / "test-affected"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import coverage_map  # noqa: E402

SHA = "a" * 40


def _map(tests: dict[str, tuple[float, list[str]]], commit: str = SHA, **kw) -> bytes:
    record = {"tests": {node: [seconds, False, names] for node, (seconds, names) in tests.items()}}
    return coverage_map.dumps([record], commit, "3.12", **kw)


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, timeout=60
    ).stdout.strip()


class TestTheFile:
    def test_what_is_written_is_read_back(self):
        raw = _map(
            {
                "tests/test_a.py::t[1]": (1.5, ["pyrite/a.py:f", "pyrite/b.py:C.g"]),
                "tests/test_a.py::t[2]": (0.25, ["pyrite/a.py:f"]),
                "tests/test_b.py::t": (0.0, []),
            },
            failures={"tests/test_a.py": 3},
        )
        found = coverage_map.loads(raw)
        both = {"tests/test_a.py::t[1]", "tests/test_a.py::t[2]"}
        assert found.commit == SHA
        assert found.seconds["tests/test_a.py::t[1]"] == 1.5
        assert found.by_function == {
            "pyrite/a.py:f": both,
            "pyrite/b.py:C.g": {"tests/test_a.py::t[1]"},
        }
        assert found.by_file["pyrite/a.py"] == both
        assert found.failures == {"tests/test_a.py": 3}

    @pytest.mark.parametrize(
        "raw",
        [
            b"",
            b"not gzip",
            gzip.compress(b"{}"),
            gzip.compress(b"[]"),
            _map({"t": (1, [])})[:40],
            _map({}),
            _map({"t": (1, [])}, commit="--output=x"),
            gzip.compress(json.dumps({"version": 99}).encode()),
        ],
        ids="empty text object list truncated no-tests bad-commit newer".split(),
    )
    def test_anything_else_is_a_value_error(self, raw):
        with pytest.raises(ValueError):
            coverage_map.loads(raw)

    def test_a_flipped_byte_never_raises_anything_else(self):
        good = _map({f"t{n}": (n, [f"pyrite/a.py:f{n}"]) for n in range(20)})
        for place in range(len(good)):
            broken = bytearray(good)
            broken[place] ^= 0xFF
            try:
                coverage_map.loads(bytes(broken))
            except ValueError:
                pass


@pytest.mark.skipif(sys.version_info < (3, 12), reason="sys.monitoring is 3.12+")
def test_recording_credits_each_test_with_what_it_ran(tmp_path):
    """A real pytest run in a copy of the layout: a direct call, a module fixture
    shared by two tests, a child process, and a child that cannot be recorded."""
    _write(
        tmp_path,
        {
            "pyrite/__init__.py": "",
            "pyrite/a.py": """
                def direct():
                    return [x for x in range(2)]

                def shared():
                    return 1

                def in_child():
                    pass
            """,
            "tests/test_a.py": """
                import multiprocessing, os, subprocess, sys
                import pytest
                from pyrite import a

                @pytest.fixture(scope="module")
                def once():
                    return a.shared()

                def test_first(once):
                    a.direct()

                def test_second(once):
                    pass

                def test_child():
                    subprocess.run([sys.executable, "-c", "from pyrite import a; a.in_child()"], check=True)

                def test_child_without_our_settings():
                    env = {k: v for k, v in os.environ.items() if not k.startswith("PYRITE_")}
                    code = (
                        "import os; from pyrite import a; a.in_child();"
                        "assert not [k for k in os.environ if k.startswith('PYRITE_')]"
                    )
                    subprocess.run([sys.executable, "-c", code], env=env, check=True)

                def test_python_run_by_git():
                    alias = f"!{sys.executable} -c 'from pyrite import a; a.in_child()'"
                    subprocess.run(["git", "-c", f"alias.x={alias}", "x"], check=True)

                def test_multiprocessing():
                    child = multiprocessing.get_context("spawn").Process(target=a.in_child)
                    child.start()
                    child.join()

                def test_fork():
                    child = multiprocessing.get_context("fork").Process(target=a.in_child)
                    child.start()
                    child.join()

                def test_grandchild_with_an_environment_of_its_own():
                    code = "import subprocess, sys; subprocess.run([sys.executable, '-c', ''], env={})"
                    subprocess.run([sys.executable, "-c", code], check=True)

                @pytest.fixture(scope="module")
                def server():
                    code = "from pyrite import a; input(); a.in_child(); print(flush=True); input()"
                    pipe = subprocess.PIPE
                    with subprocess.Popen([sys.executable, "-c", code], stdin=pipe, stdout=pipe) as p:
                        yield p
                        p.stdin.write(b"\\n")

                def test_server_of_a_fixture(server):
                    server.stdin.write(b"\\n")
                    server.stdin.flush()
                    server.stdout.readline()

                def test_child_with_stdout_closed():
                    code = "import os; from pyrite import a; a.in_child(); os.write(1, b'x')"
                    run = ["sh", "-c", 'exec "$0" "$@" >&-', sys.executable, "-c", code]
                    assert subprocess.run(run).returncode == 1

                def test_unseen_child():
                    subprocess.run([sys.executable, "-I", "-S", "-c", ""], check=True)
            """,
        },
    )
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "coverage_map.py").write_text((SCRIPTS / "coverage_map.py").read_text())
    # What `install-child-hook` puts in site-packages, for this run only.
    hook = tmp_path / "hook"
    _write(hook, {"sitecustomize.py": "import coverage_map; coverage_map.start_child()\n"})
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(tmp_path), str(scripts), str(hook)]),
        "PYRITE_COVERAGE_MAP": str(tmp_path / "out"),
        # As in a recorded run of this very test: the hook starts in this child too.
        coverage_map.CHILD_ENV: str(tmp_path / "outer"),
    }
    env.pop("PYTEST_ADDOPTS", None)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "scripts.coverage_map", "-p"]
    run = subprocess.run(
        [*command, "no:cacheprovider", "--rootdir", str(tmp_path), "tests"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=100,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    out = tmp_path / "map.json.gz"
    assert coverage_map.main(["merge", str(out), str(tmp_path / "out"), "--commit", SHA]) == 0
    found = coverage_map.loads(out.read_bytes())
    t = "tests/test_a.py::"
    in_child = {
        "test_child",
        "test_child_without_our_settings",
        "test_python_run_by_git",
        "test_multiprocessing",
        "test_server_of_a_fixture",
        "test_child_with_stdout_closed",
    }
    assert found.by_function == {
        "pyrite/a.py:direct": {t + "test_first"},
        "pyrite/a.py:shared": {t + "test_first", t + "test_second"},
        "pyrite/a.py:in_child": {t + name for name in in_child},
    }
    assert found.blind == {
        t + "test_unseen_child",
        t + "test_fork",
        t + "test_grandchild_with_an_environment_of_its_own",
    }


def test_the_records_of_a_lost_shard_make_no_map(tmp_path):
    record = json.dumps({"tests": {"tests/test_a.py::t": [0.1, False, ["pyrite/a.py:f"]]}})
    _write(tmp_path, {f"in/shard-{n}/record-main-1.json": record for n in (1, 2, 3)})
    out = tmp_path / "map"
    command = ["merge", str(out), str(tmp_path / "in"), "--commit", SHA, "--shards"]
    assert coverage_map.main([*command, "4"]) == 1
    assert not out.exists()
    assert coverage_map.main([*command, "3"]) == 0


class TestDownload:
    def _gh(self, monkeypatch, artifacts, raw=b""):
        asked = []

        def answer(url):
            asked.append(url)
            if url.endswith("/zip"):
                archive = io.BytesIO()
                with zipfile.ZipFile(archive, "w") as z:
                    z.writestr(coverage_map.FILE_NAME, raw)
                return archive.getvalue()
            return json.dumps({"artifacts": artifacts}).encode()

        monkeypatch.setattr(coverage_map, "_gh", answer)
        return asked

    def _artifact(self, number, branch="dev", head=1, expired=False):
        run = {"head_branch": branch, "head_repository_id": head, "repository_id": 1}
        return {"id": number, "expired": expired, "workflow_run": run}

    def test_the_newest_map_of_this_repositorys_dev_is_taken(self, monkeypatch):
        artifacts = [
            self._artifact(1),
            self._artifact(2),
            self._artifact(3, expired=True),
            self._artifact(4, branch="feature/x"),
            self._artifact(5, head=2),  # a fork's branch that is also called dev
        ]
        asked = self._gh(monkeypatch, artifacts, b"map")
        assert coverage_map.download("o/r") == b"map"
        assert asked[-1] == "repos/o/r/actions/artifacts/2/zip"

    def test_a_forks_map_alone_is_no_map(self, monkeypatch):
        self._gh(monkeypatch, [self._artifact(5, head=2)])
        assert coverage_map.download("o/r") is None


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A clone with a branch, and a map of its base; yields (root, run)."""
    for name in ("PRE_COMMIT_FROM_REF", "PRE_COMMIT_TO_REF", "PYRITE_PUSH_FULL", "PYTEST_ADDOPTS"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "repo"
    _write(
        root,
        {
            "pyproject.toml": "",
            "pyrite/__init__.py": "",
            "pyrite/a.py": "LIMIT = 1\n\ndef f():\n    return 1\n\ndef g():\n    return 2\n",
            "tests/__init__.py": "",
            "tests/test_f.py": """
                import pytest
                from pyrite.a import f

                @pytest.mark.parametrize("n", [1, 2])
                def test_f(n):
                    assert f() == 1

                def test_other():
                    pass
            """,
            "tests/test_g.py": "from pyrite.a import g\n\ndef test_g():\n    assert g() == 2\n",
            "tests/test_smoke.py": """
                import pytest

                @pytest.mark.core
                def test_smoke():
                    pass
            """,
            "scripts/selected_tests.py": (SCRIPTS / "selected_tests.py").read_text(),
        },
    )
    _git(root, "init", "-q", "-b", "dev")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "base")
    base = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-qb", "feature/x")
    stored = tmp_path / "map.json.gz"
    stored.write_bytes(
        _map(
            {
                "tests/test_f.py::test_f[1]": (0.1, ["pyrite/a.py:f"]),
                "tests/test_f.py::test_f[2]": (0.2, ["pyrite/a.py:f"]),
                "tests/test_f.py::test_other": (0.1, []),
                "tests/test_g.py::test_g": (0.1, ["pyrite/a.py:g"]),
                "tests/test_gone.py::test_x": (0.1, ["pyrite/a.py:f"]),
            },
            commit=base,
        )
    )
    monkeypatch.setenv("PYRITE_COVERAGE_MAP_FILE", str(stored))
    monkeypatch.setenv("PYRITE_SUITE_LOCK_SKIP", "1")

    def run(*args, **env):
        return subprocess.run(
            [sys.executable, str(SELECT), "--root", str(root), *args],
            capture_output=True,
            text=True,
            env={**os.environ, **env},
            timeout=100,
        )

    run.stored = stored
    return root, run


def _edit(root, old, new, path="pyrite/a.py"):
    text = (root / path).read_text()
    assert old in text
    (root / path).write_text(text.replace(old, new))


class TestSelection:
    def test_a_changed_function_selects_the_tests_that_ran_it(self, repo):
        root, run = repo
        _edit(root, "return 1", "return 1 + 0")
        out = run("--list")
        assert out.stdout.split() == ["tests/test_f.py::test_f[1]", "tests/test_f.py::test_f[2]"]
        assert "imports" not in out.stderr

    def test_the_run_holds_the_chosen_tests_and_any_the_map_has_not_seen(self, repo):
        root, run = repo
        _edit(root, "return 1", "return 1 + 0")
        _edit(root, "[1, 2]", "[1, 3]", "tests/test_f.py")
        _git(root, "commit", "-qam", "both")
        # As if the new parameter had come with dev, not with this branch.
        _git(root, "branch", "-f", "dev", "HEAD")
        _edit(root, "return 1 + 0", "return 1")
        out = run("--run", "-n", "1", "--", "-v", "-p", "no:cacheprovider")
        assert out.returncode == 0, out.stdout + out.stderr
        assert "2 passed" in out.stdout, out.stdout  # [1] chosen, [3] unknown, test_other not

    def test_a_test_file_that_came_with_dev_after_the_map_runs(self, repo):
        root, run = repo
        new = "from pyrite.a import f\n\ndef test_new():\n    assert f() == 1\n"
        _write(root, {"tests/test_new.py": new})
        _git(root, "add", ".")
        _git(root, "commit", "-qm", "came with dev")
        _git(root, "branch", "-f", "dev", "HEAD")
        _edit(root, "return 1", "return 1 + 0")
        out = run("--run", "-n", "1", "--", "-p", "no:cacheprovider")
        assert "3 passed" in out.stdout, out.stdout
        assert "what is new or edited in 1 file" in out.stderr
        listed = run("--list").stdout.split()
        assert "tests/test_new.py::*" in listed and "tests/test_new.py" not in listed

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ("    pass\n", "    assert f() == 1\n"),
            ("import pytest\n", "import pytest\n\nSHARED = 1\n"),
            (
                "def test_other():",
                "@pytest.fixture(autouse=True)\ndef fix(): f()\n\ndef test_other():",
            ),
        ],
        ids=["the test itself", "a constant of the file", "a new fixture"],
    )
    def test_a_test_edited_on_dev_since_the_map_runs(self, repo, old, new):
        root, run = repo
        _edit(root, old, new, "tests/test_f.py")
        _git(root, "commit", "-qam", "edited on dev")
        _git(root, "branch", "-f", "dev", "HEAD")
        _edit(root, "return 1", "return 1 + 0")
        out = run("--run", "-n", "1", "--", "-v", "-p", "no:cacheprovider")
        assert "3 passed" in out.stdout, out.stdout

    @pytest.mark.parametrize(
        "new",
        ["import nosuchmodule\nLIMIT = 1", "def h(x=nosuchname):\n    return x\n\nLIMIT = 1"],
        ids=["an import", "a default value"],
    )
    def test_an_addition_that_breaks_the_import_is_caught(self, repo, new):
        root, run = repo
        _edit(root, "LIMIT = 1", new)
        out = run("--run", "-n", "1", "--", "-p", "no:cacheprovider")
        assert out.returncode != 0, out.stdout + out.stderr
        assert "nosuch" in out.stdout

    def test_a_new_method_found_by_a_built_name_says_to_widen(self, repo):
        root, run = repo
        _write(
            root, {"pyrite/b.py": 'def go(x, v):\n    return getattr(x, f"_apply_v{v}", None)\n'}
        )
        _git(root, "add", ".")
        _git(root, "commit", "-qm", "came with dev")
        _git(root, "branch", "-f", "dev", "HEAD")
        _edit(root, "LIMIT = 1", "def _apply_v1():\n    pass\n\nLIMIT = 1")
        said = "pyrite/a.py changed outside a function body"
        assert said in run("--run", "--dry-run").stderr
        _edit(root, "_apply_v1", "_other")
        assert said not in run("--run", "--dry-run").stderr

    def test_a_chosen_test_this_machine_skips_is_said_not_to_have_run(self, repo):
        root, run = repo
        skip = "    pytest.skip('no Postgres')\n    assert f() == 1"
        _edit(root, "    assert f() == 1", skip, "tests/test_f.py")
        _edit(root, "return 1", "return 1 + 0")
        _edit(root, "return 2", "return 2 + 0")
        _git(root, "stash", "push", "-q", "pyrite/a.py")
        _git(root, "commit", "-qam", "skips")
        _git(root, "branch", "-f", "dev", "HEAD")
        _git(root, "stash", "pop", "-q")
        out = run("--run", "-n", "1", "--", "-p", "no:cacheprovider")
        assert out.returncode == 0, out.stdout + out.stderr
        assert "2 of the 3 tests chosen were skipped on this machine" in out.stdout, out.stdout

    def test_a_recorded_test_that_has_gone_is_not_the_one_chosen(self, repo):
        root, run = repo
        _edit(root, "def test_g()", "def test_renamed()", "tests/test_g.py")
        _git(root, "commit", "-qam", "renamed on dev")
        _git(root, "branch", "-f", "dev", "HEAD")
        _edit(root, "return 2", "return 3")
        out = run("--run", "-n", "1", "--", "-p", "no:cacheprovider")
        assert out.returncode == 1 and "test_renamed" in out.stdout, out.stdout
        assert "every recorded test of pyrite/a.py:g is gone" in out.stderr

    def test_a_new_file_reaches_what_imports_it_or_says_nothing_does(self, repo):
        root, run = repo
        _write(root, {"pyrite/new.py": "def h():\n    return 1\n", "pyrite/sql/up.sql": "x"})
        said = run("--run", "--dry-run").stderr
        assert "no test imports or names pyrite/new.py" in said
        assert "no test imports or names pyrite/sql/up.sql" in said
        _edit(root, "LIMIT = 1", "from pyrite.new import h\nLIMIT = 1")
        out = run("--list")
        assert "tests/test_g.py::test_g" in out.stdout.split()

    def test_a_test_the_map_could_not_see_into_is_counted(self, repo):
        root, run = repo
        raw = json.loads(gzip.decompress(run.stored.read_bytes()))
        raw["tests"]["tests/test_f.py::test_other"][2] = 1
        run.stored.write_bytes(gzip.compress(json.dumps(raw).encode()))
        _edit(root, "return 2", "return 2 + 0")
        said = run("--run", "--dry-run").stderr
        assert "1 test whose processes the map could not record" in said
        # Its file need not import what changed: it may have started `pyrite`.
        _edit(root, "from pyrite.a import f\n", "", "tests/test_f.py")
        _edit(root, "assert f() == 1", "pass", "tests/test_f.py")
        _git(root, "commit", "-qam", "all")
        _git(root, "branch", "-f", "dev", "HEAD")
        _edit(root, "return 2 + 0", "return 2")
        said = run("--run", "--dry-run").stderr
        assert "1 test whose processes the map could not record" in said

    def test_one_line_says_what_ran_and_what_is_left(self, repo):
        root, run = repo
        _edit(root, "return 1", "return 1 + 0")
        (line,) = [x for x in run("--run", "--dry-run").stderr.splitlines() if "map of" in x]
        assert "2 tests (~0 s) for 1 changed function + 0 test files" in line
        assert "left to CI: 0 tests that run the changed code" in line
        assert "1 file that only import it" in line
        assert "the pins (--pins)" in line

    def test_a_budget_leaves_the_rest_to_ci_and_counts_it(self, repo):
        root, run = repo
        _edit(root, "return 1", "return 1 + 0")
        out = run("--run", "--dry-run", "--seconds", "0.15")
        assert "1 test (~0 s)" in out.stderr
        assert "1 test that runs the changed code" in out.stderr

    @pytest.mark.parametrize(
        ("old", "new", "said"),
        [
            ("LIMIT = 1", "LIMIT = 2", "pyrite/a.py changed outside a function body"),
            ("def f()", "def f(x=1)", "pyrite/a.py changed outside a function body"),
        ],
    )
    def test_a_change_the_map_cannot_judge_says_to_widen(self, repo, old, new, said):
        root, run = repo
        _edit(root, old, new)
        out = run("--run", "--dry-run")
        assert "widen this" in out.stderr and said in out.stderr
        # Every test that ran anything in the file, and test_other: it ran nothing
        # there, but its file imports it, as a test of a constant's value does.
        assert "4 tests" in out.stderr

    def test_a_function_no_test_runs_says_to_widen(self, repo):
        root, run = repo
        _edit(root, "return 2", "return 2  ", "pyrite/a.py")
        run.stored.write_bytes(
            _map(
                {"tests/test_f.py::test_f[1]": (1, ["pyrite/a.py:f"])},
                _git(root, "rev-parse", "dev"),
            )
        )
        _edit(root, "return 2", "return 3")
        out = run("--run")
        assert out.returncode == 0
        assert "no recorded test runs pyrite/a.py:g" in out.stderr
        assert "nothing to run" in out.stderr
        ahead = run("--preflight")
        assert ahead.returncode == 0 and "skip: nothing to run" in ahead.stdout

    def test_a_conftest_change_keeps_core_and_pins_and_says_to_widen(self, repo):
        root, run = repo
        _write(root, {"tests/conftest.py": "X = 1\n"})
        out = run("--run", "--dry-run")
        assert "tests/test_smoke.py::test_smoke" in out.stdout
        assert "widen this" in out.stderr and "conftest.py" in out.stderr

    def test_pins_adds_the_core_and_a_push_always_has_it(self, repo):
        root, run = repo
        _edit(root, "return 1", "return 1 + 0")
        assert "tests/test_smoke.py::test_smoke" not in run("--list").stdout
        assert "tests/test_smoke.py::test_smoke" in run("--list", "--pins").stdout
        _git(root, "commit", "-qam", "change")
        pushed = run("--list", PRE_COMMIT_TO_REF="HEAD").stdout
        assert "tests/test_smoke.py::test_smoke" in pushed
        assert "tests/test_f.py::test_f[1]" in pushed


class TestWithoutAUsableMap:
    def _falls_back(self, root, run, said):
        _edit(root, "return 1", "return 1 + 0")
        out = run("--list")
        assert out.returncode == 0
        assert said in out.stderr and "selecting by imports instead" in out.stderr
        # Today's bounded selection, whole.
        assert "tests/test_smoke.py::test_smoke" in out.stdout

    def test_no_map(self, repo):
        root, run = repo
        run.stored.unlink()
        self._falls_back(root, run, "no coverage map")

    @pytest.mark.parametrize("origin", [None, "/some/folder"])
    def test_no_github_to_ask(self, repo, origin):
        root, run = repo
        if origin:
            _git(root, "remote", "add", "origin", origin)
        os.environ.pop("PYRITE_COVERAGE_MAP_FILE")  # the fixture's monkeypatch restores it
        self._falls_back(root, run, "no coverage map (")

    def test_a_broken_map(self, repo):
        root, run = repo
        run.stored.write_bytes(b"junk")
        self._falls_back(root, run, "coverage map unreadable")

    def test_a_map_of_a_commit_this_clone_lacks(self, repo):
        root, run = repo
        run.stored.write_bytes(_map({"tests/test_f.py::test_f[1]": (1, [])}))
        self._falls_back(root, run, "git fetch origin dev")

    def test_a_map_too_far_from_the_base(self, repo, monkeypatch):
        root, _ = repo
        monkeypatch.setattr(coverage_map, "MAX_COMMITS_APART", 0)
        _git(root, "checkout", "-q", "dev")
        _git(root, "commit", "-q", "--allow-empty", "-m", "dev moved")
        found, why = coverage_map.find(root, _git(root, "rev-parse", "HEAD"))
        assert found is None and "1 commits from this branch's base" in why

    def test_map_only_runs_nothing_and_says_so(self, repo):
        root, run = repo
        run.stored.unlink()
        _edit(root, "return 1", "return 1 + 0")
        out = run("--run", "--map-only")
        assert out.returncode == 0 and out.stdout == ""
        assert "no coverage map" in out.stderr and "nothing to run" in out.stderr


class TestPreflight:
    def _check(self, root, monkeypatch, **kw):
        path = SCRIPTS / "pr-preflight"
        loader = importlib.machinery.SourceFileLoader("_pr_preflight", str(path))
        module = importlib.util.module_from_spec(
            importlib.util.spec_from_loader("_pr_preflight", loader)
        )
        monkeypatch.setitem(sys.modules, "_pr_preflight", module)
        loader.exec_module(module)
        # The repository's own script, asked about the test's clone.
        monkeypatch.setattr(module, "AFFECTED_CMD", f"{SELECT} --run --map-only --root {root}")
        (result,) = module.check_affected("dev", ["pyrite/a.py"], cwd=root, **kw)
        return result

    def test_it_runs_what_the_branch_reaches(self, repo, monkeypatch):
        root, _ = repo
        _edit(root, "return 1", "return 1 + 0")
        good = self._check(root, monkeypatch)
        assert good.status == "pass" and "2 tests" in good.detail
        _edit(root, "return 1 + 0", "return 5")
        bad = self._check(root, monkeypatch)
        assert bad.status == "fail" and "test_f[1]" in bad.detail

    def test_no_map_is_a_skip_that_says_why(self, repo, monkeypatch):
        root, run = repo
        run.stored.unlink()
        _edit(root, "return 1", "return 5")
        result = self._check(root, monkeypatch)
        assert result.status == "skip" and "no coverage map" in result.detail
