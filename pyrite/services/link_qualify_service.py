"""Add the KB prefix to bare links that only one other KB holds (#2607).

A bare link means the host KB (ADR-0049 section 4). When the host does not hold
the target and exactly one other readable KB does, the link is red (Q2), and
the remedy is an explicit prefix. ``plan_qualify`` finds those links and computes each
file's new text; ``apply`` writes them and commits them as one commit.

No link rule lives here. What the index reads in a file is asked of the index's
own projection (``storage.index.links_read``); where a link is written, and how
a target is replaced, of ``utils.wikilinks``; which KB a prefix names, of
``PyriteConfig.link_kb``. A prefix is written only after the same functions
read it back as the KB meant, and the finished text is projected again: the
links read from it must be the old ones with only the planned KBs changed.

The files decide, not the index: a target added since the last sync counts.

**What was not read may hold the target.** The places that could hold it are
this KB and each other readable KB: every entry file, every ``__collection.yaml``
and every folder of each (``_holders``). A file whose ids are undetermined may
hold any id (ADR-0057), so one such file, here or in a KB that does not hold the
target itself, leaves every link that would otherwise be qualified. No line in
it, name or title narrows that. One rule says so for every file (``_unread``):
what the first read of it proved, or any id. In a KB that holds the target in a file that was
read, it changes nothing: the target is there whatever else is, and a prefix
names the KB.
"""

from __future__ import annotations

import os
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from ..config import KBConfig, PyriteConfig
from ..exceptions import KBFolderMissingError, PyriteError, ValidationError, outside_text
from ..models.core_types import as_stored_text, explicit_entry_id, id_text
from ..schema import Link
from ..storage.entry_writer import publish_entry_text
from ..storage.file_operations import FrontmatterSpan, Set
from ..storage.file_operations import apply as apply_operations
from ..storage.index import ReadLink, links_read
from ..storage.repository import KBRepository, _id_value
from ..storage.unloadable import unloadable_row
from ..utils import wikilinks
from ..utils.atomic_write import FileChanged
from ..utils.frontmatter import Frontmatter, split_frontmatter
from ..utils.kb_files import (
    KB_YAML_REFUSALS,
    KBFiles,
    KBFilesUnreadableError,
    location_for_caller,
)
from ..utils.yaml import load_yaml

if TYPE_CHECKING:
    from ..models import Entry
    from ..storage.database import PyriteDB
    from .kb_service import KBService

AMBIGUOUS = "ambiguous"
MISSING_EVERYWHERE = "missing_everywhere"
TARGET_NOT_PINNED = "target_not_pinned"
NO_LINK_PREFIX = "no_link_prefix"
UNPATCHABLE = "unpatchable_frontmatter"
CHANGED_SINCE_READ = "changed_since_read"
#: The write itself was refused (a permission, a lock that never came free).
WRITE_REFUSED = "write_refused"

#: What a file that does not load raises: its bytes, its YAML, its type, or a
#: schema migration or collection reader given a value of a kind it does not
#: expect. The index's reconcile takes any error so; one more here would stop
#: the command, never write a guess.
_NOT_LOADED = (
    PyriteError,
    OSError,
    ValueError,
    TypeError,
    AttributeError,
    LookupError,
    ArithmeticError,
    RecursionError,
)
#: What a commit or a sync may raise once files are written. Wide on purpose: an
#: error let through here hides what was written and whether it was committed.
_NOT_DONE = (*_NOT_LOADED, RuntimeError, sqlite3.Error, SQLAlchemyError)
#: How many unread files a link's ``detail`` names; ``unreadable`` has them all.
_CAUSES_NAMED = 3
#: Put round a collection file's YAML while a value in it is set; never written.
_FENCE = "---\n"


class LinksNotQualifiedError(ValidationError):
    """The run was refused before anything was written."""


class LinksNotCommittedError(PyriteError):
    """The files were written and git did not commit them; the message names them."""

    error_code = "COMMIT_FAILED"

    def __init__(self, message: str, *, suggestion: str):
        super().__init__(message)
        self.suggestion = suggestion


@dataclass(frozen=True)
class Change:
    """One link that gains a prefix. ``before`` and ``after`` are the link as
    written; for a ``links:`` item, whose KB goes in its ``kb:`` key, they are
    the target and ``kb:target``."""

    shape: str
    target: str
    before: str
    after: str
    kb: str
    field: str | None = None


