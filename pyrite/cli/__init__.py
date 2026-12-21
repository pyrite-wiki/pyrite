"""
pyrite CLI

Command-line interface for managing knowledge bases.
Split into submodules for maintainability:
- entry_commands: Entry CRUD (get, create, add, update, delete, link)
- browse_commands: Read-only browsing/discovery (list-entries, batch-read, orient, recent, timeline, tags, backlinks)
- kb_commands: Knowledge base management (list, add, remove, discover, validate)
- index_commands: Search index management (build, sync, stats, embed, health)
- search_commands: Search command with file fallback
- repo_commands: Repository collaboration (subscribe, fork, sync, unsubscribe, status)
"""

import json as _json
import logging
import sys
from pathlib import Path

import typer
from rich.table import Table

from ..arguments import QA_SEVERITY
from ..config import (
    Repository,
    auto_discover_kbs,
    current_config_file,
    load_config,
    open_registration_warning,
    save_config,
    unauthenticated_bind_warning,
)
from ..exceptions import (
    PyriteError,
)
from ..logging import configure_entry_point_logging
from ..utils.errors import PyriteCLIGroup, cli_error, exit_unless_whole
from .agent_instructions import skill_app
from .arguments import typer_bounds
from .browse_commands import register_browse_commands
from .collection_commands import collections_app
from .context import cli_context, get_config_and_db, open_index_db, require_kb
from .db_commands import db_app
from .entry_commands import register_entry_commands
from .export_commands import export_app
from .extension_commands import extension_app
from .ids_commands import ids_app
from .index_commands import index_app
from .init_command import init_kb
from .kb_commands import kb_app
from .kb_meta_commands import ProposalRenderer, kb_meta_app
from .link_commands import links_app
from .mcp_setup_command import MCP_CHECK_OK, mcp_setup, mcp_tool_counts
from .output import (
    cli_console,
    emit,
    literal,
    markup_line,
    output_format_choice,
    path_line,
    validate_output_format,
)
from .protocol_commands import protocol_app
from .qa_commands import qa_app
from .repo_commands import repo_collab_app
from .schema_commands import schema_app
from .search_commands import register_search_command
from .task_commands import task_app

logger = logging.getLogger(__name__)

# The one-line description, as the README gives it. Defined once: `--help`
# prints it, and the callback below carries no docstring of its own.
TAGLINE = "Knowledge-as-Code for humans and AI agents."


class _LazyPluginTyper(typer.Typer):
    """Mount plugin CLI groups when the app is resolved, not while importing.

    Every extension's ``cli.py`` imports ``pyrite.cli`` helpers at module top.
    Mounting the plugin groups here, at the bottom of this module's import,
    asked such a plugin for its Typer app before that module had defined it;
    the import failed, the group vanished, and whether it existed depended on
    which module the process imported first (#1000, #1109). The first consumer
    that resolves the app mounts the groups instead, by which point every
    plugin module that triggered this import has finished.
    """

    _plugins_ready = False
    _plugins_mounted = False

    def __init__(self, *args, **kwargs):
        self._groups: list = []
        super().__init__(*args, **kwargs)

    @property
    def registered_groups(self) -> list:  # type: ignore[override]
        if self._plugins_ready and not self._plugins_mounted:
            self._plugins_mounted = True
            self._mount_plugin_cli()
        return self._groups

    @registered_groups.setter
    def registered_groups(self, value: list) -> None:
        self._groups = value

    def _mount_plugin_cli(self) -> None:
        try:
            from ..plugins import get_registry

            registry = get_registry()
            commands = registry.get_all_cli_commands()
            # A plugin whose get_cli_commands raised would vanish from `app`;
            # say so on stderr rather than only in a logger nobody listens to
            # (#900).
            # A refused type mapping (#468) leaves that core type stored as
            # named: say so too, or the dropped mapping is invisible.
            for plugin, method, exc in registry.aggregate_failures:
                if method == "get_cli_commands":
                    print(
                        f"pyrite: plugin '{plugin}' CLI commands are unavailable: "
                        f"{exc.type_name}: {exc.text(local=True)}",
                        file=sys.stderr,
                    )
                elif method == "get_type_mappings":
                    print(
                        f"pyrite: plugin '{plugin}' type mappings refused: "
                        f"{exc.type_name}: {exc.text(local=True)}",
                        file=sys.stderr,
                    )
            for name, command in commands:
                if hasattr(command, "registered_commands"):
                    # It's a Typer app -- register as sub-app
                    self.add_typer(command, name=name)
                else:
                    # It's a single command callback
                    self.command(name)(command)
        except Exception:
            logging.getLogger(__name__).warning("Plugin CLI loading failed", exc_info=True)


