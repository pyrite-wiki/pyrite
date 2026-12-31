"""A clause tree to SQL, for SQLite and Postgres (ADR-0056 section 5).

Pure: no database is read here. Two things the text of a query cannot say are
handed in by the caller: the ids a graph clause reached (``Context.reach``)
and the tasks their children finished (``Context.done_keys``).

**Clauses on one protocol are about one row.** ``quantifiable.value >= 10000
and quantifiable.unit = USD`` asks for one amount that is both, not for an
entry with a large amount and, elsewhere, a dollar one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..exceptions import QueryClauseError
from .registry import INT, KEY, PROTOCOLS, TIME, Attribute, Protocol
from .relations import Relation, Relations, both_ways
from .tables import EDGES
from .values import (
    EXACT,
    INT64_MAX,
    MAX_SCALE,
    is_numeral,
    normal_name,
    parse_box,
    parse_number,
    parse_point,
    parse_time,
    to_minor,
    unit_name,
)

Key = tuple[str, str]  # (id, kb)

#: Entry columns a plain path may name, and whether they hold numbers.
COLUMNS = {
    **{
        name: TEXT
        for TEXT in ("text",)
        for name in (
            "id", "title", "summary", "body", "status", "date", "location", "assignee",
            "assigned_at", "priority", "due_date", "start_date", "end_date", "coordinates",
            "fips", "state", "lifecycle", "created_at", "updated_at", "created_by", "modified_by",
            "kb_name",
        )
    },
    "importance": INT,
}  # fmt: skip
_COLUMN_ALIASES = {"type": "entry_type", "entry_type": "entry_type", "kb": "kb_name"}

KM_PER_DEGREE = 111.195  # of latitude, on a sphere of radius 6371.0088 km
EARTH_KM = 6371.0088


@dataclass
class Context:
    dialect: str = "sqlite"
    alias: str = "e"
    #: ``now`` and ``today`` in an argument. The engine's clock, not the parser's.
    now: str = ""
    #: The KBs in view, or None for all: a clause that looks at a second entry
    #: (a dependency, a shared identifier) looks no further than these.
    kbs: list[str] | None = None
    #: ``{clause number: the keys it matched}`` for clauses read beforehand.
    reach: dict[int, set[Key]] = field(default_factory=dict)
    #: ``{clause number: (scheme, norm) pairs}`` of the entry it names, and
    #: that entry's own keys, which it does not match.
    identifiers: dict[int, set[tuple[str, str]]] = field(default_factory=dict)
    itself: dict[int, set[Key]] = field(default_factory=dict)
    #: ``{clause number: the entries it names}`` for a clause about an edge's end.
    ends: dict[int, set[Key]] = field(default_factory=dict)
    #: Entries another half of a change set answers for.
    exclude: set[Key] = field(default_factory=set)
    done_keys: list[str] = field(default_factory=list)
    relations: Relations = field(default_factory=Relations)
    rtree: bool = False
    prefix: str = "q"


class Params(dict):
    def __init__(self, prefix: str):
        super().__init__()
        self.prefix = prefix

    def bind(self, value: Any) -> str:
        name = f"{self.prefix}{len(self)}"
        self[name] = value
        return f":{name}"


def _fault(clause: dict[str, Any], why: str) -> QueryClauseError:
    return QueryClauseError(why, clause=spell(clause), position=0)


def _absent(test: str) -> str:
    """``NOT test`` for an ``IN (SELECT ...)`` of keys, which are never null.

    SQLite does not know that they are not: for ``NOT IN`` it reads every row
    again for each entry, to look for a null. A ``CASE`` does not ask.
    """
    return f"(CASE WHEN {test} THEN FALSE ELSE TRUE END)"


def spell(clause: dict[str, Any]) -> str:
    """The clause as text, for messages."""
    if "fn" in clause:
        by = f" by {', '.join(clause['by'])}" if clause.get("by") else ""
        return f"{clause['fn']}({clause['path']}){by}"
    if "value" in clause:
        return f"{clause['path']} {clause['op']} {clause['value']}"
    args = [*clause.get("args", ()), *(f"{k}={v}" for k, v in clause.get("named", {}).items())]
    if clause["op"] == "in" and clause["path"] not in PROTOCOLS:
        return f"{clause['path']} in ({', '.join(args)})"
    return f"{clause['path']}.{clause['op']}" + (f"({', '.join(args)})" if args else "")


def protocol_of(path: str) -> tuple[Protocol | None, str]:
    head, _, rest = path.partition(".")
    return (PROTOCOLS.get(head), rest) if head in PROTOCOLS else (None, path)


class Compiler:
    def __init__(self, context: Context):
        self.context = context
        self.params = Params(context.prefix)
        self.postgres = context.dialect == "postgresql"

    # -- plain fields -------------------------------------------------------

    def _c(self, expression: str) -> str:
        return f'{expression} COLLATE "C"' if self.postgres else expression

    def _field(self, clause: dict[str, Any]) -> str:
        path, op = clause["path"], clause["op"]
        name = path.removeprefix("metadata.")
        if "." in name:
            raise _fault(
                clause, f"`{path}` is not a field: a field path is one name, or `metadata.<name>`"
            )
        values: list[Any] = (clause.get("args") or []) if op == "in" else [clause.get("value")]
        if op not in ("=", "!=", ">", ">=", "<", "<=", "in") or not values or values == [None]:
            meant = f": did you mean `{name.lower()}`?" if name.lower() in PROTOCOLS else ""
            raise _fault(clause, f"`{op}` is not an operator on a field{meant}")
        if op not in ("=", "!=", "in") and values[0] in ("now", "today") and not clause.get("text"):
            raise _fault(
                clause,
                f"`{path}` is compared as text, and `{values[0]}` is a time only to a protocol: "
                "`temporal.due.before(now)`. Or write the date",
            )
        e = self.context.alias
        column = _COLUMN_ALIASES.get(name, name)
        quoted = bool(clause.get("text"))
        if column in COLUMNS or column == "entry_type":
            tests = [
                self._column(clause, column, "=" if op in ("in", "!=") else op, v) for v in values
            ]
            test = f"({' OR '.join(tests)})"
            return f"NOT COALESCE({test}, {self._false()})" if op == "!=" else test
        if name == "tags":
            if op not in ("=", "!=", "in"):
                raise _fault(clause, "`tags` takes =, != or in")
            names = ", ".join(self.params.bind(v) for v in values)
            test = (
                "EXISTS (SELECT 1 FROM entry_tag et JOIN tag t ON t.id = et.tag_id WHERE "
                f"et.entry_id = {e}.id AND et.kb_name = {e}.kb_name AND t.name IN ({names}))"
            )
            return f"NOT {test}" if op == "!=" else test
        source = "aliases" if name == "aliases" else "metadata"
        ordered = op not in ("=", "!=", "in") and not quoted
        if ordered and is_numeral(values[0]) and parse_number(values[0]) is None:
            # As text, 5 is above 1e999999999.
            raise _fault(clause, "that number is too large, too small or too long to compare")
        tests = [self._json_test("=" if op in ("in", "!=") else op, v, quoted) for v in values]
        test = f"EXISTS (SELECT 1 FROM {self._elements(source, name)} WHERE {' OR '.join(tests)})"
        return f"NOT {test}" if op == "!=" else test

    def _false(self) -> str:
        return "false" if self.postgres else "0"

    def _column(self, clause: dict[str, Any], column: str, op: str, value: str) -> str:
        ref = f"{self.context.alias}.{column}"
        if COLUMNS.get(column) == INT:
            number = parse_number(value)
            if number is None:
                raise _fault(clause, f"`{column}` is a number")
            return f"{ref} {op} {self._number(number)}"
        if column == "status" and self.context.done_keys:
            ref = self._effective(self.context.alias, "id", ref)
        return f"{self._c(ref)} {op} {self.params.bind(value)}"

    def _effective(self, alias: str, id_column: str, status: str) -> str:
        keys = ", ".join(self.params.bind(k) for k in self.context.done_keys)
        sep = self.params.bind("\x1f")
        return (
            f"(CASE WHEN ({alias}.kb_name || {sep} || {alias}.{id_column}) IN ({keys}) "
            f"THEN 'done' ELSE {status} END)"
        )

    def _elements(self, source: str, name: str, alias: str = "j") -> str:
        """A field's values as rows ``j(kind, txt, num)``: a list's items, or the one value."""
        e = self.context.alias
        if self.postgres:
            base = f"NULLIF({e}.{source}, '')::jsonb"
            value = base if source == "aliases" else f"({base} -> {self.params.bind(name)})"
            return (
                f"(SELECT jsonb_typeof(v) AS kind, v #>> '{{}}' AS txt, "
                "CASE WHEN jsonb_typeof(v) = 'number' THEN (v #>> '{}')::numeric END AS num "
                f"FROM jsonb_array_elements(CASE WHEN jsonb_typeof({value}) = 'array' THEN {value} "
                f"WHEN {value} IS NULL THEN '[]'::jsonb ELSE jsonb_build_array({value}) END) AS v) {alias}"
            )
        path = "$" if source == "aliases" else f'$."{name}"'
        return (
            "(SELECT type AS kind, CASE type WHEN 'true' THEN 'true' WHEN 'false' THEN 'false' "
            "ELSE CAST(value AS TEXT) END AS txt, "
            "CASE WHEN type IN ('integer', 'real') THEN value END AS num "
            f"FROM json_each({e}.{source}, {self.params.bind(path)})) j"
        )

    def _number(self, number: Decimal) -> str:
        """Bound exactly where the database can: a whole number is not a float,
        which cannot tell two ids of nineteen digits apart."""
        if number == number.to_integral_value() and abs(number) <= INT64_MAX:
            return self.params.bind(int(number))
        return self.params.bind(number if self.postgres else float(number))

    def _json_test(self, op: str, value: str, quoted: bool) -> str:
        text = f"{self._c('j.txt')} {op} {self.params.bind(value)}"
        number = None if quoted else parse_number(value)
        if number is None:
            return f"({text})"
        numeric = f"j.num {op} {self._number(number)}"
        # A number is compared as one with a stored number, as text with text.
        return f"(CASE WHEN j.num IS NOT NULL THEN {numeric} ELSE {text} END)"

    # -- protocols ----------------------------------------------------------

    def _attribute(self, clause: dict[str, Any], protocol: Protocol, name: str, row: str) -> str:
        attribute = protocol.attributes.get(name)
        if attribute is None:
            raise _fault(clause, self._unknown(protocol, name))
        op = clause["op"]
        values: list[Any] = (clause.get("args") or []) if op == "in" else [clause.get("value")]
        if op not in ("=", "!=", ">", ">=", "<", "<=", "in") or not values or values == [None]:
            raise _fault(clause, self._unknown(protocol, f"{name}.{op}" if name else op))
        if protocol.name == "quantifiable" and name == "value":
            return self._amount(clause, op, values, row)
        if protocol.name == "temporal" and name in ("start", "end", "year", "month"):
            tests = " OR ".join(
                self._instant(clause, name, "=" if op == "in" else op, v, row) for v in values
            )
            return f"{row}.role = 'span' AND ({tests})"
        bound = [self._typed(clause, protocol, attribute, v) for v in values]
        ref = f"{row}.{attribute.column}"
        if protocol.name == "statusable" and self.context.done_keys:
            ref = self._effective(row, "entry_id", ref)
        if op == "in":
            return f"{ref} IN ({', '.join(bound)})"
        return f"{ref} {op} {bound[0]}"

    @staticmethod
    def _unknown(protocol: Protocol, name: str) -> str:
        return f"`{protocol.name}` has no `{name}`: it has {', '.join(protocol.clauses)}"

    def _typed(
        self, clause: dict[str, Any], protocol: Protocol, attribute: Attribute, value: str
    ) -> str:
        if attribute.type == INT:
            number = {"true": Decimal(1), "false": Decimal(0)}.get(
                value.lower(), parse_number(value)
            )
            if number is None or number != number.to_integral_value() or abs(number) > INT64_MAX:
                raise _fault(clause, f"`{clause['path']}` is a whole number of at most 19 digits")
            return self.params.bind(int(number))
        if attribute.type == TIME:
            return self.params.bind(self._time(clause, value).start)
        if attribute.values and value not in attribute.values:
            raise _fault(clause, f"`{clause['path']}` is one of {', '.join(attribute.values)}")
        if attribute.column == "unit":
            value = unit_name(value) or value
        return self.params.bind(value)

    def _amount(self, clause: dict[str, Any], op: str, values: list[str], row: str) -> str:
        """``values`` against ``minor``, whose scale differs by unit: one bound per
        scale in use, so no row is divided and nothing is rounded."""
        numbers = [parse_number(value) for value in values]
        if None in numbers:
            raise _fault(clause, "`quantifiable.value` is compared with a number")
        if op in ("=", "in"):
            pairs = {
                (scale, minor)
                for number in numbers
                for scale in range(MAX_SCALE + 1)
                if (minor := to_minor(number, scale)) is not None and abs(minor) <= INT64_MAX  # type: ignore[arg-type]
            }
            return self._pairs(pairs, f"{row}.scale", f"{row}.minor", number=True)
        cases = []
        for scale in range(MAX_SCALE + 1):
            scaled = numbers[0].scaleb(scale, EXACT)  # type: ignore[union-attr]
            whole = scaled.to_integral_value(rounding="ROUND_FLOOR", context=EXACT)
            # Between two whole values: < and >= move to the next one up.
            bound = int(whole) + (whole != scaled and op in ("<", ">="))
            if abs(bound) > INT64_MAX or (whole != scaled and op == "!="):
                larger = op in ("<", "<=") if bound > 0 else op in (">", ">=")
                test = "1 = 1" if larger or op == "!=" else "1 = 0"
            else:
                test = f"{row}.minor {op} {self.params.bind(bound)}"
            cases.append(f"({row}.scale = {scale} AND {test})")
        return f"({' OR '.join(cases)})"

    def _instant(self, clause: dict[str, Any], name: str, op: str, value: str, row: str) -> str:
        if name in ("year", "month"):
            when = parse_time(value)
            if when is None or when.precision != name:
                wanted = "a year, as 2024" if name == "year" else "a month of a year, as 2024-03"
                raise _fault(clause, f"`{clause['path']}` is {wanted}")
            ref = f"substr({row}.start_at, 1, {4 if name == 'year' else 7})"
            return f"{ref} {op} {self.params.bind(value)}"
        when = self._time(clause, value)
        ref = f"{row}.start_at" if name == "start" else f"{row}.end_excl"
        return f"{ref} {op} {self.params.bind(when.start)}"

    def _time(self, clause: dict[str, Any], value: str) -> Any:
        text = value
        if value in ("now", "today"):
            text = self.context.now if value == "now" else self.context.now[:10]
        when = parse_time(text)
        if when is None:
            raise _fault(clause, f"`{value}` is not a date, a time, `now` or `today`")
        return when

    def _temporal(self, clause: dict[str, Any], attribute: str, row: str) -> str:
        op, args = clause["op"], clause.get("args", [])
        if attribute not in ("", "due"):
            raise _fault(clause, f"`{op}` applies to `temporal` or `temporal.due`")
        counts = {"overlaps": (1, 2), "during": (1, 2), "before": (1,), "after": (1,)}[op]
        if len(args) not in counts or clause.get("named"):
            raise _fault(clause, f"it is `{op}({PROTOCOLS['temporal'].operators[op]})`")
        first = self._time(clause, args[0])
        role = f"{row}.role = '{'due' if attribute == 'due' else 'span'}'"
        if op == "before":  # wholly before: it ended by the time the argument starts
            return f"{role} AND {row}.end_excl <= {self.params.bind(first.start)}"
        if op == "after":
            if first.end_excl is None:
                return "1 = 0"
            return f"{role} AND {row}.start_at >= {self.params.bind(first.end_excl)}"
        # Two arguments are half-open, like every interval here: the second is
        # where it stops, not the last unit it includes.
        start, stop = first.start, first.end_excl
        if len(args) == 2:
            stop = self._time(clause, args[1]).start
            if stop is not None and start is not None and stop <= start:
                raise _fault(clause, "the end is not after the start")
        a, b = self.params.bind(start), (self.params.bind(stop) if stop is not None else None)
        if op == "overlaps":
            tests = [f"({row}.end_excl IS NULL OR {row}.end_excl > {a})"]
            if b:
                tests.append(f"({row}.start_at IS NULL OR {row}.start_at < {b})")
        else:
            tests = [f"{row}.start_at >= {a}"]
            tests.append(f"{row}.end_excl <= {b}" if b else f"{row}.start_at IS NOT NULL")
        return " AND ".join([role, *tests])

    def _location(self, clause: dict[str, Any], row: str) -> str:
        op, args = clause["op"], clause.get("args", [])
        wrong = _fault(clause, f"it is `{op}({PROTOCOLS['locatable'].operators[op]})`")
        if clause.get("named") or not args:
            raise wrong
        if op == "in":
            codes = ", ".join(self.params.bind(normal_name(a)) for a in args)
            return f"{row}.kind = 'jurisdiction' AND {row}.code IN ({codes})"
        if op == "within":
            box = parse_box(args)
            if box is None:
                raise wrong
            return self._within(box, row)
        point = parse_point(args[:2]) if len(args) == 3 else None
        km = parse_number(args[2].lower().removesuffix("km")) if len(args) == 3 else None
        if point is None or km is None or km < 0:
            raise wrong
        return self._near(point, float(km), row)

    def _within(self, box: tuple[float, float, float, float], row: str) -> str:
        """Wholly inside, edges included. A box whose west is east of its east
        crosses the 180th meridian: it is the two strips either side of it."""
        south, north = self.params.bind(box[0]), self.params.bind(box[2])
        lat = f"{row}.south >= {south} AND {row}.north <= {north}"
        if box[1] == -180 and box[3] == 180:
            return f"{row}.south IS NOT NULL AND {lat}"
        west, east = self.params.bind(box[1]), self.params.bind(box[3])
        whole = f"{row}.west <= {row}.east AND {row}.west >= {west} AND {row}.east <= {east}"
        if box[1] > box[3]:
            whole = (
                f"(({row}.west <= {row}.east AND ({row}.west >= {west} OR {row}.east <= {east})) OR "
                f"({row}.west > {row}.east AND {row}.west >= {west} AND {row}.east <= {east}))"
            )
        elif box[1] == -180 or box[3] == 180:
            # The two edges are one meridian: a point on it is on both.
            whole = f"({whole} OR ({row}.west = {row}.east AND {row}.west IN (-180, 180)))"
            return f"{row}.south IS NOT NULL AND {lat} AND {whole}"
        test = f"{row}.south IS NOT NULL AND {lat} AND {whole}"
        return f"{self._narrow(box, row)}{test}"

    def _narrow(self, box: tuple[float, float, float, float], row: str) -> str:
        """The spatial index's part: rows whose box meets this one, never fewer."""
        if box[1] > box[3]:
            return ""
        south, west, north, east = (self.params.bind(v) for v in box)
        if self.postgres:
            return (
                f"box(point({row}.west, {row}.south), point({row}.east, {row}.north)) && "
                f"box(point({west}, {south}), point({east}, {north})) AND "
            )
        if not self.context.rtree:
            return ""
        return (
            f"{row}.rowid IN (SELECT id FROM proto_location_rtree WHERE north >= {south} AND "
            f"south <= {north} AND east >= {west} AND west <= {east}) AND "
        )

    def _near(self, point: tuple[float, float], km: float, row: str) -> str:
        import math

        lat, lon = point
        a, b = self.params.bind(lat), self.params.bind(lon)
        half = f"(sin(radians({row}.south - {a}) / 2) * sin(radians({row}.south - {a}) / 2) + "
        half += f"cos(radians({a})) * cos(radians({row}.south)) * "
        half += f"sin(radians({row}.west - {b}) / 2) * sin(radians({row}.west - {b}) / 2))"
        bound = self.params.bind(math.sin(min(km / (2 * EARTH_KM), math.pi / 2)) ** 2)
        test = f"{row}.kind = 'point' AND {half} <= {bound}"
        dlat = km / KM_PER_DEGREE * 1.001
        south, north = lat - dlat, lat + dlat
        if south > -89 and north < 89:
            dlon = dlat / math.cos(math.radians(max(abs(south), abs(north))))
            if lon - dlon > -180 and lon + dlon < 180:
                test = self._narrow((south, lon - dlon, north, lon + dlon), row) + test
        return test

    def _identity(self, clause: dict[str, Any], row: str, number: int) -> str:
        op, args, named = clause["op"], clause.get("args", []), clause.get("named", {})
        if len(args) != 1 or set(named) - {"scheme"}:
            raise _fault(clause, f"it is `{op}({PROTOCOLS['identifiable'].operators[op]})`")
        if op == "resolves":
            scheme = f" AND {row}.scheme = {self.params.bind(named['scheme'])}" if named else ""
            return f"{row}.norm = {self.params.bind(normal_name(args[0]))}{scheme}"
        pairs = {
            (scheme, norm)
            for scheme, norm in self.context.identifiers.get(number, ())
            if not named or scheme == named["scheme"]
        }
        # Of the row, not of the entry around it: that would tie the inner read
        # to each entry, and ask it as many times as there are entries.
        itself = self._keys(
            self.context.itself.get(number, set()), f"{row}.entry_id", f"{row}.kb_name"
        )
        shared = self._pairs(pairs, f"{row}.scheme", f"{row}.norm")
        return f"{row}.kind = 'identifier' AND {shared} AND {_absent(itself)}"

    def _row_test(
        self, clause: dict[str, Any], protocol: Protocol, rest: str, row: str, number: int = -1
    ) -> str:
        """One clause as a condition on the protocol's row ``row``."""
        op = clause["op"]
        if op in protocol.operators and not (op == "in" and rest):
            if protocol.name == "temporal":
                return self._temporal(clause, rest, row)
            if rest:
                raise _fault(
                    clause, f"`{op}` applies to `{protocol.name}`, not to `{clause['path']}`"
                )
            return (
                self._location(clause, row)
                if protocol.name == "locatable"
                else self._identity(clause, row, number)
            )
        if op in protocol.predicates and not rest:
            if protocol.name == "statusable":
                unsettled = f"({self._unsettled(row)})"
                return unsettled if op == "open" else f"NOT {unsettled}"
        if not rest:
            raise _fault(clause, self._unknown(protocol, op))
        if "." in rest:
            raise _fault(
                clause, f"`{clause['path']}` is too deep: write `{protocol.name}.<attribute>`"
            )
        attribute = protocol.attributes.get(rest)
        if attribute is not None and attribute.type == KEY:
            if op not in ("=", "in"):
                raise _fault(clause, f"`{clause['path']}` takes `=` or `in`, not `{op}`")
            end = attribute.column
            return self._keys(
                self.context.ends.get(number, set()), f"{row}.{end}_id", f"{row}.{end}_kb"
            )
        return self._attribute(clause, protocol, rest, row)

    def _keys(self, keys: set[Key], entry_id: str = "", kb: str = "") -> str:
        """The entries among ``keys``, as one bound JSON value: a reach can be
        larger than a database's limit on parameters."""
        e = self.context.alias
        return self._pairs(keys, entry_id or f"{e}.id", kb or f"{e}.kb_name")

    def _pairs(self, pairs: set[Any], one: str, two: str, *, number: bool = False) -> str:
        """``(one, two)`` is among ``pairs``."""
        import json

        bound = self.params.bind(json.dumps(sorted(pairs)))
        if self.postgres:
            cast = "::bigint" if number else ""
            return (
                f"EXISTS (SELECT 1 FROM jsonb_array_elements(CAST({bound} AS jsonb)) k "
                f"WHERE (k ->> 0){cast} = {one} AND (k ->> 1){cast} = {two})"
            )
        return (
            f"({one}, {two}) IN (SELECT json_extract(value, '$[0]'), "
            f"json_extract(value, '$[1]') FROM json_each({bound}))"
        )

    def _waiting(self, clause: dict[str, Any], number: int) -> str:
        """``blocked``: it depends on something that is not settled."""
        e, relations = self.context.alias, self.context.relations.dags()
        if (named := clause.get("named", {})).keys() - {"relation"} or clause.get("args"):
            raise _fault(clause, f"`{clause['op']}` takes only `relation=`")
        if "relation" in named:
            relations = [self.context.relations.get(named["relation"])]
        if number in self.context.reach:
            blocked = self._keys(self.context.reach[number])
        else:
            blocked = f"({e}.id, {e}.kb_name) IN ({self.waiting(relations)})"
        if clause["op"] == "blocked":
            return blocked
        mine = f"SELECT 1 FROM proto_status m WHERE m.entry_id = {e}.id AND m.kb_name = {e}.kb_name"
        return f"({_absent(blocked)} AND EXISTS ({mine} AND {self._unsettled('m')}))"

    def _unsettled(self, row: str) -> str:
        """Of a status row: not settled, in its file or by its finished children."""
        done = ""
        if self.context.done_keys:
            done = f" AND {self._effective(row, 'entry_id', f'{row}.status')} <> 'done'"
        return f"{row}.settled = 0{done}"

    def waiting(self, relations: list[Relation]) -> str:
        """``SELECT`` the keys that depend on an unsettled entry in view."""
        names, backs = (
            ", ".join(self.params.bind(name) for name in side) or "NULL"
            for side in both_ways(relations)
        )
        view = ""
        if self.context.kbs is not None:
            kbs = ", ".join(self.params.bind(k) for k in self.context.kbs) or "NULL"
            view = f" AND s.kb_name IN ({kbs}) AND v.kb_name IN ({kbs})"
        settled = self._unsettled("s")
        return (
            f"SELECT v.source_id, v.source_kb FROM {EDGES} v JOIN proto_status s "
            "ON s.entry_id = v.target_id AND s.kb_name = v.target_kb "
            f"WHERE v.relation IN ({names}) AND {settled}{view} UNION "
            f"SELECT v.target_id, v.target_kb FROM {EDGES} v JOIN proto_status s "
            "ON s.entry_id = v.source_id AND s.kb_name = v.source_kb "
            f"WHERE v.relation IN ({backs}) AND {settled}{view}"
        )

    # -- what an aggregate groups by and reads -------------------------------

    def scalar(self, clause: dict[str, Any], path: str) -> str:
        """A plain field as one value."""
        name = path.removeprefix("metadata.")
        if "." in name:
            raise _fault(clause, f"`{path}` is not a field")
        e, column = self.context.alias, _COLUMN_ALIASES.get(name, name)
        if column == "status" and self.context.done_keys:
            return self._effective(e, "id", f"{e}.status")
        if column in COLUMNS or column == "entry_type":
            return f"{e}.{column}"
        if self.postgres:
            return f"(NULLIF({e}.metadata, '')::jsonb ->> {self.params.bind(name)})"
        return f"json_extract({e}.metadata, {self.params.bind(f'$.{chr(34)}{name}{chr(34)}')})"

    def key(self, clause: dict[str, Any], protocol: Protocol, rest: str, row: str) -> str:
        """An attribute of the protocol's row ``row``, to group by."""
        attribute = protocol.attributes.get(rest)
        if attribute is None or (protocol.name == "quantifiable" and rest == "value"):
            raise _fault(clause, self._unknown(protocol, rest))
        column = f"{row}.{attribute.column}"
        if attribute.type == KEY:  # an entry's whole name, as a clause takes it
            whole = f"({column}_kb || ':' || {column}_id)"
            if self.context.kbs is None:
                return whole
            seen = ", ".join(self.params.bind(kb) for kb in self.context.kbs) or "NULL"
            return (
                f"(CASE WHEN {row}.origin = 'wikilink' OR {column}_kb IN ({seen}) THEN {whole} "
                f"ELSE {row}.kb_name || ':' || {whole} END)"
            )
        if protocol.name == "temporal" and rest in ("year", "month"):
            return f"substr({row}.start_at, 1, {4 if rest == 'year' else 7})"
        if protocol.name == "statusable" and rest == "status" and self.context.done_keys:
            return self._effective(row, "entry_id", column)
        return column

    def group_rows(
        self,
        clause: dict[str, Any],
        protocol: Protocol,
        rests: list[str],
        number: int,
        tree: list[dict[str, Any]],
    ) -> tuple[str, list[str]]:
        """``(join, keys)`` for the ``by`` paths of one protocol: they are read
        from one row, and from the row the clauses on that protocol are about."""
        e, g = self.context.alias, f"g{number}"
        keys = [self.key(clause, protocol, rest, "p") for rest in rests]
        chosen = ["p.role = 'span'"] if protocol.name == "temporal" else []
        for at, one in enumerate(tree):
            same, rest = protocol_of(one["path"])
            about_the_entry = at in self.context.reach or (
                not rest
                and (
                    one["op"] == "unassigned"
                    or (protocol.name == "connective" and one["op"] in protocol.predicates)
                )
            )
            if same is protocol and not about_the_entry and rest != "due":
                chosen.append(self._row_test(one, protocol, rest, "p", at))
        only = f" WHERE {' AND '.join(f'({c})' for c in chosen)}" if chosen else ""
        named = ", ".join(f"{key} AS k{i}" for i, key in enumerate(keys))
        table = EDGES if protocol.name == "connective" else protocol.table
        # `GROUP BY` and not `DISTINCT`: of a `DISTINCT` SQLite expects few rows
        # and gives the join no index: 4 s instead of 20 ms on 20,000 entries.
        each = ", ".join(str(i + 1) for i in range(len(keys) + 2))
        rows = f"(SELECT p.entry_id, p.kb_name, {named} FROM {table} p{only} GROUP BY {each})"
        return (
            f"LEFT JOIN {rows} {g} ON {g}.entry_id = {e}.id AND {g}.kb_name = {e}.kb_name",
            [f"{g}.k{i}" for i in range(len(keys))],
        )

    def group(self, clause: dict[str, Any], path: str, number: int) -> tuple[list[str], str]:
        """``(joins, key)`` for one ``by`` path that is a field. An entry with
        several values (tags, a list) is counted once in each of their groups."""
        e, g = self.context.alias, f"g{number}"
        name = path.removeprefix("metadata.")
        if name == "tags":
            return [
                f"LEFT JOIN entry_tag {g} ON {g}.entry_id = {e}.id AND {g}.kb_name = {e}.kb_name "
                f"LEFT JOIN tag {g}t ON {g}t.id = {g}.tag_id"
            ], f"{g}t.name"
        if "." in name or name in COLUMNS or name in _COLUMN_ALIASES:
            return [], self.scalar(clause, path)
        source = "aliases" if name == "aliases" else "metadata"
        if self.postgres:
            return [
                f"LEFT JOIN LATERAL {self._elements(source, name, alias=g)} ON true"
            ], f"{g}.txt"
        where = "$" if source == "aliases" else f'$."{name}"'
        return [f"LEFT JOIN json_each({e}.{source}, {self.params.bind(where)}) {g}"], (
            f"CASE WHEN {g}.type IN ('true', 'false') THEN {g}.type "
            f"ELSE CAST({g}.value AS TEXT) END"
        )

    # -- the whole ----------------------------------------------------------

    def where(
        self, tree: list[dict[str, Any]], joined: str | None = None
    ) -> tuple[list[str], list[str]]:
        """``(conditions on the entry, conditions on the joined protocol's row)``.

        ``joined`` names the protocol an aggregate already reads as ``a``: its
        clauses then choose which of an entry's rows are counted.
        """
        tests: list[str] = []
        rows: dict[str, list[str]] = {}
        for number, clause in enumerate(tree):
            protocol, rest = protocol_of(clause["path"])
            if protocol is None:
                tests.append(self._field(clause))
            elif protocol.name == "connective" and not rest and clause["op"] in protocol.predicates:
                tests.append(self._waiting(clause, number))
            elif protocol.name == "assignable" and clause["op"] == "unassigned" and not rest:
                tests.append(_absent(self._exists(protocol, [])))
            elif number in self.context.reach:
                tests.append(self._keys(self.context.reach[number]))
            else:
                if protocol.shares:
                    raise _fault(
                        clause,
                        f"`{protocol.name}` has no operators of its own: use `{protocol.shares}`",
                    )
                row = "a" if protocol.name == joined else f"p_{protocol.name}"
                # A due date and a span are two facts about an entry, and so
                # are two different anchors for the same operator.
                part = "due" if rest == "due" and protocol.name == "temporal" else ""
                rows.setdefault(f"{protocol.name}:{part}", []).append(
                    self._row_test(clause, protocol, rest, row, number)
                )
        if self.context.exclude:
            tests.append(_absent(self._keys(self.context.exclude)))
        mine: list[str] = []
        for key, conditions in rows.items():
            name = key.partition(":")[0]
            if name == joined and key.endswith(":"):
                mine.extend(conditions)
            else:
                tests.append(self._exists(PROTOCOLS[name], conditions))
        return tests, mine

    def _exists(self, protocol: Protocol, conditions: list[str]) -> str:
        e, row = self.context.alias, f"p_{protocol.name}"
        table = EDGES if protocol.name == "connective" else protocol.table
        # Its own rows: for an edge, those the entry asserts, not those that name it.
        # `IN` and not a correlated `EXISTS`: SQLite then reads the rows once. For
        # `EXISTS` it took the index on the dates, for every entry: 2,000 entries
        # and 600 due dates cost 90 ms, and ten times the entries a hundred times that.
        kept = " AND ".join(f"({c})" for c in conditions) or "1 = 1"
        found = f"SELECT {row}.entry_id, {row}.kb_name FROM {table} {row} WHERE {kept}"
        return f"({e}.id, {e}.kb_name) IN ({found})"