@dataclass(frozen=True)
class Left:
    """One link the index reads as missing here, left as it is, and why."""

    shape: str
    before: str
    reason: str
    kbs: tuple[str, ...] = ()
    detail: str | None = None
    field: str | None = None


@dataclass
class FilePlan:
    path: Path
    rel: str
    raw: bytes
    new_text: str
    changed: list[Change] = field(default_factory=list)
    left: list[Left] = field(default_factory=list)

    def leave_all(self, reason: str, detail: str | None = None) -> None:
        """The file keeps its bytes: every planned change is a link left."""
        self.left += [
            Left(c.shape, c.before, reason, (c.kb,), detail, c.field) for c in self.changed
        ]
        self.changed = []

    def to_dict(self) -> dict[str, Any]:
        def row(item: Change | Left, **more: Any) -> dict[str, Any]:
            where = {} if item.field is None else {"field": item.field}
            return {"shape": item.shape, **where, "from": item.before, **more}

        return {
            "path": self.rel,
            "changed": [row(c, to=c.after, kb=c.kb) for c in self.changed],
            "left": [
                row(
                    item,
                    reason=item.reason,
                    kbs=list(item.kbs),
                    **({} if item.detail is None else {"detail": item.detail}),
                )
                for item in self.left
            ],
        }


@dataclass
class QualifyPlan:
    kb: KBConfig
    files: list[FilePlan] = field(default_factory=list)
    #: files and folders that were not read, each with its KB and its fix: all
    #: of this KB's (the index reads no link in them), and those of another KB
    #: that may hold a target asked about
    unreadable: list[dict[str, Any]] = field(default_factory=list)
    commit: str | None = None
    #: after ``apply``: the KBs whose index could not be brought up to date
    indexing_error: str | None = None

    @property
    def to_write(self) -> list[FilePlan]:
        return [f for f in self.files if f.changed]

    @property
    def links_changed(self) -> int:
        return sum(len(f.changed) for f in self.files)

    @property
    def links_left(self) -> int:
        return sum(len(f.left) for f in self.files)

    def to_dict(self, *, dry_run: bool = True) -> dict[str, Any]:
        return {
            "kb": self.kb.name,
            "dry_run": dry_run,
            "files": [f.to_dict() for f in self.files],
            "files_changed": len(self.to_write),
            "links_changed": self.links_changed,
            "links_left": self.links_left,
            "unreadable": self.unreadable,
            "commit": self.commit,
            **({} if self.indexing_error is None else {"indexing_error": self.indexing_error}),
        }


# --- which KB holds a target -------------------------------------------------


@dataclass(eq=False)
class _Scanned:
    """What was read of one KB, and what was not."""

    kb: KBConfig
    #: each id its files hold, with whether every holder states it in an ``id:``
    held: dict[str, bool] = field(default_factory=dict)
    #: ``ids unreadable``'s row for each file and folder that was not read:
    #: ``ids`` is None where it may hold any id
    unread: list[dict[str, Any]] = field(default_factory=list)

    def causes(self, target: str) -> list[str]:
        """The unread files and folders that may hold ``target``."""
        return [
            r["path"] + ("/" if r["reason"] == "folder_unreadable" else "")
            for r in self.unread
            if r["ids"] is None or target in r["ids"]
        ]

    def report(self, wanted: set[str] | None = None) -> list[dict[str, Any]]:
        """The rows for the answer; ``wanted``: only what may hold one of these."""
        return [
            {
                "kb": self.kb.name,
                "path": location_for_caller(self.kb.path, r["path"]),
                "reason": r["reason"],
                "fix": r["fix"],
            }
            for r in self.unread
            if wanted is None or r["ids"] is None or wanted & set(r["ids"])
        ]


def _entry_files(repo: KBRepository, folders: list[str]) -> list[Path]:
    """The files the index reads: each entry file once, never by an alias.
    ``folders`` receives each folder that could not be listed."""
    listed = [p for p, target in repo.walk_files(unreadable=folders) if target is None]
    return sorted([*listed, *repo.list_collection_files(folders)])


