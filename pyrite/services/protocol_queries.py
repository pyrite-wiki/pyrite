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
        for name, bound in kb_bindings(kb, held).items():
            satisfied |= bound.satisfied
            fields |= set(kb.kb_schema.type_fields(name))
    where = f"KB '{kb_name}'" if kb_name else "any KB in view"
    for name in sorted(names - satisfied):
        protocol = PROTOCOLS[name]
        if name == "connective":
            continue  # links are edges whatever a type declares
        slots = ", ".join(s.name for s in protocol.slots if s.name in protocol.needs)
        out.append(
            f"No type in {where} satisfies `{name}`, so no entry can match it. "
            f"Bind a field in kb.yaml: types: <type>: slots: {name}: ({slots})."
        )
    for name in sorted(plain - fields):
        out.append(f"No type in {where} declares a field `{name}`.")
    return out
