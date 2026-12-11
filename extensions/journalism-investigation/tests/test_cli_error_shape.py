"""CLI error shape for investigation network, evidence-chain, start, and promote-claim (#2320)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from pyrite_journalism_investigation.cli import investigation_app

from pyrite.config import KBConfig
from tests._world import build_world

INV = "inv"


@pytest.fixture
def world(tmp_path: Path):
    """A real world (`tests/_world.py`): config.yaml on disk, read by the CLI."""
    w = build_world(
        tmp_path / "world",
        kbs=[KBConfig(name=INV, path=tmp_path / INV, kb_type="journalism-investigation")],
        rest=False,
    )
    try:
        yield w
    finally:
        w.close()


@pytest.mark.parametrize(
    ("args", "expected_code"),
    [
        (["network", "no-such", "-k", INV], "NOT_FOUND"),
        (["evidence-chain", "no-such", "-k", INV], "NOT_FOUND"),
        (["start", "--title", "", "-k", INV], "VALIDATION_FAILED"),
        (["promote-claim", "no-such", "--edge-type", "ownership", "-k", INV], "ERROR"),
    ],
)
@pytest.mark.parametrize("output_json", [True, False])
def test_investigation_refusal_uses_cli_error_shape(world, args, expected_code, output_json):
    cmd = [*args, "--json"] if output_json else args
    result = world.cli(*cmd, app=investigation_app)
    assert result.exit_code == 1, result.output

    if output_json:
        payload = json.loads(result.stdout)
        assert isinstance(payload["error"], str) and payload["error"]
        assert payload["error_code"] == expected_code
        assert payload["retryable"] is False
    else:
        assert re.search(rf"ERROR \[{re.escape(expected_code)}\]:", result.stdout), result.stdout
