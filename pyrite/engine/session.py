"""The only handle above the engine line: one caller, one table, one check.

``Session.call`` is where authorization happens for every operation on either
engine (ADR-0059 decision 3), before the engine is asked. A KB the caller may
not read and a KB that does not exist take the same path to the same answer,
so neither the words nor the timing of a lookup tells them apart.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ..exceptions import (
    EngineUnsupportedError,
    Forbidden,
    InvalidParameterError,
    KBNotFoundError,
    PyriteError,
)
from .contract import OPERATIONS, Caller, Engine, Operation, checked

#: What is asked of a KB whose ``kb.yaml`` cannot be read, too.
_TELLS_OF_FAULTS = ("kb.list", "index.health")


class Life:
    """How long a session lasts, shared with every session narrowed from it."""

    __slots__ = ("over",)

    def __init__(self) -> None:
        self.over = False


class Session:
    """``engine`` as ``caller`` may use it. It can be narrowed, never widened."""

    __slots__ = ("__caller", "__engine", "_life")

    def __init__(self, engine: Engine, caller: Caller, life: Life | None = None) -> None:
        self.__engine = engine
        self.__caller = caller
        self._life = life or Life()

    def end(self) -> None:
        """Refuse whatever is asked of this session, and of those narrowed from it, from now on."""
        self._life.over = True

    @property
    def engine_name(self) -> str:
        return self.__engine.name

    def offers(self, op: str) -> bool:
        return op in self.__engine.supports()

    def limits(self) -> dict[str, str]:
        """Operations this engine lacks or offers with a limit, with the reason."""
        offered = self.__engine.supports()
        return {
            op: offered.get(op, "not offered") for op in OPERATIONS if offered.get(op, "none") != ""
        }

    def may(self, verb: str, kb: str) -> bool:
        if self._life.over:
            return False
        return kb in self.__engine.kb_names() and self.__caller.may(verb, kb)

    def narrowed(
        self, *, kbs: Iterable[str] | None = None, verbs: Iterable[str] | None = None
    ) -> Session:
        """A session with at most these verbs on at most these KBs."""
        held = self.__caller.narrowed(
            None if kbs is None else set(kbs),
            None if verbs is None else set(verbs),
            self.__engine.kb_names(),
        )
        return Session(self.__engine, held, self._life)

    def call(
        self, op: str, params: Mapping[str, Any] | None = None, **named: Any
    ) -> dict[str, Any]:
        given, faults = self._admitted(op, {**(params or {}), **named})
        if not faults:
            return self.__engine.execute(op, given, self.__caller)
        # One KB's broken file does not stop a read of the others; it is said.
        given["kb"] = [kb for kb in given["kb"] if kb not in faults]
        answer = self.__engine.execute(op, given, self.__caller)
        notes = [f"KB '{kb}' is left out: its kb.yaml cannot be read" for kb in faults]
        return {**answer, "notes": [*answer.get("notes", ()), *notes]}

    def _admitted(
        self, op: str, params: Mapping[str, Any]
    ) -> tuple[dict[str, Any], dict[str, PyriteError]]:
        """The request as the engine gets it, or the refusal this caller gets
        before the engine is asked; and the KBs to leave out of it, with why."""
        if self._life.over:
            raise Forbidden("This session ended with the call it was made for")
        operation = OPERATIONS.get(op)
        if operation is None:
            raise InvalidParameterError(
                f"No engine operation `{op}`; there is {', '.join(sorted(OPERATIONS))}"
            )
        given = checked(operation, params)
        named = given.get("kb")
        given["kb"] = self.__kbs(operation, named)
        if op not in self.__engine.supports():
            raise EngineUnsupportedError(f"The {self.__engine.name} engine does not offer `{op}`")
        if op in _TELLS_OF_FAULTS:
            return given, {}
        asked = [given["kb"]] if operation.kb == "one" else given["kb"]
        faults = {kb: fault for kb in asked if (fault := self.__engine.fault(kb)) is not None}
        if faults and (named is not None or len(faults) == len(asked)):
            raise next(iter(faults.values()))
        return given, faults

    def __kbs(self, operation: Operation, named: Any) -> Any:
        """The KB, or for a spanning operation the list of KBs, the call covers."""
        there = self.__engine.kb_names()
        caller = self.__caller
        if operation.kb == "one":
            if not isinstance(named, str) or not named.strip():
                raise InvalidParameterError(f"`{operation.name}` needs `kb`, one KB's name")
            self.__require(named, there)
            if not caller.may(operation.verb, named):
                raise Forbidden(f"`{operation.name}` needs `{operation.verb}` on KB '{named}'")
            return named
        if named is None:
            return [kb for kb in there if caller.may("read", kb)]
        names = [named] if isinstance(named, str) else list(named)
        for name in names:
            self.__require(name, there)
        return names

    def __require(self, name: Any, there: list[str]) -> None:
        if name not in there or not self.__caller.may("read", name):
            raise KBNotFoundError(f"KB not found: {name}")
