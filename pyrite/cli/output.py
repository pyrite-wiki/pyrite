"""CLI output formatting utilities."""

import os
import re
import sys
from datetime import date
from typing import Any

import typer
from rich.console import Console
from rich.text import Text

#: Rich's own fallback when it cannot size a renderable from a terminal or
#: from ``COLUMNS``: comfortably wider than any real table, so that fallback
#: sizes to a table's content instead of squeezing columns blank behind a
#: long id (#1866). Still finite: a table whose combined natural width
#: exceeds this can still be squeezed; that is Rich's ordinary behaviour at
#: any width.
_UNBOUNDED_WIDTH = 10_000


def _no_terminal_reachable() -> bool:
    """Would Rich itself fall back to a hardcoded size (docs/json-contracts.md)?

    Rich takes the console's width from whichever of stdin, stdout or stderr
    is a terminal, lets ``COLUMNS`` override that, and only then falls back to
    a fixed default. True exactly when none of the three is a terminal and
    ``COLUMNS`` is unset, so a real terminal -- even one reached through stdin
    or stderr while stdout is piped, as in a command piped to ``less`` from an
    interactive shell -- and an explicit ``COLUMNS`` both still take priority
    over our override below.
    """
    if "COLUMNS" in os.environ:
        return False
    streams = (sys.stdin, sys.stdout, sys.stderr)
    return not any(hasattr(stream, "isatty") and stream.isatty() for stream in streams)


def cli_console(*, stderr: bool = False, highlight: bool = True) -> Console:
    """Keep CLI text, including paths, whole when output is captured or copied.

    A Rich renderable (a table, a panel) still sizes from a real terminal or
    from ``COLUMNS`` exactly as before. Only when neither is available --
    nothing is a terminal and ``COLUMNS`` is unset -- is it drawn far wider
    than Rich's own 80-column fallback, which otherwise drops columns to
    blank cells behind a long id (#1866). Strings retain their literal line
    breaks instead of being folded or cropped.
    """
    width = _UNBOUNDED_WIDTH if _no_terminal_reachable() else None
    return Console(soft_wrap=True, stderr=stderr, highlight=highlight, width=width)


def path_line(
    prefix: str,
    path: object,
    suffix: str = "",
    *,
    style: str = "",
    path_style: str = "",
) -> Text:
    """Style the labels while keeping every path character literal.

    Use this for any path printed next to Rich markup.
    A Text value also preserves trailing backslashes, which markup escaping
    can duplicate or consume when combined with surrounding style tags.
    """
    return Text.assemble(
        Text.from_markup(prefix),
        Text(str(path), style=path_style),
        Text.from_markup(suffix),
        style=style,
    )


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


def _record_format(ctx: typer.Context, param: typer.CallbackParam, value: str | None) -> str | None:
    if value is None:
        # Only OUTPUT_FORMAT_UNASKED has no default, and only when neither
        # --format nor PYRITE_FORMAT gave one (click reads the variable first).
        ctx.meta[UNASKED_META_KEY] = True
    else:
        # The old human-readable spelling remains available for this command
        # only. Keep validation and rendering shared with all other commands.
        if value == "text" and _command_path(ctx) == "kb commit":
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
        f"Warning: -f is deprecated and will stop meaning --format in 0.27; "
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
#: 0.27, with a warning on stderr, then goes. Declared beside OUTPUT_FORMAT on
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
    if fmt == "csv":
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
            print(f"warning: {row.get('id', '')}: {warning}", file=sys.stderr)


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
                    Text(f"{prefix}{warning}"),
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
    from rich.markup import escape
    from rich.table import Table

    table = Table(title=f"Backlinks to {escape(entry_id)}")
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
        # Cells are Rich markup: a relation is free text and may hold brackets.
        table.add_row(
            first.get("id", ""),
            first.get("title", ""),
            first.get("entry_type", ""),
            "\n".join(escape(r.get("relation") or "") for r in rows),
            "\n".join(escape(r.get("forward_relation") or "") for r in rows),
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
            entry.get("date", ""),
            entry.get("title", ""),
            Text(entry["entry_type"]),
            Text(entry["status"] or ""),
            str(entry.get("importance", "")),
            entry.get("kb_name", ""),
        )
    return table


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
