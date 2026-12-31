"""software-kb's reads on the engine interface alone.

``VIEWS`` is the part that is only data: which types, which clauses, which
columns, in what order. One function runs all of them. What follows it is the
part that stays code, each piece for the reason its docstring gives. Nothing
here imports Pyrite beyond ``pyrite.plugin_api``, so it runs on any engine.
``plugin.py`` is the same reads on the database; ``tests/test_software_on_engine.py``
holds the two to the same answers and names each difference.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from functools import partial
from typing import Any, ClassVar

from pyrite.plugin_api import (
    Call,
    Capability,
    EntryNotFoundError,
    InvalidParameterError,
    ValidationError,
    checker_entry_of,
)

Key = tuple[str, str]  # (KB, id)
#: One end of an edge as the other end reads it: relation, key, title, type.
End = tuple[str, Key, str | None, str | None]

#: What unblocks a dependent and counts as progress. Narrower than the type's
#: `settled_statuses`, so `connective.blocked` is not today's `is_blocked`.
RESOLVED = frozenset({"done", "retired", "wont_do"})
LIMIT = 50
PREVIEW = 200

# -- the reads that are data ----------------------------------------------------

_WHERE = {"id": "id", "title": "title", "kb_name": "kb_name"}
_STATUS, _PRIORITY = ["status", "proposed"], ["priority", "medium"]
_KIND, _EFFORT, _RANK = ["kind", ""], ["effort", ""], ["rank", 0]
_WHEN = {"created_at": ["created_at", ""], "updated_at": ["updated_at", ""]}
_ITEM = ["backlog_item"]

#: ``columns``: what a row shows, each a path or ``[path, value when absent]``.
#: ``asks``: the arguments that filter, and the path each is compared with.
#: ``sort``: columns, ``-`` for descending; a mapping names the choices.
#: ``answer``: the key the rows are under. ``paged``: takes limit and offset.
VIEWS: dict[str, dict[str, Any]] = {
    "sw_adrs": {
        "types": ["adr"],
        "asks": {"status": "statusable.status"},
        "sort": ["adr_number", "kb_name", "id"],
        "columns": {
            **_WHERE,
            "adr_number": ["adr_number", 0],
            "status": _STATUS,
            "date": ["date", ""],
        },
        "answer": "adrs",
        "paged": True,
    },
    "sw_component": {
        "types": ["component"],
        "sort": ["created_at", "id"],
        "columns": {**_WHERE, "kind": _KIND, "path": ["path", ""], "owner": ["owner", ""]},
        "answer": "components",
        "paged": True,
    },
    "sw_standards": {
        "types": ["standard", "programmatic_validation", "development_convention"],
        "asks": {"category": "category"},
        "sort": ["created_at", "id"],
        "columns": {
            **_WHERE,
            "type": "type",
            "category": ["category", ""],
            "enforced": ["enforced", False],
        },
        "answer": "standards",
        "paged": True,
    },
    "sw_validations": {
        "types": ["programmatic_validation"],
        "asks": {"category": "category"},
        "sort": ["created_at", "id"],
        "columns": {
            **_WHERE,
            "category": ["category", ""],
            "check_command": ["check_command", ""],
            "pass_criteria": ["pass_criteria", ""],
        },
        "answer": "validations",
    },
    "sw_conventions": {
        "types": ["development_convention"],
        "asks": {"category": "category"},
        "sort": ["created_at", "id"],
        "columns": {**_WHERE, "category": ["category", ""]},
        "answer": "conventions",
    },
    "sw_backlog": {
        "types": _ITEM,
        "asks": {
            "status": "statusable.status",
            "priority": "prioritizable.priority",
            "kind": "kind",
        },
        "sort": {
            "priority": ["band", "created_at", "id"],
            "rank": ["band", "rank", "created_at", "id"],
            "created": ["created_at", "id"],
        },
        "columns": {
            **_WHERE,
            **_WHEN,
            "kind": _KIND,
            "status": _STATUS,
            "priority": _PRIORITY,
            "effort": _EFFORT,
            "rank": _RANK,
            "assignee": ["assignee", ""],
        },
        "answer": "items",
        "paged": True,
    },
    "sw_board": {
        "types": _ITEM,
        "sort": ["created_at", "id"],
        "columns": {
            "id": "id",
            "title": "title",
            "status": _STATUS,
            "priority": _PRIORITY,
            "kind": _KIND,
        },
        "answer": "items",
    },
    "sw_review_queue": {
        "types": _ITEM,
        "where": ["statusable.status = review"],
        "sort": ["updated_at", "id"],
        "columns": {
            **_WHERE,
            "kind": _KIND,
            "priority": _PRIORITY,
            "assignee": ["assignee", ""],
            "updated_at": ["updated_at", ""],
        },
        "answer": "items",
    },
    "sw_epics": {
        "types": _ITEM,
        "where": ["kind = epic"],
        "asks": {"status": "statusable.status"},
        "sort": ["-created_at", "id"],
        "columns": {**_WHERE, "status": _STATUS, "priority": _PRIORITY},
        "answer": "epics",
    },
    "sw_milestones": {
        "types": ["milestone"],
        "asks": {"status": "statusable.status"},
        "sort": ["-created_at", "id"],
        "columns": {**_WHERE, "status": ["status", "open"]},
        "answer": "milestones",
    },
    "ready": {  # what sw_pull_next chooses from
        "types": _ITEM,
        "where": ["statusable.status = accepted"],
        "sort": ["band", "rank", "created_at", "id"],
        "columns": {**_WHERE, "kind": _KIND, "priority": _PRIORITY, "effort": _EFFORT},
        "answer": "items",
    },
    "unready": {  # what sw_refine judges
        "types": _ITEM,
        "where": ["statusable.status in (proposed, accepted)"],
        "asks": {"status": "statusable.status"},
        "sort": ["band", "created_at", "id"],
        "columns": {**_WHERE, "status": _STATUS, "priority": _PRIORITY, "effort": _EFFORT},
        "answer": "items",
    },
    "subtasks": {  # an epic's, whichever end's file says so
        "types": _ITEM,
        "sort": ["created_at", "id"],
        "columns": {
            "id": "id",
            "title": "title",
            "status": _STATUS,
            "priority": _PRIORITY,
            "kind": _KIND,
            "effort": _EFFORT,
            "rank": _RANK,
        },
        "answer": "items",
    },
}

#: Columns whose order is not their text's.
_ORDER: dict[str, Callable[[Any], Any]] = {
    "rank": lambda v: (not v, v),
    "adr_number": lambda v: (v <= 0, max(v, 0)),
}
#: What a sort may read that a view does not show. A band is the priority's place
#: in the order its schema declares; one it does not declare counts as medium.
_SORTS = {**_WHEN, "rank": _RANK, "band": ["prioritizable.rank", 2]}


def view(
    call: Call,
    name: str,
    *,
    kb_name: str | None = None,
    sort: str | None = None,
    where: list[Any] | None = None,
    **asked: Any,
) -> list[dict[str, Any]]:
    """Every row of one of ``VIEWS``, in its order."""
    spec = VIEWS[name]
    asks = spec.get("asks", {})
    if unknown := set(asked) - set(asks):
        raise InvalidParameterError(f"`{name}` takes no {', '.join(sorted(unknown))}")
    clauses = [*spec.get("where", ()), *(where or ())]
    clauses += [_is(path, asked[arg]) for arg, path in asks.items() if asked.get(arg)]
    order = spec["sort"]
    if isinstance(order, Mapping):
        order = order.get(sort, next(iter(order.values())))
    names = [key.lstrip("-") for key in order]
    columns = {**{n: _SORTS[n] for n in names if n in _SORTS}, **spec["columns"]}
    found = table(call, columns, clauses, types=spec["types"], kb=kb_name or None)
    for key, column in reversed(list(zip(order, names, strict=True))):
        ranked = _ORDER.get(column, lambda v: v)
        found.sort(key=lambda r: ranked(r[column]), reverse=key[0] == "-")  # noqa: B023
    return [{column: row[column] for column in spec["columns"]} for row in found]


def listed(
    call: Call, name: str, *, limit: int | None = LIMIT, offset: int = 0, **asked: Any
) -> dict[str, Any]:
    """A view as its tool answers it."""
    return _page(name, view(call, name, **asked), limit, offset)


def _page(name: str, rows: list[dict], limit: int | None = LIMIT, offset: int = 0) -> dict:
    spec = VIEWS[name]
    if not spec.get("paged"):
        return {"count": len(rows), spec["answer"]: rows}
    page = rows[offset:] if limit is None else rows[offset : offset + limit]
    return {
        "count": len(page),
        "total": len(rows),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(page) < len(rows),
        spec["answer"]: page,
    }


def table(call: Call, columns: Mapping[str, Any], where: list[Any], **filters: Any) -> list[dict]:
    """The named columns of every entry ``where`` keeps, and nothing else.

    Stands in for ``index.query(..., columns=[...])``, which the contract does
    not have: a count grouped by the columns is one row an entry. It is also
    the one read of a whole set that gives ``created_at`` and archived entries.
    A value comes back as text, so a default says its column's type.
    """
    named = {**{"id": "id", "kb_name": "kb_name"}, **columns}
    paths = {c: spec if isinstance(spec, str) else spec[0] for c, spec in named.items()}
    agg = f"count(*) by {', '.join(paths.values())}"
    answer = call.index.query(agg=agg, where=where, archived=True, **filters)
    if answer["truncated"]:
        # Halved on an id it saw: by a clause and not by the groups' order,
        # which is the database's collation and not the clause's.
        ids = sorted(group["key"]["id"] for group in answer["groups"])
        middle = ids[len(ids) // 2]
        halves = ([*where, _is("id", middle, op)] for op in ("<", ">="))
        return [row for half in halves for row in table(call, columns, half, **filters)]
    return [
        {c: _value(group["key"][paths[c]], spec) for c, spec in named.items()}
        for group in answer["groups"]
    ]


def _value(text: str | None, spec: Any) -> Any:
    default = None if isinstance(spec, str) else spec[1]
    if text is None or (text == "" and default is not None):
        return default
    if isinstance(default, bool):
        return text in ("1", "true")
    return int(float(text)) if isinstance(default, int) else text


def _is(path: str, value: Any, op: str = "=") -> dict[str, Any]:
    return {"path": path, "op": op, "value": str(value), "text": True}


def _in(path: str, values: Any) -> dict[str, Any]:
    return {"path": path, "op": "in", "args": list(values)}


def _linked(key: Key, **named: str) -> dict[str, Any]:
    """The entries ``key`` points at; with a relation, those that say its inverse too."""
    named = {"origin": "wikilink", **named}
    return {"path": "connective", "op": "linked_from", "args": [":".join(key)], "named": named}


def _by_status(call: Call, clause: dict[str, Any]) -> dict[str, int]:
    """How many backlog items ``clause`` keeps, by status."""
    answer = call.index.query(
        agg="count(*) by statusable.status", where=[clause], types=_ITEM, archived=True
    )
    return {g["key"]["statusable.status"] or "proposed": g["value"] for g in answer["groups"]}


# -- edges ----------------------------------------------------------------------
#
# All edges of a few relations are one aggregate, grouped by both ends. Where
# there are more than it answers (1,000), and for one entry's edges with their
# order, each entry's own links are read.

INVERSE = {
    "supersedes": "superseded_by",
    "superseded_by": "supersedes",
    "amends": "amended_by",
    "amended_by": "amends",
    "blocked_by": "blocks",
    "blocks": "blocked_by",
    "subtask_of": "has_subtask",
    "has_subtask": "subtask_of",
}


def edges(call: Call, *relations: str) -> dict[Key, list[End]]:
    """Every edge that says one of ``relations`` or its inverse, from both ends,
    an entry's own before those that name it."""
    words = {*relations, *(INVERSE[r] for r in relations)}
    said = [_in("connective.relation", sorted(words)), _is("connective.origin", "wikilink")]
    ends = ("connective.from", "connective.relation", "connective.to")
    answer = call.index.query(agg=f"count(*) by {', '.join(ends)}", where=said, archived=True)
    if answer["truncated"]:
        found = list(_edges_one_by_one(call, words))
    else:
        found = [
            (_key(a), relation, _key(b))
            for a, relation, b in (tuple(g["key"][e] for e in ends) for g in answer["groups"])
        ]
    known = entries(
        call, {k for a, _, b in found for k in (a, b)}, {"title": "title", "type": "type"}
    )
    mine, theirs = defaultdict(list), defaultdict(list)
    for here, relation, there in found:
        a, b = (known.get(k) or {"title": None, "type": None} for k in (here, there))
        mine[here].append((relation, there, b["title"], b["type"]))
        theirs[there].append((INVERSE[relation], here, a["title"], a["type"]))
    return {key: mine[key] + theirs[key] for key in {*mine, *theirs}}


