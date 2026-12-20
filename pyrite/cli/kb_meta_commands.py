"""`pyrite kb meta`: read-only meta declaration helpers (#2610, ADR-0055).

``pyrite kb meta propose -k <kb>`` walks a KB's entry files without writing
anything anywhere (no entry file, no ``kb.yaml``, no index DB, no config
directory). It finds the KB through ``id_pin_service.find_kb_without_writes``,
classifies each observed key per type by what Pyrite knows (never by
frequency), and prints a ``types:`` YAML snippet accepted by
``pyrite schema validate`` with zero findings.
"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass
from typing import TYPE_CHECKING

import typer

from ..exceptions import KBNotFoundError
from .outcome import Outcome
from .output import OUTPUT_FORMAT, emit

if TYPE_CHECKING:
    from ..services.meta_propose import MetaProposal

kb_meta_app = typer.Typer(help="Entry meta declarations and migration helpers")


def _proposal_format(value: str) -> str:
    """Accept the proposal's text spelling before the shared option validates it."""
    return "rich" if value == "text" else value


# Keep the shared callback, default and PYRITE_FORMAT without changing other commands.
_PROPOSAL_FORMAT = copy(OUTPUT_FORMAT)
_PROPOSAL_FORMAT.parser = _proposal_format
_PROPOSAL_FORMAT.help = (
    "Output format: json (default), text (or rich), or yaml for the snippet alone. "
    "PYRITE_FORMAT sets the default."
)


@dataclass(frozen=True)
class ProposalRenderer:
    """The two views of a proposal that preserve the snippet's comments."""

    result: MetaProposal

    def __call__(self, _console, _data) -> None:
        _render_text(self.result)

    def yaml_document(self) -> str:
        if self.result.message:
            emit(self.result.message, err=True)
        # The root adds one newline when it emits a machine document.
        return self.result.yaml_snippet.removesuffix("\n")


def _render_text(result: MetaProposal) -> None:
    from ..services.meta_propose import GROUP_NAMES

    if not result.meta_format_known:
        emit(result.message or "Unknown meta_format_version; nothing proposed.")
        return

    emit(
        f"KB '{result.kb}': {result.entry_count} entry file(s) scanned "
        f"across {len(result.types)} type(s)"
    )
    if not result.types:
        emit("No entry files matched.")

    for entry_type, info in result.types.items():
        undeclared = " (not declared in kb.yaml)" if not info["declared_in_schema"] else ""
        emit(f"\nType '{entry_type}' ({info['entry_count']} file(s)){undeclared}:")
        for group_name in GROUP_NAMES:
            group_keys = info["groups"][group_name]
            if not group_keys:
                continue
            emit(f"  {group_name}:")
            for key in group_keys:
                row = info["keys"][key]
                pct = round(row["share"] * 100, 1)
                tail = f" -- {row['refusal']}" if "refusal" in row else ""
                emit(f"    {key} ({row['count']}/{info['entry_count']}, {pct}%){tail}")

    if result.skipped:
        emit(f"\nSkipped ({len(result.skipped)} file(s)):")
        for row in result.skipped:
            emit(f"  {row['path']}: {row['reason']}")

    emit("\nProposed kb.yaml snippet:")
    emit(result.yaml_snippet.rstrip("\n"))


@kb_meta_app.command("propose")
def kb_meta_propose(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    entry_type: str | None = typer.Option(
        None, "--type", "-t", help="Only report and propose for this entry type"
    ),
    output_format: str = _PROPOSAL_FORMAT,
) -> Outcome:
    """Suggest each type's `meta_fields` from the KB's files (read-only).

    Writes nothing anywhere (no files, no `kb.yaml`, no index, no config).
    Classifies each observed key per type by what Pyrite knows (never by
    frequency). Use `--format yaml` for the `types:` snippet alone.
    Exits 0 on any readable KB, 1 on error.

    \b
    Examples:
        pyrite kb meta propose -k notes
        pyrite kb meta propose -k notes --type task --format text
        pyrite kb meta propose -k notes --format yaml
    """
    from ..services import id_pin_service, meta_propose

    kb_config = id_pin_service.find_kb_without_writes(kb_name)
    if kb_config is None:
        raise KBNotFoundError(
            f"Knowledge base '{kb_name}' not found",
            suggestion="Run `pyrite kb list` for the KB names",
        )
    result = meta_propose.propose(kb_config, entry_type=entry_type)
    return Outcome.done(result.to_dict(), rich=ProposalRenderer(result))
