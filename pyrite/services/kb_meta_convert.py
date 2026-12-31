"""``pyrite kb meta move`` and ``inline``: declared meta out of the files, and back (#2571).

ADR-0055 3a.7, phase 3. ``move`` takes the values a KB has declared meta
(its effective ``meta_fields``: whole fields, ``field[].sub`` keys, only ever
on the field's closed split list, and a mapping's ``field.sub`` keys)
out of the entry files and appends them to the entries' ledgers under
``.kb/meta/`` (``storage.meta_append``, the one writer). ``inline`` writes the
current ledger values back into the files. Neither runs on its own: no
upgrade, ``index`` command or other write calls this module.

**What moves.** Only a key the file carries under its own name (a value in
another spelling, ``metadata.k`` or an alias, is reported, not moved). Never:

- a timestamp (``created_at``, ``updated_at``): recorded decision 14 keeps
  them in the file where present; reported under ``kept``, not a failure;
- an explicit null: the file's own statement (not verified, or cleared),
  never a value to move (the file wins, maintainer 2026-12-19); ``kept``;
- an item with no key, two items equal in key and hash, or a value with no
  canonical JSON (ADR-0055 3.2, 3a.4): skipped, reported, the report naming
  ``pin-ids`` for the first two;
- a value the ledger already gives otherwise (3a.6, one home per value):
  skipped and reported under ``both``. A value it gives equal, once the file
  no longer carries it, only leaves the file (a run that stopped between its
  append and its rewrite, finished).

**Restating.** A mapping's ``value_hash`` covers every key (a list item's
leaves out its split list, so no move changes it), so a move that takes
another sub-key out changes it. The records that still give the mapping's
values are appended again under the new hash, each ``supersedes`` the one it
restates (which then reads as history), so no earlier move goes stale; ``inline --field``
does the same when it puts some back, and restates the sub-keys it leaves
of a record it writes back in part (ADR-0055 3.2, ruling 2 of 2026-12-20).

**What inlines.** Only what the rebuild gives as current (3a.4): a whole
field's rebuilt value, and each item sub-key an attached record supplies.
Stale and orphaned records stay in the ledger and are reported. A key the
file carries, an explicit null included, is never overwritten (the file
wins, maintainer 2026-12-19); it is reported under ``both``. Afterwards one
``work_log`` record with ``verdict: "inlined"`` names the records written
back, by plain id, so they read as history (``meta_ledger.rebuild``).

**The records.** A whole field is ``work_log`` records about the entry,
``data.source_key`` the field, no hash (3.2): one per item of a list, each
item in ``data.value`` (an empty list stays in the file, ``kept``); a value
that is not a list is one record with ``data.shape: "value"``. An item's moved sub-keys are one ``verification``
record, ``target: field:<name>``, keyed by ``source_ref`` (a source) or
``data.item_id``, with the item's ``value_hash`` and its position
(``data.source_index``, ``data.claim_index`` or ``data.item_index``).

Every one carries ``data.moved: true``: it holds a value the file held, and
says nobody checked it when it was moved (3.2, rule 8, #3028). A restated
record carries it when the record it restates is a moved one
(``meta_ledger.is_moved``), and a restated check never does.

**Byte for byte.** Each record keeps ``data.restore``: the exact lines the
key took in the file, the key it was removed before, and the text between.
``inline`` puts those lines back there and keeps the result only if it
parses to exactly the value meant, the key in its old place; otherwise it
writes the value with a value-level edit (``Set`` / ``AddSubkey``, ADR-0042),
which gives an equal parsed value with the key at the end of its mapping.
So "move, then inline" gives the files back byte for byte when nothing was
edited in between. ``restore`` is Pyrite's hint; another tool may ignore it.

**One change of its own.** A real run refuses, naming them, when a file it
would rewrite (an entry or a ledger) has uncommitted changes, then commits
exactly the files it wrote as one commit (``--no-commit``: the owner
commits); a ledger git ignores is left out of it (``execute``). It appends ledger records before it rewrites a file (``move``),
and rewrites the file before it appends the inline record (``inline``), so a
crash between the two leaves the value in both places, never in neither.
The next run finishes it: a value in the file that the ledger gives equal
leaves the file with no new record (``move``), or is named by the inline
record, with what that record still gives restated (``inline``, S-1).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..exceptions import (
    FrontmatterError,
    NotAGitRepoError,
    PyriteError,
    ValidationError,
    public_text,
)
from ..schema.meta_fields import (
    MOVED,
    RESTORE,
    SOURCE_KEY,
    MetaSpec,
    UnhashableValueError,
    declared_spec_for,
    json_value,
    opted_in_at_all,
    value_hash,
)
from ..schema.meta_ledger import (
    MOVE_AUTHOR,
    SHAPE_VALUE,
    after_boundary,
    field_hash,
    file_meta_fields,
    is_moved,
    item_key,
    ledger_name,
    ledger_path,
    meta_format_known,
    named_exactly,
    open_ledger,
    parse_ledger,
    rebuild,
    restore_hints,
    sharing_ids,
)
from ..storage import file_operations as fo
from ..utils.frontmatter import Frontmatter, load_frontmatter, split_frontmatter

#: Recorded decision 14: stay in the file where present, never recorded.
TIMESTAMPS = ("created_at", "updated_at")
AUTHOR = MOVE_AUTHOR
MOVE_NOTE = "moved out of the entry file by pyrite kb meta move"
INLINE_NOTE = "written back into the entry file by pyrite kb meta inline"
RESTATE_NOTE = (
    "restated by pyrite kb meta: the values of the record it supersedes that still read from "
    "the ledger, under the value_hash of the item as the file now holds it"
)


#: Told how far a run is: what was done to the files so far ("read",
#: "planned", "written"), to how many, and of how many.
Progress = Callable[[str, int, int], None]


def _untold(_step: str, _done: int, _total: int) -> None:
    """The ``Progress`` of a caller that asks for none."""


class MetaConversionRefusedError(ValidationError):
    """The conversion cannot run on this KB as it is; nothing was written."""


@dataclass
class _File:
    location: Path
    rel: str
    raw: bytes
    text: str
    entry: Any
    spec: MetaSpec
    fm: dict[str, Any]
    body: str


@dataclass
class EntryPlan:
    """What one entry's conversion writes: the file's new text and the
    records to append, and per path what it moves."""

    file: _File
    new_text: str
    records: list[dict[str, Any]]
    converted: list[str]  # the field paths converted, as `f`, `f[i].s` or `f.s`
    declared: list[str]  # the declaration each path counts under: `f`, `f[].s`, `f.s`
    inlined: list[str] = field(default_factory=list)  # inline: the record ids written back


@dataclass
class Plan:
    action: str  # "move" | "inline"
    kb: str
    kb_root: Path
    schema: Any
    kb_config: Any = None
    entries: list[EntryPlan] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    kept: list[dict[str, Any]] = field(default_factory=list)
    stale: list[dict[str, Any]] = field(default_factory=list)
    orphaned: list[dict[str, Any]] = field(default_factory=list)
    #: Every id a file of the KB holds or may hold, loaded or not (``_scan``).
    live_ids: set[str] = field(default_factory=set)
    #: The files whose id cannot be determined: each may share any ledger.
    undetermined: list[str] = field(default_factory=list)

    @property
    def failed(self) -> int:
        return len(self.skipped) + len(self.stale) + len(self.orphaned)

    def ledger_rel(self, entry_id: str) -> str:
        return ledger_path(entry_id)

    def files_written(self) -> list[str]:
        out: set[str] = set()
        for e in self.entries:
            if e.new_text != e.file.text:
                out.add(e.file.rel)
            if e.records or e.inlined:
                out.add(self.ledger_rel(e.file.entry.id))
        return sorted(out)


# --- the KB and its files --------------------------------------------------


def check_kb(kb_config: Any) -> Any:
    """The KB's schema, or a refusal: a read-only KB, a KB that declares no
    ``meta_fields``, an unknown ``meta_format_version``."""
    kb_config.refuse_writes()
    schema = kb_config.kb_schema
    if not opted_in_at_all(schema):
        raise MetaConversionRefusedError(
            f"KB '{kb_config.name}' declares no meta_fields, so nothing in it is meta and "
            "nothing is converted; no file was changed",
            suggestion="Opt in first: add `meta_fields: defaults` to kb.yaml, or a "
            "`meta_fields:` list under a type (docs/kb-format.md), then run with --dry-run",
        )
    if not meta_format_known(schema):
        raise MetaConversionRefusedError(
            f"meta_format_version {schema.meta_format_version!r} in KB '{kb_config.name}' is "
            "not one this Pyrite reads (it reads 1): no meta is read or written",
        )
    return schema


def _scan(
    kb_config: Any, schema: Any, types: Iterable[str], progress: Progress = _untold
) -> tuple[list[_File], Plan]:
    """The files to plan, and the plan with what was skipped and every id a
    ledger could be shared with. A file that does not load is skipped and
    reported, never written, but its id still counts in ``live_ids``: once it
    is fixed it is live again, and a ledger two live ids share by letter case
    is read for neither (ADR-0055 3.2). A collection is never converted and
    counts the same way. A file whose id cannot be determined, and a folder
    that cannot be listed, go to ``undetermined``."""
    from ..storage.repository import KBRepository
    from ..utils.kb_files import KBFiles

    repo = KBRepository(kb_config)
    kb_root = repo.path
    plan = Plan(action="", kb=kb_config.name, kb_root=kb_root, schema=schema, kb_config=kb_config)
    wanted_types = set(types)
    files: list[_File] = []
    unlisted_folders: list[str] = []
    walked = [p for p, alias_of in repo.walk_files(unreadable=unlisted_folders) if alias_of is None]
    paths = sorted([*walked, *repo.list_collection_files()])
    for n, path in enumerate(paths):
        progress("read", n, len(paths))
        rel = path.relative_to(kb_root).as_posix()
        is_collection = path.name == "__collection.yaml"
        raw: bytes | None = None
        entry = None
        try:
            raw = KBFiles(kb_root).read_bytes(path)
            if raw is None:
                continue
            text = raw.decode("utf-8")
            if not is_collection:
                entry = repo.load_entry_from_bytes(path, raw)
        except (PyriteError, OSError, UnicodeDecodeError, ValueError):
            pass  # `entry` is None: skipped, its id still counted
        if entry is None or raw is None:
            may_hold = repo.ids_file_may_hold(path, raw)
            if may_hold is None:
                plan.undetermined.append(rel)
            else:
                plan.live_ids.update(may_hold)
            if may_hold is None or not is_collection:
                plan.skipped.append(
                    {**_where(None, rel), "reason": "unreadable", "message": _UNREADABLE}
                )
            continue
        plan.live_ids.add(entry.id)
        spec = declared_spec_for(schema, entry.entry_type)
        if spec is None or (wanted_types and entry.entry_type not in wanted_types):
            continue
        parsed = load_frontmatter(text)
        if parsed is None:
            continue
        fm, body = parsed
        files.append(_File(path, rel, raw, text, entry, spec, fm, body))
    for rel in unlisted_folders:
        plan.skipped.append(
            {**_where(None, rel), "reason": "unreadable", "message": _UNLISTED_FOLDER}
        )
        plan.undetermined.append(rel)
    return files, plan


def _refuse_undetermined(plan: Plan) -> None:
    """While a file's id cannot be determined, no ledger is known to be one
    entry's own: every entry the plan would convert is skipped and reported."""
    if not plan.undetermined:
        return
    named = ", ".join(plan.undetermined[:3])
    if len(plan.undetermined) > 3:
        named += f" and {len(plan.undetermined) - 3} more"
    message = (
        f"the id of {named} cannot be determined, so it may share this entry's ledger by letter "
        "case, and no reader would then read that ledger (ADR-0055 3.2): fix or remove it first. "
        f"`pyrite ids unreadable -k {plan.kb}` lists every such file, with its fix"
    )
    for e in plan.entries:
        _skip(plan, e.file, "undetermined_id", message)
    plan.entries = []


