"""Bounded reads leave out the meta a KB declares (#2568, ADR-0055 3a.8).

A bounded read (ADR-0034: MCP ``kb_get``, ``kb_batch_read``, the list,
recent and search rows, the entry resources) leaves out the fields and
sub-keys the KB's own ``kb.yaml`` declares in ``types.<t>.meta_fields``,
and names each one it left out under ``omitted``, beside ``derived`` and the
body-truncation markers. Nothing else changes: core and plugin defaults do
not by themselves change any read, and a KB (or a type) with no
``meta_fields`` gets the record back unchanged, the same object
(:func:`omit_declared_meta` returns its argument) -- the opt-in invariant,
ADR-0055 recorded decision 29.

A field the caller names (``fields=["claims"]``) is returned whole, sub-keys
included: naming it is the "full" read for that field. A field the type does
not declare is read in the ``metadata`` bag, and naming ``metadata`` returns
the bag whole.

``omitted`` is read transport, never entry content: an update that carries
it back writes nothing for it (``KBService.split_echoed_update``).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from ..schema.field_aliases import DERIVED_KEY
from ..schema.meta_fields import MetaSpec, meta_spec_for
from ..schema.meta_ledger import KB_META_KEY

#: The key a bounded read names the meta it left out under.
OMITTED_KEY = "omitted"

_METADATA = "metadata"


def _containers(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Where a read spells an entry's fields: the record itself, its
    ``metadata`` bag (a field the type does not declare), and ``derived``
    (Pyrite's reading of a key, #2402)."""
    out = [record]
    for key in (_METADATA, DERIVED_KEY):
        inner = record.get(key)
        if isinstance(inner, dict):
            out.append(inner)
    return out


def _strip_items(value: Any, subs: tuple[str, ...]) -> tuple[Any, set[str]]:
    if not isinstance(value, list):
        return value, set()
    found: set[str] = set()
    out = []
    for item in value:
        if isinstance(item, dict) and any(s in item for s in subs):
            found |= {s for s in subs if s in item}
            item = {k: v for k, v in item.items() if k not in subs}
        out.append(item)
    return out, found


def _strip_map(value: Any, subs: tuple[str, ...]) -> tuple[Any, set[str]]:
    if not isinstance(value, dict) or not any(s in value for s in subs):
        return value, set()
    return {k: v for k, v in value.items() if k not in subs}, {s for s in subs if s in value}


def shape(record: dict[str, Any], spec: MetaSpec, asked: Iterable[str] = ()) -> dict[str, Any]:
    """``record`` with ``spec``'s fields and sub-keys left out and named.

    A new dict when anything was left out; ``record`` itself otherwise."""
    asked = set(asked)
    # Naming the bag asks for every field a read spells in it, as the file
    # holds it: nothing in the bag is left out.
    in_bag = _METADATA in asked
    omitted: list[str] = []
    out = dict(record)
    for key in (_METADATA, DERIVED_KEY):
        if isinstance(out.get(key), dict):
            out[key] = dict(out[key])
    containers = [box for box in _containers(out) if not (in_bag and box is out.get(_METADATA))]
    for name in sorted(spec.whole - asked):
        present = False
        for box in containers:
            if name in box:
                del box[name]
                present = present or box is not out.get(DERIVED_KEY)
        if present:
            omitted.append(name)
    for table, strip, spelled in (
        (spec.item_subkeys, _strip_items, "{}[].{}"),
        (spec.map_subkeys, _strip_map, "{}.{}"),
    ):
        for name, subs in table.items():
            if name in asked:
                continue
            found: set[str] = set()
            for box in containers:
                if name in box:
                    box[name], hit = strip(box[name], subs)
                    if box is not out.get(DERIVED_KEY):
                        found |= hit
            omitted += [spelled.format(name, s) for s in subs if s in found]
    rebuilt = out.get(KB_META_KEY)
    if isinstance(rebuilt, dict) and isinstance(rebuilt.get("fields"), dict):
        # Rebuilt meta is declared meta too (#2569): left out unless named.
        kept: dict[str, Any] = {}
        for name, value in rebuilt["fields"].items():
            if name in asked:
                kept[name] = value
                continue
            if name in spec.whole:
                names = [name]
            elif name in spec.item_subkeys and isinstance(value, list):
                found = {k for item in value if isinstance(item, dict) for k in item}
                names = [f"{name}[].{s}" for s in spec.item_subkeys[name] if s in found]
            elif isinstance(value, dict):
                names = [f"{name}.{s}" for s in spec.map_subkeys.get(name, ()) if s in value]
            else:
                names = [name]
            omitted += [n for n in names if n not in omitted]
        if kept != rebuilt["fields"]:
            out[KB_META_KEY] = {**rebuilt, "fields": kept}
    if not omitted:
        return record
    out[OMITTED_KEY] = omitted
    return out


