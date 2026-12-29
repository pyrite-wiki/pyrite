"""`pyrite ids`: list the files with no ``id:`` and pin each one (#700).

The upgrade steps (docs/pinning-entry-ids.md, ADR-0042 decision 5): with
the old version installed, ``ids missing``, then ``ids pin --dry-run``, then
``ids pin``. Each id-less file gains one line, ``id: <the id it has today>``.

``ids unreadable`` lists the files Pyrite cannot load at all, each with the
ids it may hold and its fix (#2688): exit ``0`` for none, ``1`` otherwise.

Exit codes of the other two (also in docs/json-contracts.md):

- ``0``: every walked file states an id (``missing``), or every planned pin
  was written (``pin``);
- ``3``: some files are outside the id contract: missing an id, an empty
  ``id:``, unreadable, or in a collision group left for the operator. A dry
  run returns the code the real run would. Not ``2``, which is click's usage
  error;
- ``1``: an error (unknown KB, an invalid ``--rename``); nothing written.

``ids missing``, ``ids unreadable`` and ``ids pin --dry-run`` write nothing anywhere: no file,
no index, no config directory. They find the KB with
``id_pin_service.find_kb_without_writes``, not ``cli_context`` (which opens,
and so creates, the index). Output is JSON by default, as for the other read
commands (docs/json-contracts.md); ``--format text`` is for reading, and
``--format rich`` for ``ids unreadable``, which is on the outcome contract (ADR-0046).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import typer

from ..exceptions import KBNotFoundError, KBReadOnlyError, PyriteError, ValidationError
from ..utils.errors import cli_error, cli_error_from
from .context import cli_context
from .outcome import Outcome
from .output import OUTPUT_FORMAT, emit, output_format_choice

if TYPE_CHECKING:
    from ..services.id_pin_service import IdScan

OUTSIDE_CONTRACT = 3

ids_app = typer.Typer(
    help="Entry ids: list the files with no id or that cannot be loaded, and pin ids"
)

_FORMAT_HELP = "Output format: json (default) or text"


def _err_format(output_format: str) -> str:
    return "rich" if output_format == "text" else "json"


def _find_kb(kb_name: str, output_format: str):
    """The KB, found without writes; a refusal is rendered in the command's format."""
    from ..services import id_pin_service

    try:
        return id_pin_service.find_kb_without_writes(kb_name)
    except PyriteError as e:
        cli_error_from(e, _err_format(output_format))


def _scan(kb_config, kb_name: str, output_format: str) -> IdScan:
    from ..services import id_pin_service

    if kb_config is None:
        cli_error(
            f"Knowledge base '{kb_name}' not found",
            _err_format(output_format),
            error_code="KB_NOT_FOUND",
            suggestion="Run `pyrite kb list` for the KB names",
        )
    return id_pin_service.scan(kb_config)


def _print_collisions(collisions: list[dict]) -> None:
    for group in collisions:
        emit(f"  collision: {len(group['claimants'])} files hold id '{group['id']}'")
        for c in group["claimants"]:
            how = "its id: line" if c["explicit"] else "derived, no id: line"
            emit(f"      {c['path']}  ({how})")


@ids_app.command("missing")
def ids_missing(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    output_format: str = typer.Option(
        "json", "--format", callback=output_format_choice("text", "json"), help=_FORMAT_HELP
    ),
):
    """List the files with no `id:`, with the id each has today.

    Writes nothing. Exits 0 when every file states an id, 3 when some do not.

    \b
    Examples:
        pyrite ids missing -k notes
        pyrite ids missing -k notes --format text
    """
    found = _scan(_find_kb(kb_name, output_format), kb_name, output_format)
    if output_format != "text":
        typer.echo(json.dumps(found.to_dict(), indent=2))
    else:
        if not found.missing and not found.skipped:
            emit(f"Every file in '{kb_name}' has an id.")
        if found.missing:
            emit(f"{len(found.missing)} file(s) in '{kb_name}' have no id: line:")
            for row in found.missing:
                note = "  (empty id: line)" if row["status"] == "empty_id" else ""
                emit(f"  {row['path']}  ->  {row['id']}{note}")
        _print_collisions(found.collisions)
        for row in found.skipped:
            emit(f"  skipped {row['path']}: {row['reason']}")
        if found.missing:
            emit(f"Next: pyrite ids pin -k {kb_name} --dry-run")
        if found.skipped:
            emit(
                f"Files Pyrite cannot load, with a fix for each: pyrite ids unreadable -k {kb_name}"
            )
    if found.outside_contract:
        raise typer.Exit(OUTSIDE_CONTRACT)


