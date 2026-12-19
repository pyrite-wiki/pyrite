"""``pyrite kb meta move`` and ``pyrite kb meta inline`` (#2571, ADR-0055 3a.7).

Explicit, reversible conversions of a KB that declares ``meta_fields``:
``move`` takes the declared meta out of the entry files into the ledgers
under ``.kb/meta/``, ``inline`` writes it back. Each run is one commit by
default. Start with ``--dry-run``: it reports what a run would change and
writes nothing. The work is ``pyrite.services.kb_meta_convert``.
"""

from __future__ import annotations

from typing import Any

import typer

from ..exceptions import NotAGitRepoError
from .context import cli_context
from .outcome import Outcome
from .output import OUTPUT_FORMAT, markup_line, path_line

meta_app = typer.Typer(
    help="Move declared meta out of the entry files into .kb/meta/, and back (ADR-0055)"
)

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
        kb_config = config.get_kb(kb_name)
        assert kb_config is not None  # cli_context resolved the name
        planner = convert.plan_move if action == "move" else convert.plan_inline
        plan = planner(kb_config, types=types or (), fields=fields or ())
        try:
            result = convert.execute(
                plan,
                dry_run=dry_run,
                commit=not no_commit,
                identity=config.settings.git_identity,
            )
        except NotAGitRepoError as e:
            e.suggestion = (
                "The KB is not in a git repository: pass --no-commit to write the files "
                "without a commit"
            )
            raise
        if result["files"] and not dry_run:
            svc.sync_index(kb_name)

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


@meta_app.command("move")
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


@meta_app.command("inline")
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
