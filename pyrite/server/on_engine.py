"""Pyrite's server on the engine interface: one engine, a session per call.

Opt-in with ``PYRITE_ENGINE`` (``pyrite/engine/surface.py``). Spike.
"""

from __future__ import annotations

from inspect import signature
from typing import Any

from ..engine.contract import Caller
from ..engine.surface import absent, engine_over
from ..services.acting import is_local_process
from ..services.kb_resolver import resolve_kb
from ..services.on_engine import ServiceOnEngine


class ServiceForEach:
    """A server says who may read what on each call, with ``readable_kbs=`` or
    ``kb_names=``. Here that becomes the call's session, so the engine decides
    (ADR-0059) and a method that ignores the argument leaks nothing. ``None`` is
    a caller who may read all; a call that says neither is a fault of the
    server's, never one of those."""

    def __init__(self, engine: Any, config: Any):
        self.config, self.engine = config, engine

    @classmethod
    def over(cls, service: Any) -> ServiceForEach:
        return cls(engine_over(service), service.config)

    def resolve_kb(self, name: object, *, readable_kbs: Any, **asked: Any) -> Any:
        """Which KB a name means is the surface's own question, of its config."""
        return resolve_kb(self.config, name, readable_kbs=readable_kbs, db=None, **asked)

    def require_kb(self, name: str, **asked: Any) -> Any:
        """The configuration of a KB the server has resolved: the same question."""
        return self.config.require_kb(name, **asked)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        if not callable(getattr(ServiceOnEngine, name, None)):
            raise absent(f"svc.{name}")

        def call(*args: Any, **named: Any) -> Any:
            # A listing and a search call the same set `kb_names`.
            sets = {k: named.pop(k) for k in ("readable_kbs", "kb_names") if k in named}
            if not sets:
                raise TypeError(f"`{name}` was asked without saying who may read what")
            method = getattr(self.within(*sets.values()), name)
            if "readable_kbs" in sets and "readable_kbs" in signature(method).parameters:
                named["readable_kbs"] = sets["readable_kbs"]  # it must be told
            return method(*args, **named)

        return call

    def within(self, *sets: Any, writes: str | None = None) -> ServiceOnEngine:
        """The service of a caller who may read what every one of ``sets`` has,
        and write the KB that the server has admitted this write to."""
        said = [s for s in sets if s is not None]
        if not all(isinstance(s, set | frozenset | list | tuple) for s in said):
            raise TypeError("what a caller may read is a set of KB names, or None for all")
        readable = set.intersection(*map(set, said)) if said else None
        grants = None if readable is None else {kb: frozenset(["read"]) for kb in readable}
        if grants and writes in grants:
            grants[writes] |= {"write"}
        who = Caller(reach="local" if is_local_process() else "network", grants=grants)
        return ServiceOnEngine(self.engine, self.config, who)
