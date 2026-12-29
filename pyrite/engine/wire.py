"""One JSON request in, one JSON answer out: the contract as another process sees it.

``{"op", "params", "caller"}`` is a request. ``{"ok": true, "result", "exit": 0}``
answers it, or ``{"ok": false, "exit"}`` with the one error envelope beside
them (docs/json-contracts.md). A conformance vector is such a request with its
expected answer, and an engine in another process is spoken to this way.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ..exceptions import (
    InvalidParameterError,
    PyriteError,
    json_safe_value,
    public_attribute,
    public_text,
    refusal_fields,
)
from .contract import Caller, Engine
from .session import Session

logger = logging.getLogger(__name__)


def exit_code(error_code: str) -> int:
    """ADR-0046's codes: 2 for a request that is not one, 1 for every other
    refusal, an engine's own fault included. 3 is "partial", which one
    operation never is; the error code and ``retryable`` say the rest."""
    return 2 if error_code == "INVALID_PARAMETER" else 1


def refusal(exc: Exception) -> dict[str, Any]:
    """``exc`` in the one error envelope."""
    code = getattr(exc, "error_code", "INTERNAL_ERROR")
    body: dict[str, Any] = {
        "ok": False,
        "exit": exit_code(code),
        "error": public_text(exc, log=logger),
        "error_code": code,
        "retryable": bool(getattr(exc, "retryable", False)),
        **json_safe_value(refusal_fields(exc)),
    }
    if suggestion := public_attribute(exc, "suggestion"):
        body["suggestion"] = suggestion
    return body


def answer(engine: Engine, request: Any) -> dict[str, Any]:
    try:
        if not isinstance(request, dict):
            raise InvalidParameterError("A request is one JSON object")
        # A guard put one level too high would be a write without its guard.
        if other := sorted(map(str, set(request) - {"op", "params", "caller"})):
            raise InvalidParameterError(
                f"A request has no `{other[0]}`: it is `op`, `params` and `caller`, and what an "
                "operation takes is in `params`"
            )
        params, caller = request.get("params"), request.get("caller")
        for name, value in (("params", params), ("caller", caller)):
            if value is not None and not isinstance(value, dict):
                raise InvalidParameterError(f"`{name}` is a JSON object")
        held = Caller.from_json(caller)
        result = Session(engine, held).call(str(request.get("op")), params or {})
        # The rule that keeps an engine replaceable: what crosses is JSON. A
        # file may hold a number that JSON has not: it leaves as text.
        crossed = json.loads(json.dumps(result), parse_constant=lambda c: str(float(c)))
        return {"ok": True, "result": crossed, "exit": 0}
    except Exception as exc:
        # A fault of the engine's own is one failed request, not the end of the
        # process and of every request after it.
        if not isinstance(exc, PyriteError):
            logger.error("The engine failed", exc_info=exc)
        return refusal(exc)
