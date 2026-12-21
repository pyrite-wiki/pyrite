"""CLI startup import budget and forbidden-module ratchet (#2567, slice 1 of #2566).

Most of a cheap ``pyrite`` call is Python import time. This file pins what each
representative CLI command may import in two shrink-only tables registered in
``scripts/check_ratchets_only_shrink.py``:

- ``BASELINE``: maximum distinct imported module count per command (measured
  via ``python -X importtime`` in a fresh subprocess, never milliseconds --
  #1649 forbids wall-clock verdicts in tests).
- ``ALLOWLIST``: today's known forbidden-module violations on ``dev``
  (``(command, module) -> reason``), kept shrink-only so slice 2 removes them
  and no new forbidden import can slip in.

Forbidden-module rules by command class (from #2566 section 3):

- ``no_index`` (``--version``, ``--help``, ``sw --help``, ``pyrite-read --help``,
  ``pyrite-admin --help``): no ``sqlalchemy``, no ``numpy``, no ``pyrite_*.cli``
  (except a plugin group's own CLI module for ``sw --help``), no ``torch``,
  and no ``sentence_transformers``.
- ``read`` (``get``, ``search``) and ``write`` (``create``): no ``numpy``,
  no ``pyrite_*.cli``, no ``torch``, and no ``sentence_transformers``
  (``sqlalchemy`` is allowed because these commands open the index).

When a dependency upgrade moves module counts, inspect top importers with
``scripts/startup_profile.py`` and either lower ``BASELINE`` or raise it with
``Ratchet-raise: tests/test_cli_startup_budget.py:BASELINE <reason>`` in the
commit trailer.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from tests.cli_help import plain

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import startup_profile  # noqa: E402

# Command name -> maximum distinct modules reported by `python -X importtime`.
# Shrink-only ratchet registered in scripts/check_ratchets_only_shrink.py.
# Linux CPython 3.12.3 with all five extensions measured 422 for version,
# 532 for root and sw help, 729 for both reads, 731 for create and 528 for
# both other entry points. Allow about 20 modules for interpreter differences
# across the 3.11-3.13 matrix. Lower these with the lazy imports in slice 2.
BASELINE: dict[str, int] = {
    "--version": 440,
    "--help": 550,
    "sw --help": 550,
    "get": 750,
    "search": 750,
    "create": 750,
    "pyrite-read --help": 550,
    "pyrite-admin --help": 550,
}

_EAGER_PLUGIN_CLI = (
    "_LazyPluginTyper._mount_plugin_cli mounts all extension CLIs eagerly on every "
    "pyrite invocation (removed in #2566 slice 2)"
)
_SQLITE_VEC_NUMPY = (
    "sqlite_vec package __init__ imports numpy.typing on index open (removed in #2566 slice 2)"
)

# (command_name, forbidden_module) -> reason. Shrink-only ratchet registered in
# scripts/check_ratchets_only_shrink.py. Never list `torch`,
# `sentence_transformers`, or `sqlalchemy` here.
ALLOWLIST: dict[tuple[str, str], str] = {
    # Class (a) no-index: eager plugin CLI mount on `pyrite`.
    ("--version", "pyrite_encyclopedia.cli"): _EAGER_PLUGIN_CLI,
    ("--version", "pyrite_journalism_investigation.cli"): _EAGER_PLUGIN_CLI,
    ("--version", "pyrite_social.cli"): _EAGER_PLUGIN_CLI,
    ("--version", "pyrite_software_kb.cli"): _EAGER_PLUGIN_CLI,
    ("--version", "pyrite_zettelkasten.cli"): _EAGER_PLUGIN_CLI,
    ("--help", "pyrite_encyclopedia.cli"): _EAGER_PLUGIN_CLI,
    ("--help", "pyrite_journalism_investigation.cli"): _EAGER_PLUGIN_CLI,
    ("--help", "pyrite_social.cli"): _EAGER_PLUGIN_CLI,
    ("--help", "pyrite_software_kb.cli"): _EAGER_PLUGIN_CLI,
    ("--help", "pyrite_zettelkasten.cli"): _EAGER_PLUGIN_CLI,
    ("sw --help", "pyrite_encyclopedia.cli"): _EAGER_PLUGIN_CLI,
    ("sw --help", "pyrite_journalism_investigation.cli"): _EAGER_PLUGIN_CLI,
    ("sw --help", "pyrite_social.cli"): _EAGER_PLUGIN_CLI,
    ("sw --help", "pyrite_zettelkasten.cli"): _EAGER_PLUGIN_CLI,
    # Class (b) read: eager plugin CLI mount + sqlite_vec pulling numpy.
    ("get", "numpy"): _SQLITE_VEC_NUMPY,
    ("get", "pyrite_encyclopedia.cli"): _EAGER_PLUGIN_CLI,
    ("get", "pyrite_journalism_investigation.cli"): _EAGER_PLUGIN_CLI,
    ("get", "pyrite_social.cli"): _EAGER_PLUGIN_CLI,
    ("get", "pyrite_software_kb.cli"): _EAGER_PLUGIN_CLI,
    ("get", "pyrite_zettelkasten.cli"): _EAGER_PLUGIN_CLI,
    ("search", "numpy"): _SQLITE_VEC_NUMPY,
    ("search", "pyrite_encyclopedia.cli"): _EAGER_PLUGIN_CLI,
    ("search", "pyrite_journalism_investigation.cli"): _EAGER_PLUGIN_CLI,
    ("search", "pyrite_social.cli"): _EAGER_PLUGIN_CLI,
    ("search", "pyrite_software_kb.cli"): _EAGER_PLUGIN_CLI,
    ("search", "pyrite_zettelkasten.cli"): _EAGER_PLUGIN_CLI,
    # Class (c) write: eager plugin CLI mount + sqlite_vec pulling numpy.
    ("create", "numpy"): _SQLITE_VEC_NUMPY,
    ("create", "pyrite_encyclopedia.cli"): _EAGER_PLUGIN_CLI,
    ("create", "pyrite_journalism_investigation.cli"): _EAGER_PLUGIN_CLI,
    ("create", "pyrite_social.cli"): _EAGER_PLUGIN_CLI,
    ("create", "pyrite_software_kb.cli"): _EAGER_PLUGIN_CLI,
    ("create", "pyrite_zettelkasten.cli"): _EAGER_PLUGIN_CLI,
}

UNIVERSAL_FORBIDDEN: tuple[str, ...] = ("torch", "sentence_transformers")

FORBIDDEN_ROOTS_BY_CLASS: dict[str, tuple[str, ...]] = {
    "no_index": ("sqlalchemy", "numpy", *UNIVERSAL_FORBIDDEN),
    "read": ("numpy", *UNIVERSAL_FORBIDDEN),
    "write": ("numpy", *UNIVERSAL_FORBIDDEN),
}

_PLUGIN_CLI_RE = re.compile(r"^(pyrite_[^.]+\.cli)(?:\.|$)")


def forbidden_hits(spec: startup_profile.CommandSpec, modules: set[str]) -> set[str]:
    """Return canonical forbidden-module names present in ``modules`` for ``spec``."""
    hits: set[str] = set()
    forbidden_roots = FORBIDDEN_ROOTS_BY_CLASS[spec.command_class]
    for mod in modules:
        for root in forbidden_roots:
            if mod == root or mod.startswith(root + "."):
                hits.add(root)
        match = _PLUGIN_CLI_RE.match(mod)
        if match:
            plugin_cli = match.group(1)
            if plugin_cli != spec.own_cli_module:
                hits.add(plugin_cli)
    return hits


def _allowlisted_for(command_name: str) -> set[str]:
    return {mod for cmd, mod in ALLOWLIST if cmd == command_name}


def _check_command_output(spec: startup_profile.CommandSpec, stdout: str) -> None:
    """Confirm the command actually completed its real work (not an empty stub)."""
    assert stdout.strip(), f"{spec.name} produced empty stdout"
    if spec.name == "--version":
        from pyrite import __version__

        assert stdout.strip() == __version__
    elif spec.name.endswith("--help"):
        command = "pyrite sw" if spec.name == "sw --help" else spec.script
        assert f"Usage: {command} " in plain(stdout)
    elif spec.name == "get":
        payload = json.loads(stdout)
        assert payload["id"] == startup_profile.DEMO_ENTRY_ID
    elif spec.name == "search":
        payload = json.loads(stdout)
        assert [row["id"] for row in payload["results"]] == [startup_profile.DEMO_ENTRY_ID]
    elif spec.name == "create":
        payload = json.loads(stdout)
        assert payload["created"] is True
        assert payload["entry_id"]


@pytest.mark.parametrize(
    "spec",
    startup_profile.COMMANDS,
    ids=[spec.name for spec in startup_profile.COMMANDS],
)
def test_cli_command_stays_within_import_budget(spec: startup_profile.CommandSpec, tmp_path: Path):
    """Each representative CLI command stays within its module-count ceiling and
    forbidden-module contract in a fresh isolated subprocess."""
    if spec.needs_kb:
        home_dir, state_dir = startup_profile.prepare_temp_kb(tmp_path, timeout=60.0)
    else:
        home_dir = tmp_path / "home"
        state_dir = tmp_path / "state"
        home_dir.mkdir()
        state_dir.mkdir()

    args = startup_profile.render_args(spec, run_id=0)
    cmd = startup_profile.build_command(spec, args, importtime=True)
    _check_invocation(spec, cmd, home_dir, state_dir)


def _check_invocation(
    spec: startup_profile.CommandSpec,
    cmd: list[str],
    home_dir: Path,
    state_dir: Path,
) -> None:
    """Hold text scripts, launcher fallbacks and missing-extension refusals to the same budget."""
    missing_extension = (
        spec.required_extension is not None
        and importlib.util.find_spec(spec.required_extension) is None
    )
    proc = subprocess.run(
        cmd,
        cwd=home_dir,
        env=startup_profile.isolated_env(home_dir, state_dir),
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    expected_exit = 2 if missing_extension else 0
    assert proc.returncode == expected_exit, (
        f"{spec.name} exited {proc.returncode}, expected {expected_exit}:\n"
        f"cmd: {cmd}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr[-2000:]}"
    )
    if missing_extension:
        # A bare install must still dispatch the command and explain how to install it (#1457).
        error = json.loads(proc.stdout)
        assert error["outcome"] == "error"
        assert error["error_code"] == "USAGE_ERROR"
        assert error["error"] == "No such command 'sw'."
        assert "pip install -e extensions/software-kb" in error["suggestion"]
    else:
        _check_command_output(spec, proc.stdout)

    records = startup_profile.parse_importtime(proc.stderr)
    modules = startup_profile.imported_modules(records)
    assert spec.entry_module in modules, f"{spec.name} did not trace {spec.entry_module}"
    if spec.own_cli_module:
        if missing_extension:
            assert spec.own_cli_module not in modules
        else:
            assert spec.own_cli_module in modules

    hits = forbidden_hits(spec, modules)
    allowed = _allowlisted_for(spec.name)
    unexpected = sorted(hits - allowed)
    assert not unexpected, (
        f"{spec.name} (class {spec.command_class!r}) imported forbidden module(s): "
        f"{unexpected}. Remove the eager import; do not add new entries to ALLOWLIST."
    )

    ceiling = BASELINE[spec.name]
    assert len(modules) <= ceiling, (
        f"{spec.name} imported {len(modules)} modules, above BASELINE ceiling {ceiling}. "
        "Run `python scripts/startup_profile.py` to inspect top importers. "
        "Keep imports lazy, or if a dependency upgrade moved the count, raise BASELINE with "
        "`Ratchet-raise: tests/test_cli_startup_budget.py:BASELINE <reason>`."
    )


def test_profile_isolates_cli_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PYRITE_FORMAT", "rich")
    monkeypatch.setenv("PYRITE_SEARCH_MODE", "semantic")
    monkeypatch.setenv("PYRITE_SEARCH_FIELDS", "title")
    home, state = tmp_path / "home", tmp_path / "state"
    env = startup_profile.isolated_env(home, state)
    assert env["HOME"] == env["USERPROFILE"] == str(home)
    assert env["PYRITE_CONFIG_DIR"] == env["PYRITE_DATA_DIR"] == str(state)
    assert {"PYRITE_FORMAT", "PYRITE_SEARCH_MODE", "PYRITE_SEARCH_FIELDS"}.isdisjoint(env)
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_profiler_reports_a_missing_extension(tmp_path: Path):
    """Exercise the report even on CI, where all first-party extensions are installed."""
    sw = next(spec for spec in startup_profile.COMMANDS if spec.name == "sw --help")
    assert sw.required_extension == "pyrite_software_kb"
    spec = replace(sw, required_extension="pyrite_uninstalled_startup_test")
    row = startup_profile.profile_command(
        spec,
        home_dir=tmp_path,
        state_dir=tmp_path,
        runs=1,
        top=5,
        sort_by="cumulative",
        timeout=60,
    )
    assert row["command"] == "sw --help"
    assert row["status"] == "skipped"
    assert row["reason"] == "pyrite_uninstalled_startup_test extension is not installed"
    assert row["module_count"] is None
    assert row["top_importers"] == []
    assert row["wall_ms_median"] is None
    assert row["wall_ms_runs"] == []
    report = startup_profile.format_report([row], runs=1, top=5, sort_by="cumulative")
    assert f"skipped ({row['reason']})" in report


def test_baseline_and_allowlist_match_profiled_commands():
    """Every profiled command has a BASELINE ceiling, and ALLOWLIST only names
    known commands and never excuses ML or no-index SQLAlchemy imports."""
    by_name = {spec.name: spec for spec in startup_profile.COMMANDS}
    assert set(BASELINE) == set(by_name)
    for name, ceiling in BASELINE.items():
        assert isinstance(ceiling, int) and ceiling > 0, (name, ceiling)
    for (cmd, mod), reason in ALLOWLIST.items():
        assert cmd in by_name, f"ALLOWLIST names unknown command {cmd!r}"
        assert reason.strip(), f"ALLOWLIST entry {(cmd, mod)!r} needs a reason"
        assert mod not in UNIVERSAL_FORBIDDEN, f"{mod!r} may never be allowlisted"
        assert mod != "sqlalchemy", "sqlalchemy may never be allowlisted on no_index commands"
        assert mod != by_name[cmd].own_cli_module, (
            f"{cmd!r} owns {mod!r}; it does not belong in ALLOWLIST"
        )


def test_parse_importtime_counts_distinct_modules_and_ranks_top_importers():
    """Parser ignores header and unrelated stderr, deduplicates modules, and
    ranks heaviest importers deterministically."""
    sample = "\n".join(
        [
            "import time: self [us] | cumulative | imported package",
            "import time:       120 |        120 | _io",
            "import time:       500 |       2000 |   typer",
            "import time:      1500 |       1500 |     click",
            "import time:       300 |        300 |   _io",
            "warning: unrelated stderr noise",
        ]
    )
    records = startup_profile.parse_importtime(sample)
    assert startup_profile.imported_modules(records) == {"_io", "typer", "click"}

    by_cum = startup_profile.top_importers(records, limit=2, sort_by="cumulative")
    assert [(r.module, r.cumulative_us, r.self_us) for r in by_cum] == [
        ("typer", 2000, 500),
        ("click", 1500, 1500),
    ]

    by_self = startup_profile.top_importers(records, limit=2, sort_by="self")
    assert [(r.module, r.self_us) for r in by_self] == [
        ("click", 1500),
        ("typer", 500),
    ]


def test_forbidden_hits_enforces_rules_per_command_class():
    """Deliberate injected forbidden imports are caught per command class."""
    by_name = {spec.name: spec for spec in startup_profile.COMMANDS}

    # Class (a) no_index catches sqlalchemy, numpy, ML stack, and plugin CLIs.
    version_hits = forbidden_hits(
        by_name["--version"],
        {
            "pyrite.cli",
            "sqlalchemy.orm",
            "numpy.typing",
            "torch.nn",
            "sentence_transformers",
            "pyrite_social.cli",
        },
    )
    assert version_hits == {
        "sqlalchemy",
        "numpy",
        "torch",
        "sentence_transformers",
        "pyrite_social.cli",
    }

    # Plugin group `sw --help` allows its own CLI module, catches other plugins and DB/ML.
    sw_hits = forbidden_hits(
        by_name["sw --help"],
        {
            "pyrite_software_kb.cli",
            "pyrite_software_kb.cli.sub",
            "pyrite_social.cli",
            "sqlalchemy",
            "numpy",
        },
    )
    assert sw_hits == {"pyrite_social.cli", "sqlalchemy", "numpy"}

    # Class (b) read and class (c) write allow sqlalchemy, catch numpy/ML/plugin CLIs.
    for cmd_name in ("get", "search", "create"):
        hits = forbidden_hits(
            by_name[cmd_name],
            {"sqlalchemy", "sqlalchemy.orm", "numpy", "torch", "pyrite_zettelkasten.cli"},
        )
        assert hits == {"numpy", "torch", "pyrite_zettelkasten.cli"}, cmd_name


def test_console_script_invocation_prefers_python_script_and_falls_back(tmp_path: Path):
    """Console invocation uses the installed Python console script when present
    and falls back to `-c` for binary launchers or absent scripts."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_python = bin_dir / "python"
    fake_python.write_text("#!/bin/sh\n", encoding="utf-8")

    py_script = bin_dir / "pyrite"
    py_script.write_text(
        "#!/usr/bin/env python3\nimport sys\nfrom pyrite.cli import main\nsys.exit(main())\n",
        encoding="utf-8",
    )

    spec = next(s for s in startup_profile.COMMANDS if s.name == "--version")
    resolved = startup_profile.resolve_console_script("pyrite", executable=fake_python, path_env="")
    assert resolved == py_script
    cmd = startup_profile.build_command(
        spec, ("--version",), importtime=True, executable=fake_python, script_path=resolved
    )
    assert cmd == [str(fake_python), "-X", "importtime", str(py_script), "--version"]

    # A binary launcher (e.g. Windows .exe wrapper) is not passed to `-X importtime`.
    binary_launcher = bin_dir / "pyrite-read"
    binary_launcher.write_bytes(b"MZ\x90\x00binary-launcher")
    assert (
        startup_profile.resolve_console_script("pyrite-read", executable=fake_python, path_env="")
        is None
    )
    read_spec = next(s for s in startup_profile.COMMANDS if s.name == "pyrite-read --help")
    fallback_cmd = startup_profile.build_command(
        read_spec,
        ("--help",),
        importtime=True,
        executable=fake_python,
        script_path=None,
        path_env="",
    )
    assert fallback_cmd[:4] == [str(fake_python), "-X", "importtime", "-c"]
    assert "pyrite.read_cli" in fallback_cmd[4]


