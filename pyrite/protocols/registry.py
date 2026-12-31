"""The first-party protocols: slots, one table, a pure projection, operators (ADR-0056).

The registry is the only place that names a protocol's table. The DDL
(``tables``), the projection (``project``), the slot check (``bindings``) and
the compiler (``compile``) all read it, so a protocol is added here once.
"""

from __future__ import annotations

from dataclasses import dataclass, field

TEXT, INT, REAL = "text", "integer", "real"
#: An entry's name in a clause; two columns, ``<column>_id`` and ``<column>_kb``.
KEY = "entry"
#: A time in a clause, stored as the text of where it starts.
TIME = "time"
#: Where an edge can come from.
ORIGINS = ("wikilink", "reference", "relationship")

TIME_TYPES = frozenset({"date", "datetime", "text", "number"})
TEXT_TYPES = frozenset({"text", "select"})
NUMBER_TYPES = frozenset({"number", "text"})
REF_TYPES = frozenset({"object-ref", "text"})
NAMES_TYPES = frozenset({"list", "multi-select", "tags", "text"})


@dataclass(frozen=True)
class Slot:
    """What a protocol needs from an entry. ``default`` is the field it binds
    with no declaration (D4: only the six protocols that predate the ADR)."""

    name: str
    accepts: frozenset[str]
    default: str | tuple[str, ...] | None = None
    #: A bare word that is no declared field is read as this value.
    constant: bool = False


@dataclass(frozen=True)
class Attribute:
    """A name a clause may use after the protocol's: its column and value type."""

    column: str
    type: str = TEXT
    #: All there are, where that is known: another is refused, not matched by nothing.
    values: tuple[str, ...] = ()


@dataclass(frozen=True)
class Protocol:
    name: str
    slots: tuple[Slot, ...]
    #: At least one of these slots must be bound for a type to satisfy it.
    needs: tuple[str, ...]
    table: str
    columns: tuple[tuple[str, str], ...]
    attributes: dict[str, Attribute]
    #: Operators spelled ``protocol[.part].name(args)``, and what each takes.
    operators: dict[str, str] = field(default_factory=dict)
    #: Attributes the operators may be asked of, beside the protocol itself.
    parts: tuple[str, ...] = ()
    #: Predicates that take no argument, ``protocol.name``.
    predicates: tuple[str, ...] = ()
    indexes: tuple[tuple[str, ...], ...] = ()
    #: Satisfied through today's field names without a declaration (D4).
    default_bound: bool = False
    #: Another protocol's table holds the rows (``parentable``).
    shares: str | None = None
    doc: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def clauses(self) -> list[str]:
        """What may follow ``protocol.`` in a clause, as it is written."""
        return [
            *self.attributes,
            *(f"{o}({takes})" for o, takes in self.operators.items()),
            *(f"{part}.{o}({takes})" for part in self.parts for o, takes in self.operators.items()),
            *self.predicates,
        ]


def _attrs(*names: str, **typed: Attribute) -> dict[str, Attribute]:
    return {**{n: Attribute(n) for n in names}, **typed}


