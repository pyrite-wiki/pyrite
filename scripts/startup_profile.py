#!/usr/bin/env python3
"""Measure CLI startup wall time, imported module count, and top importers (#2567).

Runs each representative Pyrite CLI command in a fresh subprocess with throwaway
``HOME``, ``PYRITE_CONFIG_DIR`` and ``PYRITE_DATA_DIR`` (and a throwaway 1-entry
KB for index commands). Wall time is the median of ``--runs`` plain console
invocations; module count and top importers come from ``python -X importtime``.

Note: ``python -m pyrite`` does not exist (there is no ``pyrite/__main__.py``).
This script runs the installed console script (``pyrite``, ``pyrite-read``,
``pyrite-admin``) directly under ``sys.executable``, falling back to ``-c``
only when a text Python console script is absent (such as a Windows ``.exe``
launcher).

Usage:
    .venv/bin/python scripts/startup_profile.py
    .venv/bin/python scripts/startup_profile.py --runs 7 --top 10
    .venv/bin/python scripts/startup_profile.py --command=--version --command=get --json

Exit codes:
    0  all selected commands succeeded (or skipped a missing optional extension)
    1  a profiled command failed or timed out
    2  invalid arguments

Stdlib only.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEMO_KB_NAME = "demo"
DEMO_ENTRY_ID = "startup-entry"
DEMO_ENTRY_NEEDLE = "StartupNeedle"

_IMPORTTIME_RE = re.compile(
    r"^import time:\s*(?P<self_us>\d+)\s*\|\s*(?P<cum_us>\d+)\s*\|\s*(?P<module>\S+)\s*$"
)


@dataclass(frozen=True)
class CommandSpec:
    """One representative CLI command profiled by this script and the startup ratchet."""

    name: str
    script: str
    entry_module: str
    args: tuple[str, ...]
    command_class: str  # "no_index", "read", or "write"
    needs_kb: bool = False
    required_extension: str | None = None
    own_cli_module: str | None = None


@dataclass(frozen=True)
class ImportRecord:
    """One module entry parsed from CPython ``-X importtime`` stderr."""

    module: str
    self_us: int
    cumulative_us: int


COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec(
        name="--version",
        script="pyrite",
        entry_module="pyrite.cli",
        args=("--version",),
        command_class="no_index",
    ),
    CommandSpec(
        name="--help",
        script="pyrite",
        entry_module="pyrite.cli",
        args=("--help",),
        command_class="no_index",
    ),
    CommandSpec(
        name="sw --help",
        script="pyrite",
        entry_module="pyrite.cli",
        args=("sw", "--help"),
        command_class="no_index",
        required_extension="pyrite_software_kb",
        own_cli_module="pyrite_software_kb.cli",
    ),
    CommandSpec(
        name="get",
        script="pyrite",
        entry_module="pyrite.cli",
        args=("get", DEMO_ENTRY_ID, "-k", DEMO_KB_NAME, "--format", "json"),
        command_class="read",
        needs_kb=True,
    ),
    CommandSpec(
        name="search",
        script="pyrite",
        entry_module="pyrite.cli",
        args=("search", DEMO_ENTRY_NEEDLE, "-k", DEMO_KB_NAME, "--format", "json"),
        command_class="read",
        needs_kb=True,
    ),
    CommandSpec(
        name="create",
        script="pyrite",
        entry_module="pyrite.cli",
        args=(
            "create",
            "-k",
            DEMO_KB_NAME,
            "-t",
            "note",
            "--title",
            "Startup Probe {run}",
            "--body",
            "Probe body.",
            "--format",
            "json",
        ),
        command_class="write",
        needs_kb=True,
    ),
    CommandSpec(
        name="pyrite-read --help",
        script="pyrite-read",
        entry_module="pyrite.read_cli",
        args=("--help",),
        command_class="no_index",
    ),
    CommandSpec(
        name="pyrite-admin --help",
        script="pyrite-admin",
        entry_module="pyrite.admin_cli",
        args=("--help",),
        command_class="no_index",
    ),
)


def render_args(spec: CommandSpec, *, run_id: int = 0) -> tuple[str, ...]:
    """Expand ``{run}`` placeholders so repeated write runs never collide on entry ID."""
    return tuple(arg.format(run=run_id) if "{run}" in arg else arg for arg in spec.args)


def _is_python_script(path: Path) -> bool:
    """True when ``path`` is a readable text script with a ``#!`` shebang (not a binary)."""
    try:
        if not path.is_file():
            return False
        head = path.read_bytes()[:512]
    except OSError:
        return False
    return head.startswith(b"#!") and b"\x00" not in head


