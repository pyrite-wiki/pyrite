"""The engine contract, as data: what may be asked, by whom, and what comes back.

An engine implements ``Engine``. Everything above the line holds a ``Session``
(``session.py``) and nothing else. Requests and results are JSON values
(ADR-0058 decision 2), so an engine may live in another process, and a
conformance vector is one request with its expected answer.

Operations are named by ADR-0058's ports (entry, index, meta), plus the one
that ADR left out: ``kb``, because no caller can use an index without knowing
which KBs, types and slots it has. There is no lock port: a write locks,
checks, splices, publishes and indexes as one operation (SPIKE.md S1).

An edit or a claim that changed the file says in ``locked`` whether it held a
lock. Without one the file is still compared with what was read before it is
replaced, but those are two steps: of two writers in the same instant both can
be told that they wrote, and one write is lost. Pyrite's own engine takes no
lock in a KB outside a git work tree, so an ``if_hash`` there is that good and
no better, and a claim has one winner only among processes that share an index.
A lock binds those who take it: an editor, or another engine, does not.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..exceptions import ConflictError, InvalidParameterError, PyriteError

VERSION = "0"

#: What a caller may do to a KB (ADR-0059 decision 3).
VERBS = ("read", "write", "claim", "meta-append", "admin")
#: Where a caller is: on this machine as its user, or anywhere else.
REACHES = ("local", "network")
#: What an edit may be (ADR-0042). All but ``body`` name a field.
EDITS = ("set", "append", "remove", "unset", "body")

#: How deep a request's values may nest, and the largest count in one. Past
#: them an engine would fail with a fault of its own.
MAX_DEPTH = 64
MAX_COUNT = 2**31 - 1
#: Bytes of a new id. It names a file, whose name may have 255.
MAX_ID = 200


@dataclass(frozen=True)
class Param:
    kind: str  # "text" | "int" | "bool" | "map" | "edits" | "texts" | "clauses"
    required: bool = False
    default: Any = None
    choices: tuple[str, ...] = ()
    doc: str = ""
    #: The least an "int" may be, and the most bytes of a "text".
    least: int = 0
    most: int | None = None


@dataclass(frozen=True)
class Operation:
    name: str
    verb: str
    #: ``one``: names one KB in ``kb``. ``many``: spans the caller's KBs unless
    #: ``kb`` names one or some.
    kb: str
    params: Mapping[str, Param]
    #: Keys an answer always has.
    result: tuple[str, ...]
    doc: str = ""
    #: The verb when a parameter changes what the operation is.
    verb_when: Mapping[str, str] = field(default_factory=dict)

    @property
    def port(self) -> str:
        return self.name.split(".")[0]


_ID = Param("text", required=True, doc="the entry's id")
_HASH = Param("text", doc="refuse with CONFLICT unless the file's content_hash is this")
_DRY = Param("bool", default=False, doc="answer what the write would leave; write nothing")
_FILTERS: dict[str, Param] = {
    "types": Param("texts", doc="keep these types"),
    "exclude_types": Param("texts"),
    "tags": Param("texts", doc="keep entries with every one of these tags"),
    "where": Param("clauses", doc="ADR-0056 clauses: text, a list, or clause objects"),
    "archived": Param("bool", default=False, doc="count archived entries too"),
}
_TEXT: dict[str, Param] = {
    "text": Param("text", doc="full-text search; absent: a listing"),
    "mode": Param("text", default="keyword", choices=("keyword", "semantic", "hybrid")),
}


def _ops(*operations: Operation) -> dict[str, Operation]:
    return {op.name: op for op in operations}


OPERATIONS: dict[str, Operation] = _ops(
    Operation("kb.list", "read", "many", {}, ("kbs",), "the KBs the caller may read"),
    Operation(
        "kb.schema",
        "read",
        "one",
        {},
        ("types", "relations"),
        "each type's fields, slots and the protocols it satisfies",
    ),
    Operation(
        "entry.get",
        "read",
        "one",
        {"id": _ID, "links": Param("bool", default=False)},
        ("entry",),
        "one entry, read from its file as it is now",
    ),
    Operation(
        "entry.scan",
        "read",
        "one",
        {
            "after": Param("text", doc="the last path of the page before"),
            "limit": Param("int", default=500, least=1),
        },
        ("entries", "unreadable", "next"),
        "every entry file in path order, a page at a time; a file that cannot be read is named",
    ),
    Operation(
        "entry.create",
        "write",
        "one",
        {
            "type": Param("text", required=True),
            "id": Param("text", most=MAX_ID),
            "fields": Param("map", required=True, doc="frontmatter, `title` among it"),
            "body": Param("text", default=""),
            "dry_run": _DRY,
        },
        ("entry", "changed", "warnings"),
    ),
    Operation(
        "entry.edit",
        "write",
        "one",
        {
            "id": _ID,
            "ops": Param(
                "edits",
                required=True,
                doc='{"op": "set"|"append"|"remove"|"unset", "field", "value"}, or '
                '{"op": "body", "value"}: applied in order to the file\'s own bytes',
            ),
            "if_hash": _HASH,
            "dry_run": _DRY,
        },
        ("entry", "changed", "warnings"),
        "values change; no byte the caller did not ask for does (ADR-0042)",
    ),
    Operation(
        "entry.delete",
        "write",
        "one",
        {"id": _ID, "if_hash": _HASH, "dry_run": _DRY},
        ("id", "changed", "warnings"),
    ),
    Operation(
        "entry.rename",
        "write",
        "one",
        {"id": _ID, "to": Param("text", required=True, most=MAX_ID)},
        ("id", "changed", "warnings"),
        "give the entry a new id and follow it in the links that name it",
    ),
    Operation(
        "entry.claim",
        "claim",
        "one",
        {
            "id": _ID,
            "holder": Param("text", required=True),
            "from_status": Param("text", required=True),
            "to_status": Param("text", required=True),
            "if_hash": _HASH,
            "dry_run": _DRY,
        },
        ("entry", "changed", "warnings"),
        "compare and set the holder; CONFLICT when someone else holds it, or the file's status "
        "is another one (no status is `open`); what the holder has already is no change",
    ),
    Operation(
        "index.query",
        "read",
        "many",
        {
            **_TEXT,
            **_FILTERS,
            "sort": Param(
                "text", choices=("title", "type", "created", "updated", "importance", "date")
            ),
            "order": Param("text", default="desc", choices=("asc", "desc")),
            "limit": Param("int", default=50),
            "offset": Param("int", default=0),
            "include": Param("texts", choices=("fields", "body", "snippet", "native")),
        },
        ("hits", "total", "more", "notes"),
    ),
    Operation(
        "index.aggregate",
        "read",
        "many",
        {"agg": Param("text", required=True), **_TEXT, **_FILTERS},
        ("fn", "path", "by", "groups", "truncated", "notes"),
    ),
    Operation(
        "index.links",
        "read",
        "one",
        {
            "id": _ID,
            "direction": Param("text", default="both", choices=("in", "out", "both")),
            "origin": Param("text", default="wikilink", choices=("wikilink", "all")),
        },
        ("out", "in"),
    ),
    Operation("index.tags", "read", "many", {"limit": Param("int", default=100)}, ("tags",)),
    Operation(
        "index.sync",
        "read",
        "many",
        {},
        ("added", "updated", "removed"),
        "bring the derived index up to the files",
    ),
    Operation(
        "index.health", "read", "many", {}, ("ok", "unreadable", "stale"), "what the index lacks"
    ),
    Operation(
        "meta.read",
        "read",
        "one",
        {"id": _ID},
        ("records", "meta"),
        "the entry's ledger and the meta rebuilt from it",
    ),
    Operation(
        "meta.append",
        "meta-append",
        "one",
        {"id": _ID, "record": Param("map", required=True)},
        ("record", "warnings"),
    ),
)


@dataclass(frozen=True)
class Caller:
    """Who asks, already resolved (ADR-0059 decision 1). Only the access policy
    and the operator's own process build one."""

    acting: str | None = None
    reach: str = "network"
    #: Per KB, the verbs held. None: every verb on every KB.
    grants: Mapping[str, frozenset[str]] | None = field(default_factory=dict)

    @classmethod
    def operator(cls) -> Caller:
        return cls(acting=None, reach="local", grants=None)

    def may(self, verb: str, kb: str) -> bool:
        return self.grants is None or verb in self.grants.get(kb, ())

    def readable(self) -> frozenset[str] | None:
        """The KBs this caller reads; None: all."""
        if self.grants is None:
            return None
        return frozenset(kb for kb, verbs in self.grants.items() if "read" in verbs)

    def narrowed(self, kbs: Any, verbs: Any, every_kb: Any) -> Caller:
        """At most ``verbs`` on at most ``kbs``: never more than this caller has."""
        held = self.grants
        if held is None:
            held = {kb: frozenset(VERBS) for kb in every_kb}
        kept = {
            kb: frozenset(v if verbs is None else v & frozenset(verbs))
            for kb, v in held.items()
            if kbs is None or kb in kbs
        }
        return Caller(self.acting, self.reach, kept)

    def to_json(self) -> dict[str, Any]:
        grants = None if self.grants is None else {k: sorted(v) for k, v in self.grants.items()}
        return {"acting": self.acting, "reach": self.reach, "grants": grants}

    @classmethod
    def from_json(cls, data: Mapping[str, Any] | None) -> Caller:
        # A request with no caller is a bug in the surface that built it. Read
        # as the operator, it would be the widest hole there is.
        if data is None or "grants" not in data:
            raise InvalidParameterError("A request names its `caller`, with its `grants`")
        if other := sorted(map(str, set(data) - {"acting", "reach", "grants"})):
            raise InvalidParameterError(f"A `caller` has no `{other[0]}`")
        acting, grants, reach = data.get("acting"), data["grants"], data.get("reach", "network")
        if not isinstance(acting, str | None) or _not_json(acting):
            raise InvalidParameterError("`acting` is text, or null for nobody in particular")
        if reach not in REACHES:
            raise InvalidParameterError(f"`reach` is one of {', '.join(REACHES)}")
        if grants is None:
            return cls(acting, reach, None)
        # A verb nobody has heard of, or `"read"` for `["read"]`, would grant
        # nothing and say nothing.
        if not isinstance(grants, dict) or not all(
            isinstance(verbs, list) and set(map(str, verbs)) <= set(VERBS)
            for verbs in grants.values()
        ):
            raise InvalidParameterError(
                f"`grants` is null, or verbs by KB: {{kb: [some of {', '.join(VERBS)}]}}"
            )
        return cls(acting, reach, {k: frozenset(v) for k, v in grants.items()})