def _states_its_id(path: Path, text: str) -> bool:
    if path.name == "__collection.yaml":
        return id_text(load_yaml(text).get("id")) is not None
    return explicit_entry_id(text) is not None


def _read(repo: KBRepository, path: Path) -> tuple[bytes | None, bool]:
    """The file's bytes, or None, with whether the read was refused: by the
    system, or by Pyrite for a link out of the KB or a second hard link
    (``KBFileReadOutsideRootError``, a ``PyriteError``). None and not refused:
    nothing is there, or no regular file."""
    try:
        return KBFiles(repo.path).read_bytes(path), False
    except (PyriteError, OSError):
        return None, True


def _unread(
    repo: KBRepository, path: Path, raw: bytes | None, refused: bool
) -> dict[str, Any] | None:
    """The row for a file that did not load, from its first read: its ``ids``
    are those its bytes prove (``ids_file_may_hold``), else None, any id. None
    when nothing is there: a link to nothing, or a file gone since the walk."""
    if raw is None:
        row = repo.unloadable_file(path)
        if row is None and refused:  # there, and readable by now: too late for this run
            row = unloadable_row(repo.path, repo._rel(path), "file_unreadable", None)
            row["fix"] = f"Run this again: {row['path']} changed while it ran."
        return None if row is None else {**row, "ids": None}
    try:
        why = repo.read_id(path, raw.decode("utf-8"))[1]
    except UnicodeDecodeError:
        why = "not UTF-8"
    row = repo.unloadable_bytes(path, raw, why)
    if row is None:  # its type takes it and the index's reading of it does not
        told = "a value in it is of a kind the index cannot read"
        ids = repo.ids_file_may_hold(path, raw)
        return unloadable_row(repo.path, repo._rel(path), "refused_by_type", ids, detail=told)
    # "No entry" is proven by text that opens with no frontmatter, not by bytes
    # that do not read as text: converted, they may be an entry (#2700).
    if row["ids"] == [] and (row["reason"] != "no_frontmatter" or b"\0" in raw):
        row["ids"] = None
    return row


def _holders(
    kb: KBConfig, seen: Callable[[Path, bytes, Entry], None], wanted: Collection[str] = ()
) -> _Scanned | None:
    """The one reading of a KB, this one and every other: which ids its files
    hold, and every place that was not read. ``seen`` is given each entry that
    loads, and raises for one the index could not read. ``wanted``: the ids
    asked about, whose files are asked whether they state them in an ``id:``.

    None when the KB's folder is gone: it counts as absent. A KB whose folder
    cannot be listed, or whose ``kb.yaml`` does not load, is one unread place:
    nothing in it can be read as its entries."""
    found = _Scanned(kb)
    repo = KBRepository(kb)
    try:
        kb.require_folder()
        kb.check_readable()
    except KBFolderMissingError:
        return None
    except KB_YAML_REFUSALS as e:
        # The walk yields the KB's own folder first, or nothing when it cannot
        # list it: the one folder it does not name among those it could not.
        place: str | None
        if next(repo._folders(), None) is None:
            place, reason = ".", "folder_unreadable"
            fix = f"Give your user permission to list the folder of the KB '{kb.name}'."
        else:
            place, reason = location_for_caller(kb.path, "kb.yaml"), e.error_code.lower()
            fix = f"Correct kb.yaml: `pyrite kb validate {kb.name}` says what is wrong."
        found.unread.append({"path": place, "reason": reason, "ids": None, "fix": fix})
        return found
    folders: list[str] = []
    for path in _entry_files(repo, folders):
        raw, refused = _read(repo, path)
        if raw is not None:
            try:
                # An id alone is not an entry: the index holds what loads.
                entry = repo.load_entry_from_bytes(path, raw)
                entry_id = id_text(entry.id)
                # A list or a mapping for an id loads, and names no entry.
                named = isinstance(entry.id, str) or repo.ids_file_may_hold(path, raw) is not None
                if entry_id is not None and named:
                    seen(path, raw, entry)
                    pinned = entry_id not in wanted or _states_its_id(path, raw.decode("utf-8"))
                    found.held[entry_id] = found.held.get(entry_id, True) and pinned
                    continue
            except _NOT_LOADED:
                pass
        row = _unread(repo, path, raw, refused)
        if row is not None:
            found.unread.append(row)
    found.unread += [repo.unloadable_folder(folder) for folder in folders]
    return found


