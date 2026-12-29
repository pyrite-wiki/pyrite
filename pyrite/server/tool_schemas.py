"""
MCP tool schema definitions for Pyrite.

Static description and inputSchema data for all MCP tools, separated from
handler logic in mcp_server.py. Each dict maps tool_name -> {description, inputSchema}.

Descriptions that quote a body bound write it as a placeholder --
``{body_chunk_default}``, ``{body_chunk_max}``, ``{body_response_budget}`` --
rather than a literal. ADR-0034 rule 4 makes those three numbers
configuration, and the tool descriptions must report the *effective* values,
not the compiled-in ones: an agent tuning its calls to "max 50000" on a
deployment whose ceiling is 20,000 has been misled by its own tool schema.
:func:`render_tool_schemas` substitutes them at server start.
"""

import copy
from typing import Any

from ..arguments import LINK_ORIGIN, QA_SEVERITY, SEARCH_LIMIT, SEARCH_OFFSET
from ..models.task import TASK_STATUSES
from ..services.body_bounds import MARKER_SCHEMAS
from ..services.search_service import HOW_TO_READ_MATCH


def render_tool_schemas(schemas: dict[str, Any], **values: int) -> dict[str, Any]:
    """Return a deep copy of ``schemas`` with description placeholders filled.

    Only ``description`` strings are formatted; every other value is copied
    verbatim, so a JSON-schema keyword containing braces cannot be mangled.
    A description naming a placeholder this call was not given is left as-is
    rather than raising, so adding a schema never breaks server start.
    """

    def render(node: Any, key: str | None = None) -> Any:
        if isinstance(node, dict):
            return {k: render(v, k) for k, v in node.items()}
        if isinstance(node, list):
            return [render(v) for v in node]
        if key == "description" and isinstance(node, str) and "{" in node:
            try:
                return node.format(**values)
            except (KeyError, IndexError, ValueError):
                return node
        return copy.deepcopy(node)

    return render(schemas)


#: ``where`` and ``agg`` on the search and listing tools (ADR-0056 section 5).
CLAUSE_ARGS: dict[str, Any] = {
    "where": {
        "anyOf": [
            {"type": "string"},
            {
                "type": "array",
                "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
            },
        ],
        "description": "Keep entries that match every clause. A clause compares a field or a protocol attribute (`status = open`, `quantifiable.value >= 10000`) or calls an operator (`temporal.overlaps(2024-01, 2024-04)`, `temporal.due(now)`, `connective.reachable(acme, relation=owns)`). Join with `and` in one string, or pass a list. Clauses on one protocol must hold for the same value of an entry. A clause that cannot be read is refused with error_code QUERY_CLAUSE and the position.",
    },
    "agg": {
        "type": "string",
        "description": "Answer one aggregate over the matching entries instead of the rows: `count(*) by status`, `sum(quantifiable.value) by temporal.year`. Amounts are decimal strings and are never added across units or kinds; `truncated` says that more groups exist.",
    },
}

