"""Slot maps: which of a type's fields a protocol reads (ADR-0056 section 4).

``slots:`` in ``kb.yaml`` wins over a plugin's ``get_type_metadata()``, which
wins over the defaults. A binding is data; nothing here loads an entry.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from .registry import PROTOCOLS, Protocol, Slot


@dataclass(frozen=True)
class Source:
    """Where a slot's value comes from: a field of the entry, or a constant."""

    kind: str  # "field" | "const"
    value: Any
    #: An identifier's scheme (``identifiers: {doi: doi_field}``).
    label: str = ""

    def read(self, values: dict[str, Any]) -> Any:
        return values.get(self.value) if self.kind == "field" else self.value


@dataclass(frozen=True)
class Binding:
    protocol: str
    slots: dict[str, tuple[Source, ...]]
    origin: str  # "default" | "declared"

    def first(self, slot: str) -> Source | None:
        sources = self.slots.get(slot)
        return sources[0] if sources else None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, sources in self.slots.items():
            shown = [s.value if s.kind == "field" else {"const": s.value} for s in sources]
            if any(s.label for s in sources):
                out[name] = {s.label: v for s, v in zip(sources, shown, strict=True)}
            else:
                out[name] = shown[0] if len(shown) == 1 else shown
        return out


@dataclass
class TypeBindings:
    """A type's bindings and what was wrong or worth saying about them."""

    type_name: str
    bindings: list[Binding] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    #: Priority values in their declared order, and the settled statuses:
    #: the two facts of the type, not of the entry, a projection needs.
    priority_order: tuple[str, ...] = ()
    settled: frozenset[str] = frozenset()
    #: Protocols the type satisfies: a needed slot is bound to a declared field.
    satisfied: frozenset[str] = frozenset()
    #: Those of them only the type's Python class gives the field for: no
    #: schema says so, so another engine reading the files cannot know.
    by_class: frozenset[str] = frozenset()
    #: The declared references: each is an edge, whatever the slots say.
    references: tuple[str, ...] = ()

    def shown(self) -> dict[str, Any]:
        """``{protocol: {slot: field}}`` for the protocols the type satisfies."""
        out: dict[str, Any] = {}
        for b in self.bindings:
            if b.protocol not in self.satisfied:
                continue
            held = out.get(b.protocol)
            if held is None:
                out[b.protocol] = b.to_dict()
            else:
                out[b.protocol] = [*(held if isinstance(held, list) else [held]), b.to_dict()]
        return out

    def fingerprint(self) -> str:
        """A hash of every fact a projection takes from the schema."""
        facts = [
            [[b.protocol, b.origin, b.to_dict()] for b in self.bindings],
            list(self.priority_order),
            sorted(self.settled),
            list(self.references),
        ]
        return hashlib.sha256(json.dumps(facts, default=str).encode()).hexdigest()[:16]


def default_binding(protocol: Protocol) -> Binding | None:
    slots: dict[str, tuple[Source, ...]] = {}
    for slot in protocol.slots:
        if slot.default is not None:
            names = (slot.default,) if isinstance(slot.default, str) else slot.default
            slots[slot.name] = tuple(Source("field", n) for n in names)
    return Binding(protocol.name, slots, "default") if slots else None