def resolve_console_script(
    script_name: str,
    *,
    executable: str | Path | None = None,
    path_env: str | None = None,
) -> Path | None:
    """Locate a text Python console script for the active interpreter, or None."""
    exe = Path(executable or sys.executable)
    candidates: list[Path] = [exe.parent / script_name]
    resolved_parent = exe.resolve().parent
    if resolved_parent != exe.parent:
        candidates.append(resolved_parent / script_name)
    for candidate in candidates:
        if _is_python_script(candidate):
            return candidate
    found = shutil.which(script_name, path=path_env)
    if found:
        found_path = Path(found)
        if _is_python_script(found_path):
            return found_path
    return None


def build_command(
    spec: CommandSpec,
    args: Sequence[str],
    *,
    importtime: bool = False,
    executable: str | Path | None = None,
    script_path: Path | None = None,
    path_env: str | None = None,
) -> list[str]:
    """Build subprocess argv for ``spec``, preferring the installed console script."""
    exe = str(executable or sys.executable)
    prefix = [exe, "-X", "importtime"] if importtime else [exe]
    resolved = (
        script_path
        if script_path is not None
        else resolve_console_script(spec.script, executable=exe, path_env=path_env)
    )
    if resolved is not None:
        return [*prefix, str(resolved), *args]
    argv = [spec.script, *args]
    code = (
        f"import sys; sys.argv = {argv!r}; from {spec.entry_module} import main; sys.exit(main())"
    )
    return [*prefix, "-c", code]


