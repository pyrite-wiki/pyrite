"""
Index management commands for pyrite CLI.

Commands: build, sync, stats, embed, health
"""

import logging
from pathlib import Path

import typer
from rich.table import Table
from rich.text import Text
from typer.core import TyperCommand

from ..utils.errors import PARTIAL_EXIT, cli_error, exit_unless_whole
from .context import cli_db_context, get_config_and_db, require_kb
from .outcome import Outcome, OutcomeKind
from .output import (
    OUTPUT_FORMAT_UNASKED,
    cli_console,
    emit,
    literal,
    markup_line,
    output_format_choice,
    path_line,
    validate_output_format,
)

logger = logging.getLogger(__name__)

index_app = typer.Typer(help="Search index management")
console = cli_console()


def _format_output(data: dict, fmt: str) -> str | None:
    from .output import format_output

    return format_output(data, fmt)


def _settle_embed_queue(db, model_name: str | None = None) -> int:
    """Pay off whatever ADR-0035 writes left in `embed_queue`.

    Shares one implementation with the server (`settle_embed_queue`), which is
    the point: an earlier version retired rows here by asking only "does this
    entry have *a* vector?", which is false for an entry whose body changed
    after it was embedded. Combined with `embed_all(force=False)` skipping
    entries that already have a vector, an update's queue row was deleted
    while its vector still encoded the old body -- `embed-status` zero, the
    semantic index silently stale, and only `--force` able to recover it.
    Draining re-embeds through `upsert_embedding`, which replaces the vector
    unconditionally, so the update is handled correctly and no reconciliation
    step is needed.

    Never raises: a CLI that indexed successfully must not exit non-zero
    because the queue bookkeeping could not be finished.
    """
    from ..services.embedding_worker import settle_embed_queue

    return settle_embed_queue(db, model_name=model_name)


def _embed_counts(stats: dict, from_queue: int, force: bool) -> tuple[int, int, int]:
    """The (embedded, skipped, overshoot) a person should read after `index embed`.

    The queue drain runs first and embeds what writes left owed; `embed_all`
    then finds those vectors and counts them as *skipped*, which printed
    "Embedded: 0, Skipped: 4" for a run that added four vectors (#584). Credit
    the drain to Embedded and take it back out of Skipped. With ``force``
    `embed_all` re-embeds everything itself, so nothing is double counted.

    ``overshoot`` is how far the drain's count exceeds the sweep's skipped count.
    It should be 0 (every drained entry has a vector, so the sweep skips it); a
    positive value means the two disagree, and the caller says so rather than
    letting the clamp at 0 hide it.
    """
    if force or not from_queue:
        return stats["embedded"], stats["skipped"], 0
    skipped = stats["skipped"] - from_queue
    return stats["embedded"] + from_queue, max(0, skipped), max(0, -skipped)


def _print_file_links(results: dict, out=None) -> None:
    """The in-KB symbolic links a reconcile reported (#1262), for `index sync`
    and `kb reindex`: aliases (another name for an entry file, never indexed
    themselves) and dangling links (nothing at the path they name). Both are
    the user's files and are left as they are."""
    out = out or console
    for key, heading, style in (
        ("aliases", "Aliases: {n} (in-KB links to an entry file; not indexed themselves)", ""),
        (
            "dangling_links",
            "Dangling links: {n} (in-KB links to a missing file; left as they are)",
            "yellow",
        ),
    ):
        rows = results.get(key, [])
        if not rows:
            continue
        line = heading.format(n=len(rows))
        out.print(f"  [{style}]{line}[/{style}]" if style else f"  {line}")
        for row in rows[:5]:
            out.print(
                markup_line("    • {}: {} -> {}", row["kb"], row["path"], row["target"]),
                markup=False,
                highlight=False,
            )
        if len(rows) > 5:
            out.print(markup_line("    [dim]… and {} more[/dim]", len(rows) - 5))


def _could_not_reach(results: dict) -> int:
    """How many folders and files a reconcile could not reach (#1546): each
    counts as a failed item for ``exit_unless_whole``, so a sync, build or
    reindex that could not reach something does not exit 0."""
    return len(results.get("unreadable_folders") or []) + len(results.get("unreadable_files") or [])


def _print_unreadable_folders(results: dict, indent: str = "  ", out=None) -> None:
    """The folders a reconcile could not list, each KB-relative (#1546): the
    rows under them were kept. For `index sync`, `index build` and `kb
    reindex`; the local CLI names them, a network caller gets a count."""
    out = out or console
    rows = results.get("unreadable_folders") or []
    if not rows:
        return
    out.print(
        markup_line(
            "{}[red]Unreadable folders: {} (could not be listed; the rows under them are kept)[/red]",
            indent,
            len(rows),
        )
    )
    for row in rows[:10]:
        out.print(
            markup_line("{}  • {}: {}", indent, row["kb"], row["path"]),
            markup=False,
            highlight=False,
        )
    if len(rows) > 10:
        out.print(markup_line("{}  [dim]… and {} more[/dim]", indent, len(rows) - 10))


def _duplicate_lines(duplicates: list[dict], limit: int = 10) -> list[str]:
    """One line per id held by several files, the indexed file first.

    The index holds the lexicographically first KB-relative path (ADR-0038,
    decided 2026-09-26); the others are not indexed until the duplicate is
    resolved -- by deleting a copy, or giving one its own `id:`.
    """
    lines = []
    for dup in duplicates[:limit]:
        others = [p for p in dup["paths"] if p != dup["winner"]]
        lines.append(f"{dup['kb']}/{dup['id']}: {dup['winner']} (indexed), {', '.join(others)}")
    if len(duplicates) > limit:
        lines.append(f"… and {len(duplicates) - limit} more")
    return lines


