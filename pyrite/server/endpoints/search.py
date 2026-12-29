"""Search endpoint."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ...arguments import SEARCH_LIMIT, SEARCH_OFFSET
from ...exceptions import ValidationError, public_text
from ...services.access_policy import KB, Action, ReadScope
from ...services.kb_service import KBService
from ...services.read_shaping import parse_fields_param, project_fields
from ...services.search_service import SearchService, _validate_search_mode
from ..api import (
    get_kb_service,
    get_search_service,
    limiter,
    negotiate_response,
)
from ..arguments import query_bounds
from ..authz import authorize
from ..clauses import AGG_HELP, WHERE_HELP, aggregate_response
from ..errors import error_response
from ..schemas import AggregateResponse, SearchResponse, SearchResult

router = APIRouter(tags=["Search"])


# ``response_model_exclude_none``: the happy path must not serialise
# ``"warnings": null``. One convention across every surface — MCP omits the key,
# the CLI prints nothing, REST omits it — so a caller can test ``"warnings" in
# response`` and get the right answer. See ``SearchService.search``'s docstring
# for what a search response owes its caller (#56). The web client already
# declares the nullable result fields optional (web/src/lib/api/types.ts), so
# omitting them rather than nulling them matches the contract it was written to.
@router.get(
    "/search",
    response_model=SearchResponse | AggregateResponse,
    response_model_exclude_none=True,
)
@limiter.limit("100/minute")
def search(
    request: Request,
    q: str = Query(..., min_length=1, description="Search query"),
    kb: str | None = Query(None, description="Limit to specific KB"),
    type: str | None = Query(None, description="Filter by entry type"),
    tags: str | None = Query(None, description="Comma-separated tags"),
    date_from: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    limit: int = Query(20, **query_bounds(SEARCH_LIMIT)),
    offset: int = Query(
        0,
        **query_bounds(SEARCH_OFFSET),
        description=(
            "Rows to skip; same meaning as MCP kb_search's offset. The response's "
            "has_more says whether the page was full; it is always false with group_by_kb, "
            "which cannot be paged."
        ),
    ),
    mode: str = Query("keyword", description="Search mode: keyword, semantic, hybrid"),
    expand: bool = Query(False, description="Use AI query expansion for additional search terms"),
    include_body: bool = Query(
        False, description="Include full body text in results (default: snippet only)"
    ),
    fields: str | None = Query(
        None,
        description=(
            "Comma-separated fields to return per result. "
            "id and kb_name are always included; when fields is set the response is a "
            "projection of the stored entry, not EntryResponse."
        ),
    ),
    where: list[str] | None = Query(None, description=WHERE_HELP),
    agg: str | None = Query(None, description=AGG_HELP),
    group_by_kb: bool = Query(
        False, description="Return top results per KB instead of global ranking"
    ),
    limit_per_kb: int = Query(
        3, ge=1, le=20, description="Max results per KB when group_by_kb=true"
    ),
    svc: KBService = Depends(get_kb_service),
    search_svc: SearchService = Depends(get_search_service),
    scope: ReadScope = Depends(authorize(Action.KB_READ, KB)),
):
    """Full-text search across the knowledge bases the caller may read."""
    # An unknown mode answers 400, not the central handler's 422 for
    # ValidationError (maintainer decision 2026-10-17): REST validation
    # errors answer 400 per docs/json-contracts.md. error_response builds
    # the canonical VALIDATION_FAILED body; only the status is overridden.
    try:
        _validate_search_mode(mode)
    except ValidationError as exc:
        _, content = error_response(exc)
        return JSONResponse(status_code=400, content=content)

    # Of every KB, whoever asks: the index is empty or it is not. An archived-only
    # one is not.
    if svc.count_entries(kb_names=None, include_archived=True) == 0:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "INDEX_EMPTY",
                "message": "Search index is empty",
                "hint": "Run: pyrite-admin index build",
            },
        )

    if group_by_kb and offset:
        # Grouping interleaves each KB's best rows, so there is no row N to
        # start at: refuse the pair rather than answer page 1 (#1986).
        _, content = error_response(
            ValidationError("offset cannot be combined with group_by_kb; drop one of them")
        )
        return JSONResponse(status_code=400, content=content)

    tag_list = tags.split(",") if tags else None
    # Anything the search could not do as asked (today: a filter a backend's
    # vector leg cannot honour). Omitted from the response when empty -- see the
    # route decorator above and SearchService.search's docstring (#56).
    warnings: list[str] = []

    in_view: dict[str, Any] = {"kb_name": kb, "kb_names": None if kb else scope.as_set()}
    clauses = svc.protocol_query(where, agg, **in_view)
    if clauses is not None and clauses.agg:
        answer = svc.aggregate_search(
            clauses,
            q,
            mode=mode,
            **in_view,
            entry_types=[type] if type else None,
            tags=tag_list,
            date_from=date_from,
            date_to=date_to,
        )
        return aggregate_response(request, answer, svc.protocol_notices(clauses, **in_view))
    if clauses is not None:
        warnings += svc.protocol_notices(clauses, **in_view)

    try:
        # When grouping by KB, fetch more results to ensure coverage across KBs
        fetch_limit = limit * 5 if group_by_kb else limit

        # The one assembler (#668): rows, verdict and warnings. Every key but
        # `results` goes into the response as it is. The verdict is the
        # query's, so `group_by_kb` and the projection below do not touch it.
        # `body_truncated_by_model` is not part of the verdict: it is a fact
        # about the entries returned, so the `group_by_kb` path below narrows
        # it to the rows it keeps.
        response = search_svc.search_response(
            kb_names=None if kb else scope.as_set(),
            query=q,
            listing="rest",  # a tag hint names GET /api/entries?tag= (#2055)
            caller_wrote_query=True,  # the caller's own words, as written
            kb_name=kb,
            entry_type=type,
            tags=tag_list,
            date_from=date_from,
            date_to=date_to,
            limit=fetch_limit,
            offset=offset,
            mode=mode,
            expand=expand,
            warnings=warnings,
            where=clauses,
        )
        results = response.pop("results")

        # Group by KB: take top N per KB, interleave by best score
        if group_by_kb:
            from collections import defaultdict

            by_kb: dict[str, list] = defaultdict(list)
            for r in results:
                kb_name_val = r.get("kb_name", "")
                if len(by_kb[kb_name_val]) < limit_per_kb:
                    by_kb[kb_name_val].append(r)
            # Interleave: round-robin by best score in each group
            grouped: list = []
            remaining = dict(by_kb)
            while remaining:
                exhausted = []
                # No leg sets `score`, so every key is 0 and the stable sort
                # keeps first-appearance order: the KBs in rank order of their
                # best hit, which is the order wanted. `similarity` would not
                # do better: only vector rows have it (#668).
                for k in sorted(
                    remaining,
                    key=lambda k: remaining[k][0].get("score", 0) if remaining[k] else 0,
                    reverse=True,
                ):
                    if remaining[k]:
                        grouped.append(remaining[k].pop(0))
                    if not remaining[k]:
                        exhausted.append(k)
                for k in exhausted:
                    del remaining[k]
            shown = grouped[:limit]
            # A grouped answer has no next page: `offset` is refused with it, so a
            # true `has_more` would promise a page the caller cannot ask for.
            # Rows grouping left out are not a page; drop `group_by_kb` to page.
            response["has_more"] = False
            results = shown
            # The flag was derived from every fetched row; grouping just
            # dropped some of them, so narrow it to the rows kept.
            search_svc.narrow_body_truncated_to(response, results)

        # Apply field projection or strip body. One rule for every read
        # surface (#193).
        fields_list = parse_fields_param(fields)
        if fields_list:
            results = [project_fields(record, fields_list) for record in results]
        elif not include_body:
            for r in results:
                r.pop("body", None)

        resp_data = {"query": q, "count": len(results), "results": results, **response}
        neg = negotiate_response(request, resp_data, fields=fields_list)
        if neg is not None:
            return neg
        if fields_list:
            return JSONResponse(content=resp_data)
        return SearchResponse(
            query=q,
            count=len(results),
            results=[SearchResult(**r) for r in results],
            **response,
        )
    except ValueError as e:
        # A caller-input problem (e.g. a bad `limit`) -- the caller's fault,
        # 400. `sqlite3.OperationalError` used to be caught here too, but
        # SearchService._db_search already reclassifies every DB-layer
        # OperationalError: a real parse error becomes QuerySyntaxError
        # (mapped to 400 QUERY_SYNTAX), and a genuine backend failure
        # ("database is locked", disk I/O, a missing table) becomes
        # StorageError (mapped to a logged 500). Catching the raw
        # OperationalError here too would undo that distinction the moment
        # it (incorrectly) reached this far (#414 round 2).
        # The service's own refusals are RefusedValueError (shown); any other
        # ValueError's text is withheld and logged (ADR-0052 N3).
        raise HTTPException(
            status_code=400, detail={"code": "SEARCH_FAILED", "message": public_text(e)}
        )
