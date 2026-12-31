"""CLI output formatting utilities.

Content is data, never terminal instructions. What the CLI prints for a person
leaves by one of two ways, and each shows a control character in KB content as
a visible escape (``\\x1b``) instead of passing it to the terminal:

- ``cli_console()``: every Rich console;
- ``emit()``: every pre-formatted string (``format_output()``,
  ``format_response()``), escaped unless its format is one a program reads
  (``MACHINE_FORMATS``, printed byte for byte).

Content enters Rich only through ``literal()``: a cell or a line on its own,
or a hole in a line of our own markup (``markup_line()``). Never inside an
f-string of markup, never through ``rich.markup.escape`` (which drops nothing
but doubles a trailing backslash). ``tests/test_cli_output_is_inert.py`` holds
both ways out and the rule, with a ratchet over every ``.print(`` in the CLI.
"""

import os
import re
import sys
from datetime import date
from typing import Any

import typer
from rich.console import Console
from rich.segment import Segment
from rich.text import Text

from ..formats import CSV_FORMATS
from ..utils.terminal_text import CONTROL as _CONTROL
from ..utils.terminal_text import inert

#: Width used when the output stream is not a terminal and ``COLUMNS`` is
#: unset: comfortably wider than any real table, so piped or captured output
#: sizes to a table's content instead of squeezing columns blank behind a
#: long id (#1866). Still finite: a table whose combined natural width
#: exceeds this can still be squeezed; that is Rich's ordinary behaviour at
#: any width.
_UNBOUNDED_WIDTH = 10_000


def _use_unbounded_width(*, stderr: bool) -> bool:
    """Should ``cli_console`` widen past Rich's narrow default width (#1866)?

    Maintainer decision (2026-11-22): tables render unbounded when the output
    stream is not a terminal, while interactive terminal sizing and an explicit
    ``COLUMNS`` remain unchanged. Checking the target stream directly means a
    command piped from an interactive shell (``pyrite sw backlog | less`` or
    ``> out.txt``, where stdin or stderr is still a terminal) still renders
    unbounded rather than squeezing columns against the terminal or 80-column
    default.
    """
    if "COLUMNS" in os.environ:
        return False
    stream = sys.stderr if stderr else sys.stdout
    return not (hasattr(stream, "isatty") and stream.isatty())


#: Formats a program reads. Printed byte for byte: json and yaml escape
#: control characters themselves, and csv / csv-safe emit CSV as serialized.
MACHINE_FORMATS = frozenset({"json", "yaml", *CSV_FORMATS})


class _InertConsole(Console):
    """A console that prints control characters in text as visible escapes.

    Strings are escaped before Rich turns them into ``Text``: ``Text`` drops
    BEL, BS, VT, FF and CR without a trace, and an escape keeps them visible
    (and keeps a table's column widths right).

    The per-segment pass in ``render`` is a backstop, not a path: it keeps a
    control character in a ``Text`` a caller built from reaching the terminal,
    but it runs after layout, so inside a table the escaped form can be cropped
    and BEL, BS, VT, FF and CR are already gone. Content goes in through
    ``literal()``, which escapes first. The console's own styling and control
    segments (cursor moves) are not text and stay.
    """

    def render_str(self, text: str, **kwargs: Any) -> Text:
        return super().render_str(inert(text), **kwargs)

    def render(self, renderable, options=None):
        for segment in super().render(renderable, options):
            if segment.control or not _CONTROL.search(segment.text):
                yield segment
            else:
                yield Segment(inert(segment.text), segment.style)


def cli_console(*, stderr: bool = False, highlight: bool = True) -> Console:
    """Keep CLI text, including paths, whole when output is captured or copied.

    A Rich renderable (a table) sizes from the terminal when the output stream
    is a terminal, or from an explicit ``COLUMNS``. When the output stream is
    not a terminal and ``COLUMNS`` is unset, the console widens past Rich's
    80-column fallback so columns are never dropped to blank cells behind a
    long id (#1866). Strings retain their literal line breaks instead of being
    folded or cropped.
    Control characters in text print as visible escapes (``_InertConsole``).
    """
    width = _UNBOUNDED_WIDTH if _use_unbounded_width(stderr=stderr) else None
    return _InertConsole(soft_wrap=True, stderr=stderr, highlight=highlight, width=width)


