"""
Entry CRUD commands for pyrite CLI.

Commands: get, create, add, update, delete, rename, link

`get` (markdown and csv are taught for it) and `delete` (it asks) are still off
the contract; their docstrings say why.

On the outcome contract (ADR-0046): each command declares the shared
``--format`` option and returns an ``Outcome`` -- what happened, the data the
machine formats print, and a renderer for ``--format rich`` -- or raises a
``PyriteError``. ``PyriteCLIGroup.invoke`` prints the result and sets the exit
code (0 done, 3 partial, 1 nothing or refused), and it is the only way out of
these commands. The write pipeline (``KBService``) decides every refusal; this
module raises what it raised and the root maps the class's own code.
"""

from __future__ import annotations

import json as _json
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.text import Text

from ..exceptions import (
    AmbiguousEntryError,
    ConflictError,
    EntryNotFoundError,
    EntryUnreadableError,
    KBNotFoundError,
    KBUnreadableError,
    PyriteError,
    StorageError,
    UndeclaredTypeError,
    ValidationError,
    refusal_row_text,
)
from ..schema.field_aliases import METADATA, path_segments
from ..services.access_policy import UNSCOPED
from ..services.read_shaping import (
    missing_fields_warning,
    parse_cli_fields,
    project_fields,
    unmatched_fields,
)
from ..utils.errors import cli_error, cli_error_code, cli_error_from
from ..utils.frontmatter import (
    Frontmatter,
    Malformed,
    Unsupported,
    Unterminated,
    describe,
    split_frontmatter,
)
from .context import cli_context, read_input_file, require_input_file
from .outcome import Outcome
from .output import (
    OUTPUT_FORMAT,
    cli_console,
    emit,
    literal,
    markup_line,
    print_entry,
    print_rich_entry_warnings,
    validate_output_format,
)
from .task_commands import _BodySourceCommand

logger = logging.getLogger(__name__)
console = cli_console()


def _format_output(data: dict, fmt: str, **kwargs) -> str | None:
    from .output import format_output

    return format_output(data, fmt, **kwargs)


def _body_frontmatter(body: str | None) -> tuple[dict, str | None]:
    """(fields from the body's own frontmatter, the body without it).

    A body that opens a frontmatter block and cannot close it is refused (VALIDATION_FAILED),
    not stored with its YAML as prose; so is a first line that starts with ``---``
    and is not a valid opener. A body with no frontmatter is returned as is, and
    a leading ``{`` is just body text here (a body is not a file)."""
    if not body:
        return {}, body
    split = split_frontmatter(body)
    if isinstance(split, (Unterminated, Malformed)) or (
        isinstance(split, Unsupported) and split.format == "toml"
    ):
        raise ValidationError(f"Cannot read the frontmatter in the body: {describe(split)}")
    if not isinstance(split, Frontmatter):
        return {}, body
    from pyrite.utils.yaml import load_yaml

    parsed = load_yaml(split.text)
    if not (parsed and isinstance(parsed, dict)):
        return {}, body
    return {k: v for k, v in parsed.items() if k not in ("id", "type", "title")}, split.body


def _with_cli_hint(exc: ValidationError) -> ValidationError:
    """A write-pipeline refusal, with the hint phrased for the CLI.

    `KBService` decides every create and update refusal (#378) and the root
    prints the class's own `error_code`; the one thing the CLI adds is that an
    undeclared type is answered with the command that lists the declared ones.
    """
    if isinstance(exc, UndeclaredTypeError):
        exc.suggestion = (
            "Use `pyrite kb schema show <kb>` to inspect the declared types, or pass "
            "--allow-undeclared to override."
        )
    return exc


def _parse_link_option(spec: str) -> tuple[str, str]:
    """One ``--link`` value as ``(target, relation)``, or its refusal (#846).

    The syntax is ``target`` or ``target:relation``. A third part is refused
    rather than folded into the relation (``a:b:c`` used to store relation
    ``b:c``): it is most likely the wikilink ``kb:target`` form, which
    ``--link`` does not take. The target and relation then pass the same
    check every link write does (``check_link_spec``), so a malformed spec is
    refused before the entry is created.
    """
    from ..services.kb_service import check_link_spec

    parts = spec.split(":")
    if len(parts) > 2:
        error = ValidationError(
            f"--link takes target or target:relation; got '{spec}', which has {len(parts)} parts."
        )
        error.suggestion = (
            "For a target in another KB, create the entry, then run "
            "`pyrite link <id> <target> -k <kb> --target-kb <target-kb>`."
        )
        raise error
    target = parts[0].strip()
    relation = parts[1].strip() if len(parts) == 2 else None
    try:
        target, relation, _note = check_link_spec(target, relation)
    except ValidationError as e:
        raise ValidationError(
            f"--link '{spec}': {e}",
            errors=getattr(e, "errors", None),
            suggestion=getattr(e, "suggestion", None),
        ) from None
    return target, relation


def _parse_tags_option(value: str) -> list[str]:
    """One ``--tags`` value as a list of tags, with empty items dropped (#2183).

    The value splits on commas and each item is stripped; an item that is
    empty after stripping is not a tag, so ``"a,,b"`` gives ``["a", "b"]``
    and ``""`` gives ``[]``. The other comma-split options already drop
    empty items this way (``extension_commands.py``, ``kb_commands.py``);
    ``--tags`` was the one that did not, and wrote an empty-string tag.
    """
    return [t.strip() for t in value.split(",") if t.strip()]