class _MainCLIGroup(PyriteCLIGroup):
    """Keep the root's outcome checks and render a successful proposal as pasteable YAML."""

    @staticmethod
    def _decide(guard, fmt, result, raised, outcome_fmt=None, refusal_fmt=None):
        answer = PyriteCLIGroup._decide(guard, fmt, result, raised, outcome_fmt, refusal_fmt)
        # Only a validated success can supply a snippet. Refusals and all other
        # commands keep the shared machine document, including its outcome.
        if outcome_fmt == "yaml" and answer.code == 0 and isinstance(result.rich, ProposalRenderer):
            answer.text = result.rich.yaml_document()
        return answer


app = _LazyPluginTyper(
    cls=_MainCLIGroup,
    name="pyrite",
    help=TAGLINE,
    no_args_is_help=True,
    epilog="New to a KB? Run `pyrite orient -k <kb-name>` first -- it summarizes "
    "types, tags, recent changes, and schema in one call.",
)
console = cli_console()


def _version_callback(value: bool) -> None:
    """Print the version and exit, before anything touches config or a KB.

    Raising `typer.Exit()` here rather than returning is what makes
    `pyrite --version` work with `no_args_is_help=True`: the callback runs
    before Typer decides a bare invocation should print help and exit 2.
    """
    if value:
        from pyrite import __version__

        console.print(__version__)
        raise typer.Exit()


@app.callback()
def _main(
    ctx: typer.Context,
    version: bool = typer.Option(
        None,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show the installed Pyrite version and exit.",
    ),
    # Declared only so `--help` lists it: `main()` removes -v/-vv before Typer
    # parses (pyrite.logging.split_verbosity), so this parameter is never read
    # and, under CliRunner (which skips main()), -v does nothing.
    verbose: int = typer.Option(
        0,
        "--verbose",
        "-v",
        count=True,
        help="Show progress on stderr: -v for INFO, -vv for DEBUG "
        "(any position; PYRITE_LOG_LEVEL sets it without a flag).",
    ),
) -> None:
    # No docstring: `TAGLINE` is the help text.
    # The CLI is the operator (`services.acting.OPERATOR`), bound explicitly
    # for the command it runs and released when it returns. A server it
    # starts unbinds it per request (`api.NobodyActingMiddleware`), and an MCP
    # call binds its own principal.
    from ..services.acting import OPERATOR, acting_as, local_process

    ctx.with_resource(acting_as(OPERATOR))
    # And the call is the local process (`services.acting.is_local_process`).
    ctx.with_resource(local_process(True))
    return None


def _get_svc():
    """Create a KBService instance for CLI commands.

    Deprecated: use cli_context() directly in new code.
    """
    from ..services.kb_service import KBService

    config = load_config()
    db = open_index_db(config)
    return KBService(config, db), db


def _cli_err(exc: Exception, fmt: str = "rich") -> None:
    """Emit a caught exception's own code, in the CLI's spelling, and exit.

    Always raises typer.Exit(1). The lookup is `cli_error_code`, the one
    table the CLI's refusal helpers read; the `isinstance` chain that used to
    live here answered a generic `ERROR` for every class it did not name, so
    `import` into a read-only KB answered `ERROR` instead of `KB_READ_ONLY`
    (#2239).
    """
    from ..utils.errors import cli_error_code

    cli_error(str(exc), fmt, error_code=cli_error_code(exc))


# Register sub-apps
kb_app.add_typer(kb_meta_app, name="meta")
app.add_typer(kb_app, name="kb")
app.add_typer(index_app, name="index")
app.add_typer(collections_app, name="collections")
app.add_typer(qa_app, name="qa")
app.add_typer(db_app, name="db")
app.add_typer(links_app, name="links")
app.add_typer(export_app, name="export")

# Repository management — collaboration app with subscribe/fork/sync/unsubscribe/status/list
# Plus legacy add/remove commands added below
app.add_typer(repo_collab_app, name="repo")

# Extension management
app.add_typer(extension_app, name="extension")
app.add_typer(schema_app, name="schema")
app.add_typer(protocol_app, name="protocol")

# Entry ids: list id-less files and pin them (#700, ADR-0042 decision 5)
app.add_typer(ids_app, name="ids")

# CLI-first agent skill installation (#2613)
app.add_typer(skill_app, name="skill")

# Init command (headless KB init)
app.command("init")(init_kb)

# Authentication commands
auth_app = typer.Typer(help="Authentication (GitHub OAuth)")
app.add_typer(auth_app, name="auth")

# Register search command
register_search_command(app)

# Entry CRUD commands (get, create, add, update, delete, link)
register_entry_commands(app)

# Browse/discovery commands (list-entries, batch-read, orient, recent, timeline, tags, backlinks)
register_browse_commands(app)

# Task management (core, not plugin)
app.add_typer(task_app, name="task")

# Plugin CLI groups mount on the first resolution of `app` (see
# `_LazyPluginTyper`), not here: this module may be importing because a
# plugin's own cli.py imported one of its helpers, and that module has not
# defined its Typer app yet (#1000, #1109).
app._plugins_ready = True


