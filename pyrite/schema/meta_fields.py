"""`meta_fields`: which of a type's fields and sub-keys are meta (#2568, ADR-0055 3a).

A KB opts in by declaring them in its own ``kb.yaml``::

    types:
      claim_note:
        meta_fields:
        - revision_log
        - claims[].outcome
        - review.agent_note

(A block list: in a flow list, ``[claims[].outcome]`` is not valid YAML.)

**A KB that declares no ``meta_fields`` behaves exactly as today** (ADR-0055
recorded decision 29): :func:`meta_spec_for` answers ``None`` and every caller
takes today's path. ``[]`` takes a type back out. ``meta_fields: defaults``
(top-level, or on a type) takes core's and the plugins' defaults; they are
defined in 0.28 (#2569), so this release ignores it, opts in to nothing, and
says so once (:func:`meta_fields_findings`, ``pyrite schema validate``).

**Never-meta keys and closed split lists** (3a.2, 3a.3). A key on
:data:`NEVER_META` is content in every KB and is refused if declared whole; a
sub-key of one may be declared only if it is on that field's split list
(:data:`SPLIT_LISTS`). The one machine-readable copy of both lists is
``conformance/meta-lists.json``; ``tests/test_meta_fields.py`` pins these
constants against it. A refused declaration is reported and ignored: it never
fails a read or a write.

**``value_hash``** (3.2): ``sha256:`` over the RFC 8785 (JCS) canonical JSON of
an item read as YAML 1.2 core values, every key on the field's closed split
list left out (declared or not), so declaring a sub-key meta, or recording a
check, never changes the hash. :func:`value_hash` raises
:class:`UnhashableValueError` for a value with no canonical JSON. It leaves out
the closed split list and nothing else: a ``kb.yaml`` declaration never
changes it (recorded decision 23).

**``item_match_hash``** is not ``value_hash``. The write-back comparison
(``services.meta_writes``, 3a.12) must also ignore the declared sub-keys of a
field with no split list (``findings[].note``, ``review.agent_note``), which
a bounded read leaves out, so it hashes the same canonical JSON with those
keys left out too and has its own name (#2601 round 3, the maintainer's
decision). On a split-list field the two are equal. Neither is returned by
any surface in 0.27.2.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .kb_schema import KBSchema

logger = logging.getLogger(__name__)

#: ADR-0055 3a.2: content in every KB, never declared meta whole.
NEVER_META: frozenset[str] = frozenset(
    {
        "id",
        "type",
        "title",
        "body",
        "links",
        "tags",
        "date",
        "status",
        "summary",
        "sources",
        "claims",
        "corrections",
        "aliases",
        "assignee",
        "assigned_at",
        "lifecycle",
        "_schema_version",
    }
)

#: ADR-0055 3a.3: the only sub-keys of a never-meta field's items that may be
#: declared meta. Every other never-meta field's list is empty.
SPLIT_LISTS: dict[str, tuple[str, ...]] = {
    "sources": ("verified", "verified_date", "verified_by", "archive_url", "confidence"),
    "claims": ("outcome", "checked", "read", "found_by", "verified_by"),
}

#: The spelling that opts in to core and plugin defaults (0.28, #2569).
DEFAULTS = "defaults"

_EACH = object()  # a `[]` segment: every item of a list
#: Any index as written: `[0]`, `[-1]`, `[ 0 ]` (the path parser reads each as
#: an int). Only `[]` itself is "every item" (ADR-0055 3a.3).
_INDEX = re.compile(r"\[(?!\])[^\]]*\]")


@dataclass(frozen=True)
class MetaSpec:
    """One type's effective declaration: what a bounded read leaves out."""

    #: Fields declared meta whole (``revision_log``).
    whole: frozenset[str] = frozenset()
    #: ``{field: sub-keys}`` declared on every item of a list (``claims[].outcome``).
    item_subkeys: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: ``{field: sub-keys}`` declared on a mapping (``provenance.agent_confidence``).
    map_subkeys: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def item_match_keys(self, field_name: str) -> tuple[str, ...]:
        """The keys :func:`item_match_hash` leaves out of an item of
        ``field_name``: its closed split list, or, for a field with none, its
        declared item sub-keys (a declaration on a split-list field is always
        on that list, 3a.3)."""
        return SPLIT_LISTS.get(field_name, self.item_subkeys.get(field_name, ()))

    def map_match_keys(self, field_name: str) -> tuple[str, ...]:
        """The keys :func:`item_match_hash` leaves out of the mapping
        ``field_name``: its declared sub-keys (no never-meta field is a
        mapping with a split list, ADR-0055 3a.3)."""
        return self.map_subkeys.get(field_name, ())


