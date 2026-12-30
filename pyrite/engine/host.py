"""Above the line: plugins, and what each is handed for one call.

The engine never calls up (ADR-0058 decision 4), so a write with hooks is
three requests of it: ``entry.edit`` with ``dry_run`` says what the write
would leave, the hooks and validators judge that, and the write is made under
the hash the judgement was about. If the file moved in between, it is judged
again. A claim is an edit here, as it is in the services. The dry run is also
what refuses a write the caller may not make, before a hook hears of it.

A plugin is handed a ``Call``: the caller's session, narrowed to the verbs the
plugin declares (ADR-0060 decisions 2, 3 and 13). It holds no database, no
config and no KB path. It ends with the call: what a plugin keeps of it
answers nothing, so it cannot widen a later one.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from ..exceptions import ConflictError, DroppedHookRefusedError, SchemaViolationError
from ..models.core_types import entry_from_frontmatter
from .contract import Caller, Engine
from .session import Life, Session

logger = logging.getLogger(__name__)

_ATTEMPTS = 3
#: What a plugin may do when it does not say (``PyritePlugin.engine_verbs``).
DEFAULT_VERBS = frozenset({"read"})


class IndexPort:
    """The reads of one session, as an extension spells them (ADR-0056 section 6)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def query(
        self, text: str | None = None, where: Any = None, agg: str | None = None, **filters: Any
    ) -> dict[str, Any]:
        """Entries, or with ``agg`` an aggregate, over the KBs the caller reads."""
        if agg:
            return self._session.call("index.aggregate", agg=agg, text=text, where=where, **filters)
        return self._session.call("index.query", text=text, where=where, **filters)

    def every(self, where: Any = None, *, page: int = 500, **filters: Any) -> Iterable[dict]:
        """Every hit of a query, a page at a time."""
        offset = 0
        while True:
            answer = self.query(where=where, limit=page, offset=offset, **filters)
            yield from answer["hits"]
            offset += page
            if not answer["more"]:
                return

    def types_satisfying(self, *protocols: str, kb: str | None = None) -> set[str]:
        """The types that satisfy every one of ``protocols``, in the KBs the caller reads."""
        found: set[str] = set()
        for each in [{"name": kb}] if kb else self._session.call("kb.list")["kbs"]:
            types = self._session.call("kb.schema", kb=each["name"])["types"]
            found |= {n for n, t in types.items() if set(protocols) <= set(t["satisfies"])}
        return found


@dataclass(frozen=True)
class Call:
    """One call into a plugin: who, on what, and the handles for it. A context
    manager: its state commits if the call returns, and then both handles end."""

    session: Session
    acting: str | None = None
    kb: str = ""
    operation: str = ""
    state: Any = None
    facts: Mapping[str, Any] = field(default_factory=dict)

    def __enter__(self) -> Call:
        return self

    def __exit__(self, kind: Any, exc: Any, tb: Any) -> None:
        self.session.end()
        if self.state is not None:
            self.state.__exit__(kind, exc, tb)

    @property
    def index(self) -> IndexPort:
        return IndexPort(self.session)

    def get(self, key: str, default: Any = None) -> Any:
        """The keys today's hooks and validators read from their context.

        ``config`` and ``db`` are not among them: asking for one is an
        ``AttributeError`` here, where it was a way round the scope.
        """
        named = {
            "kb_name": self.kb,
            "user": self.acting or "",
            "operation": self.operation,
            **self.facts,
        }
        return named.get(key, default)

    def __getitem__(self, key: str) -> Any:
        if (value := self.get(key)) is None:
            raise KeyError(key)
        return value


