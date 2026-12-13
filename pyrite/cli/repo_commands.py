"""
Repository CLI Commands — Phase 7 collaboration.

Extended repo management: subscribe, fork, sync, unsubscribe, status.
"""

import typer
from rich.table import Table

from ..config import load_config
from ..utils.errors import cli_error
from .output import cli_console, emit, literal, markup_line, path_line, validate_output_format

repo_collab_app = typer.Typer(help="Repository collaboration commands")
console = cli_console()


def _format_output(data: dict, fmt: str) -> str | None:
    from .output import format_output

    return format_output(data, fmt)


def _get_db_and_services():
    """Helper to create DB and service instances."""
    from ..services.repo_service import RepoService
    from ..services.user_service import UserService
    from .context import open_index_db

    config = load_config()
    db = open_index_db(config)
    user_service = UserService(db)
    repo_service = RepoService(config, db, user_service=user_service)
    repo_service.scrub_workspace_remotes()
    return config, db, repo_service, user_service


def refuse_registration(result: dict, default_code: str) -> None:
    """Render a refused subscribe or fork and exit: the service's code when
    it is one REST shows too (`PUBLIC_REPO_ERROR_CODES`, the one set both
    read), else the command's default, as REST falls back to its own; what
    an incomplete unwind left is named in the message and, for machine
    readers, in ``left_behind``. Shared with ``pyrite-admin repo
    subscribe|fork``."""
    from ..services.repo_service import PUBLIC_REPO_ERROR_CODES

    code = result.get("error_code")
    left_behind = result.get("left_behind")
    cli_error(
        result.get("error", "Unknown error"),
        error_code=code if code in PUBLIC_REPO_ERROR_CODES else default_code,
        retryable=result.get("retryable", True),
        extra={"left_behind": left_behind} if left_behind is not None else None,
    )


@repo_collab_app.command("subscribe")
def repo_subscribe(
    url: str = typer.Argument(..., help="GitHub repository URL"),
    name: str | None = typer.Option(None, "--name", "-n", help="Override repo name"),
    branch: str = typer.Option("main", "--branch", "-b", help="Branch to clone"),
):
    """Subscribe to a remote repository (shallow clone, read-only)."""
    config, db, repo_service, _ = _get_db_and_services()
    try:
        console.print(markup_line("[dim]Subscribing to {}...[/dim]", url))
        result = repo_service.subscribe(url, name=name, branch=branch)

        if result["success"]:
            console.print(markup_line("[green]Subscribed to {}[/green]", result["repo"]))
            console.print(path_line("  Path: ", result["path"]))
            console.print(markup_line("  KBs discovered: {}", len(result["kbs"])))
            for kb in result["kbs"]:
                console.print(markup_line("    - {}", kb))
            console.print(markup_line("  Entries indexed: {}", result["entries_indexed"]))
            if result.get("unreadable_folders"):
                from ..utils.errors import exit_unless_whole
                from .index_commands import _print_unreadable_folders

                _print_unreadable_folders(result, indent="  ", out=console)
                exit_unless_whole(len(result["unreadable_folders"]), result["entries_indexed"])
        else:
            refuse_registration(result, "SUBSCRIBE_FAILED")
    finally:
        db.close()


@repo_collab_app.command("fork")
def repo_fork(
    url: str = typer.Argument(..., help="GitHub repository URL to fork"),
):
    """Fork a repo on GitHub, clone the fork, and set up upstream tracking."""
    config, db, repo_service, _ = _get_db_and_services()
    try:
        console.print(markup_line("[dim]Forking {}...[/dim]", url))
        result = repo_service.fork_and_subscribe(url)

        if result["success"]:
            console.print(markup_line("[green]Forked and cloned {}[/green]", result["repo"]))
            console.print(path_line("  Path: ", result["path"]))
            console.print(markup_line("  Upstream: {}", result.get("upstream", "N/A")))
            if result.get("kbs"):
                console.print(markup_line("  KBs: {}", ", ".join(result["kbs"])))
        else:
            refuse_registration(result, "FORK_FAILED")
    finally:
        db.close()


@repo_collab_app.command("sync")
def repo_sync(
    name: str | None = typer.Argument(None, help="Repository to sync (all if omitted)"),
):
    """Sync repositories: pull + re-index changed files with attribution."""
    config, db, repo_service, _ = _get_db_and_services()
    try:
        console.print("[dim]Syncing...[/dim]")
        result = repo_service.sync(repo_name=name)

        if not result["success"]:
            cli_error(
                result.get("error", "Unknown error"),
                error_code="SYNC_FAILED",
                retryable=True,
            )

        repos = result.get("repos", {})
        unreadable_count = 0
        for repo_name, info in repos.items():
            if info["success"]:
                console.print(markup_line("[green]{}:[/green] {}", repo_name, info["message"]))
                if info.get("changes", 0) > 0:
                    console.print(markup_line("  Changed files: {}", info["changes"]))
                    console.print(markup_line("  Re-indexed: {}", info.get("reindexed", 0)))
                if info.get("unreadable_folders"):
                    from .index_commands import _print_unreadable_folders

                    _print_unreadable_folders(info, indent="  ", out=console)
                    unreadable_count += len(info["unreadable_folders"])
            else:
                console.print(markup_line("[red]{}:[/red] {}", repo_name, info["error"]))
        from ..utils.errors import exit_unless_whole

        failed = sum(1 for info in repos.values() if not info["success"])
        exit_unless_whole(failed + unreadable_count, len(repos) - failed)
    finally:
        db.close()