@dataclass(frozen=True)
class _Answer:
    """Where a target missing in the host is: the one KB, or why none is named."""

    kb: KBConfig | None
    reason: str = ""
    kbs: tuple[str, ...] = ()
    detail: str | None = None


def _causes_text(scanned: _Scanned, causes: list[str]) -> str:
    name = scanned.kb.name
    more = len(causes) - _CAUSES_NAMED
    files = ", ".join(causes[:_CAUSES_NAMED]) + (f" and {more} more" if more > 0 else "")
    whole = causes in (["kb.yaml"], ["./"])
    run = f"kb validate {name}" if whole else f"ids unreadable -k {name}"
    return f"'{name}' may hold it in what could not be read: {files} (run pyrite {run})"


def _where(target: str, own: _Scanned, others: list[_Scanned]) -> _Answer:
    held = [s for s in others if target in s.held]
    # A KB that holds it is no question, whatever else it has unread.
    maybe = [s for s in (own, *others) if s not in held and s.causes(target)]
    if maybe or len(held) > 1:
        names = tuple(s.kb.name for s in (own, *others) if s in held or s in maybe)
        detail = "; ".join(_causes_text(s, s.causes(target)) for s in maybe) or None
        return _Answer(None, AMBIGUOUS, names, detail)
    if not held:
        return _Answer(None, MISSING_EVERYWHERE)
    kb = held[0].kb
    if not held[0].held[target]:
        return _Answer(
            None,
            TARGET_NOT_PINNED,
            (kb.name,),
            f"its file states no id: run pyrite ids pin -k {kb.name} first",
        )
    return _Answer(kb, kbs=(kb.name,))


# --- one file ----------------------------------------------------------------


def _is_insertion(old: str, new: str) -> bool:
    """Whether ``new`` is ``old`` with one run of characters added."""
    at = len(os.path.commonprefix([old, new]))
    return len(new) > len(old) and new[at + len(new) - len(old) :] == old[at:]


def _dotted(path: tuple) -> str:
    out = ""
    for part in path:
        out += f"[{part}]" if isinstance(part, int) else f".{part}" if out else str(part)
    return out