class _EntryBodySourceCommand(_BodySourceCommand):
    """``create``'s body sources, judged as the task commands' are (#1780).

    Two differences from ``_BodySourceCommand``: ``--body`` defaults to ""
    rather than None, so it counts as given only when non-empty (an empty
    ``--body`` beside another source writes what that source writes, as it
    does today), and the stdin flag is the parameter ``stdin``, not
    ``stdin_flag``."""

    def _body_given(self, p):
        return bool(p.get("body"))

    def _stdin_given(self, p):
        return bool(p.get("stdin"))


def _read_stdin() -> str:
    import sys

    return sys.stdin.read()


def _resolve_body(body: str | None, body_file: Path | None, *, stdin: bool) -> str | None:
    """Read the body after Click has checked for conflicting sources (#1780).

    A lone ``--body-file -`` names a literal file here. On update, ``None``
    leaves the body alone and ``""`` clears it.
    """
    if stdin:
        return _read_stdin()
    if body_file:
        return read_input_file(body_file, "Body file")
    return body


def _field_type_for(kb_config: Any, entry_type: str | None, field_name: str) -> str | None:
    """Return the declared type for a field, including core-type metadata."""
    if field_name in ("content_hash", "metadata.content_hash"):
        return "text"
    if not entry_type or kb_config is None:
        return None

    from ..schema.type_mapping import resolve_entry_type

    resolved_type = resolve_entry_type(entry_type, kb_config.kb_type, kb_config.kb_schema)
    type_fields = kb_config.kb_schema.type_fields(resolved_type)
    if field_name in type_fields:
        ft = type_fields[field_name].field_type
        return str(ft) if ft is not None else None

    from ..schema.field_aliases import field_aliases

    target = field_aliases(resolved_type).get(field_name, field_name)
    if target in type_fields:
        ft = type_fields[target].field_type
        return str(ft) if ft is not None else None

    from ..schema import CORE_TYPES
    from ..schema.field_aliases import field_aliases

    core_fields = CORE_TYPES.get(entry_type, {}).get("fields", {})
    # `participants` (the attribute name `create` accepts) is an alias of the
    # file key `actors`: it parses as the target does.
    name = field_aliases(entry_type).get(field_name, field_name) if entry_type else field_name
    spelled = core_fields.get(field_name) or core_fields.get(name)
    if spelled:
        from ..schema.kb_schema import _core_field_type

        cft = _core_field_type(spelled)
        return str(cft) if cft is not None else None
    return None


def _parse_field_value(value: str, field_type: str | None = None) -> Any:
    """Parse a ``--field`` value using its declared type when available (#1672).

    When a field has a declared text-like type (``text``, ``string``,
    ``object-ref``): the value is kept exactly as typed (#1672), preventing
    numeric-looking text (such as ``1.10``, ``02134``, ``1e5``, ``true``)
    from being converted into floats, ints, or booleans. A quoted JSON string
    (``"..."``) is unpacked if it decodes as a string.

    When declared date-like (``date``, ``datetime``): kept as string (unpacked
    from JSON quotes if given).

    All other fields (including select, number, checkbox, and undeclared fields)
    fall through to dev's parser (#1502):
      1. JSON (strings, arrays, and objects)
      2. Integer
      3. Float
      4. Boolean
      5. Plain string, never split on commas (#1502: `City A, Inc.` is one value)
    """
    stripped = value.strip()

    # 1. Text-like declared fields: store exactly as typed (#1672)
    if field_type in {"text", "string", "object-ref"}:
        if stripped.startswith('"') and stripped.endswith('"') and len(stripped) >= 2:
            try:
                unpacked = _json.loads(stripped)
                if isinstance(unpacked, str):
                    return unpacked
            except _json.JSONDecodeError:
                pass
        return value

    # 2. Date-like declared fields
    if field_type in {"date", "datetime"}:
        if stripped.startswith('"') and stripped.endswith('"') and len(stripped) >= 2:
            try:
                unpacked = _json.loads(stripped)
                if isinstance(unpacked, str):
                    return unpacked
            except _json.JSONDecodeError:
                pass
        return stripped

    # Fallback to dev's parser (#1502):
    # 1. JSON strings, arrays, or objects
    if stripped.startswith(('"', "[", "{")):
        try:
            return _json.loads(stripped)
        except _json.JSONDecodeError:
            pass  # fall through to other parsers

    # 2. Integer
    try:
        return int(stripped)
    except ValueError:
        pass

    # 3. Float
    try:
        return float(stripped)
    except ValueError:
        pass

    # 4. Boolean
    if stripped.lower() == "true":
        return True
    if stripped.lower() == "false":
        return False

    # 5. Plain string, never split on commas (#1502: `City A, Inc.` is one value)
    return value


def _field_flag(value: str) -> str:
    """One ``-f key=value`` as given; ``-f tags=...`` or ``-f metadata.tags=...`` is a usage error.

    ``tags`` is a base field, outside the schema's ``type_fields``, so the
    service's list coercion does not apply to it: without the old comma split,
    ``-f tags=a,b`` would store the one tag "a,b", and ``-f tags=a`` a string
    read back as characters (#231). ``--tags`` parses it (the maintainer on
    #1502, 2026-11-18). ADR-0042 treats ``metadata.k`` as a spelling of ``k``,
    so ``-f metadata.tags=...`` is refused identically (#1725). A ``parser=``
    (not a callback, which the Outcome contract forbids), so the refusal is
    click's: ``USAGE_ERROR``, exit 2, before any KB is opened.
    """
    key = value.split("=", 1)[0].strip()
    try:
        segs = path_segments(key)
    except ValueError:
        segs = ()
    if segs in (("tags",), (METADATA, "tags")):
        raise typer.BadParameter(f"{key}=... is refused: set tags with --tags a,b")
    return value


