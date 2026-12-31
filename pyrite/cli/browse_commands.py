"""
Read-only browsing and discovery commands for pyrite CLI.

Commands: list-entries, batch-read, orient, recent, timeline, tags, backlinks
"""

from __future__ import annotations

from typing import Any

import typer
from rich.table import Table
from rich.text import Text

from ..arguments import LINK_ORIGIN
from ..exceptions import PyriteError, ValidationError
from ..schema import parse_since
from ..services.access_policy import UNSCOPED
from ..services.read_shaping import (
    missing_fields_warning,
    parse_cli_fields,
    project_fields,
    unmatched_fields,
)
from .arguments import typer_bounds
from .clauses import (
    AGG_OPTION,
    WHERE_OPTION,
    note_warnings,
    print_aggregate,
    refuses_bad_clause,
)
from .context import ROW_COUNT_MAX, cli_context, on_engine, require_kb
from .output import (
    _iso_date,
    cli_console,
    emit,
    literal,
    markup_line,
    output_format_choice,
    print_rich_entry_warnings,
    print_timeline,
    validate_output_format,
)

console = cli_console()


def _format_output(data: dict, fmt: str, **kwargs) -> str | None:
    from .output import format_output

    return format_output(data, fmt, **kwargs)


def _cli_error(message: str, output_format: str = "rich", error_code: str | None = None) -> None:
    """Print an error and exit. Thin wrapper over the shared cli_error helper
    (kept for the existing call sites' 3-arg signature)."""
    from ..utils.errors import cli_error

    cli_error(message, output_format, error_code=error_code or "ERROR")


# Allowed sort columns for list-entries (#1387). Kept in sync with
# storage SQLiteBackend._SORT_COLUMNS via tests/test_cli_sort_values.py.
SORT_COLUMNS = ("created_at", "entry_type", "title", "updated_at")


def validate_sort_by(value: str) -> str:
    """Validate list-entries --sort-by column (#1387)."""
    val = value.lower() if value else ""
    if val in SORT_COLUMNS:
        return val
    raise typer.BadParameter(
        f"unknown sort column '{value}'; choose one of: {', '.join(SORT_COLUMNS)}"
    )


def validate_sort_order(value: str) -> str:
    """Validate sort order direction for list-entries and timeline (#1387)."""
    allowed = ("asc", "desc")
    val = value.lower() if value else ""
    if val in allowed:
        return val
    raise typer.BadParameter(f"unknown sort order '{value}'; choose one of: {', '.join(allowed)}")


