"""`pyrite kb meta`: entry meta declarations and conversions (ADR-0055).

``pyrite kb meta propose -k <kb>`` (#2610) is a read-only preview: it walks a
KB's entry files without writing anything anywhere (no entry file, no
``kb.yaml``, no index DB, no config directory). It finds the KB through
``id_pin_service.find_kb_without_writes``, classifies each observed key per
type by what Pyrite knows (never by frequency), and prints a ``types:`` YAML
snippet accepted by ``pyrite schema validate`` with zero findings.

``pyrite kb meta move`` and ``pyrite kb meta inline`` (#2571, ADR-0055 3a.7)
are explicit, reversible conversions of a KB that declares ``meta_fields``:
``move`` takes the declared meta out of the entry files into the ledgers
under ``.kb/meta/``, ``inline`` writes it back. Each run is one commit by
default. Start with ``--dry-run``: it reports what a run would change and
writes nothing. The work is ``pyrite.services.kb_meta_convert``.
"""

from __future__ import annotations

import time
from copy import copy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import typer

from ..exceptions import KBNotFoundError, NotAGitRepoError
from .context import cli_context
from .outcome import Outcome
from .output import OUTPUT_FORMAT, emit, markup_line, path_line

if TYPE_CHECKING:
    from ..services.meta_propose import MetaProposal

kb_meta_app = typer.Typer(
    help="Entry meta declarations: preview them from the files (propose, read-only), "
    "and move declared meta into .kb/meta/ and back (move, inline)"
)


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


_TYPES = typer.Option(
    None, "--type", "-t", help="Only entries of this type (repeatable; every type if omitted)"
)
_FIELDS = typer.Option(
    None,
    "--field",
    "-f",
    help="Only this field: a field declared whole (`revision_log`), a field with all its "
    "declared sub-keys (`sources`), or one sub-key as kb.yaml declares it (repeatable; every "
    "declared field if omitted)",
)
_DRY_RUN = typer.Option(
    False, "--dry-run", help="Report what the run would change; write and commit nothing"
)
_NO_COMMIT = typer.Option(
    False,
    "--no-commit",
    help="Write the files but do not commit them (the run commits them, as one commit, by default)",
)


#: How long a run is silent before, and between, its progress lines.
PROGRESS_SECONDS = 10.0


class _ProgressLines:
    """A long run's progress: a line on stderr every ``PROGRESS_SECONDS``,
    so stdout holds the answer alone and a short run prints nothing more."""

    def __init__(self, action: str):
        self._action = action
        self._last = time.monotonic()

    def __call__(self, step: str, done: int, total: int) -> None:
        now = time.monotonic()
        if now - self._last >= PROGRESS_SECONDS:
            self._last = now
            emit(f"kb meta {self._action}: {step} {done} of {total} files", err=True)


def _run(
    action: str,
    kb_name: str,
    types: list[str] | None,
    fields: list[str] | None,
    dry_run: bool,
    no_commit: bool,
) -> Outcome:
    from ..services import kb_meta_convert as convert

    with cli_context(kbs=(kb_name,)) as (config, _db, svc):
        kb_config = config.require_kb(kb_name, db=_db)
        sync = svc.sync_index  # a service without it refuses here, before a file changes
        planner = convert.plan_move if action == "move" else convert.plan_inline
        progress = _ProgressLines(action)
        plan = planner(kb_config, types=types or (), fields=fields or (), progress=progress)
        try:
            result = convert.execute(
                plan,
                dry_run=dry_run,
                commit=not no_commit,
                identity=config.settings.git_identity,
                progress=progress,
            )
        except NotAGitRepoError as e:
            e.suggestion = (
                "The KB is not in a git repository: pass --no-commit to write the files "
                "without a commit"
            )
            raise
        if result["files"] and not dry_run:
            sync(kb_name)

    changed = len(result["entries"])
    failed = len(result["skipped"]) + len(result["stale"]) + len(result["orphaned"])
    return Outcome.from_counts(changed, failed, result, rich=_rich)


def _rich(console: Any, data: dict[str, Any]) -> None:
    verb = {"move": "Moved", "inline": "Inlined"}[data["action"]]
    if data["dry_run"]:
        verb = {"move": "Would move", "inline": "Would inline"}[data["action"]]
    if not data["entries"]:
        console.print(
            markup_line("[yellow]Nothing to {}[/yellow] in {}", data["action"], data["kb"])
        )
    for name, counts in sorted(data["fields"].items()):
        console.print(
            markup_line(
                "[green]{}[/green] {}: {} value(s) in {} entries",
                verb,
                name,
                counts["values"],
                counts["entries"],
            )
        )
    for row in data["entries"]:
        console.print(path_line("  ", row["path"], style="dim"))
    for label in ("skipped", "stale", "orphaned", "kept"):
        for row in data[label]:
            where = row.get("field") or row.get("key") or ""
            console.print(
                markup_line(
                    "[yellow]{}[/yellow] {} {}: {}",
                    label.capitalize(),
                    row.get("path") or row.get("id") or "",
                    where,
                    row.get("message") or row.get("reason") or "",
                )
            )
    if data["committed"]:
        console.print(markup_line("[green]Committed:[/green] {}", data["committed"]["commit"][:8]))
    elif data["files"] and not data["dry_run"]:
        console.print("Not committed (--no-commit): commit the files with `pyrite kb commit`")


@kb_meta_app.command("move")
def meta_move(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    types: list[str] | None = _TYPES,
    fields: list[str] | None = _FIELDS,
    dry_run: bool = _DRY_RUN,
    no_commit: bool = _NO_COMMIT,
    output_format: str = OUTPUT_FORMAT,
) -> Outcome:
    """Move declared meta out of the entry files into the ledgers in .kb/meta/.

    Run it with --dry-run first. Only fields the KB declares in meta_fields
    move (whole fields, and the sub-keys declared on items and mappings); a KB
    that declares none is refused. Timestamps stay in the file. An item with
    no key, two items alike, or a value the ledger already gives is skipped
    and reported. A real run refuses when a file it would rewrite has
    uncommitted changes, and commits the files it wrote as one commit
    (--no-commit to skip). `pyrite kb meta inline` undoes it.

    JSON is the default (docs/json-contracts.md, "KB meta conversion
    answer"). Exit 0 when everything selected moved or nothing was to move,
    3 when some moved and some were skipped, 1 when only skips.
    """
    return _run("move", kb_name, types, fields, dry_run, no_commit)


@kb_meta_app.command("inline")
def meta_inline(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    types: list[str] | None = _TYPES,
    fields: list[str] | None = _FIELDS,
    dry_run: bool = _DRY_RUN,
    no_commit: bool = _NO_COMMIT,
    output_format: str = OUTPUT_FORMAT,
) -> Outcome:
    """Write the ledgers' current declared meta back into the entry files.

    The inverse of `pyrite kb meta move`; run it with --dry-run first. Only
    values the ledger gives as current are written: stale and orphaned
    records stay in the ledger and are reported. A key the file already
    carries, an explicit null included, is kept (the file wins). The records
    written back are marked inlined by one appended record, so they read as
    history. The same commit and refusal rules as move.

    JSON is the default (docs/json-contracts.md, "KB meta conversion
    answer"). Exit 0, 3 or 1 as for move.
    """
    return _run("inline", kb_name, types, fields, dry_run, no_commit)