class Engine(Protocol):
    """What an implementation gives. ``Session`` has checked the parameters,
    the caller and the KB before either method is called."""

    name: str

    def kb_names(self) -> list[str]: ...

    def supports(self) -> Mapping[str, str]:
        """``{operation: ""}``, or a reason where it is offered with a limit.
        An operation that is absent is not offered."""
        ...

    def fault(self, kb: str) -> PyriteError | None:
        """Why the KB's ``kb.yaml`` cannot be read now, if it cannot. ``kb.list``
        still lists such a KB and ``index.health`` names the file; the session
        asks nothing else of it, and what spans every KB says so in ``notes``."""
        ...

    def execute(self, op: str, params: dict[str, Any], caller: Caller) -> dict[str, Any]: ...

    def close(self) -> None: ...


_KINDS: dict[str, tuple[type, ...]] = {
    "text": (str,),
    "int": (int,),
    "bool": (bool,),
    "map": (dict,),
    "edits": (list,),
    "texts": (list, str),
    "clauses": (str, dict, list),
}


def _not_json(value: Any, room: int = MAX_DEPTH) -> str | None:
    """What ``value`` holds that no JSON text in UTF-8 can carry, or no engine
    can take. Python's own reader lets each of these through."""
    if isinstance(value, str) and not value.isascii():
        try:
            value.encode()
        except UnicodeEncodeError:
            return "text that is not Unicode (half of a surrogate pair)"
    if isinstance(value, float) and not math.isfinite(value):
        return f"{value}, and JSON has no such number"
    if isinstance(value, dict | list):
        if not room:
            return f"values nested more than {MAX_DEPTH} deep"
        items = [*value, *value.values()] if isinstance(value, dict) else value
        return next(filter(None, (_not_json(item, room - 1) for item in items)), None)
    return None


