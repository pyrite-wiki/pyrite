"""A synthetic KB for the protocol tests, and a plain-Python answer to compare with.

The reference answers read the entries' own values: no index, no SQL. A query
that disagrees with them is wrong, on either database.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from pyrite.protocols.bindings import bindings_for_type
from pyrite.protocols.project import project
from pyrite.schema import KBSchema

SCHEMA: dict[str, Any] = {
    "name": "test",
    "types": {
        "deal": {
            "fields": {
                "amount": {"type": "number"},
                "currency": {"type": "text"},
                "signed": {"type": "date"},
                "ends": {"type": "date"},
                "deadline": {"type": "date"},
                "purpose": {"type": "text"},
                "buyer": {"type": "object-ref"},
                "seller": {"type": "object-ref"},
                "stage": {"type": "select", "options": ["open", "review", "closed"]},
            },
            "settled_statuses": ["closed"],
            "slots": {
                "temporal": {"start": "signed", "end": "ends", "due": "deadline"},
                "quantifiable": {"value": "amount", "unit": "currency", "kind": "purpose"},
                "connective": {"from": "buyer", "to": "seller", "relation": {"const": "paid"}},
                "statusable": {"status": "stage"},
            },
        },
        "org": {
            "fields": {
                "aka": {"type": "list"},
                "ein": {"type": "text"},
                "at": {"type": "text"},
                "parent": {"type": "object-ref"},
            },
            "slots": {
                "identifiable": {"aliases": "aka", "identifiers": {"ein": "ein"}},
                "locatable": {"point": "at"},
            },
        },
    },
}


def schema(changes: dict[str, Any] | None = None) -> KBSchema:
    return KBSchema.from_dict({**SCHEMA, **(changes or {})})


def day(rng: random.Random) -> str:
    when = date(2020, 1, 1) + timedelta(days=rng.randrange(1500))
    return rng.choice([when.isoformat(), when.isoformat()[:7], when.isoformat()[:4]])


def deals(count: int, seed: int = 7) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    out = []
    for n in range(count):
        fields: dict[str, Any] = {
            "amount": f"{rng.randrange(-(10**9), 10**12)}.{rng.randrange(100):02d}",
            "currency": rng.choice(["USD", "eur", "Gbp"]),
            "purpose": rng.choice(["fee", "loan", "balance"]),
            "stage": rng.choice(["open", "review", "closed"]),
            "buyer": f"org-{rng.randrange(20)}",
            "seller": f"org-{rng.randrange(20)}",
        }
        if rng.random() < 0.9:
            fields["signed"] = day(rng)
        if rng.random() < 0.5:
            fields["ends"] = day(rng)
        if rng.random() < 0.5:
            fields["deadline"] = day(rng)
        out.append({"id": f"deal-{n}", "type": "deal", "fields": fields})
    return out


def row(
    entry: dict[str, Any], kb: str = "test", kb_schema: KBSchema | None = None
) -> dict[str, Any]:
    """What the indexer hands a backend for ``entry``."""
    fields = dict(entry.get("fields", {}))
    title = entry.get("title", entry["id"].replace("-", " ").title())
    projected = project(
        {**fields, "title": title},
        bindings_for_type(entry["type"], kb_schema or schema()),
        key=(entry["id"], kb),
        resolve_ref=lambda v: (v, kb),
    )
    return {
        "id": entry["id"],
        "kb_name": kb,
        "entry_type": entry["type"],
        "title": title,
        "body": entry.get("body", "money moved"),
        "tags": entry.get("tags", []),
        "links": [
            {"target": t, "kb": kb, "relation": r, "note": ""} for t, r in entry.get("links", [])
        ],
        "metadata": fields,
        "_protocol_rows": projected.rows,
        "_reports": projected.reports,
    }


# -- the reference ----------------------------------------------------------


def span(text: str | None) -> tuple[date, date] | None:
    """``2024-03`` as the days it covers, the end not included."""
    if text is None:
        return None
    parts = [int(p) for p in text.split("-")]
    start = date(*(parts + [1, 1])[:3])
    if len(parts) == 3:
        return start, start + timedelta(days=1)
    if len(parts) == 2:
        return start, date(start.year + start.month // 12, start.month % 12 + 1, 1)
    return start, date(start.year + 1, 1, 1)


def interval(fields: dict[str, Any]) -> tuple[date, date] | None:
    a, b = span(fields.get("signed")), span(fields.get("ends"))
    if a is None and b is None or (a and b and b[1] <= a[0]):
        return None
    return a[0] if a else date.min, b[1] if b else date.max


def overlapping(entries: list[dict[str, Any]], start: date, stop: date) -> set[str]:
    return {
        e["id"]
        for e in entries
        if (i := interval(e["fields"])) is not None and i[0] < stop and i[1] > start
    }


def totals(entries: list[dict[str, Any]]) -> dict[tuple[str, str], Decimal]:
    out: dict[tuple[str, str], Decimal] = {}
    for e in entries:
        key = (e["fields"]["currency"].upper(), e["fields"]["purpose"])
        out[key] = out.get(key, Decimal(0)) + Decimal(e["fields"]["amount"])
    return out
