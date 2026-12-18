---
id: postgres-backend
title: PostgreSQL Backend
type: component
kind: service
path: pyrite/storage/backends/postgres_backend.py
owner: core
dependencies:
- pyrite.storage.backends.protocol
- psycopg2
- pgvector
tags:
- core
- storage
---

> **Experimental backend.** `ensure_schema()` upgrades existing Postgres databases through Alembic on startup. See [[schema-migrations]] for the upgrade path and its tests. Pyrite reports the backend's experimental status once per process on stderr and in the server log. Set `PYRITE_POSTGRES_EXPERIMENTAL_ACK=1` to silence the notice.

Experimental multi-user backend, not yet selectable in 0.25.x (nothing builds it outside the tests and benchmarks), implementing the SearchBackend protocol against PostgreSQL. Uses tsvector for full-text search and pgvector for semantic search, and is conditionally imported only when its dependencies are available.

Semantic search is an exact nearest-neighbour scan over the rows the filters admit, sorted on `(embedding <=> :vec) + 0, kb_name, id` so no index can serve it ([#1401](https://github.com/pyrite-wiki/pyrite/issues/1401)). `entry.embedding` has no index: alembic revision 013 drops the HNSW index `idx_entry_embedding` that `ensure_schema` built before 0.26.5, and nothing creates it again ([#1822](https://github.com/pyrite-wiki/pyrite/issues/1822)).

## Key Methods / Classes

- Same public surface area as `SQLiteBackend` (full SearchBackend protocol)
- Uses SQLAlchemy Session internally for query construction and connection pooling
- `upsert_entry()`, `search()`, `search_semantic()`, `get_backlinks()`, `get_outlinks()`, `get_graph_data()`, and sub-table sync methods

## Consumers

- None in 0.25.x: `PyriteDB` always builds `SQLiteBackend`, and the `search_backend` and `database_url` settings are read nowhere. Today only the conformance tests (`tests/backends/`) and `benchmarks/run_all.py` construct it.

## Related

- [[search-backend-protocol]] — interface this class implements
- [[sqlite-backend]] — default single-user backend
- [[storage-layer]] — overall persistence architecture