@index_app.command("build")
def index_build(
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB to index (all if omitted)"),
    force: bool = typer.Option(False, "--force", "-f", help="Force full reindex"),
    with_attribution: bool = typer.Option(
        False, "--with-attribution", help="Extract git history for attribution"
    ),
    no_embed: bool = typer.Option(False, "--no-embed", help="Skip auto-embedding after build"),
    background: bool = typer.Option(False, "--background", help="Run in background thread"),
):
    """Build or rebuild the search index."""
    from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn

    from ..storage import IndexManager

    config, db = get_config_and_db()
    require_kb(config, kb_name, db=db, output_format="rich")

    if background:
        from ..services.index_worker import IndexWorker

        worker = IndexWorker(db, config)
        if kb_name:
            job_id = worker.submit_rebuild(kb_name)
        else:
            # Submit rebuild for each KB (incl. `kb add` / DB-registered ones)
            job_ids = []
            for kb in config.all_kbs():
                if kb.path.exists():
                    job_ids.append(worker.submit_rebuild(kb.name))
            console.print(markup_line("[green]Submitted {} rebuild job(s)[/green]", len(job_ids)))
            console.print("Use 'pyrite index jobs' to check progress.")
            return
        console.print(markup_line("[green]Rebuild job submitted:[/green] {}", job_id))
        console.print("Use 'pyrite index jobs' to check progress.")
        return

    index_mgr = IndexManager(db, config)

    if kb_name:
        kb = config.get_kb(kb_name)
        if not kb:
            cli_error(
                f"KB '{kb_name}' not found",
                error_code="KB_NOT_FOUND",
                suggestion="run `pyrite kb list` to see available KBs",
            )
        kbs = [kb]
    else:
        kbs = config.all_kbs()

    if not kbs:
        console.print("[yellow]No knowledge bases configured.[/yellow]")
        return

    git_service = None
    if with_attribution:
        from ..services.git_service import GitService

        git_service = GitService()
        console.print("[dim]Building index with git attribution...[/dim]")

    from ..exceptions import public_text
    from ..utils.kb_files import KB_YAML_REFUSALS

    unreadable: list[str] = []
    built = 0
    # What each rebuild could not reach (#1546): named below, and counted
    # as failed for the exit code.
    reports: list[dict] = []
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        console=console,
    ) as progress:
        for kb in kbs:
            if not kb.path.exists():
                console.print(
                    markup_line("[yellow]Skipping {}: path does not exist[/yellow]", kb.name)
                )
                continue

            task = progress.add_task(f"Indexing {kb.name}...", total=None)

            def make_progress_callback(task_id):
                def update_progress(current: int, total: int):
                    progress.update(task_id, completed=current, total=total)

                return update_progress

            report: dict = {}
            try:
                if with_attribution and git_service:
                    count = index_mgr.index_with_attribution(
                        kb.name,
                        git_service,
                        progress_callback=make_progress_callback(task),
                        report=report,
                    )
                else:
                    count = index_mgr.index_kb(kb.name, make_progress_callback(task), report=report)
            except KB_YAML_REFUSALS as exc:
                # Not rebuilt, its rows kept; the others go on (#1542). Also a
                # kb.yaml that does not load, KB_CONFIG_INVALID (#1547).
                unreadable.append(kb.name)
                progress.update(
                    task, description=f"[red]✗[/red] {kb.name}: {public_text(exc)}", total=1
                )
                continue
            built += 1
            reports.append(report)
            progress.update(task, description=f"[green]✓[/green] {kb.name}: {count} entries")

    could_not_reach = 0
    for report in reports:
        _print_unreadable_folders(report)
        files = report.get("unreadable_files") or []
        if files:
            console.print(
                markup_line(
                    "  [red]Unreadable files: {} (could not be read; their rows are kept)[/red]",
                    len(files),
                )
            )
            for row in files[:10]:
                console.print(path_line("    • ", _kb_relative(config, row["path"]), style="dim"))
        could_not_reach += _could_not_reach(report)
    if unreadable:
        console.print(
            markup_line("\n[red]Not rebuilt (unreadable): {}[/red]", ", ".join(unreadable))
        )
    console.print("\n[green]Index build complete.[/green]")

    # Auto-embed after build if embeddings are available
    if not no_embed:
        try:
            from ..services.embedding_service import EmbeddingService, is_available

            if is_available() and db.vec_available:
                console.print("[dim]Generating embeddings...[/dim]")
                # Queue first: a queued row means "this entry changed", and
                # draining re-embeds it through upsert_embedding, which
                # replaces the vector. embed_all(force=False) afterwards would
                # *skip* it -- it only asks whether a vector exists, not
                # whether it is current -- so an update's row must be settled
                # before, not after.
                _settle_embed_queue(db, model_name=config.settings.embedding_model)
                svc = EmbeddingService(db, model_name=config.settings.embedding_model)
                stats = svc.embed_all(kb_name=kb_name, force=force)
                if stats["embedded"] > 0:
                    console.print(
                        markup_line(
                            "[green]Embedded {} entries[/green] (skipped {})",
                            stats["embedded"],
                            stats["skipped"],
                        )
                    )
        except Exception:
            logger.debug("Embedding not available, skipping")

    exit_unless_whole(len(unreadable) + could_not_reach, built)


def _kb_relative(config, path_text: str) -> Path:
    """``path_text`` below the KB that holds it, for a line of output."""
    path = Path(path_text)
    for kb in config.all_kbs():
        if path.is_relative_to(kb.path):
            return path.relative_to(kb.path)
    return path


class _SyncCommand(TyperCommand):
    """`index sync`, refusing the option combinations it cannot run while
    click parses: a usage error (``USAGE_ERROR``, exit 2), as before the
    command moved onto the outcome contract, where a refusal raised from the
    body is a ``PyriteError`` (ADR-0046: the body has no usage errors)."""

    def parse_args(self, ctx, args):
        rest = super().parse_args(ctx, args)
        params = ctx.params
        if params.get("background") and params.get("verify"):
            raise typer.BadParameter("--verify cannot be combined with --background", ctx=ctx)
        if params.get("background") and params.get("confirm"):
            raise typer.BadParameter("--confirm cannot be combined with --background", ctx=ctx)
        names = params.get("names")
        if names and not params.get("confirm"):
            raise typer.BadParameter(
                f"unexpected argument {names[0]!r}: entry names are read only with --confirm",
                ctx=ctx,
            )
        if params.get("confirm") and not params.get("kb_name"):
            raise typer.BadParameter(
                "--confirm needs the KB the entries are in: pass -k/--kb", ctx=ctx
            )
        return rest


