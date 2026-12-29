"""The only handle above the engine line: one caller, one table, one check.

``Session.call`` is where authorization happens for every operation on either
engine (ADR-0059 decision 3), before the engine is asked. A KB the caller may
not read and a KB that does not exist take the same path to the same answer,
so neither the words nor the timing of a lookup tells them apart.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ..exceptions import EngineUnsupportedError, Forbidden, InvalidParameterError, KBNotFoundError
from .contract import OPERATIONS, Caller, Engine, Operation, checked


class Session:
    """``engine`` as ``caller`` may use it. It can be narrowed, never widened."""

    __slots__ = ("__engine", "__caller")

    def __init__(self, engine: Engine, caller: Caller) -> None:
        self.__engine = engine
        self.__caller = caller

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
        return Session(self.__engine, held)

    def call(
        self, op: str, params: Mapping[str, Any] | None = None, **named: Any
    ) -> dict[str, Any]:
        operation = OPERATIONS.get(op)
        if operation is None:
            raise InvalidParameterError(
                f"No engine operation `{op}`; there is {', '.join(sorted(OPERATIONS))}"
            )
        given = checked(operation, {**(params or {}), **named})
        given["kb"] = self.__kbs(operation, given.get("kb"))
        if op not in self.__engine.supports():
            raise EngineUnsupportedError(f"The {self.__engine.name} engine does not offer `{op}`")
        return self.__engine.execute(op, given, self.__caller)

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