class _File:
    """One host file on its way to its new text."""

    def __init__(
        self,
        config: PyriteConfig,
        host: KBConfig,
        plan: FilePlan,
        missing: list[ReadLink],
        where: Callable[[str], _Answer],
    ):
        self.config, self.host, self.plan, self.where = config, host, plan, where
        self.missing = Counter((r.shape, r.field, r.target) for r in missing)
        #: those of ``missing`` found in the file, by the same key
        self.met: Counter = Counter()
        #: values that name this KB themselves: the index's row does not say so
        self.explicit: set[tuple[str, str]] = set()
        self.collection = plan.path.name == "__collection.yaml"

    # The question asked of every link found in the file.

    def _new(
        self,
        shape: str,
        name: str | None,
        target: Any,
        before: str,
        at: str | None,
        spell: Callable[[str], str | None],
    ) -> tuple[str, Change] | None:
        """The prefix for one link, with the change it makes; or None, with the
        link recorded as left when the index reads it as missing here."""
        if not isinstance(target, str) or (shape, name, target) not in self.missing:
            return None
        self.met[shape, name, target] += 1
        answer = self.where(target)
        if answer.kb is None:
            self._leave(shape, before, answer.reason, answer.kbs, answer.detail, at)
            return None
        for prefix in (answer.kb.name, answer.kb.shortname):
            if prefix and self.config.link_kb(prefix, self.host.name) == answer.kb.name:
                after = spell(prefix)
                if after is not None:
                    return prefix, Change(shape, target, before, after, answer.kb.name, at)
        self._leave(
            shape,
            before,
            NO_LINK_PREFIX,
            answer.kbs,
            f"neither the name nor the shortname of '{answer.kb.name}' reads as a prefix "
            "here: give it a shortname of lowercase letters, digits and hyphens",
            at,
        )
        return None

    def _leave(self, shape, before, reason, kbs=(), detail=None, at=None) -> None:
        self.plan.left.append(Left(shape, before, reason, tuple(kbs), detail, at))

    # Text with [[links]]: a Markdown body, a collection's `body:`.

    def _body_targets(self, text: str, changes: list[Change | None], at: str | None = None) -> list:
        """Each link's new target (None: as it is), in the order they are read."""

        def new_target(link: wikilinks.WrittenLink) -> tuple[str, str] | None:
            shape, bang = ("transclusion", "!") if link.embed else ("wikilink", "")
            found = None
            if not link.prefix:

                def spell(prefix: str) -> str | None:
                    new = (prefix, link.target)
                    written, _ = wikilinks.rewrite_targets(link.text, lambda _: new)
                    seen: list[tuple[str | None, str]] = []
                    wikilinks.rewrite_targets(
                        written, lambda again: seen.append((again.prefix, again.target))
                    )
                    return bang + written if seen == [(prefix, link.target)] else None

                found = self._new(shape, None, link.target, bang + link.text, at, spell)
            changes.append(found[1] if found else None)
            targets.append((found[0], link.target) if found else None)
            return targets[-1]

        targets: list[tuple[str, str] | None] = []
        wikilinks.rewrite_targets(text, new_target)
        return targets

    @staticmethod
    def _with(text: str, targets: list) -> str:
        given = iter(targets)
        return wikilinks.rewrite_targets(text, lambda _: next(given))[0]

    # Frontmatter values.

    def _framed(self) -> tuple[str, int, int]:
        """The text as frontmatter, and the length of what was put before and
        after it: a collection file is YAML with no ``---`` lines of its own."""
        text = self.plan.new_text
        if not self.collection:
            return text, 0, 0
        end = _FENCE if text.endswith("\n") else f"\n{_FENCE}"
        return f"{_FENCE}{text}{end}", len(_FENCE), len(end)

    @staticmethod
    def _span(text: str) -> FrontmatterSpan | None:
        split = split_frontmatter(text)
        if not isinstance(split, Frontmatter):
            return None
        return FrontmatterSpan(split.yaml_start, split.close_start, split.close_end)

    def _set(self, path: tuple, value: str, change: Change, *, replaces: bool = False) -> bool:
        """Set one value. Done alone, so one that is refused (an anchor, an
        escape in the id) leaves the others; ``replaces``: an empty ``kb:`` may
        lose its quotes, anything else may only gain characters."""
        old, head, tail = self._framed()
        why = "the change would touch more than the prefix"
        try:
            new, _ = apply_operations(old, [Set(path, value)], self._span(old))
        except PyriteError as e:
            new, why = old, outside_text(e)
        if new == old or not (replaces or _is_insertion(old, new)):
            self._leave(change.shape, change.before, UNPATCHABLE, (change.kb,), why, change.field)
            return False
        self.plan.new_text = new[head : len(new) - tail]
        self.plan.changed.append(change)
        return True

    def _link_item(self, path: tuple, item: Any) -> None:
        mapping = isinstance(item, dict)
        parsed = Link.from_dict(item) if mapping else None
        if parsed is not None and parsed.kb:
            self.explicit.add(("links", as_stored_text(parsed.target)))
            return
        target = as_stored_text(parsed.target) if parsed is not None else str(item)
        found = self._new(
            "links", None, target, str(target), _dotted(path), lambda p: f"{p}:{target}"
        )
        if found is None:
            return
        change = found[1]
        if parsed is None or "to" in item:
            self._leave(
                "links",
                change.before,
                UNPATCHABLE,
                (change.kb,),
                "this item takes no `kb:`; write it as `target:` and `kb:` by hand",
                change.field,
            )
            return
        self._set((*path, "kb"), _id_value(change.kb), change, replaces="kb" in item)

    def _reference(self, path: tuple, value: Any) -> None:
        prefix, target = wikilinks.reference_parts(value)
        if prefix:
            return
        text = str(value)

        def spell(new: str) -> str | None:
            at = len(text) - len(text.lstrip())
            written = f"{text[:at]}{new}:{text[at:]}"
            return written if wikilinks.reference_parts(written) == (new, target) else None

        found = self._new("references", None, target, text, _dotted(path), spell)
        if found:
            self._set(path, found[1].after, found[1])

    def _object_ref(self, path: tuple, value: Any) -> None:
        # The index reads the field where the type has it, not under `metadata:`.
        if not isinstance(value, str) or path[0] == "metadata":
            return
        host = self.host.name
        target, _ = wikilinks.object_ref_target(self.config, value, host)
        if not target or wikilinks._strip_wikilink_brackets(value) != target:
            self.explicit.add(("object_ref", target))  # it names its KB already
            return
        name = next(p for p in reversed(path) if isinstance(p, str))

        def spell(new: str) -> str | None:
            at = value.index(target)
            written = f"{value[:at]}{new}:{value[at:]}"
            read = wikilinks.object_ref_target(self.config, written, host)
            return written if read == (target, self.config.link_kb(new, host)) else None

        found = self._new("object_ref", name, target, value, _dotted(path), spell)
        if found:
            self._set(path, found[1].after, found[1])

    def _collection_body(self, path: tuple, body: str) -> None:
        changes: list[Change | None] = []
        targets = self._body_targets(body, changes, _dotted(path))
        wanted, targets = targets, [None] * len(targets)
        for i, change in enumerate(changes):
            if change is None:
                continue
            targets[i] = wanted[i]
            if not self._set(path, self._with(body, targets), change):
                targets[i] = None

    def rewrite(self, entry_type: str) -> None:
        text = self.plan.new_text
        span = None if self.collection else self._span(text)
        values = load_yaml(text[span.start : span.end] if span else text)
        refs = wikilinks.ref_fields(self.host.kb_schema.types.get(entry_type))
        for found in list(wikilinks.frontmatter_values(values, refs)):
            if found.kind == "link":
                self._link_item(found.at, found.value)
            elif found.kind == "reference":
                self._reference(found.at, found.value)
            elif found.kind == "object_ref":
                self._object_ref(found.at, found.value)
            elif self.collection and found.at == ("body",) and isinstance(found.value, str):
                self._collection_body(found.at, found.value)
        if span:
            changes: list[Change | None] = []
            targets = self._body_targets(text[span.body :], changes)
            head = self.plan.new_text[: len(self.plan.new_text) - len(text) + span.body]
            self.plan.new_text = head + self._with(text[span.body :], targets)
            self.plan.changed += [c for c in changes if c is not None]


