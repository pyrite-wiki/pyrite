"""`pyrite-read` JSON errors carry the canonical shape, `retryable` included (#2756)."""

from __future__ import annotations

import json

from pyrite.config import KBConfig
from pyrite.read_cli import _emit_error
from pyrite.read_cli import app as read_app
from tests._world import build_world


def test_emit_error_json_builds_the_canonical_shape(capsys):
    _emit_error(
        "Entry 'x' not found",
        "json",
        error_code="NOT_FOUND",
        suggestion="try `pyrite search x`",
    )

    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "error": "Entry 'x' not found",
        "error_code": "NOT_FOUND",
        "suggestion": "try `pyrite search x`",
        "retryable": False,
    }


def test_emit_error_json_keeps_extra_and_passes_retryable_through(capsys):
    _emit_error(
        "ambiguous",
        "json",
        error_code="AMBIGUOUS",
        retryable=True,
        extra={"candidate_kbs": ["a"]},
    )

    payload = json.loads(capsys.readouterr().out)
    assert payload["candidate_kbs"] == ["a"]
    assert payload["retryable"] is True
    assert payload["error_code"] == "AMBIGUOUS"


def test_read_cli_get_json_error_includes_retryable(tmp_path):
    world = build_world(
        tmp_path, kbs=[KBConfig(name="sw", path=tmp_path / "kb", kb_type="generic")], rest=False
    )
    try:
        result = world.cli("get", "nope", "-k", "sw", "--format", "json", app=read_app)
    finally:
        world.close()

    payload = json.loads(result.stdout)
    assert result.exit_code == 1
    assert payload["error_code"] == "NOT_FOUND"
    assert payload["retryable"] is False
