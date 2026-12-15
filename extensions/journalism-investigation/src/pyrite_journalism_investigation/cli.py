"""Journalism Investigation CLI commands."""

from __future__ import annotations

import json as json_mod
from typing import TYPE_CHECKING

import typer
from rich.table import Table
from rich.text import Text

from pyrite.cli.context import require_kb
from pyrite.cli.output import (
    cli_console,
    emit,
    literal,
    markup_line,
    output_format_choice,
    path_line,
)
from pyrite.cli.search_commands import _iso_date
from pyrite.config import load_config
from pyrite.exceptions import QueryTooLongError

from .plugin import _EXPERIMENTAL_NOTICE, JournalismInvestigationPlugin

if TYPE_CHECKING:
    from pyrite.storage.database import PyriteDB

_MONEY_FLOW_DIRECTIONS = ("outbound", "inbound", "both")


def _validate_direction(value: str) -> str:
    if value in _MONEY_FLOW_DIRECTIONS:
        return value
    raise typer.BadParameter(
        f"unknown direction {value!r}; choose one of: {', '.join(_MONEY_FLOW_DIRECTIONS)}"
    )


def _optional_iso_date(value: str) -> str:
    """Callback for ``--from``/``--to``: the core ``YYYY-MM-DD`` check
    (#2019), with this extension's default (``""``, no bound) kept legal
    (#2102). The index filters dates as text, so any other string filtered
    as text and answered wrongly with exit 0; refused here, before the
    query runs."""
    if value == "":
        return value
    return _iso_date(value)


investigation_app = typer.Typer(help=f"{_EXPERIMENTAL_NOTICE}\n\nJournalism investigation commands")
console = cli_console()


def _emit_json_result(result: dict) -> None:
    """Render a result and preserve the failure exit status."""
    typer.echo(json_mod.dumps(result, indent=2))
    if "error" in result:
        raise typer.Exit(1)


def _get_plugin_with_db(*kbs: object, output_format: str = "rich"):
    """Create a plugin instance with DB context for CLI usage.

    Every KB the command named (``kbs``) is resolved first (#952, #924),
    and a refusal is rendered in ``output_format``."""
    from pyrite.storage.database import PyriteDB

    config = load_config()
    db = PyriteDB(config.settings.index_path)
    try:
        for kb in kbs:
            require_kb(config, kb, db=db, output_format=output_format)
    except BaseException:
        db.close()
        raise
    plugin = JournalismInvestigationPlugin()
    # Set minimal context so _get_db() returns the injected DB
    from dataclasses import dataclass

    @dataclass
    class _CLIContext:
        db: PyriteDB
        config: object = None

    plugin.set_context(_CLIContext(db=db, config=config))
    return plugin, db


