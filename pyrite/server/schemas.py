"""
Pydantic models for the pyrite REST API.

Extracted from api.py to reduce file size and improve organization.
"""

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_serializer,
)

# =============================================================================
# Knowledge Bases
# =============================================================================


class KBInfo(BaseModel):
    """Knowledge base information."""

    name: str
    type: str
    #: The KB's root: the local process's to see. Left out of the answer
    #: (absent, not null) for every network caller.
    path: str | None = Field(default=None, exclude_if=lambda v: v is None)
    entries: int
    indexed: bool
    source: str = "user"
    description: str = ""
    read_only: bool = False
    last_indexed: str | None = None
    shortname: str | None = None
    default_role: str | None = None
    #: False for a KB whose default_role an operator set by hand in
    #: config.yaml: `PUT /api/kbs/{name}/default-role` refuses it there.
    default_role_editable: bool = True


class KBListResponse(BaseModel):
    """Response for listing knowledge bases."""

    kbs: list[KBInfo]
    total: int


class KBMetadataUpdateRequest(BaseModel):
    """Body of ``PUT /api/kbs/{name}``.

    Omitted fields stay unchanged; ``description: null`` clears it;
    ``kb_type`` is a non-blank string or omitted (``null`` is refused by the
    registry). A key this route does not take is refused, not dropped:
    ``default_role`` has its own route. The route validates the raw body with
    this model so a refusal is ``VALIDATION_FAILED``, not FastAPI's list.
    """

    model_config = ConfigDict(extra="forbid")

    description: str | None = None
    kb_type: str | None = None


class KBHealthResponse(BaseModel):
    """Response for KB health check."""

    name: str
    healthy: bool
    #: Whether the root the operator configured exists; names no path.
    path_exists: bool
    #: The KB's root: absent for every network caller, as in ``KBInfo``.
    path: str | None = Field(default=None, exclude_if=lambda v: v is None)
    file_count: int
    entry_count: int
    last_indexed: str | None = None
    source: str = "user"
    type_name_drift: list[dict[str, Any]] = Field(default_factory=list)
    type_name_drift_total: int = 0
    type_name_drift_has_more: bool = False
    schema_errors: list[dict[str, Any]] = Field(default_factory=list)
    # How many entry files an earlier version wrote where the index walk does
    # not list them (#1552): a count, never the paths, over the network; a
    # warning, `healthy` unchanged. `pyrite index health` names them locally.
    unlisted_entry_files: int = 0
    # How many folders the index walk could not list (#1546): a count, never
    # the paths, over the network; `healthy` is false. `pyrite index health`
    # names them locally.
    unreadable_folders: int = 0


class KBReindexResponse(BaseModel):
    """Response for KB reindex."""

    name: str
    added: int
    updated: int
    removed: int
    malformed: list[dict[str, str]] = Field(default_factory=list)
    skipped: list[dict[str, str]] = Field(default_factory=list)
    # Ids held by more than one file: {"kb", "id", "winner", "paths"}, the
    # winner (the lexicographically first KB-relative path) indexed (ADR-0038).
    duplicates: list[dict[str, Any]] = Field(default_factory=list)
    # In-KB links to another entry file, indexed once at the target (#1262):
    # {"kb", "path", "target"}, KB-relative.
    aliases: list[dict[str, str]] = Field(default_factory=list)
    # In-KB links with nothing at the path they name, left as they are
    # (#1262): {"kb", "path", "target"}, KB-relative.
    dangling_links: list[dict[str, str]] = Field(default_factory=list)
    #: How many folders it could not list (their rows kept, #1546): a count,
    #: never a path, over the network. The local CLI names them.
    unreadable_folders: int = 0

    unreadable_files: int = 0

    @field_validator("unreadable_folders", "unreadable_files", mode="before")
    @classmethod
    def _unreadable_as_counted(cls, value: Any, info: ValidationInfo) -> Any:
        """Accept raw registry rows as well as the route's shaped counts."""
        if isinstance(value, list):
            from ..services.index_health import network_shape

            field = info.field_name
            assert field is not None
            return network_shape({field: value})[field]
        return value