class _Reader:
    """Reads one type's ``slots:`` value, collecting findings, never raising."""

    def __init__(self, type_name: str, fields: dict[str, str], findings: list[dict[str, Any]]):
        self.type_name, self.fields, self.findings = type_name, fields, findings

    def report(self, severity: str, code: str, protocol: str, message: str, **where: Any) -> None:
        self.findings.append(
            {
                "type": self.type_name,
                "protocol": protocol,
                "severity": severity,
                "code": code,
                "message": f"Type '{self.type_name}', protocol '{protocol}': {message}",
                **where,
            }
        )

    def source(self, protocol: str, slot: Slot, raw: Any, label: str = "") -> Source | None:
        where = {"slot": slot.name}
        if isinstance(raw, dict) and set(raw) == {"const"}:
            if slot.constant:
                return Source("const", raw["const"], label)
            self.report(
                "error",
                "slot_constant",
                protocol,
                f"slot '{slot.name}' needs a field, not a constant",
                **where,
            )
            return None
        if isinstance(raw, (bool, int, float)) and slot.constant:
            return Source("const", raw, label)
        if not isinstance(raw, str) or not raw.strip():
            self.report(
                "error", "slot_shape", protocol, f"slot '{slot.name}' must name a field", **where
            )
            return None
        name = raw.strip().removeprefix("metadata.")
        where["field"] = name
        field_type = self.fields.get(name)
        if field_type is None:
            if slot.constant:
                # The ADR's `kind: payment`. A misspelled field looks the same,
                # so it is said aloud; `{const: payment}` says it is meant.
                self.report(
                    "info",
                    "slot_read_as_constant",
                    protocol,
                    f"slot '{slot.name}': '{name}' is not a declared field, so it is read as the "
                    f"constant '{name}'. Write {{const: {name}}} if that is meant",
                    **where,
                )
                return Source("const", name, label)
            self.report(
                "error",
                "slot_field_undeclared",
                protocol,
                f"slot '{slot.name}' names field '{name}', which the type does not declare",
                **where,
            )
            return None
        if slot.accepts and field_type and field_type not in slot.accepts:
            self.report(
                "error",
                "slot_field_type",
                protocol,
                f"slot '{slot.name}' cannot read field '{name}': its type is '{field_type}', "
                f"and the slot takes {', '.join(sorted(slot.accepts))}",
                **where,
            )
            return None
        return Source("field", name, label)

    def binding(self, protocol: Protocol, raw: Any) -> Binding | None:
        if not isinstance(raw, dict):
            self.report(
                "error",
                "slots_shape",
                protocol.name,
                "a slot map must be a mapping of slot to field",
            )
            return None
        known = {s.name: s for s in protocol.slots}
        slots: dict[str, tuple[Source, ...]] = {}
        for name, value in raw.items():
            slot = known.get(name)
            if slot is None:
                self.report(
                    "error",
                    "slot_unknown",
                    protocol.name,
                    f"there is no slot '{name}'; its slots are {', '.join(known)}",
                    slot=str(name),
                )
                continue
            if isinstance(value, dict) and set(value) != {"const"}:
                items = [(str(label), v) for label, v in value.items()]
            elif isinstance(value, list):
                items = [("", v) for v in value]
            else:
                items = [("", value)]
            sources = [self.source(protocol.name, slot, v, label) for label, v in items]
            if kept := tuple(s for s in sources if s is not None):
                slots[name] = kept
        required = ("from", "to") if protocol.name == "connective" else ()
        missing = [n for n in required if n not in slots]
        if missing or not any(n in slots for n in protocol.needs):
            self.report(
                "error",
                "slot_required",
                protocol.name,
                f"no usable binding for {', '.join(missing or protocol.needs)}",
            )
            return None
        return Binding(protocol.name, slots, "declared")


