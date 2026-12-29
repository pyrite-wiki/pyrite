"""``where`` and ``agg`` on the REST routes (ADR-0056 section 5)."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from .schemas import AggregateResponse

WHERE_HELP = (
    "Keep entries that match a clause, such as `status = open`, "
    "`temporal.overlaps(2024-01, 2024-04)` or `quantifiable.value >= 10000`. Join clauses "
    "with `and`, or repeat the parameter. A clause that cannot be read answers 422 with "
    "code QUERY_CLAUSE."
)
AGG_HELP = (
    "Answer one aggregate over the matching entries instead of the rows: "
    "`count(*) by status`, `sum(quantifiable.value) by temporal.year`. The answer is then "
    "`{fn, path, by, groups, truncated, warnings?}`, each group `{key, count, value}` with "
    "`unit` and `kind` for an amount."
)


def aggregate_response(request: Request, answer: dict[str, Any], notes: list[str]) -> Any:
    """``answer`` in the format the client asked for. A response of its own: the
    routes keep the one schema they declare for their rows, which generated
    clients have as a type; AGG_HELP says what this one holds."""
    from .api import negotiate_response

    payload = {**answer, "warnings": notes} if notes else answer
    return negotiate_response(request, payload) or JSONResponse(
        AggregateResponse(**payload).model_dump(mode="json")
    )