# =============================================================================
# Search
# =============================================================================


#: A column field's value as an index reader returns it: text, or the
#: number or boolean its declared type reads it as (#1503,
#: ``docs/json-contracts.md``, "Entry row shape"). ``bool`` before the
#: numbers, so pydantic's smart union keeps ``True`` a boolean.
ColumnValue = str | bool | int | float | None


class SearchResult(BaseModel):
    """Single search result."""

    id: str
    kb_name: str
    entry_type: str
    title: str
    snippet: str | None = None
    date: ColumnValue = None
    importance: int | None = None
    tags: list[str] = []
    #: Cosine similarity to the query, 3 places, on a row the vector leg
    #: returned; absent on a keyword-only row. It compares results of the same
    #: embedding model and is not a probability (#668).
    similarity: float | None = None
    #: Hybrid mode: the legs that returned this row, ``keyword`` and/or
    #: ``semantic``.
    legs: list[str] | None = None
    #: What the entry's file holds that this row's reading does not show
    #: faithfully (a refused ``importance``, #1761). Not the response-level
    #: ``warnings`` (a leg was skipped). Absent on a row with nothing to say.
    entry_warnings: list[str] | None = None


class TagMatch(BaseModel):
    """A tag the whole search query equals, in one KB, with its entry count (#2055)."""

    tag: str
    kb: str
    count: int


class SearchResponse(BaseModel):
    """Response for search queries.

    Every key but ``query``, ``count`` and ``results`` comes from
    ``SearchService.search_response``, and its meaning is stated once, in
    ``SearchService.search``'s docstring ("what a search response owes its
    caller"). ``extra="forbid"``: a key the assembler adds that this model
    does not declare fails the request in tests rather than being dropped.
    """

    model_config = ConfigDict(extra="forbid")

    query: str
    count: int
    results: list[SearchResult]
    #: Whether the page was full, so another may follow: ``count == limit``. A
    #: short page is the last (#1986).
    has_more: bool
    #: What the page is worth: ``strong``, ``weak`` or ``none``. ``none``: the
    #: KB does not contain an answer, and the rows are the nearest entries.
    match: str
    #: The reason for ``match``, in words.
    match_basis: str
    #: The legs that ran: ``keyword``, ``semantic``, both or neither. A hybrid
    #: search with ``["keyword"]`` here was a keyword search. Not the
    #: per-result ``legs``, which says which legs returned that result.
    legs_run: list[str]
    #: The entry parts the legs that ran read: ``[]`` when none ran. Tags and
    #: declared field values are not indexed, so a miss on one is not an absence.
    searched: list[str]
    #: With ``searched`` holding ``body_prefix`` (only the vector leg ran): how many
    #: characters of each body its vectors were built from. Omitted otherwise.
    body_prefix_chars: int | None = None
    #: With ``body_prefix_chars``: present and true when the embedding model's
    #: token window cut a returned entry's body before that many characters,
    #: derived from the entry as it reads now, so the number is an upper
    #: bound on what the vectors saw. Omitted otherwise; its absence claims
    #: nothing either way (#1785).
    body_truncated_by_model: bool | None = None
    #: The keyword leg's signal, when one ran: ``all_terms``, ``some_terms``
    #: or ``none``.
    keyword_match: str | None = None
    #: Anything the search could not do as asked — today, a filter a backend's
    #: vector leg cannot honour, which costs the semantic leg entirely rather
    #: than returning rows that violate the filter. ``None`` here, and *omitted
    #: from the JSON* — the route sets ``response_model_exclude_none`` — when
    #: every filter was applied on every leg that ran. See
    #: ``SearchService.search``'s docstring, "what a search response owes its
    #: caller", for the convention this follows (#56).
    warnings: list[str] | None = None
    #: A keyword miss whose whole query is a tag in the KBs searched (#2055):
    #: one ``{tag, kb, count}`` per KB. Omitted otherwise.
    tag_matches: list[TagMatch] | None = None
    #: With ``tag_matches``: the same in words, naming ``GET /api/entries?tag=``.
    hint: str | None = None


