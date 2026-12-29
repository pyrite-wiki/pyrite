"""The investigation reads on the engine interface alone, bound to protocols.

Everything here goes through the ``Call`` a plugin is handed, and it imports
nothing of Pyrite but ``pyrite.plugin_api``, so it runs on any engine. A read
finds its entries by what a type is bound to, not by its name:

- an event is a type whose ``temporal`` binding is declared;
- a payment, an ownership and a membership are types whose ``connective``
  binding asserts the relation ``transacted_with``, ``owns`` or ``member_of``;
- an entity is a type that is ``identifiable``.

So a type this extension has never heard of joins by a ``slots:`` line in
``kb.yaml``. The extension's own types are bound the same way, as data, in
``get_type_metadata``: the only place here that names them. ``plugin.py`` is
the same extension on the database; ``tests/test_journalism_on_engine.py`` holds the two
to the same answers.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from typing import Any, ClassVar

from pyrite.plugin_api import Call, Capability

PAYS, OWNS, MEMBER, FUNDS = "transacted_with", "owns", "member_of", "funds"
KB_TYPE = "journalism-investigation"
#: Ids in one ``in (...)``: a clause takes 200 values, and a reference has two spellings.
_BATCH = 100

_WHEN = {"at": "date", "start": "start_date", "end": "end_date", "due": "due_date"}
_WHERE = {"place": "location", "point": "coordinates"}


def get_type_metadata() -> dict[str, dict[str, Any]]:
    """The slots of the extension's types, in the shape of the plugin method.

    ``temporal`` is declared for events alone, and that is what makes them
    events here. A source or an ownership has dates too, and keeps the default
    binding that lets ``temporal.overlaps`` find it.
    """
    named = {"identifiable": {"aliases": "aliases"}}
    ruled = {"locatable": {"jurisdiction": "jurisdiction"}}

    def edge(start: str, end: str, relation: str) -> dict[str, Any]:
        return {"connective": {"from": start, "to": end, "relation": {"const": relation}}}

    def money(value: str, kind: str) -> dict[str, Any]:
        return {"quantifiable": {"value": value, "unit": "currency", "kind": {"const": kind}}}

    share = {
        "value": "percentage",
        "unit": {"const": "percent"},
        "kind": {"const": "ownership"},
        "scale": 9,
        "summable": False,
    }
    slots: dict[str, dict[str, Any]] = {
        "investigation_event": {"temporal": _WHEN},
        "transaction": {
            "temporal": _WHEN,
            **money("amount", "payment"),
            **edge("sender", "receiver", PAYS),
        },
        "legal_action": {
            "temporal": _WHEN,
            "locatable": {**_WHERE, "jurisdiction": "jurisdiction"},
        },
        "ownership": {"quantifiable": share, **edge("owner", "asset", OWNS)},
        "membership": edge("person", "organization", MEMBER),
        "funding": {**money("amount", "funding"), **edge("funder", "recipient", FUNDS)},
        "asset": {**named, **ruled, **money("value", "valuation")},
        "account": {**named, **ruled},
        "person": named,
        "organization": {
            **named,
            "locatable": {**_WHERE, "jurisdiction": "jurisdiction"},
        },
    }
    return {name: {"slots": bound} for name, bound in slots.items()}


class JournalismOnEngine:
    name = "journalism_investigation"
    capabilities: ClassVar[set[Capability]] = {Capability.SCHEMA, Capability.SURFACE}
    engine_verbs: ClassVar[set[str]] = {"read"}

    def get_type_metadata(self) -> dict[str, dict[str, Any]]:
        return get_type_metadata()

    def get_mcp_tools(self, tier: str) -> dict[str, dict[str, Any]]:
        """Each handler is ``handler(call, **arguments)``."""
        tools = {
            "investigation_timeline": timeline,
            "investigation_entities": entities,
            "investigation_network": network,
            "investigation_money_flow": money_flow,
            "investigation_ownership_chain": ownership_chain,
            "investigation_find_duplicates": find_duplicates,
        }
        return {name: {"handler": handler, "verb": "read"} for name, handler in tools.items()}


# -- events and entities ------------------------------------------------------


def timeline(
    call: Call,
    *,
    kb_name: str | None = None,
    from_date: str = "",
    to_date: str = "",
    actor: str = "",
    event_type: str = "",
    min_importance: int = 0,
    limit: int = 50,
) -> dict[str, Any]:
    """What happened, in order. ``event_type`` may name any type with a date."""
    kb = _kb(call, kb_name)
    types = _schema(call, kb)
    dated = _bound(types, "temporal", declared=not event_type)
    if event_type:
        dated = {name: maps for name, maps in dated.items() if name == event_type}
    where = _between(from_date, to_date)
    if min_importance:
        where.append({"path": "importance", "op": ">=", "value": min_importance})
    wanted = actor.lower()
    events = []
    for hit in _entries(call, kb, dated, where):
        actors = _list(hit["fields"].get("actors"))
        if wanted and not any(wanted in str(a).lower() for a in actors):
            continue
        events.append(
            {
                "id": hit["id"],
                "title": hit["title"],
                "type": hit["type"],
                "date": _date(hit, dated),
                "importance": _importance(hit),
                "actors": actors,
            }
        )
    events.sort(key=lambda e: (e["date"] == "", e["date"]))
    events = events[:limit]
    summary = f"Found {len(events)} events between {from_date or 'start'} and {to_date or 'now'}"
    return {"count": len(events), "events": events, "summary": summary}


def entities(
    call: Call,
    *,
    kb_name: str | None = None,
    entity_type: str = "",
    min_importance: int = 0,
    jurisdiction: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    """The people, organizations and things an investigation names."""
    kb = _kb(call, kb_name)
    types = {entity_type} if entity_type else call.index.types_satisfying("identifiable", kb=kb)
    where = []
    if min_importance:
        where.append({"path": "importance", "op": ">=", "value": min_importance})
    found = [
        {
            "id": hit["id"],
            "title": hit["title"],
            "type": hit["type"],
            "importance": _importance(hit),
        }
        for hit in _entries(call, kb, types, where)
        if jurisdiction.lower() in str(hit["fields"].get("jurisdiction") or "").lower()
    ]
    found.sort(key=lambda e: (-e["importance"], e["id"]))
    found = found[:limit]
    summary = f"Found {len(found)} {entity_type or 'entities'} in {kb}"
    return {"count": len(found), "entities": found, "summary": summary}


def network(
    call: Call,
    *,
    entry_id: str,
    kb_name: str | None = None,
    limit: int = 50,
    offset: int = 0,
    origin: str = "wikilink",
) -> dict[str, Any]:
    """An entry's links, a page of each direction. ``origin="all"`` adds the
    edges other entries assert about it: who paid it, who owns it."""
    kb = _kb(call, kb_name)
    entry = call.session.call("entry.get", kb=kb, id=entry_id)["entry"]
    links = call.session.call("index.links", kb=kb, id=entry_id, origin=origin)
    relations = call.session.call("kb.schema", kb=kb)["relations"]

    def row(link: dict[str, Any], incoming: bool) -> dict[str, Any]:
        said = link["relation"]
        inverse = relations.get(said, {}).get("inverse")
        return {
            **link.get("native", {}),
            "id": link["id"],
            "kb_name": link["kb"],
            "title": link["title"],
            "entry_type": link["type"],
            "relation": (inverse or "related_to") if incoming else said,
            "resolved": link["resolved"],
            "origin": link["origin"],
        }

    start = max(offset, 0)
    window = slice(start, start + limit if limit > 0 else None)
    out: dict[str, Any] = {"center": {"id": entry_id, "title": entry["title"] or ""}}
    totals, truncated = {}, False
    for name, side in (("outlinks", "out"), ("backlinks", "in")):
        rows = [row(link, side == "in") for link in links[side]]
        rows.sort(key=lambda r: (r["title"] or "", r["id"] or ""))
        out[name], totals[name] = rows[window], len(rows)
        truncated = truncated or start + len(out[name]) < len(rows)
    return {**out, "totals": totals, "limit": limit, "offset": start, "truncated": truncated}


# -- money --------------------------------------------------------------------


def money_flow(
    call: Call,
    *,
    entry_id: str,
    kb_name: str | None = None,
    direction: str = "both",
    max_hops: int = 3,
    from_date: str = "",
    to_date: str = "",
) -> dict[str, Any]:
    """The payments that lead from and to an entity, and what each way adds up to.

    ``totals`` is the index's own exact sum of the entity's payments, one per
    currency. ``unpriced`` counts those with no amount it could read: they are
    in the paths, and in no total.
    """
    kb = _kb(call, kb_name)
    types = _schema(call, kb)
    edges, when = _edges(types, PAYS), _between(from_date, to_date)
    dated = _bound(types, "temporal")
    amounts = _bound(types, "quantifiable")
    leaving, arriving = defaultdict(list), defaultdict(list)
    for hit in _entries(call, kb, edges, when):
        sender, receiver = (_id(hit["fields"].get(name)) for name in edges[hit["type"]])
        if not sender or not receiver:
            continue
        value, unit = _amount_fields(amounts.get(hit["type"]), hit["fields"])
        step = {
            "id": hit["id"],
            "title": hit["title"],
            "amount": value,
            "currency": unit,
            "date": _date(hit, dated),
            "transaction_type": hit["fields"].get("transaction_type", ""),
        }
        leaving[sender].append((receiver, step))
        arriving[receiver].append((sender, step))

    flows: list[dict[str, Any]] = []
    circular: list[dict[str, Any]] = []

    def walk(at: str, path: list[dict[str, Any]], onward: dict[str, list[Any]]) -> None:
        if len(path) >= max_hops:
            return
        taken = {step["id"] for step in path}
        for other, step in onward.get(at, ()):
            if step["id"] not in taken:
                longer = [*path, step]
                flow = {"path": longer, **_bottleneck(longer)}
                (circular if other == entry_id else flows).append(flow)
                walk(other, longer, onward)

    sums = {}
    ways = [way for way in ("outbound", "inbound") if direction in (way, "both")]
    for way in ways:
        walk(entry_id, [], leaving if way == "outbound" else arriving)
        sums[way], _ = _totals(call, kb, types, when, entry_id, way)
    entity = {"id": entry_id, "title": _titles(call, kb, [entry_id]).get(entry_id, entry_id)}
    said = [f"Traced {direction} flows for {entity['title']}", f"{len(flows)} flow path(s) found"]
    said += [f"{len(circular)} circular flow(s) detected"] if circular else []
    return {
        "entity": entity,
        "direction": direction,
        "flows": flows,
        "circular_flows": circular,
        "summary": "; ".join(said),
        "totals": {way: _priced(rows) for way, rows in sums.items()},
        "unpriced": {way: _unpriced(rows) for way, rows in sums.items()},
    }


def flows_by_counterparty(
    call: Call,
    *,
    entry_id: str,
    kb_name: str | None = None,
    from_date: str = "",
    to_date: str = "",
) -> dict[str, Any]:
    """``money_flow --aggregate``: what came in and went out, by the other party.

    ``total`` and ``net_flow`` are one number only where there is one currency;
    ``totals`` and ``net`` always have one a currency. ``truncated``: there are
    more parties than the index groups in one answer (1,000).
    """
    kb = _kb(call, kb_name)
    types, when = _schema(call, kb), _between(from_date, to_date)
    sides, truncated = {}, False
    for way in ("inbound", "outbound"):
        sides[way], cut = _totals(call, kb, types, when, entry_id, way, by_other=True)
        truncated = truncated or cut
    parties = {row["other"] for rows in sides.values() for row in rows}
    titles = _titles(call, kb, [entry_id, *parties])

    def listed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for party in sorted({row["other"] for row in rows}):
            mine = [row for row in rows if row["other"] == party]
            totals = _priced(mine)
            out.append(
                {
                    "counterparty": {"id": party, "title": titles.get(party, party)},
                    "total": _only(row["total"] for row in totals),
                    "count": sum(row["count"] for row in mine),
                    "totals": totals,
                    "unpriced": _unpriced(mine),
                }
            )
        return out

    net: dict[str, Decimal] = defaultdict(Decimal)
    for way, sign in (("inbound", 1), ("outbound", -1)):
        for row in sides[way]:
            if row["currency"]:
                net[row["currency"]] += sign * Decimal(row["total"])
    nets = [{"currency": c, "net": format(n, "f")} for c, n in sorted(net.items())]
    return {
        "entity": {"id": entry_id, "title": titles.get(entry_id, entry_id)},
        "inflows": listed(sides["inbound"]),
        "outflows": listed(sides["outbound"]),
        "net_flow": _only(row["net"] for row in nets),
        "net": nets,
        "truncated": truncated,
        "period": {"from": from_date, "to": to_date},
    }


def _totals(
    call: Call,
    kb: str,
    types: dict[str, Any],
    when: list[dict[str, Any]],
    entity: str,
    way: str,
    *,
    by_other: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """What ``entity`` paid or was paid, summed by the index, and whether the
    index left groups out.

    One row a currency, and one with no currency that counts the payments the
    sum left out. Types that spell their fields alike are one query. Rows are
    added here only where the index cannot: across such queries, and across
    two spellings of one reference (``acme``, ``[[acme]]``).
    """
    amounts = _bound(types, "quantifiable")
    alike = defaultdict(list)
    for name, ends in _edges(types, PAYS).items():
        value = amounts[name][0]["value"] if name in amounts else ""
        alike[ends, value].append(name)
    totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    counts: dict[tuple[str, str], int] = defaultdict(int)
    truncated = False
    for (ends, value), names in alike.items():
        mine, other = ends if way == "outbound" else ends[::-1]
        by = f" by {other}" if by_other else ""
        # A payment with one end missing is no payment, here as in the paths.
        written = {"path": other, "op": ">", "value": "", "text": True}
        where = [_one_of("type", names), _refers(mine, [entity]), written, *when]
        counted = call.index.query(where=where, agg=f"count(*){by}", kb=kb)
        truncated = truncated or counted["truncated"]
        for group in counted["groups"]:
            counts[_id(group["key"].get(other)), ""] += group["count"]
        if not value:
            continue
        where.append({"path": "quantifiable.slot", "op": "=", "value": value})
        summed = call.index.query(where=where, agg=f"sum(quantifiable.value){by}", kb=kb)
        truncated = truncated or summed["truncated"]
        for group in summed["groups"]:
            if group["value"] is not None:
                party = _id(group["key"].get(other))
                totals[party, group["unit"]] += Decimal(group["value"])
                counts[party, group["unit"]] += group["count"]
                counts[party, ""] -= group["count"]
    rows = [
        {
            "other": party,
            "currency": unit,
            "total": format(totals[party, unit], "f") if unit else None,
            "count": count,
        }
        for (party, unit), count in sorted(counts.items())
        if count > 0
    ]
    return rows, truncated


def _priced(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: row[k] for k in ("currency", "total", "count")} for row in rows if row["currency"]]


def _unpriced(rows: list[dict[str, Any]]) -> int:
    return sum(row["count"] for row in rows if not row["currency"])


def _bottleneck(path: list[dict[str, Any]]) -> dict[str, Any]:
    """The least amount along a path, which is what could have gone all the way.
    None where the path changes currency: there is no such amount."""
    known = [(amount, s["currency"]) for s in path if (amount := _decimal(s["amount"])) is not None]
    units = {unit for _, unit in known}
    if len(units) > 1:
        return {"total_amount": None, "currency": None}
    least = min((amount for amount, _ in known), default=Decimal(0))
    return {"total_amount": format(least, "f"), "currency": next(iter(units), None)}


def _amount_fields(maps: list[dict[str, Any]] | None, fields: dict[str, Any]) -> tuple[Any, Any]:
    """An entry's amount and unit as its file writes them."""
    slots = maps[0] if maps else {}
    unit = slots.get("unit", "")
    written = unit["const"] if isinstance(unit, dict) else fields.get(unit, "")
    return fields.get(slots.get("value", ""), ""), written