def _item_flag(flag: str) -> Callable[[str], str]:
    """A ``parser=`` for ``--append``/``--remove``: one ``key=value`` as given,
    and ``tags=`` or ``metadata.tags=`` with a comma outside a JSON list is a usage error (#1725).

    The CLI splits nothing (#1502), so ``--append tags=c,d`` would store the
    one tag "c,d" and ``--remove tags=a,b`` would remove nothing and exit 0.
    Refused instead, naming what works (the maintainer's item B, applied to
    both flags). Other fields keep a comma in an item: only ``tags`` had the
    split users relied on, and it has its own option.
    """

    def parse(value: str) -> str:
        key, _, item = value.partition("=")
        k_strip = key.strip()
        try:
            segs = path_segments(k_strip)
        except ValueError:
            segs = ()
        if (
            segs in (("tags",), (METADATA, "tags"))
            and "," in item
            and not item.strip().startswith("[")
        ):
            raise typer.BadParameter(
                f"a comma in {flag} {k_strip}=... is refused: give one tag per {flag} "
                f"(`{flag} {k_strip}=a {flag} {k_strip}=b`) or a JSON list "
                f'(`{flag} \'{k_strip}=["a", "b"]\'`)'
            )
        return value

    return parse


def _parse_field_flags(
    pairs: list[str],
    *,
    kb_config: Any = None,
    entry_type: str | None = None,
) -> dict[str, Any]:
    """``-f key=value`` pairs of ``create``/``update`` as ``{key: value}``.

    A key named twice is refused: keeping one of the values would drop the
    other (#1502). Several values for one field go as one JSON array.
    """
    out: dict[str, Any] = {}
    for fv in pairs:
        if "=" not in fv:
            message = f"--field must be key=value, got '{fv}'"
            raise ValidationError(
                message, errors=[{"field": "--field", "rule": "format", "message": message}]
            )
        k, v = fv.split("=", 1)
        if k in out:
            message = (
                f"--field {k} is given more than once; send several values as one "
                f'JSON array: -f \'{k}=["a", "b"]\''
            )
            raise ValidationError(
                message, errors=[{"field": k, "rule": "repeated", "message": message}]
            )
        field_type = _field_type_for(kb_config, entry_type, k)
        out[k] = _parse_field_value(v, field_type)
    return out


def _parse_item_flags(
    pairs: list[str] | None, flag: str, kb_config: Any, entry_type: str | None
) -> dict[str, list[Any]]:
    """Group ``--append`` or ``--remove`` items by field in the order given.

    A repeated field collects every item, including each element of a JSON list (#1035).
    """
    out: dict[str, list[Any]] = {}
    for fv in pairs or []:
        if "=" not in fv:
            message = f"expected key=value, got '{fv}'"
            raise ValidationError(
                message,
                errors=[{"field": flag, "rule": "format", "message": message}],
            )
        k, v = fv.split("=", 1)
        field_type = _field_type_for(kb_config, entry_type, k)
        value = _parse_field_value(v, field_type)
        out.setdefault(k, []).extend(value if isinstance(value, list) else [value])
    return out


def _print_warnings(console: Console, warnings: list) -> None:
    for warning in warnings:
        console.print(
            markup_line("[yellow]Warning:[/yellow] {}", _json.dumps(warning, default=str))
        )


def _report_link(console: Console, link: dict) -> None:
    # `--[implements]-->` puts the relation in literal brackets, which Rich
    # would read as a style tag (e.g. `[implements]`) and swallow: the whole
    # dynamic segment is content, filled into a hole, never markup (#396).
    verb = Text.from_markup(
        "[green]Linked:[/green]" if link["created"] else "[yellow]Already linked:[/yellow]"
    )
    arrow = f"{link['source']} --[{link['relation']}]--> {link['target']} (in {link['target_kb']})"
    suffix = ""
    if link.get("resolved") is False:
        suffix = " — unresolved: the target does not exist yet"
    console.print(markup_line("{} {}{}", verb, arrow, suffix))