def positional(sql: str, params: dict[str, Any], prefix: str) -> tuple[str, list[Any]]:
    """``:q0`` names to ``?`` marks, in order, for a statement that uses them."""
    import re

    values: list[Any] = []

    def one(found: re.Match[str]) -> str:
        values.append(params[found.group(1)])
        return "?"

    return re.sub(rf":({prefix}\d+)\b", one, sql), values


def predicate(tree: list[dict[str, Any]], context: Context) -> tuple[str, dict[str, Any]]:
    """``tree`` as one SQL condition on the entry ``context.alias``."""
    compiler = Compiler(context)
    tests, _ = compiler.where(tree)
    return " AND ".join(f"({t})" for t in tests) or "1 = 1", dict(compiler.params)


# -- aggregates -------------------------------------------------------------

MAX_GROUPS = 1000
#: A 64-bit sum of 64-bit values overflows; the sums of their halves do not,
#: and are put together again in Python (`merge_groups`).
_LOW = 4294967295


@dataclass
class Grouping:
    """What an aggregate's columns mean, for :func:`merge_groups`."""

    fn: str
    path: str
    by: list[str]
    #: The amount's own keys come first: no total crosses a unit or a kind.
    amounts: bool
    number: bool


def grouping(agg: dict[str, Any]) -> Grouping:
    protocol, rest = protocol_of(agg["path"])
    amounts = protocol is not None and protocol.name == "quantifiable"
    number = amounts or agg["path"] == "importance"
    if agg["path"] == "*":
        return Grouping("count", "*", list(agg["by"]), False, False)
    if amounts and rest != "value":
        raise _fault(agg, "an aggregate over `quantifiable` reads `quantifiable.value`")
    if agg["fn"] in ("sum", "avg") and not number:
        raise _fault(
            agg,
            f"`{agg['fn']}` needs an amount with a unit: bind the field to `quantifiable` and "
            "use `quantifiable.value`",
        )
    if (
        protocol is not None
        and not amounts
        and (protocol.name != "temporal" or rest not in ("start", "end"))
    ):
        raise _fault(
            agg,
            "an aggregate reads `*`, `quantifiable.value`, `temporal.start`, `temporal.end` or a field",
        )
    return Grouping(agg["fn"], agg["path"], list(agg["by"]), amounts, number)