def literal(value: object, style: str = "") -> Text:
    """Content for a Rich cell or line: no markup, control characters shown,
    a trailing backslash kept."""
    return Text(inert(str(value)), style=style)


#: A hole in a ``markup_line`` template: a private-use character, never in
#: our own markup.
_HOLE = "\ue000"


def markup_line(template: str, *values: object) -> Text:
    """A line of our own markup with content in its holes.

    ``template`` is ours: Rich markup with ``{}`` for each value (``{{`` and
    ``}}`` for a literal brace, ``\\[`` for a literal bracket). Each value
    enters through ``literal()`` and takes the style of the hole it fills, so
    markup in content prints as written and no control character is dropped.
    A value that is already a ``Text`` (a piece of our own markup, made with
    ``Text.from_markup``, or another ``markup_line``) is placed as built::

        markup_line("[green]Created:[/green] {} ([dim]{}[/dim])", title, entry_id)
    """
    shaped = Text.from_markup(template.format(*([_HOLE] * len(values))))
    holes = [i for i, ch in enumerate(shaped.plain) if ch == _HOLE]
    if len(holes) != len(values):
        raise ValueError(f"markup_line: {len(holes)} holes for {len(values)} values")
    cuts = sorted({c for i in holes for c in (i, i + 1)})
    line = Text(style=shaped.style, end=shaped.end)
    filled = iter(values)
    for piece in shaped.divide(cuts):
        if piece.plain == _HOLE:
            given = next(filled)
            # A Text is already ours or already literal: kept as built.
            value = given.copy() if isinstance(given, Text) else literal(given)
            # The hole's style is the base; a Text value's own spans stay on top.
            for span in reversed(piece.spans):
                value.stylize_before(span.style)
            if piece.style:
                value.stylize_before(piece.style)
            line.append_text(value)
        else:
            line.append_text(piece)
    return line


def emit(text: str, fmt: str = "text", *, err: bool = False, nl: bool = True) -> None:
    """Print a pre-formatted string: byte for byte for a machine format,
    control characters shown as escapes for anything a person reads."""
    if fmt not in MACHINE_FORMATS:
        text = inert(text)
    typer.echo(text, err=err, nl=nl)


def path_line(
    prefix: str | Text,
    path: object,
    suffix: str | Text = "",
    *,
    style: str = "",
    path_style: str = "",
) -> Text:
    """Style the labels while keeping every path character literal.

    Use this for any path printed next to Rich markup.
    A Text value also preserves trailing backslashes, which markup escaping
    can duplicate or consume when combined with surrounding style tags.
    ``prefix`` and ``suffix`` are our markup; one that carries content is a
    ``markup_line()``, placed as built.
    """

    def label(part: str | Text) -> Text:
        return part if isinstance(part, Text) else Text.from_markup(part)

    return Text.assemble(label(prefix), literal(path, style=path_style), label(suffix), style=style)


def validate_output_format(value: str) -> str:
    """Validate a CLI output format before the command starts.

    ``rich`` is handled by the CLI rather than the format registry; all other
    formats must have a registered serializer. Raising ``BadParameter`` here
    makes an unknown format a usage error (exit 2), instead of allowing a
    late ``ValueError`` from the serializer to escape as a traceback.
    """
    from ..formats import get_format_registry

    registry = get_format_registry()
    if value == "rich" or registry.get(value) is not None:
        return value

    available = ["rich", *registry.available_formats()]
    raise typer.BadParameter(f"unknown format {value!r}; choose one of: {', '.join(available)}")


def output_format_choice(*allowed: str):
    """An option callback for a command that renders only some formats (#547).

    ``validate_output_format`` accepts everything the registry can serialize; a
    command that handles ``json`` and ``rich`` alone (or ``text`` and ``json``)
    must not accept ``yaml`` and quietly print something else. Same refusal, same
    message, same exit 2, before the command body starts.
    """

    def check(value: str) -> str:
        if value in allowed:
            return value
        raise typer.BadParameter(f"unknown format {value!r}; choose one of: {', '.join(allowed)}")

    return check


#: Where the shared option leaves the format for the root group. ``ctx.meta`` is
#: one dict for the whole context chain, so the root reads what the leaf parsed.
FORMAT_META_KEY = "pyrite.output_format"
_LEGACY_META_KEY = "pyrite.output_format.short"
_EXPLICIT_META_KEY = "pyrite.output_format.explicit"