def register_entry_commands(app: typer.Typer) -> None:
    """Register entry CRUD commands on the main app."""

    @app.command("get")
    def get_entry(
        entry_id: str = typer.Argument(..., help="Entry ID"),
        kb_name: str | None = typer.Option(None, "--kb", "-k", help="KB to search in"),
        fields: str = typer.Option(None, "--fields", help="Comma-separated fields to return"),
        output_format: str = typer.Option(
            "json",
            "--format",
            callback=validate_output_format,
            help="Output format: json, rich, markdown, csv, csv-safe, yaml",
        ),
    ):
        """Get a specific entry by ID.

        For a type whose `kb.yaml` declares `meta_fields`, the JSON read also
        carries `kb_meta`: the meta rebuilt from the entry's ledger under
        `.kb/meta/`, never merged into the fields.
        """
        # Not on the outcome contract yet: `--format markdown` and `csv` are taught for
        # this command and the shared option offers json, yaml and rich only. It moves
        # with `pyrite-read get` (ADR-0046, slice 3).
        with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
            try:
                result = svc.read_entry(entry_id, kb_name=kb_name, readable_kbs=UNSCOPED)
            except (AmbiguousEntryError, ValidationError, KBUnreadableError) as exc:
                # KBUnreadableError: KB_UNREADABLE, as on every surface (#1542).
                cli_error_from(exc, output_format)
            except EntryNotFoundError as exc:
                # The one raising read (#2403); the CLI's spelling, NOT_FOUND,
                # through the one override table (#610 flips it).
                cli_error_from(exc, output_format, error_code=cli_error_code(exc))

            # Apply field projection. One rule for every read surface (#193):
            # `--fields` keeps the identity pair, like the REST routes and MCP.
            fields_list = parse_cli_fields(fields)
            if fields_list:
                missing = unmatched_fields([result], fields_list) if result else []
                if missing:
                    typer.echo(missing_fields_warning(missing, "entry"), err=True)
                result = project_fields(result, fields_list)

            formatted = _format_output(result, output_format, fields=fields_list, single_entry=True)
            if formatted is not None:
                # CSV already ends with a line terminator; a second newline from
                # echo would leave a trailing blank record on stdout, which
                # streaming CSV parsers read as an empty row (#1234).
                emit(formatted, output_format, nl=not formatted.endswith("\n"))
                return

            if fields_list:
                from ..formats.tabular import projected_rich_table

                console.print(projected_rich_table([result], fields_list, "Entry"))
                print_rich_entry_warnings(console, result)
                return

            print_entry(console, result)

            print_rich_entry_warnings(console, result)

    @app.command("create", cls=_EntryBodySourceCommand)
    def create_entry(
        kb_name: str = typer.Option(
            None, "--kb", "-k", help="Target knowledge base (required unless --template)"
        ),
        entry_type: str = typer.Option("note", "--type", "-t", help="Entry type"),
        title: str = typer.Option(None, "--title", help="Entry title"),
        body: str = typer.Option("", "--body", "-b", help="Entry body text"),
        tags: str = typer.Option("", "--tags", help="Comma-separated tags"),
        date: str = typer.Option("", "--date", "-d", help="Date (YYYY-MM-DD, for events)"),
        importance: str = typer.Option("5", "--importance", "-i", help="Importance (1-10)"),
        status: str = typer.Option("", "--status", help="Entry status (e.g., draft, confirmed)"),
        field: list[str] | None = typer.Option(
            None,
            "--field",
            "-f",
            parser=_field_flag,
            help='Extra field as key=value; several values as a JSON array: -f \'k=["a","b"]\'',
        ),
        link: list[str] | None = typer.Option(
            None,
            "--link",
            "-l",
            help="Link to target entry (format: target-id or target-id:relation)",
        ),
        body_file: Path | None = typer.Option(None, "--body-file", help="Read body from file"),
        stdin: bool = typer.Option(False, "--stdin", help="Read body from stdin"),
        template: bool = typer.Option(False, "--template", help="Output entry skeleton"),
        allow_undeclared: bool = typer.Option(
            False,
            "--allow-undeclared",
            help="Allow an entry_type the KB does not declare. Only a KB whose "
            "kb.yaml declares types refuses others (core types included); "
            "`pyrite index health` then lists the entry. A KB that declares no "
            "types accepts any type.",
        ),
        output_format: str = OUTPUT_FORMAT,
    ) -> Outcome:
        """Create a new entry in a knowledge base."""
        from ..schema import CORE_TYPES
        from ..schema.validators import importance_value
        from ..utils.yaml import dump_yaml

        # Template mode: the skeleton is the result
        if template:
            fm: dict = {
                "id": "",
                "type": entry_type,
                "title": title or "Your Title Here",
                "tags": [],
            }
            if kb_name is not None:
                # A KB's skeleton shows the fields a create of this type in
                # this KB would write, read from the same place (#1598).
                # Opening the context refuses a -k that names no KB the way
                # a create does (KB_NOT_FOUND).
                with cli_context(kbs=(kb_name,)) as (config, db, svc):
                    kb_config = svc.require_kb(kb_name)
                    try:
                        fm.update(
                            svc.create_template_fields(
                                entry_type,
                                kb_config,
                                allow_undeclared=allow_undeclared,
                                importance=importance,
                            )
                        )
                    except ValidationError as e:
                        raise _with_cli_hint(e) from None
                    # The preview's own base fields, not the built entry's;
                    # the type stays the resolved one the service returned
                    # (#1598 item 3), not the name the caller gave.
                    fm["id"] = ""
                    fm["title"] = title or "Your Title Here"
                    fm["tags"] = []
                    fm["importance"] = importance_value(importance)
                    # The result's entry_type is the stored (mapped) type too,
                    # as a real create's is (#1657): `event` -> `investigation_event`.
                    entry_type = fm["type"]
            else:
                # Without -k the skeleton is the core types' (CORE_TYPES). The two
                # branches are deliberately separate: the KB branch asks the KB
                # service, this one has no KB to ask.
                # Add type-specific fields as empty values
                type_info = CORE_TYPES.get(entry_type, {})
                for field_name, field_type in type_info.get("fields", {}).items():
                    if field_name in ("tags", "links"):
                        continue
                    if "list" in field_type:
                        fm[field_name] = []
                    elif field_type == "int":
                        fm[field_name] = 0
                    else:
                        fm[field_name] = ""
            skeleton = f"---\n{dump_yaml(fm)}\n---\n\nYour content here."

            def raw(console: Console, data: dict) -> None:
                # The skeleton is a file's text: no markup, no wrapping.
                console.print(data["template"], markup=False, highlight=False, soft_wrap=True)

            return Outcome.done({"template": skeleton, "entry_type": entry_type}, rich=raw)

        # Require title for non-template mode
        if title is None:
            message = "--title is required (unless using --template)"
            raise ValidationError(
                message, errors=[{"field": "title", "rule": "required", "message": message}]
            )

        # Require kb for non-template mode
        if kb_name is None:
            message = "--kb is required (unless using --template)"
            raise ValidationError(
                message, errors=[{"field": "kb", "rule": "required", "message": message}]
            )

        # Every --link is parsed and checked before anything is written: a
        # malformed one refuses the create instead of leaving an entry behind
        # with the link failed (#846). A target that does not exist yet is
        # not malformed; that still fails the link alone, after the create.
        link_specs = [_parse_link_option(spec) for spec in link or []]

        body_text = _resolve_body(body, body_file, stdin=stdin)
        _file_meta, body_text = _body_frontmatter(body_text)

        extra: dict = {**_file_meta}
        if date:
            extra["date"] = date
        extra["importance"] = importance
        if status:
            extra["status"] = status
        if tags:
            extra["tags"] = _parse_tags_option(tags)

        with cli_context(kbs=(kb_name,)) as (config, db, svc):
            kb_config = config.require_kb(kb_name)
            # --field key=value pairs: syntax only; the service applies the schema.
            extra.update(
                _parse_field_flags(field or [], kb_config=kb_config, entry_type=entry_type)
            )
            # Every create decision -- the ADR-0034 truncated-body refusal (the
            # marker may arrive via --field or in the frontmatter of a
            # --body-file/--stdin read), the undeclared-type refusal (core types
            # not exempt, #197), schema validation, the exists check -- is made by
            # the service's write pipeline, the same one REST and MCP use (#378).
            spec = {**extra, "entry_type": entry_type, "title": title, "body": body_text}
            try:
                written = svc.create(kb_name, spec, allow_undeclared=allow_undeclared)
            except ValidationError as e:
                raise _with_cli_hint(e) from None
            entry = written.entry

            # Add links after creation
            linked: list[dict] = []
            failed_links: list[dict] = []
            link_warnings: list[dict] = []
            for target, relation in link_specs:
                try:
                    link_result = svc.add_link(entry.id, kb_name, target, relation)
                    # A relation nobody declared is reported, not refused
                    # (#1274): it joins the write's own warnings below.
                    link_warnings.extend(link_result.get("warnings", []))
                    linked.append({"target": target, "relation": relation})
                except (PyriteError, ValueError) as e:
                    # The entry is kept (maintainer, 2026-10-02), so a retry of the
                    # create answers ENTRY_EXISTS: say what finishes the job.
                    failed_links.append(
                        {
                            "target": target,
                            "relation": relation,
                            "error": str(e),
                            "error_code": (
                                e.error_code
                                if isinstance(e, PyriteError)
                                else ValidationError.error_code
                            ),
                            "finish_up": f"pyrite link {entry.id} {target} -r {relation} -k {kb_name}",
                        }
                    )

        data: dict[str, Any] = {
            "created": True,
            "entry_id": entry.id,
            "entry_type": entry.entry_type,
        }
        if written.warnings or link_warnings:
            data["warnings"] = list(written.warnings) + link_warnings
        if link:
            data["linked"] = linked
            data["failed_links"] = failed_links
        total_links = len(link or [])

        def rich(console: Console, data: dict) -> None:
            console.print(markup_line("[green]Created:[/green] {}", data["entry_id"]))
            console.print(markup_line("[dim]Type: {}[/dim]", data["entry_type"]))
            # Schema warnings keep their stdout line; a link warning is a
            # diagnostic about the link write, so it goes to stderr, as
            # `pyrite link` prints it (#1274).
            _print_warnings(
                console,
                [w for w in data.get("warnings", []) if w.get("code") != "UNDECLARED_RELATION"],
            )
            _print_warnings(
                cli_console(stderr=True),
                [w for w in data.get("warnings", []) if w.get("code") == "UNDECLARED_RELATION"],
            )
            for done_link in data.get("linked", []):
                console.print(
                    markup_line(
                        "  [dim]Linked to {} ({})[/dim]", done_link["target"], done_link["relation"]
                    )
                )
            for failed in data.get("failed_links", []):
                console.print(markup_line("  [yellow]Link failed:[/yellow] {}", failed["error"]))
            if data.get("failed_links"):
                console.print(
                    markup_line(
                        "[yellow]Entry '{}' was created; {} of {} link(s) failed.[/yellow]",
                        data["entry_id"],
                        len(data["failed_links"]),
                        total_links,
                    )
                )
                for failed in data["failed_links"]:
                    console.print(
                        markup_line(
                            "  add it once '{}' exists: {}", failed["target"], failed["finish_up"]
                        ),
                        markup=False,
                        highlight=False,
                    )

        return (Outcome.partial if failed_links else Outcome.done)(data, rich=rich)

    @app.command("add")
    def add_entry(
        file_path: Path = typer.Argument(..., help="Path to markdown file with frontmatter"),
        kb_name: str = typer.Option(..., "--kb", "-k", help="Target knowledge base"),
        validate_only: bool = typer.Option(
            False, "--validate-only", help="Validate without saving"
        ),
        allow_undeclared: bool = typer.Option(
            False,
            "--allow-undeclared",
            help="Allow an entry_type the KB does not declare. Only a KB whose "
            "kb.yaml declares types refuses others (core types included); "
            "`pyrite index health` then lists the entry. A KB that declares no "
            "types accepts any type.",
        ),
        output_format: str = OUTPUT_FORMAT,
    ) -> Outcome:
        """Add a markdown file to a knowledge base.

        Reads a markdown file with YAML frontmatter, validates it, copies it to the
        correct KB subdirectory, and indexes it.

        Frontmatter must include 'type' and 'title'. If 'id' is missing, it is
        generated from the title.
        """
        require_input_file(file_path)

        with cli_context(kbs=(kb_name,)) as (config, db, svc):
            try:
                entry, result = svc.add_entry_from_file(
                    kb_name,
                    file_path,
                    validate_only=validate_only,
                    allow_undeclared=allow_undeclared,
                )
            except ValidationError as e:
                raise _with_cli_hint(e) from None

        errors = result.get("errors", [])
        if validate_only and errors:
            # The service answers rows, not a sentence, so the sentence is built
            # here -- `str(row)` printed the dict where the message belonged. The
            # rows travel with the refusal so a caller can still read the field
            # and the rule (#1381 review).
            raise ValidationError(
                "Validation failed: " + "; ".join(refusal_row_text(row) for row in errors),
                errors=[row for row in errors if isinstance(row, dict)] or None,
            )

        warnings = list(result.get("warnings", []))
        data: dict[str, Any] = {
            ("valid" if validate_only else "added"): True,
            "entry_id": entry.id,
            "entry_type": entry.entry_type,
        }
        if warnings:
            data["warnings"] = warnings

        def rich(console: Console, data: dict) -> None:
            for warning in data.get("warnings", []):
                console.print(markup_line("[yellow]Warning:[/yellow] {}", warning))
            label = "Valid" if data.get("valid") else "Added"
            console.print(markup_line("[green]{}:[/green] {}", label, data["entry_id"]))
            console.print(markup_line("[dim]Type: {}[/dim]", data["entry_type"]))

        return Outcome.done(data, rich=rich)

    @app.command("update", cls=_BodySourceCommand)
    def update_entry(
        entry_id: str = typer.Argument(..., help="Entry ID to update"),
        kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
        title: str = typer.Option(None, "--title", help="New title"),
        body: str = typer.Option(None, "--body", "-b", help="New body text"),
        body_file: Path | None = typer.Option(None, "--body-file", help="Read body from file"),
        stdin_flag: bool = typer.Option(False, "--stdin", help="Read body from stdin"),
        tags: str = typer.Option(None, "--tags", help="New comma-separated tags"),
        importance: str | None = typer.Option(
            None, "--importance", "-i", help="New importance (1-10)"
        ),
        lifecycle: str = typer.Option(
            None, "--lifecycle", help="Lifecycle state: active or archived"
        ),
        field: list[str] | None = typer.Option(
            None,
            "--field",
            "-f",
            parser=_field_flag,
            help='Extra field as key=value; several values as a JSON array: -f \'k=["a","b"]\'',
        ),
        append: list[str] | None = typer.Option(
            None,
            "--append",
            parser=_item_flag("--append"),
            help="Add one item to a list field, as key=value (a JSON list adds each)",
        ),
        remove: list[str] | None = typer.Option(
            None,
            "--remove",
            parser=_item_flag("--remove"),
            help="Remove one item from a list field, as key=value (a JSON list removes each); on a list with declared meta keys, the value is the item's record key",
        ),
        unset: list[str] | None = typer.Option(
            None, "--unset", help="Remove a key with its own lines (null is a value, not a removal)"
        ),
        content_hash: str | None = typer.Option(
            None,
            "--content-hash",
            help="Expected SHA-256 content_hash from `pyrite get`; refuses with CONFLICT if the file changed",
        ),
        output_format: str = OUTPUT_FORMAT,
    ) -> Outcome:
        """Update an existing entry."""
        body_text = _resolve_body(body, body_file, stdin=stdin_flag)

        # A request that names nothing to change is malformed, refused before
        # the entry is read or written, as `task update` refuses it (#846).
        # Without this the service rewrote the file in its own spelling.
        if (
            title is None
            and body_text is None
            and tags is None
            and importance is None
            and lifecycle is None
            and not field
            and not append
            and not remove
            and not unset
        ):
            raise ValidationError(
                "Nothing to update: name at least one of --title, --body, --body-file, "
                "--stdin, --tags, --importance, --lifecycle, --field, --append, --remove "
                "or --unset."
            )

        updates: dict[str, Any] = {}
        if title is not None:
            updates["title"] = title
        if body_text is not None:
            updates["body"] = body_text
        if importance is not None:
            updates["importance"] = importance
        if lifecycle is not None:
            updates["lifecycle"] = lifecycle
        if tags is not None:
            updates["tags"] = _parse_tags_option(tags)

        with cli_context(kbs=(kb_name,)) as (config, db, svc):
            # The read is kept for its refusals (an ambiguous id, an unnamed
            # KB), which answer before anything else; entry_type helps parse
            # declared text/number fields correctly (#1672).
            existing_entry = svc.get_entry(entry_id, kb_name=kb_name, readable_kbs=UNSCOPED)
            entry_type = (
                (existing_entry.get("entry_type") or existing_entry.get("type"))
                if isinstance(existing_entry, dict)
                else getattr(existing_entry, "entry_type", getattr(existing_entry, "type", None))
            )
            target_kb = (
                kb_name
                or (
                    existing_entry.get("kb_name")
                    if isinstance(existing_entry, dict)
                    else getattr(existing_entry, "kb_name", None)
                )
                or ""
            )
            kb_config = config.require_kb(target_kb) if target_kb else None

            # --field key=value pairs: syntax only; the service applies the schema.
            updates.update(
                _parse_field_flags(field or [], kb_config=kb_config, entry_type=entry_type)
            )

            # ADR-0034 rule 2 and schema validation are the service's (#378):
            # `updates` goes through as given, marker keys included.
            try:
                written = svc.update(
                    entry_id,
                    kb_name,
                    updates,
                    append=_parse_item_flags(append, "--append", kb_config, entry_type) or None,
                    remove=_parse_item_flags(remove, "--remove", kb_config, entry_type) or None,
                    unset=list(unset) if unset else None,
                    content_hash=content_hash,
                )
            except ValidationError as e:
                raise _with_cli_hint(e) from None
        entry = written.entry

        # The write's schema warnings -- e.g. an off-list value already on
        # disk that the update kept (#47, #555) -- the way REST and MCP
        # already return them.
        data: dict[str, Any] = {"updated": True, "entry_id": entry.id}
        # ADR-0042 (#955), said only when not the usual: nothing changed so
        # nothing was written; a KB outside git was written with no lock; a
        # templated-folder field did not move an unpinned file.
        if not written.changed:
            data["changed"] = False
        if not written.locked:
            data["locked"] = False
        if written.not_moved:
            data["not_moved"] = written.not_moved
        if written.warnings:
            data["warnings"] = written.warnings
        # A remove from a field with declared meta sub-keys (#2568): what it
        # removed, or that it found nothing (nothing written, exit 1).
        if written.removed:
            data["removed"] = written.removed
        if written.not_found:
            data["updated"] = False
            data["not_found"] = written.not_found

            def none_found(console: Console, data: dict) -> None:
                for miss in data["not_found"]:
                    console.print(
                        markup_line(
                            "[yellow]Not found:[/yellow] no item of {} has {}; nothing was written",
                            miss["field"],
                            _json.dumps(miss["key"]),
                        )
                    )

            return Outcome.nothing(data, rich=none_found)

        def rich(console: Console, data: dict) -> None:

            console.print(markup_line("[green]Updated:[/green] {}", data["entry_id"]))
            if data.get("not_moved"):
                # The templated move that did not happen, and why (an unpinned
                # file, a target already taken): said here as in the machine
                # formats (#990, the cold read of #991).
                console.print(markup_line("  [yellow]Not moved:[/yellow] {}", data["not_moved"]))
            _print_warnings(console, data.get("warnings", []))

        return Outcome.done(data, rich=rich)

    @app.command("delete")
    def delete_entry(
        entry_id: str = typer.Argument(..., help="Entry ID to delete"),
        kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
        force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
        output_format: str = typer.Option(
            "rich",
            "--format",
            callback=validate_output_format,
            help="Output format: rich, json, markdown, csv, csv-safe, yaml",
        ),
    ):
        """Delete an entry from a knowledge base."""
        # Asks before it deletes, so it stays off the outcome contract: a command on
        # the contract does not prompt (ADR-0046, amendment; the prompt rule is the
        # maintainer's open question).
        if not force:
            if not sys.stdin.isatty():
                cli_error(
                    "Deletion needs confirmation, but the input is not a terminal.",
                    output_format,
                    error_code="USAGE_ERROR",
                    suggestion="Pass --force to delete without an interactive confirmation.",
                )
            if not typer.confirm(f"Delete entry '{entry_id}' from KB '{kb_name}'?"):
                raise typer.Abort()

        with cli_context(kbs=(kb_name,), output_format=output_format) as (config, db, svc):
            try:
                deleted = svc.delete_entry(entry_id, kb_name, readable_kbs=UNSCOPED)
                if not deleted:
                    cli_error(
                        f"Entry '{entry_id}' not found", output_format, error_code="NOT_FOUND"
                    )
                payload = {"entry_id": entry_id, **deleted.as_dict()}
                formatted = _format_output(payload, output_format)
                if formatted is not None:
                    emit(formatted, output_format)
                    return
                console.print(markup_line("[green]Deleted:[/green] {}", entry_id))
                if deleted.inbound_links:
                    console.print(payload["warnings"][0], markup=False)
                    for link in deleted.inbound_links:
                        console.print(
                            markup_line(
                                "  {}:{} ({})", link["kb_name"], link["id"], link["relation"]
                            ),
                            markup=False,
                            highlight=False,
                        )
                if deleted.links_left:
                    console.print(payload["warnings"][-1], markup=False, highlight=False)
            except EntryNotFoundError as e:
                cli_error(str(e), output_format, error_code="NOT_FOUND")
            except KBNotFoundError as e:
                cli_error(str(e), output_format, error_code="KB_NOT_FOUND")
            except EntryUnreadableError as e:
                # Nothing deleted: an unreadable file is written not at all
                # (ADR-0042 8a, #777).
                cli_error_from(e, output_format)
            except KBUnreadableError as e:
                cli_error_from(e, output_format)  # KB_UNREADABLE: nothing deleted (#1542)
            except (ConflictError, StorageError) as e:
                # CONFLICT (a file changed between the judgment and the
                # removal) or STORAGE_ERROR (the lock held too long,
                # retryable; the lock directory; the filesystem): the class's
                # code, `retryable` and public text, as on REST and MCP.
                # Nothing deleted.
                cli_error_from(e, output_format)
            except ValueError as e:
                cli_error(str(e), output_format, error_code="ERROR")
            except PyriteError as e:
                # The class's own code, in the CLI's spelling: a read-only KB
                # answers KB_READ_ONLY, not the generic ERROR this fallback
                # used to print (#2239). Nothing deleted.
                from ..utils.errors import cli_error_code

                cli_error(str(e), output_format, error_code=cli_error_code(e))

    @app.command("rename")
    def rename_entry(
        old_id: str = typer.Argument(..., help="Current entry ID"),
        new_id: str = typer.Argument(..., help="Target entry ID"),
        kb_name: str = typer.Option(..., "--kb", "-k", help="Knowledge base name"),
        update_links: bool = typer.Option(
            True,
            "--update-links/--no-update-links",
            help=(
                r"Update \[\[old_id]], \[\[old_id|alias]], other wikilinks, embeds "
                "and structured references in this KB"
            ),
        ),
        dry_run: bool = typer.Option(
            False,
            "--dry-run",
            help="Show the rename + link-rewrite plan without executing",
        ),
        output_format: str = OUTPUT_FORMAT,
    ) -> Outcome:
        """Rename an entry, rewrite its frontmatter id, and update links.

        Same-KB scope only in this release. Cross-KB wikilink rewrite
        and redirect-stub creation are tracked as r1700 follow-ups.
        """
        with cli_context(kbs=(kb_name,)) as (config, db, svc):
            result = svc.rename_entry(
                old_id,
                new_id,
                kb_name,
                update_links=update_links,
                dry_run=dry_run,
            )

        skipped = result.get("files_skipped") or []
        partial = result.get("files_partial") or []

        def rich(console: Console, result: dict) -> None:
            verb = "Would rename" if dry_run else "Renamed"
            console.print(markup_line("[green]{}:[/green] {} -> {}", verb, old_id, new_id))
            if update_links:
                console.print(
                    markup_line(
                        "  Rewrites: {} link(s) in {} file(s)",
                        result["links_rewritten"],
                        result["files_rewritten"],
                    )
                )
                # A linking file the rename could not patch, or patched only
                # in its body, is said here with its reason (#978 delta review).
                for item in partial:
                    console.print(
                        markup_line(
                            "  [yellow]Partly rewritten:[/yellow] {}: {}",
                            item["path"],
                            item["reason"],
                        )
                    )
                for item in skipped:
                    console.print(
                        markup_line(
                            "  [yellow]Skipped:[/yellow] {}: {}",
                            item["path"],
                            item["reason"],
                        )
                    )
            if dry_run:
                console.print(markup_line("  File: {}", result["file_path"]))
                console.print("[yellow]Dry run — no files modified.[/yellow]")
            _print_warnings(console, result.get("warnings") or [])

        if skipped or partial:
            return Outcome.partial(result, rich=rich)
        return Outcome.done(result, rich=rich)

    @app.command("link")
    def link_entries(
        source: str = typer.Argument(..., help="Source entry ID"),
        target: str = typer.Argument(..., help="Target entry ID"),
        kb_name: str = typer.Option(..., "--kb", "-k", help="Source KB name"),
        relation: str = typer.Option("related_to", "--relation", "-r", help="Relationship type"),
        target_kb: str | None = typer.Option(None, "--target-kb", help="Target KB (if different)"),
        note: str = typer.Option("", "--note", "-n", help="Note about the link"),
        bidirectional: bool = typer.Option(False, "--bidi", help="Create link in both directions"),
        allow_dangling: bool = typer.Option(
            False,
            "--allow-dangling",
            help=(
                "Write the link even when the target does not exist yet "
                "(a forward reference, like MCP kb_link's allow_dangling). With --bidi "
                "the inverse cannot be written on a target that does not exist: the "
                "forward link lands and the run ends partial, exit 3"
            ),
        ),
        output_format: str = OUTPUT_FORMAT,
    ) -> Outcome:
        """Create a link between two entries."""

        links: list[dict] = []
        failed: list[dict] = []
        warnings: list[dict] = []

        with cli_context(
            kbs=(
                kb_name,
                target_kb,
            )
        ) as (config, db, svc):
            result = svc.add_link(
                source,
                kb_name,
                target,
                relation,
                target_kb=target_kb,
                note=note,
                allow_dangling=allow_dangling,
            )
            # A relation nobody declared is reported, not refused (#1274):
            # the warning rides the result in JSON and goes to stderr in rich.
            warnings.extend(result.get("warnings", []))
            tkb = target_kb or kb_name
            # `result["relation"]` is what is actually on disk, not the
            # caller's own `relation` argument -- on a no-op (already
            # linked) those can differ in spelling while still matching
            # under the service's normalisation (round-2 cold read): the
            # confirmation must name what a `grep` of the file would find.
            # `resolved` is the same field the read surfaces report (#64):
            # a forward reference written with --allow-dangling answers
            # `false` here and flips to `true` when the target appears.
            links.append(
                {
                    "created": result["created"],
                    "source": source,
                    "relation": result["relation"],
                    "target": target,
                    "target_kb": tkb,
                    "resolved": result["resolved"],
                }
            )

            if bidirectional:
                from ..schema import get_inverse_relation
                from ..schema.provenance import known_inverse_relation

                # An unknown relation has no known inverse: write the
                # vague-but-true related_to on the target, never the
                # forward relation reversed (#527).
                inverse = get_inverse_relation(relation)
                if known_inverse_relation(relation) is None:
                    # A notice, not the result: stderr, so stdout holds
                    # only the result (#590). The relation is free
                    # text and may hold brackets: it fills a hole, never markup.
                    notice = (
                        f"No inverse is known for '{relation}'; writing '{inverse}' on {target}."
                    )
                    cli_console(stderr=True).print(markup_line("[dim]{}[/dim]", notice))
                try:
                    inv_result = svc.add_link(
                        target, tkb, source, inverse, target_kb=kb_name, note=note
                    )
                except (PyriteError, ValueError) as inv_err:
                    # The forward link is on disk: part of --bidi happened (#526).
                    failed.append(
                        {
                            "source": target,
                            "relation": inverse,
                            "target": source,
                            "target_kb": kb_name,
                            "error": f"The forward link was written, but the inverse ({target} "
                            f"--[{inverse}]--> {source}) failed: {inv_err}",
                        }
                    )
                else:
                    links.append(
                        {
                            "created": inv_result["created"],
                            "source": target,
                            "relation": inv_result["relation"],
                            "target": source,
                            "target_kb": kb_name,
                            "resolved": inv_result["resolved"],
                        }
                    )
                    # The inverse is always declared or `related_to` (#527),
                    # so this is empty in practice; carried generically.
                    warnings.extend(inv_result.get("warnings", []))

        def rich(console: Console, data: dict) -> None:
            # A diagnostic, not the result: stderr, so stdout holds only the
            # result lines, as the --bidi notice does (#590).
            _print_warnings(cli_console(stderr=True), data.get("warnings", []))
            for link in data["links"]:
                _report_link(console, link)
            for problem in data.get("failed", []):
                console.print(literal(problem["error"]), soft_wrap=True, style="red")

        data: dict[str, Any] = {"links": links}
        if warnings:
            data["warnings"] = warnings
        if failed:
            data["failed"] = failed
        return (Outcome.partial if failed else Outcome.done)(data, rich=rich)
