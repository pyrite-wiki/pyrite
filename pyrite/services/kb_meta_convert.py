"""``pyrite kb meta move`` and ``inline``: declared meta out of the files, and back (#2571).

ADR-0055 3a.7, phase 3. ``move`` takes the values a KB has declared meta
(its effective ``meta_fields``: whole fields, and ``field[].sub`` /
``field.sub`` keys, the never-meta fields' only on their closed split lists)
out of the entry files and appends them to the entries' ledgers under
``.kb/meta/`` (``storage.meta_append``, the one writer). ``inline`` writes the
current ledger values back into the files. Neither runs on its own: no
upgrade, ``index`` command or other write calls this module.

**What moves.** Only a key the file carries under its own name (a value in
another spelling, ``metadata.k`` or an alias, is reported, not moved). Never:

- a timestamp (``created_at``, ``updated_at``): recorded decision 14 keeps
  them in the file where present; reported under ``kept``, not a failure;
- an item with no key, two items equal in key and hash, or a value with no
  canonical JSON (ADR-0055 3.2, 3a.4): skipped, reported, the report naming
  ``pin-ids`` for the first two;
- a value the ledger already gives (3a.6, one home per value): skipped and
  reported under ``both``.

**What inlines.** Only what the rebuild gives as current (3a.4): a whole
field's rebuilt value, and each item sub-key an attached record supplies.
Stale and orphaned records stay in the ledger and are reported. A key the
file carries, an explicit null included, is never overwritten (the file
wins, maintainer 2026-12-19); it is reported under ``both``. Afterwards one
``work_log`` record with ``verdict: "inlined"`` names the records written
back, so they read as history (``meta_ledger.rebuild``).

**The records.** A whole field is one ``work_log`` record about the entry,
``data.source_key`` the field, ``data.shape: "value"`` and ``data.value``
its value, no hash (3.2). An item's moved sub-keys are one ``verification``
record, ``target: field:<name>``, keyed by ``source_ref`` (a source) or
``data.item_id``, with the item's ``value_hash`` and its position
(``data.source_index``, ``data.claim_index`` or ``data.item_index``).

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
commits). It appends ledger records before it rewrites a file (``move``),
and rewrites the file before it appends the inline record (``inline``), so a
crash between the two leaves the value in both places, which the next run
reports, never in neither.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..exceptions import FrontmatterError, NotAGitRepoError, PyriteError, ValidationError
from ..schema.meta_fields import (
    MetaSpec,
    UnhashableValueError,
    _opted_in_at_all,
    canonical_json,
    meta_spec_for,
    value_hash,
)
from ..schema.meta_ledger import (
    SHAPE_VALUE,
    _hash_text,
    after_boundary,
    file_meta_fields,
    item_key,
    ledger_name,
    ledger_path,
    meta_format_known,
    named_exactly,
    open_ledger,
    parse_ledger,
    rebuild,
    sharing_ids,
)
from ..storage import file_operations as fo
from ..utils.frontmatter import Frontmatter, load_frontmatter, split_frontmatter

#: Recorded decision 14: stay in the file where present, never recorded.
TIMESTAMPS = ("created_at", "updated_at")
AUTHOR = "pyrite kb meta"
MOVE_NOTE = "moved out of the entry file by pyrite kb meta move"
INLINE_NOTE = "written back into the entry file by pyrite kb meta inline"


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
    live_ids: set[str] = field(default_factory=set)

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
    if not _opted_in_at_all(schema):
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


def _scan(kb_config: Any, schema: Any, types: Iterable[str]) -> tuple[list[_File], Plan]:
    from ..storage.repository import KBRepository
    from ..utils.kb_files import KBFiles

    repo = KBRepository(kb_config)
    kb_root = repo.path
    plan = Plan(action="", kb=kb_config.name, kb_root=kb_root, schema=schema, kb_config=kb_config)
    wanted_types = set(types)
    files: list[_File] = []
    for path in sorted(repo.list_files()):
        rel = path.relative_to(kb_root).as_posix()
        try:
            raw = KBFiles(kb_root).read_bytes(path)
            if raw is None:
                continue
            text = raw.decode("utf-8")
            entry = repo.load_entry_from_bytes(path, raw)
        except (PyriteError, OSError, UnicodeDecodeError, ValueError):
            plan.skipped.append(
                {**_where(None, rel), "reason": "unreadable", "message": _UNREADABLE}
            )
            continue
        plan.live_ids.add(entry.id)
        spec = meta_spec_for(schema, entry.entry_type)
        if spec is None or (wanted_types and entry.entry_type not in wanted_types):
            continue
        parsed = load_frontmatter(text)
        if parsed is None:
            continue
        fm, body = parsed
        files.append(_File(path, rel, raw, text, entry, spec, fm, body))
    return files, plan


_UNREADABLE = "Pyrite cannot read this file as an entry, so it is not converted"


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


def _wanted(declared: str, name: str, field_filter: set[str]) -> bool:
    """Whether ``--field`` selects a declaration: its name, or its field."""
    return not field_filter or declared in field_filter or name in field_filter


def _json(value: Any) -> Any:
    """``value`` as the JSON a record holds (ADR-0055 3.2's mapping)."""
    return json.loads(canonical_json(value))


_REASONS = {
    "shared_by_case": "another live id shares this entry's ledger by letter case; no meta is "
    "recorded for either (ADR-0055 3.2): rename one",
    "ledger_unreadable": "the entry's ledger under .kb/meta/ cannot be read",
}


# --- move ------------------------------------------------------------------


def _top_order(text: str) -> dict[str, int]:
    layout = fo.mapping_layout(text, _span(text))
    return {str(k): i for i, (k, _o) in enumerate(layout[0])} if layout else {}


def _unset_with_hint(text: str, path: tuple[Any, ...]) -> tuple[str, dict[str, Any] | None]:
    """``text`` with the pair at ``path`` unset (a value-level edit), and the
    hint that puts its exact lines back: ``{"text", "before", "between"}``,
    ``before`` the key that follows it now (None: the mapping's end) and
    ``between`` the text from where the lines were to that key."""
    span = _span(text)
    new, _ = fo.apply(text, [fo.Unset(path)], span)
    removed = len(text) - len(new)
    # Where the lines went: any point between the common prefix's end and the
    # common suffix's start gives the same text (``status_change_log`` before
    # ``sources`` shares its first letter), so take a line start among them.
    hi = next((i for i in range(len(new)) if new[i] != text[i]), len(new))
    lo = hi
    while lo > 0 and text[lo - 1] == text[lo - 1 + removed] and new[lo - 1] != "\n":
        lo -= 1
    start = lo if lo == 0 or new[lo - 1] == "\n" else hi
    chunk = text[start : start + removed]
    if text[:start] + text[start + removed :] != new:
        return new, None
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
    if anchor is None or anchor < start:
        return new, None
    return new, {"text": chunk, "before": following, "between": new[start:anchor]}


def plan_move(kb_config: Any, *, types: Iterable[str] = (), fields: Iterable[str] = ()) -> Plan:
    schema = check_kb(kb_config)
    files, plan = _scan(kb_config, schema, types)
    plan.action = "move"
    field_filter = set(fields)
    for f in files:
        records, why = _ledger(plan, f)
        if records is None:
            assert why is not None
            _skip(plan, f, why, _REASONS[why])
            continue
        _plan_move_entry(plan, f, records, field_filter)
    return plan


def _plan_move_entry(
    plan: Plan, f: _File, records: list[dict[str, Any]], field_filter: set[str]
) -> None:
    folded = file_meta_fields(f.entry)
    rebuilt = rebuild(folded, f.body, f.spec, records, ledger={"name": "", "read": True})
    order = _top_order(f.text)
    # Each move is (document position, unset paths, record builder, paths, declarations).
    moves: list[tuple[tuple[int, int], list[tuple[Any, ...]], dict[str, Any], list[str], str]] = []

    for name in sorted(f.spec.whole):
        if not _wanted(name, name, field_filter):
            continue
        if name not in f.fm:
            if name in folded:
                _skip(plan, f, "spelled_otherwise", _SPELLED, name)
            continue
        if name in TIMESTAMPS:
            plan.kept.append(
                {
                    **_where(f.entry.id, f.rel),
                    "field": name,
                    "reason": "timestamp",
                    "message": "a timestamp stays in the file where present (ADR-0055 "
                    "recorded decision 14)",
                }
            )
            continue
        if name in rebuilt["fields"] or name in rebuilt["both"]:
            _skip(plan, f, "both", _BOTH, name)
            continue
        try:
            value = _json(folded.get(name, f.fm[name]))
        except UnhashableValueError as e:
            _skip(plan, f, "unhashable", _unhashable(e), name)
            continue
        record: dict[str, Any] = {
            "author": AUTHOR,
            "kind": "work_log",
            "target": "entry",
            "note": MOVE_NOTE,
            "data": {"source_key": name, "shape": SHAPE_VALUE, "value": value},
        }
        moves.append(((order.get(name, 0), -1), [(name,)], record, [name], name))

    for name, subs in f.spec.item_subkeys.items():
        chosen = [s for s in subs if _wanted(f"{name}[].{s}", name, field_filter)]
        if not chosen:
            continue
        items = folded.get(name) if name in f.fm else None
        if not isinstance(items, list):
            if name not in f.fm and isinstance(folded.get(name), list):
                if any(isinstance(i, Mapping) and set(chosen) & set(i) for i in folded[name]):
                    _skip(plan, f, "spelled_otherwise", _SPELLED, name)
            continue
        # A record's hash is the item's as the file will hold it, the moved
        # sub-keys gone (the read hashes the item it finds, 3.2).
        keyed = [
            (item_key(name, item), _hash_or_none(name, _without(item, chosen))) for item in items
        ]
        for i, item in enumerate(items):
            if not isinstance(item, Mapping):
                continue
            present = [s for s in item if s in chosen]  # in the file's order
            if not present:
                continue
            paths = [f"{name}[{i}].{s}" for s in present]
            key, digest = keyed[i]
            if key is None:
                _skip(plan, f, "no_key", _no_key(name), f"{name}[{i}]", suggestion=_pin(name))
                continue
            if digest is None:
                try:
                    value_hash(name, _without(item, chosen))
                except UnhashableValueError as e:
                    _skip(plan, f, "unhashable", _unhashable(e), f"{name}[{i}]")
                continue
            if keyed.count((key, digest)) > 1:
                _skip(
                    plan, f, "duplicate", _DUPLICATE, f"{name}[{i}]", key=key,
                    suggestion=_pin(name),
                )  # fmt: skip
                continue
            if any(p in rebuilt["both"] for p in paths) or _attached(rebuilt, name, i, present):
                _skip(plan, f, "both", _BOTH, f"{name}[{i}]")
                continue
            try:
                values = {s: _json(item[s]) for s in present}
            except UnhashableValueError as e:
                _skip(plan, f, "unhashable", _unhashable(e), f"{name}[{i}]")
                continue
            data: dict[str, Any] = {"source_key": name, _index_key(name): i}
            record = {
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
            data.update(values)
            record["data"] = data
            moves.append(
                (
                    (order.get(name, 0), i),
                    [(name, i, s) for s in present],
                    record,
                    paths,
                    f"{name}[].",
                )
            )

    for name, subs in f.spec.map_subkeys.items():
        chosen = [s for s in subs if _wanted(f"{name}.{s}", name, field_filter)]
        mapping = folded.get(name) if name in f.fm else None
        if not chosen or not isinstance(mapping, Mapping):
            continue
        present = [s for s in mapping if s in chosen]  # in the file's order
        if not present:
            continue
        if len(present) == len(mapping):
            _skip(plan, f, "empties_mapping", _EMPTIES, name)
            continue
        paths = [f"{name}.{s}" for s in present]
        if any(p in rebuilt["both"] for p in paths) or name in rebuilt["fields"]:
            _skip(plan, f, "both", _BOTH, name)
            continue
        try:
            remaining = {k: v for k, v in mapping.items() if k not in present}
            digest = _hash_text(remaining)
            values = {s: _json(mapping[s]) for s in present}
        except UnhashableValueError as e:
            _skip(plan, f, "unhashable", _unhashable(e), name)
            continue
        record = {
            "author": AUTHOR,
            "kind": "verification",
            "target": f"field:{name}",
            "note": MOVE_NOTE,
            "value_hash": digest,
            "data": {"source_key": name, **values},
        }
        moves.append(
            ((order.get(name, 0), -1), [(name, s) for s in present], record, paths, f"{name}.")
        )

    if not moves:
        return
    moves.sort(key=lambda m: m[0])
    text = f.text
    out_records: list[dict[str, Any]] = []
    all_paths: list[str] = []
    declared: list[str] = []
    for _pos, unsets, record, paths, decl in moves:
        hints: list[dict[str, Any]] = []
        for path in unsets:
            text, hint = _unset_with_hint(text, path)
            if hint is not None:
                hints.append({"key": path[-1], **hint})
        if len(unsets) == 1 and len(path) == 1:
            if hints:
                record["data"]["restore"] = hints[0]
        elif hints:
            record["data"]["restore"] = hints
        out_records.append(record)
        all_paths += paths
        declared += [_decl(p) if decl.endswith(".") else p for p in paths]
    plan.entries.append(EntryPlan(f, text, out_records, all_paths, declared))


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


def _attached(rebuilt: dict[str, Any], name: str, i: int, subs: list[str]) -> bool:
    items = rebuilt["fields"].get(name)
    return isinstance(items, list) and i < len(items) and bool(set(items[i]) & set(subs))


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


_SPELLED = (
    "the file holds this field under another spelling (metadata.<field> or an alias); "
    "move moves only a key written under its own name"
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


def plan_inline(kb_config: Any, *, types: Iterable[str] = (), fields: Iterable[str] = ()) -> Plan:
    schema = check_kb(kb_config)
    files, plan = _scan(kb_config, schema, types)
    plan.action = "inline"
    field_filter = set(fields)
    for f in files:
        records, why = _ledger(plan, f)
        if records is None:
            assert why is not None
            _skip(plan, f, why, _REASONS[why])
            continue
        if records:
            _plan_inline_entry(plan, f, records, field_filter)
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
    for kind in ("stale", "orphaned"):
        for row in rebuilt[kind]:
            if _about(row.get("field"), field_filter):
                getattr(plan, kind).append({**_where(f.entry.id, f.rel), **row})
    for path in rebuilt["both"]:
        if not _about(path, field_filter):
            continue
        _skip(plan, f, "both", _BOTH_INLINE, path)

    # (line order of the record, its writes): each write is (path of the
    # mapping, key, value, hint, declaration).
    writes: list[tuple[int, list[tuple[tuple[Any, ...], str, Any, Any, str]], str]] = []
    line = {rid: n for n, rid in enumerate(by_id)}
    whole = rebuilt["fields"]
    for name in sorted(f.spec.whole):
        if name not in whole or not _wanted(name, name, field_filter):
            continue
        givers = [rid for rid, a in attachments.items() if a["field"] == name]
        hint = None
        last = by_id[givers[-1]] if givers else None
        if last is not None and (last.get("data") or {}).get("shape") == SHAPE_VALUE:
            hint = (last.get("data") or {}).get("restore")
        writes.append((line[givers[-1]], [((), name, whole[name], hint, name)], ",".join(givers)))
    for name, subs in f.spec.item_subkeys.items():
        items = whole.get(name)
        if not isinstance(items, list) or not isinstance(f.fm.get(name), list):
            continue
        for i, got in enumerate(items):
            chosen = [s for s in subs if s in got and _wanted(f"{name}[].{s}", name, field_filter)]
            if not chosen:
                continue
            # the record that supplied each sub-key last (a later line wins)
            last_by_sub: dict[str, str] = {}
            for rid, a in attachments.items():
                if a["field"] == name and a.get("index") == i:
                    for s in a["subs"]:
                        last_by_sub[s] = rid
            order = sorted(
                chosen,
                key=lambda s: (line[last_by_sub[s]], _restore_pos(by_id[last_by_sub[s]], s, subs)),
            )
            item_writes = []
            for s in order:
                hint = _hint_for(by_id[last_by_sub[s]], s)
                item_writes.append(((name, i), s, got[s], hint, f"{name}[].{s}"))
            ids = sorted({last_by_sub[s] for s in chosen}, key=line.__getitem__)
            writes.append((line[ids[-1]], item_writes, ",".join(ids)))
    for name, subs in f.spec.map_subkeys.items():
        got = whole.get(name)
        if not isinstance(got, Mapping) or not isinstance(f.fm.get(name), Mapping):
            continue
        chosen = [s for s in subs if s in got and _wanted(f"{name}.{s}", name, field_filter)]
        if not chosen:
            continue
        ids = sorted(
            {
                rid
                for rid, a in attachments.items()
                if a["field"] == name and set(a["subs"]) & set(chosen)
            },
            key=line.__getitem__,
        )
        writes.append(
            (
                line[ids[-1]],
                [((name,), s, got[s], _hint_for(by_id[ids[-1]], s), f"{name}.{s}") for s in chosen],
                ",".join(ids),
            )
        )
    if not writes:
        return
    # Last in, first out: the keys a move took out last go back first, so
    # each finds the key it was taken from before.
    writes.sort(key=lambda w: w[0], reverse=True)
    text = f.text
    paths: list[str] = []
    declared: list[str] = []
    retired: list[str] = []
    for _line, item_writes, joined in writes:
        for parent, key, value, hint, decl in reversed(item_writes):
            text = _put_back(text, parent, key, value, hint)
            paths.append(_show(parent, key))
            declared.append(decl)
        retired += [i for i in joined.split(",") if i and i not in retired]
    retired.sort(key=line.__getitem__)
    marker = {
        "author": AUTHOR,
        "kind": "work_log",
        "target": "entry",
        "note": INLINE_NOTE,
        "verdict": "inlined",
        "data": {"inlined": retired},
    }
    plan.entries.append(EntryPlan(f, text, [marker], paths, declared, inlined=retired))


def _restore_pos(record: Mapping[str, Any], sub: str, subs: tuple[str, ...]) -> int:
    """Where ``move`` took ``sub`` out among the record's keys: its place in
    the record's restore list, so ``inline`` puts them back in reverse."""
    restore = (record.get("data") or {}).get("restore")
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
    restore = (record.get("data") or {}).get("restore")
    if isinstance(restore, list):
        return next((h for h in restore if isinstance(h, dict) and h.get("key") == sub), None)
    return restore if isinstance(restore, dict) else None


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
    if not isinstance(hint, Mapping):
        return None
    chunk, before, between = hint.get("text"), hint.get("before"), hint.get("between")
    if not isinstance(chunk, str) or not isinstance(between, str) or not chunk:
        return None
    if before is not None and not isinstance(before, str):
        return None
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
    expected = _expected(text, parent, key, value, before)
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
    if not fo.values_equal(got[0], expected) or not _same_order(got[0], expected):
        return None
    return candidate


def _expected(
    text: str, parent: tuple[Any, ...], key: str, value: Any, before: str | None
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
    at = next((n for n, (k, _v) in enumerate(items) if k == before), len(items))
    items.insert(at, (key, value))
    holder.clear()
    holder.update(items)
    return data


def _same_order(a: Any, b: Any) -> bool:
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        return list(a) == list(b) and all(_same_order(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same_order(x, y) for x, y in zip(a, b, strict=True))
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
) -> dict[str, Any]:
    """Write the plan (unless ``dry_run``) and say what happened."""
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
    if not dry_run and written:
        for e in plan.entries:
            entry_id = e.file.entry.id
            if plan.action == "move" and e.records:
                e.records = append_records(
                    plan.kb_root, plan.schema, entry_id, e.records, live_ids=plan.live_ids
                )
            if e.new_text != e.file.text:
                # The one publish of an update: refused, nothing written,
                # if the file no longer holds the bytes the plan read.
                publish_entry_text(
                    e.file.location, e.new_text, expect=e.file.raw, root=plan.kb_root
                )
            if plan.action == "inline" and e.records:
                e.records = append_records(
                    plan.kb_root, plan.schema, entry_id, e.records, live_ids=plan.live_ids
                )
    committed: dict[str, Any] | None = None
    if not dry_run and written and commit:
        ok, result = GitService.commit(
            plan.kb_root,
            _message(plan),
            paths=written,
            identity=identity,
            all_or_nothing=True,
        )
        if not ok:
            raise PyriteError(
                "The files were converted but the commit failed: "
                + str(result.get("error") or "unknown error")
                + "; commit them with `pyrite kb commit`"
            )
        committed = {"commit": result.get("commit_hash"), "files": result.get("files", [])}
    return report(plan, dry_run=dry_run, committed=committed, dirty=dirty or [])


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
    plan: Plan, *, dry_run: bool, committed: dict[str, Any] | None, dirty: list[str]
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
    }