_UNREADABLE = "Pyrite cannot read this file as an entry, so it is not converted"
_UNLISTED_FOLDER = "Pyrite cannot list this folder, so nothing under it is converted"


def _span(text: str) -> fo.FrontmatterSpan:
    split = split_frontmatter(text)
    assert isinstance(split, Frontmatter), split
    return fo.FrontmatterSpan(split.yaml_start, split.close_start, split.close_end)


def _ledger(plan: Plan, f: _File) -> tuple[list[dict[str, Any]] | None, str | None]:
    """The entry's ledger records, or ``(None, reason)`` when it cannot be
    converted: a ledger shared by case, or one that cannot be read."""
    entry_id = f.entry.id
    others = sharing_ids(entry_id, plan.live_ids)
    if others:
        return None, "shared_by_case"
    name = ledger_name(entry_id)
    state, text = open_ledger(plan.kb_root, name)
    if state == "read" and not named_exactly(plan.kb_root, name):
        state, text = "absent", None
    if state == "unreadable":
        return None, "ledger_unreadable"
    records, _ = parse_ledger(text or "")
    return records, None


def _where(entry_id: str | None, rel: str) -> dict[str, Any]:
    """The one place a report row names its file: the entry's id and its
    KB-relative name (never a server location)."""
    row: dict[str, Any] = {"path": rel}
    return row if entry_id is None else {"id": entry_id, **row}


def _skip(
    plan: Plan, f: _File, reason: str, message: str, path: str | None = None, **extra: Any
) -> None:
    row: dict[str, Any] = {**_where(f.entry.id, f.rel), "reason": reason, "message": message}
    if path is not None:
        row["field"] = path
    row.update(extra)
    plan.skipped.append(row)


def _keep(plan: Plan, f: _File, path: str, reason: str, message: str) -> None:
    """A value that stays in the file by rule (a timestamp, an explicit
    null): reported under ``kept``, never a failure."""
    plan.kept.append(
        {**_where(f.entry.id, f.rel), "field": path, "reason": reason, "message": message}
    )


def _wanted(declared: str, name: str, field_filter: set[str]) -> bool:
    """Whether ``--field`` selects a declaration: its name, or its field."""
    return not field_filter or declared in field_filter or name in field_filter


def _json(value: Any) -> Any:
    """``value`` as the JSON a record holds (ADR-0055 3.2's mapping), its YAML
    number kind kept (N4, #2653): ``1.0`` is written ``1.0``, never JCS's
    ``1``. ``value_hash`` is still JCS (``1.0`` hashes as ``1``)."""
    return json_value(value)


_REASONS = {
    "shared_by_case": "another live id shares this entry's ledger by letter case; no meta is "
    "recorded for either (ADR-0055 3.2): rename one",
    "ledger_unreadable": "the entry's ledger under .kb/meta/ cannot be read",
}


# --- move ------------------------------------------------------------------


def _top_order(text: str) -> dict[str, int]:
    layout = fo.mapping_layout(text, _span(text))
    return {str(k): i for i, (k, _o) in enumerate(layout[0])} if layout else {}


def _unset_each(text: str, paths: list[tuple[Any, ...]]) -> tuple[str, list[dict[str, Any] | None]]:
    """``text`` with the pair at each of ``paths`` unset in turn, and each
    one's hint (:func:`_unset_with_hint`), which describes the text as the
    unsets before it left it. For a fixed number of parses where
    ``fo.unset_in_turn`` can answer (#3026), else one unset at a time."""
    hints: list[dict[str, Any] | None] = []
    at_once = fo.unset_in_turn(text, paths, _span(text))
    if at_once is None:
        for path in paths:
            text, hint = _unset_with_hint(text, path)
            hints.append(hint)
        return text, hints
    for cut in at_once[1]:
        new = text[: cut.start] + text[cut.start + cut.length :]
        start = _lines_start(text, new, cut.start)
        hints.append(_hint(text, new, start, cut.before, cut.anchor))
        text = new
    return text, hints


def _unset_with_hint(text: str, path: tuple[Any, ...]) -> tuple[str, dict[str, Any] | None]:
    """``text`` with the pair at ``path`` unset (a value-level edit), and the
    hint that puts its exact lines back: ``{"text", "before", "between"}``,
    ``before`` the key that follows it now (None: the mapping's end) and
    ``between`` the text from where the lines were to that key."""
    span = _span(text)
    new, _ = fo.apply(text, [fo.Unset(path)], span)
    start = _lines_start(text, new, 0)
    parent, key = path[:-1], path[-1]
    before = fo.mapping_layout(text, span, parent)
    after = fo.mapping_layout(new, _span(new), parent)
    if before is None or after is None or not isinstance(key, str):
        return new, None
    names = [k for k, _o in before[0]]
    following = names[names.index(key) + 1] if key in names[:-1] else None
    if following is not None and not isinstance(following, str):
        return new, None
    anchor = after[1] if following is None else dict(after[0]).get(following)
    return new, _hint(text, new, start, following, anchor)