class Host:
    """An engine, the plugins that sit on it, and their state."""

    def __init__(
        self,
        engine: Engine,
        plugins: Any = None,
        *,
        state: Mapping[str, Any] | None = None,
        change_set: str | None = None,
    ) -> None:
        """``plugins``: the registry. ``state``: each plugin's own tables, by name."""
        self.engine = engine
        self._plugins = plugins
        self._state = dict(state or {})
        self._change_set = change_set

    def session(self, caller: Caller) -> HostSession:
        return HostSession(self, caller)

    def call(
        self, caller: Caller, plugin: Any, *, kb: str = "", operation: str = "", **facts: Any
    ) -> Call:
        """What ``plugin`` is handed for one call by ``caller``: ``with`` it."""
        verbs = frozenset(getattr(plugin, "engine_verbs", DEFAULT_VERBS))
        session = self.session(caller).narrowed(verbs=verbs)
        state = self._state.get(plugin.name)
        if state is not None:
            writes = None if caller.grants is None else _holding(caller, "write")
            state = state.bound(caller.readable(), writes, change_set=self._change_set)
        return Call(session, caller.acting, kb, operation, state, facts)

    def tool(self, caller: Caller, plugin: Any, name: str, /, **arguments: Any) -> Any:
        """Run one plugin tool for ``caller``; its tables commit if it returns."""
        tool = plugin.get_mcp_tools("admin")[name]
        with self.call(caller, plugin, kb=arguments.get("kb_name") or "", operation=name) as call:
            return tool["handler"](call, **arguments)

    # -- hooks and validators ---------------------------------------------

    def judged(self, kind: str, *points: str) -> bool:
        """Whether a plugin has something to say about such a write. When none
        has, the write is the engine's alone: one request, and no dry run."""
        if self._plugins is None:
            return False
        saves = any(point.endswith("_save") for point in points)
        return bool(
            (saves and self._plugins.get_validators_for_kb(kind))
            or self._plugins.dropped_before_hooks_for_kb(kind).intersection(points)
            or any(
                self._plugins.conforming_hooks(plugin, point)
                for plugin in self._plugins.plugins_for_kb(kind)
                for point in points
            )
        )

    def run_hooks(
        self, point: str, entry: Any, caller: Caller, kb: str, kind: str, **facts: Any
    ) -> Any:
        """A ``before_`` hook may refuse by raising; an ``after_`` hook cannot
        undo a write that happened, so what it raises is logged (#379)."""
        if self._plugins is None:
            return entry
        before = point.startswith("before_")
        operation = facts.pop("operation")
        for plugin in self._plugins.plugins_for_kb(kind):
            for hook in self._plugins.conforming_hooks(plugin, point):
                call = self.call(caller, plugin, kb=kb, operation=operation, kb_type=kind, **facts)
                try:
                    with call:
                        entry = hook(entry, call) or entry
                except Exception:
                    if before:
                        raise
                    logger.warning("Hook %s of %s failed", point, plugin.name, exc_info=True)
        if before and point in self._plugins.dropped_before_hooks_for_kb(kind):
            raise DroppedHookRefusedError(
                f"A {point} hook for KB type '{kind}' was dropped when it was registered; "
                "the write cannot go on without what it enforces"
            )
        return entry

    def validate(self, entry: Any, kb: str, kind: str, operation: str) -> list[str]:
        """The plugins' validators: errors refuse, warnings are returned."""
        if self._plugins is None:
            return []
        facts = {"kb_name": kb, "kb_type": kind, "operation": operation}
        fields = {**entry.to_frontmatter(), "body": entry.body}
        items = self._plugins.run_validators(kind, entry.entry_type, fields, facts)
        errors = [i for i in items if i.get("severity") != "warning"]
        if errors:
            said = "; ".join(str(i.get("message") or i.get("rule")) for i in errors)
            raise SchemaViolationError(f"{entry.entry_type} '{entry.id}': {said}", errors=errors)
        return [str(i.get("message") or i.get("rule")) for i in items]