def _format_output(data: dict, fmt: str) -> str | None:
    from .output import format_output

    return format_output(data, fmt)


# =========================================================================
# CI command — CI/CD-optimized validation
# =========================================================================


@app.command("ci")
def ci_command(
    kb: str | None = typer.Option(None, "--kb", help="Validate specific KB"),
    output_format: str = typer.Option(
        "text",
        "--format",
        callback=output_format_choice("text", "json"),
        help="Output format: text or json",
    ),
    severity: str = typer.Option(
        "warning",
        "--severity",
        **typer_bounds(QA_SEVERITY),
        help="Minimum severity to fail on: error or warning; info fails as warning does "
        "and also lists info issues",
    ),
    tier: int = typer.Option(
        1,
        "--tier",
        min=1,
        max=2,
        help="Assessment tier: 1=structural, 2=structural plus the model-judged rubric "
        "(one model call per entry with judgment items; needs a configured model)",
    ),
):
    """CI/CD-optimized KB validation. Exits 0 on pass, 1 on failure.

    Validates knowledge base integrity and reports results in a format
    suitable for CI pipelines. Use --format json for machine-readable output.
    Use --tier 2 to include the model-judged rubric: its findings are warnings
    that count at the gate, and an entry the model did not answer for is an
    `evaluation_failed` error. With no model configured, --tier 2 is refused
    (AI_NOT_CONFIGURED); an out-of-range tier is refused as a usage error.

    Without --kb, every KB is validated: those in the config and those
    registered in the index (`pyrite kb add`). A KB whose folder is missing or
    unreadable fails with one `kb_unreadable` error, and the others are still
    validated.
    """
    from ..services.llm_service import LLMService
    from ..services.qa_service import QAService, require_qa_tier
    from ..utils.errors import cli_error_from

    config = load_config()

    err_format = "rich" if output_format == "text" else output_format

    # A tier that cannot run is refused before anything else, even with no
    # KB to validate: `ci` never says "pass" for a tier that did not run (#795).
    llm_service = LLMService(config.settings) if tier >= 2 else None
    try:
        require_qa_tier(
            tier, llm_available=lambda: bool(llm_service and llm_service.status()["configured"])
        )
    except PyriteError as exc:
        cli_error_from(exc, err_format)
    # Resolve KBs as the other commands do, DB-registered ones merged, so a
    # named KB's checks (schema, files, rubric) read its real config. A KB
    # that resolves to nothing is refused: the index alone cannot run them,
    # and validating nothing is not a pass (#795).
    config, db = get_config_and_db(config)
    try:
        # The one resolver (#952, #924): an unknown name or a shortname is
        # KB_NOT_FOUND with its hint, the same as every other command.
        require_kb(config, kb, db=db, output_format=err_format)

        # `config.knowledge_bases` is config.yaml only; `all_kbs()` adds the
        # `kb add` ones, the set `validate_all` sweeps. Zero KBs read is not a
        # pass (#960 item 15).
        if not config.all_kbs():
            cli_error_from(
                PyriteError(
                    "no KBs configured or registered, nothing was validated "
                    "(add one with `pyrite kb add`)"
                ),
                err_format,
                error_code="NO_KBS_TO_VALIDATE",
            )

        qa = QAService(config, db, llm_service=llm_service)
        from ..services.access_policy import UNSCOPED

        if kb:
            result = {"kbs": [qa.validate_kb(kb, readable_kbs=UNSCOPED, tier=tier)]}
        else:
            result = qa.validate_all(readable_kbs=UNSCOPED, tier=tier)

        # Aggregate results; the parser let through only a QA_SEVERITY value (#2301).
        severity_order = {"error": 0, "warning": 1, "info": 2}
        fail_threshold = severity_order[severity]

        kb_summaries = []
        total_entries = 0
        total_errors = 0
        total_warnings = 0

        for kb_result in result["kbs"]:
            kb_name = kb_result["kb_name"]
            entries = kb_result["total"]
            issues = kb_result["issues"]

            errors = [i for i in issues if i.get("severity") == "error"]
            warnings = [i for i in issues if i.get("severity") == "warning"]

            total_entries += entries
            total_errors += len(errors)
            total_warnings += len(warnings)

            kb_summaries.append(
                {
                    "kb_name": kb_name,
                    "entries": entries,
                    "errors": len(errors),
                    "warnings": len(warnings),
                    "issues": issues,
                }
            )

        # Determine pass/fail based on severity threshold
        has_failure = False
        if fail_threshold >= 0 and total_errors > 0:
            has_failure = True
        if fail_threshold >= 1:
            # Warnings fail CI unless a named rubric checker's action is configured to warn (#1166)
            failing_warnings = [
                i
                for s in kb_summaries
                for i in s["issues"]
                if i.get("severity") == "warning" and i.get("rubric_action") != "warn"
            ]
            if failing_warnings:
                has_failure = True

        result_str = "fail" if has_failure else "pass"

        if output_format == "json":
            json_output = {
                "kbs": [
                    {
                        "kb_name": s["kb_name"],
                        "entries": s["entries"],
                        "errors": s["errors"],
                        "warnings": s["warnings"],
                        "issues": [
                            {
                                "entry_id": i.get("entry_id", ""),
                                "severity": i.get("severity", "info"),
                                "rule": i.get("rule", ""),
                                "field": i.get("field", ""),
                                "message": i.get("message", ""),
                                **(
                                    {"rubric_action": i["rubric_action"]}
                                    if "rubric_action" in i
                                    else {}
                                ),
                            }
                            for i in s["issues"]
                            if severity_order.get(i.get("severity", "info"), 2) <= fail_threshold
                        ],
                    }
                    for s in kb_summaries
                ],
                "total_entries": total_entries,
                "total_errors": total_errors,
                "total_warnings": total_warnings,
                "result": result_str,
            }
            typer.echo(_json.dumps(json_output, indent=2))
        else:
            # Text output
            kb_count = len(kb_summaries)
            typer.echo(
                f"pyrite ci — {kb_count} KB{'s' if kb_count != 1 else ''}, "
                f"{total_entries} entries validated"
            )
            for s in kb_summaries:
                emit(
                    f"  {s['kb_name']}: {s['entries']} entries, "
                    f"{s['errors']} errors, {s['warnings']} warnings"
                )
                # Show individual issues at/above threshold
                for issue in s["issues"]:
                    sev = issue.get("severity", "info")
                    if severity_order.get(sev, 2) <= fail_threshold:
                        entry_id = issue.get("entry_id", "")
                        message = issue.get("message", "")
                        emit(f"    {sev.upper()}: {entry_id} — {message}")

            # Result line
            if has_failure:
                parts = []
                if total_errors > 0:
                    parts.append(f"{total_errors} error{'s' if total_errors != 1 else ''}")
                if fail_threshold >= 1 and total_warnings > 0:
                    parts.append(f"{total_warnings} warning{'s' if total_warnings != 1 else ''}")
                typer.echo(f"\nResult: FAIL ({', '.join(parts)})")
            else:
                typer.echo("\nResult: PASS")

        if has_failure:
            raise typer.Exit(1)
    finally:
        db.close()


