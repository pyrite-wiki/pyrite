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
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from ..config import KBConfig, PyriteConfig
from ..exceptions import (
    IndexSyncRecoveryHintError,
    PyriteError,
    ValidationError,
    outside_text,
)
from ..models.core_types import (
    as_stored_text,
    explicit_entry_id,
    id_text,
)
from ..schema import Link
from ..storage.entry_writer import publish_entry_text
from ..storage.file_operations import FrontmatterSpan, Set
from ..storage.file_operations import apply as apply_operations
from ..storage.index import ReadLink, links_read
from ..storage.repository import KBRepository, _id_value
from ..utils import wikilinks
from ..utils.atomic_write import FileChanged
from ..utils.frontmatter import Frontmatter, split_frontmatter
from ..utils.kb_files import KBFileOutsideRootError, KBFiles
from ..utils.yaml import load_yaml

if TYPE_CHECKING:
    from ..storage.database import PyriteDB
    from .kb_service import KBService

logger = logging.getLogger(__name__)

AMBIGUOUS = "ambiguous"
MISSING_EVERYWHERE = "missing_everywhere"
TARGET_NOT_PINNED = "target_not_pinned"
NO_LINK_PREFIX = "no_link_prefix"
UNPATCHABLE = "unpatchable_frontmatter"
CHANGED_SINCE_READ = "changed_since_read"
#: The write itself was refused (a permission, a lock that never came free).
WRITE_REFUSED = "write_refused"

#: What a file that does not load raises: its bytes, its YAML or its type.
_NOT_LOADED = (PyriteError, OSError, ValueError)
#: What git or the index can fail with once the files are written.
_FAULTS = (PyriteError, OSError, sqlite3.Error, SQLAlchemyError)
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
    #: files of the KB that do not load, so the index reads no link in them
    unreadable: list[dict[str, str]] = field(default_factory=list)
    commit: str | None = None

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
        }


# --- which KB holds a target -------------------------------------------------


@dataclass
class _Scanned:
    """The ids a KB's files hold, each with whether every holder states it in
    an ``id:``; and the ids its unloadable files may hold."""

    held: dict[str, bool] = field(default_factory=dict)
    may_hold: set[str] = field(default_factory=set)
    #: files that may hold any id, and folders that could not be listed (ADR-0057)
    untold: list[str] = field(default_factory=list)

    def add(self, entry_id: str, pinned: bool) -> None:
        self.held[entry_id] = self.held.get(entry_id, True) and pinned

    def add_unloaded(self, repo: KBRepository, path: Path, raw: bytes | None) -> None:
        """A file that does not load. When its ids cannot be told it may hold
        any id: a line that reads like an ``id:`` is a hint, never a proof."""
        ids = repo.ids_file_may_hold(path, raw)
        if ids is None:
            self.untold.append(path.relative_to(repo.path).as_posix())
        else:
            self.may_hold.update(ids)

    def why(self, target: str) -> str | None:
        """Why this KB may hold ``target`` although no loaded file does."""
        if target in self.held:
            return None
        if target in self.may_hold:
            return "a file that does not load may hold it"
        if self.untold:
            more = f" and {len(self.untold) - 3} more" if len(self.untold) > 3 else ""
            return f"any id may be in {', '.join(self.untold[:3])}{more}, which cannot be read"
        return None


def _entry_files(repo: KBRepository, folders: list[str] | None = None) -> list[Path]:
    """The files the index reads: each entry file once, never by an alias."""
    listed = [p for p, target in repo.walk_files(unreadable=folders) if target is None]
    return sorted([*listed, *repo.list_collection_files()])


def _states_its_id(path: Path, text: str) -> bool:
    if path.name == "__collection.yaml":
        return id_text(load_yaml(text).get("id")) is not None
    return explicit_entry_id(text) is not None


def _read(repo: KBRepository, path: Path) -> bytes | None:
    try:
        return KBFiles(repo.path).read_bytes(path)
    except (OSError, KBFileOutsideRootError):  # a link out, or a second hard link
        return None


def _holders(kb: KBConfig, wanted: set[str]) -> _Scanned | None:
    """Which of ``wanted`` the files of ``kb`` hold; None when the KB cannot be
    read, which counts as a KB that is not there."""
    try:
        kb.require_folder()
        kb.check_readable()
    except (PyriteError, OSError):
        return None
    repo = KBRepository(kb)
    found = _Scanned()
    for path in _entry_files(repo, found.untold):
        raw = _read(repo, path)
        if raw is None and repo.unloadable_file(path) is None:
            continue  # nothing is there: a link to nothing, a file just removed
        if raw is not None:
            try:
                text = raw.decode("utf-8")
                entry_id = id_text(repo.read_id(path, text)[0])
                if entry_id is not None and entry_id not in wanted:
                    continue
                if entry_id is not None:
                    # An id alone is not an entry: the index holds what loads.
                    repo.load_entry_from_bytes(path, raw)
                    found.add(entry_id, _states_its_id(path, text))
                    continue
            except _NOT_LOADED:  # the file may still hold its ids
                pass
        found.add_unloaded(repo, path, raw)
    return found


@dataclass(frozen=True)
class _Answer:
    """Where a target missing in the host is: the one KB, or why none is named."""

    kb: KBConfig | None
    reason: str = ""
    kbs: tuple[str, ...] = ()
    detail: str | None = None


