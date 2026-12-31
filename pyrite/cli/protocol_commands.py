"""Protocol inspection and satisfaction checking CLI commands."""

import dataclasses
import logging
from typing import Any

import typer
from rich.table import Table

from pyrite.cli.outcome import Outcome
from pyrite.cli.output import OUTPUT_FORMAT, cli_console, literal, markup_line
from pyrite.exceptions import InvalidParameterError

logger = logging.getLogger(__name__)
console = cli_console()

protocol_app = typer.Typer(help="Protocol inspection and satisfaction checking")


@protocol_app.command("list")
def protocol_list():
    """List all available protocols with their fields and versions."""
    from ..models.protocols import PROTOCOL_REGISTRY
    from ..plugins import get_registry
    from ..protocols.registry import PROTOCOLS

    all_protocols = get_registry().get_all_protocols()

    table = Table(title="Available Protocols", show_header=True)
    table.add_column("Protocol", style="cyan")
    table.add_column("Version", style="yellow")
    table.add_column("Fields", style="white")
    table.add_column("Source", style="dim")

    for name, cls in sorted(all_protocols.items()):
        version = str(getattr(cls, "PROTOCOL_VERSION", 0))
        fields = ", ".join(f.name for f in dataclasses.fields(cls))
        source = "core" if name in PROTOCOL_REGISTRY else "plugin"
        table.add_row(literal(name), literal(version), literal(fields), literal(source))
    for name, protocol in sorted(PROTOCOLS.items()):
        if name not in all_protocols:
            slots = ", ".join(s.name for s in protocol.slots)
            table.add_row(literal(name), literal("0"), literal(slots), literal("core, by slots"))

    console.print(table)


@protocol_app.command("show")
def protocol_show(
    name: str = typer.Argument(..., help="Protocol name"),
    output_format: str = OUTPUT_FORMAT,
) -> Outcome:
    """Show one protocol: its slots, the fields they bind by default, and what a clause may ask."""
    from ..protocols.registry import PROTOCOLS

    protocol = PROTOCOLS.get(name)
    if protocol is None:
        raise InvalidParameterError(
            f"No protocol '{name}'; there is {', '.join(sorted(PROTOCOLS))}"
        )
    slots = [
        {
            "slot": s.name,
            "default": s.default,
            "satisfies": s.name in protocol.needs,
            "takes": sorted(s.accepts),
        }
        for s in protocol.slots
    ]
    clauses = [f"{name}.{clause}" for clause in protocol.clauses]

    def rich(out: Any, _: Any) -> None:
        out.print(markup_line("[bold cyan]{}[/bold cyan]  {}", name, protocol.doc))
        for slot in slots:
            default = slot["default"] or "no default: bind it in kb.yaml `slots:`"
            out.print(markup_line("  {}: {}", slot["slot"], default))
        out.print(markup_line("  In a clause: {}", ", ".join(clauses) or "nothing of its own"))

    return Outcome.done(
        {"name": name, "about": protocol.doc, "slots": slots, "clauses": clauses}, rich
    )


@protocol_app.command("check")
def protocol_check(
    kb_name: str = typer.Option(None, "--kb", "-k", help="Check types for a specific KB"),
    type_name: str = typer.Option(None, "--type", "-t", help="Check a specific type"),
):
    """Verify that entry types satisfy their declared protocols."""
    from ..models.core_types import get_entry_class
    from ..models.protocols import check_protocol_satisfaction
    from ..protocols.bindings import TypeBindings, bindings_for_type
    from ..protocols.registry import PROTOCOLS
    from ..schema.core_types import CORE_TYPE_METADATA, resolve_type_metadata
    from ..services.protocol_queries import omissions

    checks: list[tuple[str, type, list[str], object]] = []
    bound: dict[str, TypeBindings] = {}
    left_out: list[str] = []

    if kb_name:
        from .context import cli_context

        with cli_context(kbs=(kb_name,), output_format="rich") as (config, db, svc):
            kb_config = config.get_kb(kb_name)
            if not kb_config:
                from ..utils.errors import cli_error

                cli_error(
                    f"KB '{kb_name}' not found",
                    error_code="KB_NOT_FOUND",
                    suggestion="run `pyrite kb list` to see registered KBs",
                )
            schema = kb_config.kb_schema
            for tn, ts in schema.types.items():
                metadata = resolve_type_metadata(tn, schema)
                protocols = metadata.get("protocols", []) or ts.protocols
                bound[tn] = bindings_for_type(tn, schema)
                protocols = list(dict.fromkeys([*protocols, *metadata.get("slots", {})]))
                if protocols:
                    cls = get_entry_class(tn)
                    checks.append((tn, cls, protocols, ts))
            left_out = omissions(db, PROTOCOLS, [kb_name])
    elif type_name:
        cls = get_entry_class(type_name)
        metadata = resolve_type_metadata(type_name)
        protocols = metadata.get("protocols", [])
        if not protocols:
            console.print(markup_line("[dim]Type '{}' declares no protocols.[/dim]", type_name))
            raise typer.Exit(0)
        checks.append((type_name, cls, protocols, None))
    else:
        # Check all core types
        for tn, meta in CORE_TYPE_METADATA.items():
            protocols = meta.get("protocols", [])
            if protocols:
                cls = get_entry_class(tn)
                checks.append((tn, cls, protocols, None))
        # Plugin-contributed types
        from ..plugins import get_registry

        plugin_types = get_registry().get_all_entry_types()
        plugin_meta = get_registry().get_all_type_metadata()
        for tn, cls in plugin_types.items():
            protocols = plugin_meta.get(tn, {}).get("protocols", [])
            if protocols:
                checks.append((tn, cls, protocols, None))

    if not checks:
        console.print("[dim]No types with protocol declarations found.[/dim]")
        raise typer.Exit(0)

    failed: set[tuple[str, str]] = set()
    total_pass = 0
    total_fail = 0

    for tn, cls, protocols, ts in checks:
        results = check_protocol_satisfaction(cls, protocols, ts, bound.get(tn))
        for r in results:
            if r.satisfied:
                total_pass += 1
                console.print(
                    markup_line(
                        "  [green]✓[/green] {} satisfies '{}' ({})", tn, r.protocol_name, r.method
                    )
                )
                if r.message:
                    console.print(markup_line("    [yellow]{}[/yellow]", r.message))
            else:
                total_fail += 1
                failed.add((tn, r.protocol_name))
                console.print(
                    markup_line(
                        "  [red]✗[/red] {} does NOT satisfy '{}': {}",
                        tn,
                        r.protocol_name,
                        r.message,
                    )
                )

    # A slot that binds nothing usable in a protocol that otherwise passed.
    for finding in (f for b in bound.values() for f in b.findings):
        if (finding["type"], finding["protocol"]) in failed:
            continue
        if finding["severity"] == "error":
            total_fail += 1
            console.print(markup_line("  [red]✗[/red] {}", finding["message"]))
        elif finding["severity"] == "info":
            console.print(markup_line("  [dim]{}[/dim]", finding["message"]))
    for one in left_out:
        console.print(markup_line("  [yellow]![/yellow] {}", one))

    console.print(
        markup_line(
            "\n{} checks: {} passed, {} failed", total_pass + total_fail, total_pass, total_fail
        )
    )

    if total_fail > 0:
        raise typer.Exit(1)