class UnhashableValueError(ValueError):
    """A value with no canonical JSON (ADR-0055 3.2, "What cannot be hashed").

    ``reason`` is one of ``non_finite``, ``integer_out_of_range``,
    ``datetime_without_offset``, ``non_string_key``, ``invalid_string``,
    ``unsupported_value``."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


# --- value_hash ----------------------------------------------------------------

_MAX_SAFE = 2**53 - 1


def _number(value: float) -> str:
    """A finite float in JCS's form (ECMAScript ``Number.prototype.toString``)."""
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    # repr() gives the shortest digits that read back as this double.
    digits_t = Decimal(repr(abs(value))).normalize().as_tuple()
    digits = "".join(str(d) for d in digits_t.digits)
    k = len(digits)
    # A finite float's exponent is an int; only NaN and infinities carry a letter.
    n = cast(int, digits_t.exponent) + k  # value = 0.d1..dk x 10^n
    if k <= n <= 21:
        text = digits + "0" * (n - k)
    elif 0 < n <= 21:
        text = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        text = "0." + "0" * (-n) + digits
    else:
        exp = n - 1
        mant = digits[0] + ("." + digits[1:] if k > 1 else "")
        text = f"{mant}e{'+' if exp >= 0 else '-'}{abs(exp)}"
    return sign + text


def _valid_text(value: str) -> bool:
    """Whether ``value`` is Unicode JCS can write as UTF-8: no lone surrogate."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _to_json(value: Any) -> Any:
    """``value`` (as the YAML 1.2 core loader read it) as plain JSON data."""
    if isinstance(value, str):
        if not _valid_text(value):
            raise UnhashableValueError(
                "invalid_string", f"the string {value!r} is not valid Unicode (a lone surrogate)"
            )
        return str(value)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if abs(value) > _MAX_SAFE:
            raise UnhashableValueError(
                "integer_out_of_range", f"the integer {value} is outside ±(2^53 − 1)"
            )
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise UnhashableValueError("non_finite", f"{value} is not a finite number")
        return float(value)
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise UnhashableValueError(
                "datetime_without_offset", f"the datetime {value.isoformat()} has no offset"
            )
        utc = value.astimezone(_dt.UTC)
        text = utc.strftime("%Y-%m-%dT%H:%M:%S")
        if utc.microsecond:
            text += ("." + f"{utc.microsecond:06d}").rstrip("0")
        return text + "Z"
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str) or isinstance(key, bool):
                raise UnhashableValueError(
                    "non_string_key", f"the mapping key {key!r} does not read as a string"
                )
            out[_to_json(key)] = _to_json(item)
        return out
    if isinstance(value, list | tuple):
        return [_to_json(item) for item in value]
    raise UnhashableValueError("unsupported_value", f"cannot hash a {type(value).__name__}")


def _emit(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, dict):
        keys = sorted(value, key=lambda k: k.encode("utf-16-be"))
        return "{" + ",".join(f"{_emit(k)}:{_emit(value[k])}" for k in keys) + "}"
    return "[" + ",".join(_emit(item) for item in value) + "]"


def canonical_json(value: Any) -> str:
    """RFC 8785 (JCS) text of ``value`` under ADR-0055 3.2's YAML-to-JSON mapping."""
    return _emit(_to_json(value))


def _sha256_without(item: Any, leave_out: tuple[str, ...]) -> str:
    if isinstance(item, Mapping):
        item = {k: v for k, v in item.items() if k not in leave_out}
    text = canonical_json(item)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def value_hash(field_name: str, item: Any) -> str:
    """The ``value_hash`` of one item of ``field_name`` (ADR-0055 3.2): every
    key on the field's closed split list left out, and nothing else."""
    return _sha256_without(item, SPLIT_LISTS.get(field_name, ()))


