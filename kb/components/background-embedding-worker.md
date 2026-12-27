---
id: background-embedding-worker
title: Background Embedding Worker
type: component
kind: service
path: pyrite/services/embedding_worker.py
owner: core
tags:
- core
- service
- ai
---

SQLite-backed embed_queue plus EmbeddingWorker. Despite the name it is a **queue, not a thread**: constructing one is a CREATE TABLE IF NOT EXISTS (~50 ms cold, zero threads spawned, no torch imported), and process_batch()/drain() are plain synchronous methods a caller must invoke.

Under ADR-0035 every write with auto_embed: true goes through KBService._auto_embed, which builds a worker lazily and enqueues one pending row; a write never loads the embedding model. That is what makes a fresh install usable (#13) -- the entry is keyword-searchable immediately and the embedding is owed, not skipped.

`sync_and_settle` runs foreground sync for MCP `kb_index_sync`, CLI `pyrite index sync` and REST `POST /api/index/sync?wait=true`. It can drain queued writes even when no files changed. REST only drains the queue. MCP and the CLI can also embed newly indexed files.

These paths share `settle_embed_queue_by_kb` with `pyrite index embed`. Server startup and `pyrite index build` use `settle_embed_queue`, which sums the same per-KB counts. Checking an empty queue takes one indexed count and builds no EmbeddingService, so startup can drain it even with `prewarm_embeddings` off.

Two invariants keep embed-status honest. A row leaves the queue only when embed_entry returns truthy: a False return (entry absent from this database, empty body, sqlite-vec missing) raises EmbedRefused and the row is retried, because counting a non-raising False as success deleted work that was never done. And KBService refuses to queue through an overlay/worktree DB, whose writes land in a diff database while embed_queue lives on main -- such a row would name an entry the drain cannot reach.

Draining runs before EmbeddingService.embed_all on the CLI paths, never after: a queued row means the entry changed, and only the drain re-embeds it through upsert_embedding (which replaces the vector); embed_all(force=False) skips anything that already has a vector, stale or not.

For bulk sync and rebuild jobs, [[index-worker]] describes the thread owner,
job status and shutdown behavior.