@repo_collab_app.command("unsubscribe")
def repo_unsubscribe(
    name: str = typer.Argument(..., help="Repository name to unsubscribe from"),
    delete_files: bool = typer.Option(False, "--delete-files", help="Also delete cloned files"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
):
    """Remove a repository from the workspace."""
    if not force:
        msg = f"Unsubscribe from '{name}'?"
        if delete_files:
            msg += " (files will be deleted)"
        if not typer.confirm(msg):
            raise typer.Abort()

    config, db, repo_service, _ = _get_db_and_services()
    try:
        result = repo_service.unsubscribe(name, delete_files=delete_files)

        if result["success"]:
            console.print(markup_line("[green]Unsubscribed from {}[/green]", result["repo"]))
            if result["kbs_removed"]:
                console.print(markup_line("  KBs removed: {}", ", ".join(result["kbs_removed"])))
        else:
            cli_error(
                result["error"],
                error_code="UNSUBSCRIBE_FAILED",
            )
    finally:
        db.close()


@repo_collab_app.command("status")
def repo_status(
    name: str = typer.Argument(..., help="Repository name"),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, yaml",
    ),
):
    """Show detailed status for a repository."""
    config, db, repo_service, _ = _get_db_and_services()
    try:
        status = repo_service.get_repo_status(name)

        if not status.get("name"):
            cli_error(
                status.get("error", f"Repository not found: {name}"),
                output_format,
                error_code="REPO_NOT_FOUND",
                suggestion="run `pyrite repo list` to see subscribed repos",
            )

        formatted = _format_output(status, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            return

        console.print(markup_line("\n[bold cyan]{}[/bold cyan]", status["name"]))
        console.print(path_line("  Path: ", status["local_path"]))
        if status.get("remote_url"):
            console.print(markup_line("  Remote: {}", status["remote_url"]))
        if status.get("current_branch"):
            console.print(markup_line("  Branch: {}", status["current_branch"]))
        if status.get("head_commit"):
            console.print(markup_line("  HEAD: {}", status["head_commit"][:12]))
        if status.get("last_synced"):
            console.print(markup_line("  Last synced: {}", status["last_synced"]))
        if status.get("is_fork"):
            console.print(markup_line("  Fork of: repo ID {}", status.get("upstream_repo_id")))

        console.print(markup_line("\n  KBs: {}", status.get("kb_count", 0)))
        for kb_name in status.get("kb_names", []):
            count = repo_service.kb_entry_count(kb_name)
            console.print(markup_line("    - {} ({} entries)", kb_name, count))

        contributors = status.get("contributors", [])
        if contributors:
            console.print(markup_line("\n  Contributors: {}", len(contributors)))
            for c in contributors[:10]:
                login = c.get("author_github_login") or c["author_name"]
                console.print(markup_line("    - {} ({} commits)", login, c["commits"]))
    finally:
        db.close()


@repo_collab_app.command("list")
def repo_list_extended(
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, yaml",
    ),
):
    """List all repositories with sync status."""
    config, db, repo_service, _ = _get_db_and_services()
    try:
        repos = repo_service.list_repos()

        if not repos:
            # Fall back to config-based listing
            config = load_config()
            if not config.repositories:
                console.print("[yellow]No repositories configured.[/yellow]")
                console.print("Subscribe with: pyrite repo subscribe <url>")
                return

        formatted = _format_output({"repos": repos}, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            return

        table = Table(title="Repositories")
        table.add_column("Name", style="cyan")
        table.add_column("Path")
        table.add_column("Remote")
        table.add_column("Fork?")
        table.add_column("Last Sync")
        table.add_column("KBs")

        for repo in repos:
            remote = repo.get("remote_url", "-") or "-"
            if len(remote) > 45:
                remote = remote[:42] + "..."
            is_fork = "Yes" if repo.get("is_fork") else "-"
            last_synced = repo.get("last_synced", "-") or "-"
            if last_synced != "-" and len(last_synced) > 19:
                last_synced = last_synced[:19]

            kb_count = len(repo_service.repo_kb_names(repo["id"]))

            table.add_row(
                literal(repo["name"]),
                literal(str(repo["local_path"])),
                literal(remote),
                literal(is_fork),
                literal(last_synced),
                literal(str(kb_count)),
            )

        console.print(table)
    finally:
        db.close()
