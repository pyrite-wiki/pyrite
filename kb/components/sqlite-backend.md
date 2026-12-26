---
id: sqlite-backend
title: SQLite Backend
type: component
kind: service
path: pyrite/storage/backends/sqlite_backend.py
owner: core
dependencies:
- pyrite.storage.backends.protocol
tags:
- core
- storage
---

Default zero-dependency storage backend implementing the SearchBackend protocol against a local SQLite file. Uses FTS5 for full-text search and optional sqlite-vec for vector search, and serves as the primary persistence layer for single-user and embedded deployments.

## Implementation

- `SQLiteBackend.search()` implements FTS5 keyword search; `SQLiteBackend.search_semantic()` implements vector search via sqlite-vec when available.
- `BaseBackend` (`pyrite/storage/backends/base_backend.py`) provides `upsert_entry()`, `get_backlinks()`, `get_outlinks()`, and `get_graph_data()`.
- `BaseBackend` also defines the sub-table reconciliation helpers `_sync_tags()`, `_sync_sources()`, `_sync_links()`, `_sync_entry_refs()`, `_sync_blocks()`, and `_sync_edge_endpoints()`. `SQLiteBackend` overrides `_sync_links()`.

## Consumers

- `PyriteDB` via `ConnectionMixin` — primary consumer during all DB-backed operations

## Related

- [[search-backend-protocol]] — interface this class implements
- [[postgres-backend]] — alternative backend for multi-user deployments
- [[storage-layer]] — overall persistence architecture