# =============================================================================
# Entries
# =============================================================================


def _document_partial_entry_read(schema: dict[str, Any]) -> None:
    # The endpoint supplies these details as extra keys on partial reads.
    # Document them without adding a field to the response model.
    properties = schema["properties"]
    fields = ("field", "rule", "severity", "message")
    properties["load_problems"] = {
        "type": "array",
        "description": "Present only when the file's type could not load every field.",
        "items": {
            "type": "object",
            "properties": {field: {"type": "string"} for field in fields},
            "required": list(fields),
        },
    }
    for column in ("tags", "participants", "sources", "metadata"):
        properties[column]["description"] = "Absent when load_problems names this column."


class EntryResponse(BaseModel):
    """Full entry response.

    The fields below are the stable core every entry has. A single-entry
    read spells each field the type declares at its own name (#1025; a
    task's ``status_reason`` and ``evidence``, a backlog item's ``rank``,
    every type's ``provenance``), and those keys have no slot here, so the
    model passes every other key of the read through unchanged: what the
    read returns reaches REST as it reaches MCP ``kb_get`` and the CLI's
    JSON (``docs/json-contracts.md``, the read shape). A fixed list dropped
    them silently once they left ``metadata``.
    """

    model_config = ConfigDict(extra="allow")

    id: str
    kb_name: str
    entry_type: str
    title: str
    body: str | None = None
    summary: str | None = None
    date: ColumnValue = None
    # The file's value (#2376): `importance: high` reads "high", and its
    # reading, 5, is under `derived`.
    importance: ColumnValue = None
    status: ColumnValue = None
    # A list is a list: a column a file's type refused is left out of the reply
    # (ADR-0042 8a, ``get_entry``), never sent as null.
    tags: list[str] = []
    participants: list[str] = []
    sources: list[dict] = []
    outlinks: list[dict] = []
    backlinks: list[dict] = []
    #: The entry's location: its KB-relative path for a network caller (the
    #: only caller REST has), absent when it lies outside its KB root.
    file_path: str | None = Field(default=None, exclude_if=lambda v: v is None)
    metadata: dict = {}
    created_at: str | None = None
    updated_at: str | None = None
    # SHA-256 of the file bytes the read parsed (ADR-0042 decision 9); None
    # for an entry with no file.
    content_hash: str | None = None
    #: Pyrite's reading of each key the file lacks or spells differently
    #: (#2402; the maintainer's decision 1a on #2379), a flat map beside the
    #: fields. Absent for a row with no file (#92). An update ignores it.
    derived: dict[str, Any] | None = Field(default=None, exclude_if=lambda v: v is None)


class SingleEntryResponse(EntryResponse):
    """OpenAPI response for a single-entry read, which can return a partial entry."""

    model_config = ConfigDict(json_schema_extra=_document_partial_entry_read)


# =============================================================================
# Timeline
# =============================================================================


class TimelineEvent(BaseModel):
    """A dated timeline entry."""

    id: str
    kb_name: str = ""
    date: str
    title: str
    importance: int
    entry_type: str
    status: str | None
    participants: list[str] = []
    tags: list[str] = []


class TimelineResponse(BaseModel):
    """Response for timeline queries."""

    count: int
    date_from: str | None
    date_to: str | None
    events: list[TimelineEvent]


# =============================================================================
# Tags
# =============================================================================


class TagCount(BaseModel):
    """Tag with count."""

    name: str
    count: int


class TagsResponse(BaseModel):
    """Response for tags list."""

    count: int
    tags: list[TagCount]


class TagTreeNode(BaseModel):
    """Hierarchical tag tree node."""

    name: str
    full_path: str
    count: int = 0
    children: list["TagTreeNode"] = []


TagTreeNode.model_rebuild()


class TagTreeResponse(BaseModel):
    """Response for tag tree."""

    tree: list[TagTreeNode]


# =============================================================================
# Graph
# =============================================================================