def _lines_start(text: str, new: str, same: int) -> int:
    """Where the characters ``new`` lacks were in ``text``; the two are known
    to be equal up to ``same``."""
    removed = len(text) - len(new)
    # Where the lines went: any point between the common prefix's end and the
    # common suffix's start gives the same text (``status_change_log`` before
    # ``sources`` shares its first letter), so take a line start among them.
    step = 4096
    while same < len(new) and text[same : same + step] == new[same : same + step]:
        same += step
    hi = next((i for i in range(same, len(new)) if new[i] != text[i]), len(new))
    lo = hi
    while lo > 0 and text[lo - 1] == text[lo - 1 + removed] and new[lo - 1] != "\n":
        lo -= 1
    return lo if lo == 0 or new[lo - 1] == "\n" else hi


def _hint(
    text: str, new: str, start: int, before: str | None, anchor: int | None
) -> dict[str, Any] | None:
    removed = len(text) - len(new)
    if text[:start] + text[start + removed :] != new or anchor is None or anchor < start:
        return None
    return {"text": text[start : start + removed], "before": before, "between": new[start:anchor]}


def plan_move(
    kb_config: Any,
    *,
    types: Iterable[str] = (),
    fields: Iterable[str] = (),
    progress: Progress = _untold,
) -> Plan:
    schema = check_kb(kb_config)
    files, plan = _scan(kb_config, schema, types, progress)
    plan.action = "move"
    field_filter = set(fields)
    for n, f in enumerate(files):
        progress("planned", n, len(files))
        records, why = _ledger(plan, f)
        if records is None:
            assert why is not None
            _skip(plan, f, why, _REASONS[why])
            continue
        _plan_move_entry(plan, f, records, field_filter)
    _refuse_undetermined(plan)
    return plan


def _plan_move_entry(
    plan: Plan, f: _File, records: list[dict[str, Any]], field_filter: set[str]
) -> None:
    folded = file_meta_fields(f.entry)
    attached: dict[str, dict[str, Any]] = {}
    rebuilt = rebuild(
        folded, f.body, f.spec, records, ledger={"name": "", "read": True}, attachments=attached
    )
    by_id = {r["id"]: r for r in after_boundary(records)}
    order = _top_order(f.text)

    # 1. What could move: the values the file carries under their own names,
    # less timestamps and explicit nulls (kept), and what cannot be keyed or
    # hashed (skipped). Each is (field, index or None, sub-keys or None, ...).
    whole: list[tuple[str, Any]] = []
    items: list[tuple[str, int, list[str], str, str]] = []  # name, i, subs, key, digest
    maps: list[tuple[str, list[str], str]] = []  # name, subs, digest

    # N5 (#2653): a declared field the file spells twice (`k` and
    # `metadata.k`) is ADR-0051's double spelling. A conversion is a write,
    # and ADR-0051 refuses a write to such a field: it is reported and left
    # as it is, both spellings, and the file's other fields still move.
    twice = _spelled_twice(plan, f, field_filter)

    for name in sorted(f.spec.whole):
        if not _wanted(name, name, field_filter) or name in twice:
            continue
        if name not in f.fm:
            if name in folded:
                _skip(plan, f, "spelled_otherwise", _SPELLED, name)
            continue
        if name in TIMESTAMPS:
            _keep(plan, f, name, "timestamp", _TIMESTAMP)
            continue
        if f.fm[name] is None:
            _keep(plan, f, name, "explicit_null", _NULL)
            continue
        try:
            value = _json(folded.get(name, f.fm[name]))
        except UnhashableValueError as e:
            _skip(plan, f, "unhashable", _unhashable(e), name)
            continue
        if value == []:
            _keep(plan, f, name, "empty_list", _EMPTY_LIST)
            continue
        whole.append((name, value))

    for name, subs in f.spec.item_subkeys.items():
        chosen = [s for s in subs if _wanted(f"{name}[].{s}", name, field_filter)]
        if not chosen or name in twice:
            continue
        values = folded.get(name) if name in f.fm else None
        if not isinstance(values, list):
            if name not in f.fm and isinstance(folded.get(name), list):
                if any(isinstance(i, Mapping) and set(chosen) & set(i) for i in folded[name]):
                    _skip(plan, f, "spelled_otherwise", _SPELLED, name)
            continue
        # What leaves each item: the chosen sub-keys it carries with a value
        # (an explicit null is the file's own statement and stays, B4). A
        # record's hash is the item's as the file will hold it, those gone
        # (the read hashes the item it finds, 3.2).
        leaving = [_leaving(item, chosen) for item in values]
        keyed = [
            (item_key(name, item), _hash_or_none(name, _without(item, out)))
            for item, out in zip(values, leaving, strict=True)
        ]
        for i, item in enumerate(values):
            if not isinstance(item, Mapping):
                continue
            for s in chosen:
                if s in item and item[s] is None:
                    _keep(plan, f, f"{name}[{i}].{s}", "explicit_null", _NULL)
            present = leaving[i]
            if not present:
                continue
            key, digest = keyed[i]
            if key is None:
                _skip(plan, f, "no_key", _no_key(name), f"{name}[{i}]", suggestion=_pin(name))
                continue
            if digest is None:
                try:
                    value_hash(name, _without(item, present))
                except UnhashableValueError as e:
                    _skip(plan, f, "unhashable", _unhashable(e), f"{name}[{i}]")
                continue
            if keyed.count((key, digest)) > 1:
                _skip(
                    plan, f, "duplicate", _DUPLICATE, f"{name}[{i}]", key=key,
                    suggestion=_pin(name),
                )  # fmt: skip
                continue
            try:
                for s in present:
                    _json(item[s])
            except UnhashableValueError as e:
                _skip(plan, f, "unhashable", _unhashable(e), f"{name}[{i}]")
                continue
            items.append((name, i, present, key, digest))

    for name, subs in f.spec.map_subkeys.items():
        chosen = [s for s in subs if _wanted(f"{name}.{s}", name, field_filter)]
        mapping = folded.get(name) if name in f.fm else None
        if not chosen or name in twice or not isinstance(mapping, Mapping):
            continue
        for s in chosen:
            if s in mapping and mapping[s] is None:
                _keep(plan, f, f"{name}.{s}", "explicit_null", _NULL)
        present = _leaving(mapping, chosen)
        if not present:
            continue
        if len(present) == len(mapping):
            _skip(plan, f, "empties_mapping", _EMPTIES, name)
            continue
        try:
            digest = field_hash(name, _without(mapping, present))
            for s in present:
                _json(mapping[s])
        except UnhashableValueError as e:
            _skip(plan, f, "unhashable", _unhashable(e), name)
            continue
        maps.append((name, present, digest))

    if not (whole or items or maps):
        return

    # 2. What the ledger already holds: the read of the file as this move
    # leaves it. A value it gives back equal is already moved (a run that
    # stopped between its append and its rewrite, S4): it only leaves the
    # file, with no new record. A value the ledger gives otherwise is in
    # both places (3a.6): skipped, never merged by guess.
    after = dict(folded)
    for name, _value in whole:
        after.pop(name, None)
    for name, i, present, _key, _digest in items:
        after[name] = list(after[name]) if after.get(name) is folded.get(name) else after[name]
        after[name][i] = _without(after[name][i], present)
    for name, present, _digest in maps:
        after[name] = _without(after[name], present)
    gives_back = rebuild(after, f.body, f.spec, records, ledger={"name": "", "read": True})

    def already(path: str, value: Any) -> bool:
        got = _at(gives_back["fields"], path)
        return got is not _MISSING and fo.values_equal(got, value)

    # Each move is (document position, unset paths, records to append, paths, declarations).
    moves: list[
        tuple[tuple[int, int], list[tuple[Any, ...]], list[dict[str, Any]], list[str], list[str]]
    ] = []

    for name, value in whole:
        if already(name, folded[name]):
            moves.append(((order.get(name, 0), -1), [(name,)], [], [name], [name]))
            continue
        if name in rebuilt["fields"] or name in rebuilt["both"]:
            _skip(plan, f, "both", _BOTH, name)
            continue
        # ADR-0055 3.2 (ruling 1, 2026-12-20): a list is written one record
        # per item, the shape a task's status_change_log has (decision 10);
        # `shape: "value"` holds a whole value only when it is not a list.
        datas = (
            [{SOURCE_KEY: name, "value": item, MOVED: True} for item in value]
            if isinstance(value, list)
            else [{SOURCE_KEY: name, "shape": SHAPE_VALUE, "value": value, MOVED: True}]
        )
        whole_records: list[dict[str, Any]] = [
            {"author": AUTHOR, "kind": "work_log", "target": "entry", "note": MOVE_NOTE, "data": d}
            for d in datas
        ]
        moves.append(((order.get(name, 0), -1), [(name,)], whole_records, [name], [name]))

    for name, i, present, key, digest in items:
        item = folded[name][i]
        paths = [f"{name}[{i}].{s}" for s in present]
        new = [s for s, p in zip(present, paths, strict=True) if not already(p, item[s])]
        if any(f"{name}[{i}].{s}" in rebuilt["both"] for s in new):
            _skip(plan, f, "both", _BOTH, f"{name}[{i}]")
            continue
        out: list[dict[str, Any]] = _restated(
            by_id, attached, name, i, digest, f.spec.item_subkeys[name]
        )
        if new:
            data: dict[str, Any] = {SOURCE_KEY: name, _index_key(name): i, MOVED: True}
            record: dict[str, Any] = {
                "author": AUTHOR,
                "kind": "verification",
                "target": f"field:{name}",
                "note": MOVE_NOTE,
                "value_hash": digest,
            }
            if name == "sources":
                record["source_ref"] = key
            else:
                data["item_id"] = key
            data.update({s: _json(item[s]) for s in new})
            record["data"] = data
            out.append(record)
        moves.append(
            (
                (order.get(name, 0), i),
                [(name, i, s) for s in present],
                out,
                paths,
                [f"{name}[].{s}" for s in present],
            )
        )

    for name, present, digest in maps:
        mapping = folded[name]
        paths = [f"{name}.{s}" for s in present]
        new = [s for s, p in zip(present, paths, strict=True) if not already(p, mapping[s])]
        if any(f"{name}.{s}" in rebuilt["both"] for s in new):
            _skip(plan, f, "both", _BOTH, name)
            continue
        out = _restated(by_id, attached, name, None, digest, f.spec.map_subkeys[name])
        if new:
            out.append(
                {
                    "author": AUTHOR,
                    "kind": "verification",
                    "target": f"field:{name}",
                    "note": MOVE_NOTE,
                    "value_hash": digest,
                    "data": {
                        SOURCE_KEY: name,
                        **{s: _json(mapping[s]) for s in new},
                        MOVED: True,
                    },
                }
            )
        moves.append(((order.get(name, 0), -1), [(name, s) for s in present], out, paths, paths))

    if not moves:
        return
    moves.sort(key=lambda m: m[0])
    text = f.text
    restated: list[dict[str, Any]] = []
    fresh: list[dict[str, Any]] = []
    all_paths: list[str] = []
    declared: list[str] = []
    text, found = _unset_each(text, [path for m in moves for path in m[1]])
    in_turn = iter(found)
    for _pos, unsets, out, paths, decls in moves:
        hints: dict[Any, dict[str, Any]] = {}
        for path in unsets:
            hint = next(in_turn)
            if hint is not None:
                hints[path[-1]] = {"key": path[-1], **hint}
        for record in out:
            if "supersedes" in record:
                restated.append(record)
                continue
            data = record["data"]
            if len(unsets[0]) == 1:  # a whole field: the hint on its first record
                if hints and record is out[0]:
                    data[RESTORE] = next(iter(hints.values()))
            else:
                mine = [hints[k] for k in hints if k in data]
                if mine:
                    data[RESTORE] = mine
            fresh.append(record)
        all_paths += paths
        declared += decls
    # Restated records first: in line order they come before this run's own,
    # so inline (last in, first out) puts this run's keys back first.
    plan.entries.append(EntryPlan(f, text, restated + fresh, all_paths, declared))


