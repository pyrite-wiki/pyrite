"""Warn once on stderr when PYRITE_DATA_DIR and PYRITE_CONFIG_DIR differ (#602).

Maintainer decision (2026-10-23, option B): keep the documented precedence
(PYRITE_DATA_DIR wins for config.yaml), print one line on stderr once per
process naming the directory read and stating that PYRITE_CONFIG_DIR was
ignored, and keep stdout / JSON / MCP stdio output untouched.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TIMEOUT = 120


def _clean_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """Isolated environment with no ambient PYRITE_* variables and a scratch HOME."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYRITE_")}
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["PYRITE_AUTO_EMBED"] = "0"
    env.update(extra)
    return env


def _run_python(
    code: str,
    *,
    env: dict[str, str],
    cwd: Path,
    args: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        timeout=TIMEOUT,
    )


def _write_single_kb_config(config_dir: Path, kb_name: str, kb_path: Path) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    kb_path.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.yaml").write_text(
        f"knowledge_bases:\n  - name: {kb_name}\n    path: {kb_path}\n    kb_type: generic\n",
        encoding="utf-8",
    )


def _assert_single_conflict_warning(stderr: str, expected_dir: Path) -> None:
    lines = stderr.splitlines()
    assert len(lines) == 1, f"expected exactly 1 stderr warning line, got {lines!r}"
    line = lines[0]
    assert str(expected_dir) in line, line
    assert "PYRITE_CONFIG_DIR" in line, line
    assert "ignored" in line.lower(), line


SHAPES = [
    pytest.param(
        "neither_set",
        False,
        marks=pytest.mark.control(
            reason="neither env var set already stayed silent on stderr before #602"
        ),
    ),
    pytest.param(
        "only_data_dir",
        False,
        marks=pytest.mark.control(
            reason="only PYRITE_DATA_DIR set already stayed silent on stderr before #602"
        ),
    ),
    pytest.param(
        "only_config_dir",
        False,
        marks=pytest.mark.control(
            reason="only PYRITE_CONFIG_DIR set already stayed silent on stderr before #602"
        ),
    ),
    pytest.param(
        "both_same_exact",
        False,
        marks=pytest.mark.control(
            reason="both vars set to the same path already stayed silent before #602"
        ),
    ),
    pytest.param(
        "both_same_trailing_slash",
        False,
        marks=pytest.mark.control(reason="same directory with trailing slash must remain silent"),
    ),
    pytest.param(
        "both_same_tilde",
        False,
        marks=pytest.mark.control(reason="same directory spelled with ~ must remain silent"),
    ),
    pytest.param(
        "both_same_symlink_or_parent_segment",
        False,
        marks=(
            pytest.mark.filesystem,
            pytest.mark.control(reason="alternate paths to the same directory must remain silent"),
        ),
    ),
    pytest.param(
        "both_same_relative",
        False,
        marks=pytest.mark.control(
            reason="same directory spelled as a relative path must remain silent"
        ),
    ),
    pytest.param("both_different_with_data_config", True),
    pytest.param("both_different_no_data_config", True),
]