def aggregate_sql(
    agg: dict[str, Any],
    tree: list[dict[str, Any]],
    context: Context,
    base: str,
    limit: int | None = MAX_GROUPS + 1,
) -> tuple[str, dict[str, Any], Grouping]:
    """One grouped statement over the entries ``base`` and ``tree`` choose.

    ``base`` is the listing's own filter on ``e``. The columns are the group
    keys ``k0..``, then ``n``, ``hi``, ``lo``, ``low`` and ``high``.
    """
    compiler = Compiler(context)
    shape = grouping(agg)
    protocol, rest = protocol_of(shape.path)
    joins: list[str] = []
    keys: list[str] = []
    if protocol is not None:
        joins.append(f"JOIN {protocol.table} a ON a.entry_id = e.id AND a.kb_name = e.kb_name")
    if shape.amounts:
        keys += ["a.unit", "a.kind", "a.scale", "a.summable"]
    found: dict[str, str] = {}
    for number, path in enumerate(shape.by):
        of, rest_of = protocol_of(path)
        if of is None:
            join, found[path] = compiler.group(agg, path, number)
            joins += join
        elif of is protocol:
            found[path] = compiler.key(agg, of, rest_of, "a")
        elif path not in found:
            paths = [other for other in shape.by if protocol_of(other)[0] is of]
            rests = [protocol_of(other)[1] for other in paths]
            one_join, several = compiler.group_rows(agg, of, rests, number, tree)
            joins.append(one_join)
            found.update(zip(paths, several, strict=True))
    keys += [found[path] for path in shape.by]
    tests, mine = compiler.where(tree, joined=protocol.name if protocol else None)
    if protocol is not None and protocol.name == "temporal":
        mine.append("a.role = 'span'")
    if shape.amounts:
        value = "a.minor"
    elif protocol is not None:
        value = "a.start_at" if rest == "start" else "a.end_excl"
    elif shape.path == "*":
        value = "1"
    else:
        value = compiler.scalar(agg, shape.path)
    halves = "NULL AS hi, NULL AS lo"
    if shape.fn in ("sum", "avg"):
        halves = f"SUM({value} >> 32) AS hi, SUM({value} & {_LOW}) AS lo"
    named = "".join(f"{k} AS k{i}, " for i, k in enumerate(keys))
    conditions = " AND ".join(["1 = 1", *(f"({t})" for t in [*tests, *mine])])
    sql = (
        f"SELECT {named}COUNT({value}) AS n, {halves}, MIN({value}) AS low, MAX({value}) AS high "
        f"FROM entry e {' '.join(joins)} WHERE {conditions}{base}"
    )
    if keys:
        order = ", ".join(str(i + 1) for i in range(len(keys)))
        sql += f" GROUP BY {order} ORDER BY {order}"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    return sql, dict(compiler.params), shape


