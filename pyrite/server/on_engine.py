"""Pyrite's server on the engine interface: one engine, a session per call.

Opt-in with ``PYRITE_ENGINE`` (``pyrite/engine/surface.py``). Spike.
"""

from __future__ import annotations

from typing import Any

from ..engine.contract import Caller
from ..engine.surface import absent, engine_over
from ..services.acting import is_local_process
from ..services.kb_resolver import resolve_kb
from ..services.on_engine import ServiceOnEngine


class ServiceForEach:
    """A server says who may read what on each call, with ``readable_kbs=`` or
    ``kb_names=``. Here that becomes the call's session, so the engine decides
    (ADR-0059) and a method that ignores the argument leaks nothing."""

    def __init__(self, engine: Any, config: Any):
        self.config, self.engine = config, engine

    @classmethod
    def over(cls, service: Any) -> ServiceForEach:
        return cls(engine_over(service), service.config)

    def resolve_kb(self, name: object, **asked: Any) -> Any:
        """Which KB a name means is the surface's own question, of its config."""
        return resolve_kb(self.config, name, db=None, **asked)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        if not callable(getattr(ServiceOnEngine, name, None)):
            raise absent(f"svc.{name}")

        def call(*args: Any, **named: Any) -> Any:
            # A listing and a search call the same set `kb_names`.
            sets = [named.pop("readable_kbs", None), named.pop("kb_names", None)]
            held = [set(s) for s in sets if isinstance(s, set | frozenset | list | tuple)]
            grants = None
            if held:
                grants = {kb: frozenset(["read"]) for kb in set.intersection(*held)}
            who = Caller(reach="local" if is_local_process() else "network", grants=grants)
            return getattr(ServiceOnEngine(self.engine, self.config, who), name)(*args, **named)

        return call