def _spelled_twice(plan: Plan, f: _File, field_filter: set[str]) -> set[str]:
    """The declared fields (selected by ``--field``) the file spells more
    than once, each reported once as ``spelled_twice`` (N5, #2653)."""
    from ..models.core_types import get_entry_class
    from ..schema.field_aliases import double_spellings

    entry_type = f.entry.entry_type
    found = double_spellings(f.fm, get_entry_class(entry_type), entry_type)
    declared = [(n, n) for n in f.spec.whole]
    declared += [(f"{n}[].{s}", n) for n, subs in f.spec.item_subkeys.items() for s in subs]
    declared += [(f"{n}.{s}", n) for n, subs in f.spec.map_subkeys.items() for s in subs]
    twice = {n for d, n in declared if n in found and _wanted(d, n, field_filter)}
    for name in sorted(twice):
        spellings = [".".join(p) for p in found[name]]
        _skip(
            plan, f, "spelled_twice", _TWICE, name, spellings=spellings,
            suggestion=f"pyrite qa fix -k {plan.kb} --fix-rule field_spelled_twice merges "
            "an equal pair; a pair that disagrees is a hand fix: keep one spelling",
        )  # fmt: skip
    return twice


def _leaving(item: Any, chosen: list[str]) -> list[str]:
    """The chosen sub-keys ``item`` carries with a value, in the file's order
    (an explicit null stays in the file: the file wins, B4)."""
    if not isinstance(item, Mapping):
        return []
    return [s for s in item if s in chosen and item[s] is not None]


def _restated(
    by_id: Mapping[str, dict[str, Any]],
    attached: Mapping[str, dict[str, Any]],
    name: str,
    index: int | None,
    digest: str,
    subs: tuple[str, ...],
) -> list[dict[str, Any]]:
    """The records that give an item's (or a mapping's) values now, restated
    under ``digest``, each superseding the one it restates (B3).

    A mapping's hash covers every key, so a move that takes another sub-key
    out changes it, and the records written before would read as stale. Each
    such record is appended again with the hash the mapping will have
    (:func:`_restate`). A list item's hash leaves its split list out, so an
    attached record already has ``digest`` and nothing is restated.
    ``value_hash`` stays exactly ADR-0055's."""
    out: list[dict[str, Any]] = []
    for rid, got in attached.items():
        if got.get("field") != name or got.get("index") != index or "subs" not in got:
            continue
        if by_id[rid].get("value_hash") == digest:
            continue
        out.append(_restate(by_id[rid], set(got["subs"]), digest, subs))
    return out


def _restate(
    old: Mapping[str, Any], keep: set[str], digest: str, subs: tuple[str, ...]
) -> dict[str, Any]:
    """``old`` appended again under ``digest``, holding of the declared
    sub-keys ``subs`` only ``keep`` (and their ``restore`` hints), its
    ``supersedes`` naming ``old``, which then reads as history (ADR-0055 3.2:
    a correction is a new record whose ``supersedes`` names the old one).

    ``author`` stays the old record's: it says who checked the value, and a
    restatement is a copy, not a new check (a QA count by author must not
    credit this tool). The note says it is a restatement, and of what.
    ``data.moved`` is the old record's too: set when that is a moved one, the
    marker or not (:func:`is_moved`), and never on a restated check (#3028).

    A ``restore`` that is not a list of ``move``'s hints
    (``meta_ledger.restore_hints``) is somebody's value, so it is copied as it
    stands, like any other key of ``data`` (#3035). Whatever a copy leaves out
    is in ``old``, which stays in the append-only ledger, named by
    ``supersedes``."""
    rid = old["id"]
    data = {k: v for k, v in old["data"].items() if k not in subs or k in keep}
    if is_moved(old):
        data[MOVED] = True
    hints = restore_hints(data)
    if hints is not None:
        kept = [h for h in hints if h["key"] in keep]
        if kept:
            data[RESTORE] = kept
        else:
            data.pop(RESTORE)
    record = {
        k: v
        for k, v in old.items()
        if k not in ("id", "ts", "note", "value_hash", "supersedes", "data")
    }
    was = f": {old['note']}" if old.get("note") else ""
    record.update(
        {
            "note": f"{RESTATE_NOTE} (record {rid}{was})",
            "value_hash": digest,
            "supersedes": rid,
            "data": data,
        }
    )
    return record