def item_match_hash(item: Any, leave_out: tuple[str, ...]) -> str:
    """The write-back comparison's hash (3a.12): ``item`` with ``leave_out``
    (:meth:`MetaSpec.item_match_keys` / :meth:`MetaSpec.map_match_keys`) left
    out. Not ``value_hash``: it also leaves out declared sub-keys."""
    return _sha256_without(item, leave_out)


def unhashable_reason(value: Any) -> str | None:
    """Why ``value`` has no canonical JSON (an :class:`UnhashableValueError`
    reason), or ``None`` when it has one. A check, never a raise: the write
    path asks it before it hashes."""
    if isinstance(value, str):
        return None if _valid_text(value) else "invalid_string"
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return "integer_out_of_range" if abs(value) > _MAX_SAFE else None
    if isinstance(value, float):
        return None if math.isfinite(value) else "non_finite"
    if isinstance(value, _dt.datetime):
        offset = value.tzinfo.utcoffset(value) if value.tzinfo else None
        return "datetime_without_offset" if offset is None else None
    if isinstance(value, _dt.date):
        return None
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                return "non_string_key"
            reason = unhashable_reason(key) or unhashable_reason(item)
            if reason:
                return reason
        return None
    if isinstance(value, list | tuple):
        return next((r for r in map(unhashable_reason, value) if r), None)
    return "unsupported_value"


# --- the declaration -------------------------------------------------------------


def _aliases(kb_schema: KBSchema, entry_type: str) -> dict[str, str]:
    from ..models.core_types import get_entry_class
    from .field_aliases import class_field_aliases, field_aliases

    # get_entry_class falls back to GenericEntry for a type no class names.
    merged = dict(class_field_aliases(get_entry_class(entry_type), entry_type))
    merged.update(field_aliases(entry_type, kb_schema))
    return merged


def _list_fields(kb_schema: KBSchema, entry_type: str) -> set[str]:
    from .field_schema import LIST_FIELD_TYPES

    # type_fields guards its own plugin-registry call.
    declared = kb_schema.type_fields(entry_type)
    return {name for name, fs in declared.items() if fs.field_type in LIST_FIELD_TYPES}


def _known_fields(kb_schema: KBSchema, entry_type: str) -> set[str]:
    """Every field the type names: its model's own and its declared ones."""
    import dataclasses

    from ..models.core_types import get_entry_class

    cls = get_entry_class(entry_type)
    own = {f.name for f in dataclasses.fields(cls)} if dataclasses.is_dataclass(cls) else set()
    return own | set(kb_schema.type_fields(entry_type))


def _split_list_text(field_name: str) -> str:
    keys = SPLIT_LISTS.get(field_name, ())
    return ", ".join(f"`{k}`" for k in keys) if keys else "none"