def _edges_one_by_one(call: Call, words: set[str]) -> Iterator[tuple[Key, str, Key]]:
    for source in table(call, {}, [_in("connective.relation", sorted(words))]):
        here = (source["kb_name"], source["id"])
        for link in _links(call, here, "out")["out"]:
            if link["relation"] in words:
                yield here, link["relation"], (link["kb"], link["id"])


def _key(name: str) -> Key:
    kb, _, entry_id = name.partition(":")
    return kb, entry_id


def ends_of(call: Call, key: Key, relations: Mapping[str, Any]) -> list[End]:
    """One entry's edges. ``relations``: the KB's, for the inverse a backlink reads as."""
    found = _links(call, key, "both")
    out = [(k["relation"], (k["kb"], k["id"]), k["title"], k["type"]) for k in found["out"]]
    for k in found["in"]:
        inverse = (relations.get(k["relation"]) or {}).get("inverse") or "related_to"
        out.append((inverse, (k["kb"], k["id"]), k["title"], k["type"]))
    return out


def _links(call: Call, key: Key, direction: str) -> dict[str, Any]:
    return call.session.call("index.links", kb=key[0], id=key[1], direction=direction)


def _relations(call: Call, kb: str) -> dict[str, Any]:
    return call.session.call("kb.schema", kb=kb)["relations"]


