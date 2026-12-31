"""The entry as the engine line carries it, and as Pyrite's surfaces print it.

A **record** is engine-neutral: ``{kb, id, type, title, path, fields, body,
content_hash}``, with ``fields`` the frontmatter as the file has it. A **row**
is the flat mapping Pyrite's surfaces have always returned: promoted columns
with nulls, a ``metadata`` bag for the rest, defaults the engine filled in,
and index times.

``native`` on a record holds exactly what a row says that the neutral part
cannot rebuild. It is written by ``to_record`` as a remainder, so nothing is
lost, and what is in it is the measured distance between today's surfaces and
an engine-neutral one (``tests/engine/test_records.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

#: Keys a row promotes out of the frontmatter, in the row's own order.
PROMOTED = (
    "summary",
    "date",
    "importance",
    "status",
    "location",
    "lifecycle",
    "assignee",
    "assigned_at",
    "priority",
    "due_date",
    "start_date",
    "end_date",
    "coordinates",
)
LISTS = ("aliases", "tags", "sources", "links")
#: What a row shows for a promoted key the file does not have.
EMPTY: dict[str, Any] = {"summary": "", "importance": 5, "lifecycle": "active"}
#: Row keys that are the record's own identity, not the file's fields.
_NOT_FIELDS = {
    "id",
    "kb_name",
    "entry_type",
    "title",
    "body",
    "file_path",
    "metadata",
    "content_hash",
    "derived",
    "created_at",
    "updated_at",
    "indexed_at",
    "created_by",
    "modified_by",
}


def to_record(
    row: Mapping[str, Any], *, root: str | None = None, written: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """``row`` as a record; ``root`` is the KB folder its path is under.

    ``written``: the file's own frontmatter, when it is at hand. A row from the
    index does not know which of its values the file has (#2402), so without it
    ``fields`` is the row's, less what is empty."""
    derived = row.get("derived") or {}
    bag = row.get("metadata")
    fields: dict[str, Any] = {}
    for key in (*PROMOTED, *LISTS):
        value = row.get(key)
        if value is not None and value != [] and value != "" and key not in derived:
            fields[key] = value
    fields.update(bag if isinstance(bag, dict) else {})
    # A read of one entry spells its type's own fields beside the promoted
    # ones; a listing keeps them in the bag. Either way they are its fields.
    for key, value in row.items():
        known = key in _NOT_FIELDS or key in PROMOTED or key in LISTS or key in derived
        if not known and value is not None:
            fields[key] = value
    record = {
        "kb": row["kb_name"],
        "id": row["id"],
        "type": row["entry_type"],
        "title": row.get("title"),
        "path": _relative(row.get("file_path"), root),
        "fields": fields if written is None else dict(written),
    }
    for key in ("body", "content_hash"):
        if key in row:
            record[key] = row[key]
    rebuilt = to_row(record, root=root)
    left = {k: v for k, v in row.items() if k not in rebuilt or rebuilt[k] != v}
    gone = [k for k in rebuilt if k not in row]
    if left:
        record["native"] = left
    if gone:
        record["native_absent"] = gone
    return record


def to_row(record: Mapping[str, Any], *, root: str | None = None) -> dict[str, Any]:
    """``record`` as the flat row a surface prints."""
    fields = dict(record["fields"])
    row: dict[str, Any] = {
        "id": record["id"],
        "kb_name": record["kb"],
        "entry_type": record["type"],
        "title": record.get("title"),
    }
    if "body" in record:
        row["body"] = record["body"]
    path = record.get("path")
    row["summary"] = fields.pop("summary", EMPTY["summary"])
    row["file_path"] = str(PurePosixPath(root) / path) if root and path else path
    for key in PROMOTED[1:]:
        row[key] = fields.pop(key, EMPTY.get(key))
    lists = {key: fields.pop(key, []) for key in LISTS}
    row["metadata"] = fields
    row.update(lists)
    if "content_hash" in record:
        row["content_hash"] = record["content_hash"]
    row.update(record.get("native") or {})
    for key in record.get("native_absent") or ():
        row.pop(key, None)
    return row


def to_link(row: Mapping[str, Any]) -> dict[str, Any]:
    """One edge as seen from an entry: the other end, and what the edge says.

    ``relation`` is the word the asserting file wrote, in both directions; a
    row's own ``relation`` on a backlink is its inverse and stays in ``native``.
    """
    link = {
        "kb": row["kb_name"],
        "id": row["id"],
        "type": row.get("entry_type"),
        "title": row.get("title"),
        "relation": row.get("forward_relation") or row.get("relation"),
        "origin": row.get("origin") or "wikilink",
        "resolved": bool(row.get("resolved", True)),
    }
    link["native"] = {
        k: v
        for k, v in row.items()
        if k not in ("kb_name", "id", "entry_type", "title", "origin", "resolved")
    }
    return link


def _relative(path: str | None, root: str | None) -> str | None:
    if not path or not root:
        return path
    prefix = root.rstrip("/") + "/"
    return path[len(prefix) :] if path.startswith(prefix) else path


def without_native(record: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in record.items() if k not in ("native", "native_absent")}
