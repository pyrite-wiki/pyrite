"""``--where`` and ``--agg``: the options, and how an aggregate prints (ADR-0056)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import typer
from rich.table import Table

from ..exceptions import QueryClauseError
from ..utils.errors import cli_error_from
from .output import cli_console, emit, format_output, literal, markup_line

console = cli_console()
err_console = cli_console(stderr=True)

WHERE_OPTION = typer.Option(
    None,
    "--where",
    help=(
        "Keep entries that match a clause: 'status = open', 'temporal.overlaps(2024-01, "
        "2024-04)', 'quantifiable.value >= 10000 and quantifiable.unit = USD', "
        "'connective.reachable(acme, relation=owns)'. Join clauses with `and`, or repeat "
        "the option. `pyrite protocol list` names the protocols."
    ),
)
AGG_OPTION = typer.Option(
    None,
    "--agg",
    help=(
        "Answer one aggregate over the matching entries instead of listing them: "
        "'count(*) by status', 'sum(quantifiable.value) by temporal.year'. An amount is "
        "never added across units or kinds."
    ),
)


@contextmanager
def refuses_bad_clause(output_format: str) -> Iterator[None]:
    """A clause that cannot be answered ends the command with ``QUERY_CLAUSE``."""
    try:
        yield
    except QueryClauseError as e:
        cli_error_from(e, output_format)


def note_warnings(notes: list[str]) -> None:
    """To stderr, so stdout stays one document in a machine format."""
    for note in notes:
        err_console.print(markup_line("[yellow]warning:[/yellow] {}", note), soft_wrap=True)


def print_aggregate(answer: dict[str, Any], notes: list[str], output_format: str) -> None:
    if notes:
        answer = {**answer, "warnings": notes}
        note_warnings(notes)
    formatted = format_output(answer, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        return
    by = answer["by"]
    amounts = any("unit" in g for g in answer["groups"])
    table = Table(title=markup_line("{}({})", answer["fn"], answer["path"]))
    for name in [*by, *(["unit", "kind"] if amounts else []), "count", "value"]:
        table.add_column(name, justify="right" if name in ("count", "value") else "left")
    for group in answer["groups"]:
        cells = [group["key"][name] for name in by]
        cells += [group.get("unit"), group.get("kind")] if amounts else []
        value = group["value"] if "refused" not in group else f"- ({group['refused']})"
        cells += [group["count"], value]
        cells = [literal("" if cell is None else cell) for cell in cells]
        table.add_row(*cells)
    console.print(table)
    if answer["truncated"]:
        console.print(markup_line("Only the first {} groups are shown.", len(answer["groups"])))