# -- ownership ----------------------------------------------------------------


def ownership_chain(
    call: Call, *, entry_id: str, kb_name: str | None = None, max_depth: int = 5
) -> dict[str, Any]:
    """Who owns an entity, through whom, and what share reaches each of them."""
    kb = _kb(call, kb_name)
    types = _schema(call, kb)
    edges, shares = _edges(types, OWNS), _bound(types, "quantifiable")
    owners = defaultdict(list)
    for hit in _entries(call, kb, edges):
        owner, asset = (_id(hit["fields"].get(name)) for name in edges[hit["type"]])
        share, _ = _amount_fields(shares.get(hit["type"]), hit["fields"])
        node: dict[str, Any] = {
            "id": owner,
            "title": owner,
            "percentage": float(_decimal(str(share or "0").rstrip("%")) or 0),
            "beneficial": bool(hit["fields"].get("beneficial", False)),
        }
        owners[asset].append(node)

    def above(entity: str, seen: frozenset[str], depth: int) -> Iterator[list[dict[str, Any]]]:
        if depth >= max_depth:
            return
        for node in owners.get(entity, ()):
            further = []
            if node["id"] and node["id"] not in seen:
                further = list(above(node["id"], seen | {entity}, depth + 1))
            yield from ([dict(node), *rest] for rest in further or [[]])

    paths = list(above(entry_id, frozenset(), 0))
    titles = _titles(call, kb, [entry_id, *(node["id"] for path in paths for node in path)])
    chains = []
    for path in paths:
        effective = 100.0
        for node in path:
            node["title"] = titles.get(node["id"], node["id"])
            effective *= node["percentage"] / 100.0
        chains.append({"path": path, "effective_percentage": effective})
    ends = {path[-1]["id"]: path[-1]["title"] for path in paths}
    # Everyone on a path but its end owns something and is owned: a company
    # that is both and has no members on record may be a shell.
    between = {node["id"] for path in paths for node in path[:-1]}
    shells = sorted(between - _with_members(call, kb, types, between))
    return {
        "entity": {"id": entry_id, "title": titles.get(entry_id, entry_id)},
        "chains": chains,
        "beneficial_owners": [{"id": i, "title": title} for i, title in ends.items()],
        "shell_indicators": [{"id": i, "title": titles.get(i, i)} for i in shells],
    }


