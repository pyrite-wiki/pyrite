"""CLI commands for collections — list and query."""

import typer
from rich.table import Table

from ..arguments import SEARCH_LIMIT, SEARCH_OFFSET
from ..services.access_policy import UNSCOPED
from .arguments import typer_bounds
from .context import cli_context
from .outcome import Outcome
from .output import OUTPUT_FORMAT, cli_console, emit, literal, markup_line, validate_output_format

collections_app = typer.Typer(help="Collection management")
console = cli_console()


@collections_app.command("list")
def list_collections(
    kb: str | None = typer.Option(None, "--kb", "-k", help="Filter by KB name"),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """List all collections with entry counts."""
    import json as json_mod

    with cli_context(kbs=(kb,), output_format=output_format) as (config, db, svc):
        results = svc.list_collections(kb_name=kb)

        if output_format != "rich":
            from ..formats import format_response

            content, _ = format_response(
                {"collections": results, "total": len(results)}, output_format
            )
            emit(content, output_format)
            return

        if not results:
            console.print("[yellow]No collections found.[/yellow]")
            return

        table = Table(title="Collections")
        table.add_column("ID", style="cyan")
        table.add_column("Title")
        table.add_column("Type", style="dim")
        table.add_column("KB", style="dim")

        for r in results:
            meta = r.get("metadata", {})
            if isinstance(meta, str):
                try:
                    meta = json_mod.loads(meta)
                except (json_mod.JSONDecodeError, TypeError):
                    meta = {}
            source_type = meta.get("source_type", "folder") if isinstance(meta, dict) else "folder"
            table.add_row(
                literal(r.get("id", "")),
                literal(r.get("title", "")),
                literal(source_type),
                literal(r.get("kb_name", "")),
            )

        console.print(table)


@collections_app.command("entries")
def collection_entries(
    collection_id: str = typer.Argument(..., help="The collection's id"),
    kb: str = typer.Option(..., "--kb", "-k", help="The KB it is in"),
    limit: int = typer.Option(
        50, "--limit", "-n", **typer_bounds(SEARCH_LIMIT), help="Max results"
    ),
    offset: int = typer.Option(0, "--offset", **typer_bounds(SEARCH_OFFSET), help="Skip this many"),
    output_format: str = OUTPUT_FORMAT,
) -> Outcome:
    """List what a collection holds: a folder's entries, or a saved view's answer."""
    with cli_context(kbs=(kb,)) as (config, db, svc):
        rows, total = svc.get_collection_entries(
            collection_id, kb, limit=limit, offset=offset, readable_kbs=UNSCOPED
        )

    def rich(out, _data) -> None:
        table = Table(title=markup_line("{} in {}", total, collection_id))
        for name in ("ID", "Title", "Type"):
            table.add_column(name)
        for row in rows:
            table.add_row(
                literal(row["id"]), literal(row.get("title") or ""), literal(row["entry_type"])
            )
        out.print(table)

    return Outcome.done({"collection": collection_id, "entries": rows, "total": total}, rich)


@collections_app.command("query")
def query_entries(
    query_str: str = typer.Argument(
        ..., help="Query string, e.g. 'type:backlog_item status:proposed'"
    ),
    kb: str | None = typer.Option(None, "--kb", "-k", help="Filter by KB name"),
    limit: int = typer.Option(50, "--limit", "-n", min=1, max=1000, help="Max results"),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Run an ad-hoc collection query."""
    from ..services.collection_query import (
        evaluate_query,
        parse_query,
        validate_query,
    )

    with cli_context(kbs=(kb,), output_format=output_format) as (config, db, svc):
        query = parse_query(query_str)

        # Override kb and limit from CLI flags
        if kb:
            query.kb_name = kb
        if limit:
            query.limit = limit

        errors = validate_query(query)
        if errors:
            from ..utils.errors import cli_error

            cli_error(
                "; ".join(str(e) for e in errors),
                output_format,
                error_code="VALIDATION_FAILED",
            )

        entries, total = evaluate_query(query, db, readable_kbs=UNSCOPED)

        if output_format != "rich":
            from ..formats import format_response

            content, _ = format_response(
                {"entries": entries, "total": total, "query": query_str}, output_format
            )
            emit(content, output_format)
            return

        if not entries:
            console.print("[yellow]No entries matched the query.[/yellow]")
            return

        table = Table(title=f"Query Results ({total} total)")
        table.add_column("ID", style="cyan")
        table.add_column("Title")
        table.add_column("Type", style="dim")
        table.add_column("KB", style="dim")
        table.add_column("Tags", style="dim")

        for entry in entries:
            tags = entry.get("tags", [])
            tag_str = ", ".join(tags) if isinstance(tags, list) else str(tags)
            table.add_row(
                literal(entry.get("id", "")),
                literal(entry.get("title", "")),
                literal(entry.get("entry_type", "")),
                literal(entry.get("kb_name", "")),
                literal(tag_str),
            )

        console.print(table)