def _about(path: str | None, field_filter: set[str]) -> bool:
    """Whether ``--field`` selects what ``path`` (a field, or a path in it)
    is about: no filter, the field's name, or a declaration in that field."""
    if not field_filter:
        return True
    if path is None:
        return False
    name = re.split(r"[.\[]", path, maxsplit=1)[0]
    return any(
        d == name or d == _decl(path) or d.startswith((f"{name}.", f"{name}[")) and path == name
        for d in field_filter
    )


def _decl(path: str) -> str:
    """``sources[3].verified`` -> ``sources[].verified``; ``p.s`` stays."""
    return re.sub(r"\[\d+\]", "[]", path)


def _without(item: Any, keys: Iterable[str]) -> Any:
    if not isinstance(item, Mapping):
        return item
    drop = set(keys)
    return {k: v for k, v in item.items() if k not in drop}


def _hash_or_none(name: str, item: Any) -> str | None:
    try:
        return value_hash(name, item)
    except UnhashableValueError:
        return None


def _index_key(name: str) -> str:
    return {"sources": "source_index", "claims": "claim_index"}.get(name, "item_index")


def _pin(name: str) -> str | None:
    if name == "sources":
        return "Give the sources different URLs or titles, or remove the copy"
    return f"Give each item an id: pyrite kb meta pin-ids (a later release), or add `id:` by hand to the {name} items"


def _no_key(name: str) -> str:
    what = "neither a url nor a title" if name == "sources" else "no `id:`"
    return f"the item has {what}, so a record cannot name it (ADR-0055 3a.4)"


def _unhashable(_e: UnhashableValueError) -> str:
    return (
        "the value has no canonical JSON (a non-finite number, a timestamp without a zone, "
        "a non-string key...), so no record can hold it (ADR-0055 3.2)"
    )


_TIMESTAMP = "a timestamp stays in the file where present (ADR-0055 recorded decision 14)"
_NULL = (
    "the file writes this as null: that is the file's own statement (not verified, or "
    "cleared), so it stays in the file and is never moved as a value (the file wins, "
    "maintainer 2026-12-19)"
)
_EMPTY_LIST = (
    "an empty list has no items, and a list is recorded one record per item (ADR-0055 3.2), "
    "so it stays in the file"
)
_SPELLED = (
    "the file holds this field under another spelling (metadata.<field> or an alias); "
    "move moves only a key written under its own name"
)
_TWICE = (
    "the file spells this field twice, at top level and under metadata: (ADR-0051); a "
    "conversion is a write to it, so neither spelling moves until one is left"
)
_BOTH = (
    "the ledger already gives a value here and so does the file (ADR-0055 3a.6, one home "
    "per value): nothing is merged by guess"
)
_EMPTIES = (
    "every key of the mapping is declared meta, so moving them would leave an empty "
    "mapping the ledger's records could not be checked against"
)
_DUPLICATE = (
    "two items are equal in key and in value_hash, so a record could not tell them apart "
    "(ADR-0055 3a.4)"
)


# --- inline ----------------------------------------------------------------


def plan_inline(
    kb_config: Any,
    *,
    types: Iterable[str] = (),
    fields: Iterable[str] = (),
    progress: Progress = _untold,
) -> Plan:
    schema = check_kb(kb_config)
    files, plan = _scan(kb_config, schema, types, progress)
    plan.action = "inline"
    field_filter = set(fields)
    for n, f in enumerate(files):
        progress("planned", n, len(files))
        records, why = _ledger(plan, f)
        if records is None:
            assert why is not None
            _skip(plan, f, why, _REASONS[why])
            continue
        if records:
            _plan_inline_entry(plan, f, records, field_filter)
    _refuse_undetermined(plan)
    return plan


def _plan_inline_entry(
    plan: Plan, f: _File, records: list[dict[str, Any]], field_filter: set[str]
) -> None:
    folded = file_meta_fields(f.entry)
    attachments: dict[str, dict[str, Any]] = {}
    rebuilt = rebuild(
        folded, f.body, f.spec, records, ledger={"name": "", "read": True}, attachments=attachments
    )
    by_id = {r["id"]: r for r in after_boundary(records)}
    line = {rid: n for n, rid in enumerate(by_id)}

    # Already back (S4): a value the file carries that the ledger gives equal
    # once it is taken out of the read, as a run that stopped between its
    # rewrite and its record leaves it. Nothing is written for it; the inline
    # record names it, so the record reads as history.
    after, carried = _without_carried(f, folded, field_filter)
    back: dict[str, dict[str, Any]] = {}
    gives_back = rebuild(
        after, f.body, f.spec, records, ledger={"name": "", "read": True}, attachments=back
    )
    done: dict[str, set[str] | None] = {}
    done_paths: list[str] = []
    for rid, got in back.items():
        if "subs" not in got:
            name = got["field"]
            if name in carried and fo.values_equal(gives_back["fields"].get(name), folded[name]):
                done[rid] = None
                done_paths += [name] if name not in done_paths else []
            continue
        for s in got["subs"]:
            path = _path(got["field"], got.get("index"), s)
            if path in carried and fo.values_equal(
                _at(gives_back["fields"], path), _at(folded, path)
            ):
                keys = done.setdefault(rid, set())
                if keys is not None:
                    keys.add(s)
                done_paths += [path] if path not in done_paths else []

    # (line order of the record, its writes): each write is (path of the
    # mapping, key, value, hint, declaration, the record that gave it).
    writes: list[tuple[int, list[tuple[tuple[Any, ...], str, Any, Any, str, str]]]] = []
    whole = rebuilt["fields"]
    written: dict[str, set[str] | None] = {}
    for name in sorted(f.spec.whole):
        if name not in whole or not _wanted(name, name, field_filter):
            continue
        givers = [rid for rid, a in attachments.items() if a["field"] == name]
        for rid in givers:
            written[rid] = None
        hint = _whole_hint(by_id, givers)
        writes.append((line[givers[-1]], [((), name, whole[name], hint, name, givers[-1])]))
    for name, subs in f.spec.item_subkeys.items():
        items = whole.get(name)
        if not isinstance(items, list) or not isinstance(f.fm.get(name), list):
            continue
        for i, got in enumerate(items):
            chosen = [s for s in subs if s in got and _wanted(f"{name}[].{s}", name, field_filter)]
            if chosen:
                writes.append(
                    _sub_writes(attachments, by_id, line, written, (name, i), name, i, chosen, subs)
                )
    for name, subs in f.spec.map_subkeys.items():
        got = whole.get(name)
        if not isinstance(got, Mapping) or not isinstance(f.fm.get(name), Mapping):
            continue
        chosen = [s for s in subs if s in got and _wanted(f"{name}.{s}", name, field_filter)]
        if chosen:
            writes.append(
                _sub_writes(attachments, by_id, line, written, (name,), name, None, chosen, subs)
            )

    # What this run retires: each record some of whose keys it writes back,
    # or finds already back. The inline record names each by its plain id
    # (ADR-0055 3.2); the sub-keys such a record still gives, and those of a
    # record whose item's hash this run changes, are restated (S-1, ruling 2).
    retired: dict[str, set[str] | None] = {}
    for rid in {*written, *done}:
        retired[rid] = _union(written.get(rid, set()), done.get(rid, set()))
    restated = _restated_after_inline(
        f, folded, by_id, attachments, back, retired, writes, carried, done_paths
    )
    again = {r["supersedes"] for r in restated}
    for kind in ("stale", "orphaned"):
        for row in rebuilt[kind]:
            if row["id"] in retired or row["id"] in again:
                continue
            if _about(row.get("field"), field_filter):
                getattr(plan, kind).append({**_where(f.entry.id, f.rel), **row})
    for path in rebuilt["both"]:
        if _about(path, field_filter) and path not in done_paths:
            _skip(plan, f, "both", _BOTH_INLINE, path)
    for row in rebuilt["skipped"]:
        if row["reason"] == "reserved_name" and _about(row["field"], field_filter):
            _skip(
                plan, f, "reserved_name",
                _RESERVED.format(record=row["record"], ledger=plan.ledger_rel(f.entry.id)),
                row["field"], record=row["record"],
                suggestion=f"Add `{row['field']}` to the entry file by hand, once this run has "
                "put the mapping's other sub-keys back, then remove its declaration from kb.yaml",
            )  # fmt: skip

    if not writes and not retired:
        return
    # Last in, first out: the keys a move took out last go back first, so
    # each finds the key it was taken from before.
    writes.sort(key=lambda w: w[0], reverse=True)
    puts: list[_Put] = []
    paths: list[str] = []
    declared: list[str] = []
    for _line, item_writes in writes:
        for parent, key, value, hint, decl, _rid in reversed(item_writes):
            puts.append((parent, key, value, hint))
            paths.append(_show(parent, key))
            declared.append(decl)
    text = _put_each_back(f.text, puts)
    for path in done_paths:
        paths.append(path)
        declared.append(_decl(path))
    named = sorted(retired, key=line.__getitem__)
    marker = {
        "author": AUTHOR,
        "kind": "work_log",
        "target": "entry",
        "note": INLINE_NOTE,
        "verdict": "inlined",
        "data": {"inlined": named},
    }
    plan.entries.append(EntryPlan(f, text, [marker, *restated], paths, declared, inlined=named))


