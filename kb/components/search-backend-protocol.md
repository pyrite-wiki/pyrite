---
id: search-backend-protocol
title: SearchBackend Protocol
type: component
kind: protocol
path: pyrite/storage/backends/protocol.py
owner: core
dependencies: []
tags:
- core
- storage
- protocol
---

The pluggable index-layer abstraction. Covers entry CRUD, full-text search, semantic/vector search, graph traversal, tags, timeline, and folder queries. Callers use the same interface for the SQLite backend, the experimental Postgres backend, and worktree overlays.

## Key Methods

**Entry CRUD**

- `upsert_entry(entry_data)` — write/update an entry and sync sub-tables (links, tags, embeddings)
- `delete_entry(entry_id, kb_name)` — remove entry and all sub-table data
- `get_entry(entry_id, kb_name)` — fetch single entry as dict

**Search**

- `search(query, ...)` — full-text search with optional type/tag filters
- `search_semantic(embedding, ...)` — vector KNN search over stored embeddings

**Graph**

- `get_backlinks(entry_id, kb_name, ..., readable_kbs=...)` — entries linking TO this entry
- `get_outlinks(entry_id, kb_name, readable_kbs=...)` — entries this entry links TO
- `get_graph_data(kb_name=..., readable_kbs=...)` — full graph nodes + edges for visualization

**Aggregation**

- `get_all_tags(kb_name)` — tag aggregation across the KB
- `get_timeline(kb_name=..., ...)` — date-ordered event listing

## Implementors

- `BaseBackend` (`pyrite/storage/backends/base_backend.py`) — abstract base for shared ORM and SQL operations
- `SQLiteBackend` (`pyrite/storage/backends/sqlite_backend.py`) — default backend using FTS5 + sqlite-vec
- `PostgresBackend` (`pyrite/storage/backends/postgres_backend.py`) — experimental backend using pgvector. Its `ensure_schema()` runs the Alembic upgrade chain and adds Postgres-specific objects.
- `OverlaySearchBackend` (`pyrite/storage/backends/overlay_backend.py`) — worktree view over the shared and diff indexes, with writes routed to the diff.

## Consumers

- `PyriteDB` (`pyrite/storage/database.py`) — delegates all index reads/writes through this protocol
- Embedding services — call `upsert_embedding` to persist generated vectors

## Related

- [[storage-layer]] — PyriteDB and the overall storage architecture
- [[document-manager]] — write-path coordinator that triggers upserts
