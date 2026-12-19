"""
A test's network-reach git must not inherit an identity-less home that an
earlier test built while it stubbed `subprocess.run`.

`git_hardening.network_home()` builds Pyrite's own HOME for network-reach git
once per process and caches it in `_NETWORK_HOMES`, reading the account's
`user.name`/`user.email` (the suite's, from the root conftest's
GIT_CONFIG_GLOBAL) at that moment. A test that patches `subprocess.run` with a
stub failing every git command (tests/test_git_error_disclosure.py does) makes
that read come back empty; the cache outlives the patch, and every later
network commit in the same worker fails with "Author identity unknown". That
is how `test_kb_export_read_scoping.py::test_admin_can_export_private_kb`
failed on CI whenever xdist happened to put it after such a test on one worker
(PR #2480, after a dev merge reshuffled the shards), and passed everywhere
else.

The guard is the root conftest's autouse fixture that gives each test its own
`_NETWORK_HOMES`. This canary runs two tests in a child pytest, in order, in
one process: the first poisons, the second asks git itself whose identity a
network-reach command carries.
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_PAIR = textwrap.dedent(
    """
    import subprocess
    from unittest.mock import patch

    from pyrite.utils.git_hardening import git_env


    def _every_git_command_fails(cmd, *args, **kwargs):
        return subprocess.CompletedProcess(cmd, 128, "", "fatal: stubbed")


    def test_1_an_earlier_test_stubs_every_git_command():
        with patch("subprocess.run", _every_git_command_fails):
            git_env()  # a network-reach git environment, built under the stub


    def test_2_a_later_network_git_command_has_the_suites_identity(tmp_path):
        out = subprocess.run(
            ["git", "var", "GIT_AUTHOR_IDENT"],
            env=git_env(),
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.startswith("Pyrite Test Suite <test-suite@pyrite.invalid>"), out.stdout
    """
)


def test_a_stubbed_subprocess_run_does_not_leave_later_tests_without_a_git_identity(tmp_path):
    module = tmp_path / "test_pair.py"
    module.write_text(_PAIR)

    # The root conftest is loaded as a plugin (`-p conftest`, found on
    # PYTHONPATH): the pair lives outside the checkout, where pytest would not
    # pick it up by directory. No xdist and no random order: the two tests run
    # in this order in one process, as they did on the CI worker.
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(module),
            "-q",
            "-p",
            "conftest",
            "-p",
            "no:xdist",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
            "--rootdir",
            str(tmp_path),
            "-c",
            str(module),
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "2 passed" in result.stdout, result.stdout[-4000:]
