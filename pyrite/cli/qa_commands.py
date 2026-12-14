"""
QA validation and assessment commands for pyrite CLI.

Commands: validate, duplicates, status, assess
"""

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from ..arguments import QA_SEVERITY
from ..exceptions import ValidationError
from ..services.access_policy import UNSCOPED, named_kb
from .arguments import typer_bounds
from .context import cli_context, require_entry_kb
from .outcome import Outcome
from .output import (
    OUTPUT_FORMAT,
    cli_console,
    emit,
    literal,
    markup_line,
    output_format_choice,
    validate_output_format,
)


def _unit_interval(value: str) -> float:
    """Parse a number from 0 to 1; NaN and the infinities are refused.

    ``min=0, max=1`` is not enough: NaN compares false with both bounds, so Typer
    0.27 lets it through. A parameter *callback* is forbidden on the Outcome
    contract, and Typer 0.29 removed the ``click_type`` keyword, so the range is checked
    in a ``parser=`` function, at parse time, where a refusal is the usage error
    (exit 2) a bad range already is. The error is ``typer.BadParameter``: Typer
    vendors click, and only its own class is answered as ``USAGE_ERROR`` (exit 2).
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise typer.BadParameter(f"{value!r} is not a valid number")
    if not 0.0 <= number <= 1.0:
        raise typer.BadParameter(f"{value!r} is not in the range 0 to 1")
    return number


qa_app = typer.Typer(help="Quality assurance validation and assessment")
console = cli_console()


def _format_output(data: dict, fmt: str) -> str | None:
    from .output import format_output

    return format_output(data, fmt)


@qa_app.command("validate")
def qa_validate(
    kb_name: str | None = typer.Argument(None, help="KB to validate (all if omitted)"),
    entry: str | None = typer.Option(None, "--entry", "-e", help="Validate single entry by ID"),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, yaml",
    ),
    severity: str | None = typer.Option(
        None,
        "--severity",
        "-s",
        **typer_bounds(QA_SEVERITY),
        help="Minimum severity filter: error, warning, info",
    ),
):
    """Validate KB structural integrity.

    Checks for missing titles, empty bodies, broken links, orphan entries (an
    orphan has neither incoming nor outgoing links, while 'has no outgoing links'
    is a separate rubric warning), invalid dates, importance out of range,
    and schema violations.
    """
    from ..services.qa_service import QAService

    if entry and not named_kb(kb_name):
        kb_name = require_entry_kb(entry, kb_name, output_format=output_format)

    # A check: a KB whose folder is gone is a `kb_unreadable` issue in its
    # report, as before #2403, not a refusal (like `kb validate`).
    with cli_context(kbs=(kb_name,), output_format=output_format, require_folder=False) as (
        config,
        db,
        svc,
    ):
        qa = QAService(config, db)

        if entry and kb_name:
            result = qa.validate_entry(entry, kb_name, readable_kbs=UNSCOPED)
            issues = result["issues"]
        elif kb_name:
            result = qa.validate_kb(kb_name, readable_kbs=UNSCOPED)
            issues = result["issues"]
        else:
            result = qa.validate_all(readable_kbs=UNSCOPED)
            issues = []
            for kb in result["kbs"]:
                issues.extend(kb["issues"])

        # Filter by severity: the parser let through only a QA_SEVERITY value (#2301).
        if severity:
            severity_order = {"error": 0, "warning": 1, "info": 2}
            min_level = severity_order[severity]
            issues = [
                i for i in issues if severity_order.get(i.get("severity", "info"), 2) <= min_level
            ]

        formatted = _format_output({"issues": issues, "count": len(issues)}, output_format)
        # ADR-0046: a check command exits 1 when it found an error, in every
        # format. The formatted branch used to return before the verdict, so
        # `--format json` (the default) hid a failing check behind exit 0.
        error_count = sum(1 for i in issues if i.get("severity") == "error")
        if formatted is not None:
            emit(formatted, output_format)
            if error_count > 0:
                raise typer.Exit(1)
            return

        # Rich output
        if not issues:
            console.print("[green]No issues found.[/green]")
            return

        table = Table(title="QA Issues")
        table.add_column("KB", style="dim")
        table.add_column("Entry", style="cyan")
        table.add_column("Rule")
        table.add_column("Severity")
        table.add_column("Message")

        severity_styles = {"error": "red", "warning": "yellow", "info": "dim"}

        for issue in issues:
            sev = issue.get("severity", "info")
            table.add_row(
                literal(issue.get("kb_name", "")),
                literal(issue.get("entry_id", "")),
                literal(issue.get("rule", "")),
                markup_line(
                    f"[{severity_styles.get(sev, 'dim')}]{{}}[/{severity_styles.get(sev, 'dim')}]",
                    sev,
                ),
                literal(issue.get("message", "")),
            )

        console.print(table)

        # Summary
        error_count = sum(1 for i in issues if i.get("severity") == "error")
        warn_count = sum(1 for i in issues if i.get("severity") == "warning")
        info_count = sum(1 for i in issues if i.get("severity") == "info")
        console.print(
            markup_line(
                "\n[bold]Total:[/bold] {} issues ([red]{} errors[/red], [yellow]{} warnings[/yellow], [dim]{} info[/dim])",
                len(issues),
                error_count,
                warn_count,
                info_count,
            )
        )

        if error_count > 0:
            raise typer.Exit(1)


@qa_app.command("duplicates")
def qa_duplicates(
    entry_type: str = typer.Option(..., "--type", "-t", help="Entry type to compare"),
    status: str | None = typer.Option(
        None,
        "--status",
        help="Comma-separated statuses to keep; default: live entries only",
    ),
    threshold: float = typer.Option(
        0.62,
        "--threshold",
        parser=_unit_interval,
        metavar="SCORE",
        help="Minimum score, a number from 0 to 1; a pair at or above it is a candidate",
    ),
    strip_prefix: list[str] | None = typer.Option(
        None,
        "--strip-prefix",
        help="ID prefix to remove before comparing (repeatable, comma-separated accepted)",
    ),
    output_format: str = OUTPUT_FORMAT,
) -> Outcome:
    """Candidate near-duplicate entries of one type; never merges.

    Scores two signals, the id slug and the title, by word overlap (Jaccard).
    Finding candidates is not a failure: the command exits 0 when it ran.
    """
    from ..services.qa_service import QAService

    if not entry_type.strip():
        raise ValidationError("--type must name an entry type")
    statuses = None
    if status is not None:
        statuses = {part.strip().lower() for part in status.split(",") if part.strip()}
        if not statuses:
            raise ValidationError("--status must name at least one status")
    prefixes = tuple(
        part.strip() for value in (strip_prefix or []) for part in value.split(",") if part.strip()
    )

    with cli_context(kbs=()) as (config, db, _svc):
        result = QAService(config, db).find_duplicates(
            entry_type.strip(),
            readable_kbs=UNSCOPED,
            statuses=statuses,
            threshold=threshold,
            strip_prefixes=prefixes,
        )

    def render(console: Console, data: dict) -> None:
        for row in data.get("unreadable_kbs", []):
            console.print(
                markup_line("Not compared: {}: {}", row["kb"], row["error"]), markup=False
            )
        if data["skipped_tokens"]:
            console.print(
                markup_line(
                    "Common-token expansion skipped for {} tokens; near-match coverage is incomplete. Exact token-set matches are included.",
                    data["skipped_tokens"],
                )
            )
        if not data["pairs"]:
            console.print(
                markup_line("No candidate duplicates of type {}.", repr(data["entry_type"]))
            )
            return
        for pair in data["pairs"]:
            first, second = pair["a"], pair["b"]
            console.print(
                markup_line(
                    "{}  {}/{}  ~  {}/{}  \\[{}]",
                    format(pair["score"], ".2f"),
                    first["kb_name"],
                    first["id"],
                    second["kb_name"],
                    second["id"],
                    pair["signal"],
                ),
                markup=False,
                highlight=False,
            )

    if result.get("unreadable_kbs"):
        # A KB left out (its kb.yaml does not load, or its files cannot be
        # read): the report is not whole, exit 3 (#1547).
        return Outcome.partial(result, rich=render)
    return Outcome.done(result, rich=render)


@qa_app.command("assess")
def qa_assess(
    kb_name: str = typer.Argument(..., help="KB to assess"),
    entry: str | None = typer.Option(None, "--entry", "-e", help="Assess single entry by ID"),
    tier: int = typer.Option(
        1,
        "--tier",
        "-t",
        min=1,
        max=2,
        help="Assessment tier: 1=structural; 2=structural plus the model-judged rubric "
        "(needs a configured model, else refused with AI_NOT_CONFIGURED)",
    ),
    max_age: int = typer.Option(
        24,
        "--max-age",
        min=0,
        help="Skip entries assessed within N hours (0 = reassess all)",
    ),
    create_tasks: bool = typer.Option(
        False, "--create-tasks", help="Create tasks for failed assessments"
    ),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, yaml",
    ),
):
    """Run QA assessment on entries, creating assessment records.

    Assesses entry quality and creates qa_assessment entries in the KB.
    Use --create-tasks to auto-generate tasks for failures.

    A tier that does not run records nothing: an unknown tier, or tier 2 with
    no model, is refused; a single entry the model did not answer for is
    refused with EVALUATION_FAILED; a KB run lists such entries under
    `failed`, and tasks it could not create under `tasks_failed`.
    """
    from ..exceptions import PyriteError
    from ..services.llm_service import LLMService
    from ..services.qa_service import QAService
    from ..utils.errors import cli_error_from

    with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
        # The model is wired as `ci` and MCP wire it; tier 2 is refused when
        # it is not configured (QAService.require_tier).
        qa = QAService(config, db, llm_service=LLMService(config.settings) if tier >= 2 else None)

        try:
            if entry:
                result = qa.assess_entry(
                    entry,
                    kb_name,
                    tier=tier,
                    create_task_on_fail=create_tasks,
                    readable_kbs=UNSCOPED,
                )
            else:
                result = qa.assess_kb(
                    kb_name,
                    tier=tier,
                    max_age_hours=max_age,
                    create_task_on_fail=create_tasks,
                    readable_kbs=UNSCOPED,
                )
        except PyriteError as exc:
            cli_error_from(exc, output_format)

        if entry:
            data = {
                "assessment_id": result["assessment_id"],
                "target_entry": result["target_entry"],
                "qa_status": result["qa_status"],
                "issues_found": result["issues_found"],
            }
            if "task_failed" in result:
                data["task_failed"] = result["task_failed"]
        else:
            data = {
                "kb_name": result["kb_name"],
                "assessed": result["assessed"],
                "skipped": result["skipped"],
                "results": [
                    {
                        "assessment_id": r["assessment_id"],
                        "target_entry": r["target_entry"],
                        "qa_status": r["qa_status"],
                        "issues_found": r["issues_found"],
                    }
                    for r in result["results"]
                ],
                "failed": result["failed"],
                "tasks_failed": result["tasks_failed"],
            }

        formatted = _format_output(data, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            if output_format in ("csv", "markdown"):
                # These formats render `results` only; what was not assessed,
                # and tasks not created, still reach the reader (#795).
                for f in data.get("failed", []):
                    emit(
                        f"not assessed: {f['entry_id']}: {f['error_code']}: {f['reason']}",
                        err=True,
                    )
                for t in data.get("tasks_failed", []):
                    emit(f"task not created: {t['entry_id']}: {t['reason']}", err=True)
            return

        # Rich output
        if entry:
            status_style = {"pass": "green", "warn": "yellow", "fail": "red"}.get(
                result["qa_status"], ""
            )
            console.print(
                markup_line(
                    f"[bold]Assessment:[/bold] {{}}\n  Target: {{}}\n  Status: [{status_style}]{{}}[/{status_style}]\n  Issues: {{}}",
                    result["assessment_id"],
                    result["target_entry"],
                    result["qa_status"],
                    result["issues_found"],
                )
            )
        else:
            console.print(
                markup_line(
                    "[bold]KB Assessment: {}[/bold]\n  Assessed: {}\n  Skipped: {}",
                    kb_name,
                    result["assessed"],
                    result["skipped"],
                )
            )
            if result["results"]:
                table = Table(title="Results")
                table.add_column("Entry", style="cyan")
                table.add_column("Status")
                table.add_column("Issues", justify="right")

                status_styles = {"pass": "green", "warn": "yellow", "fail": "red"}
                for r in result["results"]:
                    s = r["qa_status"]
                    table.add_row(
                        literal(r["target_entry"]),
                        markup_line(
                            f"[{status_styles.get(s, '')}]{{}}[/{status_styles.get(s, '')}]", s
                        ),
                        literal(str(r["issues_found"])),
                    )
                console.print(table)
            for f in result["failed"]:
                console.print(
                    markup_line(
                        "  [red]not assessed[/red] {}: {}: {}",
                        f["entry_id"],
                        f["error_code"],
                        f["reason"],
                    )
                )
        for t in result.get("tasks_failed") or (
            [result["task_failed"]] if "task_failed" in result else []
        ):
            console.print(
                markup_line("  [red]task not created[/red] for {}: {}", t["entry_id"], t["reason"])
            )


@qa_app.command("status")
def qa_status(
    kb_name: str | None = typer.Argument(None, help="KB to check (all if omitted)"),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, yaml",
    ),
):
    """Show QA status dashboard with issue counts and coverage."""
    from ..services.qa_service import QAService

    with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
        qa = QAService(config, db)
        status = qa.get_status(kb_name=kb_name, readable_kbs=UNSCOPED)

        # Add coverage stats if a specific KB is given
        if kb_name:
            status["coverage"] = qa.get_coverage(kb_name)

        formatted = _format_output(status, output_format)
        if formatted is not None:
            emit(formatted, output_format)
            return

        # Rich output
        console.print("\n[bold]QA Status[/bold]")
        console.print(markup_line("  Total entries: {}", status["total_entries"]))
        console.print(markup_line("  Total issues: {}", status["total_issues"]))

        if status["issues_by_severity"]:
            console.print("\n[bold]By Severity:[/bold]")
            for sev, count in sorted(status["issues_by_severity"].items()):
                style = {"error": "red", "warning": "yellow", "info": "dim"}.get(sev, "")
                console.print(markup_line(f"  [{style}]{{}}: {{}}[/{style}]", sev, count))

        if status["issues_by_rule"]:
            console.print("\n[bold]By Rule:[/bold]")
            for rule, count in sorted(status["issues_by_rule"].items(), key=lambda x: -x[1]):
                console.print(markup_line("  {}: {}", rule, count))

        if "coverage" in status:
            cov = status["coverage"]
            console.print("\n[bold]Coverage:[/bold]")
            console.print(markup_line("  Total entries: {}", cov["total"]))
            console.print(markup_line("  Assessed: {}", cov["assessed"]))
            console.print(markup_line("  Unassessed: {}", cov["unassessed"]))
            console.print(markup_line("  Coverage: {}%", cov["coverage_pct"]))
            if cov.get("by_status"):
                for s, cnt in cov["by_status"].items():
                    style = {"pass": "green", "warn": "yellow", "fail": "red"}.get(s, "")
                    console.print(markup_line(f"    [{style}]{{}}: {{}}[/{style}]", s, cnt))


@qa_app.command("checkers")
def qa_checkers(
    kb_name: str | None = typer.Option(
        None, "--kb", "-k", help="Show rubric coverage for a specific KB"
    ),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=output_format_choice("json", "rich"),
        help="Output format: json, rich",
    ),
):
    """List available rubric checkers and per-KB coverage.

    Without --kb, lists all registered checkers (core + plugins).
    With --kb, shows which rubric items are checker-bound, schema-covered,
    or judgment-only for each type in that KB.
    """

    if kb_name:
        _show_kb_coverage(kb_name, output_format)
    else:
        _show_all_checkers(output_format)


def _show_all_checkers(output_format: str) -> None:
    """List all registered checkers (core + plugins)."""
    from ..plugins.registry import get_registry
    from ..services.rubric_checkers import NAMED_CHECKERS

    all_checkers = get_registry().get_all_rubric_checkers()

    # Determine which are core vs plugin
    core_names = set(NAMED_CHECKERS.keys())

    if output_format == "json":
        import json

        data = {
            "core": sorted(core_names),
            "plugin": sorted(set(all_checkers.keys()) - core_names),
        }
        typer.echo(json.dumps(data, indent=2))
        return

    # Rich output
    table = Table(title="Available Rubric Checkers")
    table.add_column("Name", style="cyan")
    table.add_column("Source", style="dim")
    table.add_column("Description")

    for name in sorted(all_checkers.keys()):
        fn = all_checkers[name]
        source = "core" if name in core_names else name.split(".")[0] if "." in name else "plugin"
        doc = (fn.__doc__ or "").split("\n")[0].strip()
        table.add_row(literal(name), literal(source), literal(doc))

    console.print(table)
    console.print(markup_line("\n[bold]{}[/bold] checkers available", len(all_checkers)))


def _show_kb_coverage(kb_name: str, output_format: str) -> None:
    """Show rubric coverage for a specific KB."""
    from ..plugins.registry import get_registry
    from ..schema.core_types import SYSTEM_INTENT, resolve_type_metadata
    from .context import cli_context

    with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
        kb_config = config.get_kb(kb_name)
        if not kb_config:
            console.print(markup_line("[red]KB '{}' not found[/red]", kb_name))
            raise typer.Exit(1)

        kb_schema = kb_config.kb_schema
        all_checkers = get_registry().get_all_rubric_checkers()

        # Get all entry types in this KB
        entry_types = sorted(t for t in svc.get_distinct_types(kb_name=kb_name) if t)

        total_checker = 0
        total_schema = 0
        total_judgment = 0

        def _count_item(kind: str) -> None:
            nonlocal total_checker, total_schema, total_judgment
            if kind == "checker":
                total_checker += 1
            elif kind == "schema":
                total_schema += 1
            else:
                total_judgment += 1

        # System-level rubric (always applies)
        system_rubric = SYSTEM_INTENT.get("evaluation_rubric", [])
        if system_rubric:
            console.print(
                markup_line("\n[bold]System rubric ({} items):[/bold]", len(system_rubric))
            )
            for item in system_rubric:
                label, kind = _classify_rubric_item(item, all_checkers)
                _print_rubric_line(label, kind, item)
                _count_item(kind)

        # KB-level rubric
        kb_rubric = (kb_schema.evaluation_rubric if kb_schema else []) or []
        if kb_rubric:
            console.print(markup_line("\n[bold]KB-level rubric ({} items):[/bold]", len(kb_rubric)))
            for item in kb_rubric:
                label, kind = _classify_rubric_item(item, all_checkers)
                _print_rubric_line(label, kind, item)
                _count_item(kind)

        # Per-type rubric
        for entry_type in entry_types:
            type_meta = resolve_type_metadata(entry_type, kb_schema)
            rubric = type_meta.get("evaluation_rubric", [])
            if not rubric:
                continue
            console.print(
                markup_line("\n[bold]Type: {} ({} items):[/bold]", entry_type, len(rubric))
            )
            for item in rubric:
                label, kind = _classify_rubric_item(item, all_checkers)
                _print_rubric_line(label, kind, item)
                _count_item(kind)

        console.print(
            markup_line(
                "\n[bold]Summary:[/bold] {} checker-bound, {} schema-covered, {} judgment-only",
                total_checker,
                total_schema,
                total_judgment,
            )
        )


def _classify_rubric_item(item: str | dict, checkers: dict) -> tuple[str, str]:
    """Classify a rubric item. Returns (display_text, kind)."""
    if isinstance(item, dict):
        text = item.get("text", "")
        if item.get("covered_by"):
            return text, "schema"
        checker_name = item.get("checker")
        if checker_name:
            if checker_name in checkers:
                return text, "checker"
            return text, "unknown"
        return text, "judgment"
    # Plain string — always judgment-only
    return item, "judgment"


def _print_rubric_line(text: str, kind: str, item: str | dict) -> None:
    """Print a single rubric item with classification tag."""
    styles = {
        "checker": "[green]\\[checker][/green]",
        "schema": "[blue]\\[schema][/blue]",
        "judgment": "[yellow]\\[judgment][/yellow]",
        "unknown": "[red]\\[unknown][/red]",
    }
    tag = Text.from_markup(styles.get(kind, "[dim]\\[?][/dim]"))
    checker_info = ""
    if isinstance(item, dict) and item.get("checker"):
        checker_info = f" → {item['checker']}"
    elif isinstance(item, dict) and item.get("covered_by"):
        checker_info = f" (covered by: {item['covered_by']})"
    console.print(markup_line('  {}  "{}"{}', tag, text, checker_info))


@qa_app.command("gaps")
def qa_gaps(
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB to analyze"),
    threshold: int = typer.Option(
        3,
        "--threshold",
        "-t",
        min=0,
        help="Minimum entries per type to not flag as sparse",
    ),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=output_format_choice("json", "rich"),
        help="Output format: json, rich",
    ),
):
    """Report structural coverage gaps in a KB.

    Identifies missing entry types, sparse types, unused tags from kb.yaml,
    entries with no outbound links (which is why this count can be larger than
    'qa validate's orphan count, which requires neither incoming nor outgoing links),
    and distribution stats. No LLM dependency — pure structural analysis.
    """
    import json as json_mod

    from ..services.qa_service import QAService

    with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
        qa = QAService(config, db)
        result = qa.analyze_gaps(kb_name, threshold=threshold)

        if "error" in result:
            console.print(markup_line("[red]{}[/red]", result["error"]))
            raise typer.Exit(1)

        if output_format == "json":
            typer.echo(json_mod.dumps(result, indent=2))
            return

        # Rich output
        console.print(markup_line("\n[bold]Coverage Gaps Report: {}[/bold]", kb_name))
        console.print(markup_line("  Total entries: {}", result["total_entries"]))
        console.print(markup_line("  Threshold: {}", result["threshold"]))

        # Empty types
        if result["empty_types"]:
            console.print(
                markup_line(
                    "\n[bold yellow]Empty types ({}):[/bold yellow]", len(result["empty_types"])
                )
            )
            for t in result["empty_types"]:
                console.print(markup_line("  [yellow]- {}[/yellow]", t))
        else:
            console.print("\n[green]No empty types[/green]")

        # Sparse types
        if result["sparse_types"]:
            console.print(
                markup_line(
                    "\n[bold yellow]Sparse types (<{} entries, {}):[/bold yellow]",
                    threshold,
                    len(result["sparse_types"]),
                )
            )
            for item in result["sparse_types"]:
                console.print(
                    markup_line("  [yellow]- {}: {} entries[/yellow]", item["type"], item["count"])
                )

        # Unused tags
        if result["unused_tags"]:
            console.print(
                markup_line(
                    "\n[bold yellow]Tags from kb.yaml with 0 entries ({}):[/bold yellow]",
                    len(result["unused_tags"]),
                )
            )
            for t in result["unused_tags"]:
                console.print(markup_line("  [yellow]- #{}[/yellow]", t))

        # No outlinks
        no_out = result["no_outlinks"]
        if no_out:
            console.print(
                markup_line("\n[bold]Entries with no outbound links ({}):[/bold]", len(no_out))
            )
            table = Table()
            table.add_column("ID", style="cyan")
            table.add_column("Type", style="dim")
            table.add_column("Title")
            for e in no_out[:50]:
                table.add_row(literal(e["id"]), literal(e["type"]), literal(e["title"]))
            console.print(table)
            if len(no_out) > 50:
                console.print(markup_line("  [dim]... and {} more[/dim]", len(no_out) - 50))

        # No inlinks
        no_in = result["no_inlinks"]
        if no_in:
            console.print(
                markup_line("\n[bold]Entries with no inbound links ({}):[/bold]", len(no_in))
            )
            table = Table()
            table.add_column("ID", style="cyan")
            table.add_column("Type", style="dim")
            table.add_column("Title")
            for e in no_in[:50]:
                table.add_row(literal(e["id"]), literal(e["type"]), literal(e["title"]))
            console.print(table)
            if len(no_in) > 50:
                console.print(markup_line("  [dim]... and {} more[/dim]", len(no_in) - 50))

        # Distribution
        dist = result["distribution"]
        if dist["entries_per_type"]:
            console.print("\n[bold]Entries per type:[/bold]")
            for t, c in sorted(dist["entries_per_type"].items(), key=lambda x: -x[1]):
                console.print(markup_line("  {}: {}", t, c))

        if dist["top_tags"]:
            console.print("\n[bold]Top tags (up to 20):[/bold]")
            for item in dist["top_tags"]:
                console.print(markup_line("  #{}: {}", item["tag"], item["count"]))

        if dist["importance"]:
            console.print("\n[bold]Entries per importance:[/bold]")
            for band, c in sorted(
                dist["importance"].items(),
                key=lambda x: (x[0] == "unset", x[0]),
            ):
                label = f"importance={band}" if band != "unset" else "importance unset"
                console.print(markup_line("  {}: {}", label, c))


@qa_app.command("fix")
def qa_fix(
    kb_name: str = typer.Option(..., "--kb", "-k", help="KB to fix"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would change without writing"),
    fix_rule: list[str] | None = typer.Option(
        None,
        "--fix-rule",
        help="Only fix specific rule types (e.g. invalid_date, broken_link, tag_case)",
    ),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=output_format_choice("json", "rich"),
        help="Output format: json, rich",
    ),
):
    """Auto-fix safe structural issues found by validation.

    Fixes: date normalisation, broken wikilinks (by edit distance), and tag
    casing. Unsafe or ambiguous issues are reported for manual resolution, and
    a schema violation is always one of them: a required field is the author's
    to fill, not a value `qa fix` may invent.

    Use --dry-run to preview changes before applying them.
    """
    import json as json_mod

    from ..services.qa_service import QAService

    with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
        qa = QAService(config, db)
        result = qa.fix_kb(
            kb_name, dry_run=dry_run, fix_rules=fix_rule or None, readable_kbs=UNSCOPED
        )

        if output_format == "json":
            typer.echo(json_mod.dumps(result, indent=2, default=str))
            return

        # Rich output
        mode_label = Text.from_markup("[bold yellow]DRY RUN[/bold yellow] — " if dry_run else "")
        console.print(markup_line("\n{}[bold]QA Fix Report: {}[/bold]", mode_label, kb_name))

        # Fixed
        if result["fixed"]:
            console.print(
                markup_line("\n[bold green]Fixed ({}):[/bold green]", result["fixed_count"])
            )
            table = Table()
            table.add_column("Entry", style="cyan")
            table.add_column("Rule", style="dim")
            table.add_column("Field")
            table.add_column("Change", style="green")

            for f in result["fixed"]:
                table.add_row(
                    literal(f.get("entry_id", "")),
                    literal(f.get("rule", "")),
                    literal(f.get("field", "")),
                    literal(f.get("message", "")),
                )
            console.print(table)
        elif not result["failed"]:
            console.print("\n[green]No fixable issues found.[/green]")

        # Failed: the fix was attempted and its write did not land (#788)
        if result["failed"]:
            console.print(
                markup_line("\n[bold red]Failed ({}):[/bold red]", result["failed_count"])
            )
            table = Table()
            table.add_column("Entry", style="cyan")
            table.add_column("Rule", style="dim")
            table.add_column("Change")
            table.add_column("Reason", style="red")
            for f in result["failed"]:
                table.add_row(
                    literal(f.get("entry_id", "")),
                    literal(f.get("rule", "")),
                    literal(f.get("message", "")),
                    literal(f.get("reason", "")),
                )
            console.print(table)

        # Manual
        if result["manual"]:
            console.print(
                markup_line(
                    "\n[bold yellow]Needs manual attention ({}):[/bold yellow]",
                    result["manual_count"],
                )
            )
            table = Table()
            table.add_column("Entry", style="cyan")
            table.add_column("Rule", style="dim")
            table.add_column("Message")
            table.add_column("Reason", style="yellow")

            for m in result["manual"]:
                table.add_row(
                    literal(m.get("entry_id", "")),
                    literal(m.get("rule", "")),
                    literal(m.get("message", "")),
                    literal(m.get("reason", "")),
                )
            console.print(table)

        # Skipped
        if result["skipped"]:
            console.print(
                markup_line(
                    "\n[dim]Skipped: {} (filtered by --fix-rule)[/dim]", result["skipped_count"]
                )
            )

        # Summary
        console.print(
            markup_line(
                "\n[bold]Summary:[/bold] {} fixed, {} failed, {} manual, {} skipped",
                result["fixed_count"],
                result["failed_count"],
                result["manual_count"],
                result["skipped_count"],
            )
        )

        if dry_run and result["fixed_count"] > 0:
            console.print("\n[yellow]Run without --dry-run to apply these fixes.[/yellow]")


@qa_app.command("stale")
def qa_stale(
    kb_name: str = typer.Argument(..., help="KB to check for stale entries"),
    max_age: int = typer.Option(
        90, "--max-age", "-a", min=0, help="Days since last update to consider stale"
    ),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, yaml",
    ),
):
    """Find entries that haven't been updated recently.

    Reports entries older than --max-age days. Historical types (ADR, event,
    timeline) are exempt since they represent past records.
    """
    from ..services.qa_service import QAService

    with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, _svc):
        svc = QAService(config, db)
        results = svc.find_stale(kb_name, max_age_days=max_age)

    data = {
        "kb_name": kb_name,
        "max_age_days": max_age,
        "stale_count": len(results),
        "entries": results,
    }

    formatted = _format_output(data, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        return

    if not results:
        console.print(
            markup_line(
                "[green]No stale entries in '{}' (threshold: {} days)[/green]", kb_name, max_age
            )
        )
        return

    table = Table(title=f"Stale entries in '{kb_name}' (>{max_age} days)")
    table.add_column("ID", style="cyan")
    table.add_column("Type", style="dim")
    table.add_column("Title")
    table.add_column("Days Stale", justify="right", style="yellow")

    for entry in results:
        table.add_row(
            literal(entry["entry_id"]),
            literal(entry["entry_type"]),
            literal(entry["title"]),
            literal(str(entry["days_stale"])),
        )

    console.print(table)
    console.print(markup_line("\n[yellow]{} stale entries found[/yellow]", len(results)))


@qa_app.command("compact")
def qa_compact(
    kb_name: str = typer.Argument(..., help="KB to check for archival candidates"),
    min_age: int = typer.Option(
        90, "--min-age", "-a", min=0, help="Minimum days old to be a candidate"
    ),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, yaml",
    ),
):
    """Find entries that are candidates for archival.

    Identifies completed backlog items and old orphan entries (no links, low
    importance) that could be archived to reduce noise.

    This is a dry-run report — no entries are modified.
    """
    from ..services.qa_service import QAService

    with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, _svc):
        svc = QAService(config, db)
        results = svc.find_archival_candidates(kb_name, min_age_days=min_age)

    data = {
        "kb_name": kb_name,
        "min_age_days": min_age,
        "candidate_count": len(results),
        "entries": results,
    }

    formatted = _format_output(data, output_format)
    if formatted is not None:
        emit(formatted, output_format)
        return

    if not results:
        console.print(
            markup_line(
                "[green]No archival candidates in '{}' (threshold: {} days)[/green]",
                kb_name,
                min_age,
            )
        )
        return

    table = Table(title=f"Archival candidates in '{kb_name}' (>{min_age} days)")
    table.add_column("ID", style="cyan")
    table.add_column("Type", style="dim")
    table.add_column("Title")
    table.add_column("Reason", style="yellow")
    table.add_column("Days Old", justify="right")

    for entry in results:
        table.add_row(
            literal(entry["entry_id"]),
            literal(entry["entry_type"]),
            literal(entry["title"]),
            literal(entry["reason"]),
            literal(str(entry["days_old"])),
        )

    console.print(table)
    console.print(markup_line("\n[yellow]{} archival candidates found[/yellow]", len(results)))
    console.print(
        "[dim]Use 'pyrite update <id> -k <kb> --lifecycle archived' to archive entries[/dim]"
    )


@qa_app.command("check-urls")
def qa_check_urls(
    kb_name: str = typer.Argument(..., help="KB to check source URLs"),
    sample: int = typer.Option(
        0, "--sample", "-s", min=0, help="Check a random sample of N URLs (0=all)"
    ),
    cache_file: str = typer.Option("", "--cache", help="Path to URL check cache file"),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=output_format_choice("json", "rich"),
        help="Output format: json, rich",
    ),
):
    """Check source URLs for liveness (HTTP status).

    Validates that source URLs in KB entries are reachable. Results are cached
    to avoid rechecking on subsequent runs.
    """
    from pathlib import Path

    from ..exceptions import PyriteError
    from ..services.url_checker import URLChecker
    from ..utils.errors import cli_error_from

    cache_path = Path(cache_file) if cache_file else None
    if output_format != "json":
        console.print(markup_line("Collecting URLs from '{}'...", kb_name))
    # cli_context() closes the database on exit, so collect_urls (the only
    # step that reads it) must run inside the block. The HTTP checks below
    # use no database and run after it.
    try:
        with cli_context(kbs=(kb_name,), output_format=output_format) as (_config, db, _svc):
            checker = URLChecker(db, cache_path=cache_path)
            url_entries = checker.collect_urls(kb_name)
    except PyriteError as exc:
        cli_error_from(exc, output_format)

    if not url_entries and output_format != "json":
        console.print("[green]No source URLs found.[/green]")
        return

    urls = list(url_entries.keys())
    if sample and sample < len(urls):
        import random

        urls = random.sample(urls, sample)

    if output_format != "json":
        console.print(markup_line("Checking {} unique URL(s)...", len(urls)))
    results = checker.check_urls(urls) if urls else []
    report = checker.build_report(url_entries, results)

    if output_format == "json":
        import json

        typer.echo(json.dumps(report, indent=2))
        return

    console.print(
        markup_line(
            "\n[green]OK: {}[/green]  [red]Broken: {}[/red]  Total: {}",
            report["ok"],
            report["broken"],
            report["total_urls"],
        )
    )

    if report["broken_details"]:
        table = Table(title="Broken URLs")
        table.add_column("URL", style="red", max_width=60)
        table.add_column("Status", justify="right")
        table.add_column("Entries", style="cyan")

        for detail in report["broken_details"]:
            entries = ", ".join(detail["entry_ids"][:3])
            if len(detail["entry_ids"]) > 3:
                entries += f" (+{len(detail['entry_ids']) - 3} more)"
            status = (
                str(detail["status_code"])
                if detail["status_code"]
                else detail.get("error", "error")
            )
            table.add_row(literal(detail["url"]), literal(status), literal(entries))

        console.print(table)


# =========================================================================
# qa coverage — curation coverage stats — Tier A r2300
# =========================================================================


@qa_app.command("coverage")
def qa_coverage(
    kb_name: str = typer.Argument(..., help="KB to summarize"),
    entry_type: str | None = typer.Option(
        None, "--type", "-t", help="Restrict report to one entry type"
    ),
    output_format: str = typer.Option(
        "rich",
        "--format",
        callback=output_format_choice("json", "rich"),
        help="Output format: rich or json",
    ),
):
    """Curation coverage stats for a KB.

    Aggregates the planning-level numbers `pyrite qa validate` doesn't:
    body coverage, link density, source coverage, status distribution,
    and per-type breakdown. Read-only — never mutates the KB.

    Examples:
        pyrite qa coverage my-research
        pyrite qa coverage my-research --type person
        pyrite qa coverage pyrite --format json
    """
    import json as _json

    from ..services.qa_analytics_service import QAAnalyticsService

    with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, _svc):
        if config.get_kb(kb_name) is None:
            if output_format == "json":
                typer.echo(
                    _json.dumps(
                        {
                            "error": f"KB '{kb_name}' not found",
                            "error_code": "KB_NOT_FOUND",
                        }
                    )
                )
            else:
                console.print(markup_line("[red]KB '{}' not found[/red]", kb_name))
            raise typer.Exit(1)

        analytics = QAAnalyticsService(config, db)
        stats = analytics.coverage_stats(kb_name, entry_type=entry_type)

    if output_format == "json":
        typer.echo(_json.dumps(stats))
        return

    # Rich output — summary box that mirrors the ticket's example shape.
    scope = f" ({entry_type})" if entry_type else ""
    console.print(markup_line("\n[bold]{}{} coverage:[/bold]", kb_name, scope))
    console.print(markup_line("  Entries: {}", stats["total_entries"]))

    if stats["by_type"] and not entry_type:
        types = ", ".join(f"{t}={n}" for t, n in sorted(stats["by_type"].items()))
        console.print(markup_line("  By type: {}", types))

    if stats["by_status"]:
        # Drop empty-string status from the human view if it's the only one.
        statuses = ", ".join(f"{s or '<unset>'}={n}" for s, n in sorted(stats["by_status"].items()))
        console.print(markup_line("  By status: {}", statuses))

    bc = stats["body_coverage"]
    console.print(
        markup_line(
            "  Body: {}/{} have content ({})",
            bc["with_body"],
            bc["total"],
            format(bc["fraction"], ".1%"),
        )
    )

    lc = stats["link_coverage"]
    console.print(
        markup_line(
            "  Links: {}/{} have outlinks, avg {} per entry",
            lc["with_outlinks"],
            lc["total"],
            format(lc["avg_per_entry"], ".2f"),
        )
    )

    sc = stats["source_coverage"]
    console.print(
        markup_line(
            "  Sources (structured): {}/{} ({})",
            sc["with_sources"],
            sc["total"],
            format(sc["fraction"], ".1%"),
        )
    )