def _with_members(
    call: Call, kb: str, types: dict[str, Any], organizations: Iterable[str]
) -> set[str]:
    found = set()
    for name, (_, organization) in _edges(types, MEMBER).items():
        for some in _batches(organizations):
            for hit in _entries(call, kb, [name], [_refers(organization, some)]):
                found.add(_id(hit["fields"].get(organization)))
    return found


# -- duplicates ---------------------------------------------------------------


def find_duplicates(
    call: Call,
    *,
    kb_names: list[str] | None = None,
    entry_types: list[str] | None = None,
    threshold: float = 0.85,
) -> dict[str, Any]:
    """Entities of different KBs that share a name, or nearly do.

    A KB the caller cannot read is left out as if it were not there. The first
    of a group, by KB and id, is its canonical one, whoever asks and whenever.
    """
    kbs = [kb["name"] for kb in call.session.call("kb.list")["kbs"]]
    found = []
    for kb in sorted(name for name in kbs if not kb_names or name in kb_names):
        named = _bound(_schema(call, kb), "identifiable")
        for hit in _entries(call, kb, entry_types or named):
            slots = named.get(hit["type"]) or [{"aliases": "aliases"}]
            aliases = [a for m in slots for f in _fields(m, "aliases") for a in _list(_of(hit, f))]
            title = str(hit["title"] or "").lower()
            found.append((kb, hit["id"], hit["title"], title, {title, *map(_lower, aliases)}))
    found.sort(key=lambda e: e[:2])

    matches: dict[tuple[int, int], dict[str, Any]] = {}
    group = list(range(len(found)))

    def root(index: int) -> int:
        while group[index] != index:
            group[index] = group[group[index]]
            index = group[index]
        return index

    near = SequenceMatcher(None)
    for j, (kb, _, _, title, names) in enumerate(found):
        near.set_seq2(title)
        for i in range(j):
            other_kb, _, _, other, others = found[i]
            if other_kb == kb:
                continue
            if title == other:
                match = {"match_type": "exact", "confidence": 1.0}
            elif not names.isdisjoint(others):
                match = {"match_type": "alias", "confidence": 0.95}
            elif (ratio := _alike(near, other, title, threshold)) >= threshold:
                match = {"match_type": "fuzzy", "confidence": round(ratio, 4)}
            else:
                continue
            matches[i, j] = match
            group[root(j)] = root(i)

    groups = defaultdict(list)
    for index in range(len(found)):
        groups[root(index)].append(index)

    def shown(index: int) -> dict[str, Any]:
        kb, entry_id, title, *_ = found[index]
        return {"id": entry_id, "kb_name": kb, "title": title}

    # Two of a group may be alike only through a third.
    through = {"match_type": "fuzzy", "confidence": threshold}
    out: list[dict[str, Any]] = []
    for first, *rest in (members for members in groups.values() if len(members) > 1):
        twins = [{**shown(n), **matches.get((first, n), through)} for n in rest]
        twins.sort(key=lambda d: -d["confidence"])
        out.append({"canonical": shown(first), "duplicates": twins})
    out.sort(key=lambda g: -g["duplicates"][0]["confidence"])
    return {"duplicates": out}