def _parse(
    raw: Any, aliases: dict[str, str], list_fields: set[str]
) -> tuple[tuple[str, Any] | None, str | None]:
    """One declaration as ``((field, kind/sub), None)`` or ``(None, refusal)``.

    The kinds are ``("revision_log", None)`` whole, ``("claims", (_EACH,
    "outcome"))`` an item sub-key, ``("provenance", "agent_confidence")`` a
    mapping sub-key. Parsed by the write's own path parser, with ``[]`` read
    as "every item"; checked on the canonical key (ADR-0055 3a.5)."""
    from ..utils.field_path import parse_field_path

    if not isinstance(raw, str) or not raw.strip():
        return None, f"`{raw!r}` is not a field path"
    path = raw.strip()
    indexes = _INDEX.findall(path)
    if indexes:
        try:
            # The write's own reading of an index (``int()``): `[ -1 ]` and
            # `[+0]` are indexes, `[abc]` is not and the path cannot be read.
            for bracket in indexes:
                int(bracket[1:-1])
        except ValueError:
            return None, f"cannot read the path `{path}`"
        spelled = _INDEX.sub("[]", path)
        return None, (f"`{path}` names one item, not every item: declare it as `{spelled}`")
    marked = path.replace("[]", "[0]")
    try:
        parsed = list(parse_field_path(marked))
    except ValueError:
        return None, f"cannot read the path `{path}`"
    segs: list[Any] = [_EACH if isinstance(s, int) else s for s in parsed]
    if segs[0] == "metadata" and len(segs) > 1 and isinstance(segs[1], str):
        segs = segs[1:]
    name = aliases.get(segs[0], segs[0])
    if name == "metadata":
        # N3, N1 (#2601): `metadata` is the bag of custom fields, not a field.
        # Checked on the normalized name, so `metadata.metadata` (any number of
        # prefixes) is refused too: declared, bounded reads would drop the bag.
        return None, (
            f"`{path}` cannot be declared meta: `metadata` is the bag of custom fields, "
            "not a field; declare the field inside it (`metadata.<field>` or `<field>`)"
        )
    rest = segs[1:]
    shown = f"`{path}`"
    if not rest:
        if name in NEVER_META:
            return None, (
                f"{shown} cannot be declared meta: `{name}` is content in every KB "
                "(a never-meta key, ADR-0055 3a.2)"
            )
        return (name, None), None
    if len(rest) == 2 and rest[0] is _EACH and isinstance(rest[1], str):
        sub = rest[1]
        if name in NEVER_META and sub not in SPLIT_LISTS.get(name, ()):
            return None, (
                f"{shown} cannot be declared meta: `{name}` is never meta, and only "
                f"the keys on its split list may be: {_split_list_text(name)}"
            )
        return (name, (_EACH, sub)), None
    if len(rest) == 1 and isinstance(rest[0], str):
        sub = rest[0]
        if name in SPLIT_LISTS or name in list_fields:
            return None, (
                f"`{path}`: `{name}` is a list; declare its items' key as `{name}[].{sub}`"
            )
        if name in NEVER_META:
            return None, (
                f"{shown} cannot be declared meta: `{name}` is never meta, and only "
                f"the keys on its split list may be: {_split_list_text(name)}"
            )
        return (name, sub), None
    if len(rest) == 1 and rest[0] is _EACH and name in NEVER_META:
        return None, (
            f"{shown} cannot be declared meta: `{name}` is never meta, and only "
            f"the keys on its split list may be: {_split_list_text(name)}"
        )
    return None, (
        f"`{path}` is not a declaration this release reads: name a field, "
        "`field[].key` or `field.key`"
    )


@dataclass
class _Resolved:
    spec: MetaSpec | None
    findings: list[dict[str, str]]


def _resolve(kb_schema: KBSchema, type_name: str, raw: Any) -> _Resolved:
    where = f"<type:{type_name}>"
    findings: list[dict[str, str]] = []

    def add(message: str, severity: str = "error") -> None:
        findings.append(
            {
                "where": where,
                "message": f"Type '{type_name}': meta_fields: {message}",
                "severity": severity,
            }
        )

    if raw is None or raw == []:
        return _Resolved(None, findings)
    if raw == DEFAULTS:
        add(
            "`defaults` is defined from 0.28 (#2569); this release ignores it, so the "
            "type opts in to nothing",
            "warning",
        )
        return _Resolved(None, findings)
    if not isinstance(raw, list):
        add(f"must be a list of field paths or `defaults`, got {type(raw).__name__}; ignored")
        return _Resolved(None, findings)
    aliases = _aliases(kb_schema, type_name)
    lists = _list_fields(kb_schema, type_name)
    known: set[str] | None = None
    whole: list[str] = []
    items: dict[str, list[str]] = {}
    maps: dict[str, list[str]] = {}
    for declaration in raw:
        parsed, refusal = _parse(declaration, aliases, lists)
        if refusal:
            add(refusal + "; ignored")
            continue
        assert parsed is not None
        name, kind = parsed
        if kind is None:
            if name not in whole:
                whole.append(name)
        elif isinstance(kind, tuple):
            items.setdefault(name, [])
            if kind[1] not in items[name]:
                items[name].append(kind[1])
        else:
            maps.setdefault(name, [])
            if kind not in maps[name]:
                maps[name].append(kind)
            if known is None:
                known = _known_fields(kb_schema, type_name)
            if name not in known:
                # N5 (#2601): nothing says whether `name` is a mapping, so it
                # is read per entry; where it holds a list, nothing is left out.
                add(
                    f"`{declaration}`: `{name}` is not a field this type declares, so "
                    "whether it is a mapping is read per entry: where it holds a list, "
                    f"nothing is left out (declare a list's key as `{name}[].{kind}`, or "
                    f"declare `{name}` in `fields`)",
                    "warning",
                )
    for name in whole:
        items.pop(name, None)
        maps.pop(name, None)
    if not (whole or items or maps):
        return _Resolved(None, findings)
    return _Resolved(
        MetaSpec(
            whole=frozenset(whole),
            item_subkeys={k: tuple(v) for k, v in items.items()},
            map_subkeys={k: tuple(v) for k, v in maps.items()},
        ),
        findings,
    )