@pytest.mark.parametrize(
    ("script_name", "entry_module"),
    [
        ("pyrite", "pyrite.cli"),
        ("pyrite-read", "pyrite.read_cli"),
        ("pyrite-admin", "pyrite.admin_cli"),
    ],
)
def test_installed_console_script_or_launcher_fallback(
    script_name: str,
    entry_module: str,
    tmp_path: Path,
):
    """Keep the installed POSIX scripts mandatory and run each launcher's -c fallback."""
    spec = next(
        s for s in startup_profile.COMMANDS if s.script == script_name and s.args == ("--help",)
    )
    assert spec.entry_module == entry_module
    resolved = startup_profile.resolve_console_script(script_name)
    if os.name == "posix":
        assert resolved is not None, f"Missing installed console script for {script_name!r}"

    cmd = startup_profile.build_command(spec, spec.args, importtime=True)
    if resolved is not None:
        assert resolved.is_file()
        assert cmd == [sys.executable, "-X", "importtime", str(resolved), "--help"]
        # An absent absolute path forces the fallback even with a real script on PATH.
        missing = replace(spec, script=str(tmp_path / script_name))
        cmd = startup_profile.build_command(missing, spec.args, importtime=True)

    assert cmd[:4] == [sys.executable, "-X", "importtime", "-c"]
    _check_invocation(spec, cmd, tmp_path, tmp_path)


