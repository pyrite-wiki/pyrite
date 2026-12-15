"""Task CLI commands.

The first module on the outcome contract (ADR-0046): each command declares
the shared ``--format`` option and returns an ``Outcome`` -- what happened,
the data machine formats print, and a renderer for ``--format rich`` -- or
raises a ``PyriteError``. ``PyriteCLIGroup.invoke`` prints the result and sets
the exit code, and it is the only way out of these commands: one that printed
its own result or exited by itself would be answered ``NO_OUTCOME``, exit 1,
when it ran (``tests/test_cli_outcome.py`` plants each such way out in every
one of them). Notices go to stderr, which the root leaves open.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from rich.table import Table
from rich.text import Text
from typer.core import TyperCommand

from ..exceptions import EntryNotFoundError, ValidationError
from ..services.access_policy import UNSCOPED
from .outcome import Outcome
from .output import LEGACY_FORMAT_SHORT, OUTPUT_FORMAT, cli_console, literal, markup_line

if TYPE_CHECKING:
    from ..services.task_service import TaskService
    from ..storage.database import PyriteDB

task_app = typer.Typer(help="Task management commands")


def _get_service(*kbs: object) -> tuple[TaskService, PyriteDB]:
    """Create TaskService and return (service, db) for cleanup.

    Goes through the shared loader so KBs registered in the database
    (``kb create``, ``kb add``) are merged into the config first. Reading the
    YAML config directly made those KBs invisible here: ``kb list`` showed
    them, and ``task create -k <kb>`` answered KB_NOT_FOUND (#245). Every KB
    the command named (``kbs``) is resolved here, before the body runs
    (#952, #924); None names no KB.
    """
    from ..services.task_service import TaskService
    from .context import get_config_and_db, require_kb

    config, db = get_config_and_db()
    try:
        for kb in kbs:
            require_kb(config, kb, db=db)
    except BaseException:
        db.close()
        raise
    return TaskService(config, db), db


#: `--field` keys refused because a dedicated option already sets them,
#: named so the error can point the caller at the right option.
_FIELD_OWN_OPTION: dict[str, str] = {
    "title": "--title (or the positional TITLE)",
    "body": "--body",
    "parent": "--parent",
    "priority": "--priority",
    "assignee": "--assignee",
    "tags": "--tags",
    "due_date": "--due-date",
    "links": "--link",
}

#: `--field` keys refused because `TaskService.create_task` forwards
#: `fields` as `**kwargs` straight into `KBService.create_entry(kb_name,
#: entry_id, title, entry_type, body, *, allow_undeclared, **kwargs)`
#: (round-1 cold read). `kb_name`/`entry_id`/`entry_type` collide with that
#: call's own positional/keyword arguments and crash with a raw "got
#: multiple values for keyword argument" TypeError; `allow_undeclared`
#: doesn't crash -- it silently binds to the control parameter that decides
#: whether the undeclared-type refusal runs, so a caller naming a field
#: `allow_undeclared` would instead flip the create pipeline's own safety
#: switch without knowing it.
_FIELD_CREATE_ENTRY_COLLISION: frozenset[str] = frozenset(
    {"kb_name", "entry_id", "entry_type", "allow_undeclared"}
)

#: `--field` keys `task create` owns or builds another way: the id comes from
#: the title, and a task's sources are made with `update --append` (which
#: checks the target). Not a managed-field list: what Pyrite or the task
#: manages is refused by `KBService.create` (#1010).
_FIELD_CREATE_OWNED_HINT: dict[str, str] = {
    "id": "`task create` sets the id from the title.",
    "sources": "add sources after creating, with `pyrite update --append sources=...`.",
}
_FIELD_CREATE_OWNED: frozenset[str] = frozenset(_FIELD_CREATE_OWNED_HINT)

#: `--field` keys refused because a freshly created entry can never actually
#: carry them, the #407 symptom recurring on `create` (round-2 cold read):
#: `type` is frontmatter-only -- `build_entry` always writes the caller's
#: own `entry_type` argument as `type:`, so `--field type=note` on a task
#: silently had no effect and `task create` reported success anyway, the
#: same as `update -f type=...` before it was refused. `created_at`/
#: `updated_at` are accepted by the constructor (`build_entry` passes them
#: through) but `Entry._base_frontmatter` only re-emits a timestamp for an
#: entry loaded FROM a file (`_source_frontmatter` set, #151/#46) -- a
#: freshly created entry never has that, so the value is silently dropped
#: before the file is ever written, unlike `update -f created_at=...` on an
#: existing entry, which does persist. Refusing here rather than silently
#: accepting and dropping.
_FIELD_CREATE_NEVER_TAKES_EFFECT: frozenset[str] = frozenset({"type", "created_at", "updated_at"})


def _parse_task_create_fields(field: list[str] | None) -> dict[str, Any]:
    """Parse `--field key=value` pairs for `task create`.

    Uses the same value parser as `create -f`/`update -f`
    (`_parse_field_value`), and refuses:

    - a key named twice (#1726);
    - a key that already has its own option;
    - `status` (task lifecycle is `task update --status`, not a free-form
      field);
    - a key colliding with `create_entry`'s own call signature or control
      parameters (`_FIELD_CREATE_ENTRY_COLLISION`);
    - `type`, `created_at` and `updated_at` -- a freshly created entry can
      never actually carry them (`_FIELD_CREATE_NEVER_TAKES_EFFECT`), the
      #407 symptom recurring on `create` (round-2 cold read).

    A field Pyrite or the task manages (the audit trail, `file_path`, ...) is
    not refused here: `KBService.create` refuses it for every surface
    (#1010), so the rule has one home.
    """
    from .entry_commands import _parse_field_value

    fields: dict[str, Any] = {}
    for fv in field or []:
        if "=" not in fv:
            message = f"--field must be key=value, got '{fv}'"
            raise ValidationError(
                message, errors=[{"field": "--field", "rule": "format", "message": message}]
            )
        k, v = fv.split("=", 1)
        if k in fields:
            message = (
                f"--field {k} is given more than once; send several values as one "
                f'JSON array: --field \'{k}=["a", "b"]\''
            )
            raise ValidationError(
                message, errors=[{"field": k, "rule": "repeated", "message": message}]
            )
        if k in _FIELD_OWN_OPTION:
            message = f"--field {k}=... is refused: use {_FIELD_OWN_OPTION[k]} instead."
            raise ValidationError(
                message, errors=[{"field": k, "rule": "managed", "message": message}]
            )
        if k == "status":
            if v != "open":
                message = (
                    "--field status=... is refused: a new task is always created open; "
                    "use `task claim` or `task update --status` to change it."
                )
                raise ValidationError(
                    message, errors=[{"field": k, "rule": "managed", "message": message}]
                )
        if k in _FIELD_CREATE_OWNED:
            message = f"--field {k}=... is refused: " + _FIELD_CREATE_OWNED_HINT[k]
            raise ValidationError(
                message, errors=[{"field": k, "rule": "managed", "message": message}]
            )
        if k in _FIELD_CREATE_ENTRY_COLLISION:
            message = (
                f"--field {k}=... is refused: this name collides with a parameter "
                f"`task create` itself needs."
            )
            raise ValidationError(
                message, errors=[{"field": k, "rule": "managed", "message": message}]
            )
        if k in _FIELD_CREATE_NEVER_TAKES_EFFECT:
            message = (
                f"--field {k}=... is refused: a freshly created task cannot carry this "
                f"value; it would report success and set nothing."
            )
            raise ValidationError(
                message, errors=[{"field": k, "rule": "managed", "message": message}]
            )
        fields[k] = _parse_field_value(v)
    return fields


_FRONTMATTER_REFUSAL = (
    "--body-file/--stdin: the text opens with a frontmatter block, and task bodies do not "
    "read frontmatter. Use `pyrite create -t task --body-file <file>`, which reads it."
)


class _BodySourceCommand(TyperCommand):
    """A command that takes ``--body``/``--body-file``/``--stdin`` (#1687).

    What can be judged without reading is judged while click parses, so it is a
    usage error (``USAGE_ERROR``, exit 2) before any KB is opened or anything is
    written (ADR-0046: the command body has no usage errors): two body sources.
    A ``--body-file`` that is missing or a directory is found by reading, so it is
    a refusal from the command body (``require_input_file``, exit 1).

    ``create`` and ``update`` reuse this check (#1780). Whether a source counts
    as given is the subclass's to say (``_body_given``, ``_stdin_given``),
    because the parameter names and defaults differ between the commands."""

    def parse_args(self, ctx, args):
        rest = super().parse_args(ctx, args)
        p = ctx.params
        body_file = p.get("body_file")
        dash = body_file is not None and str(body_file) == "-"
        given = [
            flag
            for flag, on in (
                ("--body", self._body_given(p)),
                ("--body-file", body_file is not None and not dash),
                ("--stdin", self._stdin_given(p) or dash),
            )
            if on
        ]
        if len(given) > 1:
            raise typer.BadParameter(f"give one body source, not {' and '.join(given)}", ctx=ctx)
        return rest

    def _body_given(self, p):
        return p.get("body") is not None

    def _stdin_given(self, p):
        return bool(p.get("stdin_flag"))


def _task_body(body: str | None, body_file: Path | None, stdin_flag: bool) -> str | None:
    """The one body a task command was given, or None when it got none (#1687).

    Reuses the readers ``pyrite create`` uses (``read_input_file``, ``_read_stdin``;
    ``-`` as the path reads stdin), so undecodable bytes are refused as ``create``
    refuses them. Text read from a file or stdin that opens with frontmatter is
    refused (it would write a second frontmatter-looking block); ``--body`` stays
    literal text, as ``task create --body`` always was.
    """
    from ..exceptions import ValidationError
    from ..utils.frontmatter import Frontmatter, split_frontmatter
    from .context import read_input_file
    from .entry_commands import _read_stdin

    if body is not None:
        return body
    if stdin_flag or (body_file is not None and str(body_file) == "-"):
        text = _read_stdin()
    elif body_file is not None:
        text = read_input_file(body_file, "Body file")
    else:
        return None
    if isinstance(split_frontmatter(text), Frontmatter):
        raise ValidationError(_FRONTMATTER_REFUSAL)
    return text


@task_app.command("create", cls=_BodySourceCommand)
def task_create(
    title_arg: str | None = typer.Argument(
        None, metavar="TITLE", help="Task title (or use --title)"
    ),
    title_opt: str | None = typer.Option(None, "--title", "-t", help="Task title"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    parent: str | None = typer.Option(None, "--parent", "-p", help="Parent task entry ID"),
    priority: int = typer.Option(5, "--priority", min=1, max=10, help="Priority 1-10"),
    assignee: str | None = typer.Option(
        None, "--assignee", "-a", help="Assignee (e.g. agent:claude-code-7a3f)"
    ),
    body: str | None = typer.Option(None, "--body", "-b", help="Task description"),
    body_file: Path | None = typer.Option(
        None, "--body-file", help="Read the body from a file (- for stdin)"
    ),
    stdin_flag: bool = typer.Option(False, "--stdin", help="Read the body from stdin"),
    tags: str = typer.Option("", "--tags", help="Comma-separated tags"),
    due_date: str | None = typer.Option(None, "--due-date", "-d", help="Due date (YYYY-MM-DD)"),
    link: list[str] | None = typer.Option(
        None,
        "--link",
        "-l",
        help="Link to target entry (format: target-id or target-id:relation)",
    ),
    field: list[str] | None = typer.Option(
        None, "--field", help="Extra field as key=value (repeatable)"
    ),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Create a new task.

    The title may be given either positionally (``task create "Title"``) or via
    the ``--title`` flag (``task create --title "Title"``) — both work, for
    consistency with the other ``--body``/``--priority`` flags.

    ``--field key=value`` (repeatable) sets any field a KB's schema requires
    or allows for ``task`` beyond the built-in options -- e.g. the desk
    schema's ``project``/``kind``. It has no short flag: ``-f`` was
    ``--format`` on this command and is deprecated (#303).
    """
    if title_arg and title_opt:
        raise ValidationError("Provide the title either positionally or with --title, not both.")
    title = title_arg or title_opt
    if not title:
        raise ValidationError(
            "A task title is required: `pyrite task create <title> ...` or `--title <title>`."
        )

    from .entry_commands import _parse_link_option, _parse_tags_option

    resolved_body = _task_body(body, body_file, stdin_flag)
    link_specs = [_parse_link_option(spec) for spec in link or []]
    links_payload = [{"target": t, "relation": r} for t, r in link_specs] if link else None

    svc, db = _get_service(kb_name)
    try:
        fields = _parse_task_create_fields(field)
        result = svc.create_task(
            kb_name=kb_name,
            title=title,
            body=resolved_body or "",
            parent=parent or "",
            priority=priority,
            assignee=assignee or "",
            tags=_parse_tags_option(tags) if tags else None,
            fields=fields or None,
            due_date=due_date or "",
            links=links_payload,
        )
    finally:
        db.close()

    for failed in result.get("failed_links", []):
        if "finish_up" not in failed:
            failed["finish_up"] = (
                f"pyrite link {result['entry_id']} {failed['target']} -r {failed['relation']} -k {kb_name}"
            )

    def rich(console, result):
        console.print(markup_line("[green]Task created:[/green] {}", result["title"]))
        console.print(markup_line("  ID: [cyan]{}[/cyan]", result["entry_id"]))
        console.print(markup_line("  Status: open, Priority: {}", priority))
        if parent:
            console.print(markup_line("  Parent: {}", parent))
        if assignee:
            console.print(markup_line("  Assignee: {}", assignee))
        if result.get("due_date"):
            console.print(markup_line("  Due: {}", result["due_date"]))
        for done_link in result.get("linked", []):
            console.print(
                markup_line(
                    "  [dim]Linked to {} ({})[/dim]", done_link["target"], done_link["relation"]
                )
            )
        for failed in result.get("failed_links", []):
            console.print(markup_line("  [yellow]Link failed:[/yellow] {}", failed["error"]))
        if result.get("failed_links"):
            total_links = len(link or [])
            console.print(
                markup_line(
                    "[yellow]Task '{}' was created; {} of {} link(s) failed.[/yellow]",
                    result["entry_id"],
                    len(result["failed_links"]),
                    total_links,
                )
            )
            for failed in result["failed_links"]:
                console.print(
                    markup_line(
                        "  add it once '{}' exists: {}", failed["target"], failed["finish_up"]
                    ),
                    markup=False,
                    highlight=False,
                )
        for warning in result.get("warnings", []):
            # A link warning is a diagnostic about the link write: stderr,
            # as `pyrite link` prints it. Other warnings keep stdout (#1274).
            target = (
                cli_console(stderr=True)
                if warning.get("code") == "UNDECLARED_RELATION"
                else console
            )
            target.print(
                markup_line("[yellow]Warning:[/yellow] {}", json.dumps(warning, default=str))
            )

    outcome_fn = Outcome.partial if result.get("failed_links") else Outcome.done
    return outcome_fn(result, rich=rich)


def _completion_text(derived: dict) -> str:
    """One cell for a task's derived completion, e.g. ``yes (2/2 children)``."""
    c = derived["completion"]
    word = "yes" if c["complete"] else "no"
    if c["children"]:
        return f"{word} ({c['children_complete']}/{c['children']} children)"
    return word


def _status_cell(item: dict) -> str:
    """The file's status, marked when its children make it complete."""
    c = item["derived"]["completion"]
    if c["complete"] and c["basis"] == "children":
        return f"{item['status']} [dim](children done)[/dim]"
    return item["status"]


def _render_list(console, data: dict) -> None:
    table = Table(title="Tasks")
    table.add_column("ID", style="cyan", overflow="fold")
    table.add_column("Title")
    table.add_column("Status", style="green")
    table.add_column("Pri", justify="right")
    table.add_column("Assignee", style="yellow")
    table.add_column("Parent", style="dim", overflow="fold")

    for item in data["tasks"]:
        table.add_row(
            literal(item["id"]),
            literal(item["title"]),
            literal(_status_cell(item)),
            literal(str(item["priority"])),
            literal(item["assignee"]),
            literal(item["parent"] or ""),
        )
    console.print(table)


def _task_status_filter(value: str | None) -> str | None:
    """Refuse a ``task list --status`` outside ``TASK_STATUSES`` (#2018).

    The service matches the filter against each row's effective status, so an
    unknown value matched nothing and the listing came back empty with exit 0.
    A ``parser=`` function, not a callback: ``task list`` is on the Outcome
    contract, where a parameter callback is forbidden and the body has no usage
    errors (ADR-0046), so the value is checked while click parses, like
    ``qa_commands``' ranges.
    """
    from ..models.task import TASK_STATUSES

    if value is None or value in TASK_STATUSES:
        return value
    raise typer.BadParameter(f"unknown status {value!r}; choose one of: {', '.join(TASK_STATUSES)}")


@task_app.command("list")
def task_list(
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="Knowledge base name"),
    status: str | None = typer.Option(
        None, "--status", "-s", help="Filter by status", parser=_task_status_filter
    ),
    assignee: str | None = typer.Option(None, "--assignee", "-a", help="Filter by assignee"),
    parent: str | None = typer.Option(None, "--parent", "-p", help="Filter by parent task"),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
    priority: int | None = typer.Option(
        None, "--priority", min=1, max=10, help="Filter by priority (1-10)"
    ),
    dispatchable: bool = typer.Option(
        False,
        "--dispatchable",
        help="Only tasks a worker can take now (for a caller who may claim, each one is a "
        "task claim accepts): open, unassigned, unparked, unblocked, no children; "
        "highest priority first. Adds counts and excluded.",
    ),
    parked: bool | None = typer.Option(
        None,
        "--parked/--unparked",
        help="Only parked tasks (parked_awaiting or retest_after set; due rechecks and "
        "person parks included), or only unparked ones. Rows gain park_kind, "
        "retest_after and park_state.",
    ),
    fields: str | None = typer.Option(
        None,
        "--fields",
        help="Comma-separated fields per task (id and kb_name are always kept); * for all",
    ),
) -> Outcome:
    """List tasks with optional filters."""
    from ..services.read_shaping import parse_cli_fields

    fields_list = parse_cli_fields(fields)
    svc, db = _get_service(kb_name)
    try:
        data = svc.task_listing(
            kb_name=kb_name,
            status=status,
            assignee=assignee,
            parent=parent,
            priority=priority,
            # The local operator reads every registered KB, so a `kb:id`
            # dependency resolves in any of them.
            readable_kbs=UNSCOPED,
            dispatchable=dispatchable,
            parked=parked,
            fields=fields_list,
        )
    finally:
        db.close()
    if fields_list:
        from ..services.task_service import TaskService

        unmatched = [
            f
            for f in fields_list
            if f not in TaskService.TASK_ROW_FIELDS and not any(f in t for t in data["tasks"])
        ]
        if unmatched:
            typer.echo(
                f"warning: no task carries: {', '.join(unmatched)} "
                "(field names are case-sensitive; '*' returns every field)",
                err=True,
            )

    def rich(console, data: dict) -> None:
        if fields_list:
            from ..formats.tabular import projected_rich_table

            console.print(projected_rich_table(data["tasks"], fields_list, "Tasks"))
        else:
            _render_list(console, data)
        if "counts" in data:
            console.print(", ".join(f"{k}: {v}" for k, v in data["counts"].items()), markup=False)

    return Outcome.done(data, rich=rich)


@task_app.command("get")
def task_get(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="Knowledge base name"),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Show task details with children, dependencies, and evidence."""
    return _task_get_impl(task_id, kb_name)


@task_app.command("status")
def task_status(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str | None = typer.Option(None, "--kb", "-k", help="Knowledge base name"),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """[Deprecated] Alias for `task get`. Use `task get` instead."""
    # Deprecation notice goes to stderr so it never corrupts JSON on stdout.
    cli_console(stderr=True).print(
        "[yellow]Warning:[/yellow] `task status` is deprecated and will be "
        "removed in 0.28; use `task get` instead.",
        style="dim",
    )
    return _task_get_impl(task_id, kb_name)


def _render_task(console, result: dict) -> None:
    console.print(markup_line("\n[bold]{}[/bold]", result["title"]))
    console.print(markup_line("  ID: [cyan]{}[/cyan]", result["id"]))
    console.print(markup_line("  Status: [green]{}[/green]", result["status"]))
    console.print(markup_line("  Completion (derived): {}", _completion_text(result["derived"])))
    console.print(markup_line("  Priority: {}", result["priority"]))
    if result["assignee"]:
        console.print(markup_line("  Assignee: [yellow]{}[/yellow]", result["assignee"]))
    if result["parent"]:
        missing = Text.from_markup(
            " [red](no such entry)[/red]" if result["derived"]["parent_missing"] else ""
        )
        console.print(markup_line("  Parent: {}{}", result["parent"], missing))
    if result["due_date"]:
        console.print(markup_line("  Due: {}", result["due_date"]))
    if result["dependencies"]:
        console.print(markup_line("  Dependencies: {}", ", ".join(result["dependencies"])))
    if result["evidence"]:
        console.print(markup_line("  Evidence: {}", ", ".join(result["evidence"])))
    children = result["children"]
    if children:
        console.print(markup_line("\n  [bold]Children ({}):[/bold]", len(children)))
        for c in children:
            console.print(
                markup_line("    {}  {}  {}", c["id"], format(c["status"], "12"), c["title"])
            )
    body = result.get("body", "")
    if body:
        console.print()
        console.print(body, markup=False, highlight=False)


def _task_get_impl(task_id: str, kb_name: str | None) -> Outcome:
    """Shared implementation for `task get` and the deprecated `task status`."""
    svc, db = _get_service(kb_name)
    try:
        task_detail = svc.get_task_detail(task_id, kb_name, readable_kbs=UNSCOPED)
        if not task_detail:
            missing = EntryNotFoundError(f"Task '{task_id}' not found")
            missing.suggestion = f"run `pyrite task list -k {kb_name or '<kb>'}` to find task IDs"
            raise missing
    finally:
        db.close()
    return Outcome.done(task_detail, rich=_render_task)


@task_app.command("update", cls=_BodySourceCommand)
def task_update(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    status: str | None = typer.Option(None, "--status", "-s", help="New status"),
    assignee: str | None = typer.Option(None, "--assignee", "-a", help="New assignee"),
    priority: int | None = typer.Option(
        None, "--priority", min=1, max=10, help="New priority 1-10"
    ),
    body: str | None = typer.Option(None, "--body", "-b", help="New body text"),
    body_file: Path | None = typer.Option(
        None, "--body-file", help="Replace the body with a file's text (- for stdin)"
    ),
    stdin_flag: bool = typer.Option(False, "--stdin", help="Replace the body with stdin"),
    reason: str | None = typer.Option(
        None,
        "--reason",
        "--status-reason",
        help=(
            "Free-string reason for the status change. Required under "
            "relaxed-mode entry types (Tier A r1175); ignored under "
            "strict-mode types unless the transition declares "
            "requires_reason."
        ),
    ),
    comment: str | None = typer.Option(
        None,
        "--comment",
        help=(
            "Audit comment recorded in the task's status_change_log when this "
            "update changes status (captures *why* the transition happened)."
        ),
    ),
    by: str | None = typer.Option(
        None, "--by", help="Who made the change, for the status_change_log entry"
    ),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Update task fields (status, assignee, priority, body, reason)."""
    updates: dict[str, Any] = {}
    resolved_body = _task_body(body, body_file, stdin_flag)
    if resolved_body is not None:
        updates["body"] = resolved_body
    if status is not None:
        updates["status"] = status
    if assignee is not None:
        updates["assignee"] = assignee
    if priority is not None:
        updates["priority"] = priority
    if reason is not None:
        # Lands on the task entry's status_reason field via the
        # KBService.update_entry pass-through. The relaxed-mode
        # validator reads it from the entry attribute on the next
        # before_save hook.
        updates["status_reason"] = reason
    if comment is not None:
        updates["comment"] = comment
    if by is not None:
        updates["by"] = by

    if not updates:
        raise ValidationError(
            "No updates specified: pass --status, --assignee, --priority, --body, "
            "--body-file, --stdin, --reason, --comment or --by."
        )

    svc, db = _get_service(kb_name)
    try:
        result = svc.update_task(task_id, kb_name, **updates)
    finally:
        db.close()

    def rich(console, _result):
        console.print(markup_line("[green]Updated task:[/green] {}", task_id))
        for k, v in updates.items():
            console.print(markup_line("  {}: {}", k, v))

    return Outcome.done(result, rich=rich)


@task_app.command("claim")
def task_claim(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    assignee: str = typer.Option(
        ..., "--assignee", "-a", help="Assignee (e.g. agent:claude-code-7a3f)"
    ),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Atomically claim an open task."""
    svc, db = _get_service(kb_name)
    try:
        result = svc.claim_task(task_id, kb_name, assignee)
    finally:
        db.close()

    def rich(console, result):
        if result.get("claimed"):
            console.print(markup_line("[green]Claimed:[/green] {}", task_id))
            console.print(markup_line("  Assignee: {}", assignee))
        else:
            console.print(
                markup_line("[red]Failed:[/red] {}", result.get("error", "Unknown error"))
            )

    # Agents coordinate on this exit: a lost claim is not a success, in any
    # format (#526). ADR-0046 keeps it `nothing` with the service's payload.
    if result.get("claimed"):
        return Outcome.done(result, rich=rich)
    return Outcome.nothing(result, rich=rich)


@task_app.command("start")
def task_start(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    assignee: str = typer.Option(
        ..., "--assignee", "-a", help="Assignee (e.g. agent:claude-code-7a3f)"
    ),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Claim and start an open task in one atomic write.

    Decided by the same compare-and-set as `task claim`: of two concurrent
    starts one wins, and the loser exits 1 with `claimed: false`, as a lost
    claim does. Records open → claimed → in_progress in the task's
    status_change_log and returns the task and its parent, with their bodies.
    """
    svc, db = _get_service(kb_name)
    try:
        result = svc.start_task(task_id, kb_name, assignee)
    finally:
        db.close()

    def rich(console, result):
        if result.get("claimed"):
            console.print(markup_line("[green]Started:[/green] {}", task_id))
            console.print(markup_line("  Assignee: {}", assignee))
            parent = result.get("parent")
            if parent:
                console.print(markup_line("  Parent: {}  {}", parent["id"], parent["title"]))
            body = (result.get("task") or {}).get("body") or ""
            if body:
                console.print(markup_line("\n{}", body))
        else:
            console.print(
                markup_line("[red]Failed:[/red] {}", result.get("error", "Unknown error"))
            )

    # A lost start is a lost claim (#526, ADR-0046): `nothing`, exit 1.
    if result.get("claimed"):
        return Outcome.done(result, rich=rich)
    return Outcome.nothing(result, rich=rich)


@task_app.command("finish")
def task_finish(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    walk: bool = typer.Option(
        False,
        "--walk",
        help="Pass through every intermediate state of the task workflow to done, recording each edge",
    ),
    reason: str | None = typer.Option(
        None,
        "--reason",
        "--status-reason",
        help="Reason for the change: set as status_reason and on each log item",
    ),
    by: str | None = typer.Option(
        None,
        "--by",
        help="Who is finishing it: must be the task's assignee (finish requires the caller to hold the task)",
    ),
    operator_override: bool = typer.Option(
        False,
        "--operator-override",
        help="As the operator, finish a task you do not hold; recorded as by: operator, override: true",
    ),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Move a held task to done in one write.

    Finish requires the caller to hold the task: --by names the caller, who
    must be its assignee. Operators have an explicit override,
    --operator-override. Without --walk only a direct edge is taken
    (in_progress → done, review → done); the refusal names the path --walk
    would take. Each edge is judged by the task's workflow and recorded in
    its status_change_log.
    """
    svc, db = _get_service(kb_name)
    try:
        result = svc.finish_task(
            task_id,
            kb_name,
            walk=walk,
            reason=reason or "",
            by=by or "",
            operator_override=operator_override,
        )
    finally:
        db.close()

    def rich(console, result):
        console.print(
            markup_line("[green]Finished:[/green] {} ({})", task_id, " → ".join(result["path"]))
        )

    return Outcome.done(result, rich=rich)


@task_app.command("reset")
def task_reset(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    reason: str = typer.Option(
        "", "--reason", "-r", help="Why the claim is being released (audit trail)"
    ),
    operator: str = typer.Option(
        "operator", "--operator", help="Who is performing the reset (e.g. conductor)"
    ),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Release a stale in_progress/blocked claim back to `open`.

    For tasks whose worker crashed or aged out: returns the task to `open` so it
    can be re-dispatched, clears the assignee, and appends a work-log entry.
    """
    svc, db = _get_service(kb_name)
    try:
        result = svc.reset_task(task_id, kb_name, reason=reason, operator=operator)
    finally:
        db.close()

    def rich(console, result):
        console.print(
            markup_line("[green]Reset:[/green] {} ({} → open)", task_id, result["prior_status"])
        )
        console.print(markup_line("  Reason: {}", result["reason"]))

    return Outcome.done(result, rich=rich)


@task_app.command("park")
def task_park(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    reason: str = typer.Option(..., "--reason", help="What the task waits on"),
    kind: str | None = typer.Option(
        None,
        "--kind",
        help="person (a person must act: never handed back to agents) or external "
        "(the world: back to agents on --retest-after). Absent means external.",
    ),
    retest_after: str | None = typer.Option(
        None,
        "--retest-after",
        help="YYYY-MM-DD: from this date an external park is due for a recheck",
    ),
    by: str | None = typer.Option(
        None,
        "--by",
        help="Who is acting: a task another caller holds needs its holder here",
    ),
    operator_override: bool = typer.Option(
        False,
        "--operator-override",
        help="As the operator, act on a task you do not hold",
    ),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Park a task until a date, because of a reason. The status does not change.

    Writes parked_awaiting, park_kind and retest_after in one write; a new
    park replaces the old one. `task list --dispatchable` leaves a parked
    task out until its date, then lists it as a recheck. A task another
    caller holds is parked only by its holder (--by) or the operator
    (--operator-override); a done or cancelled task is not parked.
    """
    svc, db = _get_service(kb_name)
    try:
        result = svc.park_task(
            task_id,
            kb_name,
            reason,
            kind=kind,
            retest_after=retest_after,
            by=by or "",
            operator_override=operator_override,
        )
    finally:
        db.close()

    def rich(console, result):
        console.print(markup_line("[green]Parked:[/green] {} ({})", task_id, result["park_state"]))
        console.print(markup_line("  Awaiting: {}", result["parked_awaiting"]), markup=False)
        if result["park_kind"]:
            console.print(markup_line("  Kind: {}", result["park_kind"]))
        if result["retest_after"]:
            console.print(markup_line("  Retest after: {}", result["retest_after"]))

    return Outcome.done(result, rich=rich)


@task_app.command("unpark")
def task_unpark(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    by: str | None = typer.Option(
        None,
        "--by",
        help="Who is acting: a task another caller holds needs its holder here",
    ),
    operator_override: bool = typer.Option(
        False,
        "--operator-override",
        help="As the operator, act on a task you do not hold",
    ),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Unpark a task: remove parked_awaiting, park_kind and retest_after.

    The keys are removed, never left empty; the status does not change. A
    task that is not parked is left as it is. A task another caller holds is
    unparked only by its holder (--by) or the operator (--operator-override).
    """
    svc, db = _get_service(kb_name)
    try:
        result = svc.unpark_task(task_id, kb_name, by=by or "", operator_override=operator_override)
    finally:
        db.close()

    def rich(console, result):
        if result["removed"]:
            console.print(
                markup_line(
                    "[green]Unparked:[/green] {} (removed {})",
                    task_id,
                    ", ".join(result["removed"]),
                )
            )
        else:
            console.print(markup_line("{} was not parked; nothing changed.", task_id))

    return Outcome.done(result, rich=rich)


def _render_decompose(console, output: dict) -> None:
    console.print(markup_line("[green]Decomposed:[/green] {}", output["parent_id"]))
    for r in output["children"]:
        if r.get("created"):
            console.print(markup_line("  [green]+[/green] {}", r["entry_id"]))
        else:
            console.print(markup_line("  [red]x[/red] {}", r.get("error", "Unknown error")))


@task_app.command("decompose")
def task_decompose(
    parent_id: str = typer.Argument(..., help="Parent task entry ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    child: list[str] = typer.Option(..., "--child", "-c", help="Child task title (repeatable)"),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Decompose a parent task into child tasks."""
    children = [{"title": t} for t in child]
    svc, db = _get_service(kb_name)
    try:
        results = svc.decompose_task(parent_id, kb_name, children)
        output = {
            "decomposed": True,
            "parent_id": parent_id,
            "children": results,
            # The parent's file is not written; its completion now counts
            # the new children.
            "parent_derived": svc.derived_for(kb_name, parent_id),
        }
    finally:
        db.close()

    failed = sum(1 for r in results if not r.get("created"))
    return Outcome.from_counts(len(results) - failed, failed, output, rich=_render_decompose)


@task_app.command("migrate-relaxed-mode")
def task_migrate_relaxed_mode(
    kb_name: str = typer.Argument(..., help="Knowledge base to migrate"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the plan without writing"),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Backfill status_reason='pre-relaxed-mode' for tasks of types
    that have opted into relaxed-reason mode but lack a reason.

    Tier A r1175 — provides a migration path so existing tasks don't
    fail validation the next time their status changes. Idempotent.
    """
    svc, db = _get_service(kb_name)
    try:
        result = svc.migrate_relaxed_mode(kb_name, dry_run=dry_run)
    finally:
        db.close()

    def rich(console, result):
        verb = "Would migrate" if dry_run else "Migrated"
        console.print(markup_line("[green]{}[/green] in '{}':", verb, kb_name))
        console.print(markup_line("  Scanned: {}", result["scanned"]))
        console.print(markup_line("  Migrated: {}", result["migrated"]))
        console.print(markup_line("  Skipped: {}", result["skipped"]))
        if dry_run:
            console.print("[yellow]Dry run — no files modified.[/yellow]")

    return Outcome.done(result, rich=rich)


@task_app.command("checkpoint")
def task_checkpoint(
    task_id: str = typer.Argument(..., help="Task entry ID"),
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    message: str = typer.Option(..., "--message", "-m", help="Checkpoint message"),
    confidence: float | None = typer.Option(
        None, "--confidence", min=0.0, max=1.0, help="Confidence 0.0-1.0"
    ),
    evidence: list[str] | None = typer.Option(
        None, "--evidence", "-e", help="Evidence entry IDs (repeatable)"
    ),
    output_format: str = OUTPUT_FORMAT,
    legacy_format: str | None = LEGACY_FORMAT_SHORT,
) -> Outcome:
    """Log a checkpoint on a task."""
    svc, db = _get_service(kb_name)
    try:
        result = svc.checkpoint_task(
            task_id=task_id,
            kb_name=kb_name,
            message=message,
            confidence=confidence,
            partial_evidence=evidence,
        )
    finally:
        db.close()

    def rich(console, _result):
        console.print(markup_line("[green]Checkpoint logged:[/green] {}", task_id))
        console.print(markup_line("  {}", message))
        if confidence is not None:
            console.print(markup_line("  Confidence: {}%", int(confidence * 100)))

    return Outcome.done(result, rich=rich)