def _alike(near: SequenceMatcher, a: str, b: str, threshold: float) -> float:
    """``ratio()`` of the two, or 0 as soon as a bound says it is under ``threshold``."""
    if 2 * min(len(a), len(b)) < threshold * (len(a) + len(b)):
        return 0.0
    near.set_seq1(a)
    return near.ratio() if near.quick_ratio() >= threshold else 0.0


# -- what a KB's types are bound to -------------------------------------------


def _kb(call: Call, named: str | None) -> str:
    """The KB asked for, or the first investigation the caller can read."""
    if named:
        return named
    kbs = call.session.call("kb.list")["kbs"]
    return next((kb["name"] for kb in kbs if kb["type"] == KB_TYPE), "investigation")


def _schema(call: Call, kb: str) -> dict[str, Any]:
    types: dict[str, Any] = call.session.call("kb.schema", kb=kb)["types"]
    return types


def _bound(
    types: dict[str, Any], protocol: str, *, declared: bool = False
) -> dict[str, list[dict[str, Any]]]:
    """``{type: its slot maps}`` for the types that satisfy ``protocol``;
    ``declared``: only where a slot map said so, not where a field name did.
    (``protocols: [temporal]`` with no slot map says so too, and an engine's
    schema does not tell that apart from a field that is only named ``date``.)"""
    out = {}
    for name, held in types.items():
        maps = [
            bound["slots"]
            for bound in held["slots"]
            if bound["protocol"] == protocol and (bound["origin"] == "declared" or not declared)
        ]
        if maps and protocol in held["satisfies"]:
            out[name] = maps
    return out