READ_TOOLS = {
    "kb_list": {
        "description": "List all mounted knowledge bases with their types and entry counts",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    "kb_search": {
        "description": 'Full-text search across knowledge bases. Supports FTS5 query syntax (AND, OR, NOT, phrases in quotes). Keyword search reads entry titles and bodies only; tags and field values are not searched, so use the `tag` filter for tags. Returns entries with snippets ranked by relevance. Filters (entry_type, tags, date_from/date_to, fips, state, status) apply in every mode, on every search leg -- keyword, semantic and hybrid alike -- so a filtered result never contains an entry the filter excluded. When a leg cannot honour a filter it is dropped rather than returning unfiltered rows, and the response carries a "warnings" array naming it; no "warnings" key means every filter was applied on every leg (the key is absent, never null -- test for its presence). Every response says what its page is worth: "match" (strong, weak or none) with "match_basis", the reason in words; "legs_run", the search legs that ran (a hybrid search with only "keyword" there was a keyword search, and "warnings" says why); "searched", the entry parts the legs that ran read ([] when none ran; a semantic-only search lists "body_prefix" with "body_prefix_chars": only the start of a body is embedded; with "body_truncated_by_model" (true, and present only when true) when the embedding model token window cut the body of a returned entry before that many characters -- the flag is derived at response time from each returned entry as it reads now, so it is true only of the entries returned, and its absence claims nothing either way; tags and field values are not indexed, so a miss on one is not an absence; the contract is item 11 in the docstring of SearchService.search); "keyword_match" (all_terms, some_terms, none) when a keyword leg ran; and "similarity" (cosine, the same on every backend) on each result the vector leg returned. '
        + HOW_TO_READ_MATCH
        + ' "none" is only said when the search ran as asked: if the semantic leg did not run the verdict is weak at worst. The results are returned whatever the verdict, and the verdict is the same on every page. The full contract is stated once, in the docstring of SearchService.search: "what a search response owes its caller". Auto-quote rule: special-char tokens (hyphens, dots, colons) are auto-quoted ONLY when the query has no AND/OR/NOT operator and no existing quote. Once you use an operator or a phrase quote, quote special-char tokens yourself (e.g. \'"family separation" "cross-link"\') or the query can fail with error_code QUERY_SYNTAX (deterministic, not retryable).',
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query (FTS5 syntax supported)",
                },
                "kb_name": {
                    "type": "string",
                    "description": "Limit search to specific KB (optional)",
                },
                "entry_type": {
                    "type": "string",
                    "description": "Filter by entry type: note, person, organization, event, document, topic, etc.",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Filter by tags (entries must have ALL specified tags)",
                },
                "date_from": {
                    "type": "string",
                    "description": "Start date (YYYY-MM-DD)",
                },
                "date_to": {
                    "type": "string",
                    "description": "End date (YYYY-MM-DD)",
                },
                "limit": {
                    "type": "integer",
                    **SEARCH_LIMIT.json_schema("mcp"),
                    "description": "Maximum results to return (default 20)",
                },
                "offset": {
                    "type": "integer",
                    **SEARCH_OFFSET.json_schema("mcp"),
                    "description": 'Pagination offset (default 0). The response\'s "has_more" says whether the page was full, so another may follow.',
                },
                "mode": {
                    "type": "string",
                    "enum": ["keyword", "semantic", "hybrid"],
                    "description": "Search mode: keyword (FTS5), semantic (vector), or hybrid. Default: hybrid",
                },
                "expand": {
                    "type": "boolean",
                    "description": "Use AI query expansion for additional search terms. Default: false",
                },
                "fips": {
                    "type": "string",
                    "description": "Filter by county FIPS code (5-digit, e.g. '12086' for Miami-Dade). Works across all KBs.",
                },
                "state": {
                    "type": "string",
                    "description": "Filter by US state abbreviation (e.g. 'FL', 'TX'). Works across all KBs.",
                },
                "status": {
                    "type": "string",
                    "description": "Filter by the indexed 'status' frontmatter field (e.g. 'unprocessed', 'draft', 'done'). Works across all KBs and entry types. Other metadata fields (e.g. 'readiness') are NOT reachable via this parameter.",
                },
                **CLAUSE_ARGS,
                "include_body": {
                    "type": "boolean",
                    "description": "Include body text in results, bounded to {body_chunk_default} chars per body within a {body_response_budget}-char response budget. Default: false (returns snippet instead, saving tokens). Truncated bodies carry body_truncated; continue them with kb_read_body.",
                },
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Return only these fields per result (e.g. ['id','title','tags']). Omit for default fields. Overrides include_body; asking for 'body' returns the same bounded body, with its truncation markers. `id` and `kb_name` are always included.",
                },
            },
            "required": ["query"],
        },
    },
    "kb_get": {
        "description": "Get a specific entry by its ID. Returns full content including body, metadata, sources, and links. Bodies over {body_chunk_default} chars are auto-truncated; use body_offset/body_limit to paginate, or kb_read_body for continuation. A truncated body always carries body_truncated, body_length, body_offset and body_chunk_size. The result's `content_hash` can be sent with `kb_update` to refuse the update (CONFLICT) if the file changed since this read. A field the file writes holds the file's own value; `derived` maps each key the file lacks or spells differently to Pyrite's reading of it (a type default, a scalar read as a list, `priority: high` read as 7). The fields still include keys the file lacks (defaults, index times) until 0.27.2, which removes them: read those from `derived`. `kb_update` ignores `derived`. When the KB declares `meta_fields` for the type, the result leaves those fields and list-item keys out and names each under `omitted`; name the field (or `metadata`) in `fields` to read it. For such a type the result also carries `kb_meta`: the meta rebuilt from the entry's ledger under `.kb/meta/` (values, `unknown` paths, records and the stale, orphaned and duplicate ones), never merged into the fields; `kb_update` ignores it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entry_id": {
                    "type": "string",
                    "description": "The entry ID (e.g., '2025-01-20--event-slug' or 'alice-smith')",
                },
                "kb_name": {
                    "type": "string",
                    "description": "KB name. Optional when one readable KB holds the id; an id held by more than one readable KB is refused as AMBIGUOUS, with the KBs in candidate_kbs: name one of them",
                },
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Return only these fields (e.g. ['id','title','body']). Omit for all fields. Body chunking still applies, and a projection that keeps `body` also keeps the truncation markers. `id` and `kb_name` are always included. `derived` keeps only the projected keys' readings; name `derived` for all of them.",
                },
                "body_offset": {
                    "type": "integer",
                    "description": "Start position in body text (default 0). Use to paginate large bodies.",
                },
                "body_limit": {
                    "type": "integer",
                    "description": "Max body chars to return (default {body_chunk_default}, max {body_chunk_max}). Values above the max are clamped to it.",
                },
            },
            "required": ["entry_id"],
        },
    },
    "kb_timeline": {
        "description": (
            "Get dated timeline entries, optionally filtered by date range and importance. "
            "Each row includes its entry_type and effective status."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date_from": {
                    "type": "string",
                    "description": "Start date (YYYY-MM-DD)",
                },
                "date_to": {"type": "string", "description": "End date (YYYY-MM-DD)"},
                "min_importance": {
                    "type": "integer",
                    "description": "Minimum importance score (1-10)",
                },
                "kb_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Limit the timeline to these KBs. Omit for every KB the caller "
                        "can read; an empty list or a blank name is refused."
                    ),
                },
                "status": {
                    "type": "string",
                    "description": (
                        "Only entries whose status matches, the effective status: a task "
                        "whose children are all resolved counts as done while its file "
                        "still says open (or in_progress)."
                    ),
                },
                "exclude_status": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Drop entries whose status matches any of these, the effective "
                        "status; an entry with no status is kept. An empty list is "
                        "refused; omit this argument to keep every status."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results (default 50)",
                },
                "offset": {
                    "type": "integer",
                    "description": "Pagination offset (default 0)",
                },
            },
            "required": [],
        },
    },
    "kb_backlinks": {
        "description": (
            "Get all entries that link TO a given entry (reverse link lookup). "
            "Backlinks follow links only, including frontmatter `links:`, `[[wikilinks]]` "
            "and Markdown links to entry files. IDs in fields such as `actors` or "
            "`dependencies` are not links. Add a link with `pyrite link` or "
            "`pyrite create --link`. "
            "Each row carries three relation fields: `forward_relation` (what the "
            "source's file says, as written), `relation` (this entry's reading: the "
            "stored inverse, `related_to` when none was declared) and "
            "`inverse_relation` (the declared inverse of `forward_relation`, null "
            "when no inverse is declared for it)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "entry_id": {
                    "type": "string",
                    "description": "Entry ID to find backlinks for",
                },
                "kb_name": {"type": "string", "description": "KB name"},
                "origin": {
                    "type": "string",
                    **LINK_ORIGIN.json_schema("mcp"),
                    "description": "Which edges count: wikilink (written links, the default) or all, which adds reference fields, parents and relationship entries, each with its `origin`.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results (default 100)",
                },
                "offset": {
                    "type": "integer",
                    "description": "Pagination offset (default 0)",
                },
            },
            "required": ["entry_id", "kb_name"],
        },
    },
    "kb_tags": {
        "description": "Get all tags with their usage counts, optionally filtered by KB. Supports hierarchical /-separated tags.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kb_name": {
                    "type": "string",
                    "description": "Filter to specific KB (optional)",
                },
                "prefix": {
                    "type": "string",
                    "description": "Filter tags starting with prefix",
                },
                "tree": {
                    "type": "boolean",
                    "description": "Return hierarchical tree instead of flat list",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Maximum tags to return (default 100)",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Pagination offset (default 0)",
                },
            },
            "required": [],
        },
    },
    "kb_stats": {
        "description": "Get index statistics: entry counts, tag counts, link counts per KB.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    "kb_schema": {
        "description": "Get the schema for a knowledge base. Returns available entry types, required/optional fields, validation rules, and relationship types. Essential for agents creating entries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kb_name": {
                    "type": "string",
                    "description": "KB name to get schema for",
                },
            },
            "required": ["kb_name"],
        },
    },
    "kb_orient": {
        "description": "Use this first. With no kb_name it lists up to 50 KBs you can read (maximum 100 per page); pass offset to continue when has_more is true. With kb_name it returns a one-shot summary of that KB: description, entry counts by type, top tags, recent changes, and the schema of the types the KB accepts. Pass detail='brief' for a read session: it omits the write-side schema blocks (ai_instructions, evaluation_rubric, guidelines, goals), which kb_schema returns when you need to write. brief keeps relationship_types, for following links.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kb_name": {
                    # Nullable: a client that fills every optional argument
                    # sends null for the one it has no value for.
                    "type": ["string", "null"],
                    "description": "KB to orient in. Omit (or null) to list the KBs you can read.",
                },
                "recent_limit": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of recent entries to include (default 5)",
                },
                "detail": {
                    "type": ["string", "null"],
                    "enum": ["brief", "full", None],
                    "description": "full (default; null is the same): everything. brief: omits ai_instructions, evaluation_rubric, guidelines and goals.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Maximum KBs in the no-name overview (default 50).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "KB offset for the no-name overview; use with has_more to page.",
                },
            },
        },
    },
    "kb_qa_validate": {
        "description": "Validate KB structural integrity. Checks missing titles, empty bodies, broken links, orphans, invalid dates, importance range, and schema violations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kb_name": {
                    "type": "string",
                    "description": "KB to validate (validates all if not provided)",
                },
                "entry_id": {
                    "type": "string",
                    "description": "Validate a single entry (requires kb_name)",
                },
                "severity": {
                    "type": "string",
                    **QA_SEVERITY.json_schema("mcp"),
                    "description": "Minimum severity to include (default: warning)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum issues to return (default 50)",
                },
            },
            "required": [],
        },
    },
    "kb_batch_read": {
        "description": "Fetch multiple entries in one call. Faster than sequential kb_get when you need 2+ entries. Returns found entries and lists any IDs not found (`not_found`) or unreadable (`unreadable`). Max 50 entries per call. Bodies over {body_chunk_default} chars are auto-truncated, and the whole response carries at most {body_response_budget} body chars: bodies are filled in request order, so entries past the budget come back with an empty body plus body_truncated and their true body_length — read them with kb_read_body.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entries": {
                    "type": "array",
                    "description": "List of entries to fetch (max 50)",
                    "maxItems": 50,
                    "items": {
                        "type": "object",
                        "properties": {
                            "entry_id": {"type": "string", "description": "Entry ID"},
                            "kb_name": {"type": "string", "description": "KB name"},
                        },
                        "required": ["entry_id", "kb_name"],
                    },
                },
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Return only these fields per entry. Omit for all fields. Body chunking and the response budget still apply, and a projection that keeps `body` also keeps the truncation markers. `id` and `kb_name` are always included.",
                },
                "body_offset": {
                    "type": "integer",
                    "description": "Start position in body text (default 0). Applied to all entries.",
                },
                "body_limit": {
                    "type": "integer",
                    "description": "Max body chars to return per entry (default {body_chunk_default}, max {body_chunk_max}), within the {body_response_budget}-char response budget.",
                },
            },
            "required": ["entries"],
        },
    },
    "kb_read_body": {
        "description": "Read a chunk of an entry's body text. Lightweight continuation tool — returns body only, no entry metadata. Use after kb_get indicates body_truncated: true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entry_id": {
                    "type": "string",
                    "description": "Entry ID to read body from",
                },
                "kb_name": {
                    "type": "string",
                    "description": "KB name. Optional when one readable KB holds the id; an id held by more than one readable KB is refused as AMBIGUOUS, with the KBs in candidate_kbs: name one of them",
                },
                "body_offset": {
                    "type": "integer",
                    "description": "Start position in body text (default 0)",
                },
                "body_limit": {
                    "type": "integer",
                    "description": "Max chars to return (default {body_chunk_default}, max {body_chunk_max}). Values above the max are clamped to it.",
                },
            },
            "required": ["entry_id"],
        },
    },
    "kb_list_entries": {
        "description": "Browse entries in a KB with optional filters. Use for orientation — see what types exist, browse by tag, or paginate through entries. Lighter than kb_search when you don't need full-text matching.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kb_name": {
                    "type": "string",
                    "description": "KB to browse (optional — lists all KBs if omitted)",
                },
                "entry_type": {"type": "string", "description": "Filter by entry type"},
                "tag": {"type": "string", "description": "Filter by tag"},
                **CLAUSE_ARGS,
                "sort_by": {
                    "type": "string",
                    "enum": ["title", "updated_at", "created_at", "entry_type"],
                    "description": "Sort column (default: updated_at)",
                },
                "sort_order": {
                    "type": "string",
                    "enum": ["asc", "desc"],
                    "description": "Sort direction (default: desc)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max entries to return (default 50, max 200)",
                },
                "offset": {"type": "integer", "description": "Pagination offset (default 0)"},
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Return only these fields per entry. Omit for all fields. `id` and `kb_name` are always included.",
                },
            },
            "required": [],
        },
    },
    "kb_recent": {
        "description": (
            "Get recently changed entries, newest first, with list pagination. "
            "`since` bounds updated_at (inclusive) before `limit` applies: the answer "
            "holds up to `limit` entries updated at or after it, `has_more` says whether "
            "more of them exist, and `offset` fetches the next page. Deleted entries are "
            "not reported. `updated_at` is the time Pyrite last indexed the entry until "
            "#670 lands."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kb_name": {"type": "string", "description": "KB to query (optional)"},
                "entry_type": {"type": "string", "description": "Filter by entry type"},
                "limit": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 200,
                    "description": "Max entries to return (default 20, max 200)",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Pagination offset into the entries matching the filters (default 0)",
                },
                "since": {
                    "type": "string",
                    "description": (
                        "Lower bound on updated_at, inclusive: entries updated at or after "
                        "this instant. A date (2026-10-22, read as midnight UTC) or an "
                        "ISO 8601 datetime with or without an offset (2026-10-22T00:00:00Z). "
                        "Any other form is refused with VALIDATION_FAILED, not matched as text."
                    ),
                },
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Return only these fields per entry. Omit for all fields. `id` and `kb_name` are always included.",
                },
            },
            "required": [],
        },
    },
    "kb_qa_status": {
        "description": "Get QA status dashboard with issue counts by severity and rule.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kb_name": {
                    "type": "string",
                    "description": "KB to check (checks all if not provided)",
                },
            },
            "required": [],
        },
    },
    "kb_find_by_assignee": {
        "description": "Find entries assigned to a specific agent or user, across all entry types and KBs. Uses the Assignable protocol (ADR-0017).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "assignee": {
                    "type": "string",
                    "description": "Assignee identifier (e.g. 'agent:researcher', 'alice')",
                },
                "kb_name": {
                    "type": "string",
                    "description": "Limit to specific KB (optional)",
                },
                "status": {
                    "type": "string",
                    "description": "Filter by status (optional)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results (default 50)",
                },
                "offset": {
                    "type": "integer",
                    "description": "Pagination offset (default 0)",
                },
            },
            "required": ["assignee"],
        },
    },
    "kb_find_overdue": {
        "description": "Find entries with overdue due_date (before a given date, default today). Only returns entries not yet done or failed. Uses the Temporal protocol (ADR-0017).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "as_of": {
                    "type": "string",
                    "description": "Reference date in YYYY-MM-DD format (default: today)",
                },
                "kb_name": {
                    "type": "string",
                    "description": "Limit to specific KB (optional)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results (default 50)",
                },
                "offset": {
                    "type": "integer",
                    "description": "Pagination offset (default 0)",
                },
            },
            "required": [],
        },
    },
    "kb_find_by_status": {
        "description": "Find entries by status across all entry types and KBs. Uses the Statusable protocol (ADR-0017).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "description": "Status value to match (e.g. 'open', 'in_progress', 'done', 'draft')",
                },
                "kb_name": {
                    "type": "string",
                    "description": "Limit to specific KB (optional)",
                },
                "entry_type": {
                    "type": "string",
                    "description": "Filter by entry type (optional)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results (default 50)",
                },
                "offset": {
                    "type": "integer",
                    "description": "Pagination offset (default 0)",
                },
            },
            "required": ["status"],
        },
    },
    "kb_find_by_location": {
        "description": "Find entries by location (substring match) across all entry types and KBs. Uses the Locatable protocol (ADR-0017).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "location": {
                    "type": "string",
                    "description": "Location to search for (substring match)",
                },
                "kb_name": {
                    "type": "string",
                    "description": "Limit to specific KB (optional)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results (default 50)",
                },
                "offset": {
                    "type": "integer",
                    "description": "Pagination offset (default 0)",
                },
            },
            "required": ["location"],
        },
    },
    "kb_index_job_status": {
        "description": (
            "Check status of a background index job. Omit job_id to list active jobs. "
            "Scoped callers see only jobs for KBs they can read; whole-index and "
            "unreadable-KB jobs are withheld and return NOT_FOUND if requested by job_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": (
                        "Job ID to check (optional; omit to list active jobs. Scoped callers see "
                        "only jobs for KBs they can read; whole-index and unreadable-KB jobs are "
                        "withheld and return NOT_FOUND)."
                    ),
                }
            },
            "required": [],
        },
    },
    "list_edge_types": {
        "description": "List available edge (relationship) types in a knowledge base. Edge types are entry types that represent typed relationships between entities (e.g. ownership, membership, funding). Returns schema information including endpoint fields and accepted entity types.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kb_name": {
                    "type": "string",
                    "description": "KB to query. If omitted, checks all KBs.",
                },
            },
            "required": [],
        },
    },
    "task_list": {
        "description": "List tasks, filter by status/assignee/parent. Use to find available work or check progress.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kb_name": {"type": "string", "description": "KB name (optional)"},
                "status": {
                    "type": "string",
                    "enum": list(TASK_STATUSES),
                    "description": "Filter by task status",
                },
                "assignee": {
                    "type": "string",
                    "description": "Filter by assignee (e.g. agent:claude-code-7a3f)",
                },
                "parent": {
                    "type": "string",
                    "description": "Filter by parent task ID",
                },
                "dispatchable": {
                    "type": "boolean",
                    "description": "Only tasks a worker can take now (for a caller who may claim, "
                    "each one is a task_claim accepts): open, unassigned, unparked, "
                    "dependencies resolved, no children; highest priority first, then oldest. "
                    "Adds `counts` (per reason) and `excluded` (each open task left out, with "
                    "its reason).",
                },
                "parked": {
                    "type": "boolean",
                    "description": "true: only parked tasks (parked_awaiting or retest_after "
                    "set, due rechecks and person parks included); false: only unparked ones. "
                    "Rows gain park_kind, retest_after and park_state "
                    "(none/parked/due/person).",
                },
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Return only these fields per task. `id` and `kb_name` are "
                    "always included.",
                },
            },
            "required": [],
        },
    },
    "task_subtree": {
        "description": "Get all descendants (children, grandchildren, etc.) of a task.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Root task ID"},
                "kb_name": {"type": "string", "description": "KB name (optional)"},
            },
            "required": ["task_id"],
        },
    },
    "task_ancestors": {
        "description": "Get parent chain from task to root (immediate parent first).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID"},
                "kb_name": {"type": "string", "description": "KB name (optional)"},
            },
            "required": ["task_id"],
        },
    },
    "task_blocked_by": {
        "description": "Get all tasks transitively blocking a given task (full dependency chain).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID"},
                "kb_name": {"type": "string", "description": "KB name (optional)"},
            },
            "required": ["task_id"],
        },
    },
    "task_critical_path": {
        "description": "Find the longest chain of unresolved dependencies blocking a task. Useful for identifying what to unblock first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID"},
                "kb_name": {"type": "string", "description": "KB name (optional)"},
            },
            "required": ["task_id"],
        },
    },
    "task_status": {
        "description": "Get task details including children, dependencies, and evidence links.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task entry ID"},
                "kb_name": {"type": "string", "description": "KB name (optional)"},
            },
            "required": ["task_id"],
        },
    },
    "kb_batch_suggest": {
        "description": "Batch-compare all entries between two KBs to find potential cross-KB links. For each entry in source_kb, finds similar entries in target_kb. Deduplicates bidirectional matches. Entries with no body and no summary are left out of the targets unless include_empty is true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_kb": {
                    "type": "string",
                    "description": "KB to find connections FROM",
                },
                "target_kb": {
                    "type": "string",
                    "description": "KB to find connections TO",
                },
                "limit_per_entry": {
                    "type": "integer",
                    "description": "Max matches per source entry (default 3)",
                },
                "mode": {
                    "type": "string",
                    "enum": ["keyword", "semantic", "hybrid"],
                    "description": "Search mode (default: keyword)",
                },
                "exclude_linked": {
                    "type": "boolean",
                    "description": "Exclude already-linked pairs (default: true)",
                },
                "include_empty": {
                    "type": "boolean",
                    "description": "Also return entries with no body and no summary (default: false, they are left out)",
                },
            },
            "required": ["source_kb", "target_kb"],
        },
    },
    "kb_discover_neighbors": {
        "description": "Find related entries across all KBs, including the source KB, unless target_kb limits the search. Excludes the source entry and, by default, already-linked entries. Entries with no body and no summary are left out unless include_empty is true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entry_id": {
                    "type": "string",
                    "description": "Source entry ID to find neighbors for",
                },
                "kb_name": {
                    "type": "string",
                    "description": "KB containing the source entry",
                },
                "target_kb": {
                    "type": "string",
                    "description": "Limit candidates to this KB (omit to search all KBs, including the source KB)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results (default 10)",
                },
                "mode": {
                    "type": "string",
                    "enum": ["keyword", "semantic", "hybrid"],
                    "description": "Search mode (default: hybrid, falls back to keyword if no embeddings)",
                },
                "exclude_linked": {
                    "type": "boolean",
                    "description": "Exclude entries that already have a link to the source (default: true)",
                },
                "include_empty": {
                    "type": "boolean",
                    "description": "Also return entries with no body and no summary (default: false, they are left out)",
                },
            },
            "required": ["entry_id", "kb_name"],
        },
    },
}