_RESERVED = (
    "record {record} in {ledger} holds this value under a name that is reserved now (ADR-0055 "
    "3.2), so it is not written back; the record's `data`, or the lines in its `data.restore`, "
    "still has it"
)


def _whole_hint(by_id: Mapping[str, dict[str, Any]], givers: list[str]) -> Any:
    """The ``restore`` hint for a whole field rebuilt from ``givers``: the
    last giver's, or for a list (one record per item, ADR-0055 3.2) the one
    ``move`` put on the first item it wrote; ``_put_back`` uses it only when
    the lines parse to exactly the value meant."""
    for rid in reversed(givers):
        hint = (by_id[rid].get("data") or {}).get(RESTORE)
        if isinstance(hint, Mapping):
            return hint
    return None


def _restated_after_inline(
    f: _File,
    folded: Mapping[str, Any],
    by_id: Mapping[str, dict[str, Any]],
    attachments: Mapping[str, dict[str, Any]],
    back: Mapping[str, dict[str, Any]],
    retired: Mapping[str, set[str] | None],
    writes: list[tuple[int, list[tuple[tuple[Any, ...], str, Any, Any, str, str]]]],
    carried: set[str],
    done_paths: list[str],
) -> list[dict[str, Any]]:
    """The records that must be appended again after this inline, each
    superseding the one it restates (:func:`_restate`), under the hash the
    item (or mapping) will have once this run's writes are in the file:

    - a record this run retires that still gives sub-keys it does not write
      back (``inline --field``): the rest, as a new record (ruling 2);
    - a record that gives another sub-key of a mapping this run writes to:
      the mapping's hash changes (B3's rule, run the other way).

    A run that stopped after rewriting the file and before appending (S-1)
    left the file holding values the ledger gives equal (``done_paths``), and
    every record about such a mapping reads as stale. For an item or mapping
    with such a value, the records that attach once the values back are
    taken out of the read (``back``) count as giving it, so the re-run
    restates them and the item's other values read again. A sub-key the file
    carries otherwise is the file's and is never restated."""
    added: dict[tuple[Any, ...], dict[str, Any]] = {}
    for _line, item_writes in writes:
        for parent, key, value, _hint, _decl, _rid in item_writes:
            if parent:
                added.setdefault(parent, {})[key] = value
    recovered = {_parent_of(p) for p in done_paths}
    gives: dict[tuple[Any, ...], dict[str, set[str]]] = {}
    for source, use in ((attachments, None), (back, recovered)):
        for rid, got in source.items():
            if "subs" not in got:
                continue
            parent = (got["field"],) if got.get("index") is None else (got["field"], got["index"])
            if use is not None and parent not in use:
                continue
            gives.setdefault(parent, {}).setdefault(rid, set()).update(got["subs"])
    out: list[dict[str, Any]] = []
    for parent, by_record in gives.items():
        if parent not in added and not any(rid in retired for rid in by_record):
            continue
        name = parent[0]
        if len(parent) == 2:
            item: Any = {**folded[name][parent[1]], **added.get(parent, {})}
            digest = _hash_or_none(name, item)
            subs = f.spec.item_subkeys[name]
        else:
            try:
                digest = field_hash(name, {**folded[name], **added.get(parent, {})})
            except UnhashableValueError:
                digest = None
            subs = f.spec.map_subkeys[name]
        if digest is None:
            continue
        in_file = {p.rsplit(".", 1)[1] for p in carried if _parent_of(p) == parent}
        for rid in sorted(by_record, key=list(by_id).index):
            back_keys = retired.get(rid, set())
            if back_keys is None:
                continue
            keep = by_record[rid] - back_keys - set(added.get(parent, {})) - in_file
            if not keep:
                continue
            if rid not in retired and by_id[rid].get("value_hash") == digest:
                continue
            out.append(_restate(by_id[rid], keep, digest, subs))
    return out


def _parent_of(path: str) -> tuple[Any, ...]:
    """``f[i].s`` -> ``(f, i)``; ``f.s`` -> ``(f,)``."""
    match = re.fullmatch(r"(?P<f>[^.\[]+)(?:\[(?P<i>\d+)\])?\..+", path)
    if match is None:
        return (path,)
    return (match["f"],) if match["i"] is None else (match["f"], int(match["i"]))


def _union(a: set[str] | None, b: set[str] | None) -> set[str] | None:
    return None if a is None or b is None else a | b


def _sub_writes(
    attachments: Mapping[str, dict[str, Any]],
    by_id: Mapping[str, dict[str, Any]],
    line: Mapping[str, int],
    written: dict[str, set[str] | None],
    parent: tuple[Any, ...],
    name: str,
    index: int | None,
    chosen: list[str],
    subs: tuple[str, ...],
) -> tuple[int, list[tuple[tuple[Any, ...], str, Any, Any, str, str]]]:
    """The writes that put an item's (``index``) or a mapping's chosen
    sub-keys back, each with the hint of the record that gave it last, in
    the order the records were written; and what each record had written."""
    last_by_sub: dict[str, str] = {}
    for rid, a in attachments.items():
        if a["field"] == name and a.get("index") == index and "subs" in a:
            for s in a["subs"]:
                last_by_sub[s] = rid
    order = sorted(
        chosen, key=lambda s: (line[last_by_sub[s]], _restore_pos(by_id[last_by_sub[s]], s, subs))
    )
    got = []
    decl = f"{name}[]." if index is not None else f"{name}."
    for s in order:
        rid = last_by_sub[s]
        keys = written.setdefault(rid, set())
        if keys is not None:
            keys.add(s)
        value = _given(by_id[rid], s)
        got.append((parent, s, value, _hint_for(by_id[rid], s), decl + s, rid))
    return max(line[last_by_sub[s]] for s in chosen), got


def _given(record: Mapping[str, Any], sub: str) -> Any:
    return (record.get("data") or {})[sub]


def _without_carried(
    f: _File, folded: dict[str, Any], field_filter: set[str]
) -> tuple[dict[str, Any], set[str]]:
    """``folded`` less every declared value the file carries (a null kept),
    and those values' paths: the read of the file had they not been there."""
    after = dict(folded)
    carried: set[str] = set()
    for name in f.spec.whole:
        if name in f.fm and f.fm[name] is not None and _wanted(name, name, field_filter):
            after.pop(name, None)
            carried.add(name)
    for name, subs in f.spec.item_subkeys.items():
        values = folded.get(name) if name in f.fm else None
        if not isinstance(values, list):
            continue
        new = list(values)
        for i, item in enumerate(values):
            out = [
                s
                for s in _leaving(item, list(subs))
                if _wanted(f"{name}[].{s}", name, field_filter)
            ]
            if out:
                new[i] = _without(item, out)
                carried |= {f"{name}[{i}].{s}" for s in out}
        after[name] = new
    for name, subs in f.spec.map_subkeys.items():
        mapping = folded.get(name) if name in f.fm else None
        if isinstance(mapping, Mapping):
            out = [
                s
                for s in _leaving(mapping, list(subs))
                if _wanted(f"{name}.{s}", name, field_filter)
            ]
            if out:
                after[name] = _without(mapping, out)
                carried |= {f"{name}.{s}" for s in out}
    return after, carried


_MISSING = object()


def _path(name: str, index: int | None, sub: str) -> str:
    return f"{name}[{index}].{sub}" if index is not None else f"{name}.{sub}"