def register_browse_commands(app: typer.Typer) -> None:
    """Register read-only browsing/discovery commands on the main app."""

    @app.command("list-entries")
    def list_entries_cmd(
        kb_name: str | None = typer.Option(None, "--kb", "-k", help="Filter by KB"),
        entry_type: str | None = typer.Option(None, "--type", "-t", help="Filter by entry type"),
        tag: str | None = typer.Option(None, "--tag", help="Filter by tag"),
        sort_by: str = typer.Option(
            "updated_at",
            "--sort-by",
            callback=validate_sort_by,
            help="Sort column: title, updated_at, created_at, entry_type",
        ),
        sort_order: str = typer.Option(
            "desc",
            "--sort-order",
            callback=validate_sort_order,
            help="Sort direction: asc, desc",
        ),
        limit: int = typer.Option(50, "--limit", "-n", min=0, help="Max entries (max 200)"),
        offset: int = typer.Option(
            0, "--offset", min=0, max=ROW_COUNT_MAX, help="Pagination offset"
        ),
        where: list[str] | None = WHERE_OPTION,
        agg: str | None = AGG_OPTION,
        fields: str = typer.Option(None, "--fields", help="Comma-separated fields to return"),
        output_format: str = typer.Option(
            "json",
            "--format",
            callback=validate_output_format,
            help="Output format: json, rich, markdown, csv, csv-safe, yaml",
        ),
    ):
        """Browse entries with filters and pagination."""
        limit = min(limit, 200)
        with (
            refuses_bad_clause(output_format),
            cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc),
        ):
            query = svc.protocol_query(where, agg, kb_name=kb_name)
            if query is not None and query.agg:
                answer = svc.aggregate(query, kb_name=kb_name, entry_type=entry_type, tag=tag)
                notes = svc.protocol_notices(query, kb_name=kb_name)
                print_aggregate(answer, notes, output_format)
                return
            entries = svc.list_entries(
                kb_name=kb_name,
                entry_type=entry_type,
                tag=tag,
                sort_by=sort_by,
                sort_order=sort_order,
                limit=limit,
                offset=offset,
                include_warnings=True,
                where=query,
            )
            total = svc.count_entries(kb_name=kb_name, entry_type=entry_type, tag=tag, where=query)
            notes = svc.protocol_notices(query, kb_name=kb_name) if query else []

            # Apply field projection. One rule for every read surface (#193).
            fields_list = parse_cli_fields(fields)
            if fields_list:
                missing = unmatched_fields(entries, fields_list) if entries else []
                if missing:
                    typer.echo(missing_fields_warning(missing, "entry"), err=True)
                entries = [project_fields(record, fields_list) for record in entries]

            resp_data = {
                "entries": entries,
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": offset + limit < total,
            }
            if notes:
                resp_data["warnings"] = notes
                note_warnings(notes)

            formatted = _format_output(resp_data, output_format, fields=fields_list)
            if formatted is not None:
                emit(formatted, output_format)
                return

            if not entries:
                console.print("[yellow]No entries found.[/yellow]")
                return

            if fields_list:
                from ..formats.tabular import projected_rich_table

                console.print(projected_rich_table(entries, fields_list, "Entries"))
                print_rich_entry_warnings(console, resp_data)
                return

            table = Table(title=f"Entries ({total} total)")
            table.add_column("KB", style="cyan", width=12)
            table.add_column("Type", style="green", width=12)
            table.add_column("Title", width=40, overflow="fold")
            table.add_column("Updated", width=20, style="dim")

            for e in entries:
                table.add_row(
                    literal(e.get("kb_name", "")),
                    literal(e.get("entry_type", "")),
                    literal((e.get("title", "") or "")[:40]),
                    literal((e.get("updated_at", "") or "")[:19]),
                )

            console.print(table)
            print_rich_entry_warnings(console, resp_data)

    @app.command("batch-read")
    def batch_read(
        ids: list[str] = typer.Argument(
            ..., help="Entry IDs as kb_name:entry_id (e.g. mydb:alice-smith)"
        ),
        fields: str = typer.Option(None, "--fields", help="Comma-separated fields to return"),
        output_format: str = typer.Option(
            "json",
            "--format",
            callback=validate_output_format,
            help="Output format: json, rich, markdown, csv, csv-safe, yaml",
        ),
    ):
        """Fetch multiple entries in one call."""
        parsed_ids: list[tuple[str, str]] = []
        for spec in ids:
            if ":" not in spec:
                _cli_error(
                    f"Invalid format '{spec}' — use kb_name:entry_id",
                    output_format,
                    "VALIDATION_FAILED",
                )
            kb, eid = spec.split(":", 1)
            parsed_ids.append((eid.strip(), kb.strip()))

        with cli_context() as (config, db, svc):
            # Each spec's KB is resolved before anything is read (#952): an
            # unknown KB or a shortname is refused, never reported as
            # `not_found`. A spec with no KB (":id") is left to the read.
            # An unknown KB still refuses the whole call. A KB whose folder is
            # gone does not (#2403, maintainer decision of 2026-12-18): its
            # pairs are answered under `unreadable` with KB_UNREADABLE and the
            # other pairs are read, as MCP `kb_batch_read` and REST do.
            for _eid, kb in parsed_ids:
                require_kb(config, kb, db=db, output_format=output_format, require_folder=False)
            from ..services.access_policy import UNSCOPED

            readable_pairs, unreadable = svc.split_gone_kb_pairs(parsed_ids, readable_kbs=UNSCOPED)
            results = svc.get_entries(readable_pairs, include_warnings=True, unreadable=unreadable)

            # Apply field projection. One rule for every read surface (#193).
            fields_list = parse_cli_fields(fields)
            if fields_list:
                missing = unmatched_fields(results, fields_list) if results else []
                if missing:
                    typer.echo(missing_fields_warning(missing, "entry"), err=True)
                results = [project_fields(record, fields_list) for record in results]

            found_ids = {(r.get("id"), r.get("kb_name")) for r in results}
            unreadable_ids = {(u["entry_id"], u["kb_name"]) for u in unreadable}
            not_found = [
                {"entry_id": eid, "kb_name": kb}
                for eid, kb in parsed_ids
                if (eid, kb) not in found_ids and (eid, kb) not in unreadable_ids
            ]

            resp_data: dict = {
                "entries": results,
                "found": len(results),
                "not_found": not_found,
            }
            if unreadable:
                resp_data["unreadable"] = unreadable

            from ..utils.errors import exit_unless_whole

            failed = len(not_found) + len(unreadable)
            formatted = _format_output(resp_data, output_format, fields=fields_list)
            if formatted is not None:
                emit(formatted, output_format)
                # An id that was asked for and could not be read: some read, some not (#526, #1854).
                exit_unless_whole(failed, len(results))
                return

            if not results:
                console.print("[yellow]No entries found.[/yellow]")
                if unreadable:
                    console.print(
                        markup_line("\n[yellow]Unreadable: {} entries[/yellow]", len(unreadable))
                    )
                    for item in unreadable:
                        console.print(
                            "  ",
                            literal(
                                f"{item['kb_name']}:{item['entry_id']} — {item['message']}",
                                "dim",
                            ),
                            sep="",
                        )
                exit_unless_whole(failed, 0)
                return

            if fields_list:
                from ..formats.tabular import projected_rich_table

                console.print(projected_rich_table(results, fields_list, "Entries"))
            else:
                for r in results:
                    console.print(Text("\n") + literal(r.get("title", ""), "bold cyan"))
                    console.print(
                        Text.assemble(
                            "KB: ",
                            literal(r.get("kb_name", "")),
                            " | ID: ",
                            literal(r.get("id", "")),
                            style="dim",
                        )
                    )
            print_rich_entry_warnings(console, resp_data)

            if not_found:
                console.print(
                    markup_line("\n[yellow]Not found: {} entries[/yellow]", len(not_found))
                )
                for nf in not_found:
                    console.print("  ", literal(f"{nf['kb_name']}:{nf['entry_id']}", "dim"), sep="")
            if unreadable:
                console.print(
                    markup_line("\n[yellow]Unreadable: {} entries[/yellow]", len(unreadable))
                )
                for item in unreadable:
                    console.print(
                        "  ",
                        literal(
                            f"{item['kb_name']}:{item['entry_id']} — {item['message']}",
                            "dim",
                        ),
                        sep="",
                    )
            exit_unless_whole(failed, len(results))

    @app.command("orient")
    def orient_kb(
        kb_name: str | None = typer.Option(
            None, "--kb", "-k", help="Knowledge base to orient in. Omit to list the KBs."
        ),
        recent: int = typer.Option(
            5, "--recent", "-r", min=0, help="Number of recent entries to include"
        ),
        detail: str | None = typer.Option(
            None,
            "--detail",
            help="full (default) or brief. brief omits the write-side schema blocks.",
        ),
        overview_limit: int = typer.Option(
            50,
            "--limit",
            min=1,
            max=100,
            help="KBs per no-name overview page (maximum 100).",
        ),
        overview_offset: int = typer.Option(
            0, "--offset", min=0, help="KB offset for a no-name overview page."
        ),
        output_format: str = typer.Option(
            "json",
            "--format",
            callback=output_format_choice("json", "yaml", "rich"),
            help="Output format: json, yaml, rich",
        ),
    ):
        """One-shot KB orientation summary — types, tags, recent changes, and schema.

        With no --kb, lists the knowledge bases: the first call of a session.
        """
        from ..exceptions import KBNotFoundError
        from ..services.access_policy import named_kb
        from ..utils.errors import cli_error, cli_error_from

        with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
            try:
                if not named_kb(kb_name):
                    result = svc.orient_overview(
                        readable_kbs=UNSCOPED,
                        detail=detail,
                        limit=overview_limit,
                        offset=overview_offset,
                    )
                else:
                    result = svc.orient(kb_name, recent_limit=recent, detail=detail)
            except KBNotFoundError as e:
                # The CLI is the local, unscoped caller: every KB is readable.
                names, hint = svc.kb_name_suggestions(kb_name, readable_kbs=UNSCOPED)
                cli_error(
                    str(e),
                    output_format,
                    error_code=e.error_code,
                    suggestion=hint,
                    extra={"did_you_mean": names},
                )
            except PyriteError as e:
                cli_error_from(e, output_format)

            formatted = _format_output(result, output_format)
            if formatted is not None:
                emit(formatted, output_format)
                return

            if "knowledge_bases" in result:
                kb_table = Table(title="Knowledge Bases")
                kb_table.add_column("Name", style="cyan")
                kb_table.add_column("Type")
                kb_table.add_column("Entries", justify="right")
                kb_table.add_column("Description")
                for kb in result["knowledge_bases"]:
                    kb_table.add_row(
                        literal(kb["name"]),
                        literal(kb["type"]),
                        literal(str(kb["entry_count"])),
                        literal(kb["description"]),
                    )
                console.print(kb_table)
                console.print(markup_line("\n{}", result["next"]))
                return

            console.print(
                Text("\n")
                + literal(result["kb"], "bold cyan")
                + Text("  ")
                + literal(result.get("description", ""), "dim")
            )
            console.print(
                literal(
                    f"Type: {result.get('kb_type', 'default')}  |  Entries: {result['total_entries']}  |  Read-only: {result.get('read_only', False)}\n"
                )
            )

            # Types table
            types = result.get("types", [])
            if types:
                type_table = Table(title="Entry Types")
                type_table.add_column("Type", style="green")
                type_table.add_column("Count", justify="right")
                for t in types:
                    type_table.add_row(literal(t["type"]), literal(str(t["count"])))
                console.print(type_table)

            # Top tags
            top_tags = result.get("top_tags", [])
            if top_tags:
                tag_strs = [f"{t.get('name', '')} ({t.get('count', 0)})" for t in top_tags[:10]]
                console.print(Text("\nTop Tags:", "bold"), literal(", ".join(tag_strs)))

            # Recent
            recent_entries = result.get("recent", [])
            if recent_entries:
                console.print("\n[bold]Recent Changes:[/bold]")
                for e in recent_entries:
                    console.print(
                        literal(
                            f"  {e.get('updated_at', '')[:19]}  [{e.get('entry_type', '')}]  {e.get('title', '')}"
                        )
                    )

            # Software KB supplement
            sw = result.get("software")
            if sw:
                # Board summary line
                board_parts = []
                for lane in sw.get("board_summary", []):
                    part = literal(f"{lane['count']} {lane['name']}")
                    wip = lane.get("wip_limit")
                    if wip is not None:
                        part.append(f" (limit {wip})")
                        if lane.get("over_limit"):
                            part.stylize("red")
                    board_parts.append(part)
                if board_parts:
                    console.print(
                        markup_line("\n[bold]Board:[/bold] {}", Text(" | ").join(board_parts))
                    )
                if sw.get("board_error"):
                    # A plugin's board that could not be loaded: its refusal text,
                    # in place of the lanes and the recommendation (#1538).
                    console.print(
                        markup_line("\n[bold]Board:[/bold] [red]{}[/red]", sw["board_error"])
                    )

                # In-progress table
                ip_items = sw.get("in_progress", [])
                if ip_items:
                    ip_table = Table(title="In Progress")
                    ip_table.add_column("ID", style="cyan", width=30)
                    ip_table.add_column("Title", width=40, overflow="fold")
                    ip_table.add_column("Priority", width=10)
                    for item in ip_items:
                        ip_table.add_row(
                            literal(item["id"]),
                            literal(item["title"]),
                            literal(item.get("priority", "")),
                        )
                    console.print(ip_table)

                # Review queue table
                rv_items = sw.get("review_queue", [])
                if rv_items:
                    rv_table = Table(title="Review Queue")
                    rv_table.add_column("ID", style="cyan", width=30)
                    rv_table.add_column("Title", width=40, overflow="fold")
                    rv_table.add_column("Priority", width=10)
                    for item in rv_items:
                        rv_table.add_row(
                            literal(item["id"]),
                            literal(item["title"]),
                            literal(item.get("priority", "")),
                        )
                    console.print(rv_table)

                # Recent ADRs
                adrs = sw.get("recent_adrs", [])
                if adrs:
                    adr_table = Table(title="Recent ADRs")
                    adr_table.add_column("ID", style="cyan", width=30)
                    adr_table.add_column("Title", width=50)
                    for adr in adrs:
                        adr_table.add_row(literal(adr["id"]), literal(adr["title"]))
                    console.print(adr_table)

                # Recommended next
                rec = sw.get("recommended_next")
                if rec:
                    console.print(
                        Text.assemble(
                            ("\nRecommended Next: ", "bold green"),
                            literal(rec["title"]),
                            " ",
                            literal(f"({rec['id']})", "dim"),
                            literal(f" — priority: {rec.get('priority', 'medium')}"),
                        )
                    )

    @app.command("recent")
    def recent_entries(
        kb_name: str | None = typer.Option(None, "--kb", "-k", help="Filter by KB"),
        entry_type: str | None = typer.Option(None, "--type", "-t", help="Filter by entry type"),
        limit: int = typer.Option(20, "--limit", "-n", min=0, help="Max entries (max 200)"),
        offset: int = typer.Option(
            0, "--offset", min=0, max=ROW_COUNT_MAX, help="Pagination offset"
        ),
        since: str = typer.Option(
            None,
            "--since",
            help=(
                "Entries updated at or after this instant (inclusive): a date "
                "(2026-10-22, read as midnight UTC) or an ISO datetime with or "
                "without an offset. Applied before --limit, so --offset pages "
                "through everything it matches"
            ),
        ),
        fields: str = typer.Option(None, "--fields", help="Comma-separated fields to return"),
        output_format: str = typer.Option(
            "json",
            "--format",
            callback=validate_output_format,
            help="Output format: json, rich, markdown, csv, csv-safe, yaml",
        ),
    ):
        """Show recently changed entries."""
        with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
            from ..utils.errors import cli_error_from

            # A value that cannot be read is refused, as over MCP (#1268): an
            # empty list for a value nobody parsed reads as "nothing changed".
            try:
                since_instant = parse_since(since)
            except ValidationError as exc:
                # `e` is this module's loop variable further down; binding the
                # exception to it is a mypy error once the block ends (#1268).
                cli_error_from(exc, output_format)

            # `since` is applied before the limit in the service, so the page
            # holds up to `limit` entries updated at or after it and
            # `has_more` counts the filtered set, not the page (#1859).
            limit = min(limit, 200)
            entries, total = svc.recent(
                kb_name=kb_name,
                entry_type=entry_type,
                since=since_instant,
                limit=limit,
                offset=offset,
                include_warnings=True,
            )

            # Apply field projection. One rule for every read surface (#193).
            fields_list = parse_cli_fields(fields)
            if fields_list:
                missing = unmatched_fields(entries, fields_list) if entries else []
                if missing:
                    typer.echo(missing_fields_warning(missing, "entry"), err=True)
                entries = [project_fields(record, fields_list) for record in entries]

            resp_data = {
                "entries": entries,
                "count": len(entries),
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": offset + limit < total,
            }

            formatted = _format_output(resp_data, output_format, fields=fields_list)
            if formatted is not None:
                emit(formatted, output_format)
                return

            if not entries:
                console.print("[yellow]No recent entries found.[/yellow]")
                return

            if fields_list:
                from ..formats.tabular import projected_rich_table

                console.print(projected_rich_table(entries, fields_list, "Recent Entries"))
                print_rich_entry_warnings(console, resp_data)
                return

            table = Table(title=f"Recent Entries ({len(entries)})")
            table.add_column("KB", style="cyan", width=12)
            table.add_column("Type", style="green", width=12)
            table.add_column("Title", width=40, overflow="fold")
            table.add_column("Updated", width=20, style="dim")

            for e in entries:
                table.add_row(
                    literal(e.get("kb_name", "")),
                    literal(e.get("entry_type", "")),
                    literal((e.get("title", "") or "")[:40]),
                    literal((e.get("updated_at", "") or "")[:19]),
                )

            console.print(table)
            print_rich_entry_warnings(console, resp_data)

    @app.command("timeline")
    def timeline(
        kb_name: str = typer.Option(None, "--kb", "-k", help="Filter to a specific knowledge base"),
        date_from: str = typer.Option(
            None, "--from", callback=_iso_date, help="Start date (YYYY-MM-DD)"
        ),
        date_to: str = typer.Option(None, "--to", callback=_iso_date, help="End date (YYYY-MM-DD)"),
        min_importance: int = typer.Option(
            1, "--min-importance", min=1, max=10, help="Minimum importance (1-10)"
        ),
        limit: int = typer.Option(50, "--limit", "-n", min=1, max=500, help="Max results (1-500)"),
        sort: str = typer.Option(
            "desc",
            "--sort",
            "-s",
            callback=validate_sort_order,
            help="Sort order: asc or desc (default: desc)",
        ),
        output_format: str = typer.Option(
            "json",
            "--format",
            callback=validate_output_format,
            help="Output format: json, rich, markdown, csv, csv-safe, yaml",
        ),
    ):
        """Query dated timeline entries with their types and statuses."""
        with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
            results = svc.get_timeline(
                date_from=date_from,
                date_to=date_to,
                min_importance=min_importance,
                kb_name=kb_name,
                limit=limit,
                sort_order=sort,
            )

            formatted = _format_output({"count": len(results), "events": results}, output_format)
            if formatted is not None:
                emit(formatted, output_format)
                return

            if not results:
                console.print("[yellow]No timeline events found.[/yellow]")
                return

            print_timeline(console, results)

    @app.command("tags")
    def tags_cmd(
        kb_name: str = typer.Option(None, "--kb", "-k", help="Filter by KB"),
        prefix: str = typer.Option(None, "--prefix", "-p", help="Filter tags by prefix"),
        limit: int = typer.Option(
            100, "--limit", "-n", min=1, max=ROW_COUNT_MAX, help="Max tags to show"
        ),
        output_format: str = typer.Option(
            "json",
            "--format",
            callback=validate_output_format,
            help="Output format: json, rich, markdown, csv, csv-safe, yaml",
        ),
    ):
        """List tags with counts."""
        with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
            tag_list = svc.get_tags(kb_name=kb_name, limit=limit, prefix=prefix)

            formatted = _format_output({"tags": tag_list, "count": len(tag_list)}, output_format)
            if formatted is not None:
                emit(formatted, output_format, nl=bool(formatted))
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

    @app.command("backlinks")
    def backlinks_cmd(
        entry_id: str = typer.Argument(..., help="Entry ID to find backlinks for"),
        kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
        origin: str | None = typer.Option(
            None,
            "--origin",
            **typer_bounds(LINK_ORIGIN),
            help=(
                "Which edges count: 'wikilink' (written links, the default) or 'all', which "
                "adds reference fields, parents and relationship entries and says each one's origin"
            ),
        ),
        output_format: str = typer.Option(
            "json",
            "--format",
            callback=validate_output_format,
            help="Output format: json, rich, markdown, csv, csv-safe, yaml",
        ),
    ):
        """Find entries that link to a given entry.

        Backlinks follow links only, including frontmatter `links:`,
        `[\\[wikilinks]]` and Markdown links to entry files.
        IDs in fields such as `actors` or `dependencies` are not links.
        Add a link with `pyrite link` or `pyrite create --link`.
        """
        with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
            from ..exceptions import EngineUnsupportedError, PyriteError
            from ..services.graph_service import GraphService
            from ..utils.errors import cli_error_from

            # A subject that is not there is NOT_FOUND, not an empty list (#526).
            try:
                svc.require_entry(entry_id, kb_name)
            except PyriteError as e:
                cli_error_from(e, output_format)

            graph_svc: Any = svc if on_engine() else GraphService(db)
            try:
                links = graph_svc.get_backlinks(
                    entry_id, kb_name, readable_kbs=UNSCOPED, link_origin=origin or "wikilink"
                )
                if origin is None:  # ADR-0056 D19: say so where the default will change it
                    try:
                        every = graph_svc.get_backlinks(
                            entry_id, kb_name, readable_kbs=UNSCOPED, link_origin="all"
                        )
                    except EngineUnsupportedError:  # no such edges there, so no change to tell of
                        every = links
                    if more := len(every) - len(links):
                        typer.echo(
                            f"Warning: {more} more refer to this entry by a field, a parent or a "
                            "relationship entry. --origin all shows them, and is the default from "
                            "0.30; --origin wikilink keeps this answer.",
                            err=True,
                        )
            except PyriteError as e:
                cli_error_from(e, output_format)

            if not links and output_format == "rich":
                console.print(
                    Text.assemble(
                        "No backlinks found for '", literal(entry_id), "'.", style="yellow"
                    )
                )
                return

            formatted = _format_output(
                {"entry_id": entry_id, "entries": links, "total": len(links)},
                output_format,
            )
            if formatted is not None:
                emit(formatted, output_format)
                return

            from .output import backlinks_table

            console.print(backlinks_table(entry_id, links))