WRITE_TOOLS = {
    "kb_create": {
        "annotations": {"destructiveHint": False},
        "description": "Create a new entry in a knowledge base. Send declared fields for the entry type at the top level and custom fields under `metadata`; undeclared top-level arguments are refused with VALIDATION_FAILED. Validates against kb.yaml schema and returns warnings for unknown vocabulary values. Use kb_schema first to discover valid types and fields. Refuses a body carrying body_truncated: true (a partial read from kb_get/kb_batch_read); assemble the whole body with kb_read_body first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "kb_name": {"type": "string", "description": "Target KB name"},
                "entry_type": {
                    "type": "string",
                    "description": "Entry type: note, person, organization, event, document, topic, relationship, timeline, or custom type from kb.yaml",
                },
                "title": {"type": "string", "description": "Entry title"},
                "body": {
                    "type": "string",
                    "description": "Entry body content (markdown)",
                },
                "date": {
                    "type": "string",
                    "description": "Date (YYYY-MM-DD) - required for events",
                },
                "importance": {
                    "type": "integer",
                    "description": "Importance score 1-10 (default 5)",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tags for categorization",
                },
                "participants": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Participants involved (for events; written to the file as `actors`)",
                },
                "role": {
                    "type": "string",
                    "description": "Role description (for person entries)",
                },
                "metadata": {
                    "type": "object",
                    "description": "Additional fields for custom types or extension fields",
                },
                "validate": {
                    "type": "boolean",
                    "description": "Run QA validation after save and return issues. Also runs automatically if KB has qa_on_write: true in kb.yaml.",
                },
                "allow_undeclared": {
                    "type": "boolean",
                    "description": "Allow an entry_type the KB does not declare. Only a KB whose kb.yaml declares types refuses others (core types included); `pyrite index health` then lists the entry. A KB that declares no types accepts any type.",
                },
            },
            "required": ["kb_name", "entry_type", "title"],
            # A type's own fields (an event's `actors`, an ADR's `status`) are
            # top-level arguments: `metadata.k` is only a second spelling of
            # field `k` (#994, decision A). They depend on entry_type, so this
            # schema cannot list them, and the dispatcher's unknown-key refusal
            # skips this tool (#1758). Refusing a key the TYPE does not declare
            # (`fields`, #1522) is the write pipeline's to decide.
            "additionalProperties": True,
        },
    },
    "kb_bulk_create": {
        "annotations": {"destructiveHint": False},
        "description": "Create multiple entries in one batch. One call instead of many kb_create calls; each entry is indexed as it is saved, and embedding is batched after the loop. Each entry goes through the same checks as kb_create (declared type, existing id, kb.yaml schema and plugin validators). After parameter validation, entries succeed or fail independently: a refused entry (a missing or empty title, an undeclared type, an existing id, a schema violation) is reported per entry, with the same error_code kb_create gives, without rejecting valid siblings. The results list preserves input order. Invalid parameter types, an unavailable KB, or an invalid batch size still reject the call. Max 50 entries per call. Refuses any entry whose body is carrying body_truncated: true (a partial read from kb_get/kb_batch_read); assemble the whole body with kb_read_body first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "kb_name": {"type": "string", "description": "Target KB name"},
                "entries": {
                    "type": "array",
                    "description": "Array of entry specs (max 50)",
                    "maxItems": 50,
                    "items": {
                        "type": "object",
                        "properties": {
                            "entry_type": {
                                "type": "string",
                                "description": "Entry type: note, person, organization, event, etc.",
                            },
                            "title": {
                                "type": "string",
                                "description": "Entry title",
                            },
                            "body": {
                                "type": "string",
                                "description": "Entry body content (markdown)",
                            },
                            "date": {"type": "string", "description": "Date (YYYY-MM-DD)"},
                            "importance": {"type": "integer", "description": "Importance 1-10"},
                            "tags": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Tags for categorization",
                            },
                            "metadata": {
                                "type": "object",
                                "description": "Additional fields",
                            },
                        },
                    },
                },
                "allow_undeclared": {
                    "type": "boolean",
                    "description": "Allow an entry_type the KB does not declare. Only a KB whose kb.yaml declares types refuses others (core types included); `pyrite index health` then lists the entry. A KB that declares no types accepts any type.",
                },
            },
            "required": ["kb_name", "entries"],
        },
    },
    "kb_update": {
        "description": "Update an existing entry. Send declared fields for the entry type, or fields the entry already holds, at the top level and new custom fields under `metadata` (ADR-0051 writes them at top level in the file); any other top-level argument is refused with VALIDATION_FAILED. Keys a kb_get result carries that no update writes (id, file_path, timestamps, links, `derived`, index columns other than content_hash, nulls) are not written and are listed in the result's `ignored`; a non-null `content_hash` is checked against the file's bytes on disk and refused with CONFLICT if the file changed since that hash was read. When the request is a kb_get result sent back, a field still at the value kb_get returned is not written either, and is listed in the result's `unchanged`; a request that names fields on its own writes each one as sent. Runs schema validation and returns warnings for unknown select/multi-select values. Refuses a body carrying body_truncated: true (a partial read from kb_get/kb_batch_read); assemble the whole body with kb_read_body first. On a type with declared `meta_fields`, a list sent back keeps each unchanged item's declared keys; a changed item, a missing item or an ambiguous key is refused with META_ITEM_UNMATCHED, whose `suggestion` names the next call.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "entry_id": {"type": "string", "description": "Entry ID to update"},
                "kb_name": {"type": "string", "description": "KB containing the entry"},
                "title": {"type": "string", "description": "New title"},
                "body": {"type": "string", "description": "New body content (markdown)"},
                "importance": {"type": "integer", "description": "Importance score 1-10"},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Replaces the whole tag list; to add or drop one tag use `append`/`remove`",
                },
                "participants": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Participants involved (for events; written to the file as `actors`)",
                },
                "metadata": {
                    "type": "object",
                    "description": "Fields by name (a key here is the field of that name, ADR-0051); a managed field is refused",
                },
                "status": {
                    "type": "string",
                    "description": "Status field (e.g. draft, confirmed, done)",
                },
                "date": {"type": "string", "description": "Date (YYYY-MM-DD)"},
                "location": {"type": "string", "description": "Location/venue"},
                "summary": {"type": "string", "description": "Short summary or subtitle"},
                "content_hash": {
                    "type": "string",
                    "description": "Refuse if the file changed since this hash was read",
                },
                "append": {
                    "type": "object",
                    "description": 'Add one item to a list field without sending the list: {field: item}; a list value appends each item. Links: {"links": {"target": "id", "relation": "related_to"}}. The other items keep their bytes.',
                },
                "remove": {
                    "type": "object",
                    "description": "Remove one item equal to the value from a list field: {field: item}; a list value removes each item. On a list with declared meta keys the value is the item's record key (url, title or id); the result names the item under `removed`, or answers outcome `nothing` with `not_found`.",
                },
                "unset": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Remove these keys from the frontmatter, with their own lines. Sending null as a field's value sets it to null; it does not remove the key.",
                },
                "validate": {
                    "type": "boolean",
                    "description": "Run QA validation after save and return issues. Also runs automatically if KB has qa_on_write: true in kb.yaml.",
                },
            },
            "required": ["entry_id", "kb_name"],
            # Kept open in the static JSON schema so per-type declared fields
            # (core, plugin, kb.yaml) and echoed `kb_get` keys reach
            # `KBService.update`, which refuses a top-level argument that is
            # neither the tool's own (a property here that is no entry field)
            # nor declared for the type nor held by the file, with
            # VALIDATION_FAILED (#1522); the dispatcher's static unknown-key
            # check skips this tool (#1758).
            "additionalProperties": True,
        },
    },
    "kb_delete": {
        "description": "Delete an entry from a knowledge base.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "entry_id": {"type": "string", "description": "Entry ID to delete"},
                "kb_name": {"type": "string", "description": "KB name"},
            },
            "required": ["entry_id", "kb_name"],
        },
    },
    "kb_link": {
        "annotations": {"destructiveHint": False, "idempotentHint": True},
        "description": "Create a link between two entries. Adds a typed relationship from source to target. Idempotent \u2014 linking the same pair twice has no effect.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "source_id": {
                    "type": "string",
                    "description": "Source entry ID",
                },
                "source_kb": {
                    "type": "string",
                    "description": "KB containing the source entry",
                },
                "target_id": {
                    "type": "string",
                    "description": "Target entry ID",
                },
                "relation": {
                    "type": "string",
                    "description": "Relationship type (default: related_to)",
                },
                "target_kb": {
                    "type": "string",
                    "description": "KB containing the target entry (defaults to source_kb)",
                },
                "note": {
                    "type": "string",
                    "description": "Optional note about the link",
                },
                "allow_dangling": {
                    "type": "boolean",
                    "description": "If true, permit linking to a target that doesn't exist yet (forward reference). Default false.",
                    "default": False,
                },
            },
            "required": ["source_id", "source_kb", "target_id"],
        },
    },
    "task_create": {
        "annotations": {"destructiveHint": False},
        "description": "Create a new task with optional parent, priority, and assignee.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "kb_name": {"type": "string", "description": "KB name"},
                "title": {"type": "string", "description": "Task title"},
                "parent": {"type": "string", "description": "Parent task entry ID"},
                "priority": {
                    "type": "integer",
                    "description": "Priority 1-10 (default 5)",
                    "minimum": 1,
                    "maximum": 10,
                },
                "assignee": {
                    "type": "string",
                    "description": "Assignee, optional; over a signed-in session it must be you (leave it out; any other value is refused) (e.g. agent:claude-code-7a3f)",
                },
                "body": {"type": "string", "description": "Task description"},
                "dependencies": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Dependency entry IDs",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tags for the new task",
                },
                "due_date": {
                    "type": "string",
                    "description": "Due date in YYYY-MM-DD format. Enables kb_find_overdue to detect past-due tasks.",
                },
                "links": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "target": {
                                "type": "string",
                                "description": "Target entry ID",
                            },
                            "relation": {
                                "type": "string",
                                "description": "Relationship type (default: related_to)",
                            },
                        },
                        "required": ["target"],
                        "additionalProperties": False,
                    },
                    "description": "Links to other entries. Each link is {target, relation?}. Added after the task is created; a link whose target does not exist fails individually without rejecting the task.",
                },
            },
            "required": ["kb_name", "title"],
        },
    },
    "task_update": {
        "description": (
            "Update task fields (status, assignee, priority). Allowed status transitions: "
            "open -> claimed (use task_claim) -> in_progress -> done / failed / blocked / review; "
            "blocked and review back to in_progress; "
            "cancelled from any unfinished state (open, claimed, in_progress, blocked, review); "
            "failed -> open needs a reason."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "task_id": {"type": "string", "description": "Task entry ID"},
                "kb_name": {"type": "string", "description": "KB name"},
                "status": {
                    "type": "string",
                    "enum": list(TASK_STATUSES),
                    "description": "New status",
                },
                "assignee": {
                    "type": "string",
                    "description": "New assignee; over a signed-in session it must be you (leave it out; any other value is refused); empty clears it",
                },
                "priority": {
                    "type": "integer",
                    "description": "New priority 1-10",
                    "minimum": 1,
                    "maximum": 10,
                },
            },
            "required": ["task_id", "kb_name"],
        },
    },
    "task_claim": {
        "description": "Atomically claim an open task. Fails if task is not open.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "task_id": {"type": "string", "description": "Task entry ID"},
                "kb_name": {"type": "string", "description": "KB name"},
                "assignee": {
                    "type": "string",
                    "description": "Who claims the task: over a signed-in session it must be you (leave it out; any other value is refused); required with no signed-in user (e.g. agent:claude-code-7a3f)",
                },
            },
            "required": ["task_id", "kb_name"],
        },
    },
    "task_start": {
        "description": (
            "Claim and start an open task in one atomic write: open -> claimed -> in_progress, "
            "both edges recorded in its status_change_log. Decided by the same compare-and-set "
            "as task_claim: a lost start returns claimed=false and current_status, and changes "
            "nothing. A task you already claimed is moved on to in_progress. Returns the task "
            "with its body and its parent {id, title, body}."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "task_id": {"type": "string", "description": "Task entry ID"},
                "kb_name": {"type": "string", "description": "KB name"},
                "assignee": {
                    "type": "string",
                    "description": "Who starts the task: over a signed-in session it must be you (leave it out; any other value is refused); required with no signed-in user (e.g. agent:claude-code-7a3f)",
                },
            },
            "required": ["task_id", "kb_name"],
        },
    },
    "task_park": {
        "description": (
            "Park a task: what it waits on (reason), who must act (kind: person keeps it from "
            "agents; external, the default, gives it back on its date) and when to recheck "
            "(retest_after, YYYY-MM-DD). One write; a new park replaces the old one; the status "
            "does not change. A task another caller holds is refused unless you hold it or pass "
            "the operator override; a done or cancelled task is not parked. task_list dispatchable leaves it out until the date, then lists it "
            "with recheck: true (or under due_rechecks when it is not open)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "task_id": {"type": "string", "description": "Task entry ID"},
                "kb_name": {"type": "string", "description": "KB name"},
                "reason": {"type": "string", "description": "What the task waits on"},
                "kind": {
                    "type": "string",
                    "enum": ["person", "external"],
                    "description": "person: a person must act, never handed back to agents; "
                    "external (default): the world, back to agents on retest_after",
                },
                "retest_after": {
                    "type": "string",
                    "format": "date",
                    "description": "YYYY-MM-DD: from this date an external park is due",
                },
                "by": {
                    "type": "string",
                    "description": "Who is acting: over a signed-in session it must be you (leave it out); with no signed-in user, the task's holder. A task another caller holds is refused (the holder rule task_finish follows); a task no one holds may be acted on by anyone",
                },
                "operator_override": {
                    "type": "boolean",
                    "description": "As the operator, act on a task you do not hold (the explicit override task_finish has); refused for anyone else",
                },
            },
            "required": ["task_id", "kb_name", "reason"],
        },
    },
    "task_unpark": {
        "description": (
            "Unpark a task: remove parked_awaiting, park_kind and retest_after (the keys, never "
            "an empty value) in one write. The status does not change; a task that is not parked "
            "is left as it is (removed: []). A task another caller holds is refused unless you "
            "hold it or pass the operator override."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "task_id": {"type": "string", "description": "Task entry ID"},
                "kb_name": {"type": "string", "description": "KB name"},
                "by": {
                    "type": "string",
                    "description": "Who is acting: over a signed-in session it must be you (leave it out); with no signed-in user, the task's holder. A task another caller holds is refused (the holder rule task_finish follows); a task no one holds may be acted on by anyone",
                },
                "operator_override": {
                    "type": "boolean",
                    "description": "As the operator, act on a task you do not hold (the explicit override task_finish has); refused for anyone else",
                },
            },
            "required": ["task_id", "kb_name"],
        },
    },
    "task_finish": {
        "description": (
            "Move a held task to done in one write, recording one status_change_log item per "
            "edge. Finish requires the caller to hold the task (be its assignee); operators have "
            "an explicit override (operator_override). Without walk only a direct edge (in_progress -> done, review -> done); with "
            "walk=true it passes through every intermediate state of the task workflow (claimed -> "
            "in_progress -> done, blocked -> in_progress -> done). A refusal names the path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "task_id": {"type": "string", "description": "Task entry ID"},
                "kb_name": {"type": "string", "description": "KB name"},
                "walk": {
                    "type": "boolean",
                    "description": "Pass through every intermediate state of the task workflow to done (the KB's declared state_machine where it has one, else the core table)",
                },
                "reason": {
                    "type": "string",
                    "description": "Reason for the change: set as status_reason and on each log item",
                },
                "by": {
                    "type": "string",
                    "description": "Who is finishing it; finish requires the caller to hold the task (be its assignee). Over a signed-in session it must be you (leave it out: you are the caller); with no signed-in user, name the holder",
                },
                "operator_override": {
                    "type": "boolean",
                    "description": "Operators only (an operator key, stdio): finish a task the caller does not hold; recorded as by: operator, override: true. Never implied",
                },
            },
            "required": ["task_id", "kb_name"],
        },
    },
    "task_decompose": {
        "annotations": {"destructiveHint": False},
        "description": "Decompose a parent task into child tasks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "parent_id": {"type": "string", "description": "Parent task entry ID"},
                "kb_name": {"type": "string", "description": "KB name"},
                "children": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "body": {"type": "string"},
                            "priority": {"type": "integer", "minimum": 1, "maximum": 10},
                            "assignee": {
                                "type": "string",
                                "description": "Optional; over a signed-in session it must be you",
                            },
                        },
                        "required": ["title"],
                    },
                    "description": "Child task specs",
                },
            },
            "required": ["parent_id", "kb_name", "children"],
        },
    },
    "task_checkpoint": {
        "description": "Log a checkpoint on a task with optional confidence and evidence.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "task_id": {"type": "string", "description": "Task entry ID"},
                "kb_name": {"type": "string", "description": "KB name"},
                "message": {"type": "string", "description": "Checkpoint message"},
                "confidence": {
                    "type": "number",
                    "description": "Confidence 0.0-1.0",
                    "minimum": 0,
                    "maximum": 1,
                },
                "partial_evidence": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Evidence entry IDs",
                },
            },
            "required": ["task_id", "kb_name", "message"],
        },
    },
    "kb_qa_assess": {
        "annotations": {"destructiveHint": False},
        "description": "Run QA assessment on an entry or entire KB. Creates qa_assessment entries recording results; a tier that did not run records nothing (an entry is refused with EVALUATION_FAILED, a KB run lists the entry under `failed`). Optionally creates tasks for failures; tasks it could not create are returned under `task_failed` / `tasks_failed`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "kb_name": {
                    "type": "string",
                    "description": "KB to assess",
                },
                "entry_id": {
                    "type": "string",
                    "description": "Specific entry to assess (assesses entire KB if omitted)",
                },
                "tier": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 2,
                    "description": (
                        "Assessment tier: 1=structural (default); 2=structural plus the "
                        "model-judged rubric, refused with AI_NOT_CONFIGURED when no model "
                        "is configured. Any other value is refused with INVALID_TIER."
                    ),
                },
                "max_age_hours": {
                    "type": "integer",
                    "description": "Skip entries assessed within this many hours (default 24, 0 to reassess all)",
                },
                "create_tasks": {
                    "type": "boolean",
                    "description": "Create tasks for failed assessments (default false)",
                },
            },
            "required": ["kb_name"],
        },
    },
}

