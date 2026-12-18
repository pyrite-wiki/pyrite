"""Export commands — export KB entries to external formats."""

import contextlib
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from pyrite.arguments import EXPORT_BUNDLE, EXPORT_SOURCES
from pyrite.cli.arguments import typer_bounds
from pyrite.cli.output import cli_console, markup_line, path_line

from ..cli.context import cli_context
from ..exceptions import EntryUnreadableError, UnsafeDestinationError
from ..services.access_policy import UNSCOPED
from ..utils.errors import cli_error_from, exit_unless_whole
from ..utils.frontmatter import Frontmatter, split_frontmatter

if TYPE_CHECKING:
    from ..models.base import Entry

logger = logging.getLogger(__name__)


@contextlib.contextmanager
def _refused_destination_exits() -> Iterator[None]:
    """A link at an output path (UNSAFE_DESTINATION) ends the command as the
    CLI's error shape, not a traceback."""
    try:
        yield
    except UnsafeDestinationError as exc:
        cli_error_from(exc, "rich")


console = cli_console()

export_app = typer.Typer(help="Export KB entries to external formats")


def _legacy_format_option():
    """`--format`/`-f` named the export target until #873 gave `--format` to the
    shared output option (ADR-0046). Kept as a hidden alias until 0.28."""
    return typer.Option(None, "--format", "-f", hidden=True)


def _resolve_target(target: str | None, legacy_format: str | None, valid: tuple[str, ...]) -> str:
    """The export target, from `--target` or its deprecated alias `--format`/`-f`.

    Both given with different values is a usage error (exit 2); the old spelling
    alone warns once on stderr (the deprecation pattern of #303). A value the
    command cannot produce is a usage error too, before anything is written.
    The first of ``valid`` is the default.
    """
    if legacy_format is not None and target is not None and target != legacy_format:
        raise typer.BadParameter(
            f"--target {target} and --format {legacy_format} disagree; "
            "use --target only (--format is deprecated)."
        )
    for given in (target, legacy_format):
        if given is not None and given not in valid:
            raise typer.BadParameter(
                f"unknown target {given!r}; valid targets: {', '.join(valid)}."
            )
    if legacy_format is None:
        return target if target is not None else valid[0]
    typer.echo(
        "Warning: --format/-f on `pyrite export` is deprecated and will be removed in "
        f"0.28; use --target {legacy_format}.",
        err=True,
    )
    return legacy_format