def _print_unreadable(_console, data: dict) -> None:
    rows, kb_name = data["unreadable"], data["kb"]
    if not rows:
        emit(f"Pyrite can load every entry file in '{kb_name}'.")
        return
    emit(f"{len(rows)} file(s) in '{kb_name}' cannot be loaded:")
    for row in rows:
        place = "".join(f":{n}" for n in (row["line"], row["column"]) if n is not None)
        ids = row["ids"]
        held = "cannot be determined" if ids is None else ", ".join(ids) or "none"
        emit(f"  {row['path']}{place}  {row['reason']}")
        emit(f"      ids: {held}")
        emit(f"      fix: {row['fix']}")


@ids_app.command("unreadable")
def ids_unreadable(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    output_format: str = OUTPUT_FORMAT,
) -> Outcome:
    """List every file Pyrite cannot load, with the ids it may hold and a fix.

    Reads the files, not the index, and writes nothing. `ids` is null when the
    file's id cannot be determined. Exits 0 when every file loads, 1 when some
    do not.

    \b
    Examples:
        pyrite ids unreadable -k notes
        pyrite ids unreadable -k notes --format rich
    """
    from ..services import id_pin_service

    kb_config = id_pin_service.find_kb_without_writes(kb_name)
    if kb_config is None:  # a blank name
        raise KBNotFoundError(
            f"KB '{kb_name}' not found", suggestion="Run `pyrite kb list` for the KB names"
        )
    rows = id_pin_service.unreadable(kb_config)
    data = {"kb": kb_name, "unreadable": rows, "count": len(rows)}
    # A check exits 1 when it finds something (ADR-0046, "Check commands"), and
    # `nothing` is the kind whose exit is 1, as for `links check`.
    return (Outcome.nothing if rows else Outcome.done)(data, rich=_print_unreadable)


def _pin(kb_config, kb_name: str, rename: list[str], output_format: str, *, write=False) -> dict:
    from ..services import id_pin_service

    found = _scan(kb_config, kb_name, output_format)
    try:
        the_plan = id_pin_service.plan(found, id_pin_service.parse_renames(rename))
    except ValidationError as e:
        cli_error(str(e), _err_format(output_format), error_code="INVALID_RENAME")
    if write:
        try:
            return id_pin_service.apply(found, the_plan)
        except KBReadOnlyError as e:
            cli_error_from(e, _err_format(output_format))
    return id_pin_service.check(found, the_plan)


@ids_app.command("pin")
def ids_pin(
    kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the plan; write nothing"),
    rename: list[str] = typer.Option(
        [],
        "--rename",
        help="<path>=<id>: in a collision, give this file a new id (repeatable)",
    ),
    output_format: str = typer.Option(
        "json", "--format", callback=output_format_choice("text", "json"), help=_FORMAT_HELP
    ),
):
    """Add one line, `id: <the id it has today>`, to each file with no id.

    No other byte of any file changes. Files that share an id are left alone
    until you choose which keeps it (`--rename` the others). The index is
    synced afterwards; `--dry-run` writes nothing anywhere. Exits 0 when
    everything was pinned, 3 when something was left (the output says what
    and why), 1 on an error.

    \b
    Examples:
        pyrite ids pin -k notes --dry-run
        pyrite ids pin -k notes
        pyrite ids pin -k notes --rename drafts/meeting.md=meeting-2026-03
    """
    if dry_run:
        result = _pin(_find_kb(kb_name, output_format), kb_name, rename, output_format)
        result["dry_run"] = True
        result["synced"] = False
    else:
        with cli_context(kbs=(kb_name,), output_format=_err_format(output_format)) as (
            config,
            _db,
            svc,
        ):
            sync = svc.sync_index  # a service without it refuses here, before a file changes
            result = _pin(config.get_kb(kb_name), kb_name, rename, output_format, write=True)
            result["dry_run"] = False
            result["synced"] = False
            if result["pinned"]:
                # A pin changes no id the index holds, except that a resolved
                # collision makes shadowed files reachable: sync so the next
                # command agrees with the files.
                sync(kb_name)
                result["synced"] = True

    if output_format != "text":
        typer.echo(json.dumps(result, indent=2))
    else:
        verb = "would pin" if dry_run else "pinned"
        head = "Plan (dry run, nothing written)" if dry_run else "Pinned"
        emit(f"{head} for '{kb_name}': {len(result['pinned'])} file(s)")
        for item in result["pinned"]:
            was = f"  (renamed; was {item['renamed_from']})" if "renamed_from" in item else ""
            emit(f"  {verb} {item['path']}  ->  id: {item['id']}{was}")
        for group in result["refused"]:
            if "claimants" in group:
                emit(
                    f"  refused: {len(group['claimants'])} files hold id '{group['id']}'; "
                    f"nothing written for them. Keep one, --rename the others: "
                    + ", ".join(group["unrenamed"])
                )
            else:
                emit(f"  refused {group['path']}: {group['reason']}")
        for row in result["skipped"]:
            emit(f"  skipped {row['path']}: {row['reason']}")
        if result["synced"]:
            emit("Index synced.")
    if result["refused"] or result["skipped"]:
        raise typer.Exit(OUTSIDE_CONTRACT)