class GraphNode(BaseModel):
    """Node in the knowledge graph."""

    id: str
    kb_name: str
    title: str
    entry_type: str
    link_count: int = 0
    centrality: float = 0.0


class GraphEdge(BaseModel):
    """Edge in the knowledge graph."""

    source_id: str
    source_kb: str
    target_id: str
    target_kb: str
    relation: str | None = None


class GraphResponse(BaseModel):
    """Response for graph queries."""

    nodes: list[GraphNode]
    edges: list[GraphEdge]


# =============================================================================
# Admin
# =============================================================================


class AIStatusResponse(BaseModel):
    """AI/LLM configuration status."""

    configured: bool
    provider: str
    model: str | None = None


class AIEntryRequest(BaseModel):
    """Request body for AI actions on an entry."""

    entry_id: str
    kb_name: str


class AISummarizeResponse(BaseModel):
    """Response for AI summarize."""

    summary: str


class AITagSuggestion(BaseModel):
    """Single tag suggestion from AI."""

    name: str
    is_new: bool
    reason: str


class AIAutoTagResponse(BaseModel):
    """Response for AI auto-tag."""

    suggested_tags: list[AITagSuggestion]


class AILinkSuggestion(BaseModel):
    """Single link suggestion from AI."""

    target_id: str
    target_kb: str
    target_title: str
    reason: str


class AILinkSuggestResponse(BaseModel):
    """Response for AI suggest-links."""

    suggestions: list[AILinkSuggestion]


class ChatMessageSchema(BaseModel):
    """Single chat message."""

    role: str
    content: str


class AIChatRequest(BaseModel):
    """Request body for AI chat."""

    messages: list[ChatMessageSchema]
    kb: str | None = None
    entry_id: str | None = None


class StatsResponse(BaseModel):
    """Index statistics."""

    total_entries: int
    kbs: dict = {}
    total_tags: int = 0
    total_links: int = 0
    type_counts: list[dict] = []


class CreateResponse(BaseModel):
    """Response for create operations."""

    created: bool
    id: str
    kb_name: str
    file_path: str
    #: Non-blocking schema findings from the write pipeline (#378).
    warnings: list[dict[str, Any]] = []


class UpdateResponse(BaseModel):
    """Response for update operations."""

    updated: bool
    id: str
    #: Non-blocking schema findings from the write pipeline (#378).
    warnings: list[dict[str, Any]] = []
    #: Fields `KBService.split_echoed_update` set aside rather than wrote:
    #: `ignored` for a key an update may never set (id, timestamps, a
    #: type's managed fields, index columns), `unchanged` for a key sent at
    #: the value Pyrite's own reading already has (an echoed read result,
    #: #561/#569 item 1) -- same split MCP `kb_update` reports. New fields
    #: with a default (`[]`, like `warnings`), so they always serialize --
    #: empty when nothing was set aside -- and an existing caller reading
    #: the response by field name sees no shape change.
    ignored: list[str] = []
    unchanged: list[str] = []
    #: ADR-0042 (#955). `changed` is false when the request changed nothing
    #: and nothing was written; `locked` is false when the KB is outside git
    #: and the file was replaced with compare-before-replace and no lock;
    #: `not_moved` says why a templated-folder field left an unpinned file in
    #: place. Defaults are the usual case, so an existing caller sees no
    #: shape change.
    changed: bool = True
    locked: bool = True
    not_moved: str | None = None


class DeleteResponse(BaseModel):
    """Response for delete operations."""

    deleted: bool
    id: str


class EntryDeleteResponse(DeleteResponse):
    """Entry deletion includes the readable links left dangling."""

    inbound_links: list[dict[str, Any]]
    inbound_link_count: int
    # Symbolic links inside the KB to the removed file, kept as they are:
    # [{"path", "target"}], KB-relative (#1262).
    links_left: list[dict[str, str]] = Field(default_factory=list)
    warnings: list[str]