def _where(target: str, host: KBConfig, own: _Scanned, others: list) -> _Answer:
    why = own.why(target)
    if why is not None:
        detail = f"in '{host.name}', {why}: pyrite ids unreadable -k {host.name}"
        return _Answer(None, AMBIGUOUS, (host.name,), detail)
    held = [(kb, s) for kb, s in others if target in s.held]
    maybe = [(kb, why) for kb, s in others if (why := s.why(target)) is not None]
    detail = "; ".join(f"in '{kb.name}', {why}" for kb, why in maybe) or None
    if not held:
        return _Answer(None, MISSING_EVERYWHERE, (), detail)
    names = tuple(kb.name for kb, _ in others if kb in [k for k, _ in [*held, *maybe]])
    if len(names) > 1:
        return _Answer(None, AMBIGUOUS, names, detail)
    kb, scanned = held[0]
    if not scanned.held[target]:
        return _Answer(
            None,
            TARGET_NOT_PINNED,
            names,
            f"its file states no id: run pyrite ids pin -k {kb.name} first",
        )
    return _Answer(kb, kbs=names)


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
    it, or one whose files cannot be read, counts as absent and is not named."""
    kb.refuse_writes()
    kb.require_folder()
    kb.check_readable()
    result = QualifyPlan(kb)
    repo = KBRepository(kb)
    own = _Scanned()
    folders: list[str] = []
    read: list[tuple[Path, bytes, str, list[ReadLink]]] = []
    for path in _entry_files(repo, folders):
        raw = _read(repo, path)
        try:
            if raw is None:
                raise FileNotFoundError(path.name)
            entry = repo.load_entry_from_bytes(path, raw)
            links = links_read(config, entry, kb.name, path)
        except _NOT_LOADED:  # what the index cannot load it reads no link in
            row = repo.unloadable_file(path)
            if row is not None:
                result.unreadable.append(
                    {"path": path.relative_to(repo.path).as_posix(), "reason": row["reason"]}
                )
                own.add_unloaded(repo, path, raw)
            continue
        entry_id = id_text(entry.id)
        if entry_id is not None:
            own.add(entry_id, True)
        read.append((path, raw, entry.entry_type, links))
    result.unreadable += [{"path": f, "reason": "folder_unreadable"} for f in folders]
    own.untold += folders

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
            scanned = _holders(other, wanted)
            if scanned is not None:
                others.append((other, scanned))
    answers = {target: _where(target, kb, own, others) for target in wanted}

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


def apply(
    planned: QualifyPlan, config: PyriteConfig, db: PyriteDB, svc: KBService, *, commit: bool
) -> QualifyPlan:
    """Write the plan's files, commit exactly those as one commit, and sync the
    index. Everything known to refuse the run is asked before the first write.

    A file that changed since the plan read it keeps its bytes and its links are
    left. In a KB outside git nothing is committed."""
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
            file.leave_all(WRITE_REFUSED, outside_text(e))
    written = [f.rel for f in planned.to_write]
    if not written:
        return planned
    named = f"Files written: {', '.join(written)}"
    failed = None
    if commit:
        failed = _commit(planned, config, db, written, named)
    # The other KBs too: a target added since their last sync must resolve.
    # A failure here never hides what the run did: the commit, and the files.
    behind = _sync(svc, sorted(kbs))
    if failed is not None:
        if behind:
            failed = LinksNotCommittedError(f"{failed}. {behind}", suggestion=failed.suggestion)
        raise failed
    if behind:
        did = f"committed as {planned.commit}" if planned.commit else "written, with no commit"
        raise IndexSyncRecoveryHintError(f"The links were {did}. {behind}. {named}")
    return planned


def _commit(
    planned: QualifyPlan,
    config: PyriteConfig,
    db: PyriteDB,
    written: list[str],
    named: str,
) -> LinksNotCommittedError | None:
    """One commit of ``written``; or the error that says what git did not do."""
    from .export_service import ExportService

    name = planned.kb.name
    counts = f"{_count(planned.links_changed, 'link')} in {_count(len(written), 'file')}"
    try:
        done = ExportService(config, db).commit_kb(
            name,
            f"pyrite links qualify -k {name}: {counts}\n\n"
            "Add the KB prefix to links that only one other KB holds.",
            paths=written,
            run_hooks=True,
        )
    except _FAULTS as e:
        what = f"written but not committed ({outside_text(e)})"
    else:
        left_out = [row["path"] for row in done.get("skipped") or ()]
        if done["success"]:
            planned.commit = done["commit_hash"]
            if not left_out:
                return None
            what = f"committed as {planned.commit}, without {', '.join(left_out)}"
        else:
            what = f"written but not committed ({done.get('error') or 'git gave no reason'})"
    return LinksNotCommittedError(
        f"The links were {what}. {named}",
        suggestion=f"Commit them (pyrite kb commit -k {name}, or git), or restore them with git",
    )


def _sync(svc: KBService, names: list[str]) -> str | None:
    """Sync each KB's index; or the sentence for the one that failed."""
    for name in names:
        try:
            svc.sync_index(name)
        except _FAULTS as e:
            logger.error("Index sync failed after links qualify in KB %r", name, exc_info=e)
            return f"The index of '{name}' was not updated: run `pyrite index sync`"
    return None
