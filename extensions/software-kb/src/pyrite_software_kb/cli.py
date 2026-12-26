"""Software KB CLI commands."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from pyrite.arguments import SW_BACKLOG_GROUP_BY, SW_BACKLOG_SORT
from pyrite.cli.arguments import typer_bounds
from pyrite.cli.context import require_entry_kb, require_kb
from pyrite.cli.outcome import Outcome
from pyrite.cli.output import (
    OUTPUT_FORMAT,
    cli_console,
    literal,
    markup_line,
    output_format_choice,
    path_line,
)
from pyrite.config import load_config

from .adr_listing import (
    adr_relations,
    adr_sort_key,
    format_adr_relations,
    next_adr_number,
    resolve_adr_kb,
)
from .workflows import BACKLOG_WORKFLOW

if TYPE_CHECKING:
    from pyrite.storage.database import PyriteDB

sw_app = typer.Typer(
    help="Software KB commands (ADRs, backlog, standards, components). Note: 'sw review -o approved' closes items directly to 'done'."
)
console = cli_console()
logger = logging.getLogger(__name__)

_SW_LEGACY_FORMAT_KEY = "sw.format.legacy"
_SW_EXPLICIT_FORMAT_KEY = "sw.format.explicit"
_SW_LEGACY_LIMIT_KEY = "sw.limit.legacy"
_SW_EXPLICIT_LIMIT_KEY = "sw.limit.explicit"


def _record_sw_short_format(
    ctx: typer.Context, param: typer.CallbackParam, value: str | None
) -> str | None:
    if value is None:
        return None
    source = ctx.get_parameter_source(param.name)
    if getattr(source, "name", None) == "COMMANDLINE":
        if ctx.meta.get(_SW_EXPLICIT_FORMAT_KEY):
            raise typer.BadParameter("-f and --format were both given; use --format only.")
        value = output_format_choice("json", "rich")(value)
        typer.echo(
            f"Warning: -f is deprecated and will stop meaning --format in 0.27; use --format {value}.",
            err=True,
        )
        ctx.meta[_SW_LEGACY_FORMAT_KEY] = value
    return value


def _sw_format_callback(ctx: typer.Context, param: typer.CallbackParam, value: str) -> str:
    value = output_format_choice("json", "rich")(value)
    source = ctx.get_parameter_source(param.name)
    if getattr(source, "name", None) == "COMMANDLINE":
        if _SW_LEGACY_FORMAT_KEY in ctx.meta:
            raise typer.BadParameter("-f and --format were both given; use --format only.")
        ctx.meta[_SW_EXPLICIT_FORMAT_KEY] = True
    return value


SW_LEGACY_FORMAT_SHORT = typer.Option(None, "-f", hidden=True, callback=_record_sw_short_format)


def _record_sw_short_limit(
    ctx: typer.Context, param: typer.CallbackParam, value: int | None
) -> int | None:
    if value is None:
        return None
    source = ctx.get_parameter_source(param.name)
    if getattr(source, "name", None) == "COMMANDLINE":
        if ctx.meta.get(_SW_EXPLICIT_LIMIT_KEY):
            raise typer.BadParameter("-l and --limit were both given; use --limit only.")
        if value < 0:
            raise typer.BadParameter(f"{value} is smaller than minimum 0.")
        typer.echo(
            f"Warning: -l is deprecated and will stop meaning --limit in 0.27; use --limit {value}.",
            err=True,
        )
        ctx.meta[_SW_LEGACY_LIMIT_KEY] = value
    return value


def _sw_limit_callback(
    ctx: typer.Context, param: typer.CallbackParam, value: int | None
) -> int | None:
    source = ctx.get_parameter_source(param.name)
    if getattr(source, "name", None) == "COMMANDLINE":
        if _SW_LEGACY_LIMIT_KEY in ctx.meta:
            raise typer.BadParameter("-l and --limit were both given; use --limit only.")
        ctx.meta[_SW_EXPLICIT_LIMIT_KEY] = True
    return value


SW_LEGACY_LIMIT_SHORT = typer.Option(
    None, "-l", min=0, hidden=True, callback=_record_sw_short_limit
)


def _sw_effective_format(fmt: str, legacy_format: Any = None) -> str:
    ctx = click.get_current_context(silent=True)
    if ctx and _SW_LEGACY_FORMAT_KEY in ctx.meta:
        return ctx.meta[_SW_LEGACY_FORMAT_KEY]
    if isinstance(legacy_format, str):
        return legacy_format
    return fmt


def _sw_effective_limit(limit: int | None, legacy_limit: Any = None) -> int | None:
    ctx = click.get_current_context(silent=True)
    if ctx and _SW_LEGACY_LIMIT_KEY in ctx.meta:
        return ctx.meta[_SW_LEGACY_LIMIT_KEY]
    if isinstance(legacy_limit, int):
        return legacy_limit
    return limit


@sw_app.command("relations")
def relations(output_format: str = OUTPUT_FORMAT) -> Outcome:
    """List software relations, their inverses and intended entry types."""
    from pyrite.exceptions import PluginError
    from pyrite.plugins import get_registry
    from pyrite.plugins.capabilities import Capability

    from .plugin import SoftwareKBPlugin

    plugin = get_registry().get_plugin(SoftwareKBPlugin.name)
    if plugin is None:
        raise PluginError(f"Plugin '{SoftwareKBPlugin.name}' is not registered")
    capabilities = getattr(plugin, "capabilities", set()) or set()
    if Capability.DOMAIN in capabilities and hasattr(plugin, "get_relationship_types"):
        schema = dict(plugin.get_relationship_types() or {})
    else:
        schema = {}

    def rich(console: Console, data: dict) -> None:
        table = Table("Relation", "Inverse", "Source types", "Target types")
        for name, relation in sorted(data["relations"].items()):
            table.add_row(
                literal(name),
                literal(relation.get("inverse", "")),
                literal(", ".join(relation.get("source_types", ()))),
                literal(", ".join(relation.get("target_types", ()))),
            )
        console.print(table)

    return Outcome.done({"relations": schema}, rich=rich)


def _query_entries(db: PyriteDB, entry_type: str, kb_name: str | None = None) -> list[dict]:
    """Query entries by type, returning rows with parsed metadata."""
    query = "SELECT * FROM entry WHERE entry_type = ?"
    params: list = [entry_type]
    if kb_name:
        query += " AND kb_name = ?"
        params.append(kb_name)
    query += " ORDER BY created_at DESC"
    rows = db._raw_conn.execute(query, params).fetchall()

    results = []
    for row in rows:
        item = dict(row)
        meta = {}
        if row["metadata"]:
            try:
                meta = json.loads(row["metadata"])
            except (json.JSONDecodeError, TypeError):
                pass
        item["_meta"] = meta
        results.append(item)
    return results


def _items_kb(item_ids: list[str], anchors, kb_name: str | None) -> str:
    """The KB that several backlog ids name, for a command whose -k is optional.

    With -k, that KB. Without, each id (and anchor) is found through the core
    resolver (``require_entry_kb``: AMBIGUOUS or NOT_FOUND refused) and all must
    be in one KB: one ranking cannot span KBs. No ids: ``""``, for the caller's
    own "provide item IDs" refusal.
    """
    if kb_name and kb_name.strip():
        return kb_name
    ids = [*item_ids, *(a for a in anchors if a)]
    homes = {
        i: require_entry_kb(i, None, entry_type="backlog_item", output_format="rich") for i in ids
    }
    if len(set(homes.values())) > 1:
        from pyrite.utils.errors import cli_error

        where = ", ".join(f"{i} ({kb})" for i, kb in homes.items())
        cli_error(
            f"The items are in more than one KB: {where}",
            error_code="AMBIGUOUS",
            suggestion="Name the KB with -k; one ranking orders one KB's items.",
        )
    return next(iter(homes.values()), "")


def _json_output(items: list[dict]) -> None:
    """Print items as compact JSON to stdout."""
    print(json.dumps(items, separators=(",", ":"), default=str))


def _answer_none(kb_name: str | None, fmt: str, message: str, entry_types: tuple[str, ...]) -> None:
    """Every `sw` list read that found nothing answers through here (#1861).

    The answer keeps its shape: ``[]`` in JSON, ``message`` in rich. An empty
    answer is a claim that none exist, so it is then checked against the files
    (``warn_if_empty_answer_is_stale``, the probe `search` runs): when the
    index is behind the files of a KB the read covered (``kb_name``, else the
    KBs that hold ``entry_types``), a warning naming `pyrite index sync` goes
    to stderr. ``test_clone_discover_indexes_and_keeps_type.py`` fails when a
    verb prints an empty answer of its own.
    """
    from pyrite.cli.context import warn_if_empty_answer_is_stale

    if fmt == "json":
        _json_output([])
    else:
        console.print(markup_line("[dim]{}[/dim]", message))
    warn_if_empty_answer_is_stale(kb_name, entry_types)


@sw_app.command("adrs")
def sw_adrs(
    status: str | None = typer.Option(None, "--status", "-s", help="Filter by status"),
    limit: int | None = typer.Option(
        None, "--limit", min=0, help="Max ADRs to return (default 50, 0 = all)"
    ),
    offset: int = typer.Option(0, "--offset", min=0, help="Skip this many ADRs before returning"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """List Architecture Decision Records.

    Bounded by default like `sw backlog`: 50 ADRs, with --limit/--offset to
    page through the rest and --limit 0 for the full, unbounded list.
    """
    fmt = _sw_effective_format(fmt, legacy_format)
    from pyrite.storage.database import PyriteDB

    from .plugin import DEFAULT_LIST_LIMIT

    effective_limit = DEFAULT_LIST_LIMIT if limit is None else (None if limit <= 0 else limit)
    config = load_config()
    require_kb(config, kb_name, output_format=fmt)
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "adr", kb_name)

        if status:
            rows = [
                r
                for r in rows
                if (r.get("status") or r["_meta"].get("status", "proposed")) == status
            ]

        rows.sort(key=adr_sort_key)

        # Bound AFTER filtering, never before (#233): limiting first would cut
        # the list before the filter and return the wrong page.
        rows = rows[offset : offset + effective_limit] if effective_limit else rows[offset:]

        if not rows:
            _answer_none(kb_name, fmt, "No ADRs found.", ("adr",))
            return

        if fmt == "json":
            _json_output(
                [
                    {
                        "id": r["id"],
                        "kb_name": r["kb_name"],
                        "adr_number": r["_meta"].get("adr_number", ""),
                        "title": r["title"],
                        "status": r.get("status") or r["_meta"].get("status", "proposed"),
                        "date": r.get("date") or r["_meta"].get("date", ""),
                        "relations": adr_relations(db, r, readable_kbs=None),
                    }
                    for r in rows
                ]
            )
            return

        table = Table(title="Architecture Decision Records")
        table.add_column("KB", style="dim")
        table.add_column("ID", style="dim", no_wrap=True, overflow="fold")
        table.add_column("#", style="cyan", justify="right")
        table.add_column("Title")
        table.add_column("Status", style="yellow")
        table.add_column("Date", style="dim")
        table.add_column("Relations")

        for row in rows:
            meta = row["_meta"]
            num = str(meta.get("adr_number", ""))
            relations = adr_relations(db, row, readable_kbs=None)
            table.add_row(
                literal(row["kb_name"]),
                literal(row["id"]),
                literal(num),
                literal(row["title"]),
                literal(row.get("status") or meta.get("status", "proposed")),
                literal(row.get("date") or meta.get("date", "")),
                literal(format_adr_relations(relations)),
            )

        console.print(table)
    finally:
        db.close()


@sw_app.command("new-adr")
def sw_new_adr(
    title: str = typer.Argument(..., help="ADR title"),
    status: str = typer.Option("proposed", "--status", "-s", help="Initial status"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    tags: str = typer.Option("", "--tags", help="Comma-separated tags"),
    deciders: str = typer.Option(
        "", "--deciders", help="Comma-separated deciders (e.g. alice,bob)"
    ),
    body_file: Path | None = typer.Option(
        None, "--body-file", help="Read the decision text from a file (- for stdin)"
    ),
    stdin_flag: bool = typer.Option(False, "--stdin", help="Read the decision text from stdin"),
    context: str | None = typer.Option(None, "--context", help="Context section text"),
    decision: str | None = typer.Option(None, "--decision", help="Decision section text"),
    consequences: str | None = typer.Option(
        None, "--consequences", help="Consequences section text"
    ),
    fmt: str = typer.Option(
        "rich",
        "--format",
        "-f",
        callback=output_format_choice("json", "rich"),
        help="Output format: json, rich",
    ),
):
    """Create a new ADR with the next sequential number, through the write
    pipeline."""
    # (#391) Was: query the next number, then `file_path.write_text` the ADR directly
    # -- no exists check (an existing ADR number or id was silently
    # overwritten), no validators, no before/after-save hooks, nothing indexed
    # until a separate `pyrite index sync`, and no KB resolved fell back to
    # writing `./adrs` under the cwd. Now goes through `KBService.create_entry`;
    # the software-kb `adr` type's `file_pattern`
    # (``{adr_number:04d}-{title}.md``) keeps the `NNNN-slug.md` filename and
    # `adr-NNNN` id this command has always produced.
    dash = body_file is not None and str(body_file) == "-"
    has_body_file = body_file is not None and not dash
    has_stdin = stdin_flag or dash
    context = context or None
    decision = decision or None
    consequences = consequences or None
    has_sections = any(s is not None for s in (context, decision, consequences))

    if has_body_file and has_stdin:
        raise typer.BadParameter("Cannot combine --body-file and --stdin.")
    if (has_body_file or has_stdin) and has_sections:
        raise typer.BadParameter(
            "Cannot combine --body-file or --stdin with section flags (--context, --decision, --consequences)."
        )

    from datetime import date

    from pyrite.exceptions import PyriteError
    from pyrite.services.access_policy import UNSCOPED
    from pyrite.services.kb_service import KBService
    from pyrite.storage.database import PyriteDB
    from pyrite.utils.errors import cli_error

    body_content: str | None = None
    if has_stdin:
        from pyrite.cli.entry_commands import _read_stdin

        body_content = _read_stdin()
    elif has_body_file:
        from pyrite.cli.context import input_file_or_exit

        resolved_file = input_file_or_exit(body_file, "Body file", output_format=fmt)
        body_content = resolved_file.read_text(encoding="utf-8")

    if body_content is not None:
        from pyrite.utils.frontmatter import Frontmatter, split_frontmatter

        if isinstance(split_frontmatter(body_content), Frontmatter):
            cli_error(
                "--body-file/--stdin: the text opens with a frontmatter block, and ADR bodies do not read frontmatter.",
                error_code="VALIDATION_FAILED",
                output_format=fmt,
            )

    config = load_config()

    require_kb(config, kb_name, output_format=fmt)
    # Resolve the KB up front: with none resolved, refuse -- do NOT fall back
    # to writing into the cwd, where the ADR is never indexed and the
    # numbering query (scoped to KBs) would never see it again.
    kb_conf = resolve_adr_kb(config, kb_name, readable_kbs=UNSCOPED)
    if kb_conf is None:
        cli_error(
            "No KB resolved for the ADR (pass --kb).",
            error_code="KB_NOT_FOUND",
        )

    db = PyriteDB(config.settings.index_path)
    try:
        next_num = next_adr_number(kb_conf)
        today = date.today().isoformat()

        from .adr_listing import build_adr_body

        body = build_adr_body(
            next_num,
            title,
            body_content=body_content,
            context=context,
            decision=decision,
            consequences=consequences,
        )

        deciders_list = [d.strip() for d in deciders.split(",") if d.strip()] if deciders else []

        svc = KBService(config, db)
        try:
            entry = svc.create_entry(
                kb_conf.name,
                f"adr-{next_num:04d}",
                title,
                "adr",
                body,
                owns=frozenset({"adr_number"}),  # the owner sets its own number
                adr_number=next_num,
                tags=[tag.strip() for tag in tags.split(",")] if tags else None,
                status=status,
                date=today,
                deciders=deciders_list,
            )
        except PyriteError as e:
            code = getattr(e, "error_code", None) or "CREATE_FAILED"
            # This is the operator's own terminal, not a transport boundary
            # -- public_message exists to keep server-side detail (a real
            # path, a driver's own text) out of REST/MCP responses, but
            # masking it here hides that same detail from the person who
            # would read the server log anyway (#506 item 3). Always str(e).
            cli_error(str(e), error_code=code, output_format=fmt)

        from pyrite.storage.repository import KBRepository

        repo = KBRepository(kb_conf)
        file_path = repo._resolve_file_path(entry, repo._infer_subdir(entry))

        if fmt == "json":
            cli_console().print_json(
                data={
                    "id": entry.id,
                    "adr_number": next_num,
                    "title": title,
                    "status": status,
                    "file": str(file_path),
                }
            )
        else:
            console.print(
                markup_line(
                    "[green]Created {} (ADR-{}):[/green] {}",
                    entry.id,
                    format(next_num, "04d"),
                    title,
                )
            )
            console.print(path_line("  File: ", file_path, path_style="cyan"))
            console.print(markup_line("  Status: [yellow]{}[/yellow]", status))
    finally:
        db.close()


@sw_app.command("backlog")
def sw_backlog(
    status: str | None = typer.Option(None, "--status", "-s", help="Filter by status"),
    priority: str | None = typer.Option(None, "--priority", "-p", help="Filter by priority"),
    kind: str | None = typer.Option(None, "--kind", "-t", help="Filter by kind"),
    epic: str | None = typer.Option(None, "--epic", "-e", help="Filter to subtasks of this epic"),
    sort: str = typer.Option(
        "priority",
        "--sort",
        **typer_bounds(SW_BACKLOG_SORT),
        help="Sort: priority (default), rank, created",
    ),
    group_by: str | None = typer.Option(
        None, "--group-by", "-g", **typer_bounds(SW_BACKLOG_GROUP_BY), help="Group by: epic"
    ),
    limit: int | None = typer.Option(
        None,
        "--limit",
        min=0,
        callback=_sw_limit_callback,
        help="Max items to return (default 50; pass 0 for no limit)",
    ),
    legacy_limit: int | None = SW_LEGACY_LIMIT_SHORT,
    offset: int = typer.Option(0, "--offset", min=0, help="Skip this many items before returning"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """List backlog items with sorting, filtering, and grouping.

    Defaults to the 50 highest-sorted items; pass --limit/--offset to page
    through the rest, or --limit 0 for the full, unbounded list.
    """
    limit = _sw_effective_limit(limit, legacy_limit)
    fmt = _sw_effective_format(fmt, legacy_format)
    require_kb(load_config(), kb_name, output_format=fmt)
    from .plugin import DEFAULT_LIST_LIMIT, SoftwareKBPlugin

    if epic:
        kb_name = require_entry_kb(epic, kb_name, entry_type="backlog_item", output_format=fmt)
    plugin = SoftwareKBPlugin()
    effective_limit = DEFAULT_LIST_LIMIT if limit is None else (None if limit <= 0 else limit)
    result = plugin._mcp_backlog(
        {
            "kb_name": kb_name,
            "status": status,
            "priority": priority,
            "kind": kind,
            "epic": epic,
            "sort": sort,
            "group_by": group_by,
            "limit": effective_limit,
            "offset": offset,
        }
    )

    if group_by == "epic" and "groups" in result:
        groups = result["groups"]
        if fmt == "json":
            _json_output(groups)
            return
        for group in groups:
            table = Table(
                title=Text.assemble(
                    "Epic: ", literal(group["epic_title"]), f" ({group['count']} items)"
                )
            )
            table.add_column("ID", style="cyan", no_wrap=True, overflow="fold")
            table.add_column("Title")
            table.add_column("Kind", style="blue")
            table.add_column("Status", style="yellow")
            table.add_column("Priority", style="red")
            table.add_column("Effort", style="dim")
            if sort == "rank":
                table.add_column("Rank", style="magenta")
            for item in group["items"]:
                row_data = [
                    literal(item["id"]),
                    literal(item["title"]),
                    literal(item.get("kind", "")),
                    literal(item["status"]),
                    literal(item["priority"]),
                    literal(item.get("effort", "")),
                ]
                if sort == "rank":
                    row_data.append(str(item.get("rank", 0)) if item.get("rank") else "")
                table.add_row(*row_data)
            console.print(table)
            console.print()
        return

    items = result.get("items", [])
    if not items:
        _answer_none(kb_name, fmt, "No backlog items found.", ("backlog_item",))
        return

    if fmt == "json":
        _json_output(items)
        return

    table = Table(title="Backlog")
    table.add_column("ID", style="cyan", no_wrap=True, overflow="fold")
    table.add_column("Title")
    table.add_column("Kind", style="blue")
    table.add_column("Status", style="yellow")
    table.add_column("Priority", style="red")
    table.add_column("Effort", style="dim")
    if sort == "rank":
        table.add_column("Rank", style="magenta")

    for item in items:
        row_data = [
            literal(item["id"]),
            literal(item["title"]),
            literal(item.get("kind", "")),
            literal(item["status"]),
            literal(item["priority"]),
            literal(item.get("effort", "")),
        ]
        if sort == "rank":
            row_data.append(str(item.get("rank", 0)) if item.get("rank") else "")
        table.add_row(*row_data)

    console.print(table)


@sw_app.command("epics")
def sw_epics(
    status: str | None = typer.Option(None, "--status", "-s", help="Filter by status"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """List epics with subtask progress."""
    fmt = _sw_effective_format(fmt, legacy_format)
    require_kb(load_config(), kb_name, output_format=fmt)
    from .plugin import SoftwareKBPlugin

    plugin = SoftwareKBPlugin()
    result = plugin._mcp_epics({"kb_name": kb_name, "status": status})
    epics = result.get("epics", [])

    if not epics:
        _answer_none(kb_name, fmt, "No epics found.", ("backlog_item",))
        return

    if fmt == "json":
        _json_output(epics)
        return

    table = Table(title="Epics")
    table.add_column("ID", style="cyan", no_wrap=True, overflow="fold")
    table.add_column("Title")
    table.add_column("Status", style="yellow")
    table.add_column("Priority", style="red")
    table.add_column("Progress", style="green")

    for ep in epics:
        pct = ep["completion_pct"]
        bar = f"{ep['done']}/{ep['total']} ({pct}%)"
        table.add_row(
            literal(ep["id"]),
            literal(ep["title"]),
            literal(ep["status"]),
            literal(ep["priority"]),
            literal(bar),
        )

    console.print(table)


@sw_app.command("epic")
def sw_epic_detail(
    epic_id: str = typer.Argument(..., help="Epic ID"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """Show an epic's subtasks grouped by status."""
    fmt = _sw_effective_format(fmt, legacy_format)
    require_kb(load_config(), kb_name, output_format=fmt)
    from .plugin import SoftwareKBPlugin

    plugin = SoftwareKBPlugin()
    home = require_entry_kb(epic_id, kb_name, entry_type="backlog_item", output_format=fmt)
    result = plugin._mcp_epic_detail({"epic_id": epic_id, "kb_name": home})

    if "error" in result:
        console.print(markup_line("[red]Error: {}[/red]", result["error"]))
        raise typer.Exit(1)

    if fmt == "json":
        print(json.dumps(result, separators=(",", ":"), default=str))
        return

    console.print(markup_line("[bold]{}[/bold]", result["title"]))
    console.print(
        markup_line(
            "Status: {}  Priority: {}  Progress: {}/{} ({}%)",
            result["status"],
            result["priority"],
            result["done"],
            result["total"],
            result["completion_pct"],
        )
    )
    console.print()

    status_order = ["in_progress", "review", "accepted", "proposed", "planned", "done", "retired"]
    for status in status_order:
        items = result.get("by_status", {}).get(status, [])
        if not items:
            continue
        console.print(markup_line("[bold yellow]{}[/bold yellow] ({})", status, len(items)))
        for item in items:
            console.print(markup_line("  {}  {}", item["id"], item["title"]))
    console.print()


@sw_app.command("prioritize")
def sw_prioritize(
    item_ids: list[str] = typer.Argument(None, help="Ordered list of item IDs (highest first)"),
    after: str | None = typer.Option(None, "--after", help="Place item after this ID"),
    before: str | None = typer.Option(None, "--before", help="Place item before this ID"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
):
    """Set explicit rank ordering for backlog items."""
    require_kb(load_config(), kb_name, output_format="rich")
    from .plugin import SoftwareKBPlugin

    plugin = SoftwareKBPlugin()

    args: dict[str, Any] = {"kb_name": _items_kb(item_ids or [], (after, before), kb_name)}
    if not item_ids:
        console.print("[red]Provide item IDs to prioritize[/red]")
        raise typer.Exit(1)
    # Always pass item_ids for the batch path. The single-item relative-
    # positioning mode (--after with one ID and no co-ranking) is now a
    # special case of the batch path; the MCP handler handles both.
    args["item_ids"] = item_ids
    if after:
        args["after"] = after
    if before:
        args["before"] = before

    result = plugin._mcp_prioritize(args)

    if "error" in result:
        console.print(markup_line("[red]Error: {}[/red]", result["error"]))
        raise typer.Exit(1)

    for item in result.get("updated", []):
        if "error" in item:
            console.print(markup_line("  [red]{}: {}[/red]", item["id"], item["error"]))
        else:
            console.print(markup_line("  {} → rank {}", item["id"], item["rank"]))
    from pyrite.utils.errors import exit_unless_whole

    failed = sum(1 for item in result.get("updated", []) if "error" in item)
    exit_unless_whole(failed, len(result.get("updated", [])) - failed)


@sw_app.command("standards")
def sw_standards(
    category: str | None = typer.Option(None, "--category", "-c", help="Filter by category"),
    limit: int | None = typer.Option(
        None, "--limit", min=0, help="Max standards to return (default 50, 0 = all)"
    ),
    offset: int = typer.Option(
        0, "--offset", min=0, help="Skip this many standards before returning"
    ),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """List all standards (standard + programmatic_validation + development_convention). [deprecated, removed in 0.28.0: use validations/conventions]"""
    fmt = _sw_effective_format(fmt, legacy_format)
    from pyrite.storage.database import PyriteDB

    from .plugin import DEFAULT_LIST_LIMIT

    typer.echo(
        "Warning: 'pyrite sw standards' is deprecated and will be removed in 0.28.0; "
        "use 'pyrite sw validations' or 'pyrite sw conventions'.",
        err=True,
    )

    effective_limit = DEFAULT_LIST_LIMIT if limit is None else (None if limit <= 0 else limit)
    config = load_config()
    require_kb(config, kb_name, output_format=fmt)
    db = PyriteDB(config.settings.index_path)

    try:
        rows = []
        for et in ("standard", "programmatic_validation", "development_convention"):
            rows.extend(_query_entries(db, et, kb_name))

        if category:
            rows = [r for r in rows if r["_meta"].get("category", "") == category]

        # Bound AFTER filtering (#233), as on every sibling command.
        rows = rows[offset : offset + effective_limit] if effective_limit else rows[offset:]

        if not rows:
            _answer_none(
                kb_name,
                fmt,
                "No standards found.",
                ("standard", "programmatic_validation", "development_convention"),
            )
            return

        if fmt == "json":
            _json_output(
                [
                    {
                        "title": r["title"],
                        "type": r["entry_type"],
                        "category": r["_meta"].get("category", ""),
                        "enforced": bool(r["_meta"].get("enforced")),
                    }
                    for r in rows
                ]
            )
            return

        table = Table(title="Standards")
        table.add_column("Title")
        table.add_column("Type", style="magenta")
        table.add_column("Category", style="blue")
        table.add_column("Enforced", style="yellow")

        for row in rows:
            meta = row["_meta"]
            enforced = "Yes" if meta.get("enforced") else "No"
            table.add_row(
                literal(row["title"]),
                literal(row["entry_type"]),
                literal(meta.get("category", "")),
                literal(enforced),
            )

        console.print(table)
    finally:
        db.close()


@sw_app.command("validations")
def sw_validations(
    category: str | None = typer.Option(None, "--category", "-c", help="Filter by category"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """List programmatic validations (automated checks)."""
    fmt = _sw_effective_format(fmt, legacy_format)
    from pyrite.storage.database import PyriteDB

    config = load_config()
    require_kb(config, kb_name, output_format=fmt)
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "programmatic_validation", kb_name)

        if category:
            rows = [r for r in rows if r["_meta"].get("category", "") == category]

        if not rows:
            _answer_none(
                kb_name, fmt, "No programmatic validations found.", ("programmatic_validation",)
            )
            return

        if fmt == "json":
            _json_output(
                [
                    {
                        "title": r["title"],
                        "category": r["_meta"].get("category", ""),
                        "check_command": r["_meta"].get("check_command", ""),
                        "pass_criteria": r["_meta"].get("pass_criteria", ""),
                    }
                    for r in rows
                ]
            )
            return

        table = Table(title="Programmatic Validations")
        table.add_column("Title")
        table.add_column("Category", style="blue")
        table.add_column("Check Command", style="green")

        for row in rows:
            meta = row["_meta"]
            table.add_row(
                literal(row["title"]),
                literal(meta.get("category", "")),
                literal(meta.get("check_command", "")),
            )

        console.print(table)
    finally:
        db.close()


@sw_app.command("conventions")
def sw_conventions(
    category: str | None = typer.Option(None, "--category", "-c", help="Filter by category"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """List development conventions (judgment-based guidance)."""
    fmt = _sw_effective_format(fmt, legacy_format)
    from pyrite.storage.database import PyriteDB

    config = load_config()
    require_kb(config, kb_name, output_format=fmt)
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "development_convention", kb_name)

        if category:
            rows = [r for r in rows if r["_meta"].get("category", "") == category]

        if not rows:
            _answer_none(
                kb_name, fmt, "No development conventions found.", ("development_convention",)
            )
            return

        if fmt == "json":
            _json_output(
                [
                    {
                        "title": r["title"],
                        "category": r["_meta"].get("category", ""),
                    }
                    for r in rows
                ]
            )
            return

        table = Table(title="Development Conventions")
        table.add_column("Title")
        table.add_column("Category", style="blue")

        for row in rows:
            meta = row["_meta"]
            table.add_row(literal(row["title"]), literal(meta.get("category", "")))

        console.print(table)
    finally:
        db.close()


def _link_reason(e: Exception) -> str:
    """Why a standard was not migrated, without a path."""
    from pyrite.exceptions import outside_text

    links = getattr(e, "links", None)
    if links is not None:
        return f"its file has {links} hard links; break the link, then run again"
    return outside_text(e)


@sw_app.command("migrate-standards")
def sw_migrate_standards(
    apply: bool = typer.Option(False, "--apply", help="Actually apply changes (default: dry run)"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name to scope migration"),
):
    """Migrate type:standard entries to programmatic_validation or development_convention."""
    from pathlib import Path

    from pyrite.exceptions import EntryLoadError, KBReadOnlyError, ValidationError
    from pyrite.storage.database import PyriteDB
    from pyrite.storage.entry_writer import FileChanged, move_entry_text, publish_entry_text
    from pyrite.storage.file_operations import FrontmatterSpan, Set, Unset
    from pyrite.storage.file_operations import apply as apply_ops
    from pyrite.storage.repository import KBRepository
    from pyrite.utils.atomic_write import HardLinked
    from pyrite.utils.frontmatter import Frontmatter, describe, split_frontmatter
    from pyrite.utils.kb_files import KBFileIsLinkError, KBFileOutsideRootError
    from pyrite.utils.yaml import load_yaml

    config = load_config()

    require_kb(config, kb_name, output_format="rich")
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "standard", kb_name)

        if not rows:
            console.print("[dim]No standard entries to migrate.[/dim]")
            return

        validations = []
        conventions = []

        for row in rows:
            meta = row["_meta"]
            enforced = bool(meta.get("enforced", False))
            if enforced:
                validations.append(row)
            else:
                conventions.append(row)

        console.print(markup_line("Found [cyan]{}[/cyan] standard entries:", len(rows)))
        console.print(
            markup_line("  [green]{}[/green] enforced -> programmatic_validation", len(validations))
        )
        console.print(
            markup_line(
                "  [blue]{}[/blue] non-enforced -> development_convention", len(conventions)
            )
        )

        if not apply:
            console.print("\n[yellow]Dry run — pass --apply to migrate.[/yellow]")
            return

        migrated = 0
        skipped = 0
        for row in rows:
            file_path = row.get("file_path") or row.get("source_path", "")
            if not file_path:
                console.print(markup_line("  [red]Skip[/red] {}: no file_path", row["title"]))
                skipped += 1
                continue

            path = Path(file_path)
            row_kb = config.get_kb(row.get("kb_name") or "")
            if row_kb is None:
                console.print(
                    markup_line("  [red]Skip[/red] {}: its KB is not registered", row["title"])
                )
                skipped += 1
                continue
            try:
                # A read-only KB takes no write, from any command: the one
                # check every writer asks (`KBConfig.refuse_writes`).
                row_kb.refuse_writes()
            except KBReadOnlyError:
                console.print(
                    markup_line("  [red]Skip[/red] {}: its KB is read-only", row["title"])
                )
                skipped += 1
                continue
            root = row_kb.path
            if not path.exists():
                console.print(
                    path_line(
                        markup_line("  [red]Skip[/red] {}: file not found at ", row["title"]), path
                    )
                )
                skipped += 1
                continue

            meta = row["_meta"]
            enforced = bool(meta.get("enforced", False))

            if enforced:
                new_type = "programmatic_validation"
                new_dir_name = "validations"
            else:
                new_type = "development_convention"
                new_dir_name = "conventions"

            # Two operations on the file's own bytes (#955, B6 P4): the type
            # set, `enforced` unset; a comment beside either, the other keys
            # and the file's line endings stay as written.
            raw = path.read_bytes()
            text = raw.decode("utf-8")
            split = split_frontmatter(text)
            if not isinstance(split, Frontmatter):
                console.print(
                    markup_line("  [red]Skip[/red] {}: {}", row["title"], describe(split))
                )
                skipped += 1
                continue
            # A row can be older than the file: one its type can no longer
            # load is written not at all (ADR-0042 decision 8a).
            try:
                KBRepository(row_kb).load_entry_from_bytes(path, raw)
            except EntryLoadError as e:
                console.print(
                    markup_line("  [red]Skip[/red] {}: {}", row["title"], e), markup=False
                )
                skipped += 1
                continue
            except Exception:  # noqa: BLE001 - not this rule's cause; apply() decides
                pass
            values = load_yaml(split.text)
            ops: list[Any] = [Set("type", new_type)]
            if isinstance(values, dict) and "enforced" in values:
                ops.append(Unset("enforced"))
            span = FrontmatterSpan(split.yaml_start, split.close_start, split.close_end)
            new_text, _report = apply_ops(text, ops, span)

            # Move file to new subdirectory if parent is standards/: one move
            # under one lock for both paths, the new file published (never
            # over something already there) and the old one removed only
            # while it still holds the bytes read above (#978 review, item
            # 3); otherwise replaced in place, against those bytes.
            if path.parent.name == "standards":
                new_dir = path.parent.parent / new_dir_name
                new_path = new_dir / path.name
                try:
                    # The folder is made by the move, after its checks: a
                    # refused move leaves the KB as it was.
                    move_entry_text(path, raw, new_path, new_text, root=root)
                except (KBFileOutsideRootError, KBFileIsLinkError, HardLinked) as e:
                    console.print(
                        markup_line("  [red]Skip[/red] {}: {}", row["title"], _link_reason(e))
                    )
                    skipped += 1
                    continue
                except FileExistsError:
                    console.print(
                        path_line(
                            markup_line("  [red]Skip[/red] {}: ", row["title"]),
                            new_path,
                            " already exists",
                        )
                    )
                    skipped += 1
                    continue
                except FileChanged:
                    console.print(
                        path_line(
                            markup_line("  [red]Skip[/red] {}: ", row["title"]),
                            path,
                            " changed; run again",
                        )
                    )
                    skipped += 1
                    continue
                except ValidationError as e:
                    console.print(
                        markup_line("  [red]Skip[/red] {}: {}", row["title"], e), markup=False
                    )
                    skipped += 1
                    continue
                console.print(
                    path_line(
                        markup_line("  [green]Migrated[/green] {} -> ", row["title"]), new_path
                    )
                )
            else:
                try:
                    publish_entry_text(path, new_text, expect=raw, root=root)
                except (KBFileOutsideRootError, HardLinked) as e:
                    console.print(
                        markup_line("  [red]Skip[/red] {}: {}", row["title"], _link_reason(e))
                    )
                    skipped += 1
                    continue
                except FileChanged:
                    console.print(
                        path_line(
                            markup_line("  [red]Skip[/red] {}: ", row["title"]),
                            path,
                            " changed; run again",
                        )
                    )
                    skipped += 1
                    continue
                console.print(
                    markup_line(
                        "  [green]Migrated[/green] {} (type updated in place)", row["title"]
                    )
                )

            migrated += 1

        console.print(markup_line("\n[green]{}[/green] entries migrated.", migrated))
        console.print("[dim]Run `pyrite index sync` to update the index.[/dim]")
        from pyrite.utils.errors import exit_unless_whole

        exit_unless_whole(skipped, migrated)  # a skipped standard was asked for and not done
    finally:
        db.close()


@sw_app.command("milestones")
def sw_milestones(
    status: str | None = typer.Option(None, "--status", "-s", help="Filter by status"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """List milestones with completion progress."""
    fmt = _sw_effective_format(fmt, legacy_format)
    from pyrite.services.access_policy import UNSCOPED
    from pyrite.storage.database import PyriteDB

    config = load_config()
    require_kb(config, kb_name, output_format=fmt)
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "milestone", kb_name)

        if status:
            rows = [r for r in rows if r["_meta"].get("status", "open") == status]

        if not rows:
            _answer_none(kb_name, fmt, "No milestones found.", ("milestone",))
            return

        # Compute completion for each milestone
        results = []
        for row in rows:
            meta = row["_meta"]
            linked = db.get_outlinks(row["id"], row.get("kb_name", ""), readable_kbs=UNSCOPED)
            total = 0
            completed = 0
            for link in linked:
                if link.get("entry_type") == "backlog_item":
                    total += 1
                    link_meta = {}
                    if link.get("metadata"):
                        try:
                            link_meta = (
                                json.loads(link["metadata"])
                                if isinstance(link["metadata"], str)
                                else link.get("metadata", {})
                            )
                        except (json.JSONDecodeError, TypeError):
                            pass
                    link_status = link.get("status") or link_meta.get("status", "proposed")
                    if link_status == "done":
                        completed += 1
            pct = round(completed / total * 100) if total > 0 else 0
            results.append(
                {
                    "title": row["title"],
                    "status": row.get("status") or meta.get("status", "open"),
                    "total_items": total,
                    "completed_items": completed,
                    "completion_pct": pct,
                }
            )

        if fmt == "json":
            _json_output(results)
            return

        table = Table(title="Milestones")
        table.add_column("Title")
        table.add_column("Status", style="yellow")
        table.add_column("Progress", style="green")

        for r in results:
            progress = f"{r['completed_items']}/{r['total_items']} ({r['completion_pct']}%)"
            table.add_row(literal(r["title"]), literal(r["status"]), literal(progress))

        console.print(table)
    finally:
        db.close()


def _refusal_rendered(call, fmt: str):
    """``call()``, with a refusal it raises printed in the CLI's error shape
    (exit 1), as every legacy command renders its own: a board config that
    cannot be loaded, or a KB that does not resolve (#1538).

    An exception Pyrite did not raise (an ``OSError``, a ``TimeoutError``, a
    ``sqlite3.OperationalError`` from a lookup that reads the index) is
    answered as the MCP dispatcher answers it: its traceback goes to the log,
    and the CLI prints ``INTERNAL``, retryable, with the fixed message and none
    of the exception's text (#1585).

    The CLI's own control-flow exceptions (Click's and Typer's ``Exit``,
    ``Abort``, ``BadParameter``) and ``MemoryError`` are re-raised rather than
    swallowed into an ``INTERNAL`` response: unlike the MCP dispatcher which
    catches all ``Exception`` subclasses, the CLI lets ``MemoryError`` propagate
    so fatal out-of-memory errors terminate the process immediately (#1630)."""
    import click
    import typer

    from pyrite.exceptions import INTERNAL_PUBLIC_MESSAGE, PyriteError
    from pyrite.utils.errors import cli_error, cli_error_from

    try:
        return call()
    except PyriteError as e:
        cli_error_from(e, fmt)
    except (
        click.exceptions.ClickException,
        click.exceptions.Exit,
        click.exceptions.Abort,
        typer.Exit,
        typer.Abort,
        typer.BadParameter,
    ):
        raise  # the CLI's own control flow, not a fault
    except MemoryError:
        raise
    except Exception:
        logger.exception("pyrite sw command failed")
        cli_error(INTERNAL_PUBLIC_MESSAGE, fmt, error_code="INTERNAL", retryable=True)


@sw_app.command("board")
def sw_board_cmd(
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """View kanban board with backlog items grouped by lane."""
    fmt = _sw_effective_format(fmt, legacy_format)
    from pyrite.services.access_policy import UNSCOPED
    from pyrite.storage.database import PyriteDB

    from .plugin import SoftwareKBPlugin

    config = load_config()

    require_kb(config, kb_name, output_format=fmt)
    db = PyriteDB(config.settings.index_path)

    try:
        # The plugin's one path to the board config: the named KB's own root,
        # or the defaults for a board across every KB (#1538).
        board_config = _refusal_rendered(
            lambda: SoftwareKBPlugin()._board_config(
                db, kb_name, readable_kbs=UNSCOPED, unnamed_gives_defaults=True
            ),
            fmt,
        )

        rows = _query_entries(db, "backlog_item", kb_name)

        # Build status→lane mapping
        status_to_lane: dict[str, int] = {}
        for i, lane in enumerate(board_config["lanes"]):
            for s in lane["statuses"]:
                status_to_lane[s] = i

        # Group items
        lane_items: dict[int, list] = {i: [] for i in range(len(board_config["lanes"]))}
        for row in rows:
            meta = row["_meta"]
            item_status = row.get("status") or meta.get("status", "proposed")
            lane_idx = status_to_lane.get(item_status)
            if lane_idx is not None:
                lane_items[lane_idx].append(row)

        lanes = []
        for i, lane_def in enumerate(board_config["lanes"]):
            items = lane_items.get(i, [])
            wip_limit = lane_def.get("wip_limit")
            lane: dict = {
                "name": lane_def["name"],
                "count": len(items),
            }
            if wip_limit is not None:
                lane["wip_limit"] = wip_limit
                lane["over_limit"] = len(items) > wip_limit
            lanes.append(lane)

        if fmt == "json":
            _json_output({"lanes": lanes, "wip_policy": board_config.get("wip_policy", "warn")})
            return

        table = Table(title="Board")
        table.add_column("Lane")
        table.add_column("Items", justify="right")
        table.add_column("WIP Limit", justify="right")
        table.add_column("Status", style="yellow")

        for lane in lanes:
            wip_str = str(lane.get("wip_limit", "")) if "wip_limit" in lane else "-"
            status_str = ""
            if lane.get("over_limit"):
                status_str = Text.from_markup("[red]OVER LIMIT[/red]")
            elif "wip_limit" in lane:
                status_str = Text.from_markup("[green]OK[/green]")
            table.add_row(
                literal(lane["name"]), literal(str(lane["count"])), literal(wip_str), status_str
            )

        console.print(table)
    finally:
        db.close()


@sw_app.command("review-queue")
def sw_review_queue(
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """View items in review status, sorted by wait time."""
    fmt = _sw_effective_format(fmt, legacy_format)
    from pyrite.storage.database import PyriteDB

    config = load_config()
    require_kb(config, kb_name, output_format=fmt)
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "backlog_item", kb_name)

        # Filter to review status, sort by updated_at ascending (longest waiting first)
        review_items = []
        for r in rows:
            status = r.get("status") or r["_meta"].get("status", "proposed")
            if status == "review":
                review_items.append(r)
        review_items.sort(key=lambda r: r.get("updated_at", "") or "")

        if not review_items:
            _answer_none(kb_name, fmt, "No items in review.", ("backlog_item",))
            return

        if fmt == "json":
            _json_output(
                [
                    {
                        "id": r["id"],
                        "title": r["title"],
                        "priority": r.get("priority") or r["_meta"].get("priority", "medium"),
                        "assignee": r.get("assignee") or r["_meta"].get("assignee", ""),
                        "updated_at": str(r.get("updated_at", "")),
                    }
                    for r in review_items
                ]
            )
            return

        table = Table(title="Review Queue")
        table.add_column("Title")
        table.add_column("Priority", style="red")
        table.add_column("Assignee", style="cyan")
        table.add_column("Waiting Since", style="dim")

        for row in review_items:
            meta = row["_meta"]
            table.add_row(
                literal(row["title"]),
                literal(row.get("priority") or meta.get("priority", "medium")),
                literal(row.get("assignee") or meta.get("assignee", "")),
                literal(str(row.get("updated_at", ""))),
            )

        console.print(table)
    finally:
        db.close()


@sw_app.command("claim")
def sw_claim(
    item_id: str = typer.Argument(..., help="Backlog item ID"),
    assignee: str = typer.Option(..., "--assignee", "-a", help="Who is claiming the item"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
):
    """Claim a backlog item: transition to in_progress and set assignee."""
    from pyrite.services.kb_service import KBService
    from pyrite.storage.database import PyriteDB

    from .workflows import claim_refusal

    config = load_config()

    require_kb(config, kb_name, output_format="rich")
    kb_name = require_entry_kb(item_id, kb_name, entry_type="backlog_item", output_format="rich")
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "backlog_item", kb_name)
        match = [r for r in rows if r["id"] == item_id]
        if not match:
            console.print(markup_line("[red]Error:[/red] Backlog item '{}' not found.", item_id))
            raise typer.Exit(1)

        row = match[0]
        current_status = row.get("status") or row["_meta"].get("status", "proposed")
        item_kb = row.get("kb_name", kb_name or "")

        refusal = claim_refusal(current_status)
        if refusal:
            console.print(markup_line("[red]Error:[/red] {}", refusal))
            raise typer.Exit(1)

        svc = KBService(config, db)
        result = svc.claim_entry(
            item_id,
            item_kb,
            assignee,
            from_status=current_status,
            to_status="in_progress",
        )

        if result.get("claimed"):
            console.print(markup_line("[green]Claimed:[/green] {}", row["title"]))
            console.print(markup_line("  Assignee: [cyan]{}[/cyan]", assignee))
            console.print("  Status: [yellow]in_progress[/yellow]")
        else:
            console.print(
                markup_line("[red]Failed:[/red] {}", result.get("error", "Unknown error"))
            )
            raise typer.Exit(1)
    finally:
        db.close()


@sw_app.command("submit")
def sw_submit(
    item_id: str = typer.Argument(..., help="Backlog item ID"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
):
    """Submit an in-progress item for review."""
    from pyrite.services.kb_service import KBService
    from pyrite.storage.database import PyriteDB

    from .workflows import BACKLOG_WORKFLOW, can_transition

    config = load_config()

    require_kb(config, kb_name, output_format="rich")
    kb_name = require_entry_kb(item_id, kb_name, entry_type="backlog_item", output_format="rich")
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "backlog_item", kb_name)
        match = [r for r in rows if r["id"] == item_id]
        if not match:
            console.print(markup_line("[red]Error:[/red] Backlog item '{}' not found.", item_id))
            raise typer.Exit(1)

        row = match[0]
        current_status = row.get("status") or row["_meta"].get("status", "proposed")
        item_kb = row.get("kb_name", kb_name or "")

        if not can_transition(BACKLOG_WORKFLOW, current_status, "review", "write"):
            console.print(
                markup_line(
                    "[red]Error:[/red] Cannot transition from '{}' to 'review'. Item must be 'in_progress'.",
                    current_status,
                )
            )
            raise typer.Exit(1)

        assignee = row.get("assignee") or row["_meta"].get("assignee", "")
        svc = KBService(config, db)
        result = svc.claim_entry(
            item_id,
            item_kb,
            assignee,
            from_status=current_status,
            to_status="review",
        )

        if result.get("claimed"):
            console.print(markup_line("[green]Submitted for review:[/green] {}", row["title"]))
            console.print("  Status: [yellow]review[/yellow]")
        else:
            console.print(
                markup_line("[red]Failed:[/red] {}", result.get("error", "Unknown error"))
            )
            raise typer.Exit(1)
    finally:
        db.close()


@sw_app.command("transition")
def sw_transition(
    item_id: str = typer.Argument(..., help="Backlog item ID"),
    to_status: str = typer.Argument(
        ...,
        help=f"Target status: {', '.join(BACKLOG_WORKFLOW['states'])}",
    ),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    reason: str | None = typer.Option(
        None, "--reason", "-r", help="Reason (required for some transitions)"
    ),
):
    """Transition a backlog item to a new status (validates workflow rules).

    Allowed statuses:
      proposed, planned, accepted, in_progress, review, done, retired,
      deferred, wont_do.

    Note:
      `sw review -o approved` automatically marks an item 'done', closing it.
      Do not call `sw transition <id> done` after an approved review.
    """
    from pyrite.services.kb_service import KBService
    from pyrite.storage.database import PyriteDB

    from .workflows import (
        BACKLOG_WORKFLOW,
        can_transition,
        get_allowed_transitions,
        requires_reason,
    )

    config = load_config()

    require_kb(config, kb_name, output_format="rich")
    kb_name = require_entry_kb(item_id, kb_name, entry_type="backlog_item", output_format="rich")
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "backlog_item", kb_name)
        match = [r for r in rows if r["id"] == item_id]
        if not match:
            console.print(markup_line("[red]Error:[/red] Backlog item '{}' not found.", item_id))
            raise typer.Exit(1)

        row = match[0]
        current_status = row.get("status") or row["_meta"].get("status", "proposed")
        item_kb = row.get("kb_name", kb_name or "")

        if not can_transition(BACKLOG_WORKFLOW, current_status, to_status, "write"):
            allowed = get_allowed_transitions(BACKLOG_WORKFLOW, current_status, "write")
            targets = [t["to"] for t in allowed]
            hint = ""
            if current_status == "done" and to_status == "done":
                hint = " (item is already done; 'sw review -o approved' closes items directly)"
            elif current_status == to_status:
                hint = f" (item is already in '{current_status}' status)"
            console.print(
                markup_line(
                    "[red]Error:[/red] Cannot transition from '{}' to '{}'. Allowed: {}{}",
                    current_status,
                    to_status,
                    ", ".join(targets) or "none",
                    hint,
                )
            )
            raise typer.Exit(1)

        if requires_reason(BACKLOG_WORKFLOW, current_status, to_status) and not reason:
            console.print(
                markup_line(
                    "[red]Error:[/red] Reason is required for transition from '{}' to '{}'. Use --reason.",
                    current_status,
                    to_status,
                )
            )
            raise typer.Exit(1)

        assignee = row.get("assignee") or row["_meta"].get("assignee", "")
        svc = KBService(config, db)
        result = svc.claim_entry(
            item_id,
            item_kb,
            assignee,
            from_status=current_status,
            to_status=to_status,
        )

        if result.get("claimed"):
            console.print(markup_line("[green]Transitioned:[/green] {}", row["title"]))
            console.print(markup_line("  {} -> [yellow]{}[/yellow]", current_status, to_status))
            if reason:
                console.print(markup_line("  Reason: {}", reason))
        else:
            console.print(
                markup_line("[red]Failed:[/red] {}", result.get("error", "Unknown error"))
            )
            raise typer.Exit(1)
    finally:
        db.close()


@sw_app.command("pull-next")
def sw_pull_next(
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """Recommend the next work item based on priority and WIP limits."""
    fmt = _sw_effective_format(fmt, legacy_format)
    require_kb(load_config(), kb_name, output_format=fmt)
    from .plugin import SoftwareKBPlugin

    plugin = SoftwareKBPlugin()
    result = _refusal_rendered(lambda: plugin._mcp_pull_next({"kb_name": kb_name}), fmt)

    if fmt == "json":
        _json_output(result)
        return

    rec = result.get("recommendation")
    if not rec:
        console.print(markup_line("[dim]{}[/dim]", result.get("reason", "No items available")))
        return

    table = Table(title="Recommended Next Item")
    table.add_column("Field", style="cyan")
    table.add_column("Value")
    table.add_row("ID", literal(rec["id"]))
    table.add_row("Title", literal(rec["title"]))
    table.add_row("Kind", literal(rec.get("kind", "")))
    table.add_row("Priority", literal(rec.get("priority", "")))
    table.add_row("Effort", literal(rec.get("effort", "")))

    wip = result.get("wip_status", {})
    if wip:
        limit_str = str(wip.get("limit", "-"))
        table.add_row("WIP", markup_line("{}/{}", wip.get("current", 0), limit_str))

    console.print(table)


@sw_app.command("review")
def sw_review_cmd(
    item_id: str = typer.Argument(..., help="Backlog item ID"),
    outcome: str = typer.Option(
        ...,
        "--outcome",
        "-o",
        help="Review outcome: approved (moves item to done, closing it) or changes_requested (moves item back to in_progress)",
    ),
    reviewer: str = typer.Option(..., "--reviewer", help="Who is reviewing"),
    feedback: str | None = typer.Option(None, "--feedback", help="Review notes/feedback"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
):
    """Record a review outcome for an item in review status ('approved' closes item as 'done').

    Outcome 'approved' moves the item to 'done' (closing it; do not run
    'sw transition <id> done' afterwards). Outcome 'changes_requested'
    moves the item back to 'in_progress' and requires feedback.
    """
    require_kb(load_config(), kb_name, output_format="rich")
    from .plugin import SoftwareKBPlugin

    plugin = SoftwareKBPlugin()
    args = {
        "item_id": item_id,
        "kb_name": require_entry_kb(
            item_id, kb_name, entry_type="backlog_item", output_format="rich"
        ),
        "outcome": outcome,
        "reviewer": reviewer,
        "feedback": feedback,
    }
    result = _refusal_rendered(lambda: plugin._mcp_review(args), "rich")

    if result.get("reviewed"):
        console.print(markup_line("[green]Reviewed:[/green] {}", item_id))
        console.print(markup_line("  Outcome: [yellow]{}[/yellow]", outcome))
        console.print(
            markup_line("  New status: [yellow]{}[/yellow]", result.get("new_status", ""))
        )
    else:
        console.print(markup_line("[red]Error:[/red] {}", result.get("error", "Unknown error")))
        raise typer.Exit(1)


@sw_app.command("log")
def sw_log_cmd(
    item_id: str = typer.Argument(..., help="Backlog item ID"),
    summary: str = typer.Option(..., "--summary", "-s", help="Session summary"),
    decisions: str | None = typer.Option(None, "--decisions", help="Design choices made"),
    rejected: str | None = typer.Option(None, "--rejected", help="Approaches tried and abandoned"),
    open_questions: str | None = typer.Option(None, "--open-questions", help="Unresolved issues"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
):
    """Log a work session for a backlog item."""
    require_kb(load_config(), kb_name, output_format="rich")
    from .plugin import SoftwareKBPlugin

    plugin = SoftwareKBPlugin()
    result = plugin._mcp_log(
        {
            "item_id": item_id,
            "kb_name": require_entry_kb(
                item_id, kb_name, entry_type="backlog_item", output_format="rich"
            ),
            "summary": summary,
            "decisions": decisions or "",
            "rejected": rejected or "",
            "open_questions": open_questions or "",
        }
    )

    if result.get("created"):
        console.print(markup_line("[green]Logged:[/green] {}", result["id"]))
        console.print(markup_line("  Item: {}", item_id))
        console.print(markup_line("  Date: {}", result.get("date", "")))
        console.print(path_line("  File: ", result.get("filename", ""), path_style="cyan"))
    else:
        console.print(markup_line("[red]Error:[/red] {}", result.get("error", "Unknown error")))
        if result.get("suggestion"):
            console.print(result["suggestion"], markup=False, highlight=False)
        raise typer.Exit(1)


@sw_app.command("components")
def sw_components(
    kind: str | None = typer.Option(None, "--kind", "-t", help="Filter by kind"),
    limit: int | None = typer.Option(
        None, "--limit", min=0, help="Max components to return (default 50, 0 = all)"
    ),
    offset: int = typer.Option(
        0, "--offset", min=0, help="Skip this many components before returning"
    ),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """List component documentation.

    Bounded by default like `sw backlog`: 50 components, with --limit/--offset
    to page and --limit 0 for the full list.
    """
    fmt = _sw_effective_format(fmt, legacy_format)
    from pyrite.storage.database import PyriteDB

    from .plugin import DEFAULT_LIST_LIMIT

    effective_limit = DEFAULT_LIST_LIMIT if limit is None else (None if limit <= 0 else limit)
    config = load_config()
    require_kb(config, kb_name, output_format=fmt)
    db = PyriteDB(config.settings.index_path)

    try:
        rows = _query_entries(db, "component", kb_name)

        if kind:
            rows = [r for r in rows if r["_meta"].get("kind", "") == kind]

        # Bound AFTER filtering (#233), as on every sibling command.
        rows = rows[offset : offset + effective_limit] if effective_limit else rows[offset:]

        if not rows:
            _answer_none(kb_name, fmt, "No components found.", ("component",))
            return

        if fmt == "json":
            _json_output(
                [
                    {
                        "id": r["id"],
                        "title": r["title"],
                        "kind": r["_meta"].get("kind", ""),
                        "path": r["_meta"].get("path", ""),
                        "owner": r["_meta"].get("owner", ""),
                        "kb_name": r.get("kb_name", kb_name or ""),
                    }
                    for r in rows
                ]
            )
            return

        table = Table(title="Components")
        table.add_column("ID", style="cyan", no_wrap=True, overflow="fold")
        table.add_column("Title")
        table.add_column("Kind", style="blue")
        table.add_column("Path", style="dim")
        table.add_column("Owner", style="cyan")

        for row in rows:
            meta = row["_meta"]
            table.add_row(
                literal(row["id"]),
                literal(row["title"]),
                literal(meta.get("kind", "")),
                literal(meta.get("path", "")),
                literal(meta.get("owner", "")),
            )

        console.print(table)
    finally:
        db.close()


@sw_app.command("check-ready")
def sw_check_ready(
    item_id: str = typer.Argument(..., help="Backlog item ID"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """Check Definition of Ready for a backlog item without claiming it."""
    fmt = _sw_effective_format(fmt, legacy_format)
    require_kb(load_config(), kb_name, output_format=fmt)
    from .plugin import SoftwareKBPlugin

    plugin = SoftwareKBPlugin()
    home = require_entry_kb(item_id, kb_name, entry_type="backlog_item", output_format=fmt)
    result = _refusal_rendered(
        lambda: plugin._mcp_check_ready({"item_id": item_id, "kb_name": home}), fmt
    )

    if "error" in result:
        console.print(markup_line("[red]Error:[/red] {}", result["error"]))
        raise typer.Exit(1)

    if fmt == "json":
        _json_output(result)
        return

    ready_str = Text.from_markup(
        "[green]Ready[/green]" if result["ready"] else "[red]Not Ready[/red]"
    )
    console.print(
        markup_line("{}  [cyan]{}[/cyan]  {}", ready_str, result["item_id"], result["title"])
    )

    gate = result.get("gate")
    if gate and gate.get("criteria"):
        for c in gate["criteria"]:
            if c["passed"]:
                if c["type"] in ("judgment", "agent_responsibility"):
                    console.print(
                        markup_line("  [dim]⚑[/dim] {} [dim]({})[/dim]", c["text"], c["type"])
                    )
                else:
                    console.print(markup_line("  [green]✓[/green] {}", c["text"]))
            else:
                msg = c.get("message", "")
                console.print(
                    markup_line("  [red]✗[/red] {}{}", c["text"], f" — {msg}" if msg else "")
                )


@sw_app.command("refine")
def sw_refine_cmd(
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    status: str | None = typer.Option(None, "--status", "-s", help="Filter: proposed or accepted"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """Scan backlog for DoR gaps, sorted by priority."""
    fmt = _sw_effective_format(fmt, legacy_format)
    require_kb(load_config(), kb_name, output_format=fmt)
    from .plugin import SoftwareKBPlugin

    plugin = SoftwareKBPlugin()
    args: dict = {"kb_name": kb_name or ""}
    if status:
        args["status"] = status
    result = _refusal_rendered(lambda: plugin._mcp_refine(args), fmt)

    if fmt == "json":
        _json_output(result)
        return

    summary = result.get("summary", {})
    not_ready = summary.get("not_ready", 0)
    ready = summary.get("ready", 0)

    if not_ready == 0 and ready == 0:
        _answer_none(kb_name, fmt, "No proposed/accepted items found.", ("backlog_item",))
        return

    if not_ready > 0:
        console.print(
            markup_line("[bold]DoR Gaps[/bold] ({} with issues, {} ready)\n", not_ready, ready)
        )
    else:
        console.print(markup_line("[bold green]All {} items ready to claim[/bold green]\n", ready))

    for item in result.get("items", []):
        if item["ready"]:
            continue
        priority = item.get("priority", "medium")
        console.print(
            markup_line(
                "  [yellow]\\[{}][/yellow] [cyan]{}[/cyan]  {}", priority, item["id"], item["title"]
            )
        )
        gate = item.get("gate")
        if gate and gate.get("criteria"):
            for c in gate["criteria"]:
                if c["passed"]:
                    if c["type"] in ("judgment", "agent_responsibility"):
                        console.print(
                            markup_line("    [dim]⚑[/dim] {} [dim]({})[/dim]", c["text"], c["type"])
                        )
                else:
                    msg = c.get("message", "")
                    console.print(
                        markup_line("    [red]✗[/red] {}{}", c["text"], f" — {msg}" if msg else "")
                    )

    if ready > 0:
        console.print(
            markup_line(
                "\n  [green]✓[/green] {} item{} ready to claim", ready, "s" if ready != 1 else ""
            )
        )


@sw_app.command("context-for-item")
def sw_context_for_item(
    item_id: str = typer.Argument(..., help="Backlog item ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        callback=_sw_format_callback,
        help="Output format: json, rich",
    ),
    legacy_format: str | None = SW_LEGACY_FORMAT_SHORT,
):
    """Assemble full context bundle for a backlog item: linked ADRs, components, validations, conventions, reviews, work logs, dependencies."""
    fmt = _sw_effective_format(fmt, legacy_format)
    require_kb(load_config(), kb_name, output_format=fmt)
    from .plugin import SoftwareKBPlugin

    plugin = SoftwareKBPlugin()
    result = _refusal_rendered(
        lambda: plugin._mcp_context_for_item({"item_id": item_id, "kb_name": kb_name}),
        fmt,
    )

    if "error" in result:
        console.print(markup_line("[red]Error:[/red] {}", result["error"]))
        raise typer.Exit(1)

    if fmt == "json":
        print(json.dumps(result, separators=(",", ":"), default=str))
        return

    # Rich output
    item = result.get("item", {})
    console.print(markup_line("\n[bold]{}[/bold]", item.get("title", "")))
    console.print(markup_line("  ID: [cyan]{}[/cyan]", item.get("id", "")))
    console.print(markup_line("  Status: [yellow]{}[/yellow]", item.get("status", "")))
    console.print(markup_line("  Kind: {}", item.get("kind", "")))
    console.print(markup_line("  Priority: [red]{}[/red]", item.get("priority", "")))

    if item.get("body"):
        console.print(markup_line("\n[dim]{}[/dim]", item["body"][:500]))

    # Dependencies
    deps = result.get("dependencies", {})
    if deps.get("is_blocked"):
        console.print("\n[red bold]BLOCKED[/red bold]")
    if deps.get("blocked_by"):
        console.print("\n[bold]Blocked By:[/bold]")
        for d in deps["blocked_by"]:
            status_style = "green" if d.get("status") == "done" else "red"
            console.print(
                markup_line(
                    f"  [{status_style}]{{}}[/] {{}} — {{}}",
                    str(d.get("status", "")),
                    d.get("id", ""),
                    d.get("title", ""),
                )
            )
    if deps.get("blocks"):
        console.print("\n[bold]Blocks:[/bold]")
        for d in deps["blocks"]:
            console.print(
                markup_line("  [cyan]{}[/cyan] — {}", d.get("id", ""), d.get("title", ""))
            )

    # Linked context sections
    _section_labels = [
        ("adrs", "Linked ADRs"),
        ("components", "Linked Components"),
        ("validations", "Validations"),
        ("conventions", "Conventions"),
        ("milestones", "Milestones"),
        ("work_logs", "Work Logs"),
        ("related", "Related"),
    ]
    for key, label in _section_labels:
        items = result.get(key, [])
        if items:
            console.print(markup_line("\n[bold]{}:[/bold]", label))
            for entry in items:
                meta_parts = []
                if entry.get("relation"):
                    meta_parts.append(str(entry["relation"]))
                if entry.get("via"):
                    meta_parts.append(f"via: {entry['via']}")
                suffix = f" ({', '.join(meta_parts)})" if meta_parts else ""
                console.print(
                    markup_line(
                        "  [cyan]{}[/cyan] {}{}",
                        entry.get("id", ""),
                        entry.get("title", ""),
                        suffix,
                    )
                )
                if key == "work_logs":
                    for wl_key, wl_label in (
                        ("date", "Date"),
                        ("decisions", "Decisions"),
                        ("rejected", "Rejected"),
                        ("open_questions", "Open questions"),
                    ):
                        if entry.get(wl_key):
                            console.print(markup_line("    {}: {}", wl_label, str(entry[wl_key])))
                if entry.get("body_preview"):
                    if entry.get("body_truncated"):
                        console.print(
                            markup_line(
                                "    [dim]{}... ({} chars)[/dim]",
                                entry["body_preview"],
                                entry.get("body_length", len(entry["body_preview"])),
                            )
                        )
                    else:
                        console.print(markup_line("    [dim]{}[/dim]", entry["body_preview"]))

    # Reviews
    reviews = result.get("reviews", [])
    if reviews:
        console.print("\n[bold]Reviews:[/bold]")
        for r in reviews:
            result_style = "green" if r.get("result") == "approved" else "yellow"
            console.print(
                markup_line(
                    f"  [{result_style}]{{}}[/] by {{}} [dim]{{}}[/dim]",
                    r.get("result", ""),
                    r.get("reviewer", ""),
                    r.get("created_at", ""),
                )
            )
            if r.get("details"):
                console.print(markup_line("    {}", r["details"]))