class SyncResponse(BaseModel):
    """Response for index sync."""

    synced: bool
    added: int
    updated: int
    removed: int
    skipped: list[dict[str, str]] = Field(default_factory=list)
    #: KBs whose files could not be read: not synced, rows kept (#1542).
    unreadable_kbs: list[dict[str, str]] = Field(default_factory=list)
    #: How many folders it could not list in the KBs it synced: their rows
    #: kept (#1546). A count, never a path; the local CLI names them.
    unreadable_folders: int = 0
    unreadable_files: int = 0


class ErrorResponse(BaseModel):
    """Error response."""

    code: str
    message: str
    hint: str | None = None


# =============================================================================
# Web App Request/Response Models
# =============================================================================


# What `importance` accepts, for the OpenAPI document; the rule itself is
# `validate_importance`, applied by the write gate to the value as sent.
_IMPORTANCE_SCHEMA: dict[str, Any] = {"type": "integer", "minimum": 1, "maximum": 10}


class CreateEntryRequest(BaseModel):
    """JSON body for creating an entry.

    ``extra="forbid"``: the model has no free top-level fields, so a key it
    does not declare is never silently dropped. The create route also reads
    the raw body (`refuses_undeclared_keys`) to answer such a key with
    the service's own refusal -- 400 ``VALIDATION_FAILED`` naming it -- while
    the ``metadata`` envelope spelling reaches the service and is refused
    there (#1010, #1090).
    """

    model_config = ConfigDict(extra="forbid")

    kb: str
    entry_type: str = "note"
    title: str
    body: str = ""
    date: str | None = None
    # Any JSON value reaches the one rule (`Entry.validation_errors`, #1588):
    # a typed field let pydantic turn `true` into 1 and answer `10.7` with its
    # own 422. The OpenAPI document still says what is accepted.
    importance: Any = Field(None, json_schema_extra=_IMPORTANCE_SCHEMA)
    tags: list[str] = []
    participants: list[str] = []
    role: str | None = None
    metadata: dict[str, Any] = {}
    #: Allow a type the KB's kb.yaml does not declare (refused otherwise).
    allow_undeclared: bool = False


class UpdateEntryRequest(BaseModel):
    """JSON body for updating an entry."""

    model_config = ConfigDict(extra="forbid")

    kb: str
    title: str | None = None
    body: str | None = None
    # Any JSON value reaches the one rule (`Entry.validation_errors`, #1588):
    # a typed field let pydantic turn `true` into 1 and answer `10.7` with its
    # own 422. The OpenAPI document still says what is accepted.
    importance: Any = Field(None, json_schema_extra=_IMPORTANCE_SCHEMA)
    tags: list[str] | None = None
    metadata: dict[str, Any] | None = None
    content_hash: Any = Field(None, json_schema_extra={"type": "string"})
    #: A GET's `derived`, sent back: accepted and never written, named in the
    #: response's `ignored` (the maintainer's decision 1 on #2402).
    derived: Any = Field(None, json_schema_extra={"type": "object"})


class PatchEntryRequest(BaseModel):
    """Request to update a single field on an entry.

    ``op`` is ``set`` (the default: ``value`` replaces the field; ``null`` is a
    value), ``append`` or ``remove`` (``value`` is one item of the list
    ``field``, or a list of items), or ``unset`` (the key is removed with its
    own lines; ``value`` is ignored). ADR-0042 decision 1; #955, B6 P3b.
    """

    model_config = ConfigDict(extra="forbid")

    kb: str
    field: str
    value: Any = None
    op: Literal["set", "append", "remove", "unset"] = "set"
    content_hash: Any = Field(None, json_schema_extra={"type": "string"})


class EntryListResponse(BaseModel):
    """Paginated entry list response."""

    entries: list[EntryResponse]
    total: int
    limit: int
    offset: int
    #: Why a ``where`` may have matched nothing; absent when there is nothing to say.
    warnings: list[str] | None = None

    @model_serializer(mode="wrap")
    def _without_null_warnings(self, handler: Any) -> dict[str, Any]:
        out: dict[str, Any] = handler(self)
        if out.get("warnings") is None:
            out.pop("warnings", None)
        return out