@investigation_app.command("timeline")
def timeline(
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    from_date: str = typer.Option(
        "", "--from", callback=_optional_iso_date, help="Start date (YYYY-MM-DD)"
    ),
    to_date: str = typer.Option(
        "", "--to", callback=_optional_iso_date, help="End date (YYYY-MM-DD)"
    ),
    actor: str = typer.Option("", "--actor", help="Filter by actor name"),
    event_type: str = typer.Option(
        "", "--type", help="Filter by type: investigation_event, transaction, legal_action"
    ),
    min_importance: int = typer.Option(
        0, "--min-importance", min=0, max=10, help="Minimum importance (1-10)"
    ),
    limit: int = typer.Option(50, "--limit", min=1, help="Max results"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Query investigation events by date range, actor, and type."""
    plugin, db = _get_plugin_with_db(kb_name, output_format="json" if output_json else "rich")
    try:
        args = {"kb_name": kb_name, "limit": limit}
        if from_date:
            args["from_date"] = from_date
        if to_date:
            args["to_date"] = to_date
        if actor:
            args["actor"] = actor
        if event_type:
            args["event_type"] = event_type
        if min_importance:
            args["min_importance"] = min_importance

        result = plugin._mcp_timeline(args)

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            return

        if not result["events"]:
            console.print("[dim]No events found.[/dim]")
            return

        table = Table(title=f"Timeline ({result['count']} events)")
        table.add_column("Date", style="cyan")
        table.add_column("Type", style="green")
        table.add_column("Title")
        table.add_column("Imp", justify="right")
        table.add_column("Actors", style="dim")

        for e in result["events"]:
            table.add_row(
                literal(e.get("date", "")),
                literal(e.get("type", "")),
                literal(e.get("title", "")),
                literal(str(e.get("importance", ""))),
                literal(", ".join(e.get("actors", []))),
            )
        console.print(table)
    finally:
        db.close()


@investigation_app.command("entities")
def entities(
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    entity_type: str = typer.Option(
        "", "--type", help="Filter by type: person, organization, asset, account"
    ),
    jurisdiction: str = typer.Option("", "--jurisdiction", help="Filter by jurisdiction"),
    min_importance: int = typer.Option(
        0, "--min-importance", min=0, max=10, help="Minimum importance (1-10)"
    ),
    limit: int = typer.Option(50, "--limit", min=1, help="Max results"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Query investigation entities by type, importance, and jurisdiction."""
    plugin, db = _get_plugin_with_db(kb_name, output_format="json" if output_json else "rich")
    try:
        args = {"kb_name": kb_name, "limit": limit}
        if entity_type:
            args["entity_type"] = entity_type
        if jurisdiction:
            args["jurisdiction"] = jurisdiction
        if min_importance:
            args["min_importance"] = min_importance

        result = plugin._mcp_entities(args)

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            return

        if not result["entities"]:
            console.print("[dim]No entities found.[/dim]")
            return

        table = Table(title=f"Entities ({result['count']})")
        table.add_column("ID", style="cyan")
        table.add_column("Type", style="green")
        table.add_column("Title")
        table.add_column("Imp", justify="right")

        for e in result["entities"]:
            table.add_row(
                literal(e["id"]),
                literal(e["type"]),
                literal(e["title"]),
                literal(str(e["importance"])),
            )
        console.print(table)
    finally:
        db.close()


@investigation_app.command("sources")
def sources(
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    reliability: str = typer.Option("", "--reliability", help="Filter: high, medium, low, unknown"),
    classification: str = typer.Option(
        "", "--classification", help="Filter: public, leaked, foia, etc."
    ),
    from_date: str = typer.Option(
        "", "--from", callback=_optional_iso_date, help="Start date (YYYY-MM-DD)"
    ),
    to_date: str = typer.Option(
        "", "--to", callback=_optional_iso_date, help="End date (YYYY-MM-DD)"
    ),
    limit: int = typer.Option(50, "--limit", min=1, help="Max results"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Query source documents by reliability and classification."""
    plugin, db = _get_plugin_with_db(kb_name, output_format="json" if output_json else "rich")
    try:
        args = {"kb_name": kb_name, "limit": limit}
        if reliability:
            args["reliability"] = reliability
        if classification:
            args["classification"] = classification
        if from_date:
            args["from_date"] = from_date
        if to_date:
            args["to_date"] = to_date

        result = plugin._mcp_sources(args)

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            return

        if not result["sources"]:
            console.print("[dim]No sources found.[/dim]")
            return

        table = Table(title=f"Sources ({result['count']})")
        table.add_column("ID", style="cyan")
        table.add_column("Reliability", style="green")
        table.add_column("Classification")
        table.add_column("Title")
        table.add_column("Date", style="dim")

        for s in result["sources"]:
            table.add_row(
                literal(s["id"]),
                literal(s["reliability"]),
                literal(s.get("classification", "")),
                literal(s["title"]),
                literal(s.get("date", "")),
            )
        console.print(table)
    finally:
        db.close()


@investigation_app.command("claims")
def claims(
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    status: str = typer.Option(
        "",
        "--status",
        help="Filter: unverified, partially_verified, corroborated, disputed, retracted",
    ),
    confidence: str = typer.Option("", "--confidence", help="Filter: high, medium, low"),
    min_importance: int = typer.Option(
        0, "--min-importance", min=0, max=10, help="Minimum importance (1-10)"
    ),
    limit: int = typer.Option(50, "--limit", min=1, help="Max results"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Query claims by status and confidence level."""
    plugin, db = _get_plugin_with_db(kb_name, output_format="json" if output_json else "rich")
    try:
        args = {"kb_name": kb_name, "limit": limit}
        if status:
            args["claim_status"] = status
        if confidence:
            args["confidence"] = confidence
        if min_importance:
            args["min_importance"] = min_importance

        result = plugin._mcp_claims(args)

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            return

        if not result["claims"]:
            console.print("[dim]No claims found.[/dim]")
            return

        table = Table(title=f"Claims ({result['count']})")
        table.add_column("ID", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Confidence")
        table.add_column("Title")
        table.add_column("Evidence", justify="right")
        table.add_column("Imp", justify="right")

        for c in result["claims"]:
            table.add_row(
                literal(c["id"]),
                literal(c["claim_status"]),
                literal(c["confidence"]),
                literal(c["title"]),
                literal(str(c["evidence_count"])),
                literal(str(c["importance"])),
            )
        console.print(table)
    finally:
        db.close()


@investigation_app.command("network")
def network(
    entry_id: str = typer.Argument(..., help="Entry ID to get network for"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Get the connection network for an entity."""
    plugin, db = _get_plugin_with_db(kb_name, output_format="json" if output_json else "rich")
    try:
        result = plugin._mcp_network({"entry_id": entry_id, "kb_name": kb_name})

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            if "error" in result:
                raise typer.Exit(1)  # the answer is an error: say so in the exit (#526)
            return

        if "error" in result:
            console.print(markup_line("[red]Error:[/red] {}", result["error"]))
            raise typer.Exit(1)

        console.print(markup_line("[bold]{}[/bold] ({})", result["center"]["title"], entry_id))
        console.print()

        if result["outlinks"]:
            console.print("[green]Outlinks:[/green]")
            for link in result["outlinks"]:
                console.print(markup_line("  → {}", link))
        else:
            console.print("[dim]No outlinks[/dim]")

        if result["backlinks"]:
            console.print("[green]Backlinks:[/green]")
            for link in result["backlinks"]:
                console.print(markup_line("  ← {}", link))
        else:
            console.print("[dim]No backlinks[/dim]")
    finally:
        db.close()


@investigation_app.command("evidence-chain")
def evidence_chain(
    claim_id: str = typer.Argument(..., help="Claim entry ID to trace"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Trace the evidence chain for a claim."""
    plugin, db = _get_plugin_with_db(kb_name, output_format="json" if output_json else "rich")
    try:
        result = plugin._mcp_evidence_chain({"claim_id": claim_id, "kb_name": kb_name})

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            if "error" in result:
                raise typer.Exit(1)  # the answer is an error: say so in the exit (#526)
            return

        if "error" in result:
            console.print(markup_line("[red]Error:[/red] {}", result["error"]))
            raise typer.Exit(1)

        claim = result["claim"]
        console.print(markup_line("[bold]Claim:[/bold] {}", claim["title"]))
        console.print(markup_line("  Assertion: {}", claim["assertion"]))
        console.print(
            markup_line("  Status: {}  Confidence: {}", claim["claim_status"], claim["confidence"])
        )
        console.print()

        if result["evidence_chain"]:
            console.print("[green]Evidence Chain:[/green]")
            for ev in result["evidence_chain"]:
                if ev.get("status") == "missing":
                    console.print(markup_line("  [red]✗[/red] {} — missing", ev["evidence_id"]))
                else:
                    source = ev.get("source_document")
                    source_info = (
                        markup_line(" → {} ({})", source["title"], source["reliability"])
                        if source
                        else Text.from_markup(" → [dim]no source[/dim]")
                    )
                    console.print(
                        markup_line("  ✓ {} ({}){}", ev["title"], ev["evidence_type"], source_info)
                    )

        if result["gaps"]:
            console.print()
            console.print("[yellow]Gaps:[/yellow]")
            for gap in result["gaps"]:
                console.print(markup_line("  ⚠ {}", gap))
    finally:
        db.close()


@investigation_app.command("qa")
def qa_report(
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    stale_days: int = typer.Option(
        30, "--stale-days", min=0, help="Days before unverified claims are stale"
    ),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Show investigation quality metrics and warnings."""
    from pyrite.storage.database import PyriteDB

    from .qa import compute_qa_metrics

    config = load_config()

    require_kb(config, kb_name, output_format="json" if output_json else "rich")
    db = PyriteDB(config.settings.index_path)
    try:
        result = compute_qa_metrics(db, kb_name, stale_days=stale_days)

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            return

        score = result["quality_score"]
        score_color = "green" if score >= 70 else "yellow" if score >= 40 else "red"
        console.print(
            markup_line(
                f"[bold]Investigation Quality Score: [{score_color}]{{}}/100[/{score_color}][/bold]",
                score,
            )
        )
        console.print()

        # Source tiers
        tiers = result["source_tiers"]
        console.print("[bold]Source Reliability:[/bold]")
        table = Table(show_header=True)
        table.add_column("Tier")
        table.add_column("Count", justify="right")
        for tier in ("high", "medium", "low", "unknown"):
            table.add_row(literal(tier), literal(str(tiers[tier])))
        table.add_row("[bold]Total[/bold]", markup_line("[bold]{}[/bold]", tiers["total"]))
        console.print(table)
        console.print(markup_line("  High-reliability: {}%", tiers["high_pct"]))
        console.print()

        # Claims
        claims = result["claims"]
        console.print("[bold]Claims:[/bold]")
        console.print(markup_line("  Total: {}", claims["total"]))
        console.print(
            markup_line(
                "  With evidence: {} ({}%)",
                claims["total"] - claims["orphans"],
                claims["coverage_pct"],
            )
        )
        console.print(markup_line("  Orphans (no evidence): {}", claims["orphans"]))
        console.print(markup_line("  Disputed/retracted: {}%", claims["disputed_ratio"]))
        console.print(
            markup_line(
                "  Unverified, not updated in {} days: {}", stale_days, claims["stale_unverified"]
            )
        )
        console.print()

        if claims["confidence"]:
            console.print("[bold]Confidence Distribution:[/bold]")
            for level in ("high", "medium", "low"):
                count = claims["confidence"].get(level, 0)
                console.print(markup_line("  {}: {}", level, count))
            console.print()

        # Warnings
        if result["warnings"]:
            console.print("[bold yellow]Warnings:[/bold yellow]")
            for w in result["warnings"]:
                console.print(markup_line("  ⚠ {}", w))
        else:
            console.print("[green]No warnings.[/green]")
    finally:
        db.close()


@investigation_app.command("search")
def search_all(
    query: str = typer.Argument(..., help="Search query"),
    kb_names: list[str] = typer.Option(
        [], "--kb", "-k", help="KB names to search (repeat for multiple; omit for all)"
    ),
    correlate: bool = typer.Option(
        False, "--correlate", "-c", help="Correlate results by entity identity across KBs"
    ),
    entry_type: str = typer.Option("", "--type", help="Filter by entry type"),
    limit: int = typer.Option(50, "--limit", min=1, help="Max results"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Search across all KBs with optional entity correlation."""
    from pyrite.storage.database import PyriteDB

    from .cross_kb_search import correlate_results, cross_kb_search

    config = load_config()
    db = PyriteDB(config.settings.index_path)
    try:
        # Every KB named is resolved before the search runs (#952, #924): an
        # unknown KB or a shortname is refused, never an empty result.
        for kb in kb_names:
            require_kb(config, kb, db=db, output_format="json" if output_json else "rich")
        try:
            result = cross_kb_search(
                db,
                query,
                kb_names=kb_names if kb_names else None,
                entry_type=entry_type if entry_type else None,
                limit=limit,
            )
        except QueryTooLongError as e:
            from pyrite.utils.errors import cli_error

            cli_error(
                str(e),
                "json" if output_json else "rich",
                error_code=e.error_code,
                suggestion="shorten the query",
                retryable=False,
            )

        if correlate:
            # Flatten and correlate
            flat = [r for g in result["groups"] for r in g["results"]]
            correlated = correlate_results(flat)
            if output_json:
                typer.echo(json_mod.dumps({"query": query, "correlated": correlated}, indent=2))
                return

            if not correlated:
                console.print("[dim]No results found.[/dim]")
                return

            console.print(
                markup_line(
                    "[bold]Cross-KB Entity Correlation ({} entities)[/bold]", len(correlated)
                )
            )
            console.print()
            for group in correlated:
                kb_label = (
                    markup_line("[green]{} KBs[/green]", group["kb_count"])
                    if group["kb_count"] > 1
                    else "1 KB"
                )
                console.print(
                    markup_line(
                        "  [bold]{}[/bold]  ({}, importance: {})",
                        group["title"],
                        kb_label,
                        group["max_importance"],
                    )
                )
                for app in group["appearances"]:
                    console.print(
                        markup_line(
                            "    - {}: {} ({})", app["kb_name"], app["id"], app["entry_type"]
                        )
                    )
                console.print()
            return

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            return

        if result["total_count"] == 0:
            console.print("[dim]No results found.[/dim]")
            return

        console.print(
            markup_line(
                '[bold]Cross-KB Search: "{}" ({} results)[/bold]', query, result["total_count"]
            )
        )
        console.print()
        for group in result["groups"]:
            console.print(
                markup_line("[green]{}[/green] ({} results)", group["kb_name"], group["count"])
            )
            table = Table(show_header=True)
            table.add_column("ID", style="cyan")
            table.add_column("Type", style="dim")
            table.add_column("Title")
            table.add_column("Imp", justify="right")
            for r in group["results"]:
                table.add_row(
                    literal(r.get("id", "")),
                    literal(r.get("entry_type", "")),
                    literal(r.get("title", "")),
                    literal(str(r.get("importance", ""))),
                )
            console.print(table)
            console.print()
    finally:
        db.close()


@investigation_app.command("start")
def start_investigation(
    title: str = typer.Option(..., "--title", help="Investigation title"),
    scope: str = typer.Option("", "--scope", help="Investigation scope/description"),
    questions: list[str] = typer.Option(
        [], "--question", "-q", help="Key questions (repeat for multiple)"
    ),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Create a new investigation with guided setup."""
    from pyrite.storage.database import PyriteDB

    from .investigation_setup import create_investigation

    config = load_config()

    require_kb(config, kb_name, output_format="json" if output_json else "rich")
    db = PyriteDB(config.settings.index_path)
    try:
        from pyrite.exceptions import KBReadOnlyError
        from pyrite.services.kb_service import KBService

        try:
            result = create_investigation(
                KBService(config, db),
                kb_name=kb_name,
                title=title,
                scope=scope,
                key_questions=questions if questions else None,
            )
        except KBReadOnlyError as e:
            from pyrite.utils.errors import cli_error_from

            cli_error_from(e, "json" if output_json else "rich")

        if output_json:
            _emit_json_result(result)
            return

        if "error" in result:
            console.print(markup_line("[red]Error:[/red] {}", result["error"]))
            raise typer.Exit(1)

        console.print(markup_line("[green]Created investigation:[/green] {}", result["created"]))
        console.print(markup_line("  Title: {}", result["title"]))
        if result.get("entities_created"):
            console.print(markup_line("  Initial entities: {}", len(result["entities_created"])))
            for ent in result["entities_created"]:
                console.print(markup_line("    - {} ({})", ent["title"], ent["type"]))
    finally:
        db.close()


@investigation_app.command("status")
def investigation_status(
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Show investigation status — entity/event/claim counts and unverified claims."""
    from pyrite.storage.database import PyriteDB

    from .investigation_setup import build_investigation_status

    config = load_config()

    require_kb(config, kb_name, output_format="json" if output_json else "rich")
    db = PyriteDB(config.settings.index_path)
    try:
        result = build_investigation_status(db, kb_name)

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            return

        console.print(markup_line("[bold]Investigation Status: {}[/bold]", kb_name))
        console.print()
        console.print(markup_line("  Entities: {}", result["entity_count"]))
        console.print(markup_line("  Events:   {}", result["event_count"]))
        console.print(markup_line("  Claims:   {}", result["claim_count"]))
        console.print(markup_line("  Sources:  {}", result["source_count"]))
        console.print()

        if result["claim_breakdown"]:
            console.print("[bold]Claim Breakdown:[/bold]")
            for status, count in sorted(result["claim_breakdown"].items()):
                console.print(markup_line("  {}: {}", status, count))
            console.print()

        if result["unverified_claims"]:
            console.print("[yellow]Unverified Claims Needing Attention:[/yellow]")
            for c in result["unverified_claims"]:
                console.print(markup_line("  - {} (importance: {})", c["title"], c["importance"]))
        else:
            console.print("[green]No unverified claims.[/green]")
    finally:
        db.close()


@investigation_app.command("ownership")
def ownership_chain(
    entity_id: str = typer.Argument(..., help="Entity entry ID to trace ownership for"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    depth: int = typer.Option(5, "--depth", min=1, help="Maximum chain depth (default 5)"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Trace ownership chains to find beneficial owners and shell companies."""
    from pyrite.storage.database import PyriteDB

    from .ownership import trace_ownership_chain

    config = load_config()

    require_kb(config, kb_name, output_format="json" if output_json else "rich")
    db = PyriteDB(config.settings.index_path)
    try:
        result = trace_ownership_chain(db, kb_name, entity_id, max_depth=depth)

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            return

        entity = result["entity"]
        console.print(
            markup_line("[bold]Ownership Analysis: {}[/bold] ({})", entity["title"], entity["id"])
        )
        console.print()

        if not result["chains"]:
            console.print("[dim]No ownership chains found.[/dim]")
            return

        console.print(markup_line("[green]Ownership Chains ({}):[/green]", len(result["chains"])))
        for i, chain in enumerate(result["chains"], 1):
            path_str = " -> ".join(
                f"{n['title']} ({n['percentage']}%)" for n in reversed(chain["path"])
            )
            # Keep the entity-title chain literal, just like a filesystem path.
            console.print(
                path_line(
                    markup_line("  {}. ", i), path_str, markup_line(" -> {}", entity["title"])
                )
            )
            console.print(
                markup_line(
                    "     Effective ownership: {}%", format(chain["effective_percentage"], ".1f")
                )
            )
        console.print()

        if result["beneficial_owners"]:
            console.print("[green]Beneficial Owners:[/green]")
            for bo in result["beneficial_owners"]:
                console.print(markup_line("  - {} ({})", bo["title"], bo["id"]))
            console.print()

        if result["shell_indicators"]:
            console.print("[yellow]Shell Company Indicators:[/yellow]")
            for s in result["shell_indicators"]:
                console.print(markup_line("  ! {} ({})", s["title"], s["id"]))
    finally:
        db.close()


@investigation_app.command("money-flow")
def money_flow(
    entity_id: str = typer.Argument(..., help="Entity ID to trace money flows for"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    direction: str = typer.Option(
        "both",
        "--direction",
        "-d",
        callback=_validate_direction,
        help="Flow direction: outbound, inbound, or both",
    ),
    hops: int = typer.Option(3, "--hops", min=1, help="Max transaction hops to follow"),
    from_date: str = typer.Option(
        "", "--from", callback=_optional_iso_date, help="Start date (YYYY-MM-DD)"
    ),
    to_date: str = typer.Option(
        "", "--to", callback=_optional_iso_date, help="End date (YYYY-MM-DD)"
    ),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Trace money flows for an entity through transaction chains."""
    from pyrite.storage.database import PyriteDB

    from .money_flow import aggregate_flows, trace_money_flow

    config = load_config()

    require_kb(config, kb_name, output_format="json" if output_json else "rich")
    db = PyriteDB(config.settings.index_path)
    try:
        result = trace_money_flow(
            db,
            kb_name,
            entity_id,
            direction=direction,
            max_hops=hops,
            from_date=from_date,
            to_date=to_date,
        )

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            return

        entity = result["entity"]
        console.print(
            markup_line("[bold]Money Flow: {}[/bold] ({})", entity["title"], entity["id"])
        )
        console.print(markup_line("  Direction: {}", result["direction"]))
        console.print()

        if not result["flows"] and not result["circular_flows"]:
            console.print("[dim]No money flows found.[/dim]")
            return

        if result["flows"]:
            table = Table(title=f"Flow Paths ({len(result['flows'])})")
            table.add_column("#", justify="right", style="dim")
            table.add_column("Path", style="cyan")
            table.add_column("Total", justify="right", style="green")

            for i, flow in enumerate(result["flows"], 1):
                path_parts = []
                for step in flow["path"]:
                    amt = step.get("amount", "?")
                    path_parts.append(f"{step['title']} ({amt})")
                table.add_row(
                    literal(str(i)), literal(" → ".join(path_parts)), literal(flow["total_amount"])
                )
            console.print(table)

        if result["circular_flows"]:
            console.print()
            console.print("[red bold]Circular Flows Detected:[/red bold]")
            for i, flow in enumerate(result["circular_flows"], 1):
                path_parts = []
                for step in flow["path"]:
                    amt = step.get("amount", "?")
                    path_parts.append(f"{step['title']} ({amt})")
                console.print(
                    markup_line(
                        "  {}. {} → [red]BACK TO {}[/red]",
                        i,
                        " → ".join(path_parts),
                        entity["title"],
                    )
                )

        # Also show aggregate summary
        console.print()
        agg = aggregate_flows(db, kb_name, entity_id, from_date=from_date, to_date=to_date)
        if agg["inflows"] or agg["outflows"]:
            console.print("[bold]Aggregate Summary:[/bold]")
            if agg["outflows"]:
                console.print("  [red]Outflows:[/red]")
                for o in agg["outflows"]:
                    console.print(
                        markup_line(
                            "    → {}: {} ({} txn(s))",
                            o["counterparty"]["title"],
                            o["total"],
                            o["count"],
                        )
                    )
            if agg["inflows"]:
                console.print("  [green]Inflows:[/green]")
                for i in agg["inflows"]:
                    console.print(
                        markup_line(
                            "    ← {}: {} ({} txn(s))",
                            i["counterparty"]["title"],
                            i["total"],
                            i["count"],
                        )
                    )
            console.print(markup_line("  Net flow: {}", agg["net_flow"]))
    finally:
        db.close()


@investigation_app.command("export")
def export_pack(
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    fmt: str = typer.Option(
        "json",
        "--format",
        "-f",
        callback=output_format_choice("json", "markdown"),
        help="Export format: json or markdown",
    ),
    output: str = typer.Option("", "--output", "-o", help="Output file path (default: stdout)"),
    redact_sources: bool = typer.Option(
        False, "--redact-sources", help="Redact source URLs and titles"
    ),
    min_importance: int = typer.Option(
        0, "--min-importance", min=0, max=10, help="Minimum importance filter (1-10)"
    ),
):
    """Export investigation as a self-contained pack."""
    from pyrite.storage.database import PyriteDB

    from .export import build_investigation_pack, export_as_json, export_as_markdown

    config = load_config()

    require_kb(config, kb_name, output_format=fmt)
    db = PyriteDB(config.settings.index_path)
    try:
        pack = build_investigation_pack(
            db,
            kb_name,
            redact_sources=redact_sources,
            min_importance=min_importance,
        )

        if fmt == "markdown":
            content = export_as_markdown(pack)
        else:
            # On stdout, json escapes every control character (DEL and C1
            # among them) as every other `--format json` output does: the same
            # document, nothing a terminal acts on. The -o file is unchanged.
            content = export_as_json(pack, ascii_only=not output)

        if output:
            with open(output, "w") as f:
                f.write(content)
            console.print(path_line("Exported to ", output, style="green"))
        else:
            # A pre-formatted document: json as written, markdown inert.
            emit(content, fmt)
    finally:
        db.close()


@investigation_app.command("bulk-edges")
def bulk_edges(
    file: str = typer.Option("", "--file", "-f", help="JSON or YAML file with edge definitions"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview without creating"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Create multiple connection edges from JSON/YAML input."""
    import sys

    from pyrite.cli.context import input_file_or_exit
    from pyrite.storage.database import PyriteDB
    from pyrite.utils.errors import cli_error

    from .bulk import create_edge_batch

    if file:
        input_file_or_exit(file, "Edge file", "json" if output_json else "rich")
    config = load_config()
    require_kb(config, kb_name, output_format="json" if output_json else "rich")
    db = PyriteDB(config.settings.index_path)
    try:
        # Load edges from file or stdin
        if file:
            with open(file) as f:
                raw = f.read()
        else:
            raw = sys.stdin.read()

        # Parse as JSON first, fall back to YAML
        try:
            data = json_mod.loads(raw)
        except json_mod.JSONDecodeError:
            import yaml

            from pyrite.exceptions import YamlLimitError
            from pyrite.utils.yaml import safe_load_bounded

            try:
                data = safe_load_bounded(raw)
            except (yaml.YAMLError, YamlLimitError, RecursionError, ValueError):
                cli_error(
                    "Could not parse input as JSON or YAML",
                    "json" if output_json else "rich",
                    error_code="VALIDATION_FAILED",
                    suggestion='a JSON or YAML list of edges, or {"edges": [...]}',
                )

        # Accept either a list of edges or {"edges": [...]}
        if isinstance(data, dict) and "edges" in data:
            edges = data["edges"]
        elif isinstance(data, list):
            edges = data
        else:
            cli_error(
                'Input must be a list of edges or {"edges": [...]}',
                "json" if output_json else "rich",
                error_code="VALIDATION_FAILED",
                suggestion='a JSON or YAML list of edges, or {"edges": [...]}',
            )

        from pyrite.exceptions import KBNotFoundError, KBReadOnlyError
        from pyrite.services.kb_service import KBService

        try:
            result = create_edge_batch(KBService(config, db), kb_name, edges, dry_run=dry_run)
        except (KBNotFoundError, KBReadOnlyError) as e:
            from pyrite.utils.errors import cli_error_from

            cli_error_from(e, "json" if output_json else "rich")

        from pyrite.utils.errors import exit_unless_whole

        # A dry run that would refuse exits as the real run would (#526).
        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            exit_unless_whole(result["errors"], result["created"] + result["skipped"])
            return

        if dry_run:
            console.print("[bold]Dry run — no entries created[/bold]")

        console.print(
            markup_line(
                "  Created: {}  Skipped: {}  Errors: {}",
                result["created"],
                result["skipped"],
                result["errors"],
            )
        )

        if result["entries"]:
            table = Table(title="Edge Results")
            table.add_column("ID", style="cyan")
            table.add_column("Type", style="green")
            table.add_column("Title")
            table.add_column("Status")

            for e in result["entries"]:
                status_style = {
                    "created": "green",
                    "skipped": "yellow",
                    "error": "red",
                    "would_create": "dim",
                }.get(e["status"], "")
                table.add_row(
                    literal(e.get("id") or "-"),
                    literal(e.get("type", "")),
                    literal(e.get("title") or "-"),
                    markup_line(f"[{status_style}]{{}}[/{status_style}]", e["status"]),
                )
            console.print(table)
        exit_unless_whole(result["errors"], result["created"] + result["skipped"])
    finally:
        db.close()


@investigation_app.command("ftm-import")
def ftm_import(
    file: str = typer.Option(
        ..., "--file", "-f", help="Path to FtM JSON file (one entity per line, or JSON array)"
    ),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview without importing"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Import FollowTheMoney (FtM) entities from a JSON file."""
    from pyrite.cli.context import input_file_or_exit
    from pyrite.storage.database import PyriteDB
    from pyrite.utils.errors import cli_error

    from .ftm import import_ftm

    input_file_or_exit(file, "FtM file", "json" if output_json else "rich")
    config = load_config()
    require_kb(config, kb_name, output_format="json" if output_json else "rich")
    db = PyriteDB(config.settings.index_path)
    try:
        # Read and parse file
        with open(file) as f:
            raw = f.read().strip()

        # Support JSON array or newline-delimited JSON
        try:
            data = json_mod.loads(raw)
            if isinstance(data, dict):
                entities = [data]
            elif isinstance(data, list):
                entities = data
            else:
                cli_error(
                    "File must contain a JSON array or object",
                    "json" if output_json else "rich",
                    error_code="VALIDATION_FAILED",
                    suggestion="a JSON array of FtM entities, one JSON entity per line, or one entity object",
                )
        except json_mod.JSONDecodeError:
            # Try newline-delimited JSON
            entities = []
            for line in raw.split("\n"):
                line = line.strip()
                if line:
                    try:
                        entities.append(json_mod.loads(line))
                    except json_mod.JSONDecodeError:
                        cli_error(
                            f"Could not parse line as JSON: {line[:80]}...",
                            "json" if output_json else "rich",
                            error_code="VALIDATION_FAILED",
                            suggestion="a JSON array of FtM entities, or one JSON entity per line",
                        )

        from pyrite.exceptions import KBNotFoundError, KBReadOnlyError
        from pyrite.services.kb_service import KBService

        try:
            result = import_ftm(KBService(config, db), kb_name, entities, dry_run=dry_run)
        except (KBNotFoundError, KBReadOnlyError) as e:
            from pyrite.utils.errors import cli_error_from

            cli_error_from(e, "json" if output_json else "rich")

        from pyrite.utils.errors import exit_unless_whole

        if output_json:
            typer.echo(json_mod.dumps(result, indent=2))
            exit_unless_whole(result["errors"], result["imported"] + result["skipped"])
            return

        if dry_run:
            console.print("[bold]Dry run — no entries imported[/bold]")

        console.print(
            markup_line(
                "  Imported: {}  Skipped: {}  Unmapped: {}  Errors: {}",
                result["imported"],
                result["skipped"],
                result["unmapped"],
                result["errors"],
            )
        )

        if result["unmapped_schemas"]:
            console.print(
                markup_line("  Unmapped schemas: {}", ", ".join(result["unmapped_schemas"]))
            )

        if result["entries"]:
            table = Table(title="Import Results")
            table.add_column("ID", style="cyan")
            table.add_column("Type", style="green")
            table.add_column("Title")
            table.add_column("Status")

            for e in result["entries"]:
                status_style = {
                    "imported": "green",
                    "skipped": "yellow",
                    "error": "red",
                    "would_import": "dim",
                }.get(e["status"], "")
                table.add_row(
                    literal(e.get("id", "")),
                    literal(e.get("type", "")),
                    literal(e.get("title", "")),
                    markup_line(f"[{status_style}]{{}}[/{status_style}]", e["status"]),
                )
            console.print(table)
        exit_unless_whole(result["errors"], result["imported"] + result["skipped"])
    finally:
        db.close()


@investigation_app.command("ftm-export")
def ftm_export(
    output: str = typer.Option("", "--output", "-o", help="Output file path (default: stdout)"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    types: list[str] = typer.Option(
        [], "--types", "-t", help="Entry types to export (repeat for multiple; omit for all)"
    ),
    output_json: bool = typer.Option(
        False, "--json", help="Output as JSON (always JSON, this flag is for consistency)"
    ),
):
    """Export KB entries as FollowTheMoney (FtM) JSON."""
    import sys

    from pyrite.storage.database import PyriteDB

    from .ftm import export_ftm

    config = load_config()

    require_kb(config, kb_name, output_format="json" if output_json else "rich")
    db = PyriteDB(config.settings.index_path)
    try:
        entry_types = types if types else None
        result = export_ftm(db, kb_name, entry_types=entry_types)

        json_output = json_mod.dumps(result, indent=2)

        if output:
            with open(output, "w") as f:
                f.write(json_output)
                f.write("\n")
            console.print(
                path_line(
                    markup_line("Exported {} entities to ", len(result)), output, style="green"
                )
            )
        else:
            sys.stdout.write(json_output)
            sys.stdout.write("\n")
    finally:
        db.close()


@investigation_app.command("promote-claim")
def promote_claim(
    claim_id: str = typer.Argument(..., help="Claim entry ID to promote"),
    edge_type: str = typer.Option(
        ..., "--edge-type", help="Edge type: ownership, membership, funding"
    ),
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB name"),
    owner: str = typer.Option("", "--owner", help="ownership: the owning entity"),
    asset: str = typer.Option("", "--asset", help="ownership: the owned asset"),
    funder: str = typer.Option("", "--funder", help="funding: the funding entity"),
    recipient: str = typer.Option("", "--recipient", help="funding: the recipient entity"),
    person: str = typer.Option("", "--person", help="membership: the member"),
    organization: str = typer.Option("", "--organization", help="membership: the organization"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview without creating"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Promote a corroborated claim to an edge-entity.

    The edge type's own required relationship fields must be supplied:
    --owner/--asset for ownership, --funder/--recipient for funding,
    --person/--organization for membership. A promotion missing them is
    refused (the same check runs for --dry-run) rather than creating an
    entry the plugin validator would refuse (#424).
    """
    from pyrite.services.kb_service import KBService
    from pyrite.storage.database import PyriteDB

    from .promote import promote_claim_to_edge

    endpoint_fields = {
        k: v
        for k, v in {
            "owner": owner,
            "asset": asset,
            "funder": funder,
            "recipient": recipient,
            "person": person,
            "organization": organization,
        }.items()
        if v
    }

    config = load_config()

    require_kb(config, kb_name, output_format="json" if output_json else "rich")
    db = PyriteDB(config.settings.index_path)
    kb_service = KBService(config, db)
    try:
        result = promote_claim_to_edge(
            db=db,
            kb_name=kb_name,
            claim_id=claim_id,
            edge_type=edge_type,
            kb_service=kb_service,
            endpoint_fields=endpoint_fields,
            dry_run=dry_run,
        )

        if output_json:
            _emit_json_result(result)
            return

        if "error" in result:
            console.print(markup_line("[red]Error:[/red] {}", result["error"]))
            raise typer.Exit(1)

        if dry_run:
            console.print("[bold]Dry run — no entry created[/bold]")
            proposed = result["proposed"]
            console.print(markup_line("  Entry ID: {}", proposed["entry_id"]))
            console.print(markup_line("  Title: {}", proposed["title"]))
            console.print(markup_line("  Type: {}", proposed["edge_type"]))
            console.print(markup_line("  Sourced from: {}", proposed["sourced_from"]))
        else:
            console.print(
                markup_line(
                    "[green]Created[/green] {} edge: {}", result["edge_type"], result["created"]
                )
            )
            console.print(markup_line("  Title: {}", result["title"]))
            console.print(markup_line("  Source claim: {}", result["source_claim"]))
    finally:
        db.close()


@investigation_app.command("dedup")
def dedup(
    kb_names: list[str] = typer.Option(
        [], "--kb", "-k", help="KB names to scan (repeat for multiple; omit for all)"
    ),
    threshold: float = typer.Option(
        0.85, "--threshold", min=0.0, max=1.0, help="Minimum fuzzy match ratio (0.0-1.0)"
    ),
    link: bool = typer.Option(
        False, "--link", help="Auto-link high-confidence matches (confidence >= 0.95)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview without creating links"),
    output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Find and review duplicate entities across KBs."""
    from pyrite.storage.database import PyriteDB

    from .dedup import find_duplicates

    config = load_config()
    db = PyriteDB(config.settings.index_path)
    try:
        # Every KB named is resolved before the scan runs (#952, #924).
        for kb in kb_names:
            require_kb(config, kb, db=db, output_format="json" if output_json else "rich")
        groups = find_duplicates(
            db,
            kb_names=kb_names if kb_names else None,
            threshold=threshold,
        )

        if output_json:
            typer.echo(json_mod.dumps(groups, indent=2))
            if link:
                _auto_link_groups(db, groups, dry_run=dry_run)
            return

        if not groups:
            console.print("[dim]No duplicate entities found.[/dim]")
            return

        console.print(markup_line("[bold]Duplicate Entity Groups ({})[/bold]", len(groups)))
        console.print()

        for i, group in enumerate(groups, 1):
            canonical = group["canonical"]
            console.print(
                markup_line(
                    "  [bold]{}. {}[/bold]  (canonical: {} @ {})",
                    i,
                    canonical["title"],
                    canonical["id"],
                    canonical["kb_name"],
                )
            )
            for dup in group["duplicates"]:
                conf_pct = f"{dup['confidence'] * 100:.0f}%"
                console.print(
                    markup_line(
                        "     - {} ({} @ {}) \\[{}, {}]",
                        dup["title"],
                        dup["id"],
                        dup["kb_name"],
                        dup["match_type"],
                        conf_pct,
                    )
                )
            console.print()

        if link:
            linked_total = _auto_link_groups(db, groups, dry_run=dry_run)
            if dry_run:
                console.print(
                    markup_line(
                        "[dim]Dry run: would link {} duplicate pair(s).[/dim]", linked_total
                    )
                )
            else:
                console.print(
                    markup_line("[green]Linked {} duplicate pair(s).[/green]", linked_total)
                )
    finally:
        db.close()


def _auto_link_groups(db, groups: list[dict], *, dry_run: bool = False) -> int:
    """Auto-link high-confidence matches (>= 0.95)."""
    from .dedup import create_same_as_links

    total = 0
    for group in groups:
        canonical = group["canonical"]
        high_conf = [
            {"id": d["id"], "kb_name": d["kb_name"]}
            for d in group["duplicates"]
            if d["confidence"] >= 0.95
        ]
        if high_conf:
            result = create_same_as_links(
                db,
                canonical["id"],
                canonical["kb_name"],
                high_conf,
                dry_run=dry_run,
            )
            total += result["linked"]
    return total