def read_bindings(
    type_name: str,
    *,
    fields: dict[str, str],
    protocols: list[str],
    slots: Any,
    priority_order: tuple[str, ...] = (),
    settled: frozenset[str] = frozenset(),
) -> TypeBindings:
    """A type's bindings from its declaration.

    ``fields`` is ``{name: field type}`` from the merged schema, with ``""``
    for a field only the type's class declares. A protocol
    named in ``slots`` counts as declared even when ``protocols`` leaves it
    out, as the ADR's own example does with ``connective``.
    """
    out = TypeBindings(type_name, priority_order=priority_order, settled=settled)
    reader = _Reader(type_name, fields, out.findings)
    declared: dict[str, Any] = {}
    if isinstance(slots, dict):
        declared = slots
    elif slots:
        reader.report(
            "error", "slots_shape", "*", "`slots` must be a mapping of protocol to slot map"
        )
    for name in declared:
        if name not in PROTOCOLS:
            reader.report("error", "protocol_unknown", str(name), "Pyrite has no such protocol")
    satisfied: set[str] = set()
    by_class: set[str] = set()
    for name, protocol in PROTOCOLS.items():
        if name in declared:
            raw = declared[name]
            for one in raw if isinstance(raw, list) else [raw]:
                if (binding := reader.binding(protocol, one)) is not None:
                    out.bindings.append(binding)
                    satisfied.add(name)
            continue
        if not protocol.default_bound:
            if name in protocols:
                reader.report(
                    "error", "slots_missing", name, "it has no default fields: declare `slots`"
                )
            continue
        binding = default_binding(protocol)
        if binding is None:
            continue
        out.bindings.append(binding)
        held = [
            s.name
            for s in protocol.slots
            if s.name in protocol.needs
            and any(src.value in fields for src in binding.slots.get(s.name, ()))
        ]
        if held:
            satisfied.add(name)
            sources = [src.value for s in held for src in binding.slots[s]]
            if not any(fields.get(value) for value in sources):
                by_class.add(name)
        elif name in protocols:
            wanted = ", ".join(
                f"{n} ({'/'.join(str(s.value) for s in binding.slots[n])})"
                for n in protocol.needs
                if n in binding.slots
            )
            reader.report(
                "warning", "slot_required", name, f"no declared field fills a slot: {wanted}"
            )
    out.satisfied, out.by_class = frozenset(satisfied), frozenset(by_class)
    return out


#: Fields every entry has, which no type declares (`type_fields` leaves them out).
#: Not `created_at` or `updated_at`: absent from a file, they are read from the
#: clock, and a protocol row must not be.
BASE_FIELDS = {
    "title": "text",
    "summary": "text",
    "aliases": "list",
    "tags": "tags",
}


def bindings_for_type(type_name: str, kb_schema: Any) -> TypeBindings:
    """The bindings of ``type_name`` in a KB, from the merged schema."""
    from ..models.core_types import get_entry_class
    from ..schema.core_types import resolve_type_metadata
    from ..schema.field_aliases import declared_fields

    meta = resolve_type_metadata(type_name, kb_schema)
    fields: dict[str, str] = dict(BASE_FIELDS)
    if kb_schema is not None:
        for name, spec in kb_schema.type_fields(type_name).items():
            fields[name] = getattr(spec, "field_type", None) or "text"
    for name in declared_fields(get_entry_class(type_name), type_name):
        fields.setdefault(name, "")
    order = tuple(str(o) for o in _options(kb_schema, type_name, "priority", meta))
    slots = meta.get("slots")
    edge = _edge_type_slots(kb_schema.types.get(type_name) if kb_schema is not None else None)
    if edge and not (isinstance(slots, dict) and "connective" in slots):
        slots = {**(slots if isinstance(slots, dict) else {}), "connective": edge}
        for name in (edge["from"], edge["to"]):
            fields.setdefault(name, "object-ref")
    out = read_bindings(
        type_name,
        fields=fields,
        protocols=list(meta.get("protocols") or []),
        slots=slots,
        priority_order=order,
        settled=frozenset(str(s).strip().lower() for s in meta.get("settled_statuses") or ()),
    )
    out.references = tuple(sorted(n for n, kind in fields.items() if kind == "object-ref"))
    return out


def _edge_type_slots(type_schema: Any) -> dict[str, Any] | None:
    """``edge_type: true`` with ``endpoints:`` (ADR-0022) is a connective binding
    already: its source and target fields, its relation the type's name."""
    if not getattr(type_schema, "edge_type", False):
        return None
    ends = {role: spec.field for role, spec in type_schema.endpoints.items() if spec.field}
    if not {"source", "target"} <= set(ends):
        return None
    return {
        "from": ends["source"],
        "to": ends["target"],
        "relation": {"const": type_schema.name},
    }


def _options(kb_schema: Any, type_name: str, slot: str, meta: dict[str, Any]) -> list[Any]:
    raw = meta.get("slots")
    bound = raw.get("prioritizable") if isinstance(raw, dict) else None
    name = bound.get(slot) if isinstance(bound, dict) else None
    spec = kb_schema.type_fields(type_name).get(name or slot) if kb_schema is not None else None
    return list(getattr(spec, "options", None) or [])
