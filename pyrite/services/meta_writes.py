"""Writing back a bounded read never drops a declared sub-key (#2568, ADR-0055 3a.12).

A bounded read leaves a declared sub-key (``claims[].outcome``) out of each
item, so an agent that edits one item and sends the whole field back does not
hold those sub-keys. This module is the one place an update of a field with
declared item sub-keys is judged; ``KBService._update`` calls it for every
resolved operation, and only on a type whose ``meta_fields`` declares item
sub-keys (a KB that declares none takes today's path untouched, ADR-0055
recorded decision 29).

**A whole-field set** (:func:`merge_whole_field`) matches each existing item
that carries a declared sub-key to an item of the update by record key
(:func:`record_key`: a source's ``url``, else its ``title``; any other item's
``id``) and then by ``value_hash`` (``schema.meta_fields.value_hash``):

- equal hash: the item keeps its declared sub-keys where they are (they are
  added back to the update's item; a sub-key the update names is the
  caller's write and wins);
- a changed value: refused, ``META_ITEM_UNMATCHED`` with ``reason:
  value_changed`` (0.27.2 writes nothing under ``.kb/meta/``, decision 32),
  unless the update names every sub-key the file carries on that item with a
  value of its own: ``null`` clears it (the key is not written), any other
  value is written. A sub-key sent equal to the stored value beside a changed
  value is an echo of the old check and counts as not sent;
- no item of the update has the key (``key_not_in_update``), or several
  existing items share it and the hash singles out none (``key_ambiguous``):
  refused.

**An item-level remove** (:func:`resolve_remove`) matches by record key: the
caller's item gives the key, every other key it sends must equal the stored
item's, keys it leaves out are not compared. One match is removed and
reported with the declared sub-keys it carried (``removed``); none is
reported under ``not_found`` and nothing is written; several that differ are
``key_ambiguous``. A caller's item with no key falls back to whole-item
equality, and a miss is reported the same way.
"""

from __future__ import annotations

import json
import shlex
from typing import Any

from ..exceptions import MetaItemUnmatchedError, ValidationError, json_safe_value
from ..schema.meta_fields import MetaSpec, unhashable_reason, value_hash
from ..storage.file_operations import values_equal

KEY_NOT_IN_UPDATE = "key_not_in_update"
KEY_AMBIGUOUS = "key_ambiguous"
VALUE_CHANGED = "value_changed"


def record_key(field: str, item: Any) -> dict[str, Any] | None:
    """The item's record key (ADR-0055 3a.4) as ``{name: value}``, or ``None``."""
    if not isinstance(item, dict):
        return None
    names = ("url", "title") if field == "sources" else ("id",)
    for name in names:
        value = item.get(name)
        if value is not None and value != "":
            return {name: value}
    return None


def _same_key(a: dict | None, b: dict | None) -> bool:
    return a is not None and b is not None and a.keys() == b.keys() and values_equal(a, b)


def _hash(
    field: str,
    item: Any,
    spec: MetaSpec,
    entry_id: str,
    index: int | None,
    keys: tuple[str, ...] | None = None,
) -> str:
    keys = spec.split_keys(field) if keys is None else keys
    checked = {k: v for k, v in item.items() if k not in keys} if isinstance(item, dict) else item
    reason = unhashable_reason(checked)
    if reason is not None:
        key = record_key(field, item)
        named = (field if index is None else f"{field}[{index}]") + (
            f" ({_key_text(key)})" if key else ""
        )
        why = _UNHASHABLE_TEXT.get(reason or "", "a value with no canonical JSON")
        message = (
            f"Cannot update {field} on '{entry_id}': the item {named} holds {why}, so it "
            "has no value_hash and cannot carry declared meta sub-keys (ADR-0055 3.2). "
            "Nothing was written."
        )
        raise ValidationError(
            message,
            errors=[
                {
                    "field": field,
                    "rule": "value_unhashable",
                    "message": message,
                    "index": index,
                    "key": key,
                    "reason": reason,
                }
            ],
        )
    return value_hash(field, item, keys)


