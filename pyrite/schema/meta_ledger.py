"""Reading an entry's meta ledger under ``.kb/meta/`` (#2569, ADR-0055 3.2, 3a.4).

Phase 1 of ADR-0055 3a.7 is read only: nothing here writes a file. The
format's rules, as ``docs/kb-format.md`` ("Meta records: ``.kb/meta/``")
states them and ``conformance/meta/filename/``, ``parse/`` and ``rebuild/``
pin them byte for byte:

- **The ledger's name** (:func:`ledger_name`): the id with ``%`` as ``%25``
  and ``/`` as ``%2F``, then ``.jsonl``, when the id is at most 180 UTF-8
  bytes and the name at most 240; otherwise ``<prefix>--h<32 hex>.jsonl``,
  the hex the FNV-1a 128 of the id's UTF-8 bytes. An id whose direct form
  would end in ``--h`` and 32 hex digits takes the hashed form, so every name
  of that shape is hashed. :func:`read_ledger_name` reverses the direct form
  and refuses any other ``%`` sequence (``%2f`` included).
- **The lines** (:func:`parse_ledger`): one JSON object per line, read in
  line order; a blank line is nothing, a line that is not a record is
  skipped and reported, a record id seen before is read once.
- **The deletion boundary** (:func:`after_boundary`): only records after the
  last ``work_log`` record with ``verdict: "deleted"`` are the entry's.
- **The rebuild** (:func:`rebuild`): what the records say about the entry
  under the type's declaration, each record attached to the one item (or
  field, or the entry) whose key and current ``value_hash`` equal its own;
  stale, orphaned and duplicate records are reported, never presented as
  current, and a declared split sub-key with no value anywhere is
  ``unknown``, never false (3a.4, recorded decision 26).

The result of :func:`rebuild` is the ``kb_meta`` key of a single-entry read
(``docs/json-contracts.md``), the same object on every surface.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from .meta_fields import (
    MOVED,
    NEVER_META,
    RESERVED_SUB_KEYS,
    RESTORE,
    SOURCE_KEY,
    SPLIT_LISTS,
    MetaSpec,
    UnhashableValueError,
    canonical_json,
    declared_spec_for,
    meta_fields_summary,
    meta_spec_for,
    opted_in_at_all,
    value_hash,
)

#: The key a single-entry read carries the rebuilt meta under, beside the
#: file's fields and ``derived`` (ADR-0055 3.6, #2569). Absent, not empty, on
#: a type the KB has not opted in.
KB_META_KEY = "kb_meta"

#: The directory, relative to the KB root, that holds the ledgers.
META_DIR = (".kb", "meta")
LEDGER_SUFFIX = ".jsonl"
#: ADR-0055 3.2: the direct form's limits, in UTF-8 bytes.
MAX_DIRECT_ID_BYTES = 180
MAX_NAME_BYTES = 240
#: Characters of the id the hashed form's prefix starts from.
HASHED_PREFIX_CHARS = 96

_FNV_OFFSET = 0x6C62272E07BB014262B821756295C58D
_FNV_PRIME = 0x0000000001000000000000000000013B
_MASK = (1 << 128) - 1
#: A hashed name's tail: ``--h`` and 32 hex digits in either case (ADR-0055
#: 3.2 says "32 hex digits"; ``docs/kb-format.md`` and the vector
#: ``filename/direct-form-shaped-like-a-hash-upper`` say the same). A writer
#: spells its own hash in lowercase; an id whose direct form ends in
#: upper-case hex takes the hashed form too, so no direct name folds equal to
#: a hashed one by its hex digits.
_HASHED = re.compile(r"--h[0-9a-fA-F]{32}$")
_PREFIX_KEEP = re.compile(r"[^A-Za-z0-9._-]")

#: ADR-0055 3.2: the envelope's required keys.
REQUIRED_KEYS = ("id", "ts", "author", "kind", "target", "note")
#: Records about the whole entry that judge its content: they need a hash to
#: be current (3.2); without one they are history.
JUDGING_KINDS = frozenset({"review", "verification", "challenge"})
#: 3.2: left out of the entry's content hash.
NOT_IN_ENTRY_HASH = frozenset({"status", "assignee", "assigned_at", "lifecycle", "_schema_version"})


# --- the ledger's name ------------------------------------------------------------


def fnv1a_128(data: bytes) -> str:
    """The 128-bit FNV-1a hash of ``data`` as 32 lowercase hex digits."""
    h = _FNV_OFFSET
    for byte in data:
        h = ((h ^ byte) * _FNV_PRIME) & _MASK
    return format(h, "032x")


def _direct(entry_id: str) -> str:
    return entry_id.replace("%", "%25").replace("/", "%2F")


def ledger_name(entry_id: str) -> str:
    """The file name of ``entry_id``'s ledger under ``.kb/meta/`` (ADR-0055 3.2)."""
    direct = _direct(entry_id)
    name = direct + LEDGER_SUFFIX
    if (
        len(entry_id.encode("utf-8")) <= MAX_DIRECT_ID_BYTES
        and len(name.encode("utf-8")) <= MAX_NAME_BYTES
        and not _HASHED.search(direct)
    ):
        return name
    prefix = _PREFIX_KEEP.sub("", entry_id[:HASHED_PREFIX_CHARS].replace("/", "-"))
    prefix = prefix.rstrip("-.") or "entry"
    return f"{prefix}--h{fnv1a_128(entry_id.encode('utf-8'))}{LEDGER_SUFFIX}"


@dataclass(frozen=True)
class LedgerName:
    """What a file name under ``.kb/meta/`` is: a direct name with its id, a
    hashed name (resolved through the ids the KB has), or not a ledger."""

    kind: str  # "direct" | "hashed" | "refused"
    entry_id: str | None = None


