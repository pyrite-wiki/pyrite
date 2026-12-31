"""Nothing above the engine line reaches below it, and nothing below calls up."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import startup_profile

ENGINE = Path(__file__).resolve().parents[2] / "pyrite" / "engine"
#: Below the line, or a way round it.
BELOW = ("storage", "sqlite3", "sqlalchemy", "services", "server", "cli")
#: The native engine is what is below: the one module that may.
NATIVE = "native.py"


def imported(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            found |= {base} | {f"{base}.{a.name}".strip(".") for a in node.names}
        elif isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
    return {name.removeprefix("pyrite.") for name in found}


@pytest.mark.parametrize("path", sorted(p for p in ENGINE.glob("*.py") if p.name != NATIVE))
def test_the_interface_knows_no_storage_and_no_surface(path):
    reached = {n for n in imported(path) if n.split(".")[0] in BELOW}
    assert not reached


def test_the_native_engine_calls_no_surface_and_no_plugin():
    reached = imported(ENGINE / NATIVE)
    assert not {n for n in reached if n.split(".")[0] in ("server", "cli", "plugins")}


@pytest.mark.parametrize("asked", ["--version", "--help"])
def test_a_start_of_the_cli_loads_no_engine_and_no_query_compiler(asked):
    """Every command pays for what a start loads; `test_cli_startup_budget.py`
    counts modules, and the count passes on one Python and fails on another."""
    script = (
        "import sys\nfrom pyrite.cli import main\nsys.argv = ['pyrite', sys.argv[1]]\n"
        "try:\n    main()\nexcept SystemExit:\n    pass\n"
        "print('\\nLOADED', *(m for m in sys.modules if m.startswith(('pyrite.engine', 'pyrite.protocols'))))"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, asked], capture_output=True, text=True, timeout=60
    )
    assert done.stdout.splitlines()[-1].split() == ["LOADED"], done.stderr


@pytest.mark.parametrize("name", ["get", "search", "create"])
def test_a_command_with_no_clause_loads_no_query_compiler(name, tmp_path):
    spec = next(s for s in startup_profile.COMMANDS if s.name == name)
    home, state = startup_profile.prepare_temp_kb(tmp_path, timeout=60.0)
    command = startup_profile.build_command(
        spec, startup_profile.render_args(spec, run_id=0), importtime=True
    )
    done = subprocess.run(
        command,
        cwd=home,
        env=startup_profile.isolated_env(home, state),
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    loaded = startup_profile.imported_modules(startup_profile.parse_importtime(done.stderr))
    asked = {"compile", "query", "where", "graph"}
    assert not {f"pyrite.protocols.{m}" for m in asked} & loaded
    assert not {m for m in loaded if m.startswith("pyrite.engine")}