#: Pyrite's own words for each reason an item cannot be hashed.
_UNHASHABLE_TEXT = {
    "non_finite": "a number that is not finite (.inf, -.inf or .nan)",
    "integer_out_of_range": "an integer outside ±(2^53 − 1)",
    "datetime_without_offset": "a datetime without an offset",
    "non_string_key": "a mapping key that does not read as a string",
    "unsupported_value": "a value YAML 1.2 core does not read",
}


def _without(item: Any, keys: tuple[str, ...]) -> Any:
    if not isinstance(item, dict):
        return item
    return {k: v for k, v in item.items() if k not in keys}


def _unchanged(
    field: str,
    old: Any,
    new: Any,
    keys: tuple[str, ...],
    spec: MetaSpec,
    entry_id: str,
    index: int | None,
    old_hash: str | None = None,
) -> bool:
    """Whether ``new`` is ``old`` sent back: an equal ``value_hash`` (with
    ``keys`` left out), or the item exactly as a read renders it. A read
    gives a datetime as text, and text hashes as itself, so an item holding
    a datetime with an offset is unchanged when sent back as read (cold read
    S7); the hash stays the canonical value ADR-0055 3.2 defines."""
    if old_hash is None:
        old_hash = _hash(field, old, spec, entry_id, index, keys)
    if _hash(field, new, spec, entry_id, index, keys) == old_hash:
        return True
    return values_equal(json_safe_value(_without(old, keys)), _without(new, keys))


def _distinct(field: str, olds: list[Any], index: int, spec: MetaSpec) -> Any:
    """The fewest keys of ``olds[index]`` a ``remove`` needs to match it
    alone: its value without the split-list keys when no other item shares
    that value, else the whole item (equal duplicates: the first goes)."""
    item = olds[index]
    trimmed = json_safe_value(_without(item, spec.split_keys(field)))
    if isinstance(trimmed, dict):
        same = [
            o
            for o in olds
            if isinstance(o, dict)
            and all(k in o and values_equal(o[k], v) for k, v in trimmed.items())
        ]
        if len(same) == 1:
            return trimmed
    return json_safe_value(item)


def _key_text(key: dict | None) -> str:
    if not key:
        return "no key"
    ((name, value),) = key.items()
    return f"{name}: {value}"


def _carried(item: Any, subs: tuple[str, ...]) -> list[str]:
    if not isinstance(item, dict):
        return []
    return [s for s in subs if s in item]


def _remove_command(entry_id: str, kb_name: str, field: str, key: Any) -> str:
    return shlex.join(
        ["pyrite", "update", entry_id, "-k", kb_name, "--remove", f"{field}={json.dumps(key)}"]
    )


def _row(
    *,
    entry_id: str,
    kb_name: str,
    field: str,
    index: int | None,
    key: dict | None,
    sub_keys: list[str],
    reason: str,
    distinct: Any = None,
) -> dict[str, Any]:
    shown = field if index is None else f"{field}[{index}] ({_key_text(key)})"
    unset = (
        None
        if index is None
        else (
            f"pyrite update {shlex.quote(entry_id)} -k {shlex.quote(kb_name)} "
            f"--unset {shlex.quote(f'{field}[{index}]')}"
        )
    )
    subs = ", ".join(f"`{s}`" for s in sub_keys)
    row: dict[str, Any] = {
        "field": field,
        "rule": "meta_item_unmatched",
        "reason": reason,
        "key": key,
        "index": index,
        "sub_keys": sub_keys,
    }
    if reason == VALUE_CHANGED:
        cleared = ", ".join(f'"{s}": null' for s in sub_keys)
        row["message"] = (
            f"{shown}: its value changed, and the file carries {subs} on it, which "
            "were given on the old value."
        )
        where = "on that item" if index is not None else f"in {field}"
        clear = (
            f"Send the update with those sub-keys cleared {where} ({cleared}), "
            "which drops the old checks knowingly"
        )
        if index is None:
            row["suggestion"] = clear + "."
        elif key is not None:
            row["suggestion"] = (
                f"{clear}; or remove the item by key "
                f"(`{_remove_command(entry_id, kb_name, field, key)}`; MCP and REST: "
                f"`remove: {json.dumps({field: key})}`) and then append the edited item."
            )
        else:
            row["suggestion"] = (
                f"{clear}; or remove the item by index (`{unset}`) and then append the edited item."
            )
    elif reason == KEY_NOT_IN_UPDATE:
        row["message"] = (
            f"{shown} carries {subs}, and no item of the update has its key: "
            "sending the field without it would drop them."
        )
        if key is not None:
            row["remove"] = {field: key}
            row["suggestion"] = _remove_command(entry_id, kb_name, field, key)
        else:
            row["suggestion"] = unset
    else:
        row["message"] = (
            f"{shown} carries {subs}, and several items share its key, so the update "
            "cannot say which one it means."
        )
        if distinct is not None:
            row["remove"] = {field: distinct}
            row["suggestion"] = (
                f"Remove this one by the keys that tell it apart: "
                f"`{_remove_command(entry_id, kb_name, field, distinct)}` (MCP and REST: "
                f"`remove: {json.dumps({field: distinct})}`), or by index: `{unset}`."
            )
        else:
            row["suggestion"] = f"Remove the one you mean by index: `{unset}`."
    return row


