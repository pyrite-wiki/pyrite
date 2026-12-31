"""CLI output a person reads shows KB content inert.

Property: every string from KB content that the CLI prints in a
human-readable format (rich, markdown, plain tables, error and summary lines)
reaches the terminal with its control characters -- C0 except tab and
newline, DEL, C1, ESC -- visibly escaped, never silently dropped, and its Rich
markup printed literally, whether or not stdout is a terminal. ``json``,
``yaml`` and ``csv`` are for programs and stay byte for byte what they were.
Content is data, never terminal instructions.

The two ways out to the terminal are ``cli_console()`` (every Rich console)
and ``emit()`` (every pre-formatted string); the structural tests at the
bottom hold every CLI module to them.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from pyrite.config import KBConfig

REPO = Path(__file__).resolve().parent.parent

# One title with every shape: ESC (opening an OSC sequence), BEL, a C1 byte
# (CSI), DEL, NUL, Rich markup, and a trailing backslash. Written as YAML
# double-quoted escapes, the only way a frontmatter string can carry them.
# Escaped, it is wider than the 40-cell Title column of `list-entries` and
# `recent`, so it wraps there; ``_cells`` reads a wrapped cell back whole.
TITLE_YAML = r'"T\e]\a\b\v\f\r\x9b\x7f\0[red]x[/red]F\\"'
TITLE_TAIL = "[red]x[/red]F\\"  # how the end of the title must print
# The body is the file's own text: no raw CR, which reading as text turns
# into a line break.
BODY = "Body \x1b]0;marker\x07\x08\x0b\x0c \x9b \x7f \x00 [red]x[/red] end\\\n"

# Escaped forms, written out by hand from the property (``\x`` and two
# lower-case hex digits), not taken from the code under test.
TITLE_ESCAPES = (
    "\\x1b",
    "\\x07",
    "\\x08",
    "\\x0b",
    "\\x0c",
    "\\x0d",
    "\\x9b",
    "\\x7f",
    "\\x00",
)
BODY_ESCAPES = tuple(e for e in TITLE_ESCAPES if e != "\\x0d")
TAG_ESCAPES = ("\\x1b", "\\x07")

# What may not reach the terminal: C0 but tab and newline, DEL, C1.
FORBIDDEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# The console's own styling, present only when stdout is a terminal: SGR.
OWN_STYLING = re.compile(r"\x1b\[[0-9;]*m")

SAMPLE = f"""---
id: sample
title: {TITLE_YAML}
type: note
tags: ["t\\e]0;x\\atag"]
---
{BODY}"""

LINKER = f"""---
id: linker
title: {TITLE_YAML}
type: note
links:
  - target: sample
    relation: related_to
