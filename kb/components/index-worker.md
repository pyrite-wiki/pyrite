---
id: index-worker
title: Index Worker
type: component
tags:
- core
- indexing
kind: service
path: pyrite/services/index_worker.py
owner: markr
dependencies: '["index_manager"]'
---

Use `IndexWorker` in `pyrite/services/index_worker.py` for a bulk index sync
or rebuild that a caller needs to follow by job ID. Use
[[background-embedding-worker]] for per-entry embedding work that can wait in
a queue until another command or the server drains it.

## Who owns an index job

`submit_sync()` and `submit_rebuild()` reuse an active job for the same
operation and KB. For a new job they commit a pending row to SQLite's
`index_job` table, start a daemon thread in the submitting process and return
the job ID. `get_job()`, `get_active_jobs()`, and `get_recent_jobs()` read the
recorded status, progress, and outcome through
`IndexWorker._row_to_dict()` (`pyrite/services/index_worker.py:IndexWorker._row_to_dict`).

`IndexWorker._ensure_table()` (`pyrite/services/index_worker.py:IndexWorker._ensure_table`)
creates the `index_job` table if missing and migrates older databases in place
(#1548) by checking `PRAGMA table_info(index_job)` and running
`ALTER TABLE index_job ADD COLUMN` for any absent `unreadable_kbs`
(`TEXT NOT NULL DEFAULT '[]'`), `unreadable_folders`
(`INTEGER NOT NULL DEFAULT 0`), or `unreadable_files`
(`INTEGER NOT NULL DEFAULT 0`) column. When `IndexWorker._run_sync()`
(`pyrite/services/index_worker.py:IndexWorker._run_sync`) completes, it records
`unreadable_kbs` as a JSON array of `{kb, error, error_code}` objects (from
`IndexManager.sync_incremental`) and `unreadable_folders` and
`unreadable_files` as integer counts alongside `added`, `updated`, `removed`,
and `completed_at`. `IndexWorker._row_to_dict()` decodes `unreadable_kbs` back
to a `list` of those objects (default `[]`) and normalizes `unreadable_folders`
and `unreadable_files` to `int` counts (default `0`).

In the REST app, `_app_get_index_worker()` in `pyrite/server/api.py` creates
the worker on first use and keeps it on `application.state.pyrite_index_worker`.
The asynchronous index endpoint submits the work there. The worker's
`on_progress` callback sends WebSocket events through the app's event loop.
MCP obtains its worker in `PyriteMCPServer._get_index_worker()`.

`wait_for_idle()` joins the threads this worker started, with a timeout per
thread. Tests call it before closing the database and removing temporary
files. The REST app's shutdown hook does not call it. A short-lived CLI
process can exit while a thread still owns a job, leaving the row behind.
See [CLI job lifetime](https://github.com/pyrite-wiki/pyrite/issues/102) and
[pending rows from exited processes](https://github.com/pyrite-wiki/pyrite/issues/1908).

## Where queued work is drained

`EmbeddingWorker` persists entries in `embed_queue`. It starts no thread.
The server awaits `settle_embed_queue()` in `_drain_embed_queue_on_startup()`,
independently of model prewarming. The synchronous REST index sync also
drains the queue. In `pyrite/cli/index_commands.py`, foreground index builds
and syncs settle queued work when embedding is enabled. `index embed` uses
`settle_embed_queue_by_kb()` to report counts by KB. For a new job, identify
the caller that will keep its thread alive or the entry point that will
drain its persisted work.