def _unplaced(file: _File) -> None:
    """Report a link the index reads that was found nowhere in the file (a
    value its type builds, say): never dropped in silence."""
    for (shape, name, target), n in (file.missing - file.met).items():
        if (shape, target) in file.explicit:
            continue
        answer = file.where(target)
        why = "the index reads this link, but not from a value Pyrite can patch"
        for _ in range(n):
            file._leave(
                shape,
                target,
                answer.reason or UNPATCHABLE,
                answer.kbs,
                answer.detail or why,
                name,
            )


def _reads_as_planned(before: list[ReadLink], after: list[ReadLink], file: _File) -> bool:
    """Whether the links read from the new text are the old ones, with only the
    planned links' KB changed."""

    def rows(links: list[ReadLink]) -> Counter:
        return Counter((r.shape, r.target, r.kb) for r in links if r.shape != "object_ref")

    def refs(links: list[ReadLink]) -> set:
        return {(r.target, r.kb) for r in links if r.shape == "object_ref"}

    moved = [c for c in file.plan.changed if c.shape != "object_ref"]
    host = file.host.name
    want = rows(before)
    want.subtract(Counter((c.shape, c.target, host) for c in moved))
    want.update(Counter((c.shape, c.target, c.kb) for c in moved))
    new_refs = {(c.target, c.kb) for c in file.plan.changed if c.shape == "object_ref"}
    gained, lost = refs(after) - refs(before), refs(before) - refs(after)
    return (
        +want == rows(after)
        and gained <= new_refs <= refs(after)
        and lost <= {(t, host) for t, _ in new_refs}
    )


# --- the KB ------------------------------------------------------------------


