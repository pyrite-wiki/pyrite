"""
KB management commands for pyrite CLI.

Commands: list, add, remove, discover, validate, create, reindex, health, commit, push, gc
"""

import logging
from pathlib import Path
from typing import Any

import typer
from rich.table import Table
from rich.text import Text

from ..config import (
    KBConfig,
    auto_discover_kbs,
    load_config,
)
from ..exceptions import InvalidKBNameError, NotAGitRepoError, PyriteError, ValidationError
from .context import (
    cli_context,
    cli_registry_context,
    get_config_with_registered_kbs,
    open_index_for_validation,
    require_kb,
)
from .outcome import Outcome
from .output import (
    OUTPUT_FORMAT,
    cli_console,
    emit,
    literal,
    markup_line,
    path_line,
    validate_output_format,
)

kb_app = typer.Typer(help="Knowledge base management")
console = cli_console()
logger = logging.getLogger(__name__)


def _format_output(data: dict, fmt: str) -> str | None:
    from .output import format_output

    return format_output(data, fmt)


def _kb_error(exc: Exception, fmt: str = "rich", *, suggestion: str | None = None) -> None:
    """Emit a structured error for a caught KB-command exception and exit.

    The code is the exception's own, in the CLI's spelling (``cli_error_code``:
    a duplicate `kb add` is ``CONFLICT``, a bare ``ValueError`` stays
    ``ERROR``), with one call-site spelling of its own: a config KB `kb remove`
    refuses is ``PERMISSION_DENIED``, the answer that command has shipped, not
    the class's ``KB_PROTECTED``. Routes through the shared cli_error so JSON
    callers get the canonical shape (cli-error-shape-consistency)."""
    from ..exceptions import KBProtectedError, public_text
    from ..utils.errors import cli_error, cli_error_code
    from ..utils.kb_files import KB_YAML_REFUSALS

    message = str(exc)
    if isinstance(exc, KB_YAML_REFUSALS):
        # KB_CONFIG_INVALID's text names the file and the parser's words; it
        # shows its fixed public message, as on every surface (#1547).
        message = public_text(exc)
    # `kb remove` has answered PERMISSION_DENIED since it shipped; #2239 gives
    # every other refusal the class's own code and leaves this surface alone.
    code = "PERMISSION_DENIED" if isinstance(exc, KBProtectedError) else cli_error_code(exc)
    # A write that met a change (CONFLICT) stays retryable, as on REST and MCP;
    # PATH_EXISTS and the rest carry retryable=False.
    cli_error(
        message,
        fmt,
        error_code=code,
        suggestion=suggestion,
        retryable=bool(getattr(exc, "retryable", False)),
    )


