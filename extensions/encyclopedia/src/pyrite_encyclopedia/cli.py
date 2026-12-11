"""Encyclopedia CLI commands."""

from datetime import UTC, datetime

import typer
from rich.table import Table

from pyrite.arguments import WIKI_REVIEW_ACTION
from pyrite.cli.arguments import typer_bounds
from pyrite.cli.context import require_entry_kb, require_kb
from pyrite.cli.output import cli_console, literal, markup_line
from pyrite.config import load_config

wiki_app = typer.Typer(help="Encyclopedia (wiki) commands")
console = cli_console()


@wiki_app.command("review")
def wiki_review(
    entry_id: str = typer.Argument(..., help="Article entry ID"),
    action: str = typer.Argument(
        ..., **typer_bounds(WIKI_REVIEW_ACTION), help="Action: approve, reject, or comment"
    ),
    comment: str = typer.Option("", "--comment", "-c", help="Review comment"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    user: str = typer.Option("local", "--user", "-u", help="Reviewer ID"),
):
    """Submit a review for an article."""
    from pyrite.storage.database import PyriteDB

    config = load_config()

    require_kb(config, kb_name, output_format="rich")
    # The review row names the entry's KB, never '' (#911).
    kb_name = require_entry_kb(entry_id, kb_name, entry_type="article", output_format="rich")
    db = PyriteDB(config.settings.index_path)

    try:
        now = datetime.now(UTC).isoformat()
        db._raw_conn.execute(
            """INSERT INTO encyclopedia_review
               (entry_id, kb_name, reviewer_id, status, comments, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (entry_id, kb_name, user, action, comment, now),
        )
        db._raw_conn.commit()

        if action == "approve":
            console.print(markup_line("[green]Approved {}[/green]", entry_id))
            console.print("[dim]Update review_status to 'published' to complete.[/dim]")
        elif action == "reject":
            console.print(markup_line("[yellow]Rejected {}[/yellow]", entry_id))
            console.print("[dim]Update review_status to 'draft' to send back.[/dim]")
        else:
            console.print(markup_line("[blue]Comment added to {}[/blue]", entry_id))
    finally:
        db.close()


def _validate_quality(value: str | None) -> str | None:
    """Callback for the level argument: refuse an unknown level as a usage error
    (exit 2), before anything is read or written. ``QUALITY_LEVELS`` stays the
    one list; the MCP handler reads it too."""
    from .entry_types import QUALITY_LEVELS

    if value is None or value in QUALITY_LEVELS:
        return value
    raise typer.BadParameter(
        f"unknown quality {value!r}; choose one of: {', '.join(QUALITY_LEVELS)}"
    )


@wiki_app.command("quality")
def wiki_quality(
    entry_id: str = typer.Argument(..., help="Article entry ID"),
    new_quality: str | None = typer.Argument(
        None,
        help="New quality level, written to the article's quality field",
        callback=_validate_quality,
    ),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
):
    """Assess or set article quality level."""
    from pyrite.storage.database import PyriteDB

    config = load_config()

    require_kb(config, kb_name, output_format="rich")
    db = PyriteDB(config.settings.index_path)

    try:
        if new_quality:
            from pyrite.exceptions import PyriteError
            from pyrite.services.kb_service import KBService
            from pyrite.utils.errors import cli_error_from

            # The one KB that holds the id: a missing id is NOT_FOUND and an id in
            # two KBs is AMBIGUOUS, as on the read path below.
            home = require_entry_kb(entry_id, kb_name, entry_type="article", output_format="rich")
            try:
                updated = KBService(config, db).update_entry(entry_id, home, quality=new_quality)
            except PyriteError as e:  # read-only KB, validation, lock timeout
                cli_error_from(e, "rich")
            console.print(
                markup_line("[green]Quality for {} set to {}[/green]", entry_id, updated.quality)
            )
        else:
            # Show current quality from index, in the one KB that holds the
            # id (#911: a loop over config.yaml picked the first KB and
            # skipped registry-only ones).
            home = require_entry_kb(entry_id, kb_name, entry_type="article", output_format="rich")
            entry = db.get_entry(entry_id, home)

            if entry:
                import json

                meta = {}
                if entry.get("metadata"):
                    try:
                        meta = (
                            json.loads(entry["metadata"])
                            if isinstance(entry["metadata"], str)
                            else entry["metadata"]
                        )
                    except (json.JSONDecodeError, TypeError):
                        pass
                quality = meta.get("quality", entry.get("quality", "stub"))
                review = meta.get("review_status", entry.get("review_status", "draft"))
                console.print(
                    markup_line("[bold cyan]{}[/bold cyan]", entry.get("title", entry_id))
                )
                console.print(markup_line("  Quality: [yellow]{}[/yellow]", quality))
                console.print(markup_line("  Review status: {}", review))
            else:
                console.print(markup_line("[red]Error:[/red] Entry '{}' not found", entry_id))
                raise typer.Exit(1)
    finally:
        db.close()


@wiki_app.command("stats")
def wiki_stats(
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
):
    """Show quality distribution and review queue length."""
    from pyrite.storage.database import PyriteDB

    config = load_config()
    require_kb(config, kb_name, output_format="rich")
    db = PyriteDB(config.settings.index_path)

    try:
        import json

        # Get all articles
        query = "SELECT * FROM entry WHERE entry_type = 'article'"
        params: list = []
        if kb_name:
            query += " AND kb_name = ?"
            params.append(kb_name)

        rows = db._raw_conn.execute(query, params).fetchall()

        quality_counts: dict[str, int] = {}
        review_counts: dict[str, int] = {}

        for row in rows:
            meta = {}
            if row["metadata"]:
                try:
                    meta = json.loads(row["metadata"])
                except (json.JSONDecodeError, TypeError):
                    pass
            q = meta.get("quality", "stub")
            r = meta.get("review_status", "draft")
            quality_counts[q] = quality_counts.get(q, 0) + 1
            review_counts[r] = review_counts.get(r, 0) + 1

        total = len(rows)
        if total == 0:
            console.print("[dim]No articles found.[/dim]")
            return

        # Quality distribution
        qt = Table(title="Quality Distribution")
        qt.add_column("Quality", style="cyan")
        qt.add_column("Count", justify="right")
        qt.add_column("Percentage", justify="right")

        from .entry_types import QUALITY_LEVELS

        for level in QUALITY_LEVELS:
            count = quality_counts.get(level, 0)
            pct = (count / total * 100) if total > 0 else 0
            qt.add_row(literal(level), literal(str(count)), markup_line("{}%", format(pct, ".0f")))
        console.print(qt)

        # Review queue
        queue_len = review_counts.get("under_review", 0)
        console.print(markup_line("\n[bold]Review queue:[/bold] {} article(s)", queue_len))
        console.print(markup_line("[bold]Total articles:[/bold] {}", total))
    finally:
        db.close()


@wiki_app.command("stubs")
def wiki_stubs(
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB name"),
    limit: int = typer.Option(20, "--limit", "-n", min=1, help="Number of results"),
):
    """List stub articles needing expansion."""
    from pyrite.storage.database import PyriteDB

    config = load_config()
    require_kb(config, kb_name, output_format="rich")
    db = PyriteDB(config.settings.index_path)

    try:
        import json

        query = "SELECT * FROM entry WHERE entry_type = 'article'"
        params: list = []
        if kb_name:
            query += " AND kb_name = ?"
            params.append(kb_name)
        query += " ORDER BY created_at ASC"

        rows = db._raw_conn.execute(query, params).fetchall()

        stubs = []
        for row in rows:
            meta = {}
            if row["metadata"]:
                try:
                    meta = json.loads(row["metadata"])
                except (json.JSONDecodeError, TypeError):
                    pass
            if meta.get("quality", "stub") == "stub":
                stubs.append(row)
            if len(stubs) >= limit:
                break

        if not stubs:
            console.print("[green]No stubs found — all articles have been expanded.[/green]")
            return

        table = Table(title="Stub Articles")
        table.add_column("ID", style="cyan")
        table.add_column("Title")
        table.add_column("KB", style="dim")
        table.add_column("Created", style="dim")

        for row in stubs:
            table.add_row(
                literal(row["id"]),
                literal(row["title"]),
                literal(row["kb_name"]),
                literal(str(row["created_at"] or "")[:10]),
            )

        console.print(table)
        console.print(markup_line("\n[dim]{} stub(s) found[/dim]", len(stubs)))
    finally:
        db.close()