def _refuse(entry_id: str, field: str, rows: list[dict[str, Any]]) -> None:
    first = rows[0]
    message = (
        f"Cannot update {field} on '{entry_id}': "
        + " ".join(r["message"] for r in rows)
        + " Nothing was written."
    )
    raise MetaItemUnmatchedError(message, errors=rows, suggestion=first["suggestion"])


def merge_whole_field(
    *,
    entry_id: str,
    kb_name: str,
    field: str,
    old: Any,
    new: Any,
    spec: MetaSpec,
) -> Any:
    """The value to write for a whole-field set of ``field``, or a refusal.

    ``old`` is the file's value, ``new`` the caller's. Returns ``new`` with
    each unchanged item's declared sub-keys added back, and a declared
    sub-key sent as ``null`` left out (cleared)."""
    subs = spec.item_subkeys.get(field, ())
    if not subs or not isinstance(new, list):
        return new

    def cleared(item: Any) -> Any:
        if not isinstance(item, dict):
            return item
        return {k: v for k, v in item.items() if not (k in subs and v is None)}

    olds = old if isinstance(old, list) else []
    carrying = [(i, o) for i, o in enumerate(olds) if _carried(o, subs)]
    if not carrying:
        return [cleared(n) for n in new]

    old_keys = [record_key(field, o) for o in olds]
    new_keys = [record_key(field, n) for n in new]
    new_hashes: dict[int, str] = {}
    keys = spec.split_keys(field)

    def new_hash(j: int) -> str:
        if j not in new_hashes:
            new_hashes[j] = _hash(field, new[j], spec, entry_id, j)
        return new_hashes[j]

    merged = list(new)
    used: set[int] = set()
    rows: list[dict[str, Any]] = []
    for i, o in carrying:
        key = old_keys[i]
        carried = _carried(o, subs)
        o_hash = _hash(field, o, spec, entry_id, i)
        shared = key is not None and sum(1 for k in old_keys if _same_key(k, key)) > 1
        if key is None:
            pool = [j for j, k in enumerate(new_keys) if k is None and j not in used]
        else:
            pool = [j for j, k in enumerate(new_keys) if _same_key(k, key) and j not in used]
        same = [
            j
            for j in pool
            if new_hash(j) == o_hash
            or values_equal(json_safe_value(_without(o, keys)), _without(new[j], keys))
        ]
        if same:
            j = same[0]
            used.add(j)
            item = dict(merged[j])
            for s in carried:
                item.setdefault(s, o[s])
            merged[j] = item
            continue
        # Items that share a key, where the hash singles out none, are
        # ambiguous (3a.12) whether or not the update still holds the key.
        if shared or (key is not None and len(pool) > 1):
            reason = KEY_AMBIGUOUS
        elif not pool:
            reason = KEY_NOT_IN_UPDATE
        elif key is None and len(pool) > 1:
            reason = KEY_AMBIGUOUS
        else:
            j = pool[0]
            sent = merged[j] if isinstance(merged[j], dict) else {}
            # A sub-key sent equal to the stored one is an echo of the old
            # check, never a new one (3a.12): it counts as not sent.
            unsent = [s for s in carried if s not in sent or values_equal(sent[s], o[s])]
            if not unsent:
                used.add(j)
                continue
            reason, carried = VALUE_CHANGED, unsent
        rows.append(
            _row(
                entry_id=entry_id,
                kb_name=kb_name,
                field=field,
                index=i,
                key=key,
                sub_keys=carried,
                reason=reason,
                distinct=_distinct(field, olds, i, spec) if reason == KEY_AMBIGUOUS else None,
            )
        )
    if rows:
        _refuse(entry_id, field, rows)
    return [cleared(n) for n in merged]


