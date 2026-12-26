"""
pyrite-read: Read-only CLI for pyrite

Safe for AI agents and automated workflows. Exposes only read operations:
get, list, search, tags, backlinks, timeline, config.

For write operations: pyrite
For admin operations: pyrite-admin
"""

import typer
from rich.table import Table

from .cli.context import ROW_COUNT_MAX, open_index_db, require_kb
from .cli.output import (
    _iso_date,
    cli_console,
    literal,
    markup_line,
    path_line,
    print_rich_entry_warnings,
    print_timeline,
    validate_output_format,
)
from .cli.output import (
    format_output as _shared_format_output,
)
from .cli.search_commands import register_search_command
from .config import current_config_file, load_config
from .exceptions import PyriteError, refusal_fields
from .logging import configure_entry_point_logging, logging_epilog
from .utils.errors import PyriteCLIGroup, build_error

# The same root as `pyrite` and `pyrite-admin`: the one point a command's
# Outcome is rendered and its exit code set (ADR-0046).
app = typer.Typer(
    cls=PyriteCLIGroup,
    name="pyrite-read",
    help="Pyrite read-only CLI — search, browse, retrieve (safe for AI agents)",
    no_args_is_help=True,
    epilog=logging_epilog("pyrite-read"),
)
console = cli_console()
# Errors/status print here so machine formats keep stdout clean and parseable.
err_console = cli_console(stderr=True)


@app.callback()
def _root(ctx: typer.Context) -> None:
    """Every pyrite-read command is the operator's own process
    (``services.acting``) and the local process
    (``services.acting.is_local_process``), as ``pyrite``'s and
    ``pyrite-admin``'s roots bind them: it sees the server's own paths (an
    entry's absolute file path, a KB's path). Bound here so an in-process
    invocation is the operator and the local process too, not only one that
    went through ``main``. Unbound, a caller is treated as a network caller."""
    from .services.acting import OPERATOR, acting_as, local_process

    ctx.with_resource(acting_as(OPERATOR))
    ctx.with_resource(local_process(True))


def _emit_error(
    message: str,
    output_format: str,
    *,
    error_code: str = "ERROR",
    suggestion: str | None = None,
    retryable: bool = False,
    extra: dict | None = None,
) -> None:
    """Report a CLI error without polluting stdout in machine formats.

    In a non-rich format, write a valid JSON error object to stdout so a
    programmatic caller's ``json.load()`` still parses; otherwise print a
    human-readable error to stderr. Either way stdout stays parseable.
    ``extra`` carries a refusal's public fields (``refusal_fields``: the
    candidate KBs of an ``AMBIGUOUS`` id, #528).
    """
    if output_format and output_format != "rich":
        import json

        payload = {
            **(extra or {}),
            **build_error(message, error_code, suggestion=suggestion, retryable=retryable),
        }
        typer.echo(json.dumps(payload))
    else:
        err_console.print("[red]Error:[/red]", literal(message))
        if suggestion:
            err_console.print("    [dim]hint:[/dim]", literal(suggestion))


def _get_svc(*kbs: object, output_format: str = "rich"):
    """Create a KBService instance for CLI commands.

    Every KB the command named (``kbs``) is resolved first, through the
    one resolver (#952, #924): an unknown name or a shortname is refused
    before anything is read, rendered in ``output_format``; None names no KB.
    """
    from .services.kb_service import KBService

    config = load_config()
    db = open_index_db(config)
    try:
        for kb in kbs:
            require_kb(config, kb, db=db, output_format=output_format)
    except BaseException:
        db.close()
        raise
    return KBService(config, db), db


def _format_output(data: dict, fmt: str, **kwargs) -> str | None:
    """Format data using the format registry. Returns None for default (rich) output."""
    return _shared_format_output(data, fmt, **kwargs)


def _emit(text: str, fmt: str, *, nl: bool = True) -> None:
    """Print a formatted result through the CLI's one way out (``emit``)."""
    from .cli.output import emit

    emit(text, fmt, nl=nl)


# =============================================================================
# Get command
# =============================================================================