@export_app.command("collection")
def export_collection(
    collection_id: str = typer.Argument(
        ..., help="Collection entry ID, or a query string (prefix with 'q:' for query mode)"
    ),
    kb: str = typer.Option(None, "-k", "--kb", help="Knowledge base name"),
    output: Path = typer.Option(Path("./export"), "-o", "--output", help="Output directory"),
    bundle: str = typer.Option(
        "auto",
        "--bundle",
        **typer_bounds(EXPORT_BUNDLE),
        help="Bundle strategy: auto, none, by-type, single",
    ),
    sources: str = typer.Option(
        "public",
        "--sources",
        **typer_bounds(EXPORT_SOURCES),
        help="Source mode: public, full, redact",
    ),
    depth: int = typer.Option(
        0, "--depth", min=0, help="Link-following depth (0=no following, 1=direct links, etc.)"
    ),
    title: str = typer.Option(None, "--title", help="Title for the manifest document"),
    target: str = typer.Option(
        None, "--target", help="Export target (currently: notebooklm; the default)"
    ),
    legacy_format: str = _legacy_format_option(),
):
    """Export a collection of KB entries for NotebookLM.

    Examples:

        # Export a named collection
        pyrite export collection my-story-research -k investigations -o ./export

        # Export entries matching a query
        pyrite export collection "q:type:adr status:accepted" -k pyrite

        # Export with source redaction for public sharing
        pyrite export collection my-collection --sources redact

        # Bundle into fewer files for large collections
        pyrite export collection my-collection --bundle by-type
    """
    _resolve_target(target, legacy_format, ("notebooklm",))

    from ..models.base import Entry
    from ..renderers.notebooklm import BundleStrategy, SourceMode
    from ..services.export_service import ExportService

    # Parse bundle strategy
    bundle_map = {
        "auto": BundleStrategy.AUTO,
        "none": BundleStrategy.NONE,
        "by-type": BundleStrategy.BY_TYPE,
        "single": BundleStrategy.SINGLE,
    }
    bundle_strategy = bundle_map[bundle]

    # Parse source mode
    source_map = {
        "public": SourceMode.PUBLIC,
        "full": SourceMode.FULL,
        "redact": SourceMode.REDACT,
    }
    source_mode = source_map[sources]

    with cli_context(kbs=(kb,), output_format="rich") as (config, db, svc):
        entries: list[Entry] = []
        unreadable: list[tuple[str, str]] = []  # (name, reason) for each row left out

        if collection_id.startswith("q:"):
            # Query mode — resolve entries via collection query DSL
            query_str = collection_id[2:]
            from ..services.collection_query import evaluate_query, parse_query

            query = parse_query(query_str)
            if kb:
                query.kb_name = kb
            results, total = evaluate_query(query, db, readable_kbs=UNSCOPED)
            console.print(markup_line("Query matched {} entries", total))

            # Load full Entry objects from disk
            for result in results:
                entry, reason = _load_entry_with_reason(result, svc, kb)
                if entry:
                    entries.append(entry)
                else:
                    unreadable.append((_row_name(result), reason))
        else:
            # Collection ID mode — load collection, resolve its entries
            try:
                collection = svc.load_entry_from_disk(collection_id, kb or "")
            except EntryUnreadableError as e:
                console.print(markup_line("[red]{}[/red]", str(e)))
                raise typer.Exit(1) from None
            if not collection:
                console.print(markup_line("[red]Collection not found: {}[/red]", collection_id))
                raise typer.Exit(1)

            from ..models.collection import CollectionEntry

            if not isinstance(collection, CollectionEntry):
                console.print(markup_line("[red]Entry {} is not a collection[/red]", collection_id))
                raise typer.Exit(1)

            if collection.source_type == "query" and collection.query:
                from ..services.collection_query import evaluate_query, parse_query

                query = parse_query(collection.query)
                if kb:
                    query.kb_name = kb
                results, total = evaluate_query(query, db, readable_kbs=UNSCOPED)
                for result in results:
                    entry, reason = _load_entry_with_reason(result, svc, kb)
                    if entry:
                        entries.append(entry)
                    else:
                        unreadable.append((_row_name(result), reason))
            elif collection.folder_path:
                # Folder-based: list entries in that folder
                kb_config = config.get_kb(kb or "")
                if kb_config:
                    from ..utils.kb_files import KBFiles

                    # Resolved once, and compared against each file's resolved
                    # path: `stuff/../stuff` and an in-KB symlink still name
                    # their files.
                    folder = (kb_config.path / collection.folder_path).resolve()
                    # The folder is the collection's own value: it is walked
                    # only where it resolves inside the KB, and each file is
                    # read the same way (`_entry_from_file`).
                    inside = KBFiles(kb_config.path).contains(folder)
                    if not inside:
                        logger.warning(
                            "Collection %s names a folder outside its KB; nothing exported from it",
                            collection_id,
                        )
                        unreadable.append(
                            (collection.folder_path, "the folder resolves outside the KB")
                        )
                    if inside and folder.exists():
                        # The indexer's own rule (through the service's
                        # list_entry_files): a README, a hidden file or a
                        # `_templates` scaffold is not an entry, so it is not
                        # "left out".
                        for md_file in svc.list_entry_files(kb or ""):
                            if folder not in md_file.resolve().parents:
                                continue
                            try:
                                entry = _entry_from_file(md_file, kb_config.path)
                            except Exception as e:
                                logger.warning("Could not load %s: %s", md_file, e)
                                unreadable.append((str(md_file), _reason(e)))
                            else:
                                if entry:
                                    entries.append(entry)

        # Follow links to depth N
        if depth > 0 and entries:
            entries, linked_left_out = _follow_links(entries, svc, kb or "", depth)
            unreadable.extend(linked_left_out)

        _report_left_out(unreadable)

        if not entries:
            console.print("[yellow]No entries to export.[/yellow]")
            exit_unless_whole(len(unreadable), 0)  # matched but unloadable: nothing exported
            raise typer.Exit(0)

        # Export
        export_title = title or f"Export: {collection_id}"
        with _refused_destination_exits():
            result = ExportService.export_collection_entries(
                entries=entries,
                output_dir=output,
                bundle_strategy=bundle_strategy,
                source_mode=source_mode,
                title=export_title,
            )

        console.print(
            markup_line(
                "[green]Exported {}[/green]", _count(result["entries_exported"], "entry", "entries")
            )
        )
        console.print(markup_line("  Files created: {}", result["files_created"]))
        console.print(path_line("  Manifest: ", output / "_manifest.md"))
        console.print(path_line("  Output: ", output))
        exit_unless_whole(len(unreadable), result["entries_exported"])


