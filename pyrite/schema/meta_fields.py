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
(top-level, or on a type) takes the type's merged defaults (#2569,
:func:`merged_defaults`): core's, declared on the model beside
``managed_fields`` (``Entry.meta_field_defaults``, ADR-0055 3a.11), and every
plugin's ``get_meta_field_defaults()`` for that type name. The defaults are a
menu, not a behaviour: on their own they move, hide or write nothing. A
type's own list replaces them, and :func:`defaults_left_out` names what it
leaves out, so taking one back is never silent.

**The three writer names** (:data:`WRITER_NAMES`) name a writer's output, not
a frontmatter key. A type that declares a field of one of those names and
also lists the name has the declaration refused as ambiguous. An accepted
writer name goes to :attr:`MetaSpec.writers`, never ``whole`` (N6, #2653): a
file key of that name is content to every reader.

**Never-meta keys and closed split lists** (3a.2, 3a.3). A key on
:data:`NEVER_META` is content in every KB and is refused if declared whole. A
sub-key of any list's items may be declared only if it is on that field's
split list (:data:`SPLIT_LISTS`); a list with none (``steps``, ``links``) has
no declarable sub-key (#3021). A plugin may define a split list for any list
in its own types, never for one of core's; no plugin hook exists yet, so today
no plugin list has one. A mapping's sub-key is not bound by this, but may not
take a name a ledger record keeps for itself (:data:`RESERVED_SUB_KEYS`,
#3029). The one machine-readable copy of these lists is
``conformance/meta-lists.json``; ``tests/test_meta_fields.py`` and
``tests/test_kb_meta_moved_records.py`` pin these constants against it. A refused declaration is reported and ignored: it never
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
mapping (``review.agent_note``), which a bounded read leaves out, so it
hashes the same canonical JSON with those keys left out too and has its own
name (#2601 round 3, the maintainer's decision). On a list's item the two are
equal. Neither is returned by any surface in 0.27.2.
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

#: ADR-0055 3a.3: the only sub-keys of a list's items that may be declared
#: meta. Every other list, never-meta or not, has none (#3021). Core's lists
#: only: a plugin may define one for any list in its own types, but no plugin
#: hook exists yet, so today no plugin list has one.
SPLIT_LISTS: dict[str, tuple[str, ...]] = {
    "sources": ("verified", "verified_date", "verified_by", "archive_url", "confidence"),
    "claims": ("outcome", "checked", "read", "found_by", "verified_by"),
}

#: The keys a record keeps for itself at the top level of its ``data`` (ADR-0055
#: 3.2): the field the record is about, ``move``'s hint of the lines it took,
#: and the mark of a moved record (``meta_ledger.is_moved``).
SOURCE_KEY = "source_key"
RESTORE = "restore"
MOVED = "moved"

#: ADR-0055 3.2, rule 9: a mapping's sub-keys sit beside those keys in ``data``,
#: so none may be declared under one of their names (#3029). The one list.
RESERVED_SUB_KEYS: tuple[str, ...] = (SOURCE_KEY, RESTORE, MOVED)

#: The spelling that opts in to core and plugin defaults (#2569).
DEFAULTS = "defaults"

#: ADR-0055 3a.1: defaults that name a writer whose output is not a
#: frontmatter field today (the checkpoint section a task's body gains, review
#: records, QA assessments).
WRITER_NAMES: tuple[str, ...] = ("checkpoints", "reviews", "qa_assessments")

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
    #: Writer names declared (:data:`WRITER_NAMES`): a writer's records, never
    #: a frontmatter key (N6, #2653). Kept apart from ``whole``, so a file's
    #: own ``reviews:`` key is content to ``move``, a bounded read and a rebuild.
    writers: frozenset[str] = frozenset()
    #: ``{field: names}`` refused because the name is reserved
    #: (:data:`RESERVED_SUB_KEYS`). Not in effect: read only to look for values
    #: an earlier ``move`` left in the ledger (``meta_ledger.held_back``, #3029).
    refused_reserved: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def in_effect(self) -> bool:
        """Whether anything is declared that was not refused."""
        return bool(self.whole or self.item_subkeys or self.map_subkeys or self.writers)

    def item_match_keys(self, field_name: str) -> tuple[str, ...]:
        """The keys :func:`item_match_hash` leaves out of an item of
        ``field_name``: its closed split list, as :func:`value_hash` does (an
        item sub-key is only ever declared on that list, 3a.3)."""
        return SPLIT_LISTS.get(field_name, ())

    def map_match_keys(self, field_name: str) -> tuple[str, ...]:
        """The keys :func:`item_match_hash` leaves out of the mapping
        ``field_name``: its declared sub-keys (no field with a split
        list is a mapping, ADR-0055 3a.3)."""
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


def json_value(value: Any) -> Any:
    """``value`` (as the YAML 1.2 core loader read it) as the JSON data a
    ledger record holds in ``data`` (ADR-0055 3.2, N4 of #2653): the YAML
    number kind kept, an int as an int and a float as a float (``1.0`` stays
    ``1.0``), where :func:`canonical_json` writes both as ``1``. Raises
    :class:`UnhashableValueError` for what has no canonical JSON, as the
    hash does, so a value a record can hold is always one it can hash."""
    return _to_json(value)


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
    out. Not ``value_hash``: it also leaves out a mapping's declared sub-keys."""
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


def _off_split_list(shown: str, name: str) -> str:
    """The refusal of a sub-key of ``name`` that is not on its split list."""
    if name not in NEVER_META and name not in SPLIT_LISTS:
        return (
            f"{shown} cannot be declared meta: `{name}` has no split list, and a key of a "
            "list's items may be declared only if it is on the field's split list "
            "(ADR-0055 3a.3)"
        )
    why = "is never meta" if name in NEVER_META else "is a list"
    return (
        f"{shown} cannot be declared meta: `{name}` {why}, and only "
        f"the keys on its split list may be: {_split_list_text(name)}"
    )


def _reserved_sub_key(declaration: Any, sub: str) -> str:
    """The refusal of a mapping's sub-key under a reserved name (#3029)."""
    names = ", ".join(f"`{k}`" for k in RESERVED_SUB_KEYS)
    return (
        f"`{str(declaration).strip()}` cannot be declared meta: `{sub}` is reserved, a key a "
        f"ledger record keeps for itself ({names}; ADR-0055 3.2), so the value stays in the "
        "file. If an earlier version's `pyrite kb meta move` took one out, `pyrite index health` "
        "names it when the record shows it; for a mapping written in flow style the record may "
        "not show it, so check the entry file's git history. Run `pyrite kb meta inline` first, "
        "then put the value back by hand, then remove this declaration"
    )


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
        _, refusal = _parse(spelled, aliases, list_fields)
        if refusal:  # never advise a spelling that is refused too
            return None, f"`{path}` names one item, not every item, and {refusal}"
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
        if sub not in SPLIT_LISTS.get(name, ()):
            return None, _off_split_list(shown, name)
        return (name, (_EACH, sub)), None
    if len(rest) == 1 and isinstance(rest[0], str):
        sub = rest[0]
        if name in SPLIT_LISTS:
            return None, (
                f"`{path}`: `{name}` is a list; declare its items' key as `{name}[].{sub}`"
            )
        if name in NEVER_META or name in list_fields:
            return None, _off_split_list(shown, name)
        return (name, sub), None
    if len(rest) == 1 and rest[0] is _EACH and name in NEVER_META:
        return None, _off_split_list(shown, name)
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
        raw = merged_defaults(kb_schema, type_name)
    if not isinstance(raw, list):
        add(f"must be a list of field paths or `defaults`, got {type(raw).__name__}; ignored")
        return _Resolved(None, findings)
    aliases = _aliases(kb_schema, type_name)
    lists = _list_fields(kb_schema, type_name)
    known: set[str] | None = None
    declared_fields: set[str] | None = None
    whole: list[str] = []
    writers: list[str] = []
    items: dict[str, list[str]] = {}
    maps: dict[str, list[str]] = {}
    reserved: dict[str, list[str]] = {}
    for declaration in raw:
        parsed, refusal = _parse(declaration, aliases, lists)
        if refusal:
            add(refusal + "; ignored")
            continue
        assert parsed is not None
        name, kind = parsed
        if kind is None and name in WRITER_NAMES:
            if declared_fields is None:
                declared_fields = _known_fields(kb_schema, type_name)
            if name in declared_fields:
                add(
                    f"`{declaration}` is ambiguous: `{name}` names a writer's records "
                    f"(ADR-0055 3a.1) and a field this type declares; rename the field; "
                    "ignored"
                )
                continue
            # N6 (#2653): a writer name never matches a frontmatter key.
            if name not in writers:
                writers.append(name)
            continue
        if kind is None:
            if name not in whole:
                whole.append(name)
        elif isinstance(kind, tuple):
            items.setdefault(name, [])
            if kind[1] not in items[name]:
                items[name].append(kind[1])
        elif kind in RESERVED_SUB_KEYS:
            add(_reserved_sub_key(declaration, kind) + "; ignored")
            if kind not in reserved.setdefault(name, []):
                reserved[name].append(kind)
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
                    f"nothing is left out (`{name}[].{kind}` is refused: `{name}` has no split "
                    f"list; declare `{name}` in `fields` if it is a mapping)",
                    "warning",
                )
    for name in whole:
        items.pop(name, None)
        maps.pop(name, None)
    if not (whole or items or maps or writers or reserved):
        return _Resolved(None, findings)
    return _Resolved(
        MetaSpec(
            whole=frozenset(whole),
            item_subkeys={k: tuple(v) for k, v in items.items()},
            map_subkeys={k: tuple(v) for k, v in maps.items()},
            writers=frozenset(writers),
            refused_reserved={k: tuple(v) for k, v in reserved.items()},
        ),
        findings,
    )


def opted_in_at_all(kb_schema: KBSchema | None) -> bool:
    """Whether the KB declares ``meta_fields`` anywhere: at its top level or
    under any type. A KB that does not has no meta (ADR-0055 3a.8)."""
    if kb_schema is None:
        return False
    if getattr(kb_schema, "meta_fields", None) is not None:
        return True
    return any(getattr(ts, "meta_fields", None) is not None for ts in kb_schema.types.values())


def merged_defaults(kb_schema: KBSchema | None, entry_type: str) -> list[str]:
    """The names ``meta_fields: defaults`` takes for ``entry_type``, sorted:
    core's (the type's model, ``meta_field_defaults``) and every plugin's
    ``get_meta_field_defaults()`` for that type name (#2569, ADR-0055 3a.1)."""
    from ..exceptions import PluginError
    from ..models.core_types import get_entry_class
    from ..plugins import get_registry

    names = set(getattr(get_entry_class(entry_type), "meta_field_defaults", frozenset()))
    try:
        names |= get_registry().get_all_meta_field_defaults().get(entry_type, frozenset())
    except PluginError:
        pass
    return sorted(names)


def _raw_for(kb_schema: KBSchema, entry_type: str) -> Any:
    """The type's declaration as written, the KB-wide ``defaults`` standing in
    for a type that writes none."""
    ts = kb_schema.types.get(entry_type)
    raw = getattr(ts, "meta_fields", None) if ts is not None else None
    if raw is None and kb_schema.meta_fields == DEFAULTS:
        return DEFAULTS
    return raw


def defaults_left_out(kb_schema: KBSchema | None, entry_type: str) -> list[str]:
    """The merged defaults a type's own list leaves out, sorted: what
    ``orient``, ``kb_orient`` and ``index health`` name so that taking one
    back is never silent (ADR-0055 3a.1). Empty for a type that takes
    ``defaults``, and for a KB that has not opted in."""
    if not opted_in_at_all(kb_schema):
        return []
    assert kb_schema is not None
    raw = _raw_for(kb_schema, entry_type)
    if raw is None or raw == DEFAULTS:
        return []
    spec = meta_spec_for(kb_schema, entry_type)
    kept = set(spec.whole) | set(spec.writers) if spec is not None else set()
    return [name for name in merged_defaults(kb_schema, entry_type) if name not in kept]


def meta_spec_for(kb_schema: KBSchema | None, entry_type: str) -> MetaSpec | None:
    """The effective declaration for ``entry_type``, or ``None``: not opted in.

    ``None`` is today's behaviour, every surface (decision 29). The type's
    own list or ``defaults``, else the KB-wide ``defaults``; refused
    declarations are left out (and reported by :func:`meta_fields_findings`)."""
    spec = declared_spec_for(kb_schema, entry_type)
    return spec if spec is not None and spec.in_effect else None


def declared_spec_for(kb_schema: KBSchema | None, entry_type: str) -> MetaSpec | None:
    """:func:`meta_spec_for`, but a spec too for a type whose only declarations
    were refused for a reserved name: nothing in it is in effect, and
    ``refused_reserved`` says what ``index health`` and ``kb meta inline``
    look for in its ledgers (#3029)."""
    if not opted_in_at_all(kb_schema):
        return None
    assert kb_schema is not None
    raw = _raw_for(kb_schema, entry_type)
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
    declaration (a never-meta key, a sub-key off a split list, a mapping's
    sub-key under a reserved name, an index or a missing ``[]``, a writer name
    a field of the type also has).
    ``defaults`` is a declaration like any other: the KB-wide one is checked
    on every type it reaches (the types ``kb.yaml`` declares without a list
    of their own).
    """
    out: list[dict[str, str]] = []
    top = getattr(kb_schema, "meta_fields", None)
    if top is not None:
        if top != DEFAULTS:
            out.append(
                {
                    "where": "<kb.yaml>",
                    "message": "top-level meta_fields takes only `defaults`; declare a list "
                    "under `types.<type>.meta_fields`; ignored",
                    "severity": "error",
                }
            )
    for type_name in kb_schema.types:
        raw = _raw_for(kb_schema, type_name)
        if raw is not None:
            out.extend(_resolve(kb_schema, type_name, raw).findings)
    return out


def declared_paths(spec: MetaSpec) -> list[str]:
    """A resolved declaration as the paths it declares, sorted: whole fields,
    ``field[].key`` and ``field.key``."""
    paths = set(spec.whole) | set(spec.writers)
    paths |= {f"{f}[].{s}" for f, subs in spec.item_subkeys.items() for s in subs}
    paths |= {f"{f}.{s}" for f, subs in spec.map_subkeys.items() for s in subs}
    return sorted(paths)


def meta_fields_summary(kb_schema: KBSchema | None, types: list[str]) -> dict[str, Any] | None:
    """What ``orient``, ``kb_orient`` and ``index health`` show (ADR-0055
    3a.1, #2569): per type the KB has opted in, or has taken back out with its
    own list, ``{"in_effect": [...], "defaults_left_out": [...]}``. ``None``
    for a KB that has not opted in: those surfaces show nothing new."""
    if not opted_in_at_all(kb_schema):
        return None
    assert kb_schema is not None
    out: dict[str, Any] = {}
    for type_name in sorted(set(types) | set(kb_schema.types)):
        spec = meta_spec_for(kb_schema, type_name)
        left_out = defaults_left_out(kb_schema, type_name)
        if spec is None and not left_out:
            continue
        out[type_name] = {
            "in_effect": declared_paths(spec) if spec is not None else [],
            "defaults_left_out": left_out,
        }
    return out