def read_ledger_name(name: str) -> LedgerName:
    """``name`` as a ledger name. Only the escapes a writer spells, ``%25``
    and ``%2F``, decode; a name with any other ``%`` sequence is not a ledger
    name, and neither is one that does not end in ``.jsonl``."""
    if not name.endswith(LEDGER_SUFFIX) or name == LEDGER_SUFFIX:
        return LedgerName("refused")
    stem = name[: -len(LEDGER_SUFFIX)]
    if _HASHED.search(stem):
        return LedgerName("hashed")
    out: list[str] = []
    i = 0
    while i < len(stem):
        ch = stem[i]
        if ch == "%":
            escape = stem[i : i + 3]
            if escape == "%25":
                out.append("%")
            elif escape == "%2F":
                out.append("/")
            else:
                return LedgerName("refused")
            i += 3
            continue
        if ch == "/":
            return LedgerName("refused")
        out.append(ch)
        i += 1
    entry_id = "".join(out)
    if ledger_name(entry_id) != name:
        return LedgerName("refused")  # e.g. a direct name over the limits
    return LedgerName("direct", entry_id)


@lru_cache(maxsize=65536)
def ledger_key(entry_id: str) -> str:
    """What two ids are compared by for a shared ledger: the ledger name after
    Unicode case folding (ADR-0055 3.2, "Ids that differ only in letter case").
    Cached: an index pass keys every live id once (:class:`LiveIds`)."""
    return ledger_name(entry_id).casefold()


def sharing_ids(entry_id: str, candidates: Iterable[str]) -> list[str]:
    """The ids among ``candidates``, other than ``entry_id``, whose ledger
    name folds equal to ``entry_id``'s, sorted: who shares its ledger by case
    (ADR-0055 3.2). The one filter: the read (:func:`read_kb_meta`), the
    index's stamp (:func:`meta_inputs`), a pass's :class:`LiveIds` and the
    writer (``storage.meta_append``) all ask it, so a candidate list that
    holds the entry itself, or ids that only fold alike by ``lower()``,
    gives every one of them the same answer."""
    key = ledger_key(entry_id)
    return sorted({other for other in candidates if other != entry_id and ledger_key(other) == key})


class LiveIds:
    """One index pass's live ids, by ledger key: who shares a ledger by case.

    ADR-0055 3.2 decides "shared by case" from the live ids. During a pass
    the index holds only the rows written so far, so asking it would let the
    first of two case twins written read the ledger as its own; the pass's
    winners are what is live once it is done. Built once per pass."""

    def __init__(self, ids: Iterable[str]) -> None:
        self._by_key: dict[str, list[str]] = {}
        for entry_id in ids:
            self._by_key.setdefault(ledger_key(entry_id), []).append(entry_id)

    def sharing(self, entry_id: str) -> list[str]:
        """The other live ids whose ledger name folds equal to ``entry_id``'s."""
        return sharing_ids(entry_id, self._by_key.get(ledger_key(entry_id), ()))


# --- the lines ----------------------------------------------------------------------


