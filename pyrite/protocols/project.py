"""An entry's rows in each protocol's table: a pure function (ADR-0056 section 2).

``project`` takes the entry's field values and its type's bindings. It reads no
clock, no index and no other entry. The one thing it is handed besides is
``resolve_ref``, which turns a written reference into ``(id, kb)``: what a
``prefix:`` names depends on which KBs are registered, so an edge is a function
of the file, the schema *and the library* (LESSONS L5).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .bindings import Binding, Source, TypeBindings
from .registry import DERIVED_TABLES, PROTOCOLS, REPORTS
from .values import (
    INT64_MAX,
    MAX_SCALE,
    NOT_SUMMABLE,
    normal_name,
    parse_box,
    parse_number,
    parse_point,
    parse_time,
    to_minor,
    unit_name,
    unit_scale,
)

ResolveRef = Callable[[str], tuple[str, str]]


@dataclass
class Projection:
    #: ``{table: [row]}``; a row has the table's columns, not the entry's key.
    rows: dict[str, list[dict[str, Any]]] = field(
        default_factory=lambda: {table: [] for table in DERIVED_TABLES}
    )

    @property
    def reports(self) -> list[dict[str, Any]]:
        """Values that made no row, each once: ``{protocol, slot, field, value, reason}``."""
        return self.rows[REPORTS]

    def add(self, protocol: str, **row: Any) -> None:
        self.rows[PROTOCOLS[protocol].table].append(row)

    def report(self, protocol: str, slot: str, source: Source | None, value: Any, why: str) -> None:
        self.reports.append(
            {
                "protocol": protocol,
                "slot": slot,
                "field": str(source.value) if source is not None else None,
                "value": _shown(value),
                "reason": why,
            }
        )


def _shown(value: Any) -> str:
    text = str(value)
    return text if len(text) <= 80 else text[:77] + "..."


def _absent(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _text(value: Any) -> str:
    return str(getattr(value, "value", value)).strip()


def _items(value: Any) -> list[Any]:
    if _absent(value):
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _temporal(out: Projection, binding: Binding, values: dict[str, Any], _: TypeBindings) -> None:
    def parsed(slot: str, source: Source) -> Any:
        raw = source.read(values)
        if _absent(raw):
            return None
        interval = parse_time(raw)
        if interval is None:
            out.report("temporal", slot, source, raw, "not a date or time")
        return interval

    for slot, role in (("at", "span"), ("due", "due")):
        for source in binding.slots.get(slot, ()):
            if (when := parsed(slot, source)) is not None:
                out.add(
                    "temporal",
                    slot=source.value,
                    role=role,
                    start_at=when.start,
                    end_excl=when.end_excl,
                    precision=when.precision,
                    open_ended=0,
                )
    start_src, end_src = binding.first("start"), binding.first("end")
    start = parsed("start", start_src) if start_src else None
    end = parsed("end", end_src) if end_src else None
    named, seen = (start_src, start) if start else (end_src, end)
    if named is None or seen is None:
        return
    if start and end and end_src and end.end_excl is not None and end.end_excl <= start.start:
        out.report("temporal", "end", end_src, end_src.read(values), "ends before it starts")
        return
    out.add(
        "temporal",
        slot=named.value,
        role="span",
        start_at=start.start if start else None,
        end_excl=end.end_excl if end else None,
        precision=seen.precision,
        open_ended=int(start is None or end is None),
    )


def _status(out: Projection, binding: Binding, values: dict[str, Any], tb: TypeBindings) -> None:
    source = binding.first("status")
    raw = source.read(values) if source else None
    raw = (_items(raw) or [None])[0]
    if not _absent(raw):
        status = _text(raw)
        out.add("statusable", status=status, settled=int(status.lower() in tb.settled))


def _assignment(out: Projection, binding: Binding, values: dict[str, Any], _: TypeBindings) -> None:
    who = binding.first("assignee")
    raw = who.read(values) if who else None
    if _absent(raw):
        return
    when = binding.first("assigned_at")
    at = parse_time(when.read(values)) if when else None
    out.add("assignable", assignee=_text(raw), assigned_at=at.start if at else None)


def _priority(out: Projection, binding: Binding, values: dict[str, Any], tb: TypeBindings) -> None:
    source = binding.first("priority")
    raw = source.read(values) if source else None
    if _absent(raw):
        return
    name = _text(raw)
    rank: int | None = None
    if name in tb.priority_order:
        rank = tb.priority_order.index(name)
    elif not tb.priority_order and (number := parse_number(raw)) is not None:
        rank = int(number) if number == int(number) and abs(number) <= INT64_MAX else None
    elif tb.priority_order:
        out.report("prioritizable", "priority", source, raw, "not in the field's declared order")
    out.add("prioritizable", priority=name, rank=rank)


def _quantity(out: Projection, binding: Binding, values: dict[str, Any], _: TypeBindings) -> None:
    source = binding.first("value")
    raw = source.read(values) if source else None
    if source is None or _absent(raw):
        return

    def refuse(why: str) -> None:
        out.report("quantifiable", "value", source, raw, why)

    number = parse_number(raw)
    if number is None:
        return refuse("not a number")
    unit_src = binding.first("unit")
    unit = unit_name(unit_src.read(values)) if unit_src else None
    if unit is None:
        return refuse("it has no unit")
    scale_src, kind_src = binding.first("scale"), binding.first("kind")
    scale = scale_src.value if scale_src else unit_scale(unit)
    if isinstance(scale, bool) or not isinstance(scale, int) or not 0 <= scale <= MAX_SCALE:
        return refuse(f"its scale must be 0 to {MAX_SCALE}")
    minor = to_minor(number, scale)
    if minor is None:
        return refuse(f"{unit} is kept to {scale} decimal places and this has more")
    if abs(minor) > INT64_MAX:
        return refuse("too large to store exactly")
    named = kind_src.read(values) if kind_src else None
    kind = source.value if _absent(named) else _text(named)
    declared = binding.first("summable")
    as_of, period = binding.first("as_of"), binding.first("period")
    at = parse_time(as_of.read(values)) if as_of else None
    over = parse_time(period.read(values)) if period else None
    out.add(
        "quantifiable",
        slot=source.value,
        minor=minor,
        scale=scale,
        unit=unit,
        kind=kind,
        summable=int(bool(declared.value) if declared else kind.lower() not in NOT_SUMMABLE),
        as_of=at.start if at else None,
        period_start=over.start if over else None,
        period_end=over.end_excl if over else None,
    )


def _location(out: Projection, binding: Binding, values: dict[str, Any], _: TypeBindings) -> None:
    empty = dict.fromkeys(("label", "code", "south", "west", "north", "east"))
    place = binding.first("place")
    label = ", ".join(_text(v) for v in _items(place.read(values))) if place else ""
    if place and label:
        out.add("locatable", **{**empty, "slot": place.value, "kind": "address", "label": label})
    for source in binding.slots.get("point", ()):
        raw = source.read(values)
        if _absent(raw):
            continue
        point = parse_point(raw)
        if point is None:
            out.report("locatable", "point", source, raw, "not a latitude and longitude")
            continue
        lat, lon = point
        spot = {"slot": source.value, "kind": "point", "label": label or None}
        box = {"south": lat, "north": lat, "west": lon, "east": lon}
        out.add("locatable", **{**empty, **spot, **box})
    for source in binding.slots.get("area", ()):
        raw = source.read(values)
        if _absent(raw):
            continue
        area = parse_box(raw)
        if area is None:
            out.report("locatable", "area", source, raw, "not a south,west,north,east box")
            continue
        spot = {"slot": source.value, "kind": "area", "label": label or None}
        sides = dict(zip(("south", "west", "north", "east"), area, strict=True))
        out.add("locatable", **{**empty, **spot, **sides})
    for source in binding.slots.get("jurisdiction", ()):
        for item in _items(source.read(values)):
            name = _text(item)
            spot = {"slot": source.value, "kind": "jurisdiction", "label": name}
            out.add("locatable", **{**empty, **spot, "code": normal_name(name)})


def _identity(out: Projection, binding: Binding, values: dict[str, Any], _: TypeBindings) -> None:
    seen: set[tuple[str, str]] = set()

    def name(text: str, kind: str, scheme: str | None) -> None:
        norm = normal_name(text)
        if norm and (norm, scheme or "") not in seen:
            seen.add((norm, scheme or ""))
            out.add("identifiable", text=text, norm=norm, kind=kind, scheme=scheme)

    # The title is a name the entry answers to; without it `resolves("Acme")`
    # would miss the entry called Acme.
    if not _absent(values.get("title")):
        name(_text(values["title"]), "name", None)
    for source in binding.slots.get("aliases", ()):
        for item in _items(source.read(values)):
            name(_text(item), "name", None)
    for source in binding.slots.get("identifiers", ()):
        for item in _items(source.read(values)):
            name(_text(item), "identifier", source.label or str(source.value))


def _edges(
    out: Projection,
    binding: Binding,
    values: dict[str, Any],
    resolve: ResolveRef,
    self_key: tuple[str, str],
) -> None:
    def refs(source: Source) -> list[tuple[str, str]]:
        named = [resolve(v) for v in _items(source.read(values)) if isinstance(v, str)]
        return list(dict.fromkeys(n for n in named if n[0]))

    def edge(
        source: tuple[str, str], target: tuple[str, str], relation: str, origin: str, name: str
    ) -> None:
        out.rows["proto_edge"].append(
            {
                "source_id": source[0],
                "source_kb": source[1],
                "target_id": target[0],
                "target_kb": target[1],
                "relation": relation,
                "origin": origin,
                "field": name,
            }
        )

    if binding.protocol == "parentable":
        for source in binding.slots.get("parent", ()):
            for target in refs(source):
                if target != self_key:
                    edge(self_key, target, "parent", "reference", str(source.value))
        return
    start, end = binding.first("from"), binding.first("to")
    if start is None or end is None:
        return
    relation_src = binding.first("relation")
    named = relation_src.read(values) if relation_src else None
    relation = "related_to" if _absent(named) else _text(named)
    for a in refs(start):
        for b in refs(end):
            edge(a, b, relation, "relationship", f"{start.value}->{end.value}")


_PROJECTORS = {
    "temporal": _temporal,
    "statusable": _status,
    "assignable": _assignment,
    "prioritizable": _priority,
    "quantifiable": _quantity,
    "locatable": _location,
    "identifiable": _identity,
}


def project(
    values: dict[str, Any],
    bindings: TypeBindings,
    *,
    key: tuple[str, str],
    resolve_ref: ResolveRef,
    references: list[dict[str, Any]] | None = None,
) -> Projection:
    """Every protocol row of the entry ``key`` = ``(id, kb)``.

    ``references`` are the entry's typed object-refs, already resolved (the
    index reads them for ``entry_ref``); each is an edge named by its field.
    """
    out = Projection()
    parents = set()
    for binding in bindings.bindings:
        if projector := _PROJECTORS.get(binding.protocol):
            projector(out, binding, values, bindings)
        else:
            _edges(out, binding, values, resolve_ref, key)
            if binding.protocol == "parentable":
                parents |= {s.value for s in binding.slots.get("parent", ())}
    for ref in references or ():
        if ref["field_name"] in parents:
            continue  # the parent edge above is that reference
        out.rows["proto_edge"].append(
            {
                "source_id": key[0],
                "source_kb": key[1],
                "target_id": ref["target_id"],
                "target_kb": ref["target_kb"],
                "relation": ref["field_name"],
                "origin": "reference",
                "field": ref["field_name"],
            }
        )
    return out