def entries(call: Call, keys: set[Key], columns: Mapping[str, Any]) -> dict[Key, dict]:
    """The named columns of ``keys``, those the caller reads; at most 200 a request."""
    by_kb = defaultdict(list)
    for kb, entry_id in sorted(keys):
        by_kb[kb].append(entry_id)
    readable = {kb["name"] for kb in call.session.call("kb.list")["kbs"]} if keys else set()
    found = {}
    for kb in by_kb.keys() & readable:
        for start in range(0, len(by_kb[kb]), 200):
            some = [_in("id", by_kb[kb][start : start + 200])]
            for row in table(call, columns, some, kb=kb):
                found[kb, row["id"]] = row
    return found


def waits(call: Call, ends: Mapping[Key, list[End]]) -> dict[Key, dict[str, Any]]:
    """What each entry waits for and holds up, as ``sw_claim`` judges it.

    Code, because ``connective.blocked`` answers another question: it reads a
    superseded blocker as settled, and one that is missing, unreadable or has
    no status as no blocker at all.
    """
    words = ("blocked_by", "blocks")
    named = {end[1] for found in ends.values() for end in found if end[0] in words}
    known = entries(call, named, {"status": _STATUS})
    out = {}
    for key, found in ends.items():
        sides: dict[str, dict[Key, dict[str, Any]]] = {word: {} for word in words}
        for relation, other, title, _ in found:
            if relation in sides and other not in sides[relation]:
                status = known[other]["status"] if other in known else "unknown"
                row = {"id": other[1], "title": title, "status": status}
                if relation == "blocked_by":
                    row["resolved"] = status in RESOLVED
                sides[relation][other] = row
        blockers = list(sides["blocked_by"].values())
        out[key] = {
            "blocked_by": blockers,
            "blocks": list(sides["blocks"].values()),
            "is_blocked": any(not b["resolved"] for b in blockers),
        }
    return out