@pytest.mark.parametrize(("shape", "expect_warning"), SHAPES)
def test_import_time_resolution_shapes(tmp_path: Path, shape: str, expect_warning: bool) -> None:
    """Import-time config resolution warns if and only if both vars differ."""
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()

    data_dir = tmp_path / "data"
    config_dir = tmp_path / "cfg"
    shared = home / "shared"
    data_dir.mkdir()
    config_dir.mkdir()
    shared.mkdir()

    extra: dict[str, str] = {}
    if shape == "neither_set":
        expected_dir = (home / ".pyrite").resolve()
    elif shape == "only_data_dir":
        extra["PYRITE_DATA_DIR"] = str(data_dir)
        expected_dir = data_dir.resolve()
    elif shape == "only_config_dir":
        extra["PYRITE_CONFIG_DIR"] = str(config_dir)
        expected_dir = config_dir.resolve()
    elif shape == "both_same_exact":
        extra["PYRITE_DATA_DIR"] = str(shared)
        extra["PYRITE_CONFIG_DIR"] = str(shared)
        expected_dir = shared.resolve()
    elif shape == "both_same_trailing_slash":
        extra["PYRITE_DATA_DIR"] = str(shared)
        extra["PYRITE_CONFIG_DIR"] = f"{shared}{os.sep}"
        expected_dir = shared.resolve()
    elif shape == "both_same_tilde":
        extra["PYRITE_DATA_DIR"] = str(shared)
        extra["PYRITE_CONFIG_DIR"] = "~/shared"
        expected_dir = shared.resolve()
    elif shape == "both_same_symlink_or_parent_segment":
        link = tmp_path / "shared-link"
        via_parent = work / ".." / "home" / "shared"
        try:
            link.symlink_to(shared, target_is_directory=True)
        except (NotImplementedError, PermissionError):
            alias = via_parent
        except OSError as exc:
            # Windows reports invalid function, unsupported operation or missing privilege.
            winerror = getattr(exc, "winerror", None)
            if winerror not in (1, 50, 1314) and exc.errno not in (
                errno.ENOSYS,
                errno.ENOTSUP,
                errno.EOPNOTSUPP,
            ):
                raise
            alias = via_parent
        else:
            assert link.is_symlink()
            alias = link
        assert alias != shared
        assert alias.samefile(shared)
        extra["PYRITE_DATA_DIR"] = str(shared)
        extra["PYRITE_CONFIG_DIR"] = str(alias)
        expected_dir = shared.resolve()
    elif shape == "both_same_relative":
        rel_dir = work / "shared"
        rel_dir.mkdir()
        extra["PYRITE_DATA_DIR"] = str(rel_dir)
        extra["PYRITE_CONFIG_DIR"] = "./shared"
        expected_dir = rel_dir.resolve()
    elif shape == "both_different_with_data_config":
        (data_dir / "config.yaml").write_text("knowledge_bases: []\n", encoding="utf-8")
        (config_dir / "config.yaml").write_text("knowledge_bases: []\n", encoding="utf-8")
        extra["PYRITE_DATA_DIR"] = str(data_dir)
        extra["PYRITE_CONFIG_DIR"] = str(config_dir)
        expected_dir = data_dir.resolve()
    elif shape == "both_different_no_data_config":
        (config_dir / "config.yaml").write_text("knowledge_bases: []\n", encoding="utf-8")
        extra["PYRITE_DATA_DIR"] = str(data_dir)
        extra["PYRITE_CONFIG_DIR"] = str(config_dir)
        expected_dir = data_dir.resolve()
    else:
        raise AssertionError(f"unknown shape: {shape}")

    proc = _run_python(
        "import pyrite.config as cfg; print(cfg.CONFIG_DIR)",
        env=_clean_env(tmp_path, **extra),
        cwd=work,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert Path(proc.stdout.strip()) == expected_dir

    if expect_warning:
        _assert_single_conflict_warning(proc.stderr, expected_dir)
    else:
        assert proc.stderr == "", proc.stderr


_RESOLUTION_PROBE = """\
import json
import pyrite.config as cfg

directory, trusted = cfg.resolve_config_source()
print(json.dumps([str(cfg.CONFIG_DIR), str(directory), trusted]))
"""


def _check_data_dir_wins(data_dir: Path, code: str, *, config_dir: str = "cfg") -> str:
    """Check the import and a second lookup, including every byte of stdout."""
    data_dir.mkdir()
    proc = _run_python(
        code,
        env=_clean_env(
            data_dir.parent, PYRITE_DATA_DIR=str(data_dir), PYRITE_CONFIG_DIR=config_dir
        ),
        cwd=data_dir.parent,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    expected = str(data_dir.resolve())
    assert proc.stdout == json.dumps([expected, expected, True]) + "\n"
    return proc.stderr


@pytest.mark.control(reason="before #602 a missing stderr could not redirect a warning to stdout")
def test_missing_stderr_keeps_stdout_clean(tmp_path: Path) -> None:
    probe = "import sys\nassert sys.stderr is None\n" + _RESOLUTION_PROBE
    if os.name == "posix":
        # Start a fresh interpreter with fd 2 closed, as with 2>&-.
        code = (
            "import os, sys\n"
            "os.close(2)\n"
            f"os.execv(sys.executable, [sys.executable, '-c', {probe!r}])\n"
        )
    else:
        code = "import sys\nsys.stderr = None\n" + probe
    assert _check_data_dir_wins(tmp_path / "data", code) == ""


@pytest.mark.control(reason="before #602 config resolution never wrote to a broken stderr")
@pytest.mark.parametrize("failure", ["closed", "write", "flush"])
def test_broken_stderr_cannot_stop_config_resolution(tmp_path: Path, failure: str) -> None:
    if failure == "closed":
        setup = "import io\nsys.stderr = io.StringIO()\nsys.stderr.close()\n"
    else:
        setup = (
            "from unittest.mock import Mock\n"
            "sys.stderr = Mock(encoding='utf-8')\n"
            f"sys.stderr.{failure}.side_effect = BrokenPipeError()\n"
        )
    # Restore the real stream before Python flushes it again at shutdown.
    code = "import sys\n" + setup + _RESOLUTION_PROBE + "sys.stderr = sys.__stderr__\n"
    assert _check_data_dir_wins(tmp_path / "data", code) == ""


@pytest.mark.filesystem
def test_narrow_stderr_escapes_only_the_warning(tmp_path: Path) -> None:
    data_dir = tmp_path / "data-\u2603"
    setup = "import sys\nsys.stderr.reconfigure(encoding='ascii', errors='strict')\n"
    stderr = _check_data_dir_wins(data_dir, setup + _RESOLUTION_PROBE)
    escaped = str(data_dir.resolve()).encode("ascii", "backslashreplace").decode("ascii")
    assert stderr == (
        f"pyrite: warning: reading config.yaml from {escaped} (PYRITE_DATA_DIR); "
        "PYRITE_CONFIG_DIR was ignored.\n"
    )


@pytest.mark.filesystem
def test_unexpandable_ignored_dir_still_warns_once(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    stderr = _check_data_dir_wins(
        data_dir, _RESOLUTION_PROBE, config_dir="~pyrite-no-such-user-602/cfg"
    )
    _assert_single_conflict_warning(stderr, data_dir.resolve())


@pytest.mark.filesystem
def test_inaccessible_ignored_dir_still_warns_once(tmp_path: Path) -> None:
    # A real permission change would not induce a failure when running as root.
    setup = """\
from pathlib import Path

resolve = Path.resolve
def resolve_except_ignored(path, *args, **kwargs):
    if path == Path("cfg"):
        raise PermissionError(path)
    return resolve(path, *args, **kwargs)

Path.resolve = resolve_except_ignored
"""
    data_dir = tmp_path / "data"
    stderr = _check_data_dir_wins(data_dir, setup + _RESOLUTION_PROBE)
    _assert_single_conflict_warning(stderr, data_dir.resolve())


def test_cli_kb_list_reported_path_warns_once_and_keeps_precedence(tmp_path: Path) -> None:
    """Minimal repro from #602: $CFG registers `mine`, $DATA is empty."""
    work = tmp_path / "work"
    work.mkdir()
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _write_single_kb_config(cfg_dir, "mine", tmp_path / "kb-mine")

    only_cfg = _run_python(
        "from pyrite.cli import main; main()",
        env=_clean_env(tmp_path, PYRITE_CONFIG_DIR=str(cfg_dir)),
        cwd=work,
        args=("kb", "list", "--format", "json"),
    )
    assert only_cfg.returncode == 0, only_cfg.stdout + only_cfg.stderr
    assert only_cfg.stderr == "", only_cfg.stderr
    assert [kb["name"] for kb in json.loads(only_cfg.stdout)["kbs"]] == ["mine"]

    both = _run_python(
        "from pyrite.cli import main; main()",
        env=_clean_env(
            tmp_path,
            PYRITE_CONFIG_DIR=str(cfg_dir),
            PYRITE_DATA_DIR=str(data_dir),
        ),
        cwd=work,
        args=("kb", "list", "--format", "json"),
    )
    assert both.returncode == 0, both.stdout + both.stderr
    assert "No knowledge bases configured." in both.stdout
    assert "mine" not in both.stdout
    _assert_single_conflict_warning(both.stderr, data_dir.resolve())


def test_cli_kb_list_json_stdout_stays_parseable_when_both_set_and_differ(tmp_path: Path) -> None:
    """When both dirs hold configs, PYRITE_DATA_DIR wins, JSON stdout parses, stderr warns once."""
    work = tmp_path / "work"
    work.mkdir()
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    _write_single_kb_config(cfg_dir, "from_cfg", tmp_path / "kb-cfg")
    _write_single_kb_config(data_dir, "from_data", tmp_path / "kb-data")

    proc = _run_python(
        "from pyrite.cli import main; main()",
        env=_clean_env(
            tmp_path,
            PYRITE_CONFIG_DIR=str(cfg_dir),
            PYRITE_DATA_DIR=str(data_dir),
        ),
        cwd=work,
        args=("kb", "list", "--format", "json"),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert [kb["name"] for kb in payload["kbs"]] == ["from_data"]
    _assert_single_conflict_warning(proc.stderr, data_dir.resolve())


def test_multiple_resolutions_in_one_process_warn_only_once(tmp_path: Path) -> None:
    """Resolving config repeatedly in one process prints the warning only once."""
    work = tmp_path / "work"
    work.mkdir()
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    data_dir.mkdir()

    probe = (
        "import pyrite.config as cfg\n"
        "first = cfg.resolve_config_source()\n"
        "second = cfg.resolve_config_dir()\n"
        "third = cfg.current_config_source()\n"
        "fourth = cfg.resolve_config_source()\n"
        "assert first == fourth\n"
        "assert second == first[0]\n"
        "assert third == (first[0] / 'config.yaml', True)\n"
    )
    proc = _run_python(
        probe,
        env=_clean_env(
            tmp_path,
            PYRITE_CONFIG_DIR=str(cfg_dir),
            PYRITE_DATA_DIR=str(data_dir),
        ),
        cwd=work,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == "", proc.stdout
    _assert_single_conflict_warning(proc.stderr, data_dir.resolve())


def test_mcp_stdio_start_keeps_stdout_clean_and_warns_once_on_stderr(tmp_path: Path) -> None:
    """MCP stdio server start prints the warning once on stderr and leaves stdout clean."""
    work = tmp_path / "work"
    work.mkdir()
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    data_dir.mkdir()

    proc = _run_python(
        "from pyrite.cli import main; main()",
        env=_clean_env(
            tmp_path,
            PYRITE_CONFIG_DIR=str(cfg_dir),
            PYRITE_DATA_DIR=str(data_dir),
        ),
        cwd=work,
        args=("mcp", "--tier", "read"),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == "", proc.stdout
    warning_lines = [line for line in proc.stderr.splitlines() if "PYRITE_CONFIG_DIR" in line]
    assert len(warning_lines) == 1, proc.stderr
    assert str(data_dir.resolve()) in warning_lines[0]
    assert "ignored" in warning_lines[0].lower()


@pytest.mark.control(reason="empty string env var was already treated as unset before #602")
@pytest.mark.parametrize(
    ("data_val", "config_val", "expected_name"),
    [
        ("", "cfg", "cfg"),
        ("data", "", "data"),
    ],
)
def test_empty_env_var_does_not_trigger_conflict_warning(
    tmp_path: Path,
    data_val: str,
    config_val: str,
    expected_name: str,
) -> None:
    """An empty env var is treated as unset, so no conflict warning is printed."""
    work = tmp_path / "work"
    work.mkdir()
    dirs = {"cfg": tmp_path / "cfg", "data": tmp_path / "data"}
    for path in dirs.values():
        path.mkdir()

    env = _clean_env(
        tmp_path,
        PYRITE_DATA_DIR=str(dirs[data_val]) if data_val else "",
        PYRITE_CONFIG_DIR=str(dirs[config_val]) if config_val else "",
    )
    proc = _run_python(
        "import pyrite.config as cfg; print(cfg.CONFIG_DIR)",
        env=env,
        cwd=work,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert Path(proc.stdout.strip()) == dirs[expected_name].resolve()
    assert proc.stderr == "", proc.stderr