class AggregateResponse(BaseModel):
    """The answer to ``agg`` on the search and list routes (ADR-0056)."""

    model_config = ConfigDict(extra="forbid")

    fn: str
    path: str
    by: list[str]
    #: ``{"key": {by-path: value}, "count", "value"}``, and for an amount the
    #: ``unit`` and ``kind`` it is in; ``refused`` says why ``value`` is null.
    groups: list[dict[str, Any]]
    #: More groups exist than are listed.
    truncated: bool
    warnings: list[str] | None = None

    @model_serializer(mode="wrap")
    def _without_null_warnings(self, handler: Any) -> dict[str, Any]:
        out: dict[str, Any] = handler(self)
        if out.get("warnings") is None:
            out.pop("warnings", None)
        return out


class EntryTypesResponse(BaseModel):
    """Response for distinct entry types."""

    types: list[str]


# =============================================================================
# Wikilinks
# =============================================================================


class ResolveBatchRequest(BaseModel):
    """Request body for batch wikilink resolution."""

    targets: list[str]
    kb: str | None = None


class ResolveBatchResponse(BaseModel):
    """Response for batch wikilink resolution."""

    resolved: dict[str, bool]


class WantedPage(BaseModel):
    """A link target that doesn't exist as an entry."""

    target_id: str
    target_kb: str
    ref_count: int
    referenced_by: list[str] = []


class WantedPagesResponse(BaseModel):
    """Response for wanted pages listing."""

    count: int
    pages: list[WantedPage]


class EntryTitle(BaseModel):
    """Lightweight entry reference for autocomplete."""

    id: str
    title: str
    kb_name: str
    entry_type: str
    aliases: list[str] = []


class EntryTitlesResponse(BaseModel):
    """Response for entry titles listing."""

    entries: list[EntryTitle]


class ResolveResponse(BaseModel):
    """Response for wikilink target resolution."""

    resolved: bool
    entry: EntryTitle | None = None
    heading: str | None = None
    block_id: str | None = None
    block_content: str | None = None


# =============================================================================
# Starred Entries
# =============================================================================


class StarredEntryItem(BaseModel):
    """A single starred entry."""

    entry_id: str
    kb_name: str
    title: str | None = None
    sort_order: int = 0
    created_at: str


class StarredEntryListResponse(BaseModel):
    """Response for listing starred entries."""

    count: int
    starred: list[StarredEntryItem]


class StarEntryRequest(BaseModel):
    """Request to star an entry."""

    entry_id: str
    kb_name: str


class StarEntryResponse(BaseModel):
    """Response for starring an entry."""

    starred: bool
    entry_id: str
    kb_name: str


class UnstarEntryResponse(BaseModel):
    """Response for unstarring an entry."""

    unstarred: bool
    entry_id: str


class ReorderStarredItem(BaseModel):
    """Single item in a reorder request."""

    entry_id: str
    kb_name: str
    sort_order: int


class ReorderStarredRequest(BaseModel):
    """Request to reorder starred entries."""

    entries: list[ReorderStarredItem]


class ReorderStarredResponse(BaseModel):
    """Response for reordering starred entries."""

    reordered: bool
    count: int


# =============================================================================
# Templates
# =============================================================================


class TemplateSummary(BaseModel):
    """Template list item."""

    name: str
    description: str
    entry_type: str


class TemplateListResponse(BaseModel):
    """Response for listing templates."""

    templates: list[TemplateSummary]
    total: int


class TemplateDetail(BaseModel):
    """Full template with frontmatter and body."""

    name: str
    description: str
    entry_type: str
    frontmatter: dict[str, Any] = {}
    body: str


class RenderTemplateRequest(BaseModel):
    """Request body for rendering a template."""

    variables: dict[str, str] = {}


class RenderedTemplate(BaseModel):
    """Rendered template output."""

    entry_type: str
    frontmatter: dict[str, Any] = {}
    body: str


# =============================================================================
# Daily Notes
# =============================================================================


class DailyDatesResponse(BaseModel):
    """Response listing dates that have daily notes."""

    dates: list[str]


# =============================================================================
# Version History
# =============================================================================