def plan_qualify(
    config: PyriteConfig, kb: KBConfig, *, readable_kbs: set[str] | None
) -> QualifyPlan:
    """Every link of ``kb`` that is missing there: the ones exactly one other
    readable KB holds, with their new text, and the ones left, with the reason.
    Writes nothing, and needs no index.

    ``readable_kbs`` is the caller's readable set (None: every KB). A KB outside
    it, or one whose folder is gone, counts as absent and is not named. Any other
    place that was not read is (module docstring)."""
    kb.refuse_writes()
    kb.require_folder()
    kb.check_readable()
    result = QualifyPlan(kb)
    repo = KBRepository(kb)
    read: list[tuple[Path, bytes, str, list[ReadLink]]] = []

    def seen(path: Path, raw: bytes, entry: Entry) -> None:
        read.append((path, raw, entry.entry_type, links_read(config, entry, kb.name, path)))

    own = _holders(kb, seen)
    if own is None:  # its folder went since the check above
        raise KBFilesUnreadableError()
    result.unreadable = own.report()

    def missing(links: list[ReadLink]) -> list[ReadLink]:
        return [
            r
            for r in links
            if r.shape != "markdown_link"
            and r.kb == kb.name
            and not r.prefix
            and r.target not in own.held
        ]

    wanted = {r.target for *_, links in read for r in missing(links)}
    others = []
    if wanted:
        for other in config.all_kbs():
            if other.name == kb.name or (
                readable_kbs is not None and other.name not in readable_kbs
            ):
                continue

            def indexable(path: Path, _raw: bytes, entry: Entry, kb: str = other.name) -> None:
                if id_text(entry.id) in wanted:  # a prefix to what the index lacks is red too
                    links_read(config, entry, kb, path)

            scanned = _holders(other, indexable, wanted)
            if scanned is not None:
                others.append(scanned)
                result.unreadable += scanned.report(wanted)
    answers = {target: _where(target, own, others) for target in wanted}

    for path, raw, entry_type, links in read:
        lost = missing(links)
        if not lost:
            continue
        rel = path.relative_to(repo.path).as_posix()
        planned = FilePlan(path, rel, raw, raw.decode("utf-8"))
        file = _File(config, kb, planned, lost, answers.__getitem__)
        file.rewrite(entry_type)
        _unplaced(file)
        if planned.changed:
            entry = repo.load_entry_from_bytes(path, planned.new_text.encode("utf-8"))
            if not _reads_as_planned(links, links_read(config, entry, kb.name, path), file):
                planned.leave_all(UNPATCHABLE, "the new text would not read back as planned")
        if planned.changed or planned.left:
            result.files.append(planned)
    return result


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _not_committed(root: Path, written: list[str], before: str) -> list[str] | None:
    """Which of ``written`` no commit since ``before`` holds; None when git does
    not say. Asked of the history: a hook may change a file again after the
    commit, and a commit that ran into the time limit may have been made."""
    from .git_service import GitService

    after = GitService.get_head_commit(root)
    if not before or not after:
        return None
    if after == before:
        return written
    out = []
    for rel in written:
        old, new = (GitService.show(root, rel, rev) for rev in (before, after))
        if old is None or new is None:
            return None
        if old == new:
            out.append(rel)
    return out


def _commit(
    kb: KBConfig, written: list[str], message: str, config: PyriteConfig, db: PyriteDB
) -> tuple[str | None, str | None]:
    """Commit exactly ``written``: the commit's hash (``HEAD`` when git made it
    and did not say its hash), and None or the sentence for what it does not hold."""
    from .export_service import ExportService
    from .git_service import GitService

    before = GitService.get_head_commit(kb.path)
    done: dict[str, Any] = {}
    why = None
    try:
        done = ExportService(config, db).commit_kb(kb.name, message, paths=written, run_hooks=True)
        if not done["success"] or done.get("skipped"):
            why = done.get("error") or "git left some of them out"
    except _NOT_DONE as e:
        why = outside_text(e)
    commit = done.get("commit_hash") or GitService.get_head_commit(kb.path) or "HEAD"
    if why is None:
        return commit, None
    left_out = _not_committed(kb.path, written, before)
    if left_out is None:
        if done.get("success"):
            return commit, f"The links were written and committed as {commit}, but {why}"
        return None, f"The links were written, and git did not say if it committed them ({why})"
    if not left_out:
        return commit, None
    if left_out == written:
        return None, f"The links were written but not committed ({why})"
    return commit, (
        f"The links were written but not all committed ({why}). "
        f"Not committed: {', '.join(left_out)} (the rest is in {commit})"
    )