def config_fault(config: Any) -> PyriteError | None:
    """``Engine.fault`` from a ``KBConfig``, which reads the file when it changes."""
    try:
        config.kb_schema  # noqa: B018
    except PyriteError as exc:
        return exc
    return None


def claims(p: Mapping[str, Any], fields: Mapping[str, Any], text_hash: str) -> bool:
    """Whether the claim ``p`` changes a file with these fields. It refuses by
    raising: who holds an entry, and its status, are the file's to say, for a
    type that declares neither too. Any further rule is above the line."""
    name, status = p["id"], fields.get("status")
    status = "open" if status in (None, "") else str(status)
    holder = str(fields.get("assignee") or "")
    if p["if_hash"] not in (None, text_hash):
        raise ConflictError(f"'{name}' changed: its content_hash is not the one given")
    if holder not in ("", p["holder"]):
        raise ConflictError(f"'{name}' is held by '{holder}'")
    if holder and status == p["to_status"]:
        return False
    if status != p["from_status"]:
        raise ConflictError(f"'{name}' is '{status}', not '{p['from_status']}'")
    return True


def _edit_fault(edit: Any) -> str | None:
    if not isinstance(edit, dict) or edit.get("op") not in EDITS:
        return f"an edit is an object whose `op` is one of {', '.join(EDITS)}"
    op = edit["op"]
    takes = {"op", *(["field"] if op != "body" else []), *(["value"] if op != "unset" else [])}
    if op != "body" and not (isinstance(edit.get("field"), str) and edit["field"]):
        return f"the edit `{op}` needs `field`"
    if op != "unset" and "value" not in edit:
        return f"the edit `{op}` needs `value`"
    if other := sorted(map(str, set(edit) - takes)):
        return f"the edit `{op}` takes no `{other[0]}`"
    if op == "body" and not isinstance(edit["value"], str):
        return f"the `value` of `body` is text, not {type(edit['value']).__name__}"
    return None