def merge_groups(halves: list[list[dict[str, Any]]], shape: Grouping) -> dict[str, Any]:
    """The answer from one database's groups, or a change set's two halves'."""
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in (row for rows in halves for row in rows):
        total = int(row["hi"] or 0) * (_LOW + 1) + int(row["lo"] or 0)
        one = {"n": int(row["n"]), "sum": total, "low": row["low"], "high": row["high"]}
        at = 0
        if shape.amounts:  # `a.unit, a.kind, a.scale, a.summable`
            one |= {"scale": int(row["k2"]), "summable": bool(row["k3"])}
            at = 4
        by = [row[f"k{i}"] for i in range(at, at + len(shape.by))]
        key = (*((row["k0"], row["k1"]) if at else ()), *by)
        old = merged.get(key)
        merged[key] = one if old is None else _joined(old, one)
    ordered = sorted(merged.items(), key=lambda kv: [(v is None, str(v)) for v in kv[0]])
    groups = [_group(key, one, shape) for key, one in ordered]
    return {
        "fn": shape.fn,
        "path": shape.path,
        "by": shape.by,
        "groups": groups[:MAX_GROUPS],
        "truncated": len(groups) > MAX_GROUPS,
    }


def _joined(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Two parts of one group: a change set's halves, or amounts of one unit and
    kind that two types keep to a different number of places."""
    if "scale" in a and a["scale"] != b["scale"]:
        fine = max(a["scale"], b["scale"])
        a, b = (
            {
                **part,
                "scale": fine,
                **{
                    name: None if part[name] is None else part[name] * 10 ** (fine - part["scale"])
                    for name in ("sum", "low", "high")
                },
            }
            for part in (a, b)
        )
    out = {**a, "n": a["n"] + b["n"], "sum": a["sum"] + b["sum"]}
    for name, pick in (("low", min), ("high", max)):
        found = [v for v in (a[name], b[name]) if v is not None]
        # As the databases order them: numbers before text.
        out[name] = pick(found, key=lambda v: (isinstance(v, str), v)) if found else None
    if "summable" in a:
        out["summable"] = a["summable"] and b["summable"]
    return out


def _group(key: tuple[Any, ...], one: dict[str, Any], shape: Grouping) -> dict[str, Any]:
    from .values import from_minor

    scale = one.get("scale", 0)
    out: dict[str, Any] = {"key": dict(zip(shape.by, key[2 * shape.amounts :], strict=True))}
    if shape.amounts:
        out |= {"unit": key[0], "kind": key[1]}
        if shape.fn == "sum" and not one["summable"]:
            why = f"`{key[1]}` is not summable"
            return {**out, "count": one["n"], "value": None, "refused": why}
    out["count"] = one["n"]
    if shape.fn == "count":
        out["value"] = one["n"]
    elif not one["n"]:
        out["value"] = None
    elif shape.fn == "avg":
        exact = Decimal(one["sum"]).scaleb(-scale, EXACT) / one["n"]
        out["value"] = format(exact.quantize(Decimal(1).scaleb(-scale - 4)), "f")
    else:
        value = one["sum"] if shape.fn == "sum" else one["low" if shape.fn == "min" else "high"]
        out["value"] = from_minor(int(value), scale) if shape.number else value
    return out
