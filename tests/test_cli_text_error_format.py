"""CLI human-mode error formatting for `ci`, `import`, and `ids pin` (#2483).

`cli_error` / `cli_error_from` / `cli_context` emit a single-line human error
(`ERROR [CODE]: ...`) only when `output_format == "rich"`; any other value
emits a raw JSON error object on stdout. Commands that accept `--format text`
(`ci`, `ids pin`) must map `"text"` -> `"rich"` on every refusal path, and
`import` (whose `--format` names the *input* file format, not an output format)
must always pass `"rich"` to `cli_context`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyrite.config import KBConfig
from tests._world import build_world

KB = "notes"


def _make_world(tmp_path: Path):
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    (kb_dir / "kb.yaml").write_text(f"name: {KB}\nkb_type: generic\n", encoding="utf-8")
    return build_world(
        tmp_path / "world",
        kbs=[KBConfig(name=KB, path=kb_dir, kb_type="generic")],
        rest=False,
    )


def _assert_human_error(result, expected_code: str) -> None:
    assert result.exit_code != 0, result.output
    out = result.output.strip()
    assert f"ERROR [{expected_code}]:" in out, out
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)


def _clear_ai_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "PYRITE_AI_API_KEY",
        "PYRITE_AI_PROVIDER",
    ):
        monkeypatch.delenv(var, raising=False)


def test_ci_default_text_mode_formats_tier_and_kb_errors_as_human_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pyrite ci` defaults to `--format text`; tier and KB refusals print
    `ERROR [CODE]: ...`, not raw JSON."""
    _clear_ai_env(monkeypatch)
    world = _make_world(tmp_path)
    try:
        tier_res = world.cli("ci", "--tier", "2")
        _assert_human_error(tier_res, "AI_NOT_CONFIGURED")

        kb_res = world.cli("ci", "--kb", "nonexistent")
        _assert_human_error(kb_res, "KB_NOT_FOUND")

        explicit_text = world.cli("ci", "--kb", "nonexistent", "--format", "text")
        _assert_human_error(explicit_text, "KB_NOT_FOUND")
    finally:
        world.close()


@pytest.mark.parametrize(
    ("suffix", "content"),
    [
        (".json", '[{"title": "Imported", "entry_type": "note"}]'),
        (".yaml", "- title: Imported\n  entry_type: note\n"),
        (".md", "---\ntitle: Imported\ntype: note\n---\n\nBody.\n"),
    ],
)
def test_import_formats_kb_errors_as_human_text_regardless_of_input_file_format(
    tmp_path: Path, suffix: str, content: str
) -> None:
    """`pyrite import`'s `--format` is the input file format; unknown-KB refusals
    from `cli_context` must still print `ERROR [KB_NOT_FOUND]: ...`, not JSON."""
    src = tmp_path / f"input{suffix}"
    src.write_text(content, encoding="utf-8")
    world = _make_world(tmp_path)
    try:
        res = world.cli("import", str(src), "-k", "nonexistent")
        _assert_human_error(res, "KB_NOT_FOUND")
    finally:
        world.close()


def test_ids_pin_text_mode_formats_kb_errors_as_human_text(tmp_path: Path) -> None:
    """`pyrite ids pin -k nonexistent --format text` (real write path via
    `cli_context`) prints `ERROR [KB_NOT_FOUND]: ...`, not raw JSON."""
    world = _make_world(tmp_path)
    try:
        res = world.cli("ids", "pin", "-k", "nonexistent", "--format", "text")
        _assert_human_error(res, "KB_NOT_FOUND")
    finally:
        world.close()


@pytest.mark.control(
    reason="--format json on ci and ids pin continues emitting JSON error envelopes"
)
def test_ci_and_ids_pin_json_mode_still_emit_json_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_ai_env(monkeypatch)
    world = _make_world(tmp_path)
    try:
        tier_res = world.cli("ci", "--tier", "2", "--format", "json")
        assert tier_res.exit_code != 0
        assert json.loads(tier_res.stdout)["error_code"] == "AI_NOT_CONFIGURED"

        kb_res = world.cli("ci", "--kb", "nonexistent", "--format", "json")
        assert kb_res.exit_code != 0
        assert json.loads(kb_res.stdout)["error_code"] == "KB_NOT_FOUND"

        pin_res = world.cli("ids", "pin", "-k", "nonexistent", "--format", "json")
        assert pin_res.exit_code != 0
        assert json.loads(pin_res.stdout)["error_code"] == "KB_NOT_FOUND"
    finally:
        world.close()