@kb_app.command("list")
def kb_list(
    kb_type: str | None = typer.Option(
        None, "--type", "-t", help="Filter by type (events/research)"
    ),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """List all configured knowledge bases."""
    with cli_registry_context() as (config, db, svc, registry):
        kbs = registry.list_kbs(type_filter=kb_type)
        # A KB whose kb.yaml could not be checked or read (#1542), or loaded
        # (#1547), is listed, by name, with why: never dropped, and never the
        # reason the list fails. Asked now (``check_readable``), for a KB in
        # config.yaml and one `pyrite kb add` registered alike (a registry
        # KB never runs ``load_kb_yaml``).
        from ..exceptions import KBConfigInvalidError, outside_text, public_text
        from ..utils.kb_files import KB_YAML_REFUSALS

        for kb in kbs:
            cfg = registry.get_kb_config(kb["name"])
            if cfg is None:
                continue
            try:
                cfg.check_readable()
            except KB_YAML_REFUSALS as exc:
                kb["unreadable"] = public_text(exc)  # the code's fixed text
                kb["error_code"] = exc.error_code
                if isinstance(exc, KBConfigInvalidError) and exc.__cause__ is not None:
                    # The parser's own words: `kb list` is the local CLI, the
                    # operator's own process (ADR-0052 N3).
                    kb["error_detail"] = outside_text(exc.__cause__)

        formatted = _format_output({"kbs": kbs}, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            return

        if not kbs:
            if kb_type and registry.list_kbs():
                console.print(markup_line("[yellow]No KBs of type '{}'.[/yellow]", kb_type))
            else:
                console.print("[yellow]No knowledge bases configured.[/yellow]")
                console.print("Add a KB with: pyrite kb add <path> --name <name>")
            return

        table = Table(title="Knowledge Bases")
        table.add_column("Name", style="cyan")
        table.add_column("Type", style="green")
        table.add_column("Source", style="magenta")
        table.add_column("Entries", justify="right")
        table.add_column("Last Indexed")
        table.add_column("Path")

        for kb in kbs:
            table.add_row(
                markup_line(
                    "{}[red]{}[/red]", kb["name"], " (unreadable)" if kb.get("unreadable") else ""
                ),
                literal(kb["type"]),
                literal(kb.get("source", "user")),
                literal(str(kb.get("entries", 0))),
                literal(kb.get("last_indexed", "never") or "never"),
                literal(kb["path"]),
            )

        console.print(table)


@kb_app.command("add")
def kb_add(
    path: Path = typer.Argument(..., help="Path to the knowledge base"),
    name: str | None = typer.Option(None, "--name", "-n", help="Name for the KB"),
    kb_type: str = typer.Option("generic", "--type", "-t", help="KB type"),
    description: str = typer.Option("", "--desc", "-d", help="Description"),
):
    """Add a knowledge base to the registry."""
    resolved = path.expanduser().resolve()
    if not resolved.exists():
        from ..utils.errors import cli_error

        cli_error(
            f"Path does not exist: {resolved}",
            error_code="NOT_FOUND",
            suggestion="Create the directory first, or pass an existing path.",
        )

    kb_name = name or resolved.name

    with cli_registry_context() as (config, db, svc, registry):
        try:
            result = registry.add_kb(
                name=kb_name, path=str(resolved), kb_type=kb_type, description=description
            )
            console.print(
                path_line(
                    markup_line(
                        "[green]Added KB:[/green] {} ({}) at ", result["name"], result["type"]
                    ),
                    result["path"],
                )
            )
        except InvalidKBNameError as e:
            # A directory called `My Notes` becomes this name when --name is
            # omitted; the rule is the service's, the way out is the CLI's.
            _kb_error(
                e,
                suggestion="Pass --name with a plain name, for example `--name my-kb`.",
            )
        except (PyriteError, ValueError) as e:
            _kb_error(e)


@kb_app.command("remove")
def kb_remove(
    name: str = typer.Argument(..., help="Name of the KB to remove"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
):
    """Remove a knowledge base from the registry."""
    # A KB whose folder is gone is removed too: that is the way out (#2403).
    with cli_registry_context(kbs=(name,), output_format="rich", require_folder=False) as (
        config,
        db,
        svc,
        registry,
    ):
        kb = registry.get_kb(name)
        if not kb:
            from ..utils.errors import cli_error

            cli_error(
                f"KB '{name}' not found",
                error_code="KB_NOT_FOUND",
                suggestion="Run `pyrite kb list` to see registered KBs.",
            )

        if not force:
            confirm = typer.confirm(f"Remove KB '{name}' from registry?")
            if not confirm:
                raise typer.Abort()

        from ..exceptions import KBProtectedError

        try:
            registry.remove_kb(name)
            console.print(markup_line("[green]Removed:[/green] {}", name))
            console.print(
                path_line("Note: Files at ", kb["path"], " were not deleted.", style="dim")
            )
        except KBProtectedError as e:
            _kb_error(e)


@kb_app.command("discover")
def kb_discover(
    search_path: Path | None = typer.Argument(None, help="Path to search for KBs"),
    add: bool = typer.Option(
        False, "--add", "-a", help="Add discovered KBs to the registry and index them"
    ),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Auto-discover knowledge bases by finding kb.yaml files.

    The type comes from each kb.yaml's `kb_type` (generic when it has none).
    With --add, each KB not yet registered is registered and then indexed, so
    a fresh clone is ready to read; a KB it could not index is named on
    stderr with `pyrite index sync -k <kb>`, and the exit code is 3.
    """
    config = load_config()

    search_paths = [search_path] if search_path else [Path.cwd()]
    discovered = auto_discover_kbs(search_paths)

    if not discovered:
        formatted = _format_output({"discovered": []}, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            return
        console.print("[yellow]No KB configurations found.[/yellow]")
        return

    # "Already registered" means this machine's registry holds the name: its
    # config.yaml or its index's KB table, where `discover --add` and `kb add`
    # register. load_config() reads only the file, so a second `discover --add`
    # answered false for the KB the first one registered (#2204). Only an
    # existing index is read: a plain discover on a fresh machine creates none.
    if config.settings.index_path.exists():
        for kb in discovered:
            config = get_config_with_registered_kbs(config, name=kb.name)

    # Snapshot discovery before registration so output keeps its original status.
    data = {
        "discovered": [
            {
                "name": kb.name,
                "type": kb.kb_type,
                "path": str(kb.path),
                "already_registered": config.get_kb(kb.name) is not None,
            }
            for kb in discovered
        ]
    }

    added = 0
    # Each KB this run registered, by row: its entry count, or why it was not
    # indexed. Registering without indexing left every read answering "none"
    # for files on disk (#1861), so --add indexes what it adds, as `init` does.
    not_indexed: list[tuple[str, str]] = []
    not_registered: list[tuple[str, str]] = []
    indexed_counts: list[tuple[str, int]] = []
    if add:
        from sqlalchemy.exc import SQLAlchemyError

        from ..exceptions import KBAlreadyExistsError

        with cli_registry_context() as (_, _, svc, registry):
            for kb, row in zip(discovered, data["discovered"], strict=True):
                if not config.get_kb(kb.name):
                    try:
                        registry.add_kb(
                            name=kb.name,
                            path=str(kb.path),
                            kb_type=kb.kb_type,
                            description=kb.description,
                        )
                        added += 1
                    except KBAlreadyExistsError:
                        continue  # Already registered, including duplicate discovered names.
                    except InvalidKBNameError as exc:
                        # A discovered folder or kb.yaml can hold a name the
                        # registry refuses, such as `My Notes`; one bad KB must
                        # not stop the run before the KBs after it are tried.
                        reason = str(exc)
                        row["registration_error"] = reason
                        not_registered.append((kb.name, reason))
                        continue
                    except (PyriteError, ValueError) as exc:
                        _kb_error(exc, output_format)
                    # The KB is registered; a failure here leaves only the index missing,
                    # which the row, stderr and the exit code say (#1861).
                    try:
                        count = svc.index_kb(kb.name)
                    except (PyriteError, OSError, SQLAlchemyError) as exc:
                        logger.warning("Indexing failed for %s", kb.name, exc_info=True)
                        reason = str(exc) or type(exc).__name__
                        row["entries_indexed"] = 0
                        row["indexing_error"] = reason
                        not_indexed.append((kb.name, reason))
                    else:
                        row["entries_indexed"] = count
                        indexed_counts.append((kb.name, count))

    # The requested write must finish before any presentation branch can return.
    formatted = _format_output(data, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        _warn_if_not_registered(not_registered)
        _exit_if_not_indexed(not_indexed)
        return

    table = Table(title="Discovered Knowledge Bases")
    table.add_column("Name", style="cyan")
    table.add_column("Type", style="green")
    table.add_column("Path")
    table.add_column("Status")

    for kb, row in zip(discovered, data["discovered"], strict=True):
        existing = config.get_kb(kb.name)
        if existing:
            status = Text.from_markup("[yellow]Already registered[/yellow]")
        elif row.get("registration_error"):
            status = markup_line("[red]Not registered:[/red] {}", row["registration_error"])
        else:
            status = Text.from_markup("[green]New[/green]")
        table.add_row(literal(kb.name), literal(kb.kb_type), literal(str(kb.path)), status)

    console.print(table)

    if added:
        console.print(markup_line("[green]Added {} KB(s) to registry.[/green]", added))
    for kb_name, count in indexed_counts:
        console.print(markup_line("Indexed {}: {} entries", kb_name, count))
    _warn_if_not_registered(not_registered)
    _exit_if_not_indexed(not_indexed)


def _warn_if_not_registered(not_registered: list[tuple[str, str]]) -> None:
    """Name each discovered KB the registry refused, and why, on stderr.

    `discover --add` carries on with the KBs it can register (#2244 review).
    """
    for kb_name, error in not_registered:
        emit(f"KB '{kb_name}' was not registered: {error}", err=True)


def _exit_if_not_indexed(not_indexed: list[tuple[str, str]]) -> None:
    """Name each KB `discover --add` registered but could not index, and the
    command that indexes it; exit PARTIAL_EXIT, as `init` does (#526)."""
    if not not_indexed:
        return
    from ..utils.errors import PARTIAL_EXIT

    for kb_name, error in not_indexed:
        emit(
            f"KB '{kb_name}' was registered, but indexing it failed: {error}\n"
            f"Run `pyrite index sync -k {kb_name}` to index it.",
            err=True,
        )
    raise typer.Exit(PARTIAL_EXIT)


@kb_app.command("validate")
def kb_validate(
    name: str | None = typer.Argument(None, help="Name of KB to validate (all if omitted)"),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Validate knowledge base configuration and contents.

    Checks kb.yaml structure and content drift, including malformed
    frontmatter, undeclared types, missing required fields and subdirectory
    mismatches. A KB name limits the report to that KB.

    Exit code: 0 clean, 1 if any KB has structural errors, ignored field
    declarations (reserved names), or the index is corrupt (STORAGE_ERROR:
    the check cannot be made), 2 if only content-drift warnings. Suitable
    for CI gating — `pyrite kb validate && deploy` blocks on structural
    errors; scripts that want to gate on drift too can check for exit code 2.
    """
    from ..exceptions import public_text
    from ..utils.kb_files import KB_YAML_REFUSALS

    config = load_config()
    # The report says a gone folder is gone (KBConfig.validate), exit 1 (#2403).
    require_kb(config, name, output_format=output_format, require_folder=False)

    def _select_kbs(current_config) -> list[KBConfig]:
        if name:
            kb = current_config.get_kb(name)
            if not kb:
                from ..utils.errors import cli_error

                cli_error(
                    f"KB '{name}' not found",
                    output_format,
                    error_code="KB_NOT_FOUND",
                    suggestion="Run `pyrite kb list` to see registered KBs.",
                )
            return [kb]
        return current_config.all_kbs()

    config, db, health = open_index_for_validation(config)
    drift_checked = db is not None
    try:
        kbs = _select_kbs(config)
    finally:
        if db is not None:
            db.close()

    def _for_kb(kb_name: str, field: str) -> list:
        return [row for row in health.get(field, []) if row.get("kb") == kb_name]

    # Collect results for all KBs
    kb_results: list[dict[str, Any]] = []
    any_structural_errors = False
    any_drift = False
    for kb in kbs:
        errors = kb.validate()

        ignored_decls = []
        if kb.path.is_dir():
            try:
                schema = kb.kb_schema
            except KB_YAML_REFUSALS as exc:
                # One KB's kb.yaml that cannot be read or loaded (KB_UNREADABLE,
                # KB_CONFIG_INVALID, OUTSIDE_KB_ROOT) is that KB's structural error;
                # the other KBs are still reported.
                errors.append(f"{exc.error_code}: {public_text(exc)}")
                schema = None
            if schema and getattr(schema, "ignored_declarations", None):
                ignored_decls = schema.ignored_declarations

        if ignored_decls:
            for decl in ignored_decls:
                errors.append(decl["reason"])

        if errors:
            any_structural_errors = True

        undeclared = _for_kb(kb.name, "undeclared_types")
        missing_req = _for_kb(kb.name, "missing_required_fields")
        sub_mismatch = _for_kb(kb.name, "subdirectory_mismatches")
        malformed = [
            {**row, "path": str(Path(row["path"]).relative_to(kb.path))}
            for row in _for_kb(kb.name, "malformed_frontmatter")
        ]
        if undeclared or missing_req or sub_mismatch or malformed:
            any_drift = True

        kb_results.append(
            {
                "name": kb.name,
                "valid": len(errors) == 0,
                "errors": errors,
                "ignored_declarations": ignored_decls,
                "undeclared_types": undeclared,
                "missing_required_fields": missing_req,
                "subdirectory_mismatches": sub_mismatch,
                "malformed_frontmatter": malformed,
            }
        )

    formatted = _format_output(
        {
            "kbs": kb_results,
            "all_valid": not any_structural_errors,
            "has_drift": any_drift,
            "drift_checked": drift_checked,
        },
        output_format,
    )
    if formatted is not None:
        emit(formatted, output_format)
        if any_structural_errors:
            raise typer.Exit(1)
        if any_drift:
            raise typer.Exit(2)
        return

    # Rich output
    if not drift_checked:
        console.print(
            "\n[yellow]Content-drift checks were skipped because the index database could not be read.[/yellow]"
        )

    for kb_res in kb_results:
        console.print(markup_line("\n[bold]Validating {}...[/bold]", kb_res["name"]))
        if kb_res["errors"]:
            for error in kb_res["errors"]:
                console.print(markup_line("  [red]✗[/red] {}", error))
        else:
            console.print("  [green]✓[/green] Configuration valid")

            # Count entries — find the matching KB config for path
            matching_kb = config.get_kb(kb_res["name"])
            if matching_kb and matching_kb.path.exists():
                from ..services.kb_registry_service import KBRegistryService

                count = KBRegistryService.count_entry_files(matching_kb)
                console.print(markup_line("  [green]✓[/green] {} markdown files found", count))

        for row in kb_res["malformed_frontmatter"]:
            console.print(path_line("  [red]Malformed:[/red] ", row["path"]))
            console.print(markup_line("    {}", row["error"]), markup=False, highlight=False)

        if kb_res["undeclared_types"]:
            console.print(
                markup_line(
                    "  [yellow]⚠ {} undeclared entry type(s):[/yellow]",
                    len(kb_res["undeclared_types"]),
                )
            )
            for row in kb_res["undeclared_types"][:10]:
                console.print(
                    markup_line("    • type='{}' ({} entries)", row["type"], row["count"])
                )
        if kb_res["missing_required_fields"]:
            console.print(
                markup_line(
                    "  [yellow]⚠ {} entries missing required fields:[/yellow]",
                    len(kb_res["missing_required_fields"]),
                )
            )
            for row in kb_res["missing_required_fields"][:10]:
                console.print(
                    markup_line(
                        "    • {} (type={}): missing {}", row["id"], row["type"], row["missing"]
                    )
                )
        if kb_res["subdirectory_mismatches"]:
            console.print(
                markup_line(
                    "  [yellow]⚠ {} subdirectory mismatch(es):[/yellow]",
                    len(kb_res["subdirectory_mismatches"]),
                )
            )
            for row in kb_res["subdirectory_mismatches"][:10]:
                console.print(
                    path_line(
                        markup_line("    • {} (type={}): expected '", row["id"], row["type"]),
                        row["declared_subdirectory"],
                        "/', found '",
                    )
                    + path_line("", row["actual_path"], "/'")
                )

    if any_structural_errors:
        console.print("\n[red]Validation errors found.[/red]")
        raise typer.Exit(1)
    if any_drift:
        console.print("\n[yellow]Content drift detected (warnings only).[/yellow]")
        raise typer.Exit(2)
    console.print("\n[green]All KBs valid.[/green]")


@kb_app.command("create")
def kb_create(
    name: str = typer.Option(..., "--name", "-n", help="Name for the KB"),
    path: Path | None = typer.Option(None, "--path", "-p", help="Path (auto for ephemeral)"),
    kb_type: str = typer.Option("generic", "--type", "-t", help="KB type"),
    description: str = typer.Option("", "--desc", "-d", help="Description"),
    shortname: str | None = typer.Option(
        None, "--shortname", "-s", help="Short alias for cross-KB links"
    ),
    ephemeral: bool = typer.Option(False, "--ephemeral", help="Create as ephemeral KB"),
    ttl: int = typer.Option(3600, "--ttl", min=0, help="TTL in seconds for ephemeral KBs"),
):
    """Create a new knowledge base."""
    with cli_registry_context() as (config, db, svc, registry):
        if ephemeral:
            from ..services.ephemeral_service import (
                EphemeralKBService,
                InvalidEphemeralKBNameError,
            )

            eph_svc = EphemeralKBService(config, db)
            try:
                kb = eph_svc.create_ephemeral_kb(name, ttl=ttl, description=description)
            except InvalidEphemeralKBNameError as e:
                from ..utils.errors import cli_error

                cli_error(str(e), error_code="VALIDATION_FAILED")
            console.print(
                path_line(
                    markup_line(
                        "[green]Created ephemeral KB:[/green] {} (TTL: {}s) at ", name, ttl
                    ),
                    kb.path,
                )
            )
            return

        if not path:
            from ..utils.errors import cli_error

            cli_error(
                "--path is required for non-ephemeral KBs",
                error_code="VALIDATION_FAILED",
                suggestion="Pass --path <dir>, or use --ephemeral.",
            )

        # The folder is made by add_kb, inside the registration, so a refused
        # or failed registration leaves no folder it made.
        resolved_path = path.expanduser().resolve()

        try:
            registry.add_kb(
                name=name,
                path=str(resolved_path),
                kb_type=kb_type,
                description=description,
            )
            console.print(
                path_line(markup_line("[green]Created KB:[/green] {} at ", name), resolved_path)
            )
        except (PyriteError, ValueError) as e:
            _kb_error(e)


@kb_app.command("reindex")
def kb_reindex(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Reindex a specific knowledge base."""
    with cli_registry_context(kbs=(kb_name,), output_format=output_format) as (
        config,
        db,
        svc,
        registry,
    ):
        from ..exceptions import KBNotFoundError
        from ..utils.kb_files import KB_YAML_REFUSALS

        try:
            result = registry.reindex_kb(kb_name)
        except KBNotFoundError as e:
            _kb_error(e, output_format)
        except KB_YAML_REFUSALS as e:
            # KBUnreadableError: KB_UNREADABLE (#1542) or KB_CONFIG_INVALID
            # (#1547); the reconcile refused before planning, rows kept.
            _kb_error(e, output_format)

        from ..utils.errors import exit_unless_whole
        from .index_commands import _could_not_reach, _print_unreadable_folders

        data = {"name": kb_name, **result}
        formatted = _format_output(data, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            # Folders or files it could not reach: rows kept, named in the
            # output, and the exit says the reindex was not whole (#1546).
            exit_unless_whole(_could_not_reach(result), 1)
            return

        console.print(markup_line("[green]Reindexed:[/green] {}", kb_name))
        console.print(
            markup_line(
                "  Added: {}, Updated: {}, Removed: {}",
                result["added"],
                result["updated"],
                result["removed"],
            )
        )
        skipped = result.get("skipped", [])
        if skipped:
            console.print(
                markup_line("  [yellow]Non-regular: {} file(s) skipped[/yellow]", len(skipped))
            )
            for entry in skipped[:5]:
                console.print(
                    markup_line("    {}: {}", entry["path"], entry["reason"]),
                    markup=False,
                    highlight=False,
                )
            if len(skipped) > 5:
                console.print(markup_line("    [dim]... and {} more[/dim]", len(skipped) - 5))
        duplicates = result.get("duplicates", [])
        if duplicates:
            from .index_commands import _duplicate_lines

            console.print(markup_line("  [yellow]Duplicate ids: {}[/yellow]", len(duplicates)))
            for line in _duplicate_lines(duplicates):
                console.print(markup_line("    • {}", line), markup=False, highlight=False)
        from .index_commands import _print_file_links

        _print_file_links(result)
        _print_unreadable_folders(result)
        exit_unless_whole(_could_not_reach(result), 1)


@kb_app.command("health")
def kb_health(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Check health of a knowledge base.

    Exit code: 1 when the KB's folder is gone (``path_exists: false``,
    #2123) or the name is not a KB; otherwise 0, the report saying whether
    the KB is healthy.
    """
    # The report a gone folder is for (#2403): resolved without the presence
    # check, then answered with `healthy: false` and exit 1.
    with cli_registry_context(
        kbs=(kb_name,), output_format=output_format, require_folder=False
    ) as (
        config,
        db,
        svc,
        registry,
    ):
        from ..exceptions import KBNotFoundError

        try:
            result = registry.health_kb(kb_name)
        except KBNotFoundError as e:
            _kb_error(e, output_format)

        formatted = _format_output(result, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            _exit_if_folder_gone(registry, kb_name)
            return

        status = Text.from_markup(
            "[green]Healthy[/green]" if result["healthy"] else "[red]Unhealthy[/red]"
        )
        console.print(markup_line("\n[bold]{}[/bold]: {}", kb_name, status))
        console.print(
            path_line(
                "  Path: ", result["path"], f" ({'exists' if result['path_exists'] else 'MISSING'})"
            )
        )
        console.print(
            markup_line(
                "  Files: {}, Indexed entries: {}", result["file_count"], result["entry_count"]
            )
        )
        console.print(markup_line("  Last indexed: {}", result["last_indexed"] or "never"))
        console.print(markup_line("  Source: {}", result["source"]))
        for err in result.get("schema_errors", []):
            console.print(
                markup_line("  kb.yaml failed to load: {}", err["error"]),
                markup=False,
                highlight=False,
            )
        if result.get("type_name_drift_total"):
            console.print(
                markup_line(
                    "  [yellow]Type name drift: {} group(s); use --format json for spellings[/yellow]",
                    result["type_name_drift_total"],
                )
            )
        if result.get("unlisted_entry_files"):
            count = result["unlisted_entry_files"]
            noun = "entry file" if count == 1 else "entry files"
            console.print(
                markup_line(
                    "  [yellow]{} {} the index does not list; `pyrite index health` names them[/yellow]",
                    count,
                    noun,
                )
            )
        _exit_if_folder_gone(registry, kb_name)


def _exit_if_folder_gone(registry, kb_name: str) -> None:
    """`kb health` exits 1 for a KB whose folder is gone, after its report
    (#2123; the maintainer's decision of 2026-12-14): the check failed, and
    a script must be able to tell (docs/json-contracts.md, "Check
    commands"). The report itself is unchanged. "Gone" is decided once, by
    the one presence check (``KBConfig.require_folder``): missing, a file, or
    a link to nothing. The report's ``path_exists`` is not asked: it says
    only the first and the last."""
    from ..exceptions import KBUnreadableError

    kb = registry.get_kb_config(kb_name)
    if kb is None:
        return
    try:
        kb.require_folder()
    except KBUnreadableError:
        raise typer.Exit(1) from None


def _print_left_out(console, skipped: list[dict] | None) -> None:
    """The changes a commit left uncommitted, each as ``path (reason)``
    (docs/json-contracts.md, "KB commit answer")."""
    if not skipped:
        return
    console.print(markup_line("[yellow]Left uncommitted:[/yellow] {}", len(skipped)))
    for entry in skipped:
        console.print(
            path_line("  ", entry["path"], markup_line(" ({})", entry["reason"]), style="dim")
        )


class _CommitFailedError(PyriteError):
    """The commit was asked for and git did not make it: a hook rejected it,
    another commit held the index, staging failed, or a merge is in progress.
    The message is the commit's own fixed text (git's is in the log)."""

    error_code = "COMMIT_FAILED"


class _CommitPathRefusedError(ValidationError):
    """A caller's commit path was refused before anything was staged (absolute,
    empty, a NUL byte, or leaving the KB); the message says which."""

    error_code = "OUTSIDE_KB_ROOT"


@kb_app.command("commit")
def kb_commit(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    message: str = typer.Option(..., "--message", "-m", help="Commit message"),
    paths: list[str] | None = typer.Option(
        None,
        "--path",
        "-p",
        help="A KB-relative name to commit, with everything under it (repeatable; "
        "every change of the KB if omitted). Literal, not a pattern",
    ),
    sign_off: bool = typer.Option(False, "--signoff", "-s", help="Add Signed-off-by line"),
    output_format: str = OUTPUT_FORMAT,
) -> Outcome:
    """Commit changes in a KB's git repository.

    The answer is the commit answer REST and MCP give (docs/json-contracts.md,
    "KB commit answer"): files committed and skipped (each change left
    out, with its reason). The exit code follows what happened (ADR-0046):
    0 when every change was committed or there was nothing to commit, 3 when
    a commit was made and a change was left out, 1 when changes were left out
    and nothing could be committed, and 1 with the error shape when the
    commit was refused or failed. A --path that names no change is left
    out (no_change), so kb commit -p <unchanged file> alone exits 1.

    JSON is the default. Pass --format text (also known as rich) for human output.
    """
    with cli_context(kbs=(kb_name,)) as (config, db, svc):
        from ..services.export_service import ExportService

        try:
            result = ExportService(config, db).commit_kb(
                kb_name, message=message, paths=paths, sign_off=sign_off, run_hooks=True
            )
        except NotAGitRepoError as e:
            # The local CLI may show the KB's path; REST and MCP may not (#2054).
            e.suggestion = e.local_suggestion
            raise

    skipped = result.get("skipped") or []
    if result["success"]:

        def rich(console, data: dict) -> None:
            console.print(markup_line("[green]Committed:[/green] {}", data["commit_hash"][:8]))
            console.print(markup_line("  {} file(s) changed", data["files_changed"]))
            for f in data.get("files") or []:
                console.print(path_line("  ", f, style="dim"))
            _print_left_out(console, data.get("skipped"))

        # A commit with a change left out did part of what was asked.
        return Outcome.from_counts(1, len(skipped), result, rich=rich)

    if result.get("error") == "No changes to commit" and "error_code" not in result:

        def rich_none(console, data: dict) -> None:
            console.print("[yellow]No commit:[/yellow] No changes to commit")
            _print_left_out(console, data.get("skipped"))

        # Nothing to commit is the asked-for end state (done); changes left
        # out with nothing committed is none of what was asked (nothing).
        return Outcome.from_counts(0, len(skipped), result, rich=rich_none)

    # A path was refused (its code kept), a hook rejected the commit, the index
    # was locked: the commit was asked for and did not happen (#526). The
    # cause is the commit's error, whatever was also left out.
    error = result.get("error", "Unknown error")
    if result.get("error_code") == "OUTSIDE_KB_ROOT":
        raise _CommitPathRefusedError(error)
    raise _CommitFailedError(error)


@kb_app.command("push")
def kb_push(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    remote: str = typer.Option("origin", "--remote", "-r", help="Remote name"),
    branch: str | None = typer.Option(None, "--branch", "-b", help="Branch to push"),
):
    """Push KB commits to a remote repository."""
    with cli_context(kbs=(kb_name,), output_format="rich") as (config, db, svc):
        from ..services.export_service import ExportService

        export_svc = ExportService(config, db)
        try:
            result = export_svc.push_kb(kb_name, remote=remote, branch=branch)
        except NotAGitRepoError as e:
            # The local CLI may show the KB's path; REST and MCP may not (#2098).
            from ..utils.errors import cli_error_from

            e.suggestion = e.local_suggestion
            cli_error_from(e)
        except Exception as e:
            _kb_error(e)

        if result["success"]:
            console.print(markup_line("[green]Pushed:[/green] {}", result["message"]))
        else:
            from ..utils.errors import cli_error

            cli_error(result["message"], error_code="PUSH_FAILED", retryable=True)


@kb_app.command("gc")
def kb_gc():
    """Garbage-collect expired ephemeral KBs."""
    with cli_context() as (config, db, svc):
        from ..services.ephemeral_service import EphemeralKBService

        eph_svc = EphemeralKBService(config, db)
        removed = eph_svc.gc_ephemeral_kbs()

        if removed:
            for name in removed:
                console.print(markup_line("  [red]Removed:[/red] {}", name))
            console.print(
                markup_line("[green]Garbage collected {} expired KB(s).[/green]", len(removed))
            )
        else:
            console.print("[dim]No expired ephemeral KBs found.[/dim]")


# =========================================================================
# Schema provisioning
# =========================================================================

schema_app = typer.Typer(help="Schema provisioning — manage kb.yaml types programmatically")
kb_app.add_typer(schema_app, name="schema")


@schema_app.command("show")
def schema_show(
    kb_name: str = typer.Argument(..., help="Knowledge base name"),
    output_format: str = typer.Option(
        "json",
        "--format",
        "-f",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Show the current schema for a KB."""
    from ..services.schema_service import SchemaService

    config = get_config_with_registered_kbs(load_config(), name=kb_name)
    require_kb(config, kb_name, output_format=output_format)
    try:
        svc = SchemaService(config)
        result = svc.show_schema(kb_name)
    except (PyriteError, ValueError) as e:
        _kb_error(e, output_format)

    formatted = _format_output(result, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        return

    console.print(markup_line("\n[bold]Schema for {}[/bold]", kb_name))
    types = result.get("types", {})
    if types:
        table = Table(title="Types")
        table.add_column("Type", style="cyan")
        table.add_column("Description")
        table.add_column("Required")
        table.add_column("Optional")
        table.add_column("Subdirectory")
        for name, tdef in types.items():
            table.add_row(
                literal(name),
                literal(tdef.get("description", "")),
                literal(", ".join(tdef.get("required", []))),
                literal(", ".join(tdef.get("optional", []))),
                literal(tdef.get("subdirectory", "")),
            )
        console.print(table)
    else:
        console.print("  [dim]No types defined[/dim]")

    policies = result.get("policies", {})
    if policies:
        console.print(markup_line("\n  [bold]Policies:[/bold] {}", policies))
    validation = result.get("validation", {})
    if validation:
        console.print(markup_line("  [bold]Validation:[/bold] {}", validation))


@schema_app.command("add-type")
def schema_add_type(
    kb_name: str = typer.Argument(..., help="Knowledge base name"),
    type_name: str = typer.Option(..., "--type", "-t", help="Type name to add"),
    description: str = typer.Option("", "--description", "-d", help="Type description"),
    required: str = typer.Option("", "--required", "-r", help="Comma-separated required fields"),
    optional: str = typer.Option("", "--optional", "-o", help="Comma-separated optional fields"),
    subdirectory: str = typer.Option("", "--subdirectory", "-s", help="Subdirectory for files"),
    output_format: str = typer.Option(
        "json",
        "--format",
        "-f",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Add a type definition to a KB's schema."""
    from ..services.schema_service import SchemaService

    config = get_config_with_registered_kbs(load_config(), name=kb_name)
    require_kb(config, kb_name, output_format=output_format)
    type_def: dict[str, Any] = {}
    if description:
        type_def["description"] = description
    if required:
        type_def["required"] = [f.strip() for f in required.split(",") if f.strip()]
    if optional:
        type_def["optional"] = [f.strip() for f in optional.split(",") if f.strip()]
    if subdirectory:
        type_def["subdirectory"] = subdirectory

    try:
        svc = SchemaService(config)
        result = svc.add_type(kb_name, type_name, type_def)
    except (PyriteError, ValueError) as e:
        _kb_error(e, output_format)

    formatted = _format_output(result, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        return

    console.print(markup_line("[green]Added type:[/green] {} to {}", type_name, kb_name))


@schema_app.command("remove-type")
def schema_remove_type(
    kb_name: str = typer.Argument(..., help="Knowledge base name"),
    type_name: str = typer.Option(..., "--type", "-t", help="Type name to remove"),
    output_format: str = typer.Option(
        "json",
        "--format",
        "-f",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Remove a type definition from a KB's schema."""
    from ..services.schema_service import SchemaService

    config = get_config_with_registered_kbs(load_config(), name=kb_name)
    require_kb(config, kb_name, output_format=output_format)
    try:
        svc = SchemaService(config)
        result = svc.remove_type(kb_name, type_name)
    except (PyriteError, ValueError) as e:
        _kb_error(e, output_format)

    formatted = _format_output(result, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        return

    console.print(markup_line("[green]Removed type:[/green] {} from {}", type_name, kb_name))


@schema_app.command("set")
def schema_set(
    kb_name: str = typer.Argument(..., help="Knowledge base name"),
    schema_file: Path = typer.Option(..., "--schema-file", "-s", help="YAML file with schema"),
    output_format: str = typer.Option(
        "json",
        "--format",
        "-f",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Replace schema from a YAML file."""
    from ..services.schema_service import SchemaService
    from ..utils.yaml import load_yaml_file as load_yaml
    from .context import input_file_or_exit

    # Before the KB lookup: that opens (and may create) the index DB.
    input_file_or_exit(schema_file, "Schema file", output_format)

    config = get_config_with_registered_kbs(load_config(), name=kb_name)
    require_kb(config, kb_name, output_format=output_format)

    schema = load_yaml(schema_file)

    try:
        svc = SchemaService(config)
        result = svc.set_schema(kb_name, schema)
    except (PyriteError, ValueError) as e:
        _kb_error(e, output_format)

    formatted = _format_output(result, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        return

    console.print(
        markup_line("[green]Set schema:[/green] {} types in {}", result["type_count"], kb_name)
    )
