"""The engine line: a contract as data, a session per caller, engines behind it.

    engine = NativeEngine(config, db)
    session = Session(engine, Caller.operator())
    session.call("index.query", where="temporal.overlaps(2024-01, 2024-04)", kb="deals")

Nothing above this package needs ``pyrite.storage`` (ADR-0058).
"""

from .contract import OPERATIONS, VERBS, Caller, Engine, Operation, Param
from .session import Session

__all__ = [
    "OPERATIONS",
    "VERBS",
    "Caller",
    "Engine",
    "Operation",
    "Param",
    "Session",
]