def test_startup_profile_script_prints_wall_modules_and_top_importers(tmp_path: Path):
    """End-to-end check of scripts/startup_profile.py in both JSON and text modes
    (verifying shape only, never asserting a millisecond ceiling)."""
    script = REPO_ROOT / "scripts" / "startup_profile.py"
    env = startup_profile.isolated_env(tmp_path / "home", tmp_path / "state")
    (tmp_path / "home").mkdir()
    (tmp_path / "state").mkdir()

    json_proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--command=--version",
            "--runs",
            "1",
            "--top",
            "5",
            "--json",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    assert json_proc.returncode == 0, json_proc.stdout + json_proc.stderr
    data = json.loads(json_proc.stdout)
    assert data["schema_version"] == 1
    assert data["runs"] == 1
    assert len(data["commands"]) == 1
    row = data["commands"][0]
    assert row["command"] == "--version"
    assert row["status"] == "ok"
    assert row["module_count"] > 0
    assert isinstance(row["wall_ms_median"], int | float)
    assert len(row["wall_ms_runs"]) == data["runs"]
    assert len(row["top_importers"]) == 5

    text_proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--command=--version",
            "--runs",
            "1",
            "--top",
            "3",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    assert text_proc.returncode == 0, text_proc.stdout + text_proc.stderr
    assert "wall_ms" in text_proc.stdout
    assert "modules" in text_proc.stdout
    assert "Top 3 importers" in text_proc.stdout
