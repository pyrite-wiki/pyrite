---
id: task-service
title: Task Service
type: component
tags:
- core
- coordination
kind: service
path: pyrite/services/task_service.py
owner: markr
dependencies: '["kb_service"]'
---

Operative task service wrapping KBService for the coordination-task extension. Provides task-specific atomic operations: claim (CAS), decompose and checkpoint. Handles task lifecycle beyond basic CRUD — dependency-aware claiming and hierarchical decomposition into subtasks.

## The holder rule

Who may complete, park or reassign a held task lives in `pyrite/services/task_holder_rule.py`, which imports neither service. A change is judged in one place, `KBService._update`, for every update of a task, on the bytes being replaced (holder, status, park keys at the top level or under `metadata:`) against the computed result; a refusal is `Forbidden` and writes nothing. Removing a task file follows `cancelled`'s rule (`refuse_ungoverned_removal`, the same `_refuse_unless_holder` the update uses): `KBService.delete_entry` passes `_refuse_ungoverned_task_removal` as the judge to `KBRepository.delete` (through `DocumentManager.delete_entry_leaving`; storage never imports services), which reads every file it would remove once (`entry_file_state`), judges each on those bytes before the first goes, then removes them through `remove_entry_files`: a compare-and-unlink of all of them as one write under the momentary lock (`KBFiles.unlink_unchanged`). A refusal leaves every file and the index row; so does a file that changed between the judgment and the unlink (`ConflictError`, CONFLICT, retryable), so the bytes removed are the bytes judged. A lock held past the service's wait (`_LOCK_TIMEOUT`) is `StorageBusyError` (retryable) and a lock directory that cannot be used is the storage error, mapped in `delete_entry` as `_update` and `rename_entry` map them; nothing is removed. A link name is compared, not locked: the lock is its target's, and removing a link keeps the target's bytes. `finish_task`, `park_task` and `unpark_task` call `holder_rule` first for their own message and explicit `operator_override`, and pass the override down. The operator is `acting() is OPERATOR`; a signed-in account never is. `tests/test_task_file_writes_pass_the_holder_rule.py` names every publisher and remover of entry files, each imported from `entry_writer` only; `tests/test_holder_rule_holds_on_every_write_path.py` is the surface matrix. User-facing statement: `docs/tasks.md`, "The holder rule holds on every write path".

## Derived completion

A parent task's completion is computed, never written (ADR-0042 decision 4, ADR-0045 decision 7). `derive_completion(rows)` in `pyrite/models/task_completion.py` (re-exported by `task_service.py`) is the one function that decides it; `TaskService.derived_completion(kb)` reads the KB's rows once and calls it, and `derived_for(kb, id)` returns one task's value. Every reader attaches it under `derived`, beside the file's own `status`:

```
"derived": {"completion": {"complete": bool, "basis": "status" | "children",
                           "children": int, "children_complete": int},
            "effective_status": str,
            "parent_missing": bool}
```

- A terminal status the file holds decides: `done`/`cancelled` are complete even with open children, `failed` is not. Otherwise a task with children is complete when every child is (a grandparent is complete when its whole subtree is).
- `effective_status` is the file's status, except that a task complete by its children is `done`. **Every status filter matches it** (maintainer, 2026-10-03): `list_tasks` (so `task list`, MCP `task_list`, `GET /api/tasks`, the web worklist and the investigation conductor's drain check), and every storage query that compares `status` — `find_by_status`, `find_by_assignee`, `find_overdue`, keyword and semantic search, `list_entries`/`count_entries` and the QA queue — through `pyrite/storage/effective_status.py`, which applies `derive_completion`'s answer as a SQL expression so paging stays exact. `tests/test_effective_status_everywhere.py` walks every MCP, REST and CLI `status` parameter and fails on one nobody classified.
- **A claim decides on the file.** `KBService.claim_entry` reads the status and assignee it judges from the task's file, and its write (`_update(precondition=...)`) checks them again on the bytes it replaces, so a stale index row cannot hand a held task to a second claimer. The compare-and-swap on the index row is kept as the mutex, not the record: outside a git work tree `publish_entry_text` compares and replaces with no lock, so the row's swap is what gives one winner there. A row that loses the swap is believed only when its `content_hash` is the file's (a claim in flight), and is then never rewritten by a claim, only reported; otherwise it is behind the file, is rebuilt from it, and the swap runs once more. Every row write on the claim path is conditional on the row the call read (`_rebuild_claim_row`: a guard statement takes the row's write lock and checks status, assignee and content_hash, or inserts only if no row exists; `_undo_claim_swap` only while the row is still this claim's swap), so no claim undoes another claimer's swap. The row an update stores after its publish (a claim's, a reset's, any update's) is decided under the index's write lock on the file as it is then (`_update` → `_index_published_row`): a row already built from the file's bytes is left alone (a claim's swap in flight on a reset's file is one), the update's own row is stored while the file still holds its bytes, and otherwise the row is rebuilt from the file, so a reset whose row write lands after a racing claim cannot put `open` back over it (#2074, fix round 2). Known gaps: a row left at the new status with the file's hash by a claimer that died between swap and write (or the `open` row the sync race below leaves) is believed, so claims on it are refused, until the task's file is next written or `pyrite index build` rewrites every row (a plain `index sync`, `--verify` included, skips it because its hash matches); and `index sync` can overwrite a claim made while it ran (`tests/test_task_claim_concurrency.py::TestIndexSyncRacingAClaim`, a strict xfail). Tests: `tests/test_task_claim_concurrency.py`.
- **Claims:** `KBService.claim_entry` refuses a task that is complete by its children (`_refuse_claim_of_complete_task`), with the reason; it asks the same function. `task update -s claimed` is a status edit, not a claim, and stays allowed so a person can walk a parent to an explicit `done`.
- Only tasks count as children; any entry may be a parent. A `parent` that names no entry in the KB is `parent_missing`, never an error. `parent` cycles count as not complete. The walk is iterative (as is `get_subtree`): a 1,500-deep chain once raised RecursionError and failed `task list` for the whole KB.
- Readers: `list_tasks`, `get_subtree`, `get_ancestors`, `claim_entry`, CLI `task get`/`task decompose`, MCP `task_status`/`task_decompose`. Tests: `tests/test_derived_task_completion.py` (every entry point x every tree shape, literal expectations; reads write nothing; a deep chain) and `tests/test_after_save_hooks_write_no_other_entry.py` (no after_save hook writes another entry; a planted rollup proves the check catches one).

The `_parent_rollup` after_save hook and `rollup_parent` that used to write the parent's `status: done` are deleted. Files where it already wrote `done` keep it.