def _links_left(planned: QualifyPlan) -> str:
    """The links left, for an error, which carries no plan: a write that failed
    partway is told here too."""
    rows = [
        f"{item.before} in {f.rel} ({item.reason}"
        + (f": {item.detail})" if item.reason == WRITE_REFUSED else ")")
        for f in planned.files
        for item in f.left
    ]
    return f". Links left: {', '.join(rows)}" if rows else ""


def _sync(svc: KBService, names: list[str]) -> str | None:
    """Bring the index of each KB up to date; None, or what failed and what to
    run. It raises nothing: the files are written, and a sync can be run again."""
    behind: list[str] = []
    first = ""
    for name in names:
        try:
            svc.sync_index(name)
        except _NOT_DONE as e:
            behind.append(name)
            first = first or (outside_text(e).splitlines() or [type(e).__name__])[0]
    if not behind:
        return None
    run = " and ".join(f"`pyrite index sync -k {name}`" for name in behind)
    return f"{first.rstrip('.')}. The index is behind the files: run {run}"


def apply(
    planned: QualifyPlan, config: PyriteConfig, db: PyriteDB, svc: KBService, *, commit: bool
) -> QualifyPlan:
    """Write the plan's files, commit exactly those as one commit, and sync the
    index. Everything known to refuse the run is asked before the first write.

    A file that changed since the plan read it keeps its bytes and its links are
    left. In a KB outside git nothing is committed.

    Once a file is written the caller is told so, and whether it is committed:
    a failed commit is ``LinksNotCommittedError`` whatever the sync does, and a
    failed sync is ``indexing_error`` on the plan, beside the commit."""
    from .git_service import GitService
    from .kb_meta_convert import dirty_files

    kb = planned.kb
    kb.refuse_writes()
    rels = [f.rel for f in planned.to_write]
    if not rels:
        return planned
    dirty = dirty_files(kb.path, rels)
    commit = commit and dirty is not None  # None: the KB is in no git repository
    if dirty:
        raise LinksNotQualifiedError(
            f"{_count(len(dirty), 'file')} to be rewritten with uncommitted changes: "
            f"{', '.join(dirty)}; nothing was written",
            suggestion="Commit or stash those changes, then run again",
        )
    if commit:
        ignored = GitService.ignored_paths(kb.path, rels)
        if ignored is None:
            raise PyriteError("Could not ask git which files it ignores; nothing was written")
        blocker = (
            f"git ignores {', '.join(ignored)}"
            if ignored
            else GitService.commit_blocker(kb.path, rels)
        )
        if blocker is not None:
            raise LinksNotQualifiedError(
                f"The change could not be committed: {blocker}; nothing was written",
                suggestion="Fix that first, or run with --no-commit",
            )

    kbs = {kb.name}
    for file in planned.to_write:
        try:
            publish_entry_text(file.path, file.new_text, expect=file.raw, root=kb.path)
            kbs |= {c.kb for c in file.changed}
        except FileChanged:
            file.leave_all(CHANGED_SINCE_READ, "it changed while this ran; run again")
        except (PyriteError, OSError) as e:
            # A file written in place can fail partway.
            why, (now, _) = outside_text(e), _read(KBRepository(kb), file.path)
            if now is None:
                why += "; the file may have been changed before that: compare it with git"
            elif now != file.raw:
                why += "; the file was changed before that: compare it with git"
            file.leave_all(WRITE_REFUSED, why)
    written = [f.rel for f in planned.to_write]
    counts = f"{_count(planned.links_changed, 'link')} in {_count(len(written), 'file')}"
    not_committed = None
    if commit and written:
        message = (
            f"pyrite links qualify -k {kb.name}: {counts}\n\n"
            "Add the KB prefix to links that only one other KB holds."
        )
        planned.commit, not_committed = _commit(kb, written, message, config, db)
    # The other KBs too: a target added since their last sync must resolve.
    planned.indexing_error = _sync(svc, sorted(kbs))
    if not_committed is not None:
        suggestion = (
            f"Commit them (pyrite kb commit -k {kb.name}, or git), or restore them with git"
        )
        if planned.indexing_error is not None:
            suggestion += f". {planned.indexing_error}"
        raise LinksNotCommittedError(
            f"{not_committed}. Files written: {', '.join(written)}{_links_left(planned)}",
            suggestion=suggestion,
        )
    return planned