@index_app.command("sync", cls=_SyncCommand)
def index_sync(
    names: list[str] | None = typer.Argument(
        None,
        metavar="[NAME]...",
        help="With --confirm: the ids or KB-relative paths of the entries to confirm.",
        show_default=False,
    ),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB to sync (all if omitted)"),
    no_embed: bool = typer.Option(False, "--no-embed", help="Skip auto-embedding after sync"),
    background: bool = typer.Option(False, "--background", help="Run in background thread"),
    verify: bool = typer.Option(
        False,
        "--verify",
        help="Hash all known files whose stat is unchanged and sync changed content (foreground only).",
    ),
    confirm: bool = typer.Option(
        False,
        "--confirm",
        help="After the sync, report whether each NAME (an id or a KB-relative path) is indexed "
        "and searchable, with its schema findings and embedding state; exit 3 unless every one "
        "is confirmed. With no NAME: every entry this sync added or changed. Needs -k.",
    ),
    output_format: str | None = OUTPUT_FORMAT_UNASKED,
) -> Outcome:
    """Incremental sync, with optional content-hash verification.

    `--confirm NAME...` then says, for each named id or KB-relative path,
    whether it is indexed (its row matches its file and a keyword search
    returns it), not_indexed, not_found, malformed, duplicate or skipped, with
    its schema findings and embedding state (embedded, queued or
    unavailable; never waited on). Exit 0 when every one is confirmed, 3 when
    any is not (a schema error on a named entry counts), 1 when nothing synced.
    """
    from ..storage import IndexManager

    # The combinations of options it refuses are refused while click parses
    # (`_SyncCommand`), a usage error, exit 2.
    config, db = get_config_and_db()
    # The KB is resolved once, here (T3-1, #1530); the confirm takes the handle.
    resolved = require_kb(config, kb_name, db=db)

    if confirm:
        # A blank `-k " "` names no KB: refused before anything syncs,
        # with the one code every surface gives (#1747).
        from ..services.index_confirm import refuse_blank_confirm_kb

        refuse_blank_confirm_kb(kb_name)

    if background:
        from ..services.index_worker import IndexWorker

        worker = IndexWorker(db, config)
        job_id = worker.submit_sync(kb_name)
        return Outcome.done({"submitted": True, "job_id": job_id}, rich=_render_submitted)

    index_mgr = IndexManager(db, config)

    # `-k` named a KB whose files cannot be read (#1542), or whose kb.yaml
    # does not load (#1547): `KB_YAML_REFUSALS` is raised, nothing synced, its
    # rows kept, and the root renders the refusal.
    if verify:
        results = index_mgr.sync_incremental(kb_name, verify=True)
    else:
        results = index_mgr.sync_incremental(kb_name)

    # Auto-embed new/updated entries if embeddings are available.
    #
    # The queue is settled FIRST and outside the `changed > 0` gate, for two
    # separate reasons. (a) `changed > 0` gates the *file*-driven embed only:
    # under ADR-0035 a write indexes its own entry and leaves a queue row, so
    # a sync can find nothing changed on disk and still owe embeddings --
    # which is the whole point of `pyrite index sync` as a drain point. (b) a
    # queued row means "this entry changed", and only draining re-embeds it;
    # `embed_all(force=False)` would skip it because a (stale) vector exists.
    changed = results["added"] + results["updated"]
    if not no_embed:
        _settle_embed_queue(db, model_name=config.settings.embedding_model)

    if changed > 0 and not no_embed:
        try:
            from ..services.embedding_service import EmbeddingService, is_available

            if is_available() and db.vec_available:
                svc = EmbeddingService(db, model_name=config.settings.embedding_model)
                stats = svc.embed_all(kb_name=kb_name)
                if stats["embedded"] > 0:
                    results["embedded"] = stats["embedded"]
        except Exception:
            logger.debug("Embedding not available, skipping")

    if confirm:
        # After the embed, so each row's embedding state is what it now is.
        from ..services.index_confirm import confirm_entries

        # A blank `-k " "` was refused above, before the sync (#1747).
        results["confirm"] = confirm_entries(index_mgr, resolved, names, results)

    # A KB whose files could not be read was not synced and kept its rows
    # (#1542); a folder it could not list, or a file it could not read, kept
    # theirs (#1546). Each counts as failed: exit 3, or 1 when nothing synced.
    unreadable_kbs = results.get("unreadable_kbs", [])
    synced = sum(1 for kb in config.all_kbs() if kb.path.exists()) - len(unreadable_kbs)
    failed = len(unreadable_kbs) + _could_not_reach(results)
    outcome = Outcome.from_counts(synced, failed, results, rich=_sync_renderer(config))
    if outcome.kind is OutcomeKind.DONE and results.get("confirm", {}).get("outcome") not in (
        None,
        "done",
    ):
        # The confirm's one outcome (the rows, and what the sync could not
        # reach, #1747): the sync ran, the ask did not all happen
        # (docs/json-contracts.md, "Exit codes (CLI)").
        return Outcome.partial(results, rich=outcome.rich)
    return outcome


def _render_submitted(out, data: dict) -> None:
    out.print(markup_line("[green]Sync job submitted:[/green] {}", data["job_id"]))
    out.print("Use 'pyrite index jobs' to check progress.")


def _sync_renderer(config):
    """The text `index sync` has always printed, then the confirm rows."""

    def render_sync(out, results: dict) -> None:
        out.print("[green]Sync complete:[/green]")
        out.print(markup_line("  Added: {}", results["added"]))
        out.print(markup_line("  Updated: {}", results["updated"]))
        out.print(markup_line("  Removed: {}", results["removed"]))
        # Surface malformed-frontmatter files as a summary instead of letting
        # per-file ScannerError tracebacks pollute stderr. Tier A 1080.
        malformed = results.get("malformed", [])
        if malformed:
            out.print(
                markup_line("  [yellow]Malformed: {} file(s) skipped[/yellow]", len(malformed))
            )
            for entry in malformed[:5]:
                out.print(path_line("    • ", _kb_relative(config, entry["path"]), style="dim"))
            if len(malformed) > 5:
                out.print(markup_line("    [dim]… and {} more[/dim]", len(malformed) - 5))
        skipped = results.get("skipped", [])
        if skipped:
            out.print(
                markup_line("  [yellow]Non-regular: {} file(s) skipped[/yellow]", len(skipped))
            )
            for entry in skipped[:5]:
                out.print(
                    markup_line("    {}: {}", entry["path"], entry["reason"]),
                    markup=False,
                    highlight=False,
                )
            if len(skipped) > 5:
                out.print(markup_line("    [dim]... and {} more[/dim]", len(skipped) - 5))

        duplicates = results.get("duplicates", [])
        if duplicates:
            out.print(
                markup_line(
                    "  [yellow]Duplicate ids: {} (one file indexed per id)[/yellow]",
                    len(duplicates),
                )
            )
            for line in _duplicate_lines(duplicates):
                out.print(markup_line("    • {}", line), markup=False, highlight=False)

        _print_file_links(results, out=out)
        # Folders it could not list: their rows kept (#1546). A file it could
        # not read is under Malformed above; both count as failed for the exit.
        _print_unreadable_folders(results, out=out)

        for item in results.get("unreadable_kbs", []):
            out.print(
                markup_line("  [red]Not synced: {}: {}[/red]", item["kb"], item["error"]),
                highlight=False,
            )

        if results.get("embedded"):
            out.print(markup_line("  Embedded: {}", results["embedded"]))

        if "confirm" in results:
            _render_confirm(out, results["confirm"])

    return render_sync