#: Where the root group (``PyriteCLIGroup.invoke``) leaves its guard for the
#: shared option to find. The option tells it which command is about to run.
BODY_GUARD_META_KEY = "pyrite.body_guard"

#: What the shared option accepts: the formats the root can print for any
#: payload. ``markdown`` and ``csv`` are in the format registry for the shapes
#: REST serves (entries, search results); for anything else they print a
#: Python ``repr``, so a command on the contract does not offer them.
SHARED_FORMATS = ("json", "yaml", "rich")


def validate_shared_format(value: str) -> str:
    """The shared option's check: an unknown format is a usage error (exit 2)."""
    if value in SHARED_FORMATS:
        return value
    raise typer.BadParameter(
        f"unknown format {value!r}; choose one of: {', '.join(SHARED_FORMATS)}"
    )


def _given_on_the_command_line(ctx: typer.Context, param: typer.CallbackParam) -> bool:
    source = ctx.get_parameter_source(param.name)
    return getattr(source, "name", None) == "COMMANDLINE"


def _two_answers() -> typer.BadParameter:
    return typer.BadParameter("-f and --format were both given; use --format only.")


#: Set when a command declares ``OUTPUT_FORMAT_UNASKED`` and no format was
#: asked for (no ``--format``, no ``PYRITE_FORMAT``): the root prints the
#: command's answer as it printed before it joined the contract (#1691).
UNASKED_META_KEY = "pyrite.output_format.unasked"

#: The format an outcome is printed in when ``UNASKED_META_KEY`` is set.
UNASKED_OUTCOME_FORMAT = "rich"

#: The format a refusal is printed in when ``UNASKED_META_KEY`` is set: one
#: ``ERROR [CODE]`` line, as the command printed its own refusals. A storage
#: fault, which only the root printed, stays the default (JSON) error shape
#: (``PyriteCLIGroup._refusal_format``).
UNASKED_REFUSAL_FORMAT = "rich"


def _command_path(ctx: typer.Context) -> str:
    """The command's path under the root (``kb commit``), whatever the program name."""
    names = []
    while ctx.parent is not None:
        names.append(ctx.info_name or "")
        ctx = ctx.parent
    return " ".join(reversed(names))


#: ``kb commit`` keeps an old spelling; ``links qualify`` takes the one its
#: siblings ``ids missing`` and ``ids pin`` take.
_TEXT_IS_RICH = ("kb commit", "links qualify")


def _record_format(ctx: typer.Context, param: typer.CallbackParam, value: str | None) -> str | None:
    if value is None:
        # Only OUTPUT_FORMAT_UNASKED has no default, and only when neither
        # --format nor PYRITE_FORMAT gave one (click reads the variable first).
        ctx.meta[UNASKED_META_KEY] = True
    else:
        # `text` for `rich`, on these commands only. Keep validation and
        # rendering shared with all other commands.
        if value == "text" and _command_path(ctx) in _TEXT_IS_RICH:
            value = "rich"
        value = validate_shared_format(value)
        ctx.meta.pop(UNASKED_META_KEY, None)
    if _given_on_the_command_line(ctx, param):
        # Click runs the callbacks of options given on the command line in the
        # order they were given, so whichever of -f and --format comes second
        # sees the other and refuses: two answers are a usage error, not a race.
        if _LEGACY_META_KEY in ctx.meta:
            raise _two_answers()
        ctx.meta[_EXPLICIT_META_KEY] = True
    ctx.meta[FORMAT_META_KEY] = value
    # Click is still parsing here: a later option may yet be a usage error, so
    # this is not the moment the body starts. The root's guard is handed the
    # leaf command (only this callback has it) and wraps its body; the watch
    # starts when click calls that (ADR-0046, decision 7).
    guard = ctx.meta.get(BODY_GUARD_META_KEY)
    if guard is None:
        raise typer.BadParameter(
            "the shared --format option requires a PyriteCLIGroup root; "
            "invoke the main CLI instead of a standalone sub-app"
        )
    guard.watch_body_of(ctx)
    return value


def _record_short_format(ctx: typer.Context, value: str | None) -> str | None:
    if value is None:
        return None
    if ctx.meta.get(_EXPLICIT_META_KEY):
        raise _two_answers()
    value = validate_shared_format(value)
    typer.echo(
        f"Warning: -f is deprecated and will stop meaning --format in 0.28; "
        f"use --format {value} (or set PYRITE_FORMAT).",
        err=True,
    )
    ctx.meta[_LEGACY_META_KEY] = value
    return value


