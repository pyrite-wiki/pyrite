"""Paths remain copyable in narrow terminals and captured CLI output (#1291)."""

import ast
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest


@pytest.fixture(params=[40, 80])
def narrow_terminal(request, monkeypatch):
    monkeypatch.setenv("COLUMNS", str(request.param))
    monkeypatch.setenv("NO_COLOR", "1")


def test_export_site_output_path_stays_on_label_line(cli_world, tmp_path, narrow_terminal):
    world = cli_world()
    world.add_entry("test-kb", "---\nid: note\ntitle: Note\ntype: note\n---\nBody\n")
    output = tmp_path / ("long-folder-" * 8) / "[draft] site output"
    assert len(str(output)) > 120

    result = world.cli("export", "site", "-k", "test-kb", "-o", str(output))

    assert result.exit_code == 0, result.output
    assert f"  Output: {output}" in result.output.splitlines()
    assert list(output.rglob("*.md")), "The real site exporter must write content"


def test_index_sync_malformed_path_stays_on_bullet_line(cli_world, narrow_terminal):
    world = cli_world()
    malformed = world.kb_path("test-kb") / ("long-folder-" * 8) / "[draft] bad note.md"
    malformed.parent.mkdir(parents=True)
    malformed.write_text("---\ntitle: [unclosed\n---\nBody\n", encoding="utf-8")
    assert len(str(malformed)) > 120

    result = world.cli("index", "sync", "-k", "test-kb")

    assert result.exit_code == 0, result.output
    assert "Malformed: 1 file(s) skipped" in result.output
    relative = malformed.relative_to(world.kb_path("test-kb"))
    assert f"    • {relative}" in result.output.splitlines()
    assert str(world.kb_path("test-kb")) not in result.output


def test_kb_commit_file_path_stays_literal(cli_world, narrow_terminal):
    world = cli_world()
    kb_path = world.kb_path("test-kb")
    for args in (
        ("init",),
        ("config", "user.name", "Synthetic Test"),
        ("config", "user.email", "test@example.invalid"),
    ):
        subprocess.run(["git", *args], cwd=kb_path, check=True, capture_output=True, timeout=30)
    filename = (Path("long-folder-" * 9) / "[draft] changed note.md").as_posix()
    assert len(filename) > 120
    content = "---\nid: note\ntitle: Note\ntype: note\n---\nBody\n"
    world.add_entry("test-kb", content, filename=filename)

    result = world.cli(
        "kb", "commit", "-k", "test-kb", "-m", "Synthetic path test", "--format", "rich"
    )

    assert result.exit_code == 0, result.output
    assert f"  {filename}" in result.output.splitlines()
    committed = subprocess.run(
        ["git", "show", f"HEAD:{filename}"],
        cwd=kb_path,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert committed.stdout == content


def test_db_restore_backup_path_stays_literal(cli_world, tmp_path, narrow_terminal):
    world = cli_world()
    backup = tmp_path / ("long-folder-" * 8) / "[old] restore copy.db"
    backup.parent.mkdir(parents=True)
    with closing(sqlite3.connect(backup)) as connection:
        connection.execute("CREATE TABLE proof (value TEXT)")
        connection.execute("INSERT INTO proof VALUES ('restored')")
        connection.commit()
    # Restore owns the database file; close the world's handle before replacing it.
    world.db.close()

    result = world.cli("db", "restore", str(backup), "--force")

    assert result.exit_code == 0, result.output
    assert f"Restored database from {backup}" in result.output.splitlines()
    with closing(sqlite3.connect(world.config.settings.index_path)) as connection:
        assert connection.execute("SELECT value FROM proof").fetchone() == ("restored",)


@pytest.mark.control(reason="Preserve literal helper output and surrounding label styles")
@pytest.mark.parametrize("path", [Path("[x]"), "C:\\", Path("folder with spaces"), "/a/b[/dim]/c"])
def test_path_line_preserves_literal_characters_and_label_styles(path, narrow_terminal):
    from pyrite.cli.output import cli_console, path_line

    console = cli_console()
    line = path_line("[bold]Path:[/bold] ", path, " [dim](saved)[/dim]", path_style="cyan")
    expected = f"Path: {path} (saved)"

    assert line.plain == expected
    with console.capture() as captured:
        console.print(line)
    assert captured.get() == expected + "\n"
    assert line.get_style_at_offset(console, 0).bold
    assert line.get_style_at_offset(console, len("Path: ")).color.name == "cyan"
    assert line.get_style_at_offset(console, len(expected) - 1).dim


@pytest.mark.control(reason="Preserve the literal Windows root path while fixing wrapping")
def test_admin_kb_path_preserves_trailing_backslash(cli_world):
    from pyrite.admin_cli import app
    from pyrite.config import save_config

    world = cli_world()
    # Only list this synthetic config value; never read or index the drive.
    path = Path("C:\\").absolute()
    world.config.knowledge_bases[0].path = path
    with world.pointed():
        save_config(world.config)

    result = world.cli("kb", "list", app=app)

    assert result.exit_code == 0, result.output
    assert f"    Path: {path}" in result.output.splitlines()


def test_cli_consoles_share_the_path_wrapping_policy():
    root = Path(__file__).resolve().parents[1]
    sources = [*root.glob("pyrite/cli/**/*.py"), *root.glob("pyrite/*_cli.py")]
    sources += [root / "pyrite/utils/errors.py", *root.glob("extensions/*/src/**/*.py")]
    stray = []
    for path in sources:
        if path == root / "pyrite/cli/output.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        console_names = {"Console"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "rich.console":
                console_names.update(
                    alias.asname or alias.name for alias in node.names if alias.name == "Console"
                )
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in console_names
                or isinstance(node.func, ast.Attribute)
                and node.func.attr == "Console"
            ):
                stray.append(f"{path.relative_to(root)}:{node.lineno}")
    assert not stray, "Use cli_console() so paths stay on one line: " + ", ".join(stray)