def checked(operation: Operation, params: Mapping[str, Any]) -> dict[str, Any]:
    """``params`` with defaults filled, or INVALID_PARAMETER naming the first
    that is unknown, missing or the wrong shape. A misspelled ``if_hash`` must
    never become a write without its guard."""
    known = {"kb", *operation.params}
    for name, value in params.items():
        if name not in known:
            raise InvalidParameterError(
                f"`{operation.name}` has no parameter `{name}`; it takes {', '.join(sorted(known))}"
            )
        if why := _not_json(value):
            raise InvalidParameterError(f"`{name}` of `{operation.name}` holds {why}")
    out: dict[str, Any] = {}
    if (kb := params.get("kb")) is not None:
        if operation.kb == "many" and not (
            isinstance(kb, str) or (isinstance(kb, list) and all(isinstance(k, str) for k in kb))
        ):
            raise InvalidParameterError(f"`kb` of `{operation.name}` is a KB's name, or a list")
        out["kb"] = kb
    for name, param in operation.params.items():
        value = params.get(name)
        blank = param.required and isinstance(value, str) and not value.strip()
        if value is None or blank:
            if param.required:
                raise InvalidParameterError(f"`{operation.name}` needs `{name}`")
            out[name] = param.default
            continue
        kinds = _KINDS.get(param.kind)
        if kinds and (not isinstance(value, kinds) or (param.kind == "int" and value is True)):
            raise InvalidParameterError(
                f"`{name}` of `{operation.name}` must be {param.kind}, not {type(value).__name__}"
            )
        if param.kind == "texts":
            value = [value] if isinstance(value, str) else value
            if not all(isinstance(v, str) for v in value):
                raise InvalidParameterError(f"`{name}` of `{operation.name}` must hold text")
        if param.kind == "edits" and (why := next(filter(None, map(_edit_fault, value)), None)):
            raise InvalidParameterError(f"`{name}` of `{operation.name}`: {why}")
        if param.kind == "int" and not param.least <= value <= MAX_COUNT:
            raise InvalidParameterError(
                f"`{name}` of `{operation.name}` must be from {param.least} to {MAX_COUNT}"
            )
        if param.most is not None and len(value.encode()) > param.most:
            raise InvalidParameterError(
                f"`{name}` of `{operation.name}` is longer than {param.most} bytes"
            )
        if name == "fields" and param.kind == "map":
            if own := sorted({"id", "type", "entry_type", "body"} & set(value)):
                raise InvalidParameterError(
                    f"`{own[0]}` is no field of `{operation.name}`: give it as its own parameter"
                )
        if param.choices and not set(value if isinstance(value, list) else [value]) <= set(
            param.choices
        ):
            raise InvalidParameterError(
                f"`{name}` of `{operation.name}` must be one of {', '.join(param.choices)}"
            )
        out[name] = value
    return out