def waits_of(call: Call, keys: list[Key]) -> dict[Key, dict[str, Any]]:
    """``waits`` of these: of one by its own links, of more by every such edge."""
    if len(keys) == 1:
        [key] = keys
        return waits(call, {key: ends_of(call, key, _relations(call, key[0]))})
    said = edges(call, "blocked_by") if keys else {}
    return waits(call, {key: said.get(key, []) for key in keys})


# -- a view and one more read ---------------------------------------------------


def adrs(call: Call, *, limit: int | None = LIMIT, offset: int = 0, **asked: Any) -> dict:
    """The view, and each listed ADR's standing relations."""
    answer = listed(call, "sw_adrs", limit=limit, offset=offset, **asked)
    said = edges(call, "supersedes", "amends") if answer["adrs"] else {}
    for adr in answer["adrs"]:
        related = {name: [] for name in ("supersedes", "superseded_by", "amends", "amended_by")}
        for relation, (kb, entry_id), title, kind in said.get((adr["kb_name"], adr["id"]), ()):
            if kind == "adr":
                related[relation].append({"id": entry_id, "kb_name": kb, "title": title})
        for rows in related.values():
            rows.sort(key=lambda row: (row["kb_name"], row["id"]))
        adr["relations"] = related
    return answer


def component(
    call: Call,
    *,
    kb_name: str | None = None,
    path: str = "",
    name: str = "",
    limit: int | None = LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """The view, kept to a part of the path or the title: no clause says *contains*."""
    rows = view(call, "sw_component", kb_name=kb_name)
    if path or name:
        rows = [
            row
            for row in rows
            if (path and path in row["path"])
            or (name and name.lower() in (row["title"] or "").lower())
        ]
    return _page("sw_component", rows, limit, offset)


def backlog(
    call: Call,
    *,
    kb_name: str | None = None,
    epic: str | None = None,
    group_by: str | None = None,
    limit: int | None = LIMIT,
    offset: int = 0,
    **asked: Any,
) -> dict[str, Any]:
    """The view; an epic is one clause more, and grouping by epic needs the edges."""
    where = None
    if epic:
        kb_name = _home(call, epic, kb_name)
        where = [_linked((kb_name, epic), relation="has_subtask")]
    rows = view(call, "sw_backlog", kb_name=kb_name, where=where, **asked)
    if group_by == "epic":
        return {"count": len(rows), "groups": _by_epic(call, rows)}
    return _page("sw_backlog", rows, limit, offset)


def _home(call: Call, entry_id: str, kb: str | None) -> str:
    """The one KB that holds the backlog item."""
    held = table(call, {}, [_is("id", entry_id)], types=_ITEM, kb=kb or None)
    if len(held) == 1:
        return held[0]["kb_name"]
    if not held:
        where = f"KB '{kb}'" if kb else "any KB"
        raise EntryNotFoundError(f"Entry backlog item '{entry_id}' not found in {where}")
    names = ", ".join(sorted(row["kb_name"] for row in held))
    raise ValidationError(f"'{entry_id}' is in more than one KB: {names}. Name one of them")


def _by_epic(call: Call, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    said = edges(call, "subtask_of") if rows else {}
    groups: dict[str | None, list[dict[str, Any]]] = {}
    titles: dict[str | None, str] = {None: "Unassigned"}
    for row in rows:
        ends = said.get((row["kb_name"], row["id"]), ())
        epic = next((end for end in ends if end[0] == "subtask_of"), None)
        name = epic[1][1] if epic else None
        if epic:
            titles.setdefault(name, epic[2] or name)
        groups.setdefault(name, []).append(row)
    return [
        {"epic_id": name, "epic_title": titles[name], "count": len(items), "items": items}
        for name, items in sorted(groups.items(), key=lambda g: (g[0] is None, titles[g[0]]))
    ]


def _progress(counts: Mapping[str, int]) -> dict[str, int]:
    total = sum(counts.values())
    done = sum(n for status, n in counts.items() if status in RESOLVED)
    return {
        "total": total,
        "done": done,
        "in_progress": counts.get("in_progress", 0),
        "completion_pct": round(done / total * 100) if total else 0,
    }


def epics(call: Call, **asked: Any) -> dict[str, Any]:
    """The view, and one count by status an epic: no aggregate groups by an edge's end."""
    rows = view(call, "sw_epics", **asked)
    for row in rows:
        clause = _linked((row["kb_name"], row["id"]), relation="has_subtask")
        row |= _progress(_by_status(call, clause))
    return _page("sw_epics", rows)


def epic_detail(call: Call, *, epic_id: str, kb_name: str) -> dict[str, Any]:
    columns = {"title": "title", "status": _STATUS, "priority": _PRIORITY, "kind": _KIND}
    held = table(call, columns, [_is("id", epic_id)], types=_ITEM, kb=kb_name)
    if not held:
        return _missing(f"Epic '{epic_id}'", kb_name)
    epic = held[0]
    if epic["kind"] != "epic":
        return {
            "error": f"Item '{epic_id}' is not an epic (kind: {epic['kind']})",
            "error_code": "VALIDATION_FAILED",
        }
    by_status: dict[str, list[dict[str, Any]]] = {}
    clause = _linked((kb_name, epic_id), relation="has_subtask")
    for row in view(call, "subtasks", where=[clause]):
        by_status.setdefault(row["status"], []).append(row)
    return {
        "id": epic_id,
        "title": epic["title"],
        "status": epic["status"],
        "priority": epic["priority"],
        **_progress({status: len(rows) for status, rows in by_status.items()}),
        "by_status": by_status,
    }


def milestones(call: Call, **asked: Any) -> dict[str, Any]:
    """The view, and one count by status a milestone."""
    rows = view(call, "sw_milestones", **asked)
    for row in rows:
        counts = _by_status(call, _linked((row["kb_name"], row["id"])))
        total, done = sum(counts.values()), counts.get("done", 0)
        row |= {
            "total_items": total,
            "completed_items": done,
            "completion_pct": round(done / total * 100) if total else 0,
        }
    return _page("sw_milestones", rows)


def _missing(what: str, kb: str) -> dict[str, Any]:
    return {"error": f"{what} not found in KB '{kb}'", "error_code": "ENTRY_NOT_FOUND"}


# -- the context of one item ----------------------------------------------------

_BUCKETS = {
    "adr": "adrs",
    "component": "components",
    "programmatic_validation": "validations",
    "development_convention": "conventions",
    "milestone": "milestones",
    "work_log": "work_logs",
}
_LOGGED = ("date", "decisions", "rejected", "open_questions")


def context(
    call: Call, key: Key, ends: list[End], dependencies: Mapping[str, Any], relations: Any
) -> dict[str, list[dict[str, Any]]]:
    """What is linked to an item, by type, and the ADRs of its components.

    Code, because it is a walk that keeps its path: every row says the relation
    it was reached by, and an ADR found through a component names it.
    """
    waiting = {row["id"] for side in ("blocked_by", "blocks") for row in dependencies[side]}
    direct = [end for end in ends if end[1][1] not in waiting]
    rows = [(end, None) for end in direct]
    seen = {end[1] for end in direct if end[3] == "adr"}
    for other in dict.fromkeys(end[1] for end in direct if end[3] == "component"):
        for end in ends_of(call, other, relations):
            if end[3] == "adr" and end[1] not in seen:
                seen.add(end[1])
                rows.append((end, other[1]))
    columns = {"body": "body", **{name: name for name in _LOGGED}}
    read = entries(call, {end[1] for end, _ in rows}, columns)
    buckets: dict[str, list] = {name: [] for name in (*_BUCKETS.values(), "related")}
    for end, via in rows:
        buckets[_BUCKETS.get(end[3] or "", "related")].append(_context_row(end, read, via))
    return buckets


def _context_row(end: End, read: Mapping[Key, dict], via: str | None) -> dict[str, Any]:
    relation, key, title, kind = end
    entry = read.get(key) or {}
    body = entry.get("body") or ""
    row = {
        "id": key[1],
        "title": title,
        "entry_type": kind,
        "relation": relation,
        "body_preview": body[:PREVIEW],
    }
    if len(body) > PREVIEW:
        row |= {"body_truncated": True, "body_length": len(body)}
    if via:
        row["via"] = via
    if kind == "work_log":
        row |= {name: entry[name] for name in _LOGGED if entry.get(name)}
    return row


def reviews(call: Call, key: Key) -> list[dict[str, Any]]:
    """An item's review records, newest first, from its ledger (ADR-0055 decision 8).

    Today they are rows of core's ``review`` table, which no operation reads.
    """
    records = call.session.call("meta.read", kb=key[0], id=key[1])["records"]
    return [
        {
            "reviewer": record["author"],
            "result": (record.get("data") or {}).get("result", ""),
            "details": record["note"] or None,
            "created_at": record["ts"],
        }
        for record in reversed(records)
        if record["kind"] == "review"
    ][:LIMIT]


def context_for_item(call: Call, *, item_id: str, kb_name: str) -> dict[str, Any]:
    key = (kb_name, item_id)
    columns = {"title": "title", "status": _STATUS, "kind": _KIND, "priority": _PRIORITY}
    held = entries(call, {key}, {**columns, "body": ["body", ""]})
    if key not in held:
        call.session.call("kb.list", kb=kb_name)  # a KB the caller cannot read says so
        return _missing(f"Entry '{item_id}'", kb_name)
    relations = _relations(call, kb_name)
    ends = ends_of(call, key, relations)
    dependencies = waits(call, {key: ends})[key]
    item = held[key]
    return {
        "item": {name: item[name] for name in ("id", *columns, "body")},
        "dependencies": dependencies,
        "reviews": reviews(call, key),
        **context(call, key, ends, dependencies, relations),
    }


# -- the board: a KB's own lanes, limits and gates --------------------------------


class SoftwareKBOnEngine:
    """``boards`` and ``checkers`` are the two things the interface cannot give.

    A KB's board is a file of its own, and no operation reads a file that is
    not an entry; a gate names one of core's rubric checkers, which
    ``plugin_api`` does not export. Whoever builds the plugin passes them.
    ``boards`` is asked for a KB the caller reads, or for None by a read
    across KBs, and stays the one place that says what a board is (#1538).
    """

    name = "software_kb"
    capabilities: ClassVar[set[Capability]] = {Capability.SURFACE}
    engine_verbs: ClassVar[set[str]] = {"read"}

    def __init__(
        self,
        boards: Callable[[str | None], dict[str, Any]],
        checkers: Mapping[str, Callable[..., Any]] | None = None,
    ) -> None:
        self._boards = boards
        self._checkers = checkers or {}

    def get_mcp_tools(self, tier: str) -> dict[str, dict]:
        """Each handler is ``handler(call, **arguments)``."""
        handlers: dict[str, Callable[..., Any]] = {
            name: partial(listed, name=name)
            for name in ("sw_standards", "sw_validations", "sw_conventions")
        }
        handlers |= {
            "sw_adrs": adrs,
            "sw_component": component,
            "sw_backlog": backlog,
            "sw_epics": epics,
            "sw_epic_detail": epic_detail,
            "sw_milestones": milestones,
            "sw_context_for_item": context_for_item,
            "sw_board": self.board,
            "sw_review_queue": self.review_queue,
            "sw_pull_next": self.pull_next,
            "sw_check_ready": self.check_ready,
            "sw_refine": self.refine,
        }
        return {name: {"handler": handler, "verb": "read"} for name, handler in handlers.items()}

    def _board(self, call: Call, kb: str | None) -> dict[str, Any]:
        if kb:
            call.session.call("kb.list", kb=kb)  # refused unless the caller reads it
        return self._boards(kb or None)

    @staticmethod
    def _limit(board: dict[str, Any], status: str) -> int | None:
        lanes = (lane for lane in board["lanes"] if status in lane["statuses"])
        return next((lane.get("wip_limit") for lane in lanes), None)

    def board(
        self, call: Call, *, kb_name: str | None = None, limit: int | None = LIMIT
    ) -> dict[str, Any]:
        """The view, dealt into the lanes the KB's board names."""
        board = self._board(call, kb_name)
        rows = view(call, "sw_board", kb_name=kb_name)
        lanes = []
        for spec in board["lanes"]:
            items = [row for row in rows if row["status"] in spec["statuses"]]
            page = items if limit is None else items[:limit]
            lane = {
                "name": spec["name"],
                "count": len(items),
                "items": page,
                "has_more": len(page) < len(items),
            }
            lanes.append(lane | _over(spec.get("wip_limit"), len(items)))
        return {"lanes": lanes, "wip_policy": board.get("wip_policy", "warn")}

    def review_queue(self, call: Call, *, kb_name: str | None = None) -> dict[str, Any]:
        """The view, longest waiting first, with how often each was sent back."""
        items = view(call, "sw_review_queue", kb_name=kb_name)
        for item in items:
            said = reviews(call, (item.pop("kb_name"), item["id"]))
            item["rework_count"] = sum(r["result"] == "changes_requested" for r in said)
        limit = self._limit(self._board(call, kb_name), "review")
        return {"items": items, "count": len(items), **_over(limit, len(items))}

    def pull_next(self, call: Call, *, kb_name: str | None = None) -> dict[str, Any]:
        """Code, because it decides: the limit, then the first item nothing holds up."""
        board = self._board(call, kb_name)
        kb = kb_name or None
        doing = call.index.query(
            agg="count(*)",
            where="statusable.status = in_progress",
            types=_ITEM,
            kb=kb,
            archived=True,
        )["groups"]
        limit, policy = self._limit(board, "in_progress"), board.get("wip_policy", "warn")
        current = doing[0]["value"] if doing else 0
        wip = {"current": current, "limit": limit, "policy": policy}
        none: dict[str, Any] = {"recommendation": None, "wip_status": wip}
        if limit is not None and current >= limit and policy == "enforce":
            return {**none, "reason": "WIP limit reached"}
        candidates = {
            (row["kb_name"], row["id"]): row for row in view(call, "ready", kb_name=kb_name)
        }
        if not candidates:
            return {**none, "reason": "No accepted items available"}
        held = waits_of(call, list(candidates))
        blocked = [
            {
                "id": key[1],
                "title": candidates[key]["title"],
                "blocked_by": [b["id"] for b in held[key]["blocked_by"] if not b["resolved"]],
            }
            for key in candidates
            if held[key]["is_blocked"]
        ]
        free = [key for key in candidates if not held[key]["is_blocked"]]
        if not free:
            reason = "All accepted items are blocked by dependencies"
            return {**none, "reason": reason, "blocked_items": blocked}
        top = free[0]
        relations = _relations(call, top[0])
        ends = ends_of(call, top, relations)
        around = context(call, top, ends, held[top], relations)
        counts = {
            f"{one}_count": len(around[many])
            for one, many in (
                ("adr", "adrs"),
                ("component", "components"),
                ("validation", "validations"),
            )
        }
        answer = {
            "recommendation": candidates[top],
            "context_preview": counts,
            "wip_status": wip,
        }
        return answer | ({"blocked_items": blocked} if blocked else {})

    # -- gates ------------------------------------------------------------------

    def check_ready(self, call: Call, *, item_id: str, kb_name: str) -> dict[str, Any]:
        clause = [_is("id", item_id)]
        [item] = self._judged(call, kb_name, "sw_backlog", clause) or [None]
        if item is None:
            return _missing(f"Backlog item '{item_id}'", kb_name)
        return {"item_id": item.pop("id"), **item}

    def refine(self, call: Call, *, kb_name: str, status: str | None = None) -> dict[str, Any]:
        """The view, each row judged, what is not ready first."""
        items = self._judged(call, kb_name, "unready", status=status)
        items.sort(key=lambda item: item["ready"])
        ready = sum(item["ready"] for item in items)
        summary = {"total": len(items), "ready": ready, "not_ready": len(items) - ready}
        return {"summary": summary, "items": items}

    def _judged(
        self, call: Call, kb: str, name: str, where: list[Any] | None = None, **asked: Any
    ) -> list[dict[str, Any]]:
        """A view's rows against the board's Definition of Ready."""
        rows = view(call, name, kb_name=kb, where=where, **asked)
        gate = self._board(call, kb).get("gates", {}).get("in_progress")
        seen = _as_checkers_see(call, kb, {row["id"] for row in rows}) if gate else {}
        held = waits_of(call, [(kb, name) for name in seen])
        out = []
        for row in rows:
            verdict = None
            if gate:
                verdict = self._verdict(gate, seen[row["id"]], held[kb, row["id"]])
            shown = {k: row[k] for k in ("id", "title", "status", "priority", "effort")}
            out.append({**shown, "ready": verdict is None or verdict["passed"], "gate": verdict})
        return out

    def _verdict(self, gate: dict[str, Any], entry: dict[str, Any], wait: dict) -> dict[str, Any]:
        """Code, because a gate is a program: each criterion runs a checker."""
        criteria = []
        for criterion in gate.get("criteria", []):
            kind, message = criterion.get("type", "checker"), None
            hint = criterion.get("hint")
            if kind == "checker" and criterion["checker"] == "no_open_blockers":
                hint = None  # the one checker whose hint is not shown today
                if wait["is_blocked"]:
                    ids = ", ".join(b["id"] for b in wait["blocked_by"] if not b["resolved"])
                    message = f"Item has unresolved blockers: {ids}"
            elif kind == "checker":
                failure = self._checker(criterion["checker"])(entry, None, criterion.get("params"))
                message = None if failure is None else failure.get("message", "")
            result = {"text": criterion.get("text", ""), "passed": message is None, "type": kind}
            if message is not None:
                result["message"] = message
            criteria.append(result | ({"hint": hint} if hint else {}))
        return {
            "gate_name": gate.get("name", "in_progress"),
            "policy": gate.get("policy", "warn"),
            "passed": all(result["passed"] for result in criteria),
            "criteria": criteria,
        }

    def _checker(self, name: str) -> Callable[..., Any]:
        if name not in self._checkers:
            # Never read as passed: the board asks for a check nobody gave us.
            raise ValidationError(f"The gate names the checker '{name}', which is not available")
        return self._checkers[name]


def _over(limit: int | None, count: int) -> dict[str, Any]:
    return {} if limit is None else {"wip_limit": limit, "over_limit": count > limit}


def _as_checkers_see(call: Call, kb: str, ids: set[str]) -> dict[str, dict[str, Any]]:
    """Each item as a rubric checker is handed it: whole, with its tags and links.

    The only read here that needs every field, so the only one that is a
    listing. A listing leaves archived entries out; those are read one by one.
    """
    names, found = sorted(ids), {}
    for start in range(0, len(names), 200):
        some = [_in("id", names[start : start + 200])]
        for hit in call.index.every(some, kb=kb, include=["fields", "body"]):
            found[hit["id"]] = hit
    for name in ids - found.keys():
        found[name] = call.session.call("entry.get", kb=kb, id=name)["entry"]
    said = defaultdict(list)
    for start in range(0, len(names), 200):
        some = [_in("id", names[start : start + 200])]
        for row in table(call, {"relation": "connective.relation"}, some, kb=kb):
            if row["relation"]:
                said[row["id"]].append({"relation": row["relation"]})
    return {
        name: checker_entry_of(
            {
                "id": name,
                "kb_name": kb,
                "title": hit["title"],
                "body": hit["body"],
                "status": hit["fields"].get("status", "proposed"),
                # `entry.get` leaves out what the file does; a listed hit has it filled.
                "metadata": {
                    "title": hit["title"],
                    "status": "proposed",
                    "priority": "medium",
                    **hit["fields"],
                },
            },
            hit["fields"].get("tags", []),
            said[name],  # the relations: a checker asks if there are any
        )
        for name, hit in found.items()
    }
