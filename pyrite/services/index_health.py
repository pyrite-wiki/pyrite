"""One verdict over an index health report (#1119).

`pyrite index health`, `pyrite-admin index health` and QA's
``index_out_of_date`` gate all read ``IndexManager.check_health``; they
must not decide for themselves whether the report is healthy.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def health_verdict(health: dict[str, Any]) -> dict[str, Any]:
    """The one verdict over an ``IndexManager.check_health`` report (#1119).

    `pyrite index health`, `pyrite-admin index health` and QA's
    ``index_out_of_date`` gate read the same report, but each decided for
    itself: the admin command ignored ``duplicates``, ``content_changed`` and
    error-severity ``off_list_values``, and QA ignored ``orphaned_entries``, so
    a report that said unhealthy on one surface read healthy on another. Every
    consumer calls this function.

    Returns ``status`` (``healthy``, ``warning`` or ``unhealthy``),
    ``is_unhealthy`` and ``has_warning``. Warnings name a problem that does not
    stop the index from serving what it holds; unhealthy means search or a
    read would answer from something other than the files.
    """
    off_list_severities = {row.get("severity") for row in health.get("off_list_values") or []}
    is_unhealthy = bool(
        health.get("missing_files")
        or health.get("unindexed_files")
        or health.get("stale_entries")
        or health.get("content_changed")
        # Two files claiming one id: only the first path is indexed, so the
        # other is invisible to search (ADR-0038 decided question 3).
        or health.get("duplicates")
        or health.get("unreadable_files")
        # A KB whose kb.yaml could not be checked or read: what the index
        # holds for it cannot be compared with its files (#1542).
        or health.get("unreadable_kbs")
        # A folder the walk could not list (#1546): the rows under it are
        # kept, but nothing can say whether its files still hold them.
        or health.get("unreadable_folders")
        # A KB whose kb.yaml does not load (#1547): every operation that needs
        # its schema stops, so the KB is unusable, not merely warned about. A
        # key with the wrong shape (#1498's class) carries no code and stays
        # a warning below.
        or any(
            row.get("error_code") == "KB_CONFIG_INVALID"
            for row in health.get("schema_errors") or []
        )
        # A kb.yaml that leads outside the KB (#1547): its schema is refused
        # the same way, so the KB is as unusable.
        or any(
            row.get("error_code") == "OUTSIDE_KB_ROOT" for row in health.get("schema_errors") or []
        )
        or health.get("orphaned_entries")
        or "error" in off_list_severities
    )
    has_warning = bool(
        health.get("broken_links")
        or health.get("undeclared_types")
        or health.get("type_name_drift_total")
        or health.get("schema_errors")
        or health.get("missing_required_fields")
        or health.get("subdirectory_mismatches")
        or health.get("malformed_frontmatter")
        or health.get("invalid_statuses")
        or "warning" in off_list_severities
        or health.get("removed_extensions")
        or health.get("unmodellable_frontmatter")
        # A file whose `id:` is a list or a mapping (#2688): it loads, and no
        # entry has such an id; `kb meta move` stops until it is fixed.
        or health.get("undetermined_ids")
        or health.get("double_spellings")
        # A link row a rebuild would point at a different KB (a shortname
        # renamed since the file was indexed, or a row from before #980).
        or health.get("links_stale_kb")
        # An in-KB link with nothing at the path it names (hand-made, or left
        # by a delete that keeps the user's link): no entry is there, so no
        # read answers from anything but the files; the user should know (#1262).
        or health.get("dangling_links")
        # An entry file an earlier version wrote where the walk does not list
        # it (a create titled README wrote `readme.md`): not indexed, so no
        # read answers from it, but its id is not findable (#1552).
        or health.get("unlisted_entry_files")
    )
    status = "unhealthy" if is_unhealthy else ("warning" if has_warning else "healthy")
    return {"status": status, "is_unhealthy": is_unhealthy, "has_warning": has_warning}


def network_shape(result: dict[str, Any], roots: Iterable[Any] = ()) -> dict[str, Any]:
    """What a network caller (REST, MCP) gets of a reconcile or health
    result's could-not-reach keys: the one place that decides it (#1546).

    Folders and files the reconcile could not read become counts. The
    local CLI names them, and its ``malformed`` rows also include the unreadable
    files. Drop those specific rows from the network result so reindex
    reports unreadable files by count only.

    A ``confirm`` block (``index sync --confirm``, #1691) is shaped the same
    way, row by row (``_network_confirm_row``): a file the walk does not index
    is not described, the files claiming a duplicate id are not listed, and
    a file that could not be read is not named. The local CLI keeps the rows
    whole.

    The ``skipped`` and ``malformed`` rows name their file by its path inside
    its KB (``kb_files.location_for_caller``, measured against ``roots``, the
    KB roots the result covers): a file in none of them keeps no ``path``
    (none to place it in). The rows hold no KB name (a sync of every KB pools them), so each
    path is placed against the innermost root that holds it.
    """
    shaped = dict(result)
    shaped["unreadable_folders"] = len(result.get("unreadable_folders") or [])
    if "unreadable_files" in result:
        unreadable_files = result["unreadable_files"]
        shaped["unreadable_files"] = len(unreadable_files)
        if unreadable_files and "malformed" in result:
            unreadable_paths = {row["path"] for row in unreadable_files}
            shaped["malformed"] = [
                row for row in result["malformed"] if row["path"] not in unreadable_paths
            ]
    roots = list(roots)
    for key in ("skipped", "malformed"):
        if isinstance(shaped.get(key), list):
            shaped[key] = [_placed_row(row, roots) for row in shaped[key]]
    if isinstance(result.get("confirm"), dict):
        block = result["confirm"]
        shaped["confirm"] = {
            **block,
            "entries": [_network_confirm_row(row) for row in block.get("entries", [])],
        }
    return shaped


def _placed_row(row: Any, roots: list[Any]) -> Any:
    """An index row's ``path`` placed by ``location_for_caller`` against the
    innermost of ``roots`` that holds it (a KB nested in another's folder);
    left out when none does."""
    from ..utils.kb_files import location_for_caller, placed

    if not isinstance(row, dict) or not row.get("path"):
        return row
    for root in sorted(roots, key=lambda r: len(str(r)), reverse=True):
        location = location_for_caller(root, row["path"])
        if location is not None:
            return placed(dict(row), "path", location)
    return placed(dict(row), "path", None)


def _network_confirm_row(row: dict[str, Any]) -> dict[str, Any]:
    """One confirm row as a network caller gets it (``network_shape``).

    - ``skipped`` (a dot-folder, ``_templates``, a README, a file that is not
      regular, an in-KB link): the walk does not index it, and index health
      gives network callers only a count of such files, so the name reads as
      ``not_found``, with no path and no reason, exactly as for a name no file
      holds.
    - ``duplicate``: ``paths`` (every file claiming the id) is left out; the
      row keeps the indexed file's ``path``, which an entry read gives too.
    - a ``malformed`` file that could not be read: its ``path`` is left out.

    The status, ``confirmed`` and the counts do not change: a skipped row is
    never confirmed, and neither is a ``not_found`` one.
    """
    from ..storage.index import CONFIRM_UNREADABLE

    shaped = dict(row)
    status = row.get("status")
    if status == "skipped":
        shaped.update({"status": "not_found", "path": None, "reason": None})
    elif status == "duplicate":
        shaped.pop("paths", None)
    elif status == "malformed" and row.get("reason") == CONFIRM_UNREADABLE:
        shaped["path"] = None
    return shaped