def is_omitted_echo(value: Any, spec: MetaSpec) -> bool:
    """Whether ``value`` is an ``omitted`` a bounded read of a type with
    ``spec`` could have written: a non-empty list of the names :func:`shape`
    gives. Only such a value is read transport; any other is the caller's
    content for a field of that name (N3, #2601)."""
    if not isinstance(value, list) or not value:
        return False
    names = set(spec.whole)
    names |= {f"{f}[].{s}" for f, subs in spec.item_subkeys.items() for s in subs}
    names |= {f"{f}.{s}" for f, subs in spec.map_subkeys.items() for s in subs}
    return all(isinstance(v, str) and v in names for v in value)


def omit_declared_meta(
    record: dict[str, Any],
    schema_for: Callable[[str], Any],
    fields: Iterable[str] | None = None,
    entry_type: str | None = None,
) -> dict[str, Any]:
    """One bounded read's record with the KB's declared meta left out.

    ``schema_for(kb_name)`` gives the KB's ``KBSchema`` (or ``None``).
    ``fields`` is the caller's projection: a field named there is returned
    whole. ``entry_type`` names the type of a record that does not carry
    it (``task_status``'s projection is always a ``task``)."""
    kb_name = record.get("kb_name")
    entry_type = entry_type or record.get("entry_type") or record.get("type")
    if not kb_name or not entry_type:
        return record
    spec = meta_spec_for(schema_for(kb_name), entry_type)
    if spec is None:
        return record
    return shape(record, spec, fields or ())


def project_omitted(original: dict[str, Any], projected: dict[str, Any]) -> dict[str, Any]:
    """Keep ``omitted`` through a ``fields`` projection, for the fields the
    projection kept (a sub-key left out of a field in the ``metadata`` bag
    the caller asked for). A projection with none of them carries no key."""
    names = original.get(OMITTED_KEY)
    if not names or projected is original:
        return projected
    raw_bag = projected.get(_METADATA)
    bag: dict[str, Any] = raw_bag if isinstance(raw_bag, dict) else {}
    kept = [n for n in names if (root := n.split("[")[0].split(".")[0]) in projected or root in bag]
    if kept:
        projected[OMITTED_KEY] = kept
    return projected


# --- Reading `.kb/meta/` (#2569, ADR-0055 3a.7 phase 1) ----------------------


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
    from ..schema.meta_ledger import META_DIR

    return kb_root.joinpath(*META_DIR)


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
    from ..schema.field_aliases import written_fields

    source = getattr(entry, "_source_frontmatter", None)
    raw = dict(source) if isinstance(source, Mapping) else {}
    raw.update(written_fields(raw, type(entry), entry.entry_type))
    return raw


def read_kb_meta(
    kb_root: Path,
    kb_schema: Any,
    entry: Any,
    *,
    live_entry: Callable[[str], bool],
) -> dict[str, Any] | None:
    """``kb_meta`` for ``entry``: its ledger read and rebuilt under its type's
    declaration, or None when the type has not opted in (decision 29: the
    read is today's). Never writes. Never refuses: an absent ledger, an
    unknown layout version, a ledger shared by case or one that cannot be
    read gives an empty rebuild whose ``ledger`` says why, and every declared
    split sub-key the file lacks reads as ``unknown`` (3a.4)."""
    from ..schema.meta_ledger import ledger_name, parse_ledger, read_ledger_name, rebuild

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
    names = ledger_names_in(kb_root)
    if names is None or name not in names:
        return empty(reason="absent")
    folded = name.casefold()
    sharing = sorted(
        decoded.entry_id
        for other in names
        if other != name
        and other.casefold() == folded
        and (decoded := read_ledger_name(other)).kind == "direct"
        and decoded.entry_id is not None
        and live_entry(decoded.entry_id)
    )
    if sharing:
        return empty(reason="shared_by_case", **{"with": sharing})
    try:
        text = (ledger_dir(kb_root) / name).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return empty(reason="unreadable")
    records, skipped = parse_ledger(text)
    return rebuild(
        fields, body, spec, records, ledger={"name": name, "read": True}, skipped=skipped
    )


def is_kb_meta_echo(value: Any) -> bool:
    """Whether ``value`` is a ``kb_meta`` a read could have written (the
    shape :func:`read_kb_meta` gives): read transport, set aside on update."""
    from ..schema.meta_ledger import empty_meta

    return isinstance(value, dict) and "ledger" in value and set(value) <= set(empty_meta({}))
