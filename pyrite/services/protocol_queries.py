"""``where`` and ``agg`` for every surface: one parse, one set of notices (ADR-0056).

The CLI, MCP and REST hand their argument here as they got it (text, a list,
or clause objects) and get a query the index answers, or ``QUERY_CLAUSE``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from ..protocols.bindings import BASE_FIELDS, TypeBindings, bindings_for_type
from ..protocols.compile import _COLUMN_ALIASES, COLUMNS, protocol_of
from ..protocols.query import ProtocolQuery
from ..protocols.registry import PROTOCOLS
from ..protocols.relations import Relations
from ..schema.provenance import get_all_relationship_types

#: Reasons an answer names for what it leaves out.
MAX_REPORTS = 3


def scoped_kbs(config: Any, kb_name: str | None, kb_names: Iterable[str] | None) -> list[Any]:
    """The registered KBs a read covers."""
    wanted = {kb_name} if kb_name else (None if kb_names is None else set(kb_names))
    return [kb for kb in config.all_kbs() if wanted is None or kb.name in wanted]


def protocol_query(
    config: Any,
    where: Any = None,
    agg: Any = None,
    *,
    kb_name: str | None = None,
    kb_names: Iterable[str] | None = None,
) -> ProtocolQuery | None:
    """The query ``where`` and ``agg`` spell, or None when both are empty."""
    if not where and not agg:
        return None
    if kb_name:
        kb_names = [kb_name]
    now = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    return ProtocolQuery.parse(where, agg, now=now, relations=relations(config, kb_names))


def relations(config: Any, kb_names: Iterable[str] | None = None) -> Relations:
    """The relations those KBs know: core's, the plugins', then each ``kb.yaml``'s."""
    layers = [get_all_relationship_types()]
    layers += [kb.kb_schema.relationship_types for kb in scoped_kbs(config, None, kb_names)]
    return Relations(*layers)


def kb_bindings(kb: Any, types: Iterable[str]) -> dict[str, TypeBindings]:
    """The bindings of every type ``kb`` declares or holds."""
    schema = kb.kb_schema
    names = dict.fromkeys([*schema.types, *types])
    return {name: bindings_for_type(name, schema) for name in names}


def notices(
    config: Any,
    db: Any,
    query: ProtocolQuery,
    *,
    kb_name: str | None = None,
    kb_names: Iterable[str] | None = None,
) -> list[str]:
    """Why an answer may be empty though the query is valid: a protocol no type
    in view satisfies, a field none declares, and what a walk left out."""
    out = list(query.notes)
    names = query.protocols()
    plain = {
        path.removeprefix("metadata.")
        for path in query.paths()
        if protocol_of(path)[0] is None and path != "*"
    } - {*COLUMNS, *_COLUMN_ALIASES, *BASE_FIELDS}
    if not names and not plain:
        return out
    satisfied: set[str] = set()
    fields: set[str] = set()
    kbs = scoped_kbs(config, kb_name, kb_names)
    for kb in kbs:
        held = db.get_distinct_types(kb_name=kb.name)
        bindings = kb_bindings(kb, held)
        for name, bound in bindings.items():
            satisfied |= bound.satisfied
            fields |= set(kb.kb_schema.type_fields(name))
        if names and (old := _behind(db, kb.name, held, bindings)):
            out.append(
                f"The index of KB '{kb.name}' was made under other slots for "
                f"{', '.join(old)}: run `pyrite index sync`"
            )
    where = f"KB '{kb_name}'" if kb_name else "any KB in view"
    for name in sorted(names - satisfied):
        protocol = PROTOCOLS[name]
        if name == "connective":
            continue  # links are edges whatever a type declares
        slots = ", ".join(s.name for s in protocol.slots if s.name in protocol.needs)
        found = (
            "only an entry whose file happens to have the usual field can match it"
            if protocol.default_bound
            else "no entry can match it"
        )
        out.append(
            f"No type in {where} satisfies `{name}`, so {found}. "
            f"Bind a field in kb.yaml: types: <type>: slots: {name}: ({slots})."
        )
    for name in sorted(plain - fields):
        out.append(f"No type in {where} declares a field `{name}`.")
    if names and query.agg is not None:
        # A total cannot show what is missing from it; a list says it by not listing.
        left = omissions(db, names, [kb.name for kb in kbs])
        out += left[:MAX_REPORTS]
        if len(left) > MAX_REPORTS:
            out.append(f"{len(left) - MAX_REPORTS} more reasons: `pyrite protocol check -k <kb>`.")
    return out


def omissions(db: Any, protocols: Iterable[str], kb_names: list[str]) -> list[str]:
    """The values that made no row, and why; the commonest reason first."""
    left = sorted(db.backend.protocol_reports(protocols, kb_names).items(), key=lambda r: -r[1])
    return [
        f"`{name}` leaves out `{field}` of {'1 entry' if n == 1 else f'{n} entries'}: {why}."
        for (name, field, why), n in left
    ]


def _behind(
    db: Any, kb_name: str, held: Iterable[str], bindings: dict[str, TypeBindings]
) -> list[str]:
    stamp = db.backend.protocol_stamp(kb_name)
    return sorted(name for name in held if stamp.get(name) != bindings[name].fingerprint())


def behind(config: Any, db: Any, kb_names: Iterable[str] | None = None) -> dict[str, list[str]]:
    """``{kb: types}`` whose rows were derived under other slots than today's."""
    out = {}
    for kb in scoped_kbs(config, None, kb_names):
        held = db.get_distinct_types(kb_name=kb.name)
        if old := _behind(db, kb.name, held, kb_bindings(kb, held)):
            out[kb.name] = old
    return out
