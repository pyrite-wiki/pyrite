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
    public_attribute,
    public_text,
    refusal_fields,
)
from .contract import Caller, Engine
from .session import Session

logger = logging.getLogger(__name__)

#: Exit codes: 1 refused, 2 the request itself is wrong, 3 the engine failed.
_USAGE = {"INVALID_PARAMETER", "QUERY_CLAUSE", "QUERY_SYNTAX"}
_FAILED = {"STORAGE_ERROR", "PLUGIN_ERROR", "INTERNAL_ERROR"}


def exit_code(error_code: str) -> int:
    if error_code in _USAGE:
        return 2
    return 3 if error_code in _FAILED else 1


def refusal(exc: Exception) -> dict[str, Any]:
    """``exc`` in the one error envelope."""
    code = getattr(exc, "error_code", "INTERNAL_ERROR")
    body: dict[str, Any] = {
        "ok": False,
        "exit": exit_code(code),
        "error": public_text(exc, log=logger),
        "error_code": code,
        "retryable": bool(getattr(exc, "retryable", False)),
        **refusal_fields(exc),
    }
    if suggestion := public_attribute(exc, "suggestion"):
        body["suggestion"] = suggestion
    return body


def answer(engine: Engine, request: Any) -> dict[str, Any]:
    try:
        if not isinstance(request, dict):
            raise InvalidParameterError("A request is a JSON object")
        params, caller = request.get("params"), request.get("caller")
        for name, value in (("params", params), ("caller", caller)):
            if value is not None and not isinstance(value, dict):
                raise InvalidParameterError(f"`{name}` is a JSON object")
        held = Caller.from_json(caller)
        result = Session(engine, held).call(str(request.get("op")), params or {})
        # The rule that keeps an engine replaceable: what crosses is JSON.
        return {"ok": True, "result": json.loads(json.dumps(result)), "exit": 0}
    except Exception as exc:
        # A fault of the engine's own is one failed request, not the end of the
        # process and of every request after it.
        if not isinstance(exc, PyriteError):
            logger.error("The engine failed", exc_info=exc)
        return refusal(exc)
