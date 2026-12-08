"""`pyrite init -t software` prints the AGENTS.md project-memory block (#1867).

Maintainer decision (2026-11-25): for 0.27, ``init -t software`` prints the
block and links ``docs/agent-instructions.md`` without creating or modifying
``AGENTS.md`` (the writer is #1903). One canonical template in
``pyrite/cli/agent_instructions.py`` feeds both the CLI output and the docs
page.
"""

from __future__ import annotations

import json
import os
import re
import select
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.cli_help import plain
from tests.test_doc_kb_lifecycle_skill import (
    _typers_click_exception,
    commands,
    parse_command,
)

REPO = Path(__file__).resolve().parents[1]
HOWTO = REPO / "docs" / "agent-instructions.md"
AGENTS_MD = REPO / "AGENTS.md"


def _cli_env(config_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["PYRITE_CONFIG_DIR"] = str(config_dir)
    env.pop("PYRITE_DATA_DIR", None)
    env.pop("PYRITE_CONFIG_PATH", None)
    env["HF_HUB_OFFLINE"] = "1"
    env.pop("PYRITE_FORMAT", None)
    return env


def _pyrite_bin() -> str:
    candidate = Path(sys.executable).parent / "pyrite"
    if candidate.is_file():
        return str(candidate)
    return sys.executable


@pytest.mark.cli
@pytest.mark.parametrize("fmt", ["json", "yaml", "rich", "markdown", "csv"])
@pytest.mark.parametrize("dir_state", ["fresh", "existing_empty", "existing_agents_md"])
def test_init_software_prints_agent_instructions_across_formats_and_directories(
    cli_world, tmp_path, monkeypatch, fmt, dir_state
):
    repo_root = tmp_path / "project"
    repo_root.mkdir()
    kb_dir = repo_root / "kb"
    agents_file = repo_root / "AGENTS.md"
    original_agents = "# Existing project instructions\n\nKeep me untouched.\n"

    if dir_state == "existing_empty":
        kb_dir.mkdir()
    elif dir_state == "existing_agents_md":
        agents_file.write_text(original_agents, encoding="utf-8")

    monkeypatch.chdir(repo_root)
    world = cli_world(kbs=[])
    result = world.cli(
        "init",
        "-t",
        "software",
        "-p",
        str(kb_dir),
        "--name",
        "demo-sw",
        "--format",
        fmt,
    )
    assert result.exit_code == 0, result.output

    # Print-only contract: never create or modify AGENTS.md or other files outside kb_dir.
    if dir_state == "existing_agents_md":
        assert agents_file.read_text(encoding="utf-8") == original_agents
        assert sorted(p.name for p in repo_root.iterdir()) == ["AGENTS.md", "kb"]
    else:
        assert not agents_file.exists()
        assert sorted(p.name for p in repo_root.iterdir()) == ["kb"]

    assert "Project memory" in result.stdout

    from pyrite.cli.agent_instructions import (
        AGENT_INSTRUCTIONS_DOCS_PATH,
        AGENT_INSTRUCTIONS_DOCS_URL,
        render_software_agent_instructions,
    )

    expected_block = render_software_agent_instructions("demo-sw", kb_dir, cwd=repo_root)

    if fmt == "json":
        payload = json.loads(result.stdout)
        assert payload["status"] == "created"
        ai = payload["agent_instructions"]
        assert ai["docs_path"] == AGENT_INSTRUCTIONS_DOCS_PATH
        assert ai["docs_url"] == AGENT_INSTRUCTIONS_DOCS_URL
        assert ai["block"] == expected_block
        assert "<kb>" not in ai["block"]
        assert "<kb-dir>" not in ai["block"]
    elif fmt == "yaml":
        payload = yaml.safe_load(result.stdout)
        assert payload["status"] == "created"
        ai = payload["agent_instructions"]
        assert ai["docs_path"] == AGENT_INSTRUCTIONS_DOCS_PATH
        assert ai["docs_url"] == AGENT_INSTRUCTIONS_DOCS_URL
        assert ai["block"] == expected_block
    elif fmt == "rich":
        assert expected_block in result.stdout
        assert AGENT_INSTRUCTIONS_DOCS_PATH in result.stdout
        assert AGENT_INSTRUCTIONS_DOCS_URL in result.stdout
    else:
        assert "## Project memory (Pyrite)" in result.stdout
        assert AGENT_INSTRUCTIONS_DOCS_PATH in result.stdout


@pytest.mark.cli
def test_init_software_fills_nested_relative_kb_dir(cli_world, tmp_path, monkeypatch):
    repo_root = tmp_path / "project"
    repo_root.mkdir()
    kb_dir = repo_root / "docs" / "kb"
    monkeypatch.chdir(repo_root)

    world = cli_world(kbs=[])
    result = world.cli(
        "init",
        "-t",
        "software",
        "-p",
        "docs/kb",
        "--name",
        "nested-app",
        "--format",
        "json",
    )
    assert result.exit_code == 0, result.output
    block = json.loads(result.stdout)["agent_instructions"]["block"]
    assert "The KB `nested-app` lives in `docs/kb`." in block
    assert "pyrite orient -k nested-app --detail brief" in block
    assert "<kb>" not in block
    assert "<kb-dir>" not in block


@pytest.mark.cli
@pytest.mark.skipif(sys.platform == "win32", reason="pty requires POSIX")
def test_init_software_prints_block_in_real_terminal_and_piped_stdout(tmp_path):
    import pty

    pyrite_exe = _pyrite_bin()
    base_cmd = [pyrite_exe] if Path(pyrite_exe).name == "pyrite" else [pyrite_exe, "-m", "pyrite"]

    # Piped JSON: stdout is strictly valid JSON with agent_instructions.
    piped_repo = tmp_path / "piped-json"
    piped_repo.mkdir()
    piped_cfg = tmp_path / "cfg-json"
    piped_cfg.mkdir()
    proc_json = subprocess.run(
        [*base_cmd, "init", "-t", "software", "-p", "kb", "--name", "piped-sw", "--format", "json"],
        cwd=piped_repo,
        env=_cli_env(piped_cfg),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc_json.returncode == 0, proc_json.stderr or proc_json.stdout
    payload = json.loads(proc_json.stdout)
    assert "## Project memory (Pyrite)" in payload["agent_instructions"]["block"]
    assert payload["agent_instructions"]["docs_path"] == "docs/agent-instructions.md"
    assert not (piped_repo / "AGENTS.md").exists()

    # Piped rich: stdout carries the block verbatim and the docs path.
    piped_rich_repo = tmp_path / "piped-rich"
    piped_rich_repo.mkdir()
    piped_rich_cfg = tmp_path / "cfg-rich"
    piped_rich_cfg.mkdir()
    proc_rich = subprocess.run(
        [
            *base_cmd,
            "init",
            "-t",
            "software",
            "-p",
            "kb",
            "--name",
            "piped-rich-sw",
            "--format",
            "rich",
        ],
        cwd=piped_rich_repo,
        env=_cli_env(piped_rich_cfg),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc_rich.returncode == 0, proc_rich.stderr or proc_rich.stdout
    assert "## Project memory (Pyrite)" in proc_rich.stdout
    assert "The KB `piped-rich-sw` lives in `kb`." in proc_rich.stdout
    assert "docs/agent-instructions.md" in proc_rich.stdout
    assert not (piped_rich_repo / "AGENTS.md").exists()

    # Real TTY (pty): rich output still prints the block and docs path without touching AGENTS.md.
    tty_repo = tmp_path / "tty-rich"
    tty_repo.mkdir()
    tty_cfg = tmp_path / "cfg-tty"
    tty_cfg.mkdir()
    master_fd, slave_fd = pty.openpty()
    try:
        proc_tty = subprocess.Popen(
            [
                *base_cmd,
                "init",
                "-t",
                "software",
                "-p",
                "kb",
                "--name",
                "tty-sw",
                "--format",
                "rich",
            ],
            cwd=tty_repo,
            env=_cli_env(tty_cfg),
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
        )
        os.close(slave_fd)
        slave_fd = -1
        chunks: list[bytes] = []
        while True:
            ready, _, _ = select.select([master_fd], [], [], 60)
            if not ready:
                break
            try:
                chunk = os.read(master_fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            chunks.append(chunk)
        rc = proc_tty.wait(timeout=30)
    finally:
        if slave_fd != -1:
            os.close(slave_fd)
        os.close(master_fd)

    tty_out = plain(b"".join(chunks).decode("utf-8", errors="replace")).replace("\r\n", "\n")
    assert rc == 0, tty_out
    assert "## Project memory (Pyrite)" in tty_out
    assert "The KB `tty-sw` lives in `kb`." in tty_out
    assert "docs/agent-instructions.md" in tty_out
    assert not (tty_repo / "AGENTS.md").exists()


def test_docs_agent_instructions_quotes_the_canonical_block():
    from pyrite.cli.agent_instructions import SOFTWARE_AGENT_INSTRUCTIONS_TEMPLATE

    howto_text = HOWTO.read_text(encoding="utf-8")
    match = re.search(r"```markdown\n(## Project memory \(Pyrite\)\n.*?)```", howto_text, re.S)
    assert match, "AGENTS.md block not found in docs/agent-instructions.md"
    assert match.group(1).rstrip("\n") == SOFTWARE_AGENT_INSTRUCTIONS_TEMPLATE


def test_canonical_block_commands_exist_in_cli_help(cli_world):
    from pyrite.cli.agent_instructions import SOFTWARE_AGENT_INSTRUCTIONS_TEMPLATE

    extracted = list(commands(SOFTWARE_AGENT_INSTRUCTIONS_TEMPLATE))
    assert extracted, "No pyrite commands found in SOFTWARE_AGENT_INSTRUCTIONS_TEMPLATE"

    world = cli_world(kbs=[])
    help_cache: dict[tuple[str, ...], str] = {}

    def get_help(path_tokens: tuple[str, ...]) -> str:
        if path_tokens not in help_cache:
            res = world.cli(*path_tokens, "--help")
            assert res.exit_code == 0, f"pyrite {' '.join(path_tokens)} --help failed: {res.output}"
            help_cache[path_tokens] = plain(res.stdout)
        return help_cache[path_tokens]

    root_help = get_help(())
    checked_flags = 0

    for example in extracted:
        try:
            parse_command(example)
        except _typers_click_exception() as exc:
            pytest.fail(f"Canonical block command failed to parse: {example!r}: {exc}")

        tokens = shlex.split(example)[1:]
        assert tokens, f"Empty command in block: {example!r}"
        top = tokens[0]
        assert re.search(rf"\b{re.escape(top)}\b", root_help), (
            f"Top-level command {top!r} from {example!r} missing from `pyrite --help`"
        )

        # Resolve subcommand path (non-flag, non-placeholder tokens before args).
        sub_tokens = [top]
        if len(tokens) > 1 and not tokens[1].startswith("-") and not tokens[1].startswith("<"):
            top_help = get_help((top,))
            if re.search(rf"\b{re.escape(tokens[1])}\b", top_help):
                sub_tokens.append(tokens[1])

        leaf_help = get_help(tuple(sub_tokens))
        for tok in tokens[len(sub_tokens) :]:
            if tok.startswith("-"):
                assert tok in leaf_help, (
                    f"Flag {tok!r} from {example!r} missing from "
                    f"`pyrite {' '.join(sub_tokens)} --help`"
                )
                checked_flags += 1

    assert checked_flags >= 4


def test_repo_agents_md_carries_discover_and_sync_step():
    agents_text = AGENTS_MD.read_text(encoding="utf-8")
    assert "kb discover --add" in agents_text, (
        "AGENTS.md must instruct fresh clones to run `pyrite kb discover --add`"
    )
    # Must also mention the empty-list / index-sync caution before lookups.
    lower = agents_text.lower()
    assert "index sync" in lower
    assert "fresh clone" in lower or "fresh checkout" in lower


@pytest.mark.cli
@pytest.mark.control(reason="non-software templates omit agent_instructions before and after #1867")
@pytest.mark.parametrize("template", ["empty", "research", "zettelkasten", "research-queue"])
@pytest.mark.parametrize("fmt", ["json", "rich"])
def test_non_software_templates_emit_no_agent_instructions(
    cli_world, tmp_path, monkeypatch, template, fmt
):
    repo_root = tmp_path / "project"
    repo_root.mkdir()
    monkeypatch.chdir(repo_root)
    world = cli_world(kbs=[])

    result = world.cli(
        "init",
        "-t",
        template,
        "-p",
        str(repo_root / "kb"),
        "--name",
        f"kb-{template}",
        "--format",
        fmt,
    )
    assert result.exit_code == 0, result.output
    assert "Project memory" not in result.stdout
    assert "agent-instructions.md" not in result.stdout
    if fmt == "json":
        payload = json.loads(result.stdout)
        assert "agent_instructions" not in payload


@pytest.mark.cli
@pytest.mark.control(
    reason="idempotent re-run on existing kb.yaml skips creation and prints no block before and after #1867"
)
@pytest.mark.parametrize("fmt", ["json", "rich"])
def test_init_software_rerun_on_existing_kb_prints_no_block(cli_world, tmp_path, monkeypatch, fmt):
    repo_root = tmp_path / "project"
    kb_dir = repo_root / "kb"
    kb_dir.mkdir(parents=True)
    (kb_dir / "kb.yaml").write_text("name: existing\n", encoding="utf-8")
    monkeypatch.chdir(repo_root)

    world = cli_world(kbs=[])
    result = world.cli(
        "init",
        "-t",
        "software",
        "-p",
        str(kb_dir),
        "--name",
        "existing",
        "--format",
        fmt,
    )
    assert result.exit_code == 0, result.output
    assert "Project memory" not in result.stdout
    if fmt == "json":
        payload = json.loads(result.stdout)
        assert payload["status"] == "exists"
        assert "agent_instructions" not in payload


@pytest.mark.cli
@pytest.mark.control(
    reason="--schema-file overrides the software preset to generic before and after #1867"
)
def test_init_software_with_schema_file_emits_no_agent_instructions(cli_world, tmp_path):
    schema = tmp_path / "custom.yaml"
    schema.write_text("name: custom\ntypes:\n  note:\n    description: n\n", encoding="utf-8")
    world = cli_world(kbs=[])
    result = world.cli(
        "init",
        "-t",
        "software",
        "-p",
        str(tmp_path / "kb"),
        "--name",
        "custom",
        "--schema-file",
        str(schema),
        "--format",
        "json",
    )
    assert result.exit_code == 0, result.output
    assert "agent_instructions" not in json.loads(result.stdout)