#: The one output option (#303, ADR-0046): JSON unless asked otherwise,
#: ``PYRITE_FORMAT`` sets a person's default, an explicit ``--format`` overrides
#: it, an unknown format is a usage error. Declaring it is what puts a command
#: on the outcome contract: the root group renders the command's Outcome in
#: this format, and from the moment the command's body starts the root is the
#: only way out of it (``PyriteCLIGroup``).
OUTPUT_FORMAT = typer.Option(
    "json",
    "--format",
    envvar="PYRITE_FORMAT",
    callback=_record_format,
    help="Output format: json (default), yaml, or rich for text. PYRITE_FORMAT sets the default.",
)

#: The shared option for a command whose answer, when no format is asked
#: for, keeps the shapes it had before it joined the contract (``index sync``,
#: #1691): its result as text for a person, its refusals as one ``ERROR
#: [CODE]`` line, and a storage fault as the JSON error shape. The same option,
#: check and ``PYRITE_FORMAT``; only the default is unset, and the root resolves
#: it (``UNASKED_META_KEY``). An asked-for format (``--format`` or
#: ``PYRITE_FORMAT``) applies to the whole answer.
OUTPUT_FORMAT_UNASKED = typer.Option(
    None,
    "--format",
    envvar="PYRITE_FORMAT",
    callback=_record_format,
    show_default=False,
    help="Output format: json, yaml or rich. Unset: text, as before (a storage fault as JSON). "
    "PYRITE_FORMAT sets the default.",
)

#: ``-f`` meant ``--format`` on the task commands. #303: it keeps working until
#: 0.28, with a warning on stderr, then goes. Declared beside OUTPUT_FORMAT on
#: a command that had ``-f``; hidden from help.
LEGACY_FORMAT_SHORT = typer.Option(None, "-f", hidden=True, callback=_record_short_format)


def declares_shared_format(command) -> bool:
    """Is this click command on the outcome contract? It is when one of its
    parameters is the shared ``--format`` option (``OUTPUT_FORMAT``).

    The one definition: the root's guard asks it before it watches a body, and
    the registry tests ask it to list the commands on the contract. Typer wraps
    an option's callback, so the original is one ``__wrapped__`` down.
    """
    for param in getattr(command, "params", ()):
        callback = getattr(param, "callback", None)
        if callback is _record_format or getattr(callback, "__wrapped__", None) is _record_format:
            return True
    return False


def requested_format(ctx) -> str | None:
    """The format the leaf command was asked for, or None when it declared no
    shared option (a legacy command, which renders itself)."""
    meta = ctx.meta
    if _LEGACY_META_KEY in meta:
        return meta[_LEGACY_META_KEY]
    return meta.get(FORMAT_META_KEY)


def format_output(data: dict, fmt: str, **kwargs) -> str | None:
    """Format data using the format registry. Returns None for default (rich) output."""
    if fmt == "rich":
        return None
    from ..formats import format_response

    content, _ = format_response(data, fmt, **kwargs)
    if fmt in CSV_FORMATS:
        note_entry_warnings(data)
    return content


def note_entry_warnings(data: Any) -> None:
    """CSV has no place for an entry's warnings: say them on stderr (#1761)."""
    import sys

    from ..services.read_shaping import ENTRY_WARNINGS_KEY

    if not isinstance(data, dict):
        return
    rows = (data.get("results") or data.get("entries")) or [data]
    for row in rows:
        if not isinstance(row, dict):
            continue
        for warning in row.get(ENTRY_WARNINGS_KEY) or ():
            print(inert(f"warning: {row.get('id', '')}: {warning}"), file=sys.stderr)


def print_entry(console: Console, result: dict) -> None:
    """One entry as `get` prints it for a person, shared by `pyrite` and
    `pyrite-read`. Every field is content, printed literally."""
    console.print(Text("\n") + literal(result.get("title", ""), "bold cyan"))
    console.print(
        Text.assemble(
            "KB: ",
            literal(result.get("kb_name", "")),
            " | Type: ",
            literal(result.get("entry_type", "")),
            " | ID: ",
            literal(result.get("id", "")),
            "\n",
            style="dim",
        )
    )

    summary = result.get("summary")
    if summary:
        console.print(literal(summary, "italic") + Text("\n"))

    body = result.get("body", "")
    if body:
        console.print(literal(body))

    sources = result.get("sources", [])
    if sources:
        console.print(markup_line("\n[bold]Sources ({}):[/bold]", len(sources)))
        # A sub-key the KB declares split and nothing records reads as
        # unknown, never as false (ADR-0055 3a.4, #2569).
        unknown = set((result.get("kb_meta") or {}).get("unknown") or ())
        for i, src in enumerate(sources):
            if isinstance(src, dict):
                title, url = src.get("title", ""), src.get("url", "")
            else:
                title, url = src.title, src.url
            note = " (verified: unknown)" if f"sources[{i}].verified" in unknown else ""
            console.print(literal(f"  • {title}: {url}{note}"))