@pytest.mark.control(reason="Soft wrapping must preserve Rich's table layout at terminal width")
def test_tables_still_follow_terminal_width(narrow_terminal):
    from rich.console import Console
    from rich.table import Table

    from pyrite.cli.export_commands import console as shared

    table = Table("KB", "Path")
    table.add_row("notes", "/long-folder" * 12)
    original = Console(width=shared.width)
    with original.capture() as expected:
        original.print(table)
    with shared.capture() as actual:
        shared.print(table)
    assert actual.get() == expected.get()


class _FakeTTY:
    """A stream Rich can size a console from, without a real terminal."""

    def isatty(self):
        return True


def _clear_terminal_streams(monkeypatch):
    import io
    import sys

    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    monkeypatch.delenv("COLUMNS", raising=False)


@pytest.mark.control(reason="interactive terminal sizing stays unchanged before and after #1866")
def test_cli_console_leaves_width_to_rich_when_output_stream_is_a_terminal(monkeypatch):
    """When the target output stream is a terminal, `cli_console` leaves sizing
    to Rich unchanged (#1866)."""
    import sys

    from rich.console import Console

    from pyrite.cli.output import cli_console

    _clear_terminal_streams(monkeypatch)
    monkeypatch.setattr(sys, "stdout", _FakeTTY())
    assert cli_console().width == Console().width

    _clear_terminal_streams(monkeypatch)
    monkeypatch.setattr(sys, "stderr", _FakeTTY())
    assert cli_console(stderr=True).width == Console(stderr=True).width