def merge_map_field(
    *,
    entry_id: str,
    kb_name: str,
    field: str,
    old: Any,
    new: Any,
    spec: MetaSpec,
) -> Any:
    """The value to write for a whole-field set of a mapping with declared
    sub-keys (``review.agent_note``), or a refusal.

    The mapping is one item with no key: an unchanged value (equal
    ``value_hash`` with the declared sub-keys left out, or the value as a
    read gave it) keeps the file's declared sub-keys; a changed one is
    refused ``value_changed`` unless the update names each of them (``null``
    clears it). The same rule as a list item, cold read B1."""
    subs = spec.map_subkeys.get(field, ())
    if not subs:
        return new

    def cleared(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        return {k: v for k, v in value.items() if not (k in subs and v is None)}

    carried = _carried(old, subs)
    if not carried:
        return cleared(new)
    if isinstance(new, dict) and _unchanged(field, old, new, subs, spec, entry_id, None):
        merged = dict(new)
        for s in carried:
            merged.setdefault(s, old[s])
        return cleared(merged)
    sent = new if isinstance(new, dict) else {}
    unsent = [s for s in carried if s not in sent or values_equal(sent[s], old[s])]
    if isinstance(new, dict) and not unsent:
        return cleared(new)
    _refuse(
        entry_id,
        field,
        [
            _row(
                entry_id=entry_id,
                kb_name=kb_name,
                field=field,
                index=None,
                key=None,
                sub_keys=unsent or carried,
                reason=VALUE_CHANGED,
            )
        ],
    )
    return new


def resolve_remove(
    *,
    entry_id: str,
    kb_name: str,
    field: str,
    old: Any,
    item: Any,
    spec: MetaSpec,
) -> tuple[Any | None, dict[str, Any]]:
    """``(stored_item, report)`` for a ``remove`` of ``item`` from ``field``.

    ``stored_item`` is the file's own item to remove (by whole-item equality,
    the storage's rule), or ``None`` when nothing matches; ``report`` is the
    ``removed`` row or the ``not_found`` row."""
    subs = spec.item_subkeys.get(field, ())
    olds = old if isinstance(old, list) else []
    key = record_key(field, item)
    if key is None or not isinstance(item, dict):
        hits = [o for o in olds if values_equal(o, item)]
    else:
        hits = [
            o
            for o in olds
            if isinstance(o, dict)
            and _same_key(record_key(field, o), key)
            and all(k in o and values_equal(o[k], v) for k, v in item.items())
        ]
    if not hits:
        return None, {"field": field, "key": key}
    if any(not values_equal(h, hits[0]) for h in hits[1:]):
        # Several items match and differ: one row per item, each with the
        # keys that remove it alone (cold read S1).
        _refuse(
            entry_id,
            field,
            [
                _row(
                    entry_id=entry_id,
                    kb_name=kb_name,
                    field=field,
                    index=i,
                    key=record_key(field, o),
                    sub_keys=_carried(o, subs),
                    reason=KEY_AMBIGUOUS,
                    distinct=_distinct(field, olds, i, spec),
                )
                for i, o in enumerate(olds)
                if any(o is h for h in hits)
            ],
        )
    hit = hits[0]
    report = {
        "field": field,
        "key": record_key(field, hit),
        "sub_keys": {s: json_safe_value(hit[s]) for s in _carried(hit, subs)},
    }
    return hit, report