def print_rich_entry_warnings(console: Console, data: Any) -> None:
    """Print entry-level warnings in Rich output, safely escaped (#1805)."""
    from ..services.read_shaping import ENTRY_WARNINGS_KEY

    if not isinstance(data, dict):
        return
    is_list = isinstance(data.get("results"), list) or isinstance(data.get("entries"), list)
    rows = (data.get("results") or data.get("entries")) if is_list else [data]
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        for warning in row.get(ENTRY_WARNINGS_KEY) or ():
            prefix = f"{row['id']}: " if is_list and row.get("id") else ""
            console.print(
                Text.assemble(
                    Text("Warning: ", style="yellow"),
                    literal(f"{prefix}{warning}"),
                )
            )


def backlinks_table(entry_id: str, links: list[dict]):
    """The `backlinks` table, shared by `pyrite` and `pyrite-read` so the two
    cannot drift.

    ``Relation`` is this entry's reading (``related_to`` when the relation has
    no declared inverse); ``Written as`` is what the source's file says, so an
    undeclared relation such as ``informs`` is still visible (#527). An
    edge-derived row has no ``forward_relation`` and leaves the cell empty.

    One table row per source (its KB and id): the index holds one row per
    link the source writes (#1009), so a frontmatter link and a body
    ``[[x]]`` are two rows from one source. Their relations stand one per
    line in the cells, in the order the rows came.
    """
    from rich.table import Table

    table = Table(title=Text.assemble("Backlinks to ", literal(entry_id)))
    table.add_column("ID", style="cyan")
    table.add_column("Title")
    table.add_column("Type", style="dim")
    table.add_column("Relation", style="dim")
    table.add_column("Written as", style="dim")
    sources: dict[tuple[str, str], list[dict]] = {}
    for link in links:
        sources.setdefault((link.get("kb_name", ""), link.get("id", "")), []).append(link)
    for rows in sources.values():
        first = rows[0]
        # Cells are content: a relation is free text and may hold brackets.
        table.add_row(
            literal(first.get("id", "")),
            literal(first.get("title", "")),
            literal(first.get("entry_type", "")),
            literal("\n".join(r.get("relation") or "" for r in rows)),
            literal("\n".join(r.get("forward_relation") or "" for r in rows)),
        )
    return table


def timeline_table(entries: list[dict]):
    """Render dated entries in both CLI variants."""
    from rich.table import Table

    table = Table(title="Timeline Events")
    table.add_column("Date", style="cyan")
    table.add_column("Title")
    table.add_column("Type", style="dim")
    table.add_column("Status")
    table.add_column("Imp", justify="right", style="dim")
    table.add_column("KB", style="dim")

    for entry in entries:
        table.add_row(
            literal(entry.get("date", "")),
            literal(entry.get("title", "")),
            literal(entry["entry_type"]),
            literal(entry["status"] or ""),
            literal(str(entry.get("importance", ""))),
            literal(entry.get("kb_name", "")),
        )
    return table


def print_timeline(console: Console, entries: list[dict]) -> None:
    """The timeline table as `timeline` prints it for a person, shared by
    `pyrite` and `pyrite-read`. Every cell is content, printed literally."""
    console.print(timeline_table(entries))


def _iso_date(value: str | None) -> str | None:
    """Callback for ``--from``/``--to``: a real calendar date as ``YYYY-MM-DD`` (#2019).

    The index compares entry dates as text, so any other string filtered as
    text and answered wrongly with exit 0. Refused here, before the search runs.
    """
    if value is None:
        return None
    message = f"{value!r} is not a calendar date written YYYY-MM-DD"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise typer.BadParameter(message)
    try:
        date.fromisoformat(value)
    except ValueError:
        raise typer.BadParameter(message) from None
    return value
