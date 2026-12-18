"""`pyrite init -t software --agents-md` writes the project-memory block into AGENTS.md (#1903).

Guest-file contract (`kb/standards/pyrite-is-a-guest-in-state-it-does-not-own.md`):
- Default (no `--agents-md`): prints the block, writes nothing to `AGENTS.md`.
- With `--agents-md`: appends a delimited block to `./AGENTS.md` atomically,
  keeping every existing byte verbatim (including CRLF and UTF-8 BOM), leaving
  `CLAUDE.md` untouched, treating either the delimited block or a hand-pasted
  `## Project memory (Pyrite)` section as already present (idempotent no-op),
  and refusing read-only, non-UTF-8, or dangling-symlink files untouched.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from pyrite.cli.agent_instructions import (
    SOFTWARE_AGENT_INSTRUCTIONS_TEMPLATE,
    render_software_agent_instructions,
)

REPO = Path(__file__).resolve().parents[1]
HOWTO = REPO / "docs" / "agent-instructions.md"


def _run_init(world, *extra_args: str, fmt: str = "json"):
    return world.cli(
        "init",
        "-t",
        "software",
        "-p",
        "kb",
        "--name",
        "demo-sw",
        "--format",
        fmt,
        *extra_args,
    )


@pytest.mark.cli
@pytest.mark.parametrize("fmt", ["json", "rich"])
def test_init_agents_md_creates_file_in_fresh_dir(cli_world, tmp_path, monkeypatch, fmt):
    repo = tmp_path / "fresh"
    repo.mkdir()
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    res = _run_init(world, "--agents-md", fmt=fmt)
    assert res.exit_code == 0, res.output

    agents = repo / "AGENTS.md"
    assert agents.is_file()
    content = agents.read_text(encoding="utf-8")
    expected_block = render_software_agent_instructions("demo-sw", repo / "kb", cwd=repo)
    assert "<!-- pyrite:project-memory:begin -->" in content
    assert "<!-- pyrite:project-memory:end -->" in content
    assert expected_block in content
    assert content.endswith("\n")

    if fmt == "json":
        payload = json.loads(res.stdout)
        assert payload["status"] == "created"
        assert payload["agents_md"]["status"] == "created"
        assert Path(payload["agents_md"]["path"]).resolve() == agents.resolve()
    else:
        assert "AGENTS.md" in res.stdout


@pytest.mark.cli
@pytest.mark.parametrize(
    ("regime", "initial_bytes", "expected_nl"),
    [
        (
            "present_lf_trailing_nl",
            b"# Project\n\nExisting rules.\n",
            b"\n",
        ),
        (
            "present_lf_no_trailing_nl",
            b"# Project\n\nNo trailing newline",
            b"\n",
        ),
        (
            "present_crlf",
            b"# Project\r\n\r\nCRLF rules.\r\n",
            b"\r\n",
        ),
        (
            "present_utf8_bom_crlf",
            b"\xef\xbb\xbf# Project\r\n\r\nBOM + CRLF.\r\n",
            b"\r\n",
        ),
    ],
)
def test_init_agents_md_appends_preserving_existing_bytes_and_line_endings(
    cli_world, tmp_path, monkeypatch, regime, initial_bytes, expected_nl
):
    repo = tmp_path / regime
    repo.mkdir()
    agents = repo / "AGENTS.md"
    agents.write_bytes(initial_bytes)
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    res = _run_init(world, "--agents-md", fmt="json")
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["agents_md"]["status"] == "appended"

    after = agents.read_bytes()
    # Guest Property 3: existing bytes come back byte-for-byte identical.
    assert after.startswith(initial_bytes)
    appended = after[len(initial_bytes) :]
    assert b"<!-- pyrite:project-memory:begin -->" in appended
    assert b"<!-- pyrite:project-memory:end -->" in appended
    assert b"The KB `demo-sw` lives in `kb`." in appended
    if expected_nl == b"\r\n":
        # No bare LF inside the appended block when the file uses CRLF.
        assert b"\n" not in appended.replace(b"\r\n", b"")
    else:
        assert b"\r\n" not in appended

    # Rerun is a byte-identical no-op that says so.
    res2 = _run_init(world, "--agents-md", fmt="json")
    assert res2.exit_code == 0, res2.output
    payload2 = json.loads(res2.stdout)
    assert payload2["status"] == "exists"
    assert payload2["agents_md"]["status"] == "already_present"
    assert agents.read_bytes() == after


@pytest.mark.cli
@pytest.mark.parametrize("kind", ["marked", "hand_pasted"])
def test_init_agents_md_is_noop_when_block_already_present(cli_world, tmp_path, monkeypatch, kind):
    repo = tmp_path / f"existing-{kind}"
    repo.mkdir()
    agents = repo / "AGENTS.md"
    if kind == "marked":
        original = (
            b"# Project\n\n"
            b"<!-- pyrite:project-memory:begin -->\n"
            b"## Project memory (Pyrite)\n\n"
            b"- Custom user note.\n"
            b"<!-- pyrite:project-memory:end -->\n"
        )
    else:
        original = (
            "# Project\n\n"
            + SOFTWARE_AGENT_INSTRUCTIONS_TEMPLATE.replace("<kb>", "custom").replace(
                "<kb-dir>", "docs/kb"
            )
            + "\n"
        ).encode("utf-8")
    agents.write_bytes(original)
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    res = _run_init(world, "--agents-md", fmt="json")
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["agents_md"]["status"] == "already_present"
    assert agents.read_bytes() == original

    # Rich output also says the file was left unchanged.
    res_rich = _run_init(world, "--agents-md", fmt="rich")
    assert res_rich.exit_code == 0, res_rich.output
    assert "already" in res_rich.stdout.lower()
    assert agents.read_bytes() == original


@pytest.mark.cli
def test_init_agents_md_leaves_claude_md_importing_agents_md_untouched(
    cli_world, tmp_path, monkeypatch
):
    repo = tmp_path / "claude-imports"
    repo.mkdir()
    claude_md = repo / "CLAUDE.md"
    claude_bytes = b"@AGENTS.md\n\n# Claude-specific notes\n"
    claude_md.write_bytes(claude_bytes)
    agents = repo / "AGENTS.md"
    agents_bytes = b"# Shared agent rules\n"
    agents.write_bytes(agents_bytes)
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    res = _run_init(world, "--agents-md", fmt="json")
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout)["agents_md"]["status"] == "appended"
    assert claude_md.read_bytes() == claude_bytes
    assert agents.read_bytes().startswith(agents_bytes)
    assert "## Project memory (Pyrite)" in agents.read_text(encoding="utf-8")


@pytest.mark.cli
@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses read-only mode bits")
def test_init_agents_md_refuses_read_only_file_untouched(cli_world, tmp_path, monkeypatch):
    repo = tmp_path / "readonly"
    repo.mkdir()
    agents = repo / "AGENTS.md"
    original = b"# Locked instructions\n"
    agents.write_bytes(original)
    agents.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])
    try:
        res = _run_init(world, "--agents-md", fmt="json")
        # KB was created, AGENTS.md write refused -> partial exit (3), file untouched.
        assert res.exit_code == 3, res.output
        payload = json.loads(res.stdout)
        assert payload["status"] == "created"
        assert payload["agents_md"]["status"] == "error"
        assert payload["agents_md"]["error_code"] == "UNSAFE_DESTINATION"
        assert "read-only" in payload["agents_md"]["error"].lower()
        assert agents.read_bytes() == original
        assert (repo / "kb" / "kb.yaml").is_file()
    finally:
        agents.chmod(0o644)


@pytest.mark.cli
def test_init_agents_md_follows_valid_symlink_and_refuses_dangling_symlink(
    cli_world, tmp_path, monkeypatch
):
    # Valid symlink stays a symlink and updates target.
    repo = tmp_path / "valid-link"
    repo.mkdir()
    real_target = repo / "docs" / "AGENTS.md"
    real_target.parent.mkdir()
    real_target.write_bytes(b"# Real target\n")
    link = repo / "AGENTS.md"
    link.symlink_to(real_target)
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    res = _run_init(world, "--agents-md", fmt="json")
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["agents_md"]["status"] == "appended"
    assert Path(payload["agents_md"]["written_to"]).resolve() == real_target.resolve()
    assert link.is_symlink()
    assert real_target.read_bytes().startswith(b"# Real target\n")
    assert "## Project memory (Pyrite)" in real_target.read_text(encoding="utf-8")

    # Dangling symlink is refused untouched.
    repo2 = tmp_path / "dangling-link"
    repo2.mkdir()
    dangling = repo2 / "AGENTS.md"
    dangling.symlink_to(repo2 / "missing.md")
    monkeypatch.chdir(repo2)
    world2 = cli_world(kbs=[])

    res2 = _run_init(world2, "--agents-md", fmt="json")
    assert res2.exit_code == 3, res2.output
    payload2 = json.loads(res2.stdout)
    assert payload2["agents_md"]["status"] == "error"
    assert dangling.is_symlink()
    assert not (repo2 / "missing.md").exists()


@pytest.mark.cli
def test_init_agents_md_refuses_non_utf8_file_untouched(cli_world, tmp_path, monkeypatch):
    repo = tmp_path / "non-utf8"
    repo.mkdir()
    agents = repo / "AGENTS.md"
    bad_bytes = b"# Bad encoding \xff\xfe\n"
    agents.write_bytes(bad_bytes)
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    res = _run_init(world, "--agents-md", fmt="json")
    assert res.exit_code == 3, res.output
    payload = json.loads(res.stdout)
    assert payload["agents_md"]["status"] == "error"
    assert payload["agents_md"]["error_code"] == "UNSAFE_DESTINATION"
    assert agents.read_bytes() == bad_bytes


@pytest.mark.cli
def test_init_agents_md_can_populate_on_rerun_for_existing_kb(cli_world, tmp_path, monkeypatch):
    repo = tmp_path / "two-step"
    repo.mkdir()
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    # Step 1: default init without --agents-md prints block, creates no AGENTS.md.
    res1 = _run_init(world, fmt="json")
    assert res1.exit_code == 0, res1.output
    assert not (repo / "AGENTS.md").exists()

    # Step 2: re-run with --agents-md writes AGENTS.md without touching kb.yaml.
    kb_yaml_before = (repo / "kb" / "kb.yaml").read_bytes()
    res2 = _run_init(world, "--agents-md", fmt="json")
    assert res2.exit_code == 0, res2.output
    payload2 = json.loads(res2.stdout)
    assert payload2["status"] == "exists"
    assert payload2["agents_md"]["status"] == "created"
    assert (repo / "kb" / "kb.yaml").read_bytes() == kb_yaml_before
    assert "## Project memory (Pyrite)" in (repo / "AGENTS.md").read_text(encoding="utf-8")


@pytest.mark.cli
def test_init_agents_md_rerun_without_name_uses_existing_kb_yaml_name(
    cli_world, tmp_path, monkeypatch
):
    repo = tmp_path / "rerun-no-name"
    repo.mkdir()
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    # Step 1: create software KB with an explicit --name that differs from the directory name.
    res1 = world.cli("init", "-t", "software", "-p", "kb", "--name", "demo-sw", "--format", "json")
    assert res1.exit_code == 0, res1.output
    assert not (repo / "AGENTS.md").exists()

    # Step 2: re-run with --agents-md and NO --name; must read `demo-sw` from kb.yaml.
    res2 = world.cli("init", "-t", "software", "-p", "kb", "--agents-md", "--format", "json")
    assert res2.exit_code == 0, res2.output
    payload2 = json.loads(res2.stdout)
    assert payload2["status"] == "exists"
    assert payload2["name"] == "demo-sw"
    assert payload2["agents_md"]["status"] == "created"
    written = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "The KB `demo-sw` lives in `kb`." in written
    assert "pyrite orient -k demo-sw" in written
    assert "-k kb" not in written


@pytest.mark.cli
def test_init_agents_md_rerun_refuses_non_software_existing_kb(cli_world, tmp_path, monkeypatch):
    repo = tmp_path / "rerun-non-software"
    repo.mkdir()
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    res1 = world.cli("init", "-t", "empty", "-p", "kb", "--name", "my-empty", "--format", "json")
    assert res1.exit_code == 0, res1.output

    res2 = world.cli("init", "-t", "software", "-p", "kb", "--agents-md", "--format", "json")
    assert res2.exit_code == 1, res2.output
    payload2 = json.loads(res2.stdout)
    assert payload2["error_code"] == "VALIDATION_FAILED"
    assert not (repo / "AGENTS.md").exists()


@pytest.mark.cli
def test_init_agents_md_rerun_with_kb_yaml_that_does_not_load_reports_kb_config_invalid(
    cli_world, tmp_path, monkeypatch
):
    repo = tmp_path / "rerun-broken"
    repo.mkdir()
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])
    (repo / "kb").mkdir()
    (repo / "kb" / "kb.yaml").write_text("- not\n- a mapping\n", encoding="utf-8")

    res = world.cli("init", "-t", "software", "-p", "kb", "--agents-md", "--format", "json")
    assert res.exit_code == 1, res.output
    assert json.loads(res.stdout)["error_code"] == "KB_CONFIG_INVALID"
    assert not (repo / "AGENTS.md").exists()


@pytest.mark.cli
@pytest.mark.parametrize("template", ["software", "empty"])
def test_init_rerun_without_agents_md_ignores_kb_yaml_that_does_not_load(
    cli_world, tmp_path, monkeypatch, template
):
    """With no new flag, a rerun over an existing kb.yaml never reads it (as on dev)."""
    repo = tmp_path / f"rerun-plain-{template}"
    repo.mkdir()
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])
    (repo / "kb").mkdir()
    (repo / "kb" / "kb.yaml").write_text("- not\n- a mapping\n", encoding="utf-8")

    res = world.cli("init", "-t", template, "-p", "kb", "--name", "cli-name", "--format", "json")
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["status"] == "exists"
    assert payload["name"] == "cli-name"
    assert not (repo / "AGENTS.md").exists()


@pytest.mark.cli
@pytest.mark.control(reason="default without --agents-md keeps 0.27 print-only behavior")
def test_init_without_agents_md_flag_writes_nothing(cli_world, tmp_path, monkeypatch):
    repo = tmp_path / "no-flag"
    repo.mkdir()
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    res = _run_init(world, fmt="json")
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert "agent_instructions" in payload
    assert "agents_md" not in payload
    assert not (repo / "AGENTS.md").exists()


@pytest.mark.cli
def test_init_agents_md_refused_for_non_software_template_or_schema_file(
    cli_world, tmp_path, monkeypatch
):
    repo = tmp_path / "wrong-template"
    repo.mkdir()
    monkeypatch.chdir(repo)
    world = cli_world(kbs=[])

    res = world.cli(
        "init", "-t", "empty", "-p", "kb", "--name", "e", "--agents-md", "--format", "json"
    )
    assert res.exit_code == 1, res.output
    payload = json.loads(res.stdout)
    assert payload["error_code"] == "VALIDATION_FAILED"
    assert not (repo / "kb").exists()
    assert not (repo / "AGENTS.md").exists()

    schema = repo / "custom.yaml"
    schema.write_text("name: custom\ntypes:\n  note:\n    description: n\n", encoding="utf-8")
    res2 = world.cli(
        "init",
        "-t",
        "software",
        "-p",
        "kb2",
        "--name",
        "s",
        "--schema-file",
        str(schema),
        "--agents-md",
        "--format",
        "json",
    )
    assert res2.exit_code == 1, res2.output
    payload2 = json.loads(res2.stdout)
    assert payload2["error_code"] == "VALIDATION_FAILED"
    assert not (repo / "kb2").exists()
    assert not (repo / "AGENTS.md").exists()


def test_docs_agent_instructions_documents_agents_md_flag():
    text = HOWTO.read_text(encoding="utf-8")
    assert "--agents-md" in text


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"kb_type": "software"}, True),
        ({"types": {"adr": {}, "backlog_item": {}, "component": {}, "extra": {}}}, True),
        ({"types": {"adr": {}, "backlog_item": {}}}, False),
        ({"types": ["adr", "backlog_item", "component"]}, False),
        ({"kb_type": "generic"}, False),
        ({}, False),
    ],
)
def test_is_software_kb_yaml_recognises_kb_type_and_the_types_fallback(data, expected):
    from pyrite.cli.init_command import _is_software_kb_yaml

    assert _is_software_kb_yaml(data) is expected
