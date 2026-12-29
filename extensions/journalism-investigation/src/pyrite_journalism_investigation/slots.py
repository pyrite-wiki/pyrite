"""The protocol slots of the extension's types: data, with no engine behind it, since
every start of ``pyrite`` loads the plugin."""

from __future__ import annotations

from typing import Any

PAYS, OWNS, MEMBER, FUNDS = "transacted_with", "owns", "member_of", "funds"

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