_SAID_ONCE: set[tuple[int, str]] = set()


def _opted_in_at_all(kb_schema: KBSchema | None) -> bool:
    if kb_schema is None:
        return False
    if getattr(kb_schema, "meta_fields", None) is not None:
        return True
    return any(getattr(ts, "meta_fields", None) is not None for ts in kb_schema.types.values())


def meta_spec_for(kb_schema: KBSchema | None, entry_type: str) -> MetaSpec | None:
    """The effective declaration for ``entry_type``, or ``None``: not opted in.

    ``None`` is today's behaviour, every surface (decision 29). Only the
    type's own list counts in this release; refused declarations are left
    out (and reported by :func:`meta_fields_findings`)."""
    if not _opted_in_at_all(kb_schema):
        return None
    assert kb_schema is not None
    ts = kb_schema.types.get(entry_type)
    raw = getattr(ts, "meta_fields", None) if ts is not None else None
    if raw is None and kb_schema.meta_fields == DEFAULTS:
        key = (id(kb_schema), entry_type)
        if key not in _SAID_ONCE:
            _SAID_ONCE.add(key)
            logger.info(
                "kb.yaml `meta_fields: defaults` is defined from 0.28 (#2569); "
                "ignored, so type %r opts in to nothing",
                entry_type,
            )
        return None
    # N7 (#2601): a read across many rows asks once per type, not per row.
    # The cache lives on the schema object, so a re-read kb.yaml (a new
    # KBSchema) starts afresh; it is keyed on the registered plugins too,
    # since a plugin's field types decide whether `f.k` names a list (N6).
    cache_key = (entry_type, _plugin_names())
    cache = kb_schema._meta_spec_cache
    if cache_key not in cache:
        cache[cache_key] = _resolve(kb_schema, entry_type, raw).spec
    return cast("MetaSpec | None", cache[cache_key])


def _plugin_names() -> tuple[str, ...]:
    """The registered plugins, for the cache key. Discovery (non-strict)
    logs a plugin that fails to load and raises only ``PluginError``, which
    ``type_fields`` survives too: then the key is the empty registry."""
    from ..exceptions import PluginError
    from ..plugins import get_registry

    try:
        return tuple(get_registry().list_plugins())
    except PluginError:
        return ()


def meta_fields_findings(kb_schema: KBSchema) -> list[dict[str, str]]:
    """What is wrong or ignored in a ``kb.yaml``'s ``meta_fields``.

    Each finding is ``{where, message, severity}``: ``error`` for a refused
    declaration (a never-meta key, a sub-key off a split list, an index or a
    missing ``[]``), ``warning`` for ``defaults``, which this release ignores.
    """
    out: list[dict[str, str]] = []
    top = getattr(kb_schema, "meta_fields", None)
    if top is not None:
        if top == DEFAULTS:
            out.append(
                {
                    "where": "<kb.yaml>",
                    "message": "meta_fields: `defaults` is defined from 0.28 (#2569); this "
                    "release ignores it, so the KB opts in to nothing",
                    "severity": "warning",
                }
            )
        else:
            out.append(
                {
                    "where": "<kb.yaml>",
                    "message": "top-level meta_fields takes only `defaults`; declare a list "
                    "under `types.<type>.meta_fields`; ignored",
                    "severity": "error",
                }
            )
    for type_name, ts in kb_schema.types.items():
        raw = getattr(ts, "meta_fields", None)
        if raw is not None:
            out.extend(_resolve(kb_schema, type_name, raw).findings)
    return out