def test_cli_console_widens_when_stdout_is_piped_even_if_stdin_and_stderr_are_terminals(
    monkeypatch,
):
    """Per the 2026-11-22 maintainer decision on #1866, piping stdout from an
    interactive shell (`pyrite sw backlog | less` or `> out.txt`, where stdin
    and stderr remain terminals) must render unbounded when `COLUMNS` is unset."""
    import sys

    from pyrite.cli.output import cli_console

    _clear_terminal_streams(monkeypatch)
    monkeypatch.setattr(sys, "stdin", _FakeTTY())
    monkeypatch.setattr(sys, "stderr", _FakeTTY())
    assert cli_console().width >= 10_000

    _clear_terminal_streams(monkeypatch)
    monkeypatch.setattr(sys, "stdin", _FakeTTY())
    monkeypatch.setattr(sys, "stdout", _FakeTTY())
    assert cli_console(stderr=True).width >= 10_000


@pytest.mark.control(reason="explicit COLUMNS overrides console width before and after #1866")
def test_cli_console_still_respects_columns_when_output_stream_is_not_a_terminal(monkeypatch):
    """An explicit `COLUMNS` still overrides when stdout is not a terminal (#1866)."""
    from pyrite.cli.output import cli_console

    _clear_terminal_streams(monkeypatch)
    monkeypatch.setenv("COLUMNS", "120")
    assert cli_console().width == 120


def test_cli_console_is_unbounded_with_no_terminal_and_no_columns(monkeypatch):
    """When stdout is not a terminal and `COLUMNS` is unset, `cli_console`
    widens past Rich's 80-column fallback so tables size to their content (#1866)."""
    from pyrite.cli.output import cli_console

    _clear_terminal_streams(monkeypatch)
    assert cli_console().width >= 10_000


def test_cli_console_progress_bar_stays_compact_off_terminal(monkeypatch):
    """Widening `cli_console()` off-terminal must not blow up `Progress` bars
    into 10,000-column lines (BarColumn defaults to bar_width=40; #1866)."""
    import io

    from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn

    from pyrite.cli.output import cli_console

    _clear_terminal_streams(monkeypatch)
    console = cli_console()
    assert console.width >= 10_000

    buf = io.StringIO()
    console.file = buf
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        console=console,
    ) as progress:
        task = progress.add_task("Indexing kb...", total=10)
        progress.update(task, completed=5)

    lines = buf.getvalue().splitlines()
    assert lines, "Expected Progress output"
    assert max(len(line) for line in lines) < 120


