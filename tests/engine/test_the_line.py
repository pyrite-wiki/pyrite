"""Nothing above the engine line reaches below it, and nothing below calls up."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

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
