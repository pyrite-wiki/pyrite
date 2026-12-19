"""Writing back a bounded read never drops a declared sub-key (#2568, ADR-0055 3a.12).

A bounded read leaves a declared sub-key out of each item of a list
(``claims[].outcome``) and out of a mapping (``review.agent_note``), so an
agent that edits and sends the value back does not hold those sub-keys. This
module is the one place such an update is judged; ``KBService._update`` calls
it for every resolved operation, and only on a type whose ``meta_fields``
declares sub-keys (a KB that declares none takes today's path untouched,
ADR-0055 recorded decision 29).

Every write that replaces a value holding declared sub-keys is judged here:
a whole-field set of the list (:func:`merge_whole_field`), a set of one item
by path (``claims[0]={...}``, :func:`merge_one_item`), and a whole-field set
of the mapping (:func:`merge_mapping`). "Unchanged" is an equal
``item_match_hash`` (``schema.meta_fields.item_match_hash``: ADR-0055 3.2's
canonical JSON with the split-list keys and the declared sub-keys left out;
it is not ``value_hash``, which never reads ``kb.yaml``), or, where the
JSON a caller sends cannot carry the YAML type the hash reads (an offset
datetime comes back as its text), an equal value
by ADR-0042 decision 3 (``values_equal``); an unchanged value keeps the
file's own item, byte for byte, with the caller's left-out keys.

**A whole-field set** (:func:`merge_whole_field`) matches each existing item
that carries a declared sub-key to an item of the update by record key
(:func:`record_key`: a source's ``url``, else its ``title``; any other item's
``id``) and then by ``item_match_hash``:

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
from typing import Any, NoReturn

from ..exceptions import MetaItemUnmatchedError, ValidationError, json_safe_value
from ..schema.meta_fields import MetaSpec, item_match_hash, unhashable_reason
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


def _hashed(item: Any, keys: tuple[str, ...]) -> Any:
    """The part of ``item`` its ``item_match_hash`` reads: ``keys`` left out."""
    return {k: v for k, v in item.items() if k not in keys} if isinstance(item, dict) else item


def _hash(
    field: str, item: Any, spec: MetaSpec, entry_id: str, index: int | None, mapping: bool = False
) -> str:
    keys = spec.map_match_keys(field) if mapping else spec.item_match_keys(field)
    checked = _hashed(item, keys)
    reason = unhashable_reason(checked)
    if reason is not None:
        key = None if mapping else record_key(field, item)
        named = field if index is None else f"{field}[{index}]"
        named += f" ({_key_text(key)})" if key else ""
        why = _UNHASHABLE_TEXT.get(reason or "", "a value with no canonical JSON")
        what = "the value" if mapping else "the item"
        message = (
            f"Cannot update {field} on '{entry_id}': {what} {named} holds {why}, so it "
            "has no canonical JSON and cannot carry declared meta sub-keys (ADR-0055 3.2). "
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
    return item_match_hash(item, keys)


def _unchanged(old: Any, new: Any, old_hash: str, new_hash: str, keys: tuple[str, ...]) -> bool:
    """Whether ``new`` is ``old`` sent back: an equal ``item_match_hash``, or an
    equal value by ADR-0042 decision 3. The second covers what JSON cannot
    carry: a YAML timestamp with an offset is read back as its text, which
    ADR-0055 3.2 hashes as a string, not as the instant (S7, #2601)."""
    if old_hash == new_hash:
        return True
    return isinstance(new, dict) and values_equal(_hashed(old, keys), _hashed(new, keys))


def _kept(old: dict, new: dict, subs: tuple[str, ...], keys: tuple[str, ...]) -> dict:
    """The value to write for an unchanged item or mapping: the file's own
    keys and values (so its bytes stay), the caller's left-out keys where it
    sent them (a declared one sent as ``null`` is cleared), and the declared
    sub-keys it did not send kept from the file."""
    out: dict = {}
    for k, v in old.items():
        if k not in keys:
            out[k] = v
        elif k in new:
            if not (k in subs and new[k] is None):
                out[k] = old[k] if values_equal(new[k], v) else new[k]
        elif k in subs:
            out[k] = v
    for k, v in new.items():
        if k in keys and k not in old and not (k in subs and v is None):
            out[k] = v
    return out


#: Pyrite's own words for each reason an item cannot be hashed.
_UNHASHABLE_TEXT = {
    "non_finite": "a number that is not finite (.inf, -.inf or .nan)",
    "integer_out_of_range": "an integer outside ±(2^53 − 1)",
    "datetime_without_offset": "a datetime without an offset",
    "non_string_key": "a mapping key that does not read as a string",
    "unsupported_value": "a value YAML 1.2 core does not read",
    "invalid_string": "a string that is not valid Unicode (a lone surrogate)",
}


def _key_text(key: dict | None) -> str:
    if not key:
        return "no key"
    ((name, value),) = key.items()
    return f"{name}: {value}"


def _carried(item: Any, subs: tuple[str, ...]) -> list[str]:
    if not isinstance(item, dict):
        return []
    return [s for s in subs if s in item]


def _remove_command(entry_id: str, kb_name: str, field: str, key: dict) -> str:
    return shlex.join(
        ["pyrite", "update", entry_id, "-k", kb_name, "--remove", f"{field}={json.dumps(key)}"]
    )


def _unset_command(entry_id: str, kb_name: str, path: str) -> str:
    return shlex.join(["pyrite", "update", entry_id, "-k", kb_name, "--unset", path])


def _remove_hits(field: str, olds: list, item: dict) -> list:
    """The stored items a ``remove`` of ``item`` would match (resolve_remove's rule)."""
    key = record_key(field, item)
    if key is None:
        return [o for o in olds if values_equal(o, item)]
    return [
        o
        for o in olds
        if isinstance(o, dict)
        and _same_key(record_key(field, o), key)
        and all(k in o and values_equal(o[k], v) for k, v in item.items())
    ]


def _singles_out(field: str, olds: list, candidate: dict, item: Any) -> bool:
    """Whether a ``remove`` of ``candidate`` takes ``item`` out: it matches
    ``item`` and nothing that differs from it (equal twins: the first goes,
    and they are the same)."""
    hits = _remove_hits(field, olds, candidate)
    return any(h is item for h in hits) and all(values_equal(h, item) for h in hits)


def _way_out(field: str, index: int, olds: list, left_out: tuple[str, ...]) -> dict[str, Any]:
    """How to take ``olds[index]`` out of ``field`` with one command that
    works (S1, S5 of #2601): ``{"remove": {field: item}}`` with the keys that
    tell it from the items sharing its key, or ``{"unset": "field[i]"}``
    where no remove singles it out (``sources`` takes no index: its path is
    managed). ``{}`` when neither exists."""
    item = olds[index]
    out: dict[str, Any] = {}
    if isinstance(item, dict):
        key = record_key(field, item)
        if key is None and field != "sources":
            candidate: dict[str, Any] | None = None  # by index, below
        elif key is None:
            candidate = dict(item)  # a keyless source: whole-item equality
        else:
            group = [
                o
                for j, o in enumerate(olds)
                if j != index and isinstance(o, dict) and _same_key(record_key(field, o), key)
            ]
            # The keys that tell it from the others: content keys first; the
            # keys the match leaves out only if those leave it among items that differ.
            differ = [
                k
                for k in item
                if k not in key
                and any(k not in o or not values_equal(o[k], item[k]) for o in group)
            ]
            for allowed in ([k for k in differ if k not in left_out], differ):
                candidate = {**key, **{k: item[k] for k in allowed}}
                if _singles_out(field, olds, candidate, item):
                    break
        if candidate is not None and _singles_out(field, olds, candidate, item):
            out["remove"] = {field: json_safe_value(candidate)}
    if "remove" not in out and field != "sources":
        out["unset"] = f"{field}[{index}]"
    return out


def _way_out_text(entry_id: str, kb_name: str, way: dict[str, Any]) -> str | None:
    if "remove" in way:
        ((field, item),) = way["remove"].items()
        return _remove_command(entry_id, kb_name, field, item)
    if "unset" in way:
        return _unset_command(entry_id, kb_name, way["unset"])
    return None


def _row(
    *,
    entry_id: str,
    kb_name: str,
    field: str,
    index: int | None,
    key: dict | None,
    sub_keys: list[str],
    reason: str,
    olds: list | None = None,
    left_out: tuple[str, ...] = (),
) -> dict[str, Any]:
    """One refusal row. ``index`` is ``None`` for a mapping (``review``)."""
    shown = field if index is None else f"{field}[{index}] ({_key_text(key)})"
    subs = ", ".join(f"`{s}`" for s in sub_keys)
    row: dict[str, Any] = {
        "field": field,
        "rule": "meta_item_unmatched",
        "reason": reason,
        "key": key,
        "index": index,
        "sub_keys": sub_keys,
    }
    way: dict[str, Any] = (
        _way_out(field, index, olds, left_out) if index is not None and olds else {}
    )
    row.update(way)
    command = _way_out_text(entry_id, kb_name, way)
    unset_too = (
        _unset_command(entry_id, kb_name, f"{field}[{index}]")
        if index is not None and field != "sources" and "remove" in way
        else None
    )
    if reason == VALUE_CHANGED:
        cleared = ", ".join(f'"{s}": null' for s in sub_keys)
        where = "on that item" if index is not None else f"in `{field}`"
        row["message"] = (
            f"{shown}: its value changed, and the file carries {subs} on it, which "
            "were given on the old value."
        )
        suggestion = (
            f"Send the update with those sub-keys cleared {where} ({cleared}), "
            "which drops the old checks knowingly"
        )
        if command and "remove" in way:
            suggestion += (
                f"; or remove the item (`{command}`; MCP and REST: "
                f"`remove: {json.dumps(way['remove'])}`) and then append the edited item"
            )
        elif command:
            suggestion += (
                f"; or take the item out by index (`{command}`; MCP: "
                f"`unset: [{json.dumps(way['unset'])}]`) and then append the edited item"
            )
        row["suggestion"] = suggestion + "."
    elif reason == KEY_NOT_IN_UPDATE:
        row["message"] = (
            f"{shown} carries {subs}, and no item of the update has its key: "
            "sending the field without it would drop them."
        )
        row["suggestion"] = (
            command
            if command
            else f"No single command takes {shown} out; edit the file to remove it."
        )
    else:
        row["message"] = (
            f"{shown} carries {subs}, and several items share its key, so the update "
            "cannot say which one it means."
        )
        if command:
            text = f"Remove that item by the keys that tell it apart: `{command}`"
            if unset_too:
                text += f", or by index: `{unset_too}`"
            text += "; then send the update again."
        else:
            text = (
                f"No remove singles out {shown}: the items sharing its key differ only "
                "in keys it does not carry. Edit the file to give them distinct keys."
            )
        row["suggestion"] = text
    return row


def _refuse(entry_id: str, field: str, rows: list[dict[str, Any]]) -> NoReturn:
    first = rows[0]
    message = (
        f"Cannot update {field} on '{entry_id}': "
        + " ".join(r["message"] for r in rows)
        + " Nothing was written."
    )
    raise MetaItemUnmatchedError(message, errors=rows, suggestion=first["suggestion"])


def _cleared(item: Any, subs: tuple[str, ...]) -> Any:
    """``item`` with each declared sub-key sent as ``null`` left out (cleared)."""
    if not isinstance(item, dict):
        return item
    return {k: v for k, v in item.items() if not (k in subs and v is None)}


def _changed_but_sent(sent: Any, old: dict, carried: list[str]) -> list[str]:
    """The carried sub-keys a changed value leaves beside it: not sent, or
    sent equal to the stored one (an echo of the old check, never a new one,
    3a.12). Empty: the caller wrote every one, and the write goes through."""
    sent = sent if isinstance(sent, dict) else {}
    return [s for s in carried if s not in sent or values_equal(sent[s], old[s])]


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
    each unchanged item replaced by the file's own (its declared sub-keys
    kept), and a declared sub-key sent as ``null`` left out (cleared)."""
    subs = spec.item_subkeys.get(field, ())
    if not subs or not isinstance(new, list):
        return new
    keys = spec.item_match_keys(field)

    olds = old if isinstance(old, list) else []
    carrying = [(i, o) for i, o in enumerate(olds) if _carried(o, subs)]
    if not carrying:
        return [_cleared(n, subs) for n in new]

    old_keys = [record_key(field, o) for o in olds]
    new_keys = [record_key(field, n) for n in new]
    new_hashes: dict[int, str] = {}

    def new_hash(j: int) -> str:
        if j not in new_hashes:
            new_hashes[j] = _hash(field, new[j], spec, entry_id, j)
        return new_hashes[j]

    merged = list(new)
    kept: set[int] = set()
    used: set[int] = set()
    rows: list[dict[str, Any]] = []
    for i, o in carrying:
        key = old_keys[i]
        carried = _carried(o, subs)
        o_hash = _hash(field, o, spec, entry_id, i)
        if key is None:
            pool = [j for j, k in enumerate(new_keys) if k is None and j not in used]
        else:
            pool = [j for j, k in enumerate(new_keys) if _same_key(k, key) and j not in used]
        same = [j for j in pool if _unchanged(o, new[j], o_hash, new_hash(j), keys)]
        if same:
            j = same[0]
            used.add(j)
            kept.add(j)
            merged[j] = _kept(o, new[j], subs, keys)
            continue
        # Items that share this key in the file: an unmatched one is
        # ambiguous whether or not the update has an item left for it (S1).
        shared = key is not None and sum(1 for k in old_keys if _same_key(k, key)) > 1
        if shared or (key is None and len(pool) > 1):
            reason = KEY_AMBIGUOUS
        elif not pool:
            reason = KEY_NOT_IN_UPDATE
        else:
            j = pool[0]
            unsent = _changed_but_sent(merged[j], o, carried)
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
                olds=olds,
                left_out=keys,
            )
        )
    if rows:
        _refuse(entry_id, field, rows)
    return [n if j in kept else _cleared(n, subs) for j, n in enumerate(merged)]


def merge_one_item(
    *,
    entry_id: str,
    kb_name: str,
    field: str,
    index: int,
    old: Any,
    new: Any,
    spec: MetaSpec,
) -> Any:
    """The value to write for a set of one item by path (``claims[0]={...}``),
    or a refusal (S6, #2601): judged as a whole-field set judges that item,
    by position, since the path names it."""
    subs = spec.item_subkeys.get(field, ())
    olds = old if isinstance(old, list) else []
    # The write resolves a negative index from the end (file_operations:
    # `seg + len(...) if seg < 0`); the guard must judge that same item
    # (delta cold read of 66ba8cf9, B1).
    if index < 0:
        index += len(olds)
    if not subs or not (0 <= index < len(olds)) or not _carried(olds[index], subs):
        return _cleared(new, subs)
    keys = spec.item_match_keys(field)
    o = olds[index]
    o_hash = _hash(field, o, spec, entry_id, index)
    if isinstance(new, dict):
        if _unchanged(o, new, o_hash, _hash(field, new, spec, entry_id, index), keys):
            return _kept(o, new, subs, keys)
    unsent = _changed_but_sent(new, o, _carried(o, subs))
    if not unsent:
        return _cleared(new, subs)
    _refuse(
        entry_id,
        field,
        [
            _row(
                entry_id=entry_id,
                kb_name=kb_name,
                field=field,
                index=index,
                key=record_key(field, o),
                sub_keys=unsent,
                reason=VALUE_CHANGED,
                olds=olds,
                left_out=keys,
            )
        ],
    )


def merge_mapping(
    *,
    entry_id: str,
    kb_name: str,
    field: str,
    old: Any,
    new: Any,
    spec: MetaSpec,
) -> Any:
    """The value to write for a whole-field set of a mapping with declared
    sub-keys (``review.agent_note``), or a refusal (B1, #2601).

    The rule is the list item's: an unchanged mapping (the bounded read sent
    back) keeps its declared sub-keys; a changed one that the file carries
    them on is refused, ``value_changed``, unless the update writes each of
    them itself (``null`` clears it). A file value that is not a mapping
    carries none, and the set is today's."""
    subs = spec.map_subkeys.get(field, ())
    if not subs or not isinstance(old, dict) or not _carried(old, subs):
        return _cleared(new, subs)
    keys = spec.map_match_keys(field)
    o_hash = _hash(field, old, spec, entry_id, None, mapping=True)
    if isinstance(new, dict):
        n_hash = _hash(field, new, spec, entry_id, None, mapping=True)
        if _unchanged(old, new, o_hash, n_hash, keys):
            return _kept(old, new, subs, keys)
    unsent = _changed_but_sent(new, old, _carried(old, subs))
    if not unsent:
        return _cleared(new, subs)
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
                sub_keys=unsent,
                reason=VALUE_CHANGED,
            )
        ],
    )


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
    ``removed`` row or the ``not_found`` row. Items that match and differ are
    ``key_ambiguous``: one row per item, each with the remove that singles it
    out, and a suggestion that favours none of them (S1, #2601)."""
    subs = spec.item_subkeys.get(field, ())
    olds = old if isinstance(old, list) else []
    key = record_key(field, item)
    if key is None or not isinstance(item, dict):
        hits = [o for o in olds if values_equal(o, item)]
    else:
        hits = _remove_hits(field, olds, item)
    if not hits:
        return None, {"field": field, "key": key}
    if any(not values_equal(h, hits[0]) for h in hits[1:]):
        indexes = [i for i, o in enumerate(olds) if any(o is h for h in hits)]
        rows = [
            _row(
                entry_id=entry_id,
                kb_name=kb_name,
                field=field,
                index=i,
                key=record_key(field, olds[i]),
                sub_keys=_carried(olds[i], subs),
                reason=KEY_AMBIGUOUS,
                olds=olds,
                left_out=spec.item_match_keys(field),
            )
            for i in indexes
        ]
        ways = [
            f"{field}[{i}]: `{text}`"
            for i, row in zip(indexes, rows, strict=True)
            if (text := _way_out_text(entry_id, kb_name, row))
        ]
        message = (
            f"Cannot update {field} on '{entry_id}': {len(hits)} items match "
            f"{json.dumps(json_safe_value(item))} and differ, so the remove cannot say "
            "which one it means. Nothing was written."
        )
        suggestion = (
            "Remove the one you mean: " + "; ".join(ways) + "."
            if ways
            else "No remove singles one out; edit the file to give them distinct keys."
        )
        raise MetaItemUnmatchedError(message, errors=rows, suggestion=suggestion)
    hit = hits[0]
    report = {
        "field": field,
        "key": record_key(field, hit),
        "sub_keys": {s: json_safe_value(hit[s]) for s in _carried(hit, subs)},
    }
    return hit, report