@app.command("get")
def get_entry(
    entry_id: str = typer.Argument(..., help="Entry ID"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB to search in"),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=validate_output_format,
        help="Output format: rich, json, markdown, csv, csv-safe, yaml",
    ),
):
    """Get a specific entry by ID."""
    from .services.access_policy import UNSCOPED

    svc, db = _get_svc(kb_name, output_format=output_format)
    try:
        result = svc.get_entry(entry_id, kb_name=kb_name, readable_kbs=UNSCOPED)

        if not result:
            _emit_error(f"Entry '{entry_id}' not found", output_format, error_code="NOT_FOUND")
            raise typer.Exit(1)

        formatted = _format_output(result, output_format, single_entry=True)
        if formatted is not None:
            _emit(formatted, output_format, nl=not formatted.endswith("\n"))
            return

        from .cli.output import print_entry

        print_entry(console, result)

        print_rich_entry_warnings(console, result)
    except (PyriteError, ValueError) as e:
        _emit_error(
            str(e),
            output_format,
            error_code=getattr(e, "error_code", "ERROR"),
            suggestion=getattr(e, "suggestion", None),
            retryable=bool(getattr(e, "retryable", False)),
            extra=refusal_fields(e),
        )
        raise typer.Exit(1) from None
    finally:
        db.close()


# =============================================================================
# List command
# =============================================================================


@app.command("list")
def list_kbs(
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=validate_output_format,
        help="Output format: rich, json, markdown, csv, csv-safe, yaml",
    ),
):
    """List all knowledge bases."""
    svc, db = _get_svc()
    try:
        kbs = svc.list_kbs()

        formatted = _format_output({"kbs": kbs, "total": len(kbs)}, output_format)
        if formatted is not None:
            _emit(formatted, output_format)
            return

        if not kbs:
            console.print("[yellow]No knowledge bases configured.[/yellow]")
            return

        table = Table(title="Knowledge Bases")
        table.add_column("Name", style="cyan")
        table.add_column("Type", style="dim")
        table.add_column("Entries", justify="right")
        table.add_column("Path", style="dim")

        for kb in kbs:
            table.add_row(
                literal(kb["name"]),
                literal(kb.get("type", "")),
                literal(str(kb.get("entries", 0))),
                literal(kb.get("path", "")),
            )

        console.print(table)
    except (PyriteError, ValueError) as e:
        _emit_error(str(e), output_format, retryable=bool(getattr(e, "retryable", False)))
        raise typer.Exit(1) from None
    finally:
        db.close()


# =============================================================================
# Search command
# =============================================================================

register_search_command(app)


# =============================================================================
# Timeline command
# =============================================================================


@app.command("timeline")
def timeline(
    date_from: str = typer.Option(
        None, "--from", callback=_iso_date, help="Start date (YYYY-MM-DD)"
    ),
    date_to: str = typer.Option(None, "--to", callback=_iso_date, help="End date (YYYY-MM-DD)"),
    min_importance: int = typer.Option(
        1, "--min-importance", min=1, max=10, help="Minimum importance (1-10)"
    ),
    limit: int = typer.Option(50, "--limit", "-n", min=1, max=500, help="Max results (1-500)"),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=validate_output_format,
        help="Output format: rich, json, markdown, csv, csv-safe, yaml",
    ),
):
    """Query dated timeline entries with their types and statuses."""
    svc, db = _get_svc()
    try:
        results = svc.get_timeline(
            date_from=date_from,
            date_to=date_to,
            min_importance=min_importance,
        )
        results = results[:limit]

        formatted = _format_output({"count": len(results), "events": results}, output_format)
        if formatted is not None:
            _emit(formatted, output_format)
            return

        if not results:
            console.print("[yellow]No timeline events found.[/yellow]")
            return

        print_timeline(console, results)
    except (PyriteError, ValueError) as e:
        _emit_error(str(e), output_format, retryable=bool(getattr(e, "retryable", False)))
        raise typer.Exit(1) from None
    finally:
        db.close()


# =============================================================================
# Tags command
# =============================================================================