@export_app.command("site")
def export_site(
    kb: str = typer.Option(..., "-k", "--kb", help="Knowledge base name"),
    output: Path = typer.Option(Path("./site"), "-o", "--output", help="Output directory"),
    target: str = typer.Option(
        None, "--target", help="Site target (currently: quartz; the default)"
    ),
    legacy_format: str = _legacy_format_option(),
    exclude_types: str = typer.Option(
        None, "--exclude-types", help="Comma-separated entry types to exclude"
    ),
    exclude_status: str = typer.Option(
        None, "--exclude-status", help="Comma-separated status values to exclude"
    ),
    init: bool = typer.Option(
        False, "--init", help="Scaffold a complete project (first-time setup)"
    ),
):
    """Export an entire KB as a static site.

    Each exported entry has a title and aliases (including its ID) in the Quartz
    frontmatter. Tags and date are kept when present. A summary becomes the
    description.

    An entry that cannot be loaded is named with its loader's message and left
    out of the export; the command then exits 3 (some exported) or 1 (none).

    Examples:

        # First-time setup: scaffold Quartz project + export content
        pyrite export site -k my-kb -o ./my-site --init

        # Update content only (after initial setup)
        pyrite export site -k my-kb -o ./my-site

        # Exclude certain entry types and statuses
        pyrite export site -k my-kb -o ./my-site \\
            --exclude-types backlog_item,note --exclude-status draft,done
    """
    _resolve_target(target, legacy_format, ("quartz",))

    from ..renderers.quartz import export_site as quartz_export
    from ..renderers.quartz import scaffold_quartz_project
    from ..services.qa_records import is_qa_record

    # Parse filter sets
    type_filter = set(exclude_types.split(",")) if exclude_types else set()
    status_filter = set(exclude_status.split(",")) if exclude_status else set()

    with cli_context(kbs=(kb,), output_format="rich") as (config, db, svc):
        kb_config = config.get_kb(kb)
        if not kb_config:
            console.print(markup_line("[red]KB not found: {}[/red]", kb))
            raise typer.Exit(1)

        # Scaffold project if --init
        if init:
            with _refused_destination_exits():
                scaffolded = scaffold_quartz_project(output, kb_name=kb_config.name)
            for f in scaffolded:
                console.print(path_line("  Created ", f, style="dim"))

        # Load all entries from DB
        # A QA record is not content: `qa assess` must not change the site (#1752).
        raw_entries = [
            row
            for row in svc.list_entries(kb_name=kb, limit=100000)
            if not is_qa_record(row.get("entry_type") or row.get("type"))
        ]
        if not raw_entries:
            console.print("[yellow]No entries found in KB.[/yellow]")
            raise typer.Exit(0)

        # Load full Entry objects from disk
        entries = []
        left_out: list[tuple[str, str]] = []
        for row in raw_entries:
            entry, reason = _load_entry_with_reason(row, svc, kb)
            if entry:
                entries.append(entry)
            elif not _filtered_out(row, type_filter, status_filter):
                # A row the export's own filters drop is asked for, not left out.
                left_out.append((_row_name(row), reason))

        _report_left_out(left_out)

        if not entries:
            console.print("[yellow]No entries could be loaded.[/yellow]")
            exit_unless_whole(len(left_out), 0)  # matched but unloadable: nothing exported
            raise typer.Exit(0)

        # Export to content/ subdirectory (or root if not --init)
        content_dir = (
            output / "content" if init or (output / "quartz.config.ts").exists() else output
        )
        with _refused_destination_exits():
            result = quartz_export(
                entries=entries,
                output_dir=content_dir,
                kb_name=kb_config.name,
                kb_description=kb_config.description,
                exclude_types=type_filter,
                exclude_statuses=status_filter,
                # The folder the operator chose: a link at content/ is refused.
                inside=output,
            )

        console.print(
            markup_line(
                "[green]Exported {}[/green]", _count(result["entries_exported"], "entry", "entries")
            )
        )
        if result["skipped"]:
            console.print(markup_line("  Skipped: {} (filtered)", result["skipped"]))
        console.print(markup_line("  Files created: {}", result["files_created"]))
        console.print(path_line("  Output: ", content_dir))

        if init:
            console.print("")
            console.print("[bold]Next steps:[/bold]")
            console.print(path_line("  cd ", output))
            console.print("  npm install")
            console.print("  npx quartz build --serve")

        # After the scaffold's next steps: a caller that asked for `--init`
        # still needs them when an entry was left out.
        exit_unless_whole(len(left_out), result["entries_exported"])