def parse_ledger(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(records, skipped)``: the records in line order, and each line that
    is not one, ``{"line": n, "reason": ...}`` (1-based). A record whose
    ``id`` an earlier line had is read once: the earlier line stands, and a
    repeat that differs from it is reported."""
    records: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    for number, line in enumerate(text.split("\n"), 1):
        line = line.removesuffix("\r")
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            skipped.append({"line": number, "reason": "not_json"})
            continue
        if not isinstance(record, dict):
            skipped.append({"line": number, "reason": "not_an_object"})
            continue
        missing = [k for k in REQUIRED_KEYS if k not in record]
        if missing:
            skipped.append({"line": number, "reason": "missing " + ", ".join(missing)})
            continue
        if not all(isinstance(record[k], str) for k in REQUIRED_KEYS):
            skipped.append({"line": number, "reason": "envelope key not a string"})
            continue
        if "data" in record and not isinstance(record["data"], dict):
            skipped.append({"line": number, "reason": "data not an object"})
            continue
        same = json.dumps(record, sort_keys=True)
        if record["id"] in seen:
            if seen[record["id"]] != same:
                skipped.append({"line": number, "reason": "repeated id " + record["id"]})
            continue
        seen[record["id"]] = same
        records.append(record)
    return records, skipped


def is_boundary(record: Mapping[str, Any]) -> bool:
    return record.get("kind") == "work_log" and record.get("verdict") == "deleted"


def after_boundary(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The records after the last deletion boundary, in line order (3a.4)."""
    last = max((i for i, r in enumerate(records) if is_boundary(r)), default=-1)
    return records[last + 1 :]


# --- hashes -------------------------------------------------------------------------


def _hash_text(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _without(item: Any, keys: Iterable[str]) -> Any:
    if isinstance(item, Mapping):
        keys = set(keys)
        return {k: v for k, v in item.items() if k not in keys}
    return item


def field_hash(name: str, value: Any) -> str:
    """The ``value_hash`` of the whole field ``name`` (3.2): for a list with a
    split list, each item with those keys left out."""
    split = SPLIT_LISTS.get(name, ())
    if isinstance(value, list) and split:
        value = [_without(item, split) for item in value]
    return _hash_text(value)


def item_hash(name: str, item: Any) -> str:
    """The ``value_hash`` of one item of the list field ``name`` (3.2): the
    one ``meta_fields.value_hash``, so the read and the write cannot drift."""
    return value_hash(name, item)


def entry_content_hash(fields: Mapping[str, Any], body: str) -> str:
    """The entry's content hash (3.2): ``{"body", "fields"}``, the fields the
    never-meta keys less status, assignee,
    assigned_at, lifecycle and _schema_version, split keys out of each item."""
    keep = set(NEVER_META) - NOT_IN_ENTRY_HASH - {"body"}
    kept: dict[str, Any] = {}
    for key, value in fields.items():
        if key in keep:
            split = SPLIT_LISTS.get(key, ())
            if split and isinstance(value, list):
                value = [_without(item, split) for item in value]
            kept[key] = value
    return _hash_text({"body": body.strip(), "fields": kept})


def _safe(fn: Any, *args: Any) -> str | None:
    try:
        value: str = fn(*args)
    except UnhashableValueError:
        return None
    return value


# --- the rebuild --------------------------------------------------------------------


def item_key(field_name: str, item: Any) -> str | None:
    """An item's record key (3a.4): a source's ``url``, else its ``title``;
    any other item's ``id:``. None: the item has no key."""
    if not isinstance(item, Mapping):
        return None
    names = ("url", "title") if field_name == "sources" else ("id",)
    for name in names:
        value = item.get(name)
        if isinstance(value, str) and value:
            return value
        if value is not None and not isinstance(value, str | bool) and name == "id":
            return str(value)
    return None


def record_key(field_name: str, record: Mapping[str, Any]) -> str | None:
    """The item key a record names: ``source_ref`` for a source,
    ``data.item_id`` for any other item."""
    if field_name == "sources":
        value = record.get("source_ref")
    else:
        value = (record.get("data") or {}).get("item_id")
    if value is None or isinstance(value, bool):
        return None
    return str(value) if not isinstance(value, str) else (value or None)


def _summary(record: Mapping[str, Any], status: str, **extra: Any) -> dict[str, Any]:
    out = {k: record[k] for k in ("id", "ts", "author", "kind", "target", "note")}
    for key in ("verdict", "scope", "resolved", "supersedes"):
        if key in record:
            out[key] = record[key]
    if is_marked_moved(record):
        out[MOVED] = True
    out["status"] = status
    out.update(extra)
    return out


# What #2571 adds to ADR-0055 3.2 under meta_format_version 1, as the
# maintainer ruled on 2026-12-20 (PR #2628): ``data.shape: "value"``
# (SHAPE_VALUE) for a whole field whose value is not a list, the inline record
# (INLINED, read by ``inlined_ids``: plain record ids only) and
# ``data.restore`` (RESTORE, a writer's hint no reader uses; a reader ignores
# every ``data`` key it does not know). Each is read or written only through
# these names, here and in ``services/kb_meta_convert.py``.

#: ``data.shape`` of a whole-field record whose ``data.value`` is the
#: field's whole value, not one item: only for a value that is not a list (a
#: list is written one record per item; ADR-0055 3.2, #2571).
SHAPE_VALUE = "value"
# ``data.restore`` (``meta_fields.RESTORE``) is ``pyrite kb meta move``'s note of
# the exact lines it took out of the file, for ``inline`` to put back byte for
# byte (#2571).

#: The ``author`` of every record ``pyrite kb meta`` writes. With the kind, it
#: is how a record moved before ``data.moved`` existed is known (:func:`is_moved`).
MOVE_AUTHOR = "pyrite kb meta"
#: The ``verdict`` of the record ``pyrite kb meta inline`` appends: its
#: ``data.inlined`` names the records it wrote back into the file (#2571).
INLINED = "inlined"


def is_marked_moved(record: Mapping[str, Any]) -> bool:
    """Whether the record says it is a moved one: ``data.moved`` is ``true``."""
    return (record.get("data") or {}).get(MOVED) is True


def is_moved(record: Mapping[str, Any]) -> bool:
    """Whether the record carries values a file held, not a check someone made
    when it was written (ADR-0055 3.2, rule 8, #3028).

    ``data.moved: true`` says so. A record ``pyrite kb meta`` wrote before the
    marker existed has only its author and its kind: ``verification``, or
    ``work_log`` with no ``verdict``. The note is not asked: a restated
    record's is another. Whatever counts checks leaves these records out."""
    if is_marked_moved(record):
        return True
    if record.get("author") != MOVE_AUTHOR:
        return False
    kind = record.get("kind")
    return kind == "verification" or (kind == "work_log" and record.get("verdict") is None)


def restore_hints(data: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """``move``'s own hints in a record's ``data.restore``, or None when what
    stands there is not a list of them (#3035).

    An item is a hint only if its ``key`` and its ``text`` are both text, and
    ``move`` never writes any other item, nor an empty list. So a ``restore``
    with anything else in it is somebody's value: a mapping in flow style had
    a sub-key of that name, or another tool wrote it. The one place that says
    which: what names such a value and what restates a record both ask here."""
    restore = data.get(RESTORE)
    if not isinstance(restore, list) or not restore:
        return None
    for item in restore:
        if not isinstance(item, Mapping):
            return None
        if not isinstance(item.get("key"), str) or not isinstance(item.get("text"), str):
            return None
    return restore


def _taken_under_a_reserved_name(record: Mapping[str, Any], name: str) -> set[str]:
    """The reserved names under which this record, one ``move`` wrote about the
    mapping ``name`` before they were refused, shows that it holds a value of
    the file (:func:`held_back`).

    ``move`` wrote a hint for each key it took, but none for a mapping in flow
    style. There the user's value stands in the place of the record's own key,
    and shows only where it is not what ``move`` itself writes there."""
    data = record.get("data") or {}
    if record.get("author") != MOVE_AUTHOR or record.get("target") != f"field:{name}":
        return set()
    hints = restore_hints(data)
    taken = {h["key"] for h in hints or ()} & set(RESERVED_SUB_KEYS)
    if data.get(SOURCE_KEY) != name:
        taken.add(SOURCE_KEY)
    if RESTORE in data and hints is None:
        taken.add(RESTORE)
    if data.get(MOVED, True) is not True:
        taken.add(MOVED)
    return taken


def held_back(
    fields: Mapping[str, Any], spec: MetaSpec, records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The values the ledger shows an earlier ``move`` took out of the file
    under a name that is reserved now, that the file still lacks: ``{"record",
    "field", "reason": "reserved_name"}`` each, by path (#3029).

    Not a promise about each such value: for a mapping written in flow style
    the record may not show it, and only the entry file's git history does
    (ADR-0055 3.2, rule 9; #3035).

    Such a declaration is refused, so nothing reads the value and ``inline``
    does not write it back; without this no answer would mention it.
    Asked only while ``kb.yaml`` still makes the refused declaration, of every
    record after the boundary, history included, the last that holds a value
    named. A record whose ``source_key`` was overwritten names a field that is
    not its own, so its other declared sub-keys are unread too, and named."""
    found: dict[str, str] = {}
    for name, refused in spec.refused_reserved.items():
        mapping = fields.get(name)
        if not isinstance(mapping, Mapping):
            continue
        for record in after_boundary(records):
            taken = _taken_under_a_reserved_name(record, name)
            subs = taken & set(refused)
            if SOURCE_KEY in subs:
                subs |= set(spec.map_subkeys.get(name, ())) & set(record.get("data") or {})
            found.update({f"{name}.{s}": record["id"] for s in subs if s not in mapping})
    return [
        {"record": rid, "field": path, "reason": "reserved_name"}
        for path, rid in sorted(found.items())
    ]


def is_inlined_marker(record: Mapping[str, Any]) -> bool:
    return record.get("kind") == "work_log" and record.get("verdict") == INLINED


def inlined_ids(records: list[dict[str, Any]]) -> dict[str, str]:
    """``{record id: id of the first inline record that names it}`` for every
    record named by an ``inlined`` record later in line order (#2571).

    ``data.inlined`` is a list of record ids (ADR-0055 3.2): the records an
    inline wrote back. Anything else in the list (an object, a number) is
    ignored. A partial inline does not name sub-keys: it names the whole
    record and restates the sub-keys it left in a new record whose
    ``supersedes`` names the old one (:func:`superseded_ids`)."""
    out: dict[str, str] = {}
    seen: set[str] = set()
    for record in records:
        if is_inlined_marker(record):
            named = (record.get("data") or {}).get("inlined")
            for rid in named if isinstance(named, list) else ():
                if isinstance(rid, str) and rid in seen:
                    out.setdefault(rid, record["id"])
        seen.add(record["id"])
    return out


def superseded_ids(records: list[dict[str, Any]]) -> dict[str, str]:
    """``{record id: id of a later record whose supersedes names it}``.

    ADR-0055 3.2: a correction is a new record whose ``supersedes`` names the
    old one. The old record is history from then on: it attaches to nothing,
    gives no value and is never stale. Line order decides "later", as for
    ``inlined``; a record cannot supersede itself."""
    out: dict[str, str] = {}
    seen: set[str] = set()
    for record in records:
        old = record.get("supersedes")
        if isinstance(old, str) and old in seen and old != record["id"]:
            out.setdefault(old, record["id"])
        seen.add(record["id"])
    return out


def _brief(record: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    out = {"id": record["id"], "kind": record["kind"], "target": record["target"]}
    if is_marked_moved(record):
        out[MOVED] = True
    out.update(extra)
    return out


def empty_meta(ledger: Mapping[str, Any]) -> dict[str, Any]:
    """The shape of ``kb_meta`` with nothing in it."""
    return {
        "ledger": dict(ledger),
        "fields": {},
        "unknown": [],
        "records": [],
        "stale": [],
        "orphaned": [],
        "duplicates": [],
        "both": [],
        "skipped": [],
    }


def gives(mapping: Mapping[str, Any], sub: str) -> bool:
    """Whether the file carries ``sub``: the key present, a null included. A
    null is the file's own value (not verified, or cleared), so the file wins
    and a record for it is reported under ``both`` (ADR-0055 3.5, 3a.6;
    maintainer decision on #2620, 2026-12-19)."""
    return sub in mapping


def unknown_paths(fields: Mapping[str, Any], spec: MetaSpec) -> list[str]:
    """The declared split sub-keys the file does not carry (each a path)."""
    out: list[str] = []
    for name, subs in spec.item_subkeys.items():
        value = fields.get(name)
        if isinstance(value, list):
            for i, item in enumerate(value):
                if isinstance(item, Mapping):
                    out += [f"{name}[{i}].{s}" for s in subs if not gives(item, s)]
    for name, subs in spec.map_subkeys.items():
        value = fields.get(name)
        if isinstance(value, Mapping):
            out += [f"{name}.{s}" for s in subs if not gives(value, s)]
    return out


def rebuild(
    fields: Mapping[str, Any],
    body: str,
    spec: MetaSpec,
    records: list[dict[str, Any]],
    *,
    ledger: Mapping[str, Any],
    skipped: list[dict[str, Any]] | None = None,
    attachments: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The entry's rebuilt meta: the ``kb_meta`` of its read.

    ``attachments``, when given, is filled with what each record that gives
    a value gave: ``{record id: {"field": f}}`` for a whole-field record,
    ``{"field": f, "index": i, "subs": [...]}`` for an item record and
    ``{"field": f, "subs": [...]}`` for a mapping record (the sub-keys it
    supplied, not those the file overrides). It is not part of ``kb_meta``:
    ``pyrite kb meta inline`` (#2571) uses it to name the records it writes
    back.

    ``fields`` is the file's frontmatter, every spelling folded to its
    canonical key (``written_fields``); ``records`` the ledger's records, in
    line order, all of them (the boundary is applied here). ``ledger`` says
    which file was read, or why none was. The rules (ADR-0055 3.2, 3a.4, 3a.6):

    - a record named in ``data.inlined`` by a later ``work_log`` record with
      ``verdict: "inlined"`` was written back into the file by ``pyrite kb
      meta inline`` (#2571): it is history (``inlined_by`` names the inline
      record), attaches to nothing, gives no value, is never under ``both``.
      ``data.inlined`` holds plain record ids; any other entry is ignored;
    - a record named by a later record's ``supersedes`` is history
      (``superseded_by`` names that record): attaches to nothing, gives no
      value, is never stale (ADR-0055 3.2, a correction). ``pyrite kb meta
      move`` restates an item's moved sub-keys this way when a later move
      changes the item's hash, and ``inline --field`` restates the sub-keys
      it left;
    - a record whose ``data.source_key`` names a field declared meta whole,
      with no ``value_hash``, is history that rebuilds it: its ``data.value``
      is the next item of the rebuilt list, or, with ``data.shape: "value"``,
      the field's whole value, replacing what the lines before it rebuilt
      (#2571; a writer uses it only for a value that is not a list, and
      writes a list one record per item, ADR-0055 3.2); an item after a whole value that is not a list is history and
      changes nothing. Where the file carries the field, the file's value is
      the field's, the field is named under ``both``, and a record with a
      value is listed as ``history`` with ``overridden`` naming the field;
    - a record whose ``data.source_key`` names a field with declared item
      sub-keys, with ``value_hash`` and the item's key, attaches to the one
      item with that key and that hash; its ``data`` gives that item's
      declared sub-keys, a later line winning. No hash: history. Key matched,
      hash another: ``stale``. No item with the key: ``orphaned``. Two items equal in key
      and hash: ``duplicates``, attached to neither. A sub-key the file item
      carries, null included, is the file's, and named under ``both``; the
      record is then listed under ``records`` with status ``history`` and
      those paths as ``overridden`` (maintainer, 2026-12-19: it reads as
      history, never current), its other sub-keys still attaching;
    - a record about a declared mapping sub-key attaches when its
      ``value_hash`` is the mapping's;
    - a record whose ``data.source_key`` names a field this type does not
      declare is ``history``: a declaration taken back reads none of its values;
    - every other record after the boundary is about the entry or a field:
      ``current`` when its ``value_hash`` is the content's (the entry's
      content hash, or the field's hash), ``stale`` when it differs, and
      ``history`` when it has none (never presented as a verdict). Only a
      ``review``, ``verification`` or ``challenge`` with ``target: entry``
      is judged against the entry; any other entry-level kind, and any
      record anchored to a block, a heading or a quote, is ``history``.
    """
    out = empty_meta(ledger)
    out["skipped"] = list(skipped or [])
    rebuilt_items: dict[str, list[dict[str, Any]]] = {}
    rebuilt_maps: dict[str, dict[str, Any]] = {}
    whole_values: dict[str, Any] = {}
    both: list[str] = []
    retired = inlined_ids(after_boundary(records))
    superseded = superseded_ids(after_boundary(records))

    # Index the file's items once: field -> [(key, hash)].
    item_index: dict[str, list[tuple[str | None, str | None]]] = {}
    for name in spec.item_subkeys:
        value = fields.get(name)
        if isinstance(value, list):
            item_index[name] = [
                (item_key(name, item), _safe(item_hash, name, item)) for item in value
            ]
            rebuilt_items[name] = [{} for _ in value]
    content_hash: str | None = None

    for record in after_boundary(records):
        raw_data = record.get("data")
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        if record["id"] in retired:
            out["records"].append(_summary(record, "history", inlined_by=retired[record["id"]]))
            continue
        if record["id"] in superseded:
            out["records"].append(
                _summary(record, "history", superseded_by=superseded[record["id"]])
            )
            continue
        source_key = data.get("source_key")
        has_hash = isinstance(record.get("value_hash"), str)
        if isinstance(source_key, str) and source_key in spec.whole and not has_hash:
            if source_key in fields:
                if source_key not in both:
                    both.append(source_key)
                if "value" in data:
                    # The file wins: the record reads as history, as an
                    # overridden sub-key's record does (maintainer, 2026-12-19).
                    out["records"].append(_summary(record, "history", overridden=[source_key]))
                else:
                    out["records"].append(_summary(record, "history"))
            elif "value" in data:
                if data.get("shape") == SHAPE_VALUE:
                    whole_values[source_key] = data["value"]
                elif source_key in whole_values and not isinstance(whole_values[source_key], list):
                    # An item after a whole value that is not a list: nothing
                    # to append to, and the value is not thrown away for it.
                    out["records"].append(_summary(record, "history"))
                    continue
                else:
                    whole_values.setdefault(source_key, []).append(data["value"])
                if attachments is not None:
                    attachments[record["id"]] = {"field": source_key}
            else:
                out["records"].append(_summary(record, "history"))
            continue
        if isinstance(source_key, str) and source_key in spec.item_subkeys:
            if not has_hash:
                out["records"].append(_summary(record, "history"))
                continue
            key = record_key(source_key, record)
            items = item_index.get(source_key, [])
            if key is None:
                out["skipped"].append({"record": record["id"], "reason": "no record key"})
                continue
            with_key = [i for i, (k, _) in enumerate(items) if k == key]
            if not with_key:
                out["orphaned"].append(_brief(record, field=source_key, key=key))
                continue
            hits = [i for i in with_key if items[i][1] == record["value_hash"]]
            if not hits:
                out["stale"].append(_brief(record, field=source_key, key=key))
                continue
            if len(hits) > 1:
                dup = next(
                    (d for d in out["duplicates"] if d["field"] == source_key and d["key"] == key),
                    None,
                )
                if dup is None:
                    out["duplicates"].append(
                        {"field": source_key, "key": key, "records": [record["id"]]}
                    )
                else:
                    dup["records"].append(record["id"])
                continue
            index = hits[0]
            file_item = fields[source_key][index]
            overridden: list[str] = []
            for sub in spec.item_subkeys[source_key]:
                if sub not in data:
                    continue
                if isinstance(file_item, Mapping) and gives(file_item, sub):
                    path = f"{source_key}[{index}].{sub}"
                    overridden.append(path)
                    if path not in both:
                        both.append(path)
                    continue
                rebuilt_items[source_key][index][sub] = data[sub]
                if attachments is not None:
                    attachments.setdefault(
                        record["id"], {"field": source_key, "index": index, "subs": []}
                    )["subs"].append(sub)
            if overridden:
                out["records"].append(_summary(record, "history", overridden=overridden))
            continue
        if isinstance(source_key, str) and source_key in spec.map_subkeys:
            mapping = fields.get(source_key)
            if not has_hash:
                out["records"].append(_summary(record, "history"))
                continue
            if not isinstance(mapping, Mapping) or record["value_hash"] != _safe(
                field_hash, source_key, mapping
            ):
                out["stale"].append(_brief(record, field=source_key))
                continue
            map_overridden: list[str] = []
            for sub in spec.map_subkeys[source_key]:
                if sub not in data:
                    continue
                if gives(mapping, sub):
                    path = f"{source_key}.{sub}"
                    map_overridden.append(path)
                    if path not in both:
                        both.append(path)
                    continue
                rebuilt_maps.setdefault(source_key, {})[sub] = data[sub]
                if attachments is not None:
                    attachments.setdefault(record["id"], {"field": source_key, "subs": []})[
                        "subs"
                    ].append(sub)
            if map_overridden:
                out["records"].append(_summary(record, "history", overridden=map_overridden))
            continue
        if isinstance(source_key, str):
            # Names a field this type does not declare (a declaration taken
            # back): its values are not read, and it is shown as history.
            out["records"].append(_summary(record, "history"))
            continue
        # About the entry, or a field as a whole.
        target = record["target"]
        judges = target.startswith("field:") or (
            target == "entry" and record["kind"] in JUDGING_KINDS
        )
        if not has_hash or not judges:
            # A record without a hash is history; so is an entry-level
            # work_log, comment or sweep, hash or not: it records what
            # happened, never a current verdict (3a.4, "Entry-level records").
            # So is one anchored to a block, a heading or a quote: the format
            # defines no hash for those values yet, and the entry's content
            # hash is not theirs (current or stale against it would be a
            # verdict on content the record never judged).
            out["records"].append(_summary(record, "history"))
            continue
        if target.startswith("field:"):
            name = target[len("field:") :]
            current = name in fields and _safe(field_hash, name, fields[name])
        else:
            if content_hash is None:
                content_hash = _safe(entry_content_hash, fields, body) or ""
            current = content_hash
        if current and current == record["value_hash"]:
            out["records"].append(_summary(record, "current"))
        else:
            out["stale"].append(_brief(record))

    for name, value in whole_values.items():
        out["fields"][name] = value
    for name, attached in rebuilt_items.items():
        if any(attached):
            out["fields"][name] = attached
    for name, mapped in rebuilt_maps.items():
        out["fields"][name] = mapped
    out["both"] = both
    out["unknown"] = [
        path for path in unknown_paths(fields, spec) if not _rebuilt_at(out["fields"], path)
    ]
    out["skipped"] += [
        row
        for row in held_back(fields, spec, records)
        if not _rebuilt_at(out["fields"], row["field"])
    ]
    return out


_PATH = re.compile(r"^(?P<field>[^.\[]+)(?:\[(?P<index>\d+)\])?\.(?P<sub>.+)$")


def _rebuilt_at(rebuilt: Mapping[str, Any], path: str) -> bool:
    match = _PATH.match(path)
    if match is None:
        return False
    value = rebuilt.get(match["field"])
    if match["index"] is not None:
        if not isinstance(value, list):
            return False
        index = int(match["index"])
        return index < len(value) and match["sub"] in value[index]
    return isinstance(value, Mapping) and match["sub"] in value


# --- `.kb/meta/` on disk (read only) -------------------------------------------------

#: The ``meta_format_version`` values this Pyrite reads (ADR-0055 3a.10).
#: Absent means 1. Any other value, ``"1"``, ``1.0`` and ``true`` included, is
#: unknown: content is read as usual, meta is not.
META_FORMAT_VERSIONS: tuple[int, ...] = (1,)


def meta_format_known(kb_schema: Any) -> bool:
    value = getattr(kb_schema, "meta_format_version", None)
    if value is None:
        return True
    return isinstance(value, int) and not isinstance(value, bool) and value in META_FORMAT_VERSIONS


def ledger_dir(kb_root: Path) -> Path:
    return kb_root.joinpath(*META_DIR)


def open_ledger(kb_root: Path, name: str) -> tuple[str, str | None]:
    """``("read", text)``, ``("absent", None)`` or ``("unreadable", None)``
    for the ledger ``name``, looked up by its name: one open, never a listing
    of ``.kb/meta/``. Read through ``KBFiles`` (principle 7, ADR-0052): only
    where it resolves inside ``.kb/meta/`` of this KB, never through a link
    out or a file with another hard link, since its records reach a network
    caller under ``kb_meta``. Unreadable: it cannot be read that way, or is
    not UTF-8. A case-insensitive disk opens a file named in another case
    by this name; :func:`named_exactly` tells the two apart."""
    from ..utils.kb_files import KBFileOutsideRootError, KBFiles

    try:
        data = KBFiles(kb_root).read_bytes(Path(*META_DIR, name), within="/".join(META_DIR))
    except (FileNotFoundError, NotADirectoryError):
        return "absent", None
    except (OSError, KBFileOutsideRootError):
        return "unreadable", None
    if data is None:
        return "absent", None
    try:
        return "read", data.decode("utf-8")
    except UnicodeDecodeError:
        return "unreadable", None


def read_ledger(kb_root: Path, name: str) -> str | None:
    """The text of the ledger ``name`` (:func:`open_ledger`), None when it is
    absent or unreadable."""
    return open_ledger(kb_root, name)[1]


def named_exactly(kb_root: Path, name: str) -> bool:
    """Whether the ledger file that ``name`` opened is named ``name`` on disk,
    in this case: a file named in another case is not this id's ledger, on
    every disk alike. Asked only after ``name`` opened.

    No listing on a case-sensitive disk: the same name with its suffix in
    upper case (``.JSONL``) is looked up. Absent, or another file, means the
    disk tells case apart, so the open found ``name`` itself. The same file
    means a case-insensitive disk (the macOS default), and only then are the
    names as stored consulted: :func:`names_as_stored`, one listing of
    ``.kb/meta/`` reused until that directory changes, never one per read."""
    directory = ledger_dir(kb_root)
    variant = name[: -len(LEDGER_SUFFIX)] + LEDGER_SUFFIX.upper()
    try:
        other = os.stat(directory / variant)
        this = os.stat(directory / name)
    except OSError:
        return True
    if not os.path.samestat(this, other):
        return True
    names = names_as_stored(directory)
    return names is not None and name in names


#: A directory changed this recently may change again within its mtime's
#: granularity (a second on HFS+ and FAT), unseen by its stat: its listing is
#: not kept (git's "racily clean" rule).
_RACY_NS = 2_000_000_000
_LISTINGS_KEPT = 256
_listings: dict[str, tuple[tuple[int, int, int], frozenset[str]]] = {}
_listings_lock = threading.Lock()


def names_as_stored(directory: Path) -> frozenset[str] | None:
    """The names in ``directory`` as the disk stores them, or None when it
    cannot be listed. One listing per directory while its ``(device, inode,
    mtime)`` is unchanged: adding, removing or renaming a file in it moves its
    mtime, so a kept listing is the current one. A directory whose mtime is
    within ``_RACY_NS`` of now is listed again each time (its listing is not
    kept), since a change in the same clock tick would not move the mtime."""
    try:
        before = os.stat(directory)
    except OSError:
        return None
    stamp = (before.st_dev, before.st_ino, before.st_mtime_ns)
    key = str(directory)
    with _listings_lock:
        kept = _listings.get(key)
    if kept is not None and kept[0] == stamp:
        return kept[1]
    try:
        names = frozenset(os.listdir(directory))
    except OSError:
        return None
    if time.time_ns() - before.st_mtime_ns > _RACY_NS:
        with _listings_lock:
            if len(_listings) >= _LISTINGS_KEPT:
                _listings.clear()
            _listings[key] = (stamp, names)
    return names


def ledger_state(kb_root: Path, name: str) -> str:
    """What the ledger ``name`` is on disk, as a short text that changes when
    its file does: ``absent`` (no file of that exact name, on every disk
    alike: :func:`named_exactly`), or its stat (mtime, size, inode, links, and
    whether the name is a link), its mode and ctime (a ``chmod`` that makes it
    unreadable, or readable again, moves only those), and whether ``.kb`` or
    ``.kb/meta`` is a link (a directory moved out of the KB and linked back
    keeps every inode and mtime, and the read refuses it; #2571, #2620's last
    read, nit 2). A stat, never a read: the index compares it with the one it
    stored to know whether a row's meta must be derived again
    (``IndexManager``, #2569), as it compares an entry file's stat."""
    directory = ledger_dir(kb_root)
    path = directory / name
    try:
        st = os.stat(path)
        link = os.path.islink(path)
        dir_links = 2 * int(os.path.islink(directory.parent)) + int(os.path.islink(directory))
    except OSError:
        return "absent"
    if not named_exactly(kb_root, name):
        return "absent"
    return (
        f"{st.st_mtime_ns}:{st.st_size}:{st.st_ino}:{st.st_nlink}:{int(link)}"
        f":{st.st_mode:o}:{st.st_ctime_ns}:{dir_links}"
    )


def meta_inputs(kb_root: Path, kb_schema: Any, entry_id: str, candidates: Iterable[str]) -> str:
    """Everything outside the entry's own file that its rebuilt meta, and so
    the index's meta-derived columns, are computed from: whether the layout
    version is one this Pyrite reads, the live ids that share its ledger by
    case, and its ledger's stat (:func:`ledger_state`). Equal texts mean an
    unchanged entry file rebuilds to the same meta. ``kb_schema`` is a schema
    that opted the entry's type in (the caller checks).

    ``candidates`` are ids that may share the ledger (a pass's
    :class:`LiveIds`, or the index's ``entry_ids_folding_like``, which holds
    the entry itself); they are filtered here by :func:`sharing_ids`, the
    read's own filter, so the index pass and a service write store the same
    text for the same inputs (#2571, #2620's last read, nit 1)."""
    if not meta_format_known(kb_schema):
        return "v1|format:unknown"
    others = sharing_ids(entry_id, candidates)
    if others:
        return "v1|shared:" + json.dumps(others, ensure_ascii=False)
    return "v1|ledger:" + ledger_state(kb_root, ledger_name(entry_id))


def ledger_path(entry_id: str) -> str:
    """``entry_id``'s ledger as a KB-relative POSIX path (``.kb/meta/<name>``):
    the name a report or a commit gives it. A name, never an open."""
    return "/".join((*META_DIR, ledger_name(entry_id)))


def ledger_names_in(kb_root: Path) -> list[str] | None:
    """The file names directly under ``.kb/meta/``, or None when there is no
    such directory inside the KB (absent, not a directory, or a link that
    leaves the KB root: principle 7, nothing outside the KB is read)."""
    directory = ledger_dir(kb_root)
    try:
        resolved = directory.resolve(strict=True)
        root = kb_root.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(root) or not resolved.is_dir():
        return None
    try:
        return sorted(os.listdir(resolved))
    except OSError:
        return None


def file_meta_fields(entry: Any) -> dict[str, Any]:
    """The entry file's frontmatter as the rebuild reads it: every key as
    written, then each field at its canonical name, whatever spelling the
    file uses (``metadata.k``, an alias: ADR-0055 3a.5)."""
    from .field_aliases import written_fields

    source = getattr(entry, "_source_frontmatter", None)
    raw = dict(source) if isinstance(source, Mapping) else {}
    raw.update(written_fields(raw, type(entry), entry.entry_type))
    return raw


def kb_meta_health(
    kb_name: str, kb_root: Path, kb_schema: Any, entries: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """What ``index health`` says about ``.kb/meta/`` for one KB (#2569): a
    list of rows, each ``{"kb", "finding", ...}``, empty when there is
    nothing to say. A pure report: no row changes the health status or the
    exit code. ``entries`` is ``{id: loaded entry}``, the live entries.

    On a KB that has not opted in, the one thing said is that a
    ``.kb/meta/`` is there, unread (ADR-0055 3a.7). On one that has: the list
    in effect per type and the defaults it leaves out; an unknown
    ``meta_format_version``; names under ``.kb/meta/`` that are not ledger
    names; live ids whose ledger names fold equal; ledgers with no entry;
    and per entry, the records that are stale, orphaned, duplicated, or
    beside a value the file also carries, and lines skipped."""
    names = ledger_names_in(kb_root)
    present = [n for n in names or () if not n.startswith(".")]
    rows: list[dict[str, Any]] = []
    if not opted_in_at_all(kb_schema):
        if names is not None:
            rows.append(
                {
                    "kb": kb_name,
                    "finding": "not_opted_in",
                    "files": len(present),
                    "message": ".kb/meta/ is present, but this KB declares no meta_fields, so "
                    "Pyrite does not read it (add `meta_fields: defaults` to kb.yaml to opt in)",
                }
            )
        return rows
    types = sorted({getattr(e, "entry_type", "") for e in entries.values()} - {""})
    summary = meta_fields_summary(kb_schema, types)
    if summary:
        rows.append({"kb": kb_name, "finding": "meta_fields", "types": summary})
    if not meta_format_known(kb_schema):
        rows.append(
            {
                "kb": kb_name,
                "finding": "unknown_meta_format_version",
                "meta_format_version": kb_schema.meta_format_version,
                "message": "meta_format_version is not one this Pyrite reads (it reads 1): "
                "content is read as usual, and no meta is read or written",
            }
        )
        return rows
    by_key: dict[str, list[str]] = {}
    for entry_id in entries:
        by_key.setdefault(ledger_key(entry_id), []).append(entry_id)
    shared = {k: sorted(ids) for k, ids in by_key.items() if len(ids) > 1}
    for ids in sorted(shared.values()):
        rows.append({"kb": kb_name, "finding": "ids_share_a_ledger_by_case", "ids": ids})
    if names is None:
        return rows
    by_name = {ledger_name(entry_id): entry_id for entry_id in entries}
    shared_keys = set(shared)
    for name in present:
        read = read_ledger_name(name)
        if read.kind == "refused":
            rows.append({"kb": kb_name, "finding": "not_a_ledger_name", "name": name})
            continue
        owner = by_name.get(name)
        if owner is None:
            last = _last_record(kb_root, name)
            if last is None or not is_boundary(last):
                rows.append({"kb": kb_name, "finding": "ledger_without_entry", "name": name})
            continue
        if name.casefold() in shared_keys:
            continue
        entry = entries[owner]
        spec = declared_spec_for(kb_schema, entry.entry_type)
        if spec is None:
            continue
        text = read_ledger(kb_root, name)
        if text is None:
            rows.append({"kb": kb_name, "finding": "unreadable_ledger", "name": name})
            continue
        records, skipped = parse_ledger(text)
        if not spec.in_effect:  # not opted in: only what a refused name left there
            held = held_back(file_meta_fields(entry), spec, records)
            if held:
                rows.append({"kb": kb_name, "finding": "skipped", "id": owner, "items": held})
            continue
        rebuilt = rebuild(
            file_meta_fields(entry),
            entry.body or "",
            spec,
            records,
            ledger={"name": name, "read": True},
            skipped=skipped,
        )
        for finding in ("stale", "orphaned", "duplicates", "both", "skipped"):
            if rebuilt[finding]:
                rows.append(
                    {"kb": kb_name, "finding": finding, "id": owner, "items": rebuilt[finding]}
                )
    return rows


def _last_record(kb_root: Path, name: str) -> dict[str, Any] | None:
    text = read_ledger(kb_root, name)
    if text is None:
        return None
    records, _ = parse_ledger(text)
    return records[-1] if records else None


def read_kb_meta(
    kb_root: Path,
    kb_schema: Any,
    entry: Any,
    *,
    ids_folding_like: Callable[[str], Iterable[str]],
) -> dict[str, Any] | None:
    """``kb_meta`` for ``entry``: its ledger read and rebuilt under its type's
    declaration, or None when the type has not opted in (decision 29: the
    read is today's). Never writes. Never refuses: an absent ledger, an
    unknown layout version, a ledger shared by case or one that cannot be
    read gives an empty rebuild whose ``ledger`` says why, and every declared
    split sub-key the file lacks reads as ``unknown`` (3a.4).

    ``ids_folding_like(id)`` gives the live ids equal to ``id`` after case
    folding (the index's answer). "Shared by case" is decided from those live
    ids, never from the names on disk: on a case-insensitive disk two such
    ids can only ever have one ledger file (3.2)."""
    spec = meta_spec_for(kb_schema, entry.entry_type)
    if spec is None:
        return None
    fields = file_meta_fields(entry)
    body = entry.body or ""
    name = ledger_name(entry.id)

    def empty(**why: Any) -> dict[str, Any]:
        return rebuild(fields, body, spec, [], ledger={"name": name, "read": False, **why})

    if not meta_format_known(kb_schema):
        return empty(
            reason="unknown_meta_format_version",
            meta_format_version=kb_schema.meta_format_version,
        )
    sharing = sharing_ids(entry.id, ids_folding_like(entry.id))
    if sharing:
        return empty(reason="shared_by_case", **{"with": sharing})
    # Looked up by its name, never by listing `.kb/meta/` on every read. A
    # case-insensitive open of a file named in another case is not this
    # entry's ledger, on one disk as on another (`named_exactly`).
    state, text = open_ledger(kb_root, name)
    if state == "read" and not named_exactly(kb_root, name):
        state, text = "absent", None
    if text is None:
        return empty(reason=state)
    records, skipped = parse_ledger(text)
    return rebuild(
        fields, body, spec, records, ledger={"name": name, "read": True}, skipped=skipped
    )


def verified_column(source: Mapping[str, Any]) -> int | None:
    """The index's source ``verified`` column for one stored source: NULL
    (unknown) when the source carries ``verified: None`` -- a KB that declares
    ``sources[].verified`` split and has no value for it (3a.4, #2569) --
    else 1 or 0 as before."""
    if "verified" in source and source["verified"] is None:
        return None
    return 1 if source.get("verified") else 0
