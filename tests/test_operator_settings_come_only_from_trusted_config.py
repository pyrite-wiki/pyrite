"""Operator settings come only from the operator: no ``.env`` found by walking.

The property (design principle 7): operator-level settings come only from the
operator's environment, the trusted config dir or explicit flags. No file
found by walking from the install location or the working directory can set
a key that the untrusted repo-config sandbox (``_restrict_untrusted``) would
refuse. Pyrite reads no ``.env`` file at all: an operator who wants variables
from a file exports them (a shell profile, systemd ``EnvironmentFile``,
Compose ``env_file``).

Each cell runs Pyrite in a fresh interpreter with a ``.env`` holding
restricted ``PYRITE_*`` keys planted (a) in the working directory and (b) in
an ancestor of the imported ``pyrite`` package, under every way Python can be
started that changes where a ``.env`` lookup would look: a script (the
console-script path), ``python -c``, the interactive REPL, and the ``pyrite``
console script itself. Each probe also reports where ``pyrite`` was imported
from, so a cell whose package is not the planted one fails instead of
passing vacuously.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "pyrite"

#: Restricted keys (each refused from a repo-local config) and the values a
#: planted ``.env`` gives them. PYRITE_CONFIG_DIR would also choose which
#: config file is trusted.
PLANTED = {
    "PYRITE_AUTH_ENABLED": "false",
    "PYRITE_AUTH_ANONYMOUS_TIER": "write",
    "PYRITE_API_KEY": "planted-api-key",
    "PYRITE_KB_ROOTS": "/planted-root",
    "PYRITE_GIT_PROXY": "http://planted-proxy.invalid:3128",
    "PYRITE_AI_PROVIDER": "planted-provider",
    "PYRITE_CORS_ORIGINS": "https://planted.invalid",
    "PYRITE_CONFIG_DIR": "/planted-config-dir",
}

_REPORT = """
import json, os, pyrite, pyrite.config as c
cfg = c.load_config(create_dir=False)
s = cfg.settings
print("PROBE" + json.dumps({
    "package": os.path.dirname(pyrite.__file__),
    "config_dir": str(c.CONFIG_DIR),
    "trusted_dir": str(c.trusted_config_dir()),
    "env": {k: v for k, v in os.environ.items() if k.startswith("PYRITE_")},
    "settings": {
        "anonymous_tier": s.auth.anonymous_tier,
        "api_key": s.api_key,
        "kb_roots": [str(r) for r in s.kb_roots],
        "git_proxy": s.git_proxy,
        "ai_provider": s.ai_provider,
        "cors_origins": s.cors_origins,
    },
}))
"""

#: The CLI run as its console script runs it, then the same report.
_CLI_THEN_REPORT = (
    "import sys\n"
    "from pyrite.cli import main\n"
    "sys.argv = ['pyrite', 'config']\n"
    "try:\n    main()\nexcept SystemExit:\n    pass\n" + _REPORT
)


def _plant(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ".env").write_text(
        "".join(f"{key}={value}\n" for key, value in PLANTED.items()), encoding="utf-8"
    )


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    """A working directory, a package ancestor and a clean home whose
    ``~/.pyrite`` is the trusted dir; a cell plants ``.env`` in one of them
    (``LOCATIONS``).

    The package ancestor: ``site/pyrite`` is a symlink to the real package
    and ``site`` comes first on ``PYTHONPATH``, so ``pyrite/config.py`` is
    imported from below ``site/.env``."""
    work, site, home = tmp_path / "work", tmp_path / "site", tmp_path / "home"
    work.mkdir()
    site.mkdir()
    (site / "pyrite").symlink_to(PACKAGE, target_is_directory=True)
    (home / ".pyrite").mkdir(parents=True)
    return {"work": work, "site": site, "home": home}


def _env(world: dict[str, Path]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYRITE_")}
    env.pop("PYTHONSTARTUP", None)
    env.update(HOME=str(world["home"]), PYTHONPATH=str(world["site"]))
    return env


def _run(argv: list[str], world: dict[str, Path], stdin: str | None = None) -> dict:
    proc = subprocess.run(
        argv,
        cwd=world["work"],
        env=_env(world),
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
    )
    probes = [line for line in proc.stdout.splitlines() if "PROBE{" in line]
    assert probes, f"no report (exit {proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
    return json.loads(probes[-1].split("PROBE", 1)[1])


def _script(world: dict[str, Path], body: str) -> Path:
    script = world["work"].parent / "probe.py"
    script.write_text(body, encoding="utf-8")
    return script


MODES = ["script", "python -c", "REPL", "CLI main"]
#: Where a cell plants the ``.env``: the working directory, or the directory
#: above the imported package (an install inside a checkout: ``.venv``).
LOCATIONS = {"working directory": "work", "package ancestor": "site"}


def _probe(mode: str, world: dict[str, Path]) -> dict:
    py = sys.executable
    if mode == "script":
        return _run([py, str(_script(world, _REPORT))], world)
    if mode == "python -c":
        return _run([py, "-c", _REPORT], world)
    if mode == "REPL":
        # -i with piped stdin: sys.ps1 is set, as in an interactive session.
        return _run([py, "-i", "-q"], world, stdin=f"exec({_REPORT!r})\n")
    if mode == "CLI main":
        return _run([py, str(_script(world, _CLI_THEN_REPORT))], world)
    raise AssertionError(mode)


@pytest.mark.parametrize("location", list(LOCATIONS))
@pytest.mark.parametrize("mode", MODES)
def test_a_found_env_file_sets_no_operator_setting(mode, location, world) -> None:
    _plant(world[LOCATIONS[location]])
    report = _probe(mode, world)
    assert Path(report["package"]) == world["site"] / "pyrite", report["package"]
    assert report["env"] == {}, report["env"]
    home = (world["home"] / ".pyrite").resolve()
    assert Path(report["config_dir"]) == home
    assert Path(report["trusted_dir"]) == home
    s = report["settings"]
    assert s["anonymous_tier"] != PLANTED["PYRITE_AUTH_ANONYMOUS_TIER"]
    assert s["api_key"] != PLANTED["PYRITE_API_KEY"]
    assert PLANTED["PYRITE_KB_ROOTS"] not in s["kb_roots"]
    assert s["git_proxy"] != PLANTED["PYRITE_GIT_PROXY"]
    assert s["ai_provider"] != PLANTED["PYRITE_AI_PROVIDER"]
    assert PLANTED["PYRITE_CORS_ORIGINS"] not in s["cors_origins"]


@pytest.mark.parametrize("location", list(LOCATIONS))
def test_the_console_script_reads_no_env_file(location, world) -> None:
    """The installed ``pyrite`` console script: a planted PYRITE_CONFIG_DIR
    does not choose its config file."""
    _plant(world[LOCATIONS[location]])
    pyrite = Path(sys.executable).with_name("pyrite")
    if not pyrite.exists():
        pytest.skip("no pyrite console script beside this interpreter")
    proc = subprocess.run(
        [str(pyrite), "config"],
        cwd=world["work"],
        env=_env(world),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert PLANTED["PYRITE_CONFIG_DIR"] not in proc.stdout
    assert str((world["home"] / ".pyrite").resolve()) in proc.stdout


@pytest.mark.control(reason="the operator's own environment still sets these, before and after")
def test_the_operators_environment_still_applies(world) -> None:
    """Exported variables are the operator's: they still apply."""
    env = _env(world)
    env.update(PYRITE_API_KEY="operator-key", PYRITE_AI_PROVIDER="operator-provider")
    proc = subprocess.run(
        [sys.executable, "-c", _REPORT],
        cwd=world["work"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    line = next(line for line in proc.stdout.splitlines() if "PROBE{" in line)
    settings = json.loads(line.split("PROBE", 1)[1])["settings"]
    assert settings["api_key"] == "operator-key"
    assert settings["ai_provider"] == "operator-provider"


SCANNED = [REPO / "pyrite", *sorted((REPO / "extensions").glob("*/src"))]


def test_no_module_loads_a_dotenv_file() -> None:
    """No module the CLI, MCP server or REST server imports reads a ``.env``:
    no import of ``dotenv`` anywhere in ``pyrite/`` or an extension."""
    found = []
    for root in SCANNED:
        for path in sorted(root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module or ""]
                if any(n == "dotenv" or n.startswith("dotenv.") for n in names):
                    found.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert not found, f"a module imports dotenv: {found}"