def _reason(error: Exception) -> str:
    """The loader's message for an error, falling back to its class name."""
    return str(error) or type(error).__name__


def _row_name(row: dict) -> str:
    """How an export names a row it left out: its id, else its file, else a dash."""
    return row.get("id") or row.get("file_path") or "(unknown)"


def _filtered_out(row: dict, types: set[str], statuses: set[str]) -> bool:
    """Whether the export's own filters drop ``row``.

    ``--exclude-types``/``--exclude-status`` are asked for, so a row they drop
    is not one the export failed to load; counting it as left out would make a
    filtered export exit 3 for a file the caller never asked for.
    """
    if types and (row.get("entry_type") or row.get("type")) in types:
        return True
    # A plain note keeps its status in the frontmatter's `metadata`, where the
    # renderer reads it; the row's own column is NULL for it.
    metadata = row.get("metadata") or {}
    status = row.get("status") or metadata.get("status")
    return bool(statuses) and status is not None and status in statuses


def _count(n: int, singular: str, plural: str) -> str:
    """``n`` with the right word, so an export never prints "1 entries"."""
    return f"{n} {singular if n == 1 else plural}"


def _report_left_out(left_out: list[tuple[str, str]]) -> None:
    """Name every row an export left out, one line each, with the loader's reason.

    Filtering (`--exclude-types`, `--exclude-status`) is not "left out": the
    caller asked for it and it is reported separately.

    Both values come from the KB, not from a literal: an id or a path may hold
    `[...]`, and a YAML message quotes the line it failed on, so they are
    escaped for Rich rather than parsed as markup (#1325).
    """
    if not left_out:
        return
    console.print(
        markup_line(
            "[yellow]{} left out, could not be loaded:[/yellow]",
            _count(len(left_out), "entry", "entries"),
        )
    )
    for name, reason in left_out:
        console.print(markup_line("  {}: {}", name, reason))


def _entry_from_file(path, root):
    """The Entry a markdown file holds, split by the loader's rule; None when
    the file has no frontmatter.

    Read only where ``path`` resolves inside ``root``, the KB's folder
    (`KBFiles.read_bytes`): a file that is a link out of the KB raises
    `KBFileOutsideRootError`, and what it points at reaches no export."""
    import io

    from ..models.core_types import entry_from_frontmatter
    from ..utils.kb_files import KBFiles
    from ..utils.yaml import load_yaml

    raw = KBFiles(root).read_bytes(path)
    if raw is None:
        return None
    text = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8").read()
    split = split_frontmatter(text)
    if not isinstance(split, Frontmatter):
        return None
    # An empty frontmatter is an empty mapping, a note, as the loader reads it.
    entry = entry_from_frontmatter(load_yaml(split.text) or {}, split.body)
    entry.file_path = path
    return entry


