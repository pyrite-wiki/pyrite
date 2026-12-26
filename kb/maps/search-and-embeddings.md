---
id: map-search-and-embeddings
title: "What does search accept, and does a write wait for embedding? Topic map: search and embeddings"
type: note
tags:
- map
- design
- search
- embeddings
- fts5
- semantic
- query
- auto-embed
---

# What does search accept, and does a write wait for embedding?

Answers "what does search accept?", "why is semantic search empty?", "does a
write wait for embedding?". Layer 2 under [[design]] (P4).

## The design today

1. Keyword search is FTS5 on SQLite and `tsvector` on Postgres; semantic
   search uses embeddings (sqlite-vec, pgvector); hybrid combines them.
   **decided** [[adr-0015]]; [[adr-0016]] is the LanceDB no-go (rejected),
   which records adopting Postgres as the second backend.
2. Every engine sits behind `SearchBackend` with one conformance suite;
   promoted filters (`fips`, `state`, status, dates) are threaded through
   backend, service, MCP and CLI. **decided** [[adr-0015]], [[adr-0026]].
3. A write with `auto_embed: true` enqueues the entry and returns; it never
   loads the model and never blocks on the network. The queue drains on
   `index embed`, `index sync`, `index build`, server startup, foreground MCP
   `kb_index_sync` with auto-embedding enabled, and `POST /api/index/sync?wait=true`.
   **decided** [[adr-0035]].
4. Semantic and hybrid searches over a KB with no embeddings return a warning that names
   `pyrite index embed` and the MCP admin tool `kb_index_sync`. **decided** [[adr-0035]].
5. Every agent-reachable list has `limit`, `offset` and `has_more`, pushed down
   to SQL; bodies are bounded and continuable. **decided** [[adr-0034]].
6. Search results are scoped to what the principal may read; a cross-KB service
   takes a `ReadScope` only the policy constructs. **decided** [[adr-0037]].
7. One query language for callers, parsed to an AST and compiled per backend;
   operators are positional and fielded terms use a closed vocabulary; syntax
   errors are structured. **proposed (deferred 2026-10-03), not built**
   [[adr-0028]]. Callers still pass FTS5 syntax through `sanitize_fts_query`.
   Two narrower pieces exist outside ADR-0028: a zero-hit keyword query of two
   or more plain terms is retried as an OR of its terms with lowercase stop
   words removed (`SearchService._relax_to_or` in
   `pyrite/services/search_service.py`), reported as
   `keyword_match: some_terms`; and `pyrite search --files` searches the
   Markdown files without the index (`pyrite/services/file_search.py`).
   ADR-0028 would add the parser, AST and per-backend compiler that hide the
   backend syntax altogether.
8. LLM query expansion is optional and provider-agnostic. **decided**
   [[adr-0007]]; the `/api/ai/expand-query` endpoint it lists was not built.
9. Search and list reads may lag the files and report when they were indexed.
   **decided** ADR-0042 decision 9.

## Invariants a test could check

- Every backend passes the same conformance tests (the shared suite
  [[adr-0016]] records adopting alongside Postgres; LanceDB itself was
  rejected there).
- With a worker attached and `auto_embed: true`, a write imports no embedding
  model, leaves the entry keyword-searchable, and records one pending row;
  `auto_embed: false` enqueues nothing ([[adr-0035]]).
- On SQLite, a filtered semantic search is filtered inside the vector query,
  so rows the filter excludes never use up the candidate budget (#194;
  `TestSemanticKnnBudget` in `tests/backends/test_backend_conformance.py`). It
  can still return fewer than `limit` rows when more than 4096 rows match
  (sqlite-vec's ceiling on `k`), when `max_distance` removes rows, or when the
  caller is scoped by readable KBs without naming a `kb_name` (that check runs
  after the vector query). An unfiltered search runs the queries it always did unless archived rows fill the nearest `k`; then it retries once with a subquery (see the component doc for the cases where that cannot help).
- Semantic search with zero embeddings yields a `warnings` entry
  ([[adr-0035]] decision 5).
- No search result carries an entry from a KB the caller cannot read
  ([[adr-0037]]; `tests/test_read_scoping_is_structural.py`).
- Every search response on the CLI, MCP and REST carries one verdict for the
  query (`match`, `match_basis`), computed by one function over the rows the
  caller may read and the same on every page; `none` still returns its rows;
  every vector row carries `similarity`, the same cosine on every backend
  (#668; `tests/test_search_match_verdict.py`,
  `tests/test_search_verdict_on_every_surface.py`, the conformance suite).
- What a search response promises is stated once, in the `search` docstring
  in `pyrite/services/search_service.py`, and attached on every surface by
  `search_response`; this map links that statement instead of copying the
  field list, so the contract cannot drift in two places.
- The query, `index embed`, the embed queue and the plugin context embed with
  `settings.embedding_model`; no `EmbeddingService` in `pyrite/` is built
  without a model name (#668; `tests/test_search_match_verdict.py`).
- Operator-shaped literals (`alex-jones`, `24-109`, `Louisiana v. Callais`)
  parse as terms; a malformed query returns a structured error, not a raw
  backend exception ([[adr-0028]], not yet testable).

## ADRs in reading order

[[adr-0015]], [[adr-0016]] (the benchmark and the seam), [[adr-0035]],
[[adr-0034]], [[adr-0026]], [[adr-0028]] (read its audit standing first: not
built). Background, not decisions: `search-failure-modes-and-agent-interface`
and `search-relevance-boost-by-entry-type` (designs, draft).

## Where the code starts

Components [[search-service]], [[embedding-service]],
[[background-embedding-worker]], [[search-backend-protocol]],
[[sqlite-backend]], [[postgres-backend]], [[query-expansion-service]]. Paths:
`pyrite/services/search_service.py` (`sanitize_fts_query`, `_relax_to_or`,
`search_response`), `pyrite/services/file_search.py` (the `--files` path),
`pyrite/services/embedding_worker.py`, `pyrite/storage/backends/` (the shared
backend code in `base_backend.py` and `overlay_backend.py`).

## Tests that pin it

`tests/backends/test_backend_conformance.py`,
`tests/test_semantic_search_warns_when_nothing_is_embedded.py`,
`tests/test_auto_embed_setting.py`, `tests/test_writes_never_block_on_embedding.py`,
`tests/test_embedding_queue.py`, `tests/test_embed_queue_debt_is_honest.py`,
`tests/test_server_write_embedding_debt.py`, `tests/test_body_bounds.py`.

## Known gaps

- [[adr-0028]] has no parser, AST or compiler; hyphens and colons still reach
  FTS5; there is no in-query `status:` filter. The backlog item for it is
  `proposed`. FTS5 syntax is meanwhile part of the documented contract: the
  `search` docstring names FTS5 column filters (`title:hawk`, `{a b}:`) as
  understood input — exactly the backend syntax ADR-0028 proposes to hide, so
  deciding later means un-promising syntax callers may already rely on.
- Semantic search is eventually consistent after a write; the queue is per
  index database, so a rebuild from files loses pending rows ([[adr-0035]]).
  A `failed` row after `max_attempts` must be legible in `index health`.
- The alpha supported-surface entry (`alpha-supported-surface`, approved
  2026-10-02) still reports 3.5 seconds per CLI call to load the local model
  and a silent failure when the semantic extra is missing.
- Not decided: whether bounded bodies apply to read-only web views
  ([[adr-0034]] open question).