def _render_confirm(out, block: dict) -> None:
    rows = block["entries"]
    which = "named" if block["named"] else "added or changed by this sync"
    out.print(
        markup_line("Confirm ({}): {} of {} confirmed", which, block["confirmed"], len(rows)),
        highlight=False,
    )
    for row in rows:
        mark = Text.from_markup(
            "[green]ok[/green]" if row["confirmed"] else "[red]NOT CONFIRMED[/red]"
        )
        where = f" ({row['path']})" if row.get("path") and row["path"] != row["name"] else ""
        out.print(markup_line("  {} ", mark), end="")
        out.print(
            markup_line("{}{}: {}", row["name"], where, row["status"]),
            markup=False,
            highlight=False,
        )
        details = []
        if row.get("reason"):
            details.append(row["reason"])
        if row.get("paths"):
            details.append("claimed by " + ", ".join(row["paths"]))
        if row.get("embedding"):
            details.append(f"embedding {row['embedding']}")
        if details:
            out.print("      " + "; ".join(details), markup=False, highlight=False)
        for finding in row["findings"]:
            out.print(
                markup_line("      {}: {}", finding["severity"], finding["message"]),
                markup=False,
                highlight=False,
            )


@index_app.command("stats")
def index_stats(
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Show index statistics."""
    from ..storage import IndexManager

    with cli_db_context() as (config, db):
        index_mgr = IndexManager(db, config)
        stats = index_mgr.get_index_stats()

    formatted = _format_output(stats, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        return

    console.print("\n[bold]Index Statistics[/bold]\n")
    console.print(markup_line("Total entries: {}", stats["total_entries"]))
    console.print(markup_line("Total tags: {}", stats["total_tags"]))
    console.print(markup_line("Total links: {}", stats["total_links"]))

    if stats["kbs"]:
        console.print("\n[bold]Knowledge Bases:[/bold]")
        table = Table()
        table.add_column("Name", style="cyan")
        table.add_column("Type")
        table.add_column("Entries", justify="right")
        table.add_column("Last Indexed")

        for name, kb_stats in stats["kbs"].items():
            table.add_row(
                literal(name),
                literal(kb_stats.get("kb_type", "-")),
                literal(str(kb_stats.get("actual_count", 0))),
                literal(
                    kb_stats.get("last_indexed", "-")[:19] if kb_stats.get("last_indexed") else "-"
                ),
            )
        console.print(table)


def _refuse_dependency_missing(
    message: str,
    output_format: str = "rich",
    *,
    suggestion: str | None = None,
) -> None:
    cli_error(
        message,
        output_format=output_format,
        error_code="DEPENDENCY_MISSING",
        suggestion=suggestion,
    )


@index_app.command("embed")
def index_embed(
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB to embed (all if omitted)"),
    force: bool = typer.Option(False, "--force", "-f", help="Re-embed all entries"),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=output_format_choice("rich", "json", "yaml"),
        help="Output format: rich (default), json, yaml",
    ),
):
    """Generate vector embeddings for semantic search."""
    from ..services.embedding_service import (
        EmbeddingModelUnavailableError,
        EmbeddingService,
        is_available,
        semantic_unavailable,
    )

    # The KB first (#952): a name that is not a KB is refused before the
    # dependency check, so the answer names the thing that is wrong.
    config, db = get_config_and_db()
    require_kb(config, kb_name, db=db, output_format=output_format)
    if not is_available():
        missing = semantic_unavailable(False)  # never None while the package is absent
        cli_error(
            "sentence-transformers is not installed.",
            output_format=output_format,
            error_code="DEPENDENCY_MISSING",
            suggestion=missing[2] if missing else None,
        )

    if unavailable := semantic_unavailable(db.vec_available, getattr(db, "vec_load_error", None)):
        # The same cause and remedy `search` gives (one function), not an
        # install hint for an extension that is installed but would not load.
        _, cause, remedy = unavailable
        cli_error(
            cause[0].upper() + cause[1:] + ".",
            output_format=output_format,
            error_code="DEPENDENCY_MISSING",
            suggestion=remedy,
        )

    # Check index has entries
    from ..storage import IndexManager

    if IndexManager(db, config).is_empty():
        cli_error(
            "Index is empty.",
            output_format=output_format,
            error_code="INDEX_EMPTY",
            suggestion="run `pyrite index build` first",
        )

    # Before embed_all, not after: a queued row marks an entry whose body
    # changed, and only the drain re-embeds it. embed_all(force=False) skips
    # anything that already has a vector, stale or not.
    from ..services.embedding_worker import EmbeddingWorker, settle_embed_queue_by_kb

    queue_worker = EmbeddingWorker(db, model_name=config.settings.embedding_model)
    if queue_worker.has_pending() and (model_problem := queue_worker.model_unavailable()):
        if output_format != "rich":
            _refuse_dependency_missing(model_problem, output_format=output_format)
        typer.echo(model_problem)
        # Nothing was embedded and the queued entries stay owed: the batch rule
        # (docs/json-contracts.md, "Exit codes (CLI)": offline with nothing
        # embedded is 1, never 0).
        exit_unless_whole(queue_worker.get_status()["pending"], 0)

    by_kb = settle_embed_queue_by_kb(db, model_name=config.settings.embedding_model)
    from_queue = sum(by_kb.values()) if kb_name is None else by_kb.get(kb_name, 0)
    # The drain settles every KB's queue, whatever --kb says; entries in other
    # KBs are embedded too, and are not in this run's counts below.
    other_kbs = sum(by_kb.values()) - from_queue

    svc = EmbeddingService(db, model_name=config.settings.embedding_model)

    try:
        if output_format == "rich":
            from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn

            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TextColumn("{task.completed}/{task.total}"),
                console=console,
            ) as progress:
                task = progress.add_task("Embedding entries...", total=None)

                def update_progress(current: int, total: int):
                    progress.update(task, completed=current, total=total)

                stats = svc.embed_all(
                    kb_name=kb_name,
                    force=force,
                    progress_callback=update_progress,
                )
        else:
            stats = svc.embed_all(
                kb_name=kb_name,
                force=force,
            )
    except EmbeddingModelUnavailableError as e:
        # The finder in `is_available()` saw the package; its first real import
        # failed. That is a missing dependency, not an entry error (#1101).
        from ..utils.install_hints import extra_install_command

        _refuse_dependency_missing(
            str(e),
            output_format=output_format,
            suggestion=extra_install_command("semantic"),
        )

    embedded, skipped, overshoot = _embed_counts(stats, from_queue, force)

    result_data = {
        "embedded": embedded,
        "skipped": skipped,
        "from_queue": from_queue,
        "overshoot": overshoot,
        "other_kbs": other_kbs,
        "truncated": stats.get("truncated", 0),
        "errors": stats["errors"],
    }
    formatted = _format_output(result_data, output_format)
    if formatted is not None:
        typer.echo(formatted)
        if stats["errors"]:
            exit_unless_whole(stats["errors"], embedded + skipped)
        return

    console.print("\n[green]Embedding complete.[/green]")
    console.print(markup_line("  Embedded: {}", embedded))
    console.print(markup_line("  Skipped: {}", skipped))
    if from_queue and not force:
        console.print(
            markup_line("  [dim]Of the embedded, {} came from the embed queue[/dim]", from_queue)
        )
    if overshoot:
        console.print(
            markup_line(
                "  [yellow]The queue drain embedded {} more than the sweep skipped; the two counts overlap or disagree.[/yellow]",
                overshoot,
            )
        )
    if other_kbs:
        console.print(
            markup_line(
                "  [dim]{} entries in other KBs were also embedded from the embed queue (not counted above)[/dim]",
                other_kbs,
            )
        )
    if stats.get("truncated"):
        # Surface silent body-truncation count so operators know
        # how many entries had only a prefix embedded (Tier A r2100).
        console.print(
            markup_line(
                "  [yellow]Truncated: {}[/yellow] (body clipped to embedding model's char limit)",
                stats["truncated"],
            )
        )
    if stats["errors"]:
        console.print(markup_line("  [red]Errors: {}[/red]", stats["errors"]))
        console.print(
            "  [dim]Those entries are still owed an embedding; "
            "`pyrite index embed` retries them.[/dim]"
        )
        # The batch rule (#526): 3 if some were embedded or already were, 1 if none.
        exit_unless_whole(stats["errors"], embedded + skipped)


@index_app.command("health")
def index_health(
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
    kb_name: str = typer.Option(
        None, "--kb", "-k", help="Only check this KB (default: every configured KB)"
    ),
    fail: bool = typer.Option(
        True,
        "--fail/--no-fail",
        help="Exit 1 when the index is unhealthy (use --no-fail to always exit 0)",
    ),
):
    """Check index health and consistency.

    Exits 1 when the status is `unhealthy`, so a script, CI step or agent can
    gate on this command. `--no-fail` restores the old always-0 behaviour for
    callers that only want to read the report.

    A KB that declares `meta_fields` also gets `checks.kb_meta`: the lists in
    effect per type and what is wrong under `.kb/meta/` (stale, orphaned or
    duplicate records, names that are not ledgers, ids that share one by
    case, an unknown `meta_format_version`). Those rows never change the status.
    """
    from ..storage import IndexManager

    with cli_db_context(kbs=(kb_name,), output_format=output_format) as (config, db):
        if kb_name is not None and config.get_kb(kb_name) is None:
            # Reporting a clean bill for a KB that does not exist would be the same
            # bug as exiting 0 while unhealthy: a non-answer that reads as success.
            cli_error(
                f"KB not found: {kb_name}",
                output_format,
                error_code="KB_NOT_FOUND",
                suggestion="run `pyrite kb list` to see configured KBs",
            )
        index_mgr = IndexManager(db, config)
        health = index_mgr.check_health(kb_name=kb_name)

    broken_links = health.get("broken_links", 0)
    undeclared_types = health.get("undeclared_types", [])
    missing_required = health.get("missing_required_fields", [])
    subdirectory_mismatches = health.get("subdirectory_mismatches", [])
    malformed_frontmatter = health.get("malformed_frontmatter", [])
    unreadable_files = health.get("unreadable_files", [])
    orphaned_entries = health.get("orphaned_entries", [])
    invalid_statuses = health.get("invalid_statuses", [])
    off_list_values = health.get("off_list_values", [])
    duplicates = health.get("duplicates", [])
    removed_extensions = health.get("removed_extensions", [])
    unmodellable_frontmatter = health.get("unmodellable_frontmatter", [])
    double_spellings = health.get("double_spellings", [])
    # One verdict for every surface that reads this report (#1119); `status`
    # also rolls off-list enum values up by row severity (#555).
    from ..services.index_health import health_verdict

    verdict = health_verdict(health)
    is_unhealthy = verdict["is_unhealthy"]
    has_warning = verdict["has_warning"]
    status = verdict["status"]

    formatted = _format_output(
        {
            "status": status,
            "missing_files": len(health["missing_files"]),
            "unindexed_files": len(health["unindexed_files"]),
            "stale_entries": len(health["stale_entries"]),
            "content_changed": len(health.get("content_changed", [])),
            "broken_links": broken_links,
            "links_stale_kb": health.get("links_stale_kb", 0),
            "undeclared_types": undeclared_types,
            "missing_required_fields": missing_required,
            "subdirectory_mismatches": subdirectory_mismatches,
            "malformed_frontmatter": malformed_frontmatter,
            "unreadable_files": unreadable_files,
            "unreadable_kbs": health.get("unreadable_kbs", []),
            "unreadable_folders": health.get("unreadable_folders", []),
            "orphaned_entries": orphaned_entries,
            "invalid_statuses": invalid_statuses,
            "off_list_values": off_list_values,
            "duplicates": duplicates,
            "aliases": health.get("aliases", []),
            "dangling_links": health.get("dangling_links", []),
            "unlisted_entry_files": health.get("unlisted_entry_files", []),
            "removed_extensions": removed_extensions,
            "type_name_drift": health.get("type_name_drift", []),
            "type_name_drift_total": health.get("type_name_drift_total", 0),
            "type_name_drift_has_more": health.get("type_name_drift_has_more", False),
            "schema_errors": health.get("schema_errors", []),
            "unmodellable_frontmatter": unmodellable_frontmatter,
            "undetermined_ids": health.get("undetermined_ids", []),
            "double_spellings": double_spellings,
            "checks": health,
        },
        output_format,
    )
    # Print the report, then decide the exit code once, so that every output
    # format gates the same way (#18: the JSON path used to `return` here and
    # skip the verdict entirely).
    _report_health(
        formatted,
        output_format=output_format,
        is_unhealthy=is_unhealthy,
        has_warning=has_warning,
        broken_links=broken_links,
        undeclared_types=undeclared_types,
        missing_required=missing_required,
        subdirectory_mismatches=subdirectory_mismatches,
        malformed_frontmatter=malformed_frontmatter,
        invalid_statuses=invalid_statuses,
        off_list_values=off_list_values,
        duplicates=duplicates,
        removed_extensions=removed_extensions,
        unmodellable_frontmatter=unmodellable_frontmatter,
        double_spellings=double_spellings,
        health=health,
    )
    if is_unhealthy and fail:
        raise typer.Exit(1)


def _report_health(
    formatted,
    *,
    output_format,
    is_unhealthy,
    has_warning,
    broken_links,
    undeclared_types,
    missing_required,
    subdirectory_mismatches,
    malformed_frontmatter,
    invalid_statuses,
    off_list_values,
    duplicates=(),
    removed_extensions=(),
    unmodellable_frontmatter=(),
    double_spellings=(),
    health,
):
    """Print the health report. Returns nothing; the caller sets the exit code."""
    if formatted is not None:
        emit(formatted, output_format)
        return

    console.print("\n[bold]Index Health Check[/bold]\n")

    # Information, not a finding: in-KB links to an entry file (#1262).
    aliases = health.get("aliases", [])
    if aliases:
        console.print(
            markup_line("{} alias(es): in-KB links to an entry file, not indexed", len(aliases))
        )

    if not is_unhealthy and not has_warning:
        console.print("[green]✓ Index is healthy[/green]")
        return

    if not is_unhealthy and has_warning:
        console.print("[green]✓ Index is healthy[/green]")

    dangling = health.get("dangling_links") or []
    if dangling:
        console.print(
            markup_line(
                "[yellow]⚠ {} in-KB file link(s) point at a missing file (left as they are):[/yellow]",
                len(dangling),
            )
        )
        for row in dangling[:10]:
            console.print(
                markup_line("  • {}: {} -> {}", row["kb"], row["path"], row["target"]),
                markup=False,
                highlight=False,
            )

    unlisted = health.get("unlisted_entry_files") or []
    if unlisted:
        console.print(
            markup_line(
                "[yellow]⚠ {} entry file(s) where the index walk does not list them (not indexed; rename each to a listed name, keep its `id:` line, then `pyrite index sync`):[/yellow]",
                len(unlisted),
            )
        )
        for row in unlisted[:10]:
            console.print(
                markup_line("  • {}: {} ({})", row["kb"], row["path"], row["reason"]),
                markup=False,
                highlight=False,
            )

    if broken_links:
        console.print(
            markup_line(
                "[yellow]⚠ {} broken link(s) found.[/yellow] Run 'pyrite links check' for details.",
                broken_links,
            )
        )

    stale_rows = health.get("links_stale_kb") or 0
    if stale_rows:
        console.print(
            markup_line(
                "[yellow]⚠ {} link row(s) point at a different KB than their file's prefix now names (a shortname changed since the file was indexed, or a row from before the full name was stored).[/yellow] Run 'pyrite index build' to rewrite them from the files.",
                stale_rows,
            )
        )

    if removed_extensions:
        console.print(
            markup_line(
                "[yellow]⚠ {} KB(s) still using a removed extension's types:[/yellow]",
                len(removed_extensions),
            )
        )
        for row in removed_extensions:
            console.print(markup_line("  • {}", row["message"]))
    for err in health.get("schema_errors", []):
        console.print(
            markup_line("kb.yaml failed to load for {}: {}", err["kb"], err["error"]),
            # KB_CONFIG_INVALID: the KB is unusable until the file is fixed (#1547).
            style="red" if err.get("error_code") == "KB_CONFIG_INVALID" else "yellow",
            markup=False,
            highlight=False,
        )

    if health.get("type_name_drift_total"):
        console.print(
            markup_line(
                "[yellow]Type name drift: {} group(s)[/yellow]", health["type_name_drift_total"]
            )
        )
        for group in health["type_name_drift"][:10]:
            names = ", ".join(f"{r['type']} ({r['count']})" for r in group["spellings"][:10])
            console.print(markup_line("  • {}: {}", group["kb"], names), markup=False)
        if health["type_name_drift_total"] > 10:
            console.print("  ... use --format json for the bounded report and totals")

    if undeclared_types:
        total = sum(row["count"] for row in undeclared_types)
        console.print(
            markup_line(
                "[yellow]⚠ {} undeclared entry type(s) across {} entries — not in kb.yaml:[/yellow]",
                len(undeclared_types),
                total,
            )
        )
        for row in undeclared_types[:10]:
            console.print(
                markup_line("  • {}: type='{}' ({} entries)", row["kb"], row["type"], row["count"])
            )
        if len(undeclared_types) > 10:
            console.print(markup_line("  ... and {} more", len(undeclared_types) - 10))

    if missing_required:
        console.print(
            markup_line(
                "[yellow]⚠ {} entries missing required fields:[/yellow]", len(missing_required)
            )
        )
        for row in missing_required[:10]:
            console.print(
                markup_line(
                    "  • {}/{} (type={}): missing {}",
                    row["kb"],
                    row["id"],
                    row["type"],
                    row["missing"],
                )
            )
        if len(missing_required) > 10:
            console.print(markup_line("  ... and {} more", len(missing_required) - 10))

    if subdirectory_mismatches:
        console.print(
            markup_line(
                "[yellow]⚠ {} entries in the wrong subdirectory (writer hint, not enforced):[/yellow]",
                len(subdirectory_mismatches),
            )
        )
        for row in subdirectory_mismatches[:10]:
            console.print(
                path_line(
                    markup_line(
                        "  • {}/{} (type={}): expected '", row["kb"], row["id"], row["type"]
                    ),
                    row["declared_subdirectory"],
                    "/', found '",
                )
                + path_line("", row["actual_path"], "/'")
            )
        if len(subdirectory_mismatches) > 10:
            console.print(markup_line("  ... and {} more", len(subdirectory_mismatches) - 10))

    if malformed_frontmatter:
        console.print(
            markup_line(
                "[yellow]⚠ {} file(s) with malformed frontmatter (skipped — fix the YAML to index them):[/yellow]",
                len(malformed_frontmatter),
            )
        )
        for row in malformed_frontmatter[:10]:
            console.print(
                path_line(
                    markup_line("  • {}: ", row["kb"]),
                    row["path"],
                    markup_line(" — {}", row["error"]),
                )
            )
        if len(malformed_frontmatter) > 10:
            console.print(markup_line("  ... and {} more", len(malformed_frontmatter) - 10))

    if double_spellings:
        # Andon #994: `metadata.k` is a second spelling of `k`; a file that
        # spells a field twice is read at one spelling and refused for update.
        console.print(
            markup_line(
                "[yellow]⚠ {} field(s) spelled twice in one file (the top-level spelling is read; no update reaches the field until one spelling is removed):[/yellow]",
                len(double_spellings),
            )
        )
        for row in double_spellings[:10]:
            console.print(
                markup_line(
                    "  • {}/{}: {} as {}",
                    row["kb"],
                    row["id"],
                    row["field"],
                    ", ".join(row["spellings"]),
                )
            )
        if len(double_spellings) > 10:
            console.print(markup_line("  ... and {} more", len(double_spellings) - 10))

    if unmodellable_frontmatter:
        # #760 (b): no write reaches these files; said here, with the line,
        # so they are never invisible.
        console.print(
            markup_line(
                "[yellow]⚠ {} file(s) whose frontmatter Pyrite cannot model (no update reaches them; fix the key by hand):[/yellow]",
                len(unmodellable_frontmatter),
            )
        )
        for row in unmodellable_frontmatter[:10]:
            console.print(
                path_line(
                    markup_line("  • {}: ", row["kb"]),
                    row["path"],
                    markup_line(":{} — {}", row["line"], row["reason"]),
                )
            )
        if len(unmodellable_frontmatter) > 10:
            console.print(markup_line("  ... and {} more", len(unmodellable_frontmatter) - 10))

    if invalid_statuses:
        console.print(
            markup_line(
                "[yellow]⚠ {} entries with an invalid status (not in the type's declared enum):[/yellow]",
                len(invalid_statuses),
            )
        )
        for row in invalid_statuses[:10]:
            allowed = ", ".join(row.get("allowed", [])) or "(see schema)"
            console.print(
                markup_line(
                    "  • {}/{} ({}): status='{}' — allowed: {}",
                    row["kb"],
                    row["id"],
                    row["type"],
                    row["status"],
                    allowed,
                )
            )
        if len(invalid_statuses) > 10:
            console.print(markup_line("  ... and {} more", len(invalid_statuses) - 10))

    if off_list_values:
        console.print(
            markup_line(
                "[yellow]⚠ {} off-list value(s) (not in the field's declared enum):[/yellow]",
                len(off_list_values),
            )
        )
        for row in off_list_values[:10]:
            allowed = ", ".join(str(a) for a in row.get("allowed", [])) or "(see schema)"
            console.print(
                markup_line(
                    "  • {}/{} ({}): {}={} \\[{}] — allowed: {}",
                    row["kb"],
                    row["id"],
                    row["type"],
                    row["field"],
                    repr(row["value"]),
                    row["severity"],
                    allowed,
                )
            )
        if len(off_list_values) > 10:
            console.print(markup_line("  ... and {} more", len(off_list_values) - 10))

    if duplicates:
        console.print(
            markup_line(
                "[red]{} id(s) held by more than one file (the first path is indexed; the rest are not):[/red]",
                len(duplicates),
            )
        )
        for line in _duplicate_lines(list(duplicates)):
            console.print(markup_line("  • {}", line), markup=False, highlight=False)

    unreadable_kbs = health.get("unreadable_kbs", [])
    if unreadable_kbs:
        console.print(
            markup_line("[red]Unreadable knowledge bases ({}):[/red]", len(unreadable_kbs))
        )
        for item in unreadable_kbs:
            console.print(markup_line("  {}: {}", item["kb"], item["error"]))
    unreadable_folders = health.get("unreadable_folders", [])
    if unreadable_folders:
        console.print(
            markup_line(
                "[red]Unreadable folders ({}; the rows under them are kept):[/red]",
                len(unreadable_folders),
            )
        )
        for item in unreadable_folders[:10]:
            console.print(
                markup_line("  {}: {}", item["kb"], item["path"]), markup=False, highlight=False
            )
        if len(unreadable_folders) > 10:
            console.print(markup_line("  ... and {} more", len(unreadable_folders) - 10))
    undetermined_ids = health.get("undetermined_ids", [])
    if undetermined_ids:
        console.print(
            markup_line(
                "[yellow]⚠ {} file(s) whose id: is a list or a mapping (no entry has such an id):[/yellow]",
                len(undetermined_ids),
            )
        )
        for item in undetermined_ids[:10]:
            console.print(markup_line("  {}: {}", item["kb"], item["fix"]), markup=False)
        if len(undetermined_ids) > 10:
            console.print(markup_line("  ... and {} more", len(undetermined_ids) - 10))
    unreadable_files = health.get("unreadable_files", [])
    if unreadable_files:
        console.print(markup_line("[red]Unreadable files ({}):[/red]", len(unreadable_files)))
        for item in unreadable_files[:10]:
            console.print(
                markup_line("  {}: {} \x14 {}", item["kb"], item["path"], item["error"]),
                markup=False,
            )
        if len(unreadable_files) > 10:
            console.print(markup_line("  ... and {} more", len(unreadable_files) - 10))

    orphaned_entries = health.get("orphaned_entries", [])
    if orphaned_entries:
        console.print(markup_line("[red]Orphaned index entries ({}):[/red]", len(orphaned_entries)))
        for item in orphaned_entries[:10]:
            replacement = f" (now {item['replacement_id']})" if item.get("replacement_id") else ""
            console.print(
                markup_line("  {}/{}: {}{}", item["kb"], item["id"], item["path"], replacement),
                markup=False,
            )
        if len(orphaned_entries) > 10:
            console.print(markup_line("  ... and {} more", len(orphaned_entries) - 10))

    if health["missing_files"]:
        console.print(markup_line("[red]Missing files ({}):[/red]", len(health["missing_files"])))
        for item in health["missing_files"][:10]:
            console.print(markup_line("  • {}/{}", item["kb"], item["id"]))
        if len(health["missing_files"]) > 10:
            console.print(markup_line("  ... and {} more", len(health["missing_files"]) - 10))

    if health["unindexed_files"]:
        console.print(
            markup_line("[yellow]Unindexed files ({}):[/yellow]", len(health["unindexed_files"]))
        )
        for item in health["unindexed_files"][:10]:
            console.print(markup_line("  • {}/{}", item["kb"], item["id"]))
        if len(health["unindexed_files"]) > 10:
            console.print(markup_line("  ... and {} more", len(health["unindexed_files"]) - 10))

    if health["stale_entries"]:
        console.print(
            markup_line("[yellow]Stale entries ({}):[/yellow]", len(health["stale_entries"]))
        )
        for item in health["stale_entries"][:10]:
            console.print(markup_line("  • {}/{}", item["kb"], item["id"]))
        if len(health["stale_entries"]) > 10:
            console.print(markup_line("  ... and {} more", len(health["stale_entries"]) - 10))

    content_changed = health.get("content_changed", [])
    if content_changed:
        console.print(
            markup_line(
                "[yellow]Content changed, mtime unchanged ({}):[/yellow]", len(content_changed)
            )
        )
        for item in content_changed[:10]:
            console.print(markup_line("  • {}/{}", item["kb"], item["id"]))
        if len(content_changed) > 10:
            console.print(markup_line("  ... and {} more", len(content_changed) - 10))

    console.print("\nRun 'pyrite index sync' to fix issues.")


@index_app.command("reconcile")
def index_reconcile(
    kb_name: str = typer.Argument(..., help="KB to reconcile"),
    apply: bool = typer.Option(False, "--apply", help="Execute moves (default is dry-run)"),
):
    """Move files to match their templated subdirectories."""
    from ..services.kb_service import KBService

    config, db = get_config_and_db()
    require_kb(config, kb_name, db=db, output_format="rich")
    kb_config = config.get_kb(kb_name)
    if not kb_config:
        cli_error(
            f"KB '{kb_name}' not found",
            error_code="KB_NOT_FOUND",
            suggestion="run `pyrite kb list` to see available KBs",
        )

    result = KBService(config, db).reconcile_templated_subdirectories(kb_name, apply=apply)
    for entry_id, error in result.errors:
        console.print(markup_line("[yellow]Could not reconcile {}:[/yellow] {}", entry_id, error))
    # Checked, and left in place: the user's link would point at nothing (#1262).
    for entry_id, why in result.kept:
        console.print(
            markup_line("[yellow]Kept in place {}:[/yellow] {}", entry_id, why),
            markup=True,
            highlight=False,
        )

    if not result.moves:
        if not result.errors and not result.kept:
            console.print("[green]All templated subdirectories match.[/green]")
        else:
            parts = []
            if result.kept:
                parts.append(
                    f"{len(result.kept)} misplaced file(s) stay where they are because an "
                    "in-KB link names each"
                )
            if result.errors:
                parts.append(f"{len(result.errors)} entry path(s) could not be checked")
            console.print(markup_line("[yellow]No moves planned; {}.[/yellow]", "; ".join(parts)))
        if result.errors or result.kept:
            # Not everything asked for was done: a file stays misplaced
            # (#1262), or a path could not be checked.
            raise typer.Exit(PARTIAL_EXIT)
        return

    table = Table(title=("\\[DRY RUN] " if not apply else "") + "Files to move")
    table.add_column("Entry ID", style="cyan")
    table.add_column("Current Path")
    table.add_column("Target Path")
    for entry_id, current, target in result.moves:
        try:
            current_rel = str(current.relative_to(kb_config.path))
        except ValueError:
            current_rel = str(current)
        try:
            target_rel = str(target.relative_to(kb_config.path))
        except ValueError:
            target_rel = str(target)
        table.add_row(literal(entry_id), literal(current_rel), literal(target_rel))
    console.print(table)
    console.print(markup_line("\nTotal: {} file(s) to move", len(result.moves)))

    if not apply:
        console.print("\n[yellow]Dry run. Use --apply to execute moves.[/yellow]")
        if result.errors or result.kept:
            raise typer.Exit(PARTIAL_EXIT)
        return

    if result.read_only:
        console.print("[red]Cannot move files in a read-only KB.[/red]")
        raise typer.Exit(1)

    console.print(markup_line("\n[green]Moved {} file(s).[/green]", result.moved))
    console.print("The index was updated for successfully moved files.")
    # Moves that failed, and files kept in place for a link, were reported
    # above; some moved, some did not.
    exit_unless_whole(len(result.errors) + len(result.kept), result.moved)


@index_app.command("jobs")
def index_jobs():
    """List active and recent index jobs."""
    from ..services.index_worker import IndexWorker

    config, db = get_config_and_db()
    worker = IndexWorker(db, config)

    # Show recent jobs (active and completed)
    jobs = worker.get_recent_jobs()

    if not jobs:
        console.print("[dim]No index jobs found.[/dim]")
        return

    table = Table(title="Index Jobs")
    table.add_column("Job ID", style="cyan")
    table.add_column("KB")
    table.add_column("Operation")
    table.add_column("Status")
    table.add_column("Progress")
    table.add_column("Results")
    table.add_column("Created")

    for job in jobs:
        status_style = {
            "pending": "yellow",
            "running": "blue",
            "completed": "green",
            "failed": "red",
        }.get(job["status"], "")

        progress = ""
        if job["progress_total"]:
            progress = f"{job['progress_current']}/{job['progress_total']}"

        result_parts = []
        if job["added"]:
            result_parts.append(f"+{job['added']}")
        if job["updated"]:
            result_parts.append(f"~{job['updated']}")
        if job["removed"]:
            result_parts.append(f"-{job['removed']}")
        results_str = " ".join(result_parts) if result_parts else ""

        if job["error"]:
            results_str = job["error"][:40]

        table.add_row(
            literal(job["job_id"]),
            literal(job["kb_name"] or "all"),
            literal(job["operation"]),
            markup_line(f"[{status_style}]{{}}[/{status_style}]", job["status"]),
            literal(progress),
            literal(results_str),
            literal(job["created_at"][:19] if job["created_at"] else ""),
        )

    console.print(table)