# =============================================================================
# List command (top-level KB listing)
# =============================================================================


@app.command("list")
def list_kbs(
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """List all knowledge bases."""
    with cli_context() as (config, db, svc):
        kbs = svc.list_kbs()

        formatted = _format_output({"kbs": kbs, "total": len(kbs)}, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            return

        if not kbs:
            console.print("[yellow]No knowledge bases configured.[/yellow]")
            return

        table = Table(title="Knowledge Bases")
        table.add_column("Name", style="cyan")
        table.add_column("Type", style="dim")
        table.add_column("Entries", justify="right")
        table.add_column("Path", style="dim")

        for kb in kbs:
            table.add_row(
                literal(kb["name"]),
                literal(kb.get("type", "")),
                literal(str(kb.get("entries", 0))),
                literal(kb.get("path", "")),
            )

        console.print(table)


# =============================================================================
# Config command
# =============================================================================


@app.command("config")
def show_config():
    """Show current configuration."""
    config_file = current_config_file()
    console.print(path_line("[bold]Config file:[/bold] ", config_file))
    console.print(markup_line("[bold]Exists:[/bold] {}", config_file.exists()))

    if config_file.exists():
        config = load_config()
        console.print(
            markup_line("\n[bold]Knowledge Bases:[/bold] {}", len(config.knowledge_bases))
        )
        console.print(markup_line("[bold]Subscriptions:[/bold] {}", len(config.subscriptions)))
        console.print(markup_line("[bold]AI Provider:[/bold] {}", config.settings.ai_provider))


# =============================================================================
# Serve command
# =============================================================================


@app.command("serve")
def serve(
    host: str = typer.Option(None, "--host", "-h", help="Host to bind to"),
    port: int = typer.Option(
        None,
        "--port",
        "-p",
        min=1,
        max=65535,
        help="Port to bind to",
    ),
    dev: bool = typer.Option(
        False, "--dev", help="API-only mode (frontend dev server runs separately on :5173)"
    ),
    build: bool = typer.Option(False, "--build", help="Run npm build before serving"),
):
    """Start the Pyrite web server.

    By default, serves the built web app from web/dist/ and the API.
    Use --dev when developing the frontend (Vite dev server on :5173, API on :8088).
    """
    import subprocess

    import uvicorn

    config = load_config()
    if warning := open_registration_warning(config):
        console.print(markup_line("[yellow]Warning:[/yellow] {}", warning))
    host = host or config.settings.host or "127.0.0.1"
    port = port or config.settings.port or 8088
    if warning := unauthenticated_bind_warning(config, host):
        console.print(markup_line("[yellow]Warning:[/yellow] {}", warning))

    web_dir = Path(__file__).parent.parent.parent / "web"
    dist_dir = web_dir / "dist"

    if build and not web_dir.is_dir():
        console.print("[yellow]--build did nothing: this install has no web/ directory.[/yellow]")
    if build and web_dir.is_dir():
        console.print("[dim]Building frontend...[/dim]")
        result = subprocess.run(
            ["npm", "run", "build"], cwd=str(web_dir), capture_output=True, text=True
        )
        if result.returncode != 0:
            cli_error(
                f"Frontend build failed:\n{result.stderr}",
                error_code="BUILD_FAILED",
            )
        console.print("[green]Frontend built successfully.[/green]")

    if dev:
        console.print(
            markup_line("[dim]Starting API server at http://{}:{} (dev mode)[/dim]", host, port)
        )
        console.print("[dim]Run 'cd web && npm run dev' for the frontend.[/dim]")
    elif dist_dir.is_dir():
        console.print(markup_line("[dim]Starting Pyrite at http://{}:{}[/dim]", host, port))
    else:
        console.print(markup_line("[dim]Starting API server at http://{}:{}[/dim]", host, port))
        if web_dir.is_dir():
            console.print(
                "[yellow]No web/dist/ found — run 'pyrite serve --build' or "
                "'cd web && npm install && npm run build' first.[/yellow]"
            )
        else:
            console.print(
                "[yellow]No web UI in this install: the built frontend is not packaged "
                "yet. The API and MCP server work; to get the UI, clone the repository "
                "and run 'cd web && npm install && npm run build'.[/yellow]"
            )

    from ..server.api import create_app

    # The bind host is one the app must answer (request_guard admits a
    # non-wildcard `settings.host`), so a --host flag reaches the config too.
    config.settings.host = host
    application = create_app(config=config)
    uvicorn.run(application, host=host, port=port, access_log=False)


# =============================================================================
# Legacy Repository Commands (add/remove for local repos)
# =============================================================================


@repo_collab_app.command("add")
def repo_add(
    path: Path = typer.Argument(..., help="Path to the repository"),
    name: str | None = typer.Option(None, "--name", "-n", help="Name for the repo"),
    remote: str | None = typer.Option(None, "--remote", "-r", help="Git remote URL"),
    auth_method: str = typer.Option(
        "none", "--auth", "-a", help="Auth method (none/ssh/github_oauth/token)"
    ),
    discover: bool = typer.Option(
        True, "--discover/--no-discover", help="Auto-discover KBs in repo"
    ),
):
    """Add a local repository to the registry."""
    config = load_config()

    path = path.expanduser().resolve()
    repo_name = name or path.name

    if config.get_repo(repo_name):
        cli_error(
            f"Repository '{repo_name}' already exists",
            error_code="ALREADY_EXISTS",
            suggestion="Use a different --name or remove the existing repo first.",
        )

    repo = Repository(
        name=repo_name,
        path=path,
        remote=remote,
        auth_method=auth_method,  # type: ignore
    )

    config.add_repo(repo)

    if discover and path.exists():
        from ..exceptions import InvalidKBNameError
        from ..services.kb_names import refuse_non_plain_kb_name

        discovered = auto_discover_kbs([path])
        refused: list[tuple[str, str]] = []
        for kb in discovered:
            if config.get_kb(kb.name):
                continue
            try:
                refuse_non_plain_kb_name(kb.name)
            except InvalidKBNameError as exc:
                # A discovered kb.yaml can name a KB the rest of Pyrite
                # refuses; the repository is still added, and the run carries
                # on with the KBs it can register.
                refused.append((kb.name, str(exc)))
                continue
            kb.repo = repo_name
            kb.repo_subpath = str(kb.path.relative_to(path))
            config.add_kb(kb)
            console.print(
                markup_line("  [green]Discovered KB:[/green] {} ({})", kb.name, kb.kb_type)
            )
        for kb_name, reason in refused:
            emit(f"KB '{kb_name}' was not registered: {reason}", err=True)

    save_config(config)
    console.print(markup_line("[green]Added repository:[/green] {}", repo_name))


@repo_collab_app.command("remove")
def repo_remove(
    name: str = typer.Argument(..., help="Name of the repository"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
):
    """Remove a repository from the registry."""
    config = load_config()

    repo = config.get_repo(name)
    if not repo:
        cli_error(
            f"Repository '{name}' not found",
            error_code="NOT_FOUND",
            suggestion="Run `pyrite repo list` to see registered repositories.",
        )

    kbs = config.get_kbs_in_repo(name)

    if not force:
        msg = f"Remove repository '{name}'?"
        if kbs:
            msg += f" ({len(kbs)} KBs will also be removed)"
        if not typer.confirm(msg):
            raise typer.Abort()

    for kb in kbs:
        config.remove_kb(kb.name)

    config.remove_repo(name)
    save_config(config, removed=[kb.name for kb in kbs])

    console.print(markup_line("[green]Removed:[/green] {}", name))
    if kbs:
        console.print(markup_line("[dim]Also removed {} KB(s)[/dim]", len(kbs)))


# =============================================================================
# Authentication Commands
# =============================================================================


@auth_app.command("status")
def auth_status(
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Check GitHub authentication status."""
    from ..github_auth import check_github_auth

    valid, message = check_github_auth()

    formatted = _format_output({"authenticated": valid, "message": message}, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        return

    if valid:
        console.print(markup_line("[green]{}", message))
    else:
        console.print(markup_line("[yellow]![/yellow] {}", message))


@auth_app.command("whoami")
def auth_whoami(
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Show current user identity."""
    with cli_context() as (config, db, svc):
        from ..services.user_service import UserService

        user_service = UserService(db)
        user = user_service.get_current_user()

        formatted = _format_output(user, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            return

        if user.get("github_id", 0) == 0:
            console.print("[yellow]Not authenticated with GitHub[/yellow]")
            console.print("Identity: [bold]local[/bold] (no GitHub auth)")
            console.print("\nRun 'pyrite auth github-login' to authenticate.")
        else:
            console.print(markup_line("[bold cyan]{}[/bold cyan]", user["github_login"]))
            if user.get("display_name"):
                console.print(markup_line("  Name: {}", user["display_name"]))
            if user.get("email"):
                console.print(markup_line("  Email: {}", user["email"]))
            console.print(markup_line("  GitHub ID: {}", user["github_id"]))


@auth_app.command("github-login")
def auth_github_login(
    client_id: str | None = typer.Option(None, "--client-id", help="OAuth App client ID"),
    client_secret: str | None = typer.Option(
        None, "--client-secret", help="OAuth App client secret"
    ),
):
    """Authenticate with GitHub using OAuth."""
    from ..github_auth import start_oauth_flow

    success, message = start_oauth_flow(client_id, client_secret)
    if success:
        console.print(markup_line("[green]{}", message))
    else:
        console.print(markup_line("[red]{}", message))
        raise typer.Exit(1)


@auth_app.command("github-logout")
def auth_github_logout():
    """Remove GitHub authentication."""
    from ..github_auth import clear_github_auth

    if typer.confirm("Remove GitHub authentication?"):
        clear_github_auth()
        console.print("[green]GitHub authentication removed.[/green]")


@auth_app.command("github-setup")
def auth_github_setup():
    """Set up GitHub OAuth App credentials."""
    console.print("\n[bold]GitHub OAuth Setup[/bold]\n")
    console.print("To use GitHub OAuth, you need to create an OAuth App:")
    console.print("1. Go to https://github.com/settings/developers")
    console.print("2. Click 'New OAuth App'")
    console.print("3. Set the callback URL to: http://127.0.0.1:8765/callback")
    console.print("4. Copy the Client ID and Client Secret\n")

    client_id = typer.prompt("Client ID")
    client_secret = typer.prompt("Client Secret", hide_input=True)

    from ..github_auth import GitHubAuth, save_github_auth

    auth = GitHubAuth(
        client_id=client_id,
        client_secret=client_secret,
    )
    save_github_auth(auth)

    console.print("\n[green]Credentials saved.")
    console.print("Run 'pyrite auth github-login' to authenticate.")


# =============================================================================
# MCP Server Commands
# =============================================================================


def _mcp_command_help() -> str:
    """Tool counts derived from tool_schemas.py plus plugin tools registered
    per tier, so this can't drift the way two fixed enumerations already
    have: a hardcoded "8 read tools" once drifted to 29 as orient/batch_read/
    task_* etc. were added; then 29/11/8 (core tools only) drifted from the
    live count once plugins (sw_*, investigation_*, zettel_*,
    wiki_*, social_*) started exposing 41+ tools at read tier alone (#229).
    Mirrors how PyriteMCPServer.__init__ assembles self.tools, without
    constructing a full server (no DB/config needed for --help text)."""
    counts = mcp_tool_counts()
    read_total, write_total, admin_total = counts["read"], counts["write"], counts["admin"]

    return (
        "Start the MCP (Model Context Protocol) server.\n\n"
        "Runs the server over stdio for integration with Claude Code and "
        "other MCP-compatible AI agents. Tier controls which tools are "
        "exposed (counts include plugin tools registered for that tier):\n\n"
        f"- read: {read_total} tools (kb_orient, kb_search, kb_get, "
        "kb_timeline, kb_backlinks, kb_tags, kb_stats, kb_schema, task_*, "
        "sw_*/investigation_* and other plugin tools, and more)\n"
        f"- write: read tier + {write_total - read_total} more (kb_create, "
        "kb_update, kb_delete, kb_link, task_claim, and more)\n"
        f"- admin: write tier + {admin_total - write_total} more (kb_registry_*, "
        "kb_commit, kb_push, and more)"
    )


@app.command(
    "mcp",
    help=_mcp_command_help(),
    epilog="orient (kb_orient) is the recommended first call in any session.",
)
def mcp_server(
    tier: str = typer.Option(
        "write",
        "--tier",
        help="Tool tier to expose: read, write, or admin",
    ),
    # For `pyrite mcp-setup`'s start check, not part of the CLI surface: read
    # the arguments exactly as a start would, then stop before the server.
    check: bool = typer.Option(False, "--check", hidden=True),
):
    from ..server.mcp_server import PyriteMCPServer

    if tier not in PyriteMCPServer.VALID_TIERS:
        cli_error(
            f"Invalid tier: {tier!r}",
            "rich",
            error_code="INVALID_TIER",
            suggestion=f"choose one of: {', '.join(PyriteMCPServer.VALID_TIERS)}",
        )
    if check:
        typer.echo(f"{MCP_CHECK_OK} (tier {tier})")
        return

    # stderr, not stdout -- stdout carries the MCP protocol stream itself.
    cli_console(stderr=True).print(
        markup_line("[dim]Starting MCP server ({} tier) on stdio...[/dim]", tier)
    )
    server = PyriteMCPServer(tier=tier)
    try:
        server.run_stdio()
    finally:
        server.close()


app.command("mcp-setup")(mcp_setup)


# =============================================================================
# Import command
# =============================================================================


@app.command("import")
def import_entries(
    file_path: Path = typer.Argument(..., help="Path to a JSON, YAML or markdown file"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Target knowledge base"),
    fmt: str = typer.Option(
        None,
        "--format",
        help="json, yaml or markdown (auto-detected from .json, .yaml, .yml or .md)",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Validate without creating entries"),
    allow_undeclared: bool = typer.Option(
        False,
        "--allow-undeclared",
        help="Allow an entry_type the KB does not declare. Only a KB whose "
        "kb.yaml declares types refuses others (core types included); "
        "`pyrite index health` then lists the entry. A KB that declares no "
        "types accepts any type.",
    ),
    stream: bool = typer.Option(
        False,
        "--stream",
        help="Markdown only: read a file as a stream of entries. A `---` line followed "
        "directly by `title:`, `type:` or `id:` starts the next entry. Limits: an entry must "
        "start with one of those keys, and a `---` inside a code block is not understood, so "
        "a fenced frontmatter example in a body splits or refuses the file. Off by default: "
        "a markdown file is one entry with its whole body.",
    ),
):
    """Bulk import entries from a JSON, YAML or markdown file.

    Every record goes through the same write pipeline as `pyrite create`
    (declared type, existing id, schema and plugin validation, the ADR-0034
    truncated-body refusal). A refused record fails on its own, its siblings
    are imported, and the command exits 1.
    A markdown file is one entry (`--format markdown`); with `--stream` it may
    hold several (see the option for its limits). A markdown file the importer
    cannot read (frontmatter it refuses, or with `--stream` an entry whose block
    does not close or parse) is refused whole before any record is written.
    """
    from ..formats.importers import get_importer_registry
    from .context import input_file_or_exit

    input_file_or_exit(file_path, "File")  # `--format` here is the file's format

    # Auto-detect format from extension
    if fmt is None:
        suffix = file_path.suffix.lower()
        format_map = {".json": "json", ".yaml": "yaml", ".yml": "yaml", ".md": "markdown"}
        fmt = format_map.get(suffix)
        if fmt is None:
            cli_error(
                f"Cannot detect format from extension '{suffix}'.",
                error_code="VALIDATION_FAILED",
                suggestion="Use --format json, --format yaml, or --format markdown.",
            )

    if stream and fmt != "markdown":
        cli_error(
            "--stream applies to markdown files only.",
            error_code="VALIDATION_FAILED",
            suggestion="Use --format markdown, or drop --stream.",
        )

    registry = get_importer_registry()
    importer = registry.get(fmt)
    if importer is None:
        cli_error(
            f"Unknown format '{fmt}'.",
            error_code="VALIDATION_FAILED",
            suggestion=f"Available: {', '.join(registry.available_formats())}",
        )

    data = file_path.read_text(encoding="utf-8")
    try:
        parsed = importer(data, stream=True) if stream else importer(data)
    except Exception as e:
        cli_error(f"Error parsing file: {e}", error_code="VALIDATION_FAILED")

    if not parsed:
        console.print("[yellow]No entries found in file.[/yellow]")
        raise typer.Exit(0)

    from rich.text import Text

    def _refusal_line(label: str, record: dict, r: dict) -> Text:
        # Text, not markup: the code's brackets and the message are data.
        title = record.get("title", "?") if isinstance(record, dict) else "?"
        return markup_line(
            "  {} [red]\\[{}][/red]: {}: {}",
            label,
            r.get("error_code", "ERROR"),
            title,
            r.get("error", "unknown error"),
        )

    # `--format` (`fmt`) is the input file format, not an output format (#2483).
    with cli_context(kbs=(kb_name,), output_format="rich") as (config, db, svc):
        try:
            results = svc.bulk_create_entries(
                kb_name,
                parsed,
                allow_undeclared=allow_undeclared,
                validate_only=dry_run,
                drop_managed=True,
            )
        except PyriteError as e:
            _cli_err(e)

        if dry_run:
            console.print(markup_line("[bold]Dry run:[/bold] {} entries parsed", len(parsed)))
            for i, (record, r) in enumerate(zip(parsed, results, strict=True)):
                title = record.get("title", "Untitled")
                etype = record.get("entry_type", "note")
                console.print(markup_line("  {}. \\[{}] {}", i + 1, etype, title))
                if not r.get("valid"):
                    console.print(_refusal_line("Would refuse", record, r))
            console.print("\n[dim]No entries were created (--dry-run).[/dim]")
            # A dry run that would refuse exits as the real run would (#526).
            would_refuse = sum(1 for r in results if not r.get("valid"))
            exit_unless_whole(would_refuse, len(results) - would_refuse)
            return

        created = 0
        failed = 0
        for record, r in zip(parsed, results, strict=True):
            if r.get("created"):
                created += 1
                console.print(markup_line("  [green]Created:[/green] {}", r["entry_id"]))
                # The record's schema warnings (e.g. an off-list value in a KB
                # with `validation.enforce_enums: false`, #555).
                for warning in r.get("warnings", []):
                    console.print(
                        markup_line(
                            "    [yellow]Warning:[/yellow] {}", _json.dumps(warning, default=str)
                        )
                    )
                if r.get("ignored"):
                    console.print("    [yellow]Ignored:[/yellow]", literal(", ".join(r["ignored"])))
            else:
                failed += 1
                console.print(_refusal_line("Failed", record, r))

        console.print(markup_line("\n[bold]Imported {} entries[/bold]", created), end="")
        if failed:
            console.print(markup_line(" [red]({} failed)[/red]", failed))
        else:
            console.print()

        # A refused record is the write pipeline saying no -- a truncated
        # body, an existing id, an undeclared type, a schema violation. Exit
        # non-zero so a script or agent cannot read "Imported N" off a run
        # that silently dropped records.
        # Some written and some refused is a partial run (3); none written is 1.
        exit_unless_whole(failed, created)


# =============================================================================
# Readme command
# =============================================================================


@app.command("readme")
def generate_readme_cmd(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base"),
    output: Path = typer.Option(None, "--output", "-o", help="Write to file path"),
    write: bool = typer.Option(False, "--write", "-w", help="Write to KB's README.md"),
):
    """Generate a README.md for a knowledge base."""
    with cli_context(kbs=(kb_name,), output_format="rich") as (config, db, svc):
        try:
            readme = svc.generate_readme(kb_name)
        except PyriteError as e:
            _cli_err(e)

        if write:
            kb_config = config.get_kb(kb_name)
            if not kb_config:
                cli_error(
                    f"KB not found: {kb_name}",
                    error_code="KB_NOT_FOUND",
                    suggestion="Run `pyrite kb list` to see available KBs.",
                )
            readme_path = kb_config.path / "README.md"
            from ..utils.errors import cli_error_from
            from ..utils.kb_files import KBFiles

            try:
                kb_config.refuse_writes()  # a read-only KB takes no README either
                # A README.md that is a link out of the KB is not written through.
                KBFiles(readme_path.parent).write_bytes(readme_path, readme.encode("utf-8"))
            except PyriteError as e:
                cli_error_from(e)
            except OSError as e:  # a hard-linked README.md (`HardLinked`)
                cli_error(str(e), error_code="STORAGE_ERROR")
            console.print(path_line("[green]Written:[/green] ", readme_path))
        elif output:
            output.write_text(readme, encoding="utf-8")
            console.print(path_line("[green]Written:[/green] ", output))
        else:
            emit(readme)


#: Commands that are long-running servers keep INFO, which is the operator's
#: log. Stdio `mcp` is not one: its stderr lands in an MCP client's log.
_SERVER_COMMANDS = {"serve"}


def _first_command(argv: list[str]) -> str | None:
    return next((a for a in argv if not a.startswith("-")), None)


def main():
    default = "INFO" if _first_command(sys.argv[1:]) in _SERVER_COMMANDS else "WARNING"
    configure_entry_point_logging(default=default, app=app)
    app()


if __name__ == "__main__":
    main()