def isolated_env(home_dir: Path, state_dir: Path) -> dict[str, str]:
    """Subprocess env with throwaway HOME, PYRITE_CONFIG_DIR and PYRITE_DATA_DIR."""
    # Ambient settings such as PYRITE_SEARCH_MODE and PYRITE_FORMAT can change
    # the imports or the command's response even with an empty config directory.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "PYRITE_"))}
    env["PYTHONIOENCODING"] = "utf-8"  # Rich help goes through pipes, including on Windows.
    env["HOME"] = str(home_dir)
    env["USERPROFILE"] = str(home_dir)
    env["PYRITE_CONFIG_DIR"] = str(state_dir)
    env["PYRITE_DATA_DIR"] = str(state_dir)
    env["HF_HUB_OFFLINE"] = "1"
    env["COLUMNS"] = "80"
    env["TERMINAL_WIDTH"] = "80"
    env["TERM"] = "xterm-256color"
    env["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"
    for colour_var in ("FORCE_COLOR", "PY_COLORS", "NO_COLOR", "TTY_COMPATIBLE"):
        env.pop(colour_var, None)
    return env


def prepare_temp_kb(
    root: Path,
    *,
    executable: str | Path | None = None,
    timeout: float = 60.0,
) -> tuple[Path, Path]:
    """Create a throwaway HOME, state dir, 1-entry KB, and its built index."""
    home_dir = root / "home"
    state_dir = root / "state"
    kb_dir = root / "demo-kb"
    home_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    kb_dir.mkdir(parents=True, exist_ok=True)

    (kb_dir / "kb.yaml").write_text(f"name: {DEMO_KB_NAME}\n", encoding="utf-8")
    (kb_dir / f"{DEMO_ENTRY_ID}.md").write_text(
        f"---\nid: {DEMO_ENTRY_ID}\ntitle: {DEMO_ENTRY_NEEDLE}\ntype: note\n---\n"
        f"{DEMO_ENTRY_NEEDLE} body.\n",
        encoding="utf-8",
    )
    (state_dir / "config.yaml").write_text(
        'version: "1.0"\n'
        "knowledge_bases:\n"
        f"  - name: {DEMO_KB_NAME}\n"
        f"    path: {json.dumps(str(kb_dir))}\n"
        "    kb_type: generic\n",
        encoding="utf-8",
    )

    env = isolated_env(home_dir, state_dir)
    index_spec = CommandSpec(
        name="index-build",
        script="pyrite",
        entry_module="pyrite.cli",
        args=("index", "build", "-k", DEMO_KB_NAME, "--no-embed"),
        command_class="write",
    )
    cmd = build_command(index_spec, index_spec.args, importtime=False, executable=executable)
    proc = subprocess.run(
        cmd,
        cwd=home_dir,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Failed to index throwaway KB (exit {proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
        )
    return home_dir, state_dir


def parse_importtime(stderr: str) -> list[ImportRecord]:
    """Parse CPython ``-X importtime`` stderr lines into structured records."""
    records: list[ImportRecord] = []
    for line in stderr.splitlines():
        match = _IMPORTTIME_RE.match(line)
        if match:
            records.append(
                ImportRecord(
                    module=match.group("module"),
                    self_us=int(match.group("self_us")),
                    cumulative_us=int(match.group("cum_us")),
                )
            )
    return records


def imported_modules(records: Sequence[ImportRecord]) -> set[str]:
    """Distinct module names seen in ``-X importtime`` records."""
    return {record.module for record in records}


def top_importers(
    records: Sequence[ImportRecord],
    *,
    limit: int = 10,
    sort_by: str = "cumulative",
) -> list[ImportRecord]:
    """Return the heaviest ``limit`` imported modules, deduplicated by module name."""
    if limit <= 0:
        return []
    by_module: dict[str, tuple[int, int]] = {}
    for rec in records:
        prev_self, prev_cum = by_module.get(rec.module, (0, 0))
        by_module[rec.module] = (prev_self + rec.self_us, max(prev_cum, rec.cumulative_us))
    merged = [
        ImportRecord(module=mod, self_us=self_us, cumulative_us=cum_us)
        for mod, (self_us, cum_us) in by_module.items()
    ]
    if sort_by == "self":
        merged.sort(key=lambda r: (-r.self_us, -r.cumulative_us, r.module))
    else:
        merged.sort(key=lambda r: (-r.cumulative_us, -r.self_us, r.module))
    return merged[:limit]


def profile_command(
    spec: CommandSpec,
    *,
    home_dir: Path,
    state_dir: Path,
    runs: int,
    top: int,
    sort_by: str,
    timeout: float,
    executable: str | Path | None = None,
) -> dict[str, Any]:
    """Measure one command's wall ms (median of ``runs``), module count, and top importers."""
    if spec.required_extension and importlib.util.find_spec(spec.required_extension) is None:
        return {
            "command": spec.name,
            "command_class": spec.command_class,
            "status": "skipped",
            "reason": f"{spec.required_extension} extension is not installed",
            "wall_ms_median": None,
            "wall_ms_runs": [],
            "module_count": None,
            "top_importers": [],
            "console_script": None,
        }

    env = isolated_env(home_dir, state_dir)
    script_path = resolve_console_script(spec.script, executable=executable)

    wall_runs: list[float] = []
    for idx in range(runs):
        args = render_args(spec, run_id=idx)
        cmd = build_command(
            spec,
            args,
            importtime=False,
            executable=executable,
            script_path=script_path,
        )
        t0 = time.perf_counter()
        proc = subprocess.run(
            cmd,
            cwd=home_dir,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=timeout,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if proc.returncode != 0:
            return {
                "command": spec.name,
                "command_class": spec.command_class,
                "status": "error",
                "error": f"exit {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:400]}",
                "wall_ms_median": None,
                "wall_ms_runs": [round(v, 2) for v in wall_runs],
                "module_count": None,
                "top_importers": [],
                "console_script": str(script_path) if script_path else None,
            }
        wall_runs.append(elapsed_ms)

    import_args = render_args(spec, run_id=runs)
    import_cmd = build_command(
        spec,
        import_args,
        importtime=True,
        executable=executable,
        script_path=script_path,
    )
    import_proc = subprocess.run(
        import_cmd,
        cwd=home_dir,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=timeout,
    )
    if import_proc.returncode != 0:
        return {
            "command": spec.name,
            "command_class": spec.command_class,
            "status": "error",
            "error": (
                f"-X importtime exit {import_proc.returncode}: "
                f"{(import_proc.stderr or import_proc.stdout).strip()[:400]}"
            ),
            "wall_ms_median": round(statistics.median(wall_runs), 2),
            "wall_ms_runs": [round(v, 2) for v in wall_runs],
            "module_count": None,
            "top_importers": [],
            "console_script": str(script_path) if script_path else None,
        }

    records = parse_importtime(import_proc.stderr)
    modules = imported_modules(records)
    ranked = top_importers(records, limit=top, sort_by=sort_by)

    return {
        "command": spec.name,
        "command_class": spec.command_class,
        "status": "ok",
        "wall_ms_median": round(statistics.median(wall_runs), 2),
        "wall_ms_runs": [round(v, 2) for v in wall_runs],
        "module_count": len(modules),
        "top_importers": [
            {
                "module": rec.module,
                "cumulative_ms": round(rec.cumulative_us / 1000.0, 2),
                "self_ms": round(rec.self_us / 1000.0, 2),
            }
            for rec in ranked
        ],
        "console_script": str(script_path) if script_path else None,
    }


def format_report(results: Sequence[dict[str, Any]], *, runs: int, top: int, sort_by: str) -> str:
    """Render a human-readable startup summary table and top importers list."""
    lines = [
        f"CLI startup profile (median of {runs} run(s); imports from python -X importtime)",
        "",
        f"{'command':<20}  {'wall_ms':>8}  {'modules':>7}  status",
        f"{'-' * 20}  {'-' * 8}  {'-' * 7}  {'-' * 10}",
    ]
    for row in results:
        wall = f"{row['wall_ms_median']:.1f}" if row["wall_ms_median"] is not None else "-"
        mods = str(row["module_count"]) if row["module_count"] is not None else "-"
        status = row["status"]
        if status == "skipped":
            status = f"skipped ({row.get('reason', '')})"
        elif status == "error":
            status = f"error ({row.get('error', '')})"
        lines.append(f"{row['command']:<20}  {wall:>8}  {mods:>7}  {status}")

    if top > 0:
        lines.append("")
        lines.append(f"Top {top} importers (by {sort_by} ms):")
        for row in results:
            if row["status"] != "ok":
                continue
            lines.append(
                f"[{row['command']}] ({row['module_count']} modules, "
                f"{row['wall_ms_median']:.1f} ms wall)"
            )
            for item in row["top_importers"]:
                lines.append(
                    f"  {item['cumulative_ms']:>7.2f} ms cum  "
                    f"{item['self_ms']:>7.2f} ms self  {item['module']}"
                )
    return "\n".join(lines)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    known_names = [spec.name for spec in COMMANDS]
    parser = argparse.ArgumentParser(
        description=(
            "Measure Pyrite CLI startup wall time (median of N), imported module count, "
            "and top importers under python -X importtime."
        )
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=5,
        help="Number of timed runs per command for median wall ms (default: 5).",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=10,
        help="Number of top importers to print per command (default: 10).",
    )
    parser.add_argument(
        "--sort",
        choices=("cumulative", "self"),
        default="cumulative",
        help="Sort top importers by cumulative or self import time (default: cumulative).",
    )
    parser.add_argument(
        "--command",
        action="append",
        dest="commands",
        choices=known_names,
        help=(
            "Limit profiling to named command(s); repeatable "
            "(use --command=--version for leading dashes)."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="Per-subprocess timeout in seconds (default: 60).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON instead of the text table.",
    )
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be >= 1")
    if args.top < 0:
        parser.error("--top must be >= 0")
    if args.timeout <= 0:
        parser.error("--timeout must be > 0")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    selected = (
        [spec for spec in COMMANDS if spec.name in set(args.commands)]
        if args.commands
        else list(COMMANDS)
    )

    with tempfile.TemporaryDirectory(prefix="pyrite-startup-profile-") as tmp:
        root = Path(tmp)
        if any(spec.needs_kb for spec in selected):
            try:
                home_dir, state_dir = prepare_temp_kb(root, timeout=args.timeout)
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 1
        else:
            home_dir = root / "home"
            state_dir = root / "state"
            home_dir.mkdir()
            state_dir.mkdir()

        results: list[dict[str, Any]] = []
        for spec in selected:
            try:
                row = profile_command(
                    spec,
                    home_dir=home_dir,
                    state_dir=state_dir,
                    runs=args.runs,
                    top=args.top,
                    sort_by=args.sort,
                    timeout=args.timeout,
                )
            except subprocess.TimeoutExpired:
                row = {
                    "command": spec.name,
                    "command_class": spec.command_class,
                    "status": "error",
                    "error": f"timed out after {args.timeout:g}s",
                    "wall_ms_median": None,
                    "wall_ms_runs": [],
                    "module_count": None,
                    "top_importers": [],
                    "console_script": None,
                }
            results.append(row)

    if args.as_json:
        payload = {
            "schema_version": 1,
            "python": sys.version.split()[0],
            "runs": args.runs,
            "top": args.top,
            "sort": args.sort,
            "commands": results,
        }
        print(json.dumps(payload, indent=2))
    else:
        print(format_report(results, runs=args.runs, top=args.top, sort_by=args.sort))

    return 1 if any(row["status"] == "error" for row in results) else 0


if __name__ == "__main__":
    sys.exit(main())
