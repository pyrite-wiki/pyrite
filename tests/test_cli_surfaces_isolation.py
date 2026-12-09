"""Regression test ensuring ``test_cli_surfaces_through_services._patched()``
does not poison extension CLI ``load_config`` bindings across tests in a worker.

Kept separate from ``test_cli_surfaces_through_services.py`` because that file
carries a module-level ``pytest.mark.control`` marker from #380, which makes
``verify-red`` refuse any newly added test in that module.
"""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.control(
    reason=(
        "the _patched() fix lives in tests/test_cli_surfaces_through_services.py, "
        "a test file that verify-red overlays onto the base alongside this regression test"
    )
)
def test_patched_does_not_poison_extension_cli_load_config():
    """Driving the CLI inside _patched() must not leave extension CLI modules bound to a Mock.

    When ``pyrite.cli.app`` runs, plugin discovery imports extension CLI modules
    such as ``pyrite_software_kb.cli`` which do ``from pyrite.config import
    load_config``. If ``_patched()`` has mocked ``pyrite.config.load_config`` at
    that moment, the newly imported extension binds the temporary Mock forever,
    breaking later tests in the same worker (e.g. ``test_doc_developer_skills.py``).
    """
    script = (
        "import pathlib, tempfile\n"
        "from typer.testing import CliRunner\n"
        "from tests.test_cli_surfaces_through_services import _config, _patched\n"
        "from pyrite.cli import app\n"
        "with tempfile.TemporaryDirectory() as tmpdir:\n"
        "    config = _config(pathlib.Path(tmpdir))\n"
        "    with _patched(config):\n"
        "        CliRunner().invoke(app, ['repo', 'list', '--format', 'json'])\n"
        "import pyrite.config as config_module\n"
        "import pyrite_software_kb.cli as sw_cli\n"
        "assert sw_cli.load_config is config_module.load_config, sw_cli.load_config\n"
        "assert 'return_value' not in repr(sw_cli.load_config)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
