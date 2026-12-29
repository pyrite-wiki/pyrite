"""The one writer under ``.kb/meta/``: append records to an entry's ledger (#2571).

ADR-0055 3.2 makes a ledger an append-only JSON Lines file per entry,
``.kb/meta/<encoded-id>.jsonl``. Every Pyrite writer of a meta record goes
through :func:`append_records`: the conversion (``pyrite kb meta move`` and
``inline``, #2571), and after it Pyrite's own writers (#2570) and the stale
records of a whole-field update (#2591). Nothing else in Pyrite opens a file
under ``.kb/meta/`` for writing; ``tests/test_meta_append.py`` reads the
source tree for any other writer and fails on one.

**What one call does.** It refuses, writing nothing, when the KB's
``meta_format_version`` is not one this Pyrite reads (3a.10), when another
live id shares the entry's ledger by case (3.2), or when a record is not an
envelope this format allows (:func:`check_record`). Otherwise it fills each
record's ``id`` and ``ts`` where the caller left them out, and appends every
record, one compact UTF-8 JSON object per line, in one ``write``.

**Crash-safe, never a rewrite.** The ledger is opened beneath the KB root
without following a link (``KBFiles.folder``: a ``.kb`` or ``meta`` folder
swapped for a link out of the KB is refused), ``O_APPEND | O_NOFOLLOW``,
and must be a regular file with one name. Under an exclusive ``flock`` on
that descriptor (no lock file: ADR-0055 3.8 keeps temporary and lock files
out of ``.kb/meta/``), a file whose last byte is not a newline (a line torn
by an earlier crash) gets one first, so a new record is never glued to a
torn line; then the lines are written and ``fsync``ed, and the folder too
when the file was new. Bytes already in the ledger are never rewritten or
truncated. A crash during the write leaves at most one torn last line, which
a reader skips and reports (``parse_ledger``) and the next append closes.

**A rename** (4.3) is :func:`copy_ledger`, the move of the entry's file, then
:func:`drop_ledger`: cut short anywhere, every record is under one id or both.
**A delete** appends :func:`deleted_record`.
"""

from __future__ import annotations

import datetime as _dt
import errno
import json
import os
import re
import secrets
import stat
from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from ..exceptions import ValidationError
from ..schema.meta_ledger import (
    JUDGING_KINDS,
    META_DIR,
    REQUIRED_KEYS,
    after_boundary,
    ledger_name,
    meta_format_known,
    open_ledger,
    parse_ledger,
    sharing_ids,
)

try:  # POSIX; elsewhere the append is unlocked (one writer per process)
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

#: The envelope's optional keys (ADR-0055 3.2). Any other top-level key is
#: refused: a reader would not know it, and ``data`` is where a writer's own
#: keys go.
OPTIONAL_KEYS = (
    "quote",
    "value_hash",
    "anchored_excerpt",
    "source_ref",
    "scope",
    "verdict",
    "resolved",
    "supersedes",
    "data",
)
_KINDS = frozenset(
    {
        "verification",
        "sweep",
        "challenge",
        "work_log",
        "pass_log",
        "review",
        "absorption",
        "comment",
    }
)
_TARGET_PREFIXES = ("field:", "block:^", "heading:")
_VALUE_HASH = re.compile(r"sha256:[0-9a-f]{64}")


class MetaWriteRefusedError(ValidationError):
    """Nothing was appended: the KB's layout, the ledger or a record does not
    allow it. ``reason`` is a short class (``unknown_meta_format_version``,
    ``shared_by_case``, ``bad_record``, ``not_a_ledger_file``)."""

    def __init__(self, message: str, reason: str, *, suggestion: str | None = None):
        super().__init__(message, suggestion=suggestion)
        self.reason = reason


def now_ts() -> str:
    """UTC now, RFC 3339 to the second: ``2026-12-19T10:00:00Z``."""
    return _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_record_id() -> str:
    """A fresh record id: ``r-`` and 24 random hex digits."""
    return "r-" + secrets.token_hex(12)