def _at(fields: Mapping[str, Any], path: str) -> Any:
    """The value at ``path`` (``f``, ``f[i].s``, ``f.s``) in ``fields``, or
    ``_MISSING``."""
    match = re.fullmatch(r"(?P<f>[^.\[]+)(?:\[(?P<i>\d+)\])?(?:\.(?P<s>.+))?", path)
    if match is None or match["f"] not in fields:
        return _MISSING
    value = fields[match["f"]]
    if match["i"] is not None:
        i = int(match["i"])
        if not isinstance(value, list) or i >= len(value):
            return _MISSING
        value = value[i]
    if match["s"] is not None:
        if not isinstance(value, Mapping) or match["s"] not in value:
            return _MISSING
        value = value[match["s"]]
    return value


def _restore_pos(record: Mapping[str, Any], sub: str, subs: tuple[str, ...]) -> int:
    """Where ``move`` took ``sub`` out among the record's keys: its place in
    the record's restore list, so ``inline`` puts them back in reverse."""
    restore = (record.get("data") or {}).get(RESTORE)
    if isinstance(restore, list):
        keys = [h.get("key") for h in restore if isinstance(h, dict)]
        if sub in keys:
            return keys.index(sub)
    return len(subs) + subs.index(sub)


_BOTH_INLINE = (
    "the file already carries this value (an explicit null included), so the ledger's is "
    "not written over it: the file wins (ADR-0055 3.5)"
)


def _show(parent: tuple[Any, ...], key: str) -> str:
    out = ""
    for seg in parent:
        out += f"[{seg}]" if isinstance(seg, int) else (f".{seg}" if out else str(seg))
    return f"{out}.{key}" if out else key


def _hint_for(record: Mapping[str, Any], sub: str) -> dict[str, Any] | None:
    restore = (record.get("data") or {}).get(RESTORE)
    if isinstance(restore, list):
        return next((h for h in restore if isinstance(h, dict) and h.get("key") == sub), None)
    return restore if isinstance(restore, dict) else None


#: One value to put back: the path of its mapping, its key, the value, its hint.
_Put = tuple[tuple[Any, ...], str, Any, Any]


def _put_each_back(text: str, puts: list[_Put]) -> str:
    """``text`` with each of ``puts`` put back in turn (:func:`_put_back`):
    for a fixed number of parses where every hint can be shown to be the one
    used (#3026), else one at a time."""
    at_once = _restore_in_turn(text, puts)
    if at_once is not None:
        return at_once
    for parent, key, value, hint in puts:
        text = _put_back(text, parent, key, value, hint)
    return text


def _hint_lines(hint: Any) -> tuple[str, str | None, str] | None:
    """A ``restore`` hint's ``(text, before, between)``, or None when it is
    not one ``move`` could have written."""
    if not isinstance(hint, Mapping):
        return None
    chunk, before, between = hint.get("text"), hint.get("before"), hint.get("between")
    if not isinstance(chunk, str) or not isinstance(between, str) or not chunk:
        return None
    if before is not None and not isinstance(before, str):
        return None
    return chunk, before, between


@dataclass
class _Mapping:
    """Where a mapping's keys and its end are, in the text as the first
    ``seen`` insertions of :func:`_insert_in_turn` left it."""

    keys: dict[Any, int]
    end: int
    seen: int = 0


def _insert_in_turn(text: str, puts: list[_Put], hints: list[tuple[str, str | None, str]]) -> str:
    """``text`` with each hint's lines inserted where it says, by offsets
    from one parse; ``text`` itself when one has no place. It only proposes:
    :func:`_restore_in_turn` checks every step."""
    parents = list(dict.fromkeys(put[0] for put in puts))
    mappings = {
        parent: None if layout is None else _Mapping(dict(layout[0]), layout[1])
        for parent, layout in zip(
            parents, fo.mapping_layouts(text, _span(text), parents), strict=True
        )
    }
    full = text
    inserted: list[tuple[int, int, tuple[Any, ...]]] = []
    lowest = len(text)
    for (parent, key, _value, _h), (chunk, before, between) in zip(puts, hints, strict=True):
        mapping = mappings[parent]
        if mapping is None:
            return text
        if lowest <= mapping.end:  # else every insertion so far was after it
            for at, length, into in inserted[mapping.seen :]:
                mapping.keys = {k: o + length if o >= at else o for k, o in mapping.keys.items()}
                if mapping.end > at or (mapping.end == at and into == parent):
                    mapping.end += length
        mapping.seen = len(inserted)
        anchor = mapping.end if before is None else mapping.keys.get(before)
        if anchor is None or anchor < len(between):
            return text
        at = anchor - len(between)
        full = full[:at] + chunk + full[at:]
        inserted.append((at, len(chunk), parent))
        lowest = min(lowest, at)
        # shifted with the rest when this mapping is next read
        mapping.keys = {k: o + len(chunk) if o >= at else o for k, o in mapping.keys.items()}
        mapping.keys[key] = at + len(chunk) - len(chunk.lstrip(" "))
        mapping.end += len(chunk)
        mapping.seen = len(inserted)
    return full


def _restore_in_turn(text: str, puts: list[_Put]) -> str | None:
    """What :func:`_restore` gives for each of ``puts`` in turn, or None when
    this cannot show that it takes every hint.

    The proof runs backwards: unsetting the same keys from the last text, the
    last put back first, must pass through each text in between.
    ``fo.unset_in_turn`` then says of each that it parses to the values of
    the next less that key, and where the key that followed it is, which is
    what :func:`_restore` parses a text to learn."""
    hints = [lines for put in puts if (lines := _hint_lines(put[3])) is not None]
    if not puts or len(hints) < len(puts):
        return None
    try:
        full = _insert_in_turn(text, puts, hints)
    except fo.OperationRefusedError:  # a path that names two keys
        return None
    split = split_frontmatter(full)
    if full == text or not isinstance(split, Frontmatter):
        return None
    span = _span(full)
    unset = fo.unset_in_turn(full, [(*put[0], put[1]) for put in reversed(puts)], span)
    if unset is None or unset[0] != text:
        return None
    now = full
    steps = zip(unset[1], reversed(puts), reversed(hints), strict=True)
    for cut, (_parent, _key, value, _h), (chunk, before, between) in steps:
        less = now[: cut.start] + now[cut.start + cut.length :]
        at = cut.anchor - len(between)
        if (
            cut.before != before
            or at < span.start
            or less[at : cut.anchor] != between
            or less[:at] + chunk + less[at:] != now
            or not fo.values_equal(cut.value, value)
        ):
            return None
        now = less
    return full


def _put_back(text: str, parent: tuple[Any, ...], key: str, value: Any, hint: Any) -> str:
    """``text`` with ``key: value`` added to the mapping at ``parent``: the
    hint's exact lines where it says, when the result parses to exactly that,
    with ``key`` before the key the hint names; else a value-level edit."""
    restored = _restore(text, parent, key, value, hint)
    if restored is not None:
        return restored
    span = _span(text)
    op = fo.Set((key,), value) if not parent else fo.AddSubkey(parent, key, value)
    new, _ = fo.apply(text, [op], span)
    return new


def _restore(text: str, parent: tuple[Any, ...], key: str, value: Any, hint: Any) -> str | None:
    lines = _hint_lines(hint)
    if lines is None:
        return None
    chunk, before, between = lines
    span = _span(text)
    layout = fo.mapping_layout(text, span, parent)
    if layout is None:
        return None
    keys, end = layout
    if before is None:
        anchor = end
    else:
        hits = [o for k, o in keys if k == before]
        if len(hits) != 1:
            return None
        anchor = hits[0]
    at = anchor - len(between)
    if at < span.start or text[at:anchor] != between:
        return None
    candidate = text[:at] + chunk + text[at:]
    # ``before: None`` is the mapping's end, or a null key after these lines.
    at_end = before is None and not any(k is None and o >= at for k, o in keys)
    expected = _expected(text, parent, key, value, before, at_end)
    if expected is None:
        return None
    try:
        got = load_frontmatter(candidate)
    except FrontmatterError:  # a hint that does not parse is not used
        return None
    if got is None or got[1] != load_frontmatter(text)[1]:  # type: ignore[index]
        return None
    # ADR-0042 decision 3's equality: a record holds a timestamp as its JSON
    # string, the YAML load gives a datetime; they are the same value.
    if not fo.values_equal(got[0], expected) or not _same_order(got[0], expected, parent):
        return None
    return candidate