---
see [[sample]]
"""

EVENT = f"""---
id: ev1
title: {TITLE_YAML}
type: event
date: "2026-01-02"
---
x
"""

# A file the indexer cannot parse, whose *name* carries the shapes a path can.
MALFORMED_NAME = "bad\x1b]0;x\x07[bold]y\\.md"


def _world(cli_world, tmp_path):
    root = tmp_path / "w"
    kbs = [
        KBConfig(name="test-kb", path=root / "kb", kb_type="generic"),
        KBConfig(name="sw", path=root / "sw", kb_type="software"),
        KBConfig(name="zk", path=root / "zk", kb_type="zettelkasten"),
        KBConfig(name="soc", path=root / "soc", kb_type="social"),
        KBConfig(name="enc", path=root / "enc", kb_type="encyclopedia"),
        KBConfig(name="inv", path=root / "inv", kb_type="journalism-investigation"),
    ]
    w = cli_world(kbs=kbs)
    w.add_entry("test-kb", SAMPLE)
    w.add_entry("test-kb", LINKER)
    w.add_entry("test-kb", EVENT)
    head = f"title: {TITLE_YAML}\n"
    w.add_entry(
        "sw",
        f"---\nid: bl\n{head}type: backlog_item\nkind: bug\nstatus: proposed\n"
        "priority: high\n---\nx\n",
    )
    w.add_entry(
        "zk",
        f"---\nid: z1\n{head}type: zettel\nzettel_type: fleeting\n"
        "processing_stage: capture\n---\nx\n",
    )
    w.add_entry("soc", f"---\nid: s1\n{head}type: writeup\n---\nx\n")
    w.add_entry("enc", f"---\nid: a1\n{head}type: article\n---\nx\n")
    w.add_entry("inv", f"---\nid: p1\n{head}type: person\nimportance: 5\n---\nx\n")
    return w


@dataclasses.dataclass
class Ran:
    exit_code: int
    output: str


def _run(world, args, *, tty: bool, read: bool = False) -> Ran:
    """Run the installed CLI in a process of its own, stdout a pipe.

    A Rich console reads ``COLUMNS`` and whether stdout is a terminal once,
    when it is made (at import), so the regime is set where production sets
    it: in the environment the process starts with. ``FORCE_COLOR`` is Rich's
    "stdout is a terminal".
    """
    entry = "pyrite.read_cli" if read else "pyrite.cli"
    env = {k: v for k, v in os.environ.items() if k not in ("FORCE_COLOR", "NO_COLOR")}
    env.update(PYRITE_CONFIG_DIR=str(world.config_dir), COLUMNS="400", TERM="xterm-256color")
    if tty:
        env["FORCE_COLOR"] = "1"
    done = subprocess.run(
        [sys.executable, "-c", f"from {entry} import main; main()", *args],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=120,
        check=False,
    )
    return Ran(done.returncode, done.stdout.decode("utf-8", "replace"))


def _cells(text: str) -> str:
    """Each table column's cells top to bottom, wrapped lines joined: a cell
    Rich folded over two lines reads back whole (the titles hold no spaces)."""
    rows = [
        [cell.strip() for cell in line.strip().strip("│").split("│")]
        for line in text.splitlines()
        if line.startswith("│")
    ]
    width = max((len(r) for r in rows), default=0)
    return "\n".join("".join(r[i] for r in rows if i < len(r)) for i in range(width))


def _assert_inert(out: str, *, tty: bool, escapes, markup: bool) -> None:
    printed = OWN_STYLING.sub("", out) if tty else out
    raw = sorted({f"U+{ord(c):04X}" for c in FORBIDDEN.findall(printed)})
    assert not raw, f"control characters reached the terminal: {raw}\n{out!r}"
    seen = printed + "\n" + _cells(printed)
    missing = [e for e in escapes if e not in seen]
    assert not missing, f"escaped form not visible: {missing}\n{out!r}"
    if markup:
        # Printed literally, the trailing backslash not eating the closing tag
        # of the console's own styling.
        assert TITLE_TAIL in seen, f"markup or backslash altered\n{out!r}"
        assert "[/" not in seen.replace("[/red]", ""), f"own markup leaked\n{out!r}"
    if markup is True:
        # ...and the backslash once, not doubled. (``YAML`` cases print a
        # YAML frontmatter, where ``\\`` is how one backslash is written.)
        assert TITLE_TAIL + "\\" not in seen, f"backslash doubled\n{out!r}"


# A get in markdown starts with the entry's YAML frontmatter.
YAML = "yaml"

# (id, args, escapes, markup: True, YAML, or False for no title printed)
CASES = [
    ("get-rich", ["get", "sample", "-k", "test-kb", "--format", "rich"], TITLE_ESCAPES, True),
    (
        "get-markdown",
        ["get", "sample", "-k", "test-kb", "--format", "markdown"],
        BODY_ESCAPES,
        YAML,
    ),
    (
        "get-table",
        ["get", "sample", "-k", "test-kb", "--format", "rich", "--fields", "id,title"],
        TITLE_ESCAPES,
        True,
    ),
    (
        "list-entries-rich",
        ["list-entries", "-k", "test-kb", "--format", "rich"],
        TITLE_ESCAPES,
        True,
    ),
    (
        "list-entries-markdown",
        ["list-entries", "-k", "test-kb", "--format", "markdown"],
        TITLE_ESCAPES,
        True,
    ),
    ("recent-rich", ["recent", "-k", "test-kb", "--format", "rich"], TITLE_ESCAPES, True),
    ("recent-markdown", ["recent", "-k", "test-kb", "--format", "markdown"], TITLE_ESCAPES, True),
    ("search-rich", ["search", "marker", "-k", "test-kb", "--format", "rich"], TITLE_ESCAPES, True),
    (
        "search-markdown",
        ["search", "marker", "-k", "test-kb", "--format", "markdown"],
        TITLE_ESCAPES,
        True,
    ),
    ("tags-rich", ["tags", "-k", "test-kb", "--format", "rich"], TAG_ESCAPES, False),
    ("tags-markdown", ["tags", "-k", "test-kb", "--format", "markdown"], TAG_ESCAPES, False),
    (
        "backlinks-rich",
        ["backlinks", "sample", "-k", "test-kb", "--format", "rich"],
        TITLE_ESCAPES,
        True,
    ),
    (
        "backlinks-markdown",
        ["backlinks", "sample", "-k", "test-kb", "--format", "markdown"],
        TITLE_ESCAPES,
        True,
    ),
    ("orient-rich", ["orient", "-k", "test-kb", "--format", "rich"], TITLE_ESCAPES, True),
    ("timeline-rich", ["timeline", "--format", "rich"], TITLE_ESCAPES, True),
    ("timeline-markdown", ["timeline", "--format", "markdown"], TITLE_ESCAPES, True),
    ("sw-backlog", ["sw", "backlog", "-k", "sw", "--format", "rich"], TITLE_ESCAPES, True),
    # Detail commands: one entry's fields, printed in lines of our own markup.
    (
        "sw-check-ready",
        ["sw", "check-ready", "bl", "-k", "sw", "--format", "rich"],
        TITLE_ESCAPES,
        True,
    ),
    (
        "sw-context-for-item",
        ["sw", "context-for-item", "bl", "-k", "sw", "--format", "rich"],
        TITLE_ESCAPES,
        True,
    ),
    ("zettel-inbox", ["zettel", "inbox", "-k", "zk"], TITLE_ESCAPES, True),
    ("social-newest", ["social", "newest", "-k", "soc"], TITLE_ESCAPES, True),
    ("wiki-stubs", ["wiki", "stubs", "-k", "enc"], TITLE_ESCAPES, True),
    ("investigation-entities", ["investigation", "entities", "-k", "inv"], TITLE_ESCAPES, True),
]

READ_CASES = [
    ("read-get-rich", ["get", "sample", "-k", "test-kb"], TITLE_ESCAPES, True),
    (
        "read-get-markdown",
        ["get", "sample", "-k", "test-kb", "--format", "markdown"],
        BODY_ESCAPES,
        YAML,
    ),
    ("read-tags-rich", ["tags", "-k", "test-kb"], TAG_ESCAPES, False),
    ("read-backlinks-rich", ["backlinks", "sample", "-k", "test-kb"], TITLE_ESCAPES, True),
    (
        "read-backlinks-markdown",
        ["backlinks", "sample", "-k", "test-kb", "--format", "markdown"],
        TITLE_ESCAPES,
        True,
    ),
    ("read-timeline-rich", ["timeline"], TITLE_ESCAPES, True),
    ("read-timeline-markdown", ["timeline", "--format", "markdown"], TITLE_ESCAPES, True),
]

REGIMES = [pytest.param(False, id="piped"), pytest.param(True, id="tty")]


@pytest.mark.parametrize("tty", REGIMES)
@pytest.mark.parametrize(
    ("args", "escapes", "markup"), [pytest.param(*c[1:], id=c[0]) for c in CASES]
)
def test_listing_and_reading_commands_print_content_inert(
    cli_world, tmp_path, args, escapes, markup, tty
):
    world = _world(cli_world, tmp_path)
    result = _run(world, args, tty=tty)
    assert result.exit_code == 0, result.output
    _assert_inert(result.output, tty=tty, escapes=escapes, markup=markup)


@pytest.mark.parametrize("tty", REGIMES)
@pytest.mark.parametrize(
    ("args", "escapes", "markup"), [pytest.param(*c[1:], id=c[0]) for c in READ_CASES]
)
def test_pyrite_read_prints_content_inert(cli_world, tmp_path, args, escapes, markup, tty):
    world = _world(cli_world, tmp_path)
    result = _run(world, args, tty=tty, read=True)
    assert result.exit_code == 0, result.output
    _assert_inert(result.output, tty=tty, escapes=escapes, markup=markup)


@pytest.mark.parametrize("tty", REGIMES)
def test_index_sync_names_a_malformed_file_inert(cli_world, tmp_path, tty):
    world = _world(cli_world, tmp_path)
    (world.kb_path("test-kb") / MALFORMED_NAME).write_text("---\ntitle: [unclosed\n---\nbody\n")
    result = _run(world, ["index", "sync"], tty=tty)
    assert result.exit_code == 0, result.output
    _assert_inert(result.output, tty=tty, escapes=TAG_ESCAPES, markup=False)
    assert "[bold]y\\" in OWN_STYLING.sub("", result.output)


@pytest.mark.parametrize("tty", REGIMES)
def test_ids_missing_names_a_file_inert(cli_world, tmp_path, tty):
    world = _world(cli_world, tmp_path)
    (world.kb_path("test-kb") / MALFORMED_NAME).write_text(
        "---\ntitle: plain\ntype: note\n---\nb\n"
    )
    result = _run(world, ["ids", "missing", "-k", "test-kb", "--format", "text"], tty=tty)
    assert result.exit_code == 3, result.output  # an id-less file: outside the contract
    _assert_inert(result.output, tty=tty, escapes=TAG_ESCAPES, markup=False)
    assert "[bold]y\\" in OWN_STYLING.sub("", result.output)


@pytest.mark.parametrize("tty", REGIMES)
def test_readme_on_stdout_prints_content_inert(cli_world, tmp_path, tty):
    world = _world(cli_world, tmp_path)
    result = _run(world, ["readme", "-k", "test-kb"], tty=tty)
    assert result.exit_code == 0, result.output
    _assert_inert(result.output, tty=tty, escapes=TITLE_ESCAPES, markup=YAML)


@pytest.mark.parametrize("tty", REGIMES)
def test_pyrite_read_error_line_shows_content_inert(cli_world, tmp_path, tty):
    """An error that names what was asked for (here an entry id) prints it with
    every control character shown, none dropped, and its markup literal."""
    world = _world(cli_world, tmp_path)
    asked = "x\x1b]0;\x07\x08\x0b\x0c\x0d\x9b\x7f[red]y[/red]"
    result = _run(world, ["get", asked, "-k", "test-kb"], tty=tty, read=True)
    assert result.exit_code == 1, result.output
    escapes = ("\\x1b", "\\x07", "\\x08", "\\x0b", "\\x0c", "\\x0d", "\\x9b", "\\x7f")
    _assert_inert(result.output, tty=tty, escapes=escapes, markup=False)
    assert "[red]y[/red]" in OWN_STYLING.sub("", result.output)


# -- schema-warning lines: a field value is content --------------------------

# A select field that takes any value but warns on an off-list one: the
# warning carries the value as `got`.
WARNING_KB_YAML = """\
name: test-kb
types:
  note:
    fields:
      mood: {type: select, options: [calm], allow_other: true}
  task:
    fields:
      mood: {type: select, options: [calm], allow_other: true}