@pytest.mark.parametrize(
    ("args", "expected_headers", "expected_values"),
    [
        (
            ["sw", "backlog", "-k", "sw-kb", "--format", "rich"],
            ["ID", "Title", "Status", "Priority", "Kind"],
            ["Reject rotated signer tokens", "accepted", "high", "bug"],
        ),
        pytest.param(
            ["sw", "board", "-k", "sw-kb", "--format", "rich"],
            ["Lane", "Items", "WIP Limit", "Status"],
            ["Ready", "In Progress"],
            marks=pytest.mark.control(
                reason="sw board is ~48 columns wide and fits at 80 columns before and after #1866"
            ),
        ),
        (
            ["sw", "adrs", "-k", "sw-kb", "--format", "rich"],
            ["ID", "Title", "Status"],
            ["Adopt distributed event bus", "accepted"],
        ),
        (
            ["search", "rotated", "-k", "sw-kb", "--format", "rich"],
            ["ID", "Title"],
            ["Reject rotated signer tokens"],
        ),
        (
            ["kb", "list", "--format", "rich"],
            ["Name", "Type", "Path"],
            [
                "sw-kb",
                "software",
                "workspace-with-a-very-long-nested-directory-name-exceeding-eighty-columns-total",
            ],
        ),
    ],
)
def test_piped_rich_tables_show_full_headers_and_cells_for_long_ids(
    tmp_path, args, expected_headers, expected_values
):
    """Real subprocess with piped stdout and unset `COLUMNS` must show every
    column header and cell value in full behind an 80-char id (#1866)."""
    import os
    import sys

    from pyrite.config import KBConfig, save_config
    from tests._world import build_world

    long_backlog_id = (
        "signer-should-reject-tokens-signed-with-a-rotated-key-after-the-grace-period-80ch"
    )
    long_adr_id = (
        "adr-0001-signer-should-reject-tokens-signed-with-a-rotated-key-after-grace-period"
    )
    assert len(long_backlog_id) >= 80
    assert len(long_adr_id) >= 80

    kb_path = (
        tmp_path
        / "workspace-with-a-very-long-nested-directory-name-exceeding-eighty-columns-total"
        / "sw-kb"
    )
    world = build_world(
        tmp_path,
        kbs=[KBConfig(name="sw-kb", path=kb_path, kb_type="software")],
        rest=False,
    )
    try:
        with world.pointed():
            save_config(world.config)
        world.add_entry(
            "sw-kb",
            f"""---
id: {long_backlog_id}
type: backlog_item
title: Reject rotated signer tokens
status: accepted
priority: high
kind: bug
---
Body
""",
        )
        world.add_entry(
            "sw-kb",
            f"""---
id: {long_adr_id}
type: adr
title: Adopt distributed event bus
status: accepted
adr_number: 1
---
Body
""",
        )
    finally:
        world.close()

    pyrite_bin = Path(sys.executable).parent / "pyrite"
    cmd = (
        [str(pyrite_bin), *args]
        if pyrite_bin.is_file()
        else [sys.executable, "-m", "pyrite", *args]
    )
    env = os.environ.copy()
    env["PYRITE_CONFIG_DIR"] = str(world.config_dir)
    env.pop("PYRITE_DATA_DIR", None)
    env.pop("PYRITE_CONFIG_PATH", None)
    env["HF_HUB_OFFLINE"] = "1"
    env["NO_COLOR"] = "1"
    env.pop("COLUMNS", None)
    env.pop("PYRITE_FORMAT", None)

    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    for header in expected_headers:
        assert header in proc.stdout, f"Header {header!r} dropped:\n{proc.stdout}"
    for value in expected_values:
        assert value in proc.stdout, f"Value {value!r} dropped:\n{proc.stdout}"


@pytest.mark.guard
@pytest.mark.control(
    reason="AST guard pinning that no full-width Rich renderables exist in pyrite/ or extensions/ (#1866)"
)
def test_no_full_width_rich_renderables_in_cli_code():
    """Widening `cli_console()` to 10,000 columns off-terminal is safe only
    while production code does not print full-width Rich renderables (`Rule`,
    `Panel`, `Columns`, `Syntax`, `Markdown`, `console.rule()`, or
    `Table(expand=True)`). Pin the #1866 audit so future additions bound width."""
    import ast

    root = Path(__file__).resolve().parent.parent
    forbidden_imports = {"Rule", "Panel", "Columns", "Syntax", "Markdown"}
    offenders: list[str] = []
    scan_dirs = [
        root / "pyrite",
        *(p / "src" for p in (root / "extensions").iterdir() if p.is_dir()),
    ]
    for base in scan_dirs:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            rel = path.relative_to(root).as_posix()
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.module
                    and node.module.startswith("rich")
                ):
                    for alias in node.names:
                        if alias.name in forbidden_imports:
                            offenders.append(f"{rel}:{node.lineno}: import {alias.name}")
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Attribute) and node.func.attr == "rule":
                        offenders.append(f"{rel}:{node.lineno}: .rule() call")
                    if (isinstance(node.func, ast.Name) and node.func.id == "Table") or (
                        isinstance(node.func, ast.Attribute) and node.func.attr == "Table"
                    ):
                        for kw in node.keywords:
                            if (
                                kw.arg == "expand"
                                and isinstance(kw.value, ast.Constant)
                                and kw.value.value is True
                            ):
                                offenders.append(f"{rel}:{node.lineno}: Table(expand=True)")
    assert not offenders, (
        "Full-width Rich renderables would expand to 10,000 columns when piped (#1866); "
        "pass an explicit width or keep them out of cli_console():\n" + "\n".join(offenders)
    )