class HostSession(Session):
    """A session whose writes mean what the plugins say they mean."""

    __slots__ = ("__host", "__caller")

    def __init__(self, host: Host, caller: Caller, life: Life | None = None) -> None:
        super().__init__(host.engine, caller, life)
        self.__host = host
        self.__caller = caller

    def narrowed(
        self, *, kbs: Iterable[str] | None = None, verbs: Iterable[str] | None = None
    ) -> HostSession:
        held = self.__caller.narrowed(
            None if kbs is None else set(kbs),
            None if verbs is None else set(verbs),
            self.__host.engine.kb_names(),
        )
        return HostSession(self.__host, held, self._life)

    def call(
        self, op: str, params: Mapping[str, Any] | None = None, **named: Any
    ) -> dict[str, Any]:
        given = {**(params or {}), **named}
        steps: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "entry.create": self.__create,
            "entry.edit": partial(self.__edit, op),
            "entry.claim": partial(self.__edit, op),
            "entry.delete": self.__delete,
        }
        step = steps.get(op)
        if step is None:
            return super().call(op, given)
        self._admitted(op, given)
        return step(given)

    def __kind(self, kb: str) -> str:
        return str(super().call("kb.list", kb=kb)["kbs"][0]["type"])

    def __create(self, given: dict[str, Any]) -> dict[str, Any]:
        host, caller = self.__host, self.__caller
        kb, kind = given["kb"], self.__kind(given["kb"])
        if not host.judged(kind, "before_save", "after_save"):
            return super().call("entry.create", given)
        would = super().call("entry.create", {**given, "dry_run": True})
        entry = model(would["entry"])
        before = entry.to_frontmatter(), entry.body
        facts = {"operation": "create"}
        entry = host.run_hooks("before_save", entry, caller, kb, kind, **facts)
        # A hook may fill in what a create left out (`author_id`): what it
        # changed is added to the request, never the whole model.
        after, fields = entry.to_frontmatter(), dict(given.get("fields") or {})
        fields.update({k: v for k, v in after.items() if before[0].get(k) != v})
        given = {**given, "fields": fields}
        if entry.body != before[1]:
            given["body"] = entry.body
        warned = host.validate(entry, kb, kind, "create")
        done = super().call("entry.create", given)
        if not given.get("dry_run"):
            host.run_hooks("after_save", model(done["entry"]), caller, kb, kind, **facts)
        return {**done, "warnings": [*done["warnings"], *warned]}

    def __edit(self, op: str, given: dict[str, Any]) -> dict[str, Any]:
        host, caller = self.__host, self.__caller
        if not host.judged(self.__kind(given["kb"]), "before_save", "after_save"):
            return super().call(op, given)
        for attempt in range(_ATTEMPTS):
            would = super().call(op, {**given, "dry_run": True})
            if not would["changed"]:
                return would
            held = super().call("entry.get", kb=given["kb"], id=given["id"])["entry"]
            again = {**given, "if_hash": given.get("if_hash") or held["content_hash"]}
            if attempt or not given.get("if_hash"):
                # Judge what the hash names, not what was there a moment before.
                would = super().call(op, {**again, "dry_run": True})
            kb, kind = given["kb"], self.__kind(given["kb"])
            facts = {"operation": "update", "old_status": held["fields"].get("status")}
            entry = model(would["entry"])
            # Its return value is ignored: an update writes what was asked and
            # nothing else (ADR-0042 decision 4).
            host.run_hooks("before_save", entry, caller, kb, kind, **facts)
            warned = host.validate(model(would["entry"]), kb, kind, "update")
            if given.get("dry_run"):
                return {**would, "warnings": [*would["warnings"], *warned]}
            try:
                done = super().call(op, again)
            except ConflictError:
                if given.get("if_hash") or attempt == _ATTEMPTS - 1:
                    raise
                continue
            host.run_hooks("after_save", model(done["entry"]), caller, kb, kind, **facts)
            return {**done, "warnings": [*done["warnings"], *warned]}
        raise AssertionError("unreachable")

    def __delete(self, given: dict[str, Any]) -> dict[str, Any]:
        host, caller = self.__host, self.__caller
        judged = host.judged(self.__kind(given["kb"]), "before_delete", "after_delete")
        if given.get("dry_run") or not judged:
            return super().call("entry.delete", given)
        super().call("entry.delete", {**given, "dry_run": True})
        held = super().call("entry.get", kb=given["kb"], id=given["id"])["entry"]
        kb, kind, facts = given["kb"], self.__kind(given["kb"]), {"operation": "delete"}
        entry = host.run_hooks("before_delete", model(held), caller, kb, kind, **facts)
        done = super().call(
            "entry.delete", {**given, "if_hash": given.get("if_hash") or held["content_hash"]}
        )
        host.run_hooks("after_delete", entry, caller, kb, kind, **facts)
        return done


def model(record: Mapping[str, Any]) -> Any:
    """The typed entry a hook works on, built from a record alone."""
    front = {
        "id": record["id"],
        "type": record["type"],
        "title": record.get("title"),
        **record["fields"],
    }
    entry = entry_from_frontmatter(front, record.get("body") or "")
    entry.kb_name = record["kb"]
    return entry


def _holding(caller: Caller, verb: str) -> frozenset[str]:
    return frozenset(kb for kb, verbs in (caller.grants or {}).items() if verb in verbs)