PROTOCOLS: dict[str, Protocol] = {
    p.name: p
    for p in (
        Protocol(
            name="temporal",
            slots=(
                Slot("at", TIME_TYPES, "date"),
                Slot("start", TIME_TYPES, "start_date"),
                Slot("end", TIME_TYPES, "end_date"),
                Slot("due", TIME_TYPES, "due_date"),
            ),
            needs=("at", "start", "end", "due"),
            table="proto_temporal",
            columns=(
                ("slot", TEXT),
                ("role", TEXT),
                ("start_at", TEXT),
                ("end_excl", TEXT),
                ("precision", TEXT),
                ("open_ended", INT),
            ),
            attributes=_attrs(
                "slot",
                precision=Attribute("precision", values=("year", "month", "day", "timestamp")),
                start=Attribute("start_at"),
                end=Attribute("end_excl"),
                year=Attribute("year"),
                month=Attribute("month"),
            ),
            operators={
                "overlaps": "FROM, TO",
                "before": "TIME",
                "after": "TIME",
                "during": "FROM, TO",
            },
            parts=("due",),
            indexes=(("role", "start_at", "end_excl"), ("role", "end_excl")),
            default_bound=True,
            doc="When it happened, ran, or is due.",
        ),
        Protocol(
            name="statusable",
            slots=(Slot("status", TEXT_TYPES, "status"),),
            needs=("status",),
            table="proto_status",
            columns=(("status", TEXT), ("settled", INT)),
            attributes=_attrs("status"),
            predicates=("open", "settled"),
            indexes=(("status",),),
            default_bound=True,
            doc="Where it is in its workflow, and whether that ends the work.",
        ),
        Protocol(
            name="assignable",
            slots=(
                Slot("assignee", TEXT_TYPES | REF_TYPES, "assignee"),
                Slot("assigned_at", TIME_TYPES, "assigned_at"),
            ),
            needs=("assignee",),
            table="proto_assignment",
            columns=(("assignee", TEXT), ("assigned_at", TEXT)),
            attributes=_attrs("assignee", assigned_at=Attribute("assigned_at", TIME)),
            predicates=("unassigned",),
            indexes=(("assignee",),),
            default_bound=True,
            doc="Who holds it.",
        ),
        Protocol(
            name="prioritizable",
            slots=(Slot("priority", TEXT_TYPES | NUMBER_TYPES, "priority"),),
            needs=("priority",),
            table="proto_priority",
            columns=(("priority", TEXT), ("rank", INT)),
            attributes=_attrs("priority", rank=Attribute("rank", INT)),
            indexes=(("rank",),),
            default_bound=True,
            doc="How urgent, and its rank in the field's declared order (0 is first).",
        ),
        Protocol(
            name="quantifiable",
            slots=(
                Slot("value", NUMBER_TYPES),
                Slot("unit", TEXT_TYPES, constant=True),
                Slot("kind", TEXT_TYPES, constant=True),
                Slot("as_of", TIME_TYPES),
                Slot("period", TIME_TYPES),
                Slot("scale", frozenset(), constant=True),
                Slot("summable", frozenset(), constant=True),
            ),
            needs=("value",),
            table="proto_quantity",
            columns=(
                ("slot", TEXT),
                ("minor", INT),
                ("scale", INT),
                ("unit", TEXT),
                ("kind", TEXT),
                ("summable", INT),
                ("as_of", TEXT),
                ("period_start", TEXT),
                ("period_end", TEXT),
            ),
            attributes=_attrs(
                "slot",
                "unit",
                "kind",
                as_of=Attribute("as_of", TIME),
                value=Attribute("minor", REAL),
                summable=Attribute("summable", INT),
            ),
            indexes=(("unit", "kind", "minor"),),
            doc="Exact amounts, each with a unit and a kind.",
        ),
        Protocol(
            name="locatable",
            slots=(
                Slot("place", TEXT_TYPES | NAMES_TYPES, "location"),
                Slot("point", TEXT_TYPES | NAMES_TYPES | {"object"}, "coordinates"),
                Slot("area", TEXT_TYPES | NAMES_TYPES),
                Slot("jurisdiction", TEXT_TYPES | NAMES_TYPES | NUMBER_TYPES, ("fips", "state")),
            ),
            needs=("place", "point", "area", "jurisdiction"),
            table="proto_location",
            columns=(
                ("slot", TEXT),
                ("kind", TEXT),
                ("label", TEXT),
                ("code", TEXT),
                ("south", REAL),
                ("west", REAL),
                ("north", REAL),
                ("east", REAL),
            ),
            attributes=_attrs(
                "label",
                "code",
                "slot",
                kind=Attribute("kind", values=("address", "point", "area", "jurisdiction")),
            ),
            operators={
                "within": "SOUTH, WEST, NORTH, EAST",
                "near": "LATITUDE, LONGITUDE, KM",
                "in": "CODE, ...",
            },
            indexes=(("kind", "code"),),
            default_bound=True,
            doc="Where: a named place, a point, an area or a jurisdiction.",
        ),
        Protocol(
            name="identifiable",
            slots=(
                Slot("aliases", NAMES_TYPES),
                Slot("identifiers", NAMES_TYPES | NUMBER_TYPES),
            ),
            needs=("aliases", "identifiers"),
            table="proto_identifier",
            columns=(("text", TEXT), ("norm", TEXT), ("kind", TEXT), ("scheme", TEXT)),
            attributes=_attrs(
                "text", "scheme", kind=Attribute("kind", values=("name", "identifier"))
            ),
            operators={
                "resolves": "TEXT, scheme=NAME",
                "shares_identifier_with": "ID, scheme=NAME",
            },
            indexes=(("norm",), ("scheme", "norm")),
            doc="The names and identifiers it answers to.",
        ),
        Protocol(
            name="connective",
            slots=(
                Slot("from", REF_TYPES),
                Slot("to", REF_TYPES | NAMES_TYPES),
                Slot("relation", TEXT_TYPES, constant=True),
            ),
            needs=("from", "to"),
            table="proto_edge",
            columns=(
                ("source_id", TEXT),
                ("source_kb", TEXT),
                ("target_id", TEXT),
                ("target_kb", TEXT),
                ("relation", TEXT),
                ("origin", TEXT),
                ("field", TEXT),
            ),
            attributes=_attrs(
                "relation",
                origin=Attribute("origin", values=ORIGINS),
                **{"from": Attribute("source", KEY), "to": Attribute("target", KEY)},
            ),
            operators={
                "links_to": "ID, relation=NAME",
                "linked_from": "ID, relation=NAME",
                "reachable": "ID, relation=NAME, hops=N",
                "descendants_of": "ID, relation=NAME",
                "ancestors_of": "ID, relation=NAME",
            },
            predicates=("blocked", "ready"),
            indexes=(("source_kb", "source_id"), ("target_kb", "target_id")),
            doc="Edges: links, references, relationship entries and parents.",
        ),
        Protocol(
            name="parentable",
            slots=(Slot("parent", REF_TYPES, "parent"),),
            needs=("parent",),
            table="proto_edge",
            columns=(),
            attributes={},
            shares="connective",
            default_bound=True,
            doc="A `parent` edge in connective's table.",
        ),
    )
}

#: The values that made no row, so that an answer can say what it leaves out.
REPORTS = "proto_report"
REPORT_COLUMNS = tuple((name, TEXT) for name in ("protocol", "slot", "field", "value", "reason"))

#: Every table a protocol owns, and the reports. All are derived: a rebuild
#: refills them (#1487).
DERIVED_TABLES = (*(p.table for p in PROTOCOLS.values() if p.shares is None), REPORTS)