@app.command("tags")
def tags_cmd(
    kb_name: str = typer.Option(None, "--kb", "-k", help="Filter by KB"),
    prefix: str = typer.Option(None, "--prefix", "-p", help="Filter tags by prefix"),
    limit: int = typer.Option(
        100, "--limit", "-n", min=1, max=ROW_COUNT_MAX, help="Max tags to show"
    ),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=validate_output_format,
        help="Output format: rich, json, markdown, csv, csv-safe, yaml",
    ),
):
    """List tags with counts."""
    svc, db = _get_svc(kb_name, output_format=output_format)
    try:
        tag_list = svc.get_tags(kb_name=kb_name, limit=limit, prefix=prefix)

        formatted = _format_output({"tags": tag_list, "count": len(tag_list)}, output_format)
        if formatted is not None:
            _emit(formatted, output_format, nl=bool(formatted))
            return

        if not tag_list:
            console.print("[yellow]No tags found.[/yellow]")
            return

        title = f"Tags (prefix: {prefix})" if prefix else "Tags"
        table = Table(title=title)
        table.add_column("Tag", style="cyan")
        table.add_column("Count", justify="right")

        for tag in tag_list:
            table.add_row(literal(tag.get("name", "")), literal(str(tag.get("count", 0))))

        console.print(table)
    except (PyriteError, ValueError) as e:
        _emit_error(str(e), output_format, retryable=bool(getattr(e, "retryable", False)))
        raise typer.Exit(1) from None
    finally:
        db.close()


# =============================================================================
# Backlinks command
# =============================================================================


@app.command("backlinks")
def backlinks_cmd(
    entry_id: str = typer.Argument(..., help="Entry ID to find backlinks for"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=validate_output_format,
        help="Output format: rich, json, markdown, csv, csv-safe, yaml",
    ),
):
    """Find entries that link to a given entry.

    Backlinks follow links only, including frontmatter `links:`,
    `[\\[wikilinks]]` and Markdown links to entry files.
    IDs in fields such as `actors` or `dependencies` are not links.
    Add a link with `pyrite link` or `pyrite create --link`.
    """
    from .services.access_policy import UNSCOPED

    svc, db = _get_svc(kb_name, output_format=output_format)
    try:
        from .services.graph_service import GraphService

        # A subject that is not there is NOT_FOUND, not an empty list (#526).
        svc.require_entry(entry_id, kb_name)

        graph_svc = GraphService(db)
        links = graph_svc.get_backlinks(entry_id, kb_name, readable_kbs=UNSCOPED)

        if not links and output_format == "rich":
            console.print(markup_line("[yellow]No backlinks found for '{}'.[/yellow]", entry_id))
            return

        formatted = _format_output(
            {"entry_id": entry_id, "entries": links, "total": len(links)}, output_format
        )
        if formatted is not None:
            _emit(formatted, output_format)
            return

        from .cli.output import backlinks_table

        console.print(backlinks_table(entry_id, links))
    except (PyriteError, ValueError) as e:
        _emit_error(
            str(e),
            output_format,
            error_code=getattr(e, "error_code", "ERROR"),
            suggestion=getattr(e, "suggestion", None),
            retryable=bool(getattr(e, "retryable", False)),
            extra=refusal_fields(e),
        )
        raise typer.Exit(1) from None
    finally:
        db.close()


# =============================================================================
# Config command (read-only view)
# =============================================================================


@app.command("config")
def show_config():
    """Show current configuration (read-only)."""
    config_file = current_config_file()
    console.print(path_line("[bold]Config file:[/bold] ", config_file))
    console.print(markup_line("[bold]Exists:[/bold] {}", config_file.exists()))

    if config_file.exists():
        config = load_config()
        console.print(
            markup_line("\n[bold]Knowledge Bases:[/bold] {}", len(config.knowledge_bases))
        )
        console.print(markup_line("[bold]Subscriptions:[/bold] {}", len(config.subscriptions)))
        console.print(markup_line("[bold]AI Provider:[/bold] {}", config.settings.ai_provider))


def main():
    configure_entry_point_logging(app=app)
    app()


if __name__ == "__main__":
    main()
