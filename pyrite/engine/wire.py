"""One JSON request in, one JSON answer out: the contract as another process sees it.

``{"op", "params", "caller"}`` is a request. ``{"ok": true, "result", "exit": 0}``
answers it, or ``{"ok": false, "exit"}`` with the one error envelope beside
them (docs/json-contracts.md). A conformance vector is such a request with its
expected answer, and an engine in another process is spoken to this way.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from ..exceptions import PyriteError, public_attribute, public_text, refusal_fields
from .contract import Caller, Engine
from .session import Session

logger = logging.getLogger(__name__)

#: Exit codes: 1 refused, 2 the request itself is wrong, 3 the engine failed.
_USAGE = {"INVALID_PARAMETER", "QUERY_CLAUSE", "QUERY_SYNTAX"}
_FAILED = {"STORAGE_ERROR", "PLUGIN_ERROR", "INTERNAL"}


def exit_code(error_code: str) -> int:
    if error_code in _USAGE:
        return 2
    return 3 if error_code in _FAILED else 1


def refusal(exc: PyriteError) -> dict[str, Any]:
    """``exc`` in the one error envelope."""
    body: dict[str, Any] = {
        "ok": False,
        "exit": exit_code(exc.error_code),
        "error": public_text(exc, log=logger),
        "error_code": exc.error_code,
        "retryable": bool(getattr(exc, "retryable", False)),
        **refusal_fields(exc),
    }
    if suggestion := public_attribute(exc, "suggestion"):
        body["suggestion"] = suggestion
    return body


def answer(engine: Engine, request: Mapping[str, Any]) -> dict[str, Any]:
    try:
        caller = Caller.from_json(request.get("caller"))
        result = Session(engine, caller).call(str(request.get("op")), request.get("params") or {})
    except PyriteError as exc:
        return refusal(exc)
    # The rule that keeps an engine replaceable: what crosses is JSON.
    return {"ok": True, "result": json.loads(json.dumps(result)), "exit": 0}