ADMIN_TOOLS = {
    "kb_index_sync": {
        "description": "Sync the search index with file changes. With auto_embed enabled, embed queued writes and newly indexed files missing vectors for semantic search. The first call may download the model. Set background=true to sync files without embedding.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "kb_name": {
                    "type": "string",
                    "description": "Sync specific KB (optional - syncs all if not provided)",
                },
                "background": {
                    "type": "boolean",
                    "description": "Run in background (returns job_id for polling). Default: false",
                    "default": False,
                },
                "confirm": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "After the sync, say for each entry id or KB-relative path whether it is "
                        "indexed and searchable: a `confirm` block with one row per name (status "
                        "indexed, not_indexed, not_found, malformed, duplicate or skipped; schema "
                        "findings; embedding embedded, queued or unavailable) and `outcome` done "
                        "or partial. An empty list confirms every entry the sync added or changed. "
                        "Needs kb_name; refused with background."
                    ),
                },
            },
            "required": [],
        },
    },
    "kb_manage": {
        "description": "Manage knowledge bases: add, remove, discover, validate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "action": {
                    "type": "string",
                    "enum": [
                        "discover",
                        "validate",
                        "show_schema",
                        "add_type",
                        "remove_type",
                        "set_schema",
                    ],
                    "description": "Management action",
                },
                "kb_name": {"type": "string", "description": "KB name (for validate)"},
                "type_name": {
                    "type": "string",
                    "description": "Type name (for add_type, remove_type)",
                },
                "type_def": {
                    "type": "object",
                    "description": "Type definition with description, required, optional, subdirectory (for add_type)",
                },
                "schema": {
                    "type": "object",
                    "description": "Schema object with types, policies, validation keys (for set_schema)",
                },
            },
            "required": ["action"],
        },
    },
    "kb_commit": {
        "description": "Commit changes in a KB's git repository. Stages and commits files with a message. Admin tier only \u2014 prevents write-tier agents from self-approving changes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "kb": {
                    "type": "string",
                    "description": "Knowledge base name",
                },
                "message": {
                    "type": "string",
                    "description": "Commit message describing the changes",
                },
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "KB-relative names to commit, each with everything under it (every change of the KB if omitted). Names are literal, not patterns: '*.md' names a file called '*.md'. An absolute name, or one that leaves the KB, refuses the call (OUTSIDE_KB_ROOT). A change left out comes back in 'skipped' with its reason.",
                },
                "sign_off": {
                    "type": "boolean",
                    "description": "Add Signed-off-by line to commit",
                },
            },
            "required": ["kb", "message"],
        },
    },
    "kb_push": {
        "description": "Push KB commits to a remote repository. Requires a configured remote. Admin tier only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "kb": {
                    "type": "string",
                    "description": "Knowledge base name",
                },
                "remote": {
                    "type": "string",
                    "description": "Name of a remote configured in the KB's repository "
                    "(default: origin); URLs and paths are refused",
                },
                "branch": {
                    "type": "string",
                    "description": "Branch name to push (default: current branch)",
                },
            },
            "required": ["kb"],
        },
    },
    "kb_registry_add": {
        "description": "Register a new user KB by path. Does not modify config.yaml.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "name": {"type": "string", "description": "Name for the new KB"},
                "path": {"type": "string", "description": "Filesystem path to the KB directory"},
                "kb_type": {"type": "string", "description": "KB type (default: generic)"},
                "description": {"type": "string", "description": "Optional description"},
            },
            "required": ["name", "path"],
        },
    },
    "kb_registry_remove": {
        "description": "Remove a user-added KB from the registry. Config-protected KBs cannot be removed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "name": {"type": "string", "description": "Name of the KB to remove"},
            },
            "required": ["name"],
        },
    },
    "kb_registry_reindex": {
        "description": "Reindex a specific KB — sync files to the search index.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "name": {"type": "string", "description": "Name of the KB to reindex"},
            },
            "required": ["name"],
        },
    },
    "kb_registry_health": {
        "annotations": {"destructiveHint": False, "idempotentHint": True},
        "description": "Check KB health: path exists, file count vs index count, staleness.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MARKER_SCHEMAS,
                "name": {"type": "string", "description": "Name of the KB to check"},
            },
            "required": ["name"],
        },
    },
}

#: Every name the core registers, at any tier. A plugin tool under one of
#: these names is refused at registration (ADR-0040 §3): the core tool,
#: with its tier and its scoping, is the one served.
CORE_TOOL_NAMES: frozenset[str] = (
    frozenset(READ_TOOLS) | frozenset(WRITE_TOOLS) | frozenset(ADMIN_TOOLS)
)