def _load_entry_from_result(result: dict, svc, kb: str | None):
    """Load an Entry from a DB query result, using file_path when available."""
    entry, _ = _load_entry_with_reason(result, svc, kb)
    return entry


def _load_entry_with_reason(result: dict, svc, kb: str | None) -> tuple["Entry | None", str]:
    """Load an Entry from a DB query result, with the reason when it cannot be.

    Returns ``(entry, "")`` on success and ``(None, reason)`` otherwise, so an
    export can name every row it leaves out and say why. The fallback to the
    service's lookup is kept: a file with no frontmatter falls through to it,
    as it did before the reason was reported (#1325).
    """
    reason = ""
    # Try file_path from DB first (handles ID/filename mismatches)
    file_path = result.get("file_path", "")
    entry_kb = result.get("kb_name", kb or "")
    kb_config = svc.config.get_kb(entry_kb) if entry_kb else None
    if file_path and kb_config is not None:
        from pathlib import Path

        from ..utils.kb_files import OUTSIDE_KB_REASON, KBFileOutsideRootError

        path = Path(file_path)
        if path.exists():
            try:
                entry = _entry_from_file(path, kb_config.path)
            except KBFileOutsideRootError:
                # A link out of the KB: not exported, and not looked up again
                # by id (the lookup would read the same link).
                return None, f"the file {OUTSIDE_KB_REASON}"
            except Exception as e:
                return None, _reason(e)
            if entry:
                return entry, ""
            reason = "the file has no frontmatter"
        else:
            reason = f"the file is missing: {file_path}"

    # Fallback to load_entry_from_disk (searches by ID). The lookup reads only
    # inside the KB (`KBRepository._read_inside`): a link out of it, or a
    # hard link, is never read, so there is nothing to check afterwards. A
    # KB the config does not know is not looked up at all.
    entry_id = result.get("id", "")
    if entry_id and kb_config is not None:
        try:
            entry = svc.load_entry_from_disk(entry_id, entry_kb)
        except Exception as e:
            return None, _reason(e)
        if entry:
            return entry, ""
    return None, reason or "it is not on disk"


def _follow_links(
    entries: list, svc, kb_name: str, depth: int
) -> tuple[list, list[tuple[str, str]]]:
    """Follow links from entries to include linked entries up to depth N.

    Returns ``(entries, left_out)``: every linked entry that could not be
    loaded is in ``left_out`` as ``(id, reason)``, for the caller to name and
    count (ADR-0046, ``exit_unless_whole``), like a row of the collection
    itself. A link to an id no file holds is a dangling link, not left out.
    """
    seen_ids = {e.id for e in entries}
    all_entries = list(entries)
    left_out: list[tuple[str, str]] = []
    frontier = list(entries)

    for _ in range(depth):
        next_frontier = []
        for entry in frontier:
            for link in entry.links:
                target_id = link.target
                if target_id in seen_ids:
                    continue
                # Once per id, whether it is exported, left out or dangling.
                seen_ids.add(target_id)
                try:
                    row = svc.get_entry(target_id, kb_name, readable_kbs=UNSCOPED)
                except Exception as e:
                    # The single-entry read refuses a file its type cannot
                    # load when no field explains it (ADR-0042 8a): the file
                    # holds the id, so it is left out, never dangling.
                    left_out.append((target_id, _reason(e)))
                    continue
                if not row:
                    # The read answers a file it cannot parse as a miss until
                    # #777, but the index still holds the row it had: that
                    # entry is left out. No row either: a dangling link.
                    rows = svc.get_entries([(target_id, kb_name)])
                    if not rows:
                        continue
                    row = rows[0]
                linked, reason = _load_entry_with_reason(row, svc, kb_name)
                if linked:
                    all_entries.append(linked)
                    next_frontier.append(linked)
                else:
                    left_out.append((target_id, reason))
        frontier = next_frontier
        if not frontier:
            break

    return all_entries, left_out