"""
# Markup, a link tag and a control character (BEL) in the field value.
WARNED_VALUE = "a[red]x[/red][link=https://e.example]L[/link]\x07Z"
# How it must print: the warning line is JSON, which writes BEL as \u0007;
# the markup and the link tag as written.
WARNED_SHOWN = 'a[red]x[/red][link=https://e.example]L[/link]\\u0007Z"'


def _warning_world(cli_world, tmp_path):
    world = cli_world(kbs=[KBConfig(name="test-kb", path=tmp_path / "w" / "kb", kb_type="generic")])
    (world.kb_path("test-kb") / "kb.yaml").write_text(WARNING_KB_YAML)
    return world


def _warning_import_file(tmp_path) -> Path:
    path = tmp_path / "imp.json"
    path.write_text(json.dumps([{"title": "imp", "entry_type": "note", "mood": WARNED_VALUE}]))
    return path


WARNING_COMMANDS = {
    "create": lambda tmp: [
        "create", "-k", "test-kb", "-t", "note", "--title", "hello",
        "-f", f"mood={WARNED_VALUE}", "--format", "rich",
    ],
    "task-create": lambda tmp: [
        "task", "create", "tt", "-k", "test-kb", "--field", f"mood={WARNED_VALUE}",
        "--format", "rich",
    ],
    "import": lambda tmp: ["import", str(_warning_import_file(tmp)), "-k", "test-kb"],
}  # fmt: skip


@pytest.mark.parametrize("tty", REGIMES)
@pytest.mark.parametrize("command", sorted(WARNING_COMMANDS))
def test_schema_warning_lines_print_a_field_value_literally(cli_world, tmp_path, command, tty):
    world = _warning_world(cli_world, tmp_path)
    result = _run(world, WARNING_COMMANDS[command](tmp_path), tty=tty)
    assert result.exit_code == 0, result.output
    printed = OWN_STYLING.sub("", result.output) if tty else result.output
    assert not FORBIDDEN.findall(printed), repr(result.output)
    # No hyperlink was opened: the link tag is text.
    assert "\x1b]8;" not in result.output, repr(result.output)
    warning = [line for line in printed.splitlines() if "Warning:" in line]
    assert warning, repr(result.output)
    assert WARNED_SHOWN in warning[0], repr(result.output)


# -- investigation export on stdout: a pack is content -----------------------


@pytest.mark.parametrize("tty", REGIMES)
def test_investigation_export_markdown_on_stdout_prints_content_inert(cli_world, tmp_path, tty):
    world = _world(cli_world, tmp_path)
    result = _run(world, ["investigation", "export", "-k", "inv", "--format", "markdown"], tty=tty)
    assert result.exit_code == 0, result.output
    _assert_inert(result.output, tty=tty, escapes=TITLE_ESCAPES, markup=True)


@pytest.mark.parametrize("tty", REGIMES)
@pytest.mark.parametrize("asked", [[], ["--format", "json"]], ids=["default", "json"])
def test_investigation_export_json_on_stdout_is_the_pack_as_written(
    cli_world, tmp_path, asked, tty
):
    """json is for programs: the document as serialised, never read as markup
    or coloured, and, as every other ``--format json`` output, with no control
    character on stdout (each written as a ``\\u`` escape): the same document
    as the ``-o`` file."""
    world = _world(cli_world, tmp_path)
    args = ["investigation", "export", "-k", "inv", *asked]
    result = _run(world, args, tty=tty)
    assert result.exit_code == 0, result.output
    raw = sorted({f"U+{ord(c):04X}" for c in FORBIDDEN.findall(result.output)})
    assert not raw, f"control characters reached the terminal: {raw}\n{result.output!r}"
    pack = json.loads(result.output)
    assert json.dumps(TITLE_TAIL)[1:-1] in json.dumps(pack), result.output
    written = tmp_path / "pack.json"
    assert _run(world, [*args, "-o", str(written)], tty=tty).exit_code == 0
    assert pack == json.loads(written.read_text(encoding="utf-8"))


def test_export_as_json_ascii_only_escapes_every_control_character():
    """The serialiser the export prints on stdout: every control character,
    DEL and C1 among them, as a ``\\u`` escape, the same document. The default
    (the ``-o`` file) keeps non-ASCII characters as they are."""
    from pyrite_journalism_investigation.export import export_as_json

    pack = {"title": "a\x1bb\x7fc\x9bd\u00e9"}
    shown = export_as_json(pack, ascii_only=True)
    assert not FORBIDDEN.findall(shown), repr(shown)
    assert "\\u007f" in shown and "\\u009b" in shown
    assert json.loads(shown) == pack
    assert "\u00e9" in export_as_json(pack)


# -- tags: a tag name is content ---------------------------------------------

MARKED_TAG = "m[red]x[/red][link=https://e.example]L[/link]\x1b]0;t\x07g"
MARKED_TAG_SHOWN = "m[red]x[/red][link=https://e.example]L[/link]\\x1b]0;t\\x07g"
TAGS_CASES = [
    pytest.param(False, ["tags", "-k", "test-kb", "--format", fmt], id=f"pyrite-{fmt}")
    for fmt in ("rich", "markdown")
] + [
    pytest.param(True, ["tags", "-k", "test-kb", *extra], id=f"pyrite-read-{name}")
    for name, extra in (("rich", []), ("markdown", ["--format", "markdown"]))
]


@pytest.mark.parametrize("tty", REGIMES)
@pytest.mark.parametrize(("read", "args"), TAGS_CASES)
def test_tags_print_a_tag_name_inert(cli_world, tmp_path, read, args, tty):
    world = cli_world(kbs=[KBConfig(name="test-kb", path=tmp_path / "kb", kb_type="generic")])
    world.add_entry(
        "test-kb",
        f"---\nid: tagged\ntitle: plain\ntype: note\ntags: [{json.dumps(MARKED_TAG)}]\n---\nb\n",
    )
    result = _run(world, args, tty=tty, read=read)
    assert result.exit_code == 0, result.output
    printed = OWN_STYLING.sub("", result.output) if tty else result.output
    assert not FORBIDDEN.findall(printed), repr(result.output)
    assert MARKED_TAG_SHOWN in printed + "\n" + _cells(printed), repr(result.output)


# -- error lines: control characters shown, never dropped --------------------

ERROR_TEXT = "x\x1b]0;\x07\x08\x0b\x0c\x0d\x9b\x7f[red]y[/red]"
ERROR_SHOWN = "x\\x1b]0;\\x07\\x08\\x0b\\x0c\\x0d\\x9b\\x7f[red]y[/red]"


def test_rich_error_line_shows_control_characters_as_escapes(capsys):
    from pyrite.utils.errors import _print_error_line

    _print_error_line({"error_code": "NOT_FOUND", "error": ERROR_TEXT, "suggestion": ERROR_TEXT})
    out = capsys.readouterr().out
    assert not FORBIDDEN.findall(OWN_STYLING.sub("", out)), repr(out)
    assert out.count(ERROR_SHOWN) == 2, repr(out)


def test_a_click_error_shows_control_characters_as_escapes(capsys):
    import typer

    from pyrite.utils.errors import _print_click_error, _tell_a_person

    error = typer.BadParameter(ERROR_TEXT)
    _tell_a_person(error)
    err = capsys.readouterr().err
    assert err == f"Error: Invalid value: {ERROR_SHOWN}\n", repr(err)

    _print_click_error(error, "rich")
    captured = capsys.readouterr()
    assert ERROR_SHOWN in captured.out, repr(captured.out)
    assert ERROR_SHOWN in captured.err, repr(captured.err)
    for stream in (captured.out, captured.err):
        assert not FORBIDDEN.findall(OWN_STYLING.sub("", stream)), repr(stream)


@pytest.mark.parametrize("tty", REGIMES)
def test_get_not_found_error_line_shows_content_inert(cli_world, tmp_path, tty):
    world = _world(cli_world, tmp_path)
    result = _run(world, ["get", ERROR_TEXT, "-k", "test-kb", "--format", "rich"], tty=tty)
    assert result.exit_code == 1, result.output
    escapes = ("\\x1b", "\\x07", "\\x08", "\\x0b", "\\x0c", "\\x0d", "\\x9b", "\\x7f")
    _assert_inert(result.output, tty=tty, escapes=escapes, markup=False)
    assert "[red]y[/red]" in OWN_STYLING.sub("", result.output)


# -- csv's stderr notes: entry-derived values inert --------------------------


def test_csv_entry_warning_notes_print_entry_values_inert(capsys):
    from pyrite.cli.output import note_entry_warnings

    note_entry_warnings(
        {"results": [{"id": "a\x1bb\x9b", "entry_warnings": ["w\x07[red]v[/red]\x0d"]}]}
    )
    err = capsys.readouterr().err
    assert err == "warning: a\\x1bb\\x9b: w\\x07[red]v[/red]\\x0d\n", repr(err)


def test_markup_in_a_title_prints_literally_in_rich_output(cli_world, tmp_path):
    world = _world(cli_world, tmp_path)
    result = _run(world, ["get", "sample", "-k", "test-kb", "--format", "rich"], tty=False)
    assert result.exit_code == 0, result.output
    assert "[red]x[/red]" in result.output


# -- json, yaml and csv: byte for byte what they were ------------------------

GOLDENS = Path(__file__).parent / "fixtures" / "cli_output_inert_goldens.json"
REGENERATE = os.environ.get("PYRITE_INERT_GOLDENS_REGENERATE") == "1"

MACHINE_CASES = {
    f"{name}-{fmt}": [*args, "--format", fmt]
    for fmt in ("json", "yaml", "csv")
    for name, args in (
        ("get", ["get", "sample", "-k", "test-kb", "--fields", "id,title,body,tags"]),
        ("search", ["search", "marker", "-k", "test-kb", "--fields", "id,title"]),
        (
            "list-entries",
            ["list-entries", "-k", "test-kb", "--type", "note", "--fields", "id,title"],
        ),
    )
}


@pytest.mark.control(reason="pins json/yaml/csv bytes as they were before the change")
@pytest.mark.parametrize("tty", REGIMES)
@pytest.mark.parametrize("case", sorted(MACHINE_CASES))
def test_machine_formats_are_byte_identical(cli_world, tmp_path, case, tty):
    world = cli_world(kbs=[KBConfig(name="test-kb", path=tmp_path / "kb", kb_type="generic")])
    world.add_entry("test-kb", SAMPLE)
    # In process, as the goldens were taken: no console is involved, and the
    # runner is what they were recorded through.
    from typer.testing import CliRunner

    from pyrite.cli import app

    with world.pointed():
        result = CliRunner().invoke(
            app, MACHINE_CASES[case], env={"FORCE_COLOR": "1" if tty else None}
        )
    assert result.exit_code == 0, result.output
    goldens = json.loads(GOLDENS.read_text()) if GOLDENS.exists() else {}
    if REGENERATE:
        goldens[case] = result.output
        GOLDENS.write_text(json.dumps(goldens, indent=1, sort_keys=True) + "\n")
    assert result.output == goldens[case]


# -- markup_line: our markup, content in its holes ---------------------------


def test_markup_line_keeps_content_literal_and_our_styles():
    from rich.text import Text

    from pyrite.cli.output import markup_line

    line = markup_line("[green]Created:[/green] {} ([dim]{}[/dim]) {{x}}", "a[red]b[/red]\x07\\", 3)
    assert line.plain == "Created: a[red]b[/red]\\x07\\ (3) {x}"
    styled = {(line.plain[s.start : s.end], str(s.style)) for s in line.spans}
    assert ("Created:", "green") in styled
    assert ("3", "dim") in styled
    assert not any("red" in str(s.style) for s in line.spans)
    # A Text value is ours: placed as built, under the hole's style.
    ok = markup_line("[bold]{}: {}[/bold]", Text.from_markup("[green]ok[/green]"), "z")
    assert ok.plain == "ok: z"
    assert {str(s.style) for s in ok.spans} >= {"bold", "green"}


def test_markup_line_refuses_a_count_mismatch():
    from pyrite.cli.output import markup_line

    with pytest.raises((ValueError, IndexError)):
        markup_line("{} {}", "one")


# -- the two ways out --------------------------------------------------------


def test_cli_console_escapes_content_and_keeps_its_own_styling(monkeypatch):
    import io

    from rich.table import Table
    from rich.text import Text

    from pyrite.cli.output import cli_console

    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    console = cli_console()
    console.file = io.StringIO()
    console.print("[green]ok[/green] a\x1bb\x07c", Text("d\x9be\x00f", style="red"))
    table = Table()
    table.add_column("T")
    table.add_row("g\x7fh")
    console.print(table)
    out = console.file.getvalue()
    assert "\x1b[32m" in out  # the console's own green survives
    seen = OWN_STYLING.sub("", out)
    assert not FORBIDDEN.findall(seen), repr(out)
    for shown in ("a\\x1bb", "\\x07c", "d\\x9be\\x00f", "g\\x7fh"):
        assert shown in seen, (shown, out)


@pytest.mark.parametrize("fmt", ["json", "yaml", "csv"])
def test_emit_writes_machine_formats_unchanged(fmt, capsys):
    from pyrite.cli.output import emit

    text = "a\x1bb\x07c\x9bd\x7fe\x00f\\"
    emit(text, fmt)
    assert capsys.readouterr().out == text + "\n"


@pytest.mark.parametrize("fmt", ["markdown", "rich", "text", "anything-else"])
def test_emit_escapes_every_other_format(fmt, capsys):
    from pyrite.cli.output import emit

    emit("a\x1bb\tc\nd\x9be\x7f\x00\r[red]x[/red]\\", fmt)
    out = capsys.readouterr().out
    assert out == "a\\x1bb\tc\nd\\x9be\\x7f\\x00\\x0d[red]x[/red]\\\n"


# -- structural: nothing reaches the terminal another way --------------------

CLI_MODULES = sorted(
    [
        *(REPO / "pyrite" / "cli").glob("*.py"),
        REPO / "pyrite" / "read_cli.py",
        REPO / "pyrite" / "utils" / "errors.py",
        *REPO.glob("extensions/*/src/*/cli.py"),
    ]
)
OUTPUT_MODULE = REPO / "pyrite" / "cli" / "output.py"

# Producers of pre-formatted text that may carry content.
FORMATTERS = {"format_output", "_format_output", "format_response", "document"}

# Functions whose echo of a formatted string is not routed through ``emit``,
# each with the reason. It can only shrink.
UNROUTED: set[tuple[str, str]] = set()


def _rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def _call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Name):
            return f.id
        if isinstance(f, ast.Attribute):
            return f.attr
    return None


def _is_echo(node: ast.Call) -> bool:
    f = node.func
    if isinstance(f, ast.Attribute) and f.attr == "echo":
        return True
    return isinstance(f, ast.Name) and f.id in {"print", "echo"}


@pytest.mark.control(reason="holds on dev already: every console comes from cli_console()")
def test_no_console_is_made_outside_output_py():
    found = []
    for path in CLI_MODULES + sorted((REPO / "pyrite").rglob("*.py")):
        if path == OUTPUT_MODULE:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if _call_name(node) == "Console" and isinstance(node, ast.Call):
                found.append(f"{_rel(path)}:{node.lineno}")
    assert not found, f"make a console with cli_console(): {sorted(set(found))}"


def test_no_formatted_result_is_echoed_outside_emit():
    found = []
    for path in CLI_MODULES:
        tree = ast.parse(path.read_text())
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if (_rel(path), func.name) in UNROUTED:
                continue
            formatted: set[str] = set()
            for node in ast.walk(func):
                if isinstance(node, ast.Assign) and _call_name(node.value) in FORMATTERS:
                    for target in node.targets:
                        for name in ast.walk(target):
                            if isinstance(name, ast.Name):
                                formatted.add(name.id)
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Subscript):
                    if _call_name(node.value.value) in FORMATTERS:
                        for target in node.targets:
                            if isinstance(target, ast.Name):
                                formatted.add(target.id)
            for node in ast.walk(func):
                if not (isinstance(node, ast.Call) and _is_echo(node) and node.args):
                    continue
                arg = node.args[0]
                if isinstance(arg, ast.Subscript):
                    arg = arg.value
                if (isinstance(arg, ast.Name) and arg.id in formatted) or _call_name(
                    arg
                ) in FORMATTERS:
                    found.append(f"{_rel(path)}:{node.lineno} ({func.name})")
    assert not found, f"print a formatted result with output.emit(): {found}"


@pytest.mark.control(reason="keeps the UNROUTED list honest; not a behaviour change")
def test_unrouted_entries_still_exist():
    for rel, name in UNROUTED:
        tree = ast.parse((REPO / rel).read_text())
        names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        assert name in names, f"{rel}:{name} is gone; drop it from UNROUTED"


# -- the ratchet: content never reaches Rich as markup ------------------------


def _style_position(prefix: str) -> bool:
    """Inside an open ``[`` of the template: a style name, which is ours."""
    bare = re.sub(r"\\\[", "", prefix)
    return bare.rfind("[") > bare.rfind("]")


def _interpolations(node: ast.AST):
    """Every value an f-string puts into markup under ``node``. A ``literal()``
    is content made safe; a ``markup_line()``'s values are, and its template
    may interpolate only style names."""
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if name == "literal":
            return
        if name == "markup_line":
            template = node.args[0] if node.args else None
            if isinstance(template, ast.JoinedStr):
                prefix = ""
                for part in template.values:
                    if isinstance(part, ast.Constant):
                        prefix += part.value
                    else:
                        if not _style_position(prefix):
                            yield part.value
                        prefix += "x"
            return
    if isinstance(node, ast.JoinedStr):
        for part in node.values:
            if isinstance(part, ast.FormattedValue):
                yield part.value
        return
    for child in ast.iter_child_nodes(node):
        yield from _interpolations(child)


#: Builds whose result Rich prints as text, never reading markup in it.
_TEXT_BUILDS = {"literal", "Text", "Text.assemble"}
#: Renderables whose first argument Rich reads as markup (a str title or body).
_MARKUP_RENDERABLES = {"Panel", "Panel.fit", "Rule", "Tree", "Padding", "Align"}
#: Renderables that carry no markup of their own: a table's cells and title are
#: held by their own guards; Syntax and Markdown do not read Rich markup.
_RENDERABLES = {"Table", "Syntax", "Markdown", "backlinks_table", "projected_rich_table"}


def _judge(node: ast.AST, func: ast.AST | None, module: ast.AST, seen: frozenset = frozenset()):
    """What in ``node``, a value Rich reads as markup, is not known to be ours
    or safe: yields each such sub-expression.

    Safe: a constant; a ``literal`` / ``Text`` build; a ``markup_line`` or
    ``path_line`` whose template is a constant (an f-string template may
    interpolate only style names); a renderable; a name every assignment of
    which in the function is safe; a call to a function of the same module
    every ``return`` of which is safe. Anything else -- a bare value, a
    concatenation, ``.format``, ``%``, ``json.dumps(...)``, a template held in
    a variable -- is yielded, to be listed with a reason or fixed."""
    if isinstance(node, ast.Constant):
        return
    if isinstance(node, ast.JoinedStr):
        yield from _interpolations(node)
        return
    if isinstance(node, ast.IfExp):
        yield from _judge(node.body, func, module, seen)
        yield from _judge(node.orelse, func, module, seen)
        return
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        yield from _judge(node.left, func, module, seen)
        yield from _judge(node.right, func, module, seen)
        return
    if isinstance(node, ast.Call):
        name = ast.unparse(node.func)
        if name in _TEXT_BUILDS or name in _RENDERABLES:
            return
        if name in ("markup_line", "Text.from_markup") or name in _MARKUP_RENDERABLES:
            template = node.args[0] if node.args else None
            if template is None:
                return
            if name == "markup_line" and isinstance(template, ast.JoinedStr):
                yield from _interpolations(node)  # style names only
            else:
                yield from _judge(template, func, module, seen)
            return
        if name == "path_line":
            # The path is literal; the prefix and suffix are our markup.
            labels = [*node.args[:1], *node.args[2:3]]
            labels += [k.value for k in node.keywords if k.arg in ("prefix", "suffix")]
            for label in labels:
                yield from _judge(label, func, module, seen)
            return
        if name in ("Group", "Columns"):
            for arg in node.args:
                yield from _judge(arg, func, module, seen)
            return
        helper = next(
            (
                f
                for f in ast.walk(module)
                if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef) and f.name == name
            ),
            None,
        )
        if helper is not None and f"def {name}" not in seen:
            returns = [r.value for r in ast.walk(helper) if isinstance(r, ast.Return) and r.value]
            inner = seen | {f"def {name}"}
            if returns and not any(
                bad for value in returns for bad in _judge(value, helper, module, inner)
            ):
                return
        yield node
        return
    if isinstance(node, ast.Name) and node.id in seen:
        return  # already being judged: its other assignments decide
    if isinstance(node, ast.Name) and func is not None:
        values = []
        for sub in ast.walk(func):
            if isinstance(sub, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == node.id for t in sub.targets
            ):
                values.append(sub.value)
            elif isinstance(sub, ast.AnnAssign | ast.AugAssign) and (
                isinstance(sub.target, ast.Name) and sub.target.id == node.id
            ):
                if sub.value is None:
                    continue
                if isinstance(sub, ast.AugAssign):  # x += y: x was something, plus y
                    values.append(ast.BinOp(ast.Name(node.id), ast.Add(), sub.value))
                else:
                    values.append(sub.value)
            elif isinstance(sub, ast.For | ast.comprehension | ast.With | ast.arg | ast.NamedExpr):
                bound = (
                    [sub.arg]
                    if isinstance(sub, ast.arg)
                    else [n.id for n in ast.walk(sub.target) if isinstance(n, ast.Name)]
                    if isinstance(sub, ast.For | ast.comprehension | ast.NamedExpr)
                    else [
                        n.id
                        for item in sub.items
                        if item.optional_vars is not None
                        for n in ast.walk(item.optional_vars)
                        if isinstance(n, ast.Name)
                    ]
                )
                if node.id in bound:  # bound to something this rule cannot read
                    yield node
                    return
        if not values:
            yield node
            return
        flagged = [bad for value in values for bad in _judge(value, func, module, seen | {node.id})]
        # A name built of unknown pieces is reported as the name, once.
        if flagged:
            yield node
        return
    yield node


def _enclosing(node: ast.AST, parents: dict) -> ast.AST | None:
    up = node
    while up in parents:
        up = parents[up]
        if isinstance(up, ast.FunctionDef | ast.AsyncFunctionDef):
            return up
    return None


def _print_sites_in(tree: ast.AST, rel: str) -> set[tuple[str, str, str]]:
    """Every positional argument to a ``.print(`` under ``tree`` that Rich may
    read as markup and that is not known safe (``_judge``), as (module,
    function, source). A call with ``markup=False`` reads no markup."""
    found = set()
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
            continue
        if call.func.attr != "print":  # the builtin print() reads no markup
            continue
        if any(
            k.arg == "markup" and isinstance(k.value, ast.Constant) and k.value.value is False
            for k in call.keywords
        ):
            continue
        func = _enclosing(call, parents)
        name = func.name if func is not None else "<module>"
        for arg in call.args:
            for value in _judge(arg, func, tree):
                found.add((rel, name, ast.unparse(value)))
    # Markup wherever it is built, printed or not: a Text.from_markup( (in a
    # markup_line hole, appended to a Text, kept for later) and the markup
    # of a Panel or Rule (its first argument, its title and subtitle).
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        callee = ast.unparse(call.func)
        markup: list[ast.AST] = []
        if callee == "Text.from_markup":
            markup = call.args[:1]
        elif callee in _MARKUP_RENDERABLES:
            markup = [*call.args[:1]]
            markup += [k.value for k in call.keywords if k.arg in ("title", "subtitle")]
        if not markup:
            continue
        func = _enclosing(call, parents)
        name = func.name if func is not None else "<module>"
        for value in markup:
            for bad in _judge(value, func, tree):
                found.add((rel, name, ast.unparse(bad)))
    return found


def _markup_sites() -> set[tuple[str, str, str]]:
    found = set()
    for path in CLI_MODULES:
        tree = ast.parse(path.read_text())
        found |= _print_sites_in(tree, _rel(path))
        parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
        # A path_line's labels are markup wherever it is built.
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call) and _call_name(call) == "path_line"):
                continue
            func = _enclosing(call, parents)
            for arg in call.args:
                for value in _interpolations(arg):
                    found.add((_rel(path), func.name if func else "<module>", ast.unparse(value)))
        # A table's title is markup too.
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and _call_name(call) == "Table":
                for kw in call.keywords:
                    if kw.arg == "title":
                        func = next(
                            (
                                f.name
                                for f in ast.walk(tree)
                                if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)
                                and f.lineno <= call.lineno <= f.end_lineno
                                and not any(
                                    isinstance(g, ast.FunctionDef | ast.AsyncFunctionDef)
                                    and g is not f
                                    and f.lineno < g.lineno <= call.lineno <= g.end_lineno
                                    for g in ast.walk(f)
                                )
                            ),
                            "<module>",
                        )
                        for value in _interpolations(kw.value):
                            found.add((_rel(path), func, ast.unparse(value)))
    return found


#: What a table cell may be built with: content made safe, or our own markup.
SAFE_CELL_CALLS = {"literal", "markup_line", "path_line", "Text.from_markup", "Text.assemble"}


def _table_cells() -> set[tuple[str, str, str]]:
    """Every ``add_row`` cell that is not a constant or a safe build: Rich
    reads a str cell as markup."""
    found = set()
    for path in CLI_MODULES:
        tree = ast.parse(path.read_text())
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for call in ast.walk(func):
                if not (isinstance(call, ast.Call) and _call_name(call) == "add_row"):
                    continue
                for cell in call.args:
                    if isinstance(cell, ast.Starred):
                        cell = cell.value
                    if isinstance(cell, ast.Constant):
                        continue
                    if isinstance(cell, ast.Call) and ast.unparse(cell.func) in SAFE_CELL_CALLS:
                        continue
                    found.add((_rel(path), func.name, ast.unparse(cell)))
    return found


# Values interpolated into markup that are not KB content, each with why. It
# can only shrink: a converted site leaves it, a new one fails until judged
# (content goes through literal() or markup_line(); only what is ours stays).
MARKUP_NOT_CONTENT: dict[tuple[str, str, str], str] = {
    ("extensions/zettelkasten/src/pyrite_zettelkasten/cli.py", "zettel_new", "zettel_type"): (
        "the --type option, a choice from argv"
    ),
    ("pyrite/cli/index_commands.py", "_print_file_links", "line"): (
        "a heading the code wrote, with a count in it"
    ),
    ("pyrite/cli/index_commands.py", "_print_file_links", "style"): "a style name the code chose",
    (
        "pyrite/cli/kb_commands.py",
        "kb_health",
        "'exists' if result['path_exists'] else 'MISSING'",
    ): "one of two words the code wrote",
    ("pyrite/cli/schema_commands.py", "schema_validate", "clean_files"): "a count",
    ("pyrite/cli/schema_commands.py", "schema_validate", "error_count"): "a count",
    ("pyrite/cli/schema_commands.py", "schema_validate", "len(md_files)"): "a count",
    ("pyrite/cli/schema_commands.py", "schema_validate", "warning_count"): "a count",
    ("pyrite/cli/__init__.py", "_version_callback", "__version__"): "the package's version",
    # Text.from_markup inside the helpers: the markup is the caller's, judged
    # at each call site (a markup_line template, a path_line label).
    ("pyrite/cli/output.py", "markup_line", "template.format(*[_HOLE] * len(values))"): (
        "the caller's template with private-use holes; content fills the holes as literal()"
    ),
    ("pyrite/cli/output.py", "label", "part"): (
        "a path_line prefix or suffix: our markup, judged where path_line is called"
    ),
    (
        "pyrite/cli/qa_commands.py",
        "_print_rubric_line",
        "styles.get(kind, '[dim]\\\\[?][/dim]')",
    ): "one of five constant tags the function defines",
    # Table titles.
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "claims",
        "result['count']",
    ): "a count",
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "entities",
        "result['count']",
    ): "a count",
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "money_flow",
        "len(result['flows'])",
    ): "a count",
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "sources",
        "result['count']",
    ): "a count",
    (
        "extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py",
        "timeline",
        "result['count']",
    ): "a count",
    ("extensions/social/src/pyrite_social/cli.py", "social_top", "period"): (
        "the --period option, a choice from argv"
    ),
    ("extensions/software-kb/src/pyrite_software_kb/cli.py", "sw_backlog", "group['count']"): (
        "a count, in a Text.assemble part (not markup)"
    ),
    ("pyrite/cli/browse_commands.py", "list_entries_cmd", "total"): "a count",
    ("pyrite/cli/browse_commands.py", "recent_entries", "len(entries)"): "a count",
    ("pyrite/cli/collection_commands.py", "query_entries", "total"): "a count",
    ("pyrite/cli/qa_commands.py", "qa_compact", "kb_name"): "the -k option, a KB name from argv",
    ("pyrite/cli/qa_commands.py", "qa_compact", "min_age"): "a number option",
    ("pyrite/cli/qa_commands.py", "qa_stale", "kb_name"): "the -k option, a KB name from argv",
    ("pyrite/cli/qa_commands.py", "qa_stale", "max_age"): "a number option",
    ("pyrite/cli/search_commands.py", "_search_files", "len(results)"): "a count",
    ("pyrite/cli/search_commands.py", "search", "len(results)"): "a count",
}


# One function per form a content string can reach ``.print(`` as markup. The
# ratchet must flag every one of them, however the string is built.
SEEDED_UNSAFE = """
import json

def bare(console, value):
    console.print(value)

def concatenation(console, value):
    console.print("[b]x:[/b] " + value)

def dot_format(console, value):
    console.print("[b]x:[/b] {}".format(value))

def percent(console, value):
    console.print("[b]x:[/b] %s" % value)

def fstring_bound_first(console, value):
    line = f"[b]x:[/b] {value}"
    console.print(line)

def template_in_a_variable(console, value):
    template = value
    console.print(markup_line(template, "y"))

def template_as_a_parameter(console, template):
    console.print(markup_line(template, "y"))

def json_dumps(console, value):
    console.print("[yellow]Warning:[/yellow]", json.dumps(value))

def a_second_argument(console, value):
    console.print("[b]x:[/b]", value)

def from_markup_of_a_value(console, value):
    console.print(Text.from_markup(value))

def panel_of_a_value(console, value):
    console.print(Panel(value))

def built_in_a_loop(console, values):
    for value in values:
        console.print(value)

def a_helper_returning_content(console, value):
    console.print(_helper(value))

def _helper(value):
    return "[b]" + value

def from_markup_in_a_hole(console, value):
    console.print(markup_line("[b]x:[/b] {}", Text.from_markup(value)))

def from_markup_appended(console, value):
    line = literal("x: ")
    line.append_text(Text.from_markup(value))
    console.print(line)

def from_markup_built_elsewhere(value):
    return {"label": Text.from_markup(value)}

def panel_title(console, value):
    console.print(Panel(literal("body"), title=value))

def panel_subtitle(console, value):
    console.print(Panel(literal("body"), subtitle=value))

def rule_title(console, value):
    console.print(Rule(title=value))

def panel_built_elsewhere(value):
    return Panel(literal("body"), title=f"[b]{value}[/b]")
"""

# Forms the ratchet must leave alone: ours, or content made safe.
SEEDED_SAFE = """
def constant(console):
    console.print("[green]Done[/green]")

def through_literal(console, value):
    console.print("[b]x:[/b]", literal(value))

def through_markup_line(console, value):
    console.print(markup_line("[b]x:[/b] {}", value))

def through_path_line(console, path):
    console.print(path_line("[green]Wrote[/green] ", path))

def bound_first(console, value):
    line = markup_line("[b]{}[/b]", value)
    line += literal(value)
    console.print(line)

def renderable(console, rows):
    table = Table(title="Entries")
    console.print(table)

def markup_off(console, value):
    console.print(value, markup=False)

def a_text_sum(console, value):
    console.print(Text("\\n") + literal(value, "bold"))

def a_helper_returning_text(console, value):
    console.print(_safe(value))

def _safe(value):
    return markup_line("[b]{}[/b]", value)

def from_markup_of_our_words_in_a_hole(console, value):
    console.print(markup_line("{}: {}", Text.from_markup("[green]ok[/green]"), value))

def titled_with_our_words(console, value):
    console.print(Panel(literal(value), title="[b]Entry[/b]", subtitle=literal(value)))
    console.print(Rule(title="Done"))
"""


def _seeded(source: str) -> dict[str, set[str]]:
    by_function: dict[str, set[str]] = {}
    for _, func, value in _print_sites_in(ast.parse(source), "seeded.py"):
        by_function.setdefault(func, set()).add(value)
    return by_function


def test_the_ratchet_flags_every_way_content_reaches_print_as_markup():
    tree = ast.parse(SEEDED_UNSAFE)
    seeded = {
        f.name for f in tree.body if isinstance(f, ast.FunctionDef) and not f.name.startswith("_")
    }
    flagged = _seeded(SEEDED_UNSAFE)
    missed = sorted(seeded - set(flagged))
    assert not missed, f"the ratchet does not see these forms: {missed}"


@pytest.mark.control(reason="negative control: the safe forms were never content-into-markup")
def test_the_ratchet_leaves_safe_forms_alone():
    assert _seeded(SEEDED_SAFE) == {}


def test_no_content_is_interpolated_into_markup():
    found = _markup_sites()
    new = sorted(found - set(MARKUP_NOT_CONTENT))
    assert not new, (
        "a value is interpolated into Rich markup: pass content through "
        "output.literal() or output.markup_line(), or, if it is not KB content, "
        f"list it in MARKUP_NOT_CONTENT with the reason: {new}"
    )
    gone = sorted(set(MARKUP_NOT_CONTENT) - found)
    assert not gone, f"MARKUP_NOT_CONTENT lists sites that no longer exist: {gone}"


# Functions whose Text(...) of a value is allowed, each with why. Empty: content
# becomes Text through literal(). It can only shrink.
TEXT_FENCED: set[tuple[str, str]] = set()


# Cells that are not built where they are added, each with why it is safe.
_SW = "extensions/software-kb/src/pyrite_software_kb/cli.py"
_SEARCH = "pyrite/cli/search_commands.py"
CELLS_BUILT_ELSEWHERE: dict[tuple[str, str, str], str] = {
    (_SW, "sw_backlog", "row_data"): "a list of literal() cells, and a rank number",
    (_SW, "sw_board_cmd", "status_str"): "empty, or Text.from_markup of our own words",
    ("pyrite/cli/kb_commands.py", "kb_discover", "status"): "Text.from_markup of our own words",
    ("pyrite/cli/clauses.py", "print_aggregate", "cells"): "a list of literal() cells",
    # `search` is nested in `register_search_command`: one site, both names.
    (_SEARCH, "register_search_command", "cells"): "a list of literal() cells",
    (_SEARCH, "search", "cells"): "a list of literal() cells",
    (_SEARCH, "register_search_command", "[literal(date)] if show_date else []"): "literal()",
    (_SEARCH, "search", "[literal(date)] if show_date else []"): "literal()",
}


def test_every_table_cell_is_literal_or_ours():
    found = _table_cells()
    new = sorted(found - set(CELLS_BUILT_ELSEWHERE))
    assert not new, (
        "a table cell reaches Rich as a str, which Rich reads as markup: build it "
        f"with output.literal() or output.markup_line(), or list it with why: {new}"
    )
    gone = sorted(set(CELLS_BUILT_ELSEWHERE) - found)
    assert not gone, f"CELLS_BUILT_ELSEWHERE lists cells that no longer exist: {gone}"


def test_no_text_is_built_from_a_value_outside_output_py():
    """``Text(value)`` drops BEL, BS, VT, FF and CR: content becomes Text
    through ``literal()``."""
    found = []
    for path in CLI_MODULES:
        if path == OUTPUT_MODULE:
            continue
        tree = ast.parse(path.read_text())
        fenced = {
            n
            for f in ast.walk(tree)
            if isinstance(f, ast.FunctionDef) and (_rel(path), f.name) in TEXT_FENCED
            for n in ast.walk(f)
        }
        for node in ast.walk(tree):
            if node in fenced:
                continue
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "Text"
                and node.args
                and not isinstance(node.args[0], ast.Constant)
            ):
                found.append(f"{_rel(path)}:{node.lineno}")
    assert not found, f"build content Text with output.literal(): {found}"