class EntryVersionResponse(BaseModel):
    """Single version history entry."""

    commit_hash: str
    author_name: str | None = None
    author_email: str | None = None
    commit_date: str
    message: str | None = None
    change_type: str | None = None


class VersionListResponse(BaseModel):
    """Response for version history."""

    entry_id: str
    kb_name: str
    count: int
    versions: list[EntryVersionResponse]


# =============================================================================
# Settings
# =============================================================================


class SettingsResponse(BaseModel):
    """Response for all settings.

    ``masked`` names the secret settings that are set; their value in
    ``settings`` is a fixed mask, never the secret itself.
    """

    settings: dict[str, str]
    masked: list[str] = []


class SettingResponse(BaseModel):
    """Response for a single setting."""

    key: str
    value: str | None


class SettingUpdateRequest(BaseModel):
    """Request to update a setting."""

    value: str


class BulkSettingsUpdateRequest(BaseModel):
    """Request to bulk update settings."""

    settings: dict[str, str]


# =============================================================================
# Collections
# =============================================================================


class CollectionResponse(BaseModel):
    """Single collection response."""

    id: str
    title: str
    description: str = ""
    source_type: str = "folder"
    icon: str = ""
    view_config: dict = {}
    entry_count: int = 0
    kb_name: str = ""
    folder_path: str = ""
    query: str = ""  # For virtual collections
    tags: list[str] = []


class CollectionListResponse(BaseModel):
    """Response for listing collections."""

    collections: list[CollectionResponse]
    total: int


class CollectionEntriesResponse(BaseModel):
    """Response for entries within a collection."""

    entries: list[EntryResponse]
    total: int
    collection_id: str


class CreateCollectionRequest(BaseModel):
    """Request body for creating a new virtual collection."""

    kb: str
    title: str
    query: str
    description: str | None = None
    icon: str | None = None
    view_config: dict | None = None
    collection_type: str = "generic"


class QueryPreviewRequest(BaseModel):
    """Request to preview a collection query without saving."""

    query: str
    kb: str | None = None
    limit: int = 20


class QueryPreviewResponse(BaseModel):
    """Response for query preview."""

    entries: list[EntryResponse]
    total: int
    query_parsed: dict  # Shows how the query was interpreted


# =============================================================================
# Blocks
# =============================================================================


class BlockResponse(BaseModel):
    """Single block from an entry."""

    block_id: str
    heading: str | None = None
    content: str
    position: int
    block_type: str


class BlockListResponse(BaseModel):
    """Response for entry blocks."""

    entry_id: str
    kb_name: str
    blocks: list[BlockResponse]
    total: int


# =============================================================================
# Web Clipper
# =============================================================================


class ClipRequest(BaseModel):
    """Request to clip a URL."""

    url: str
    kb: str
    title: str | None = None
    tags: list[str] = []
    entry_type: str = "note"
    #: Allow a type the KB's kb.yaml does not declare (refused otherwise).
    allow_undeclared: bool = False


class ClipResponse(BaseModel):
    """Response for clip operations."""

    created: bool
    id: str
    kb_name: str
    title: str
    source_url: str


# =============================================================================
# Repos
# =============================================================================


class RepoInfo(BaseModel):
    """Repository information."""

    id: int
    name: str
    local_path: str
    remote_url: str | None = None
    owner: str | None = None
    visibility: str = "public"
    default_branch: str = "main"
    is_fork: bool = False
    last_synced: str | None = None
    last_synced_commit: str | None = None
    kb_count: int = 0
    kb_names: list[str] = []
    total_entries: int = 0


class RepoListResponse(BaseModel):
    """Response for listing repos."""

    repos: list[RepoInfo]


class SubscribeRequest(BaseModel):
    """Request to subscribe to a repo."""

    remote_url: str
    name: str | None = None
    branch: str = "main"


class ForkRequest(BaseModel):
    """Request to fork a repo."""

    remote_url: str


class PRRequest(BaseModel):
    """Request to create a pull request."""

    title: str
    body: str = ""
    branch: str | None = None