def check_record(record: Mapping[str, Any]) -> str | None:
    """Why ``record`` is not an envelope a writer may append, or None.

    ADR-0055 3.2: the six required keys are strings, ``target`` is ``entry``,
    ``quote``, ``field:<name>``, ``block:^<id>`` or ``heading:<slug>``;
    ``value_hash`` (``sha256:`` and 64 lowercase hex digits) is required on a
    record about a field, on one that names an item's key (``source_ref`` or
    ``data.item_id``) and on a ``review``, ``verification`` or ``challenge``
    of the entry; ``data`` is an object; no other top-level key. The one
    record without a hash that holds ``data.value`` is a whole-field record:
    ``target: entry``, a kind that does not judge, ``data.source_key`` a
    string (3.2, "Records that make up a whole field")."""
    if not isinstance(record, Mapping):
        return "a record is a JSON object"
    for key in REQUIRED_KEYS:
        if not isinstance(record.get(key), str):
            return f"`{key}` is required and must be a string"
    extra = sorted(set(record) - set(REQUIRED_KEYS) - set(OPTIONAL_KEYS))
    if extra:
        return f"not an envelope key: {', '.join(extra)} (a writer's own keys go in `data`)"
    if record["kind"] not in _KINDS:
        return f"`kind` {record['kind']!r} is not one of {', '.join(sorted(_KINDS))}"
    target = record["target"]
    if target not in ("entry", "quote") and not (
        target.startswith(_TARGET_PREFIXES) and len(target) > len("field:")
    ):
        return (
            f"`target` {target!r} is not entry, quote, field:<name>, block:^<id> or heading:<slug>"
        )
    data = record.get("data")
    if data is not None and not isinstance(data, Mapping):
        return "`data` must be an object"
    has_hash = isinstance(record.get("value_hash"), str)
    if "value_hash" in record and not has_hash:
        return "`value_hash` must be a string"
    if has_hash and not _VALUE_HASH.fullmatch(record["value_hash"]):
        return "`value_hash` must be `sha256:` and 64 lowercase hex digits"
    names_item = "source_ref" in record or (isinstance(data, Mapping) and "item_id" in data)
    whole_field = (
        isinstance(data, Mapping)
        and "value" in data
        and isinstance(data.get("source_key"), str)
        and target == "entry"
        and record["kind"] not in JUDGING_KINDS
        and not names_item
    )
    if not has_hash and not whole_field:
        if target.startswith("field:") or names_item:
            return "a record about a field or an item carries `value_hash` (ADR-0055 3.2)"
        if target == "entry" and record["kind"] in JUDGING_KINDS:
            return (
                f"a `{record['kind']}` of the entry carries `value_hash`, the entry's "
                "content hash (ADR-0055 3.2)"
            )
    try:
        json.dumps(record, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return "not JSON: a value is not a JSON string, number, boolean, null, list or object"
    return None


def _line(record: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8")


def append_records(
    kb_root: Path,
    kb_schema: Any,
    entry_id: str,
    records: Iterable[Mapping[str, Any]],
    *,
    live_ids: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Append ``records`` to ``entry_id``'s ledger, in order, in one write.

    Returns the records as written (``id`` and ``ts`` filled where absent).
    ``live_ids``: the KB's live ids that may share the ledger by case (the
    index's ``entry_ids_folding_like``, or every id the caller has, those of
    files that do not load included: ``KBRepository.ids_file_may_hold``); any
    whose ledger name folds equal to this one's refuses the append. Raises
    :class:`MetaWriteRefusedError` and writes nothing on a refusal; an
    ``OSError`` from the disk propagates. An empty ``records`` writes nothing
    and makes no file."""
    if not meta_format_known(kb_schema):
        raise MetaWriteRefusedError(
            f"meta_format_version {getattr(kb_schema, 'meta_format_version', None)!r} is not "
            "one this Pyrite writes (it writes 1): no meta is written",
            "unknown_meta_format_version",
        )
    others = sharing_ids(entry_id, live_ids)
    if others:
        raise MetaWriteRefusedError(
            f"'{entry_id}' shares a ledger by letter case with {', '.join(others)}: no meta "
            "is recorded for either (ADR-0055 3.2)",
            "shared_by_case",
            suggestion="Rename one of the ids so they differ by more than letter case",
        )
    written: list[dict[str, Any]] = []
    for given in records:
        record: dict[str, Any] = {"id": new_record_id(), "ts": now_ts(), **dict(given)}
        problem = check_record(record)
        if problem:
            raise MetaWriteRefusedError(f"not a record this format allows: {problem}", "bad_record")
        written.append(record)
    if not written:
        return written
    payload = b"".join(_line(r) for r in written)
    _append_bytes(kb_root, ledger_name(entry_id), payload)
    return written


def deleted_record(author: str, note: str) -> dict[str, Any]:
    """The deletion boundary (ADR-0055 3a.4): whoever has the id next reads
    none of the records before it."""
    said = {"author": author, "kind": "work_log", "target": "entry"}
    return {**said, "verdict": "deleted", "note": note}


def _held(kb_root: Path, entry_id: str) -> list[str]:
    """The lines of ``entry_id``'s ledger, a torn one included."""
    state, text = open_ledger(kb_root, ledger_name(entry_id))
    if state == "unreadable":
        raise MetaWriteRefusedError(
            f"the ledger of '{entry_id}' cannot be read as a file inside the KB",
            "not_a_ledger_file",
        )
    return [line for line in (text or "").split("\n") if line]


def _carry(kb_root: Path, old: list[str], new_id: str, new: list[str], *first: bytes) -> None:
    """Append to ``new_id``'s ledger, after ``first``, the lines it lacks. A
    line has its record's id in it, so an equal line is the same record."""
    there = set(new)
    lines = [f"{line}\n".encode() for line in old if line not in there]
    if first or lines:
        _append_bytes(kb_root, ledger_name(new_id), b"".join([*first, *lines]))


def copy_ledger(kb_root: Path, old_id: str, new_id: str) -> None:
    """Have ``new_id``'s ledger hold ``old_id``'s records too: the first step of
    a rename, before the entry's file moves. Repeated after a crash, it adds
    only what is not there yet. The ADR does not say what becomes of records
    already under the new id, of an entry that is gone: a boundary closes them
    first, as for a create (3a.4), so the renamed entry inherits none."""
    old, new = _held(kb_root, old_id), _held(kb_root, new_id)
    if not old and not new:
        return
    if old_id == new_id or sharing_ids(old_id, [new_id]):
        raise MetaWriteRefusedError(
            f"'{old_id}' and '{new_id}' share a ledger by letter case: it cannot be moved",
            "shared_by_case",
            suggestion="Rename to a third id first",
        )
    own = parse_ledger("\n".join(old))[0]
    others = [r for r in after_boundary(parse_ledger("\n".join(new))[0]) if r not in own]
    closing = {"id": new_record_id(), "ts": now_ts()}
    closing |= deleted_record("pyrite", "entry absent when re-created")
    _carry(kb_root, old, new_id, new, *([_line(closing)] if others else []))


def drop_ledger(kb_root: Path, entry_id: str, *, copied_to: str) -> None:
    """Remove ``entry_id``'s ledger: the last step of a rename. What was
    appended to it since the copy is copied first, under its lock; an append
    that waits for the lock is refused (``_append_bytes``), so none is lost."""
    if not _held(kb_root, entry_id):
        return
    with _folder(kb_root, ledger_name(entry_id)) as (folder, leaf):
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(folder._p(leaf), flags, **folder._at(leaf))
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            _carry(kb_root, _held(kb_root, entry_id), copied_to, _held(kb_root, copied_to))
            folder.unlink(leaf)
        finally:
            os.close(fd)
        folder.fsync()


#: How often an append re-tries a ledger that another writer made, or
#: removed, between this append's look and its open.
_OPEN_TRIES = 8


def _folder(kb_root: Path, name: str, **more: Any) -> AbstractContextManager[tuple[Any, str]]:
    """The one opening of ``.kb/meta/`` for a write, beneath the KB's root."""
    from ..utils.kb_files import KBFiles

    return KBFiles(kb_root).folder(Path(*META_DIR, name), named=True, ledger=True, **more)


def _append_bytes(kb_root: Path, name: str, payload: bytes) -> None:
    from ..utils.kb_files import KBFileOutsideRootError, KBFiles

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    # Read and write through one descriptor: the last byte checked is the
    # last byte of the file appended to, never of a name reopened meanwhile.
    flags = os.O_RDWR | os.O_APPEND | nofollow
    made: list[Path] = []  # the folders this call made (.kb, .kb/meta)
    try:
        with _folder(
            kb_root, name, create=True, on_create=lambda path, _kind: made.append(path)
        ) as (folder, leaf):
            # Never a non-exclusive O_CREAT: on macOS (APFS), when several
            # writers create one absent file through a folder descriptor at
            # once, every one but the winner gets ENOENT though the file now
            # exists (#2663; threads and processes alike). So an absent ledger
            # is made with O_EXCL; one made meanwhile (EEXIST) is opened as
            # it is, and one removed meanwhile (ENOENT) is made again. One
            # that keeps doing both raises the last error.
            create = folder.lstat(leaf) is None
            for attempt in range(_OPEN_TRIES):
                excl = os.O_CREAT | os.O_EXCL if create else 0
                try:
                    fd = os.open(folder._p(leaf), flags | excl, 0o666, **folder._at(leaf))
                    break
                except FileExistsError:
                    if attempt + 1 == _OPEN_TRIES:
                        raise
                    create = False  # another writer made it: append to what it made
                except FileNotFoundError:
                    if create or attempt + 1 == _OPEN_TRIES:
                        raise  # the folder itself is gone
                    create = True  # removed meanwhile: make it
                except OSError as e:
                    if e.errno == errno.ELOOP:
                        raise MetaWriteRefusedError(
                            f".kb/meta/{name} is a link: a ledger is written only as a file "
                            "inside the KB",
                            "not_a_ledger_file",
                        ) from e
                    raise
            created = create
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
                    raise MetaWriteRefusedError(
                        f".kb/meta/{name} is not a regular file with one name: nothing appended",
                        "not_a_ledger_file",
                    )
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    if not os.fstat(fd).st_nlink:
                        raise MetaWriteRefusedError(
                            f".kb/meta/{name} is gone: its entry has another id now",
                            "not_a_ledger_file",
                        )
                try:
                    size = os.fstat(fd).st_size
                    data = payload
                    if size and os.pread(fd, 1, size - 1) != b"\n":
                        data = b"\n" + payload
                    view = memoryview(data)
                    while view:
                        view = view[os.write(fd, view) :]
                    os.fsync(fd)
                finally:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
            if created:
                folder.fsync()
    except KBFileOutsideRootError as e:
        raise MetaWriteRefusedError(
            ".kb/meta/ does not lie inside the KB (a link on its path): nothing appended",
            "not_a_ledger_file",
        ) from e
    # A folder this call made is an entry in its parent: sync the parent too,
    # or after a crash the new folder (and the ledger in it) may be missing.
    # The parent is opened beneath the root by KBFiles, as the append's is.
    files = KBFiles(kb_root)
    for path in made:
        with files.folder(path, named=True) as (parent, _name):
            parent.fsync()