def _edges(types: dict[str, Any], relation: str) -> dict[str, tuple[str, str]]:
    """``{type: (from field, to field)}`` of the types whose entries assert ``relation``."""
    return {
        name: (slots["from"], slots["to"])
        for name, maps in _bound(types, "connective").items()
        for slots in maps
        if slots.get("relation") == {"const": relation}
    }


def _fields(slots: dict[str, Any], slot: str) -> list[str]:
    """The fields a slot reads: it may name one, a list, or one a label."""
    held = slots.get(slot)
    if isinstance(held, dict):
        held = [] if set(held) == {"const"} else list(held.values())
    return [name for name in _list(held) if isinstance(name, str)]


# -- entries ------------------------------------------------------------------


def _entries(
    call: Call, kb: str, types: Iterable[str], where: Iterable[dict[str, Any]] = ()
) -> Iterable[dict[str, Any]]:
    """Every entry of ``types`` in ``kb`` that ``where`` keeps."""
    names = sorted(types)
    return call.index.every([_one_of("type", names), *where], kb=kb) if names else []


def _titles(call: Call, kb: str, ids: Iterable[str]) -> dict[str, str]:
    out = {}
    for some in _batches(i for i in ids if i):
        for hit in call.index.every([_one_of("id", some)], kb=kb):
            out[hit["id"]] = hit["title"]
    return out