def _expected(
    text: str, parent: tuple[Any, ...], key: str, value: Any, before: str | None, at_end: bool
) -> dict[str, Any] | None:
    parsed = load_frontmatter(text)
    if parsed is None:
        return None
    data = parsed[0]  # a fresh parse, ours to change (a deepcopy drops a TimeStamp's zone)
    holder: Any = data
    for seg in parent:
        holder = holder[seg]
    if not isinstance(holder, dict) or key in holder:
        return None
    items = list(holder.items())
    at = next((n for n, (k, _v) in enumerate(items) if k == before and not at_end), len(items))
    items.insert(at, (key, value))
    holder.clear()
    holder.update(items)
    return data


def _same_order(a: Any, b: Any, parent: tuple[Any, ...]) -> bool:
    """Whether the keys of each mapping from the top down to ``parent`` are
    in the same order in ``a`` and ``b``: the restored key landed where it
    was. Nothing inside the restored value is compared for order: a record
    holds it as canonical JSON (keys sorted, ADR-0055 3.2), while the hint's
    lines keep the file's order, which is the order wanted."""
    for seg in (*parent, None):
        if isinstance(a, Mapping) and isinstance(b, Mapping) and list(a) != list(b):
            return False
        if seg is None:
            return True
        try:
            a, b = a[seg], b[seg]
        except (KeyError, IndexError, TypeError):
            return False
    return True


# --- running it ------------------------------------------------------------


def dirty_files(root: Path, rels: list[str]) -> list[str] | None:
    """Which of ``rels`` (KB-relative) git lists as changed, staged or
    untracked; None when the KB is in no git repository. A listing git cannot
    give is a refusal, never a clean tree."""
    from .git_service import GitService

    if GitService.in_repository(root) is False:
        return None
    status = GitService.get_status(root)
    if status is None:
        raise PyriteError(
            "Could not read the KB's git status, so the files to be rewritten cannot be "
            "checked for uncommitted changes; nothing was written"
        )
    changed = {*status["staged"], *status["unstaged"], *status["untracked"]}
    return sorted(r for r in rels if r in changed)


def execute(
    plan: Plan,
    *,
    dry_run: bool,
    commit: bool,
    identity: Any = None,
    progress: Progress = _untold,
) -> dict[str, Any]:
    """Write the plan (unless ``dry_run``) and say what happened.

    Everything that would refuse the run is decided before the first write:
    a read-only KB, uncommitted changes in a file it would rewrite, no git
    repository for a commit, and what would refuse the commit itself (an
    operation in progress, a path git cannot commit). A ledger git ignores
    (ADR-0055 3.3, the owner's choice) is written and left out of the
    commit, and named under ``not_committed``.

    **A run that stops partway** (the disk fails, a file changed after the
    plan read it, git fails to commit) raises an error naming every file it
    wrote so far. Each was clean before the run (the dirty check), so the
    state is defined: either commit those files and run the same command
    again, which finishes what is left (a value already in the ledger and
    still in the file leaves the file with no new record; one already back
    in the file is named by the inline record), or undo with git (``git
    restore --staged --worktree`` the listed files, and delete a new ledger
    git does not track)."""
    plan.kb_config.refuse_writes()  # a read-only KB: before any write or git run
    from ..storage.entry_writer import publish_entry_text
    from ..storage.meta_append import append_records
    from .git_service import GitService

    written = plan.files_written()
    dirty = dirty_files(plan.kb_root, written) if written else []
    in_git = dirty is not None
    # A dry run refuses as the real run would (docs/json-contracts.md, "Exit
    # codes (CLI)"), so its answer is what the run will do.
    if written and commit and not in_git:
        raise NotAGitRepoError(plan.kb, None)
    if written and dirty:
        raise MetaConversionRefusedError(
            f"{len(dirty)} file(s) this {plan.action} would rewrite have uncommitted "
            f"changes: {', '.join(dirty)}; nothing was written",
            suggestion="Commit or stash those changes first, then run again",
        )
    ignored: list[str] = []
    if written and in_git:
        found = GitService.ignored_paths(plan.kb_root, written)
        if found is None:
            raise PyriteError(
                "Could not ask git which files it ignores, so the commit cannot be "
                "planned; nothing was written"
            )
        ignored = found
    to_commit = [p for p in written if p not in ignored]
    if to_commit and commit:
        blocker = GitService.commit_blocker(plan.kb_root, to_commit)
        if blocker is not None:
            raise MetaConversionRefusedError(
                f"The {plan.action} could not be committed: {blocker}; nothing was written",
                suggestion="Fix that first, or run with --no-commit and commit the files yourself",
            )
    done: list[str] = []
    if not dry_run and written:
        try:
            for n, e in enumerate(plan.entries):
                progress("written", n, len(plan.entries))
                entry_id = e.file.entry.id
                ledger = plan.ledger_rel(entry_id)
                if plan.action == "move" and e.records:
                    e.records = append_records(
                        plan.kb_root, plan.schema, entry_id, e.records, live_ids=plan.live_ids
                    )
                    done.append(ledger)
                if e.new_text != e.file.text:
                    # The one publish of an update: refused, nothing written,
                    # if the file no longer holds the bytes the plan read.
                    publish_entry_text(
                        e.file.location, e.new_text, expect=e.file.raw, root=plan.kb_root
                    )
                    done.append(e.file.rel)
                if plan.action == "inline" and e.records:
                    e.records = append_records(
                        plan.kb_root, plan.schema, entry_id, e.records, live_ids=plan.live_ids
                    )
                    done.append(ledger)
        except (PyriteError, OSError) as exc:
            raise _stopped(plan, done, exc) from exc
    committed: dict[str, Any] | None = None
    if not dry_run and to_commit and commit:
        ok, result = GitService.commit(
            plan.kb_root,
            _message(plan),
            paths=to_commit,
            identity=identity,
            all_or_nothing=True,
        )
        if not ok:
            raise _stopped(plan, done, None, str(result.get("error") or "unknown error"))
        committed = {"commit": result.get("commit_hash"), "files": result.get("files", [])}
    return report(
        plan, dry_run=dry_run, committed=committed, dirty=dirty or [], not_committed=ignored
    )


def _stopped(
    plan: Plan, done: list[str], exc: BaseException | None, why: str | None = None
) -> PyriteError:
    """The error for a run that stopped after writing ``done``: it names
    each file, and the two ways back to a clean state (``execute``)."""
    if why is None:
        why = public_text(exc) if exc is not None else "unknown error"
    written = ", ".join(dict.fromkeys(done)) or "none"
    return PyriteError(
        f"The {plan.action} stopped partway ({why}). Files written so far: {written}. "
        f"Commit them (pyrite kb commit, or git) and run pyrite kb meta {plan.action} "
        "again to finish, or restore them with git to undo"
    )


def _message(plan: Plan) -> str:
    counts = _per_field(plan)
    what = ", ".join(f"{k} ({v['values']})" for k, v in sorted(counts.items()))
    verb = "Move" if plan.action == "move" else "Inline"
    where = (
        "out of the entry files into .kb/meta/"
        if plan.action == "move"
        else ("from .kb/meta/ back into the entry files")
    )
    return f"{verb} declared meta {where}: {what}\n\npyrite kb meta {plan.action}, {len(plan.entries)} entries"


def _per_field(plan: Plan) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, Any]] = {}
    for e in plan.entries:
        for decl in set(e.declared):
            out.setdefault(decl, {"entries": 0, "values": 0})["entries"] += 1
        for decl in e.declared:
            out[decl]["values"] += 1
    return out


def report(
    plan: Plan,
    *,
    dry_run: bool,
    committed: dict[str, Any] | None,
    dirty: list[str],
    not_committed: list[str] | None = None,
) -> dict[str, Any]:
    entries = []
    for e in plan.entries:
        row: dict[str, Any] = {
            **_where(e.file.entry.id, e.file.rel),
            "ledger": plan.ledger_rel(e.file.entry.id),
            "fields": e.converted,
        }
        if plan.action == "move":
            row["records"] = len(e.records) if dry_run else [r["id"] for r in e.records]
        else:
            row["records_inlined"] = e.inlined
        entries.append(row)
    return {
        "kb": plan.kb,
        "action": plan.action,
        "dry_run": dry_run,
        "fields": _per_field(plan),
        "entries": entries,
        "skipped": plan.skipped,
        "kept": plan.kept,
        "stale": plan.stale,
        "orphaned": plan.orphaned,
        "uncommitted": dirty,
        "files": plan.files_written(),
        "committed": committed,
        "not_committed": list(not_committed or []),
    }