def _batches(ids: Iterable[str]) -> Iterator[list[str]]:
    distinct = sorted(set(ids))
    for start in range(0, len(distinct), _BATCH):
        yield distinct[start : start + _BATCH]


def _one_of(path: str, values: Iterable[str]) -> dict[str, Any]:
    return {"path": path, "op": "in", "args": list(values)}


def _refers(field: str, ids: Iterable[str]) -> dict[str, Any]:
    """``field`` names one of ``ids``, in either spelling a file uses."""
    return _one_of(field, [spelled for i in ids for spelled in (i, f"[[{i}]]")])


def _between(from_date: str, to_date: str) -> list[dict[str, Any]]:
    """Dated within the days given, both included. An interval's end is where it
    stops, so the last day is passed as the day after it."""
    if not from_date and not to_date:
        return []
    ends = [from_date or "0001-01-01", _after(to_date) if to_date else "9999-12-31"]
    return [{"path": "temporal", "op": "overlaps", "args": ends}]


def _after(when: str) -> str:
    """The day, month or year after ``when``; a clock time is its own end."""
    for shape, step in (("%Y", 366), ("%Y-%m", 31), ("%Y-%m-%d", 1)):
        try:
            return (datetime.strptime(when, shape) + timedelta(days=step)).strftime(shape)
        except ValueError:
            continue
    return when


def _date(hit: dict[str, Any], dated: dict[str, list[dict[str, Any]]]) -> str:
    """When it happened, or began, as its file writes it."""
    maps = dated.get(hit["type"], ())
    names = [f for slot in ("at", "start", "end") for m in maps for f in _fields(m, slot)]
    return next((str(value) for name in names if (value := _of(hit, name))), "")


def _of(hit: dict[str, Any], field: str) -> Any:
    return hit["title"] if field == "title" else hit["fields"].get(field)


def _importance(hit: dict[str, Any]) -> int:
    raw = hit["fields"].get("importance")
    return 5 if raw is None or raw == "" else int(raw)


def _id(reference: Any) -> str:
    """The entry id a reference writes: ``acme`` of ``[[acme]]``."""
    return str(reference or "").strip().strip("[]").replace("[[", "").replace("]]", "")


def _decimal(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _lower(value: Any) -> str:
    return str(value).lower()


def _only(values: Iterable[str]) -> str | None:
    """The one value there is; ``0`` for none, None for several."""
    held = list(values)
    return None if len(held) > 1 else held[0] if held else "0"
