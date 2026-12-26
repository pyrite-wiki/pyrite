---
id: entry-writer
title: Entry Writer
type: component
tags:
- core
- storage
importance: 5
kind: module
path: pyrite/storage/entry_writer.py
owner: core
---

The entry-file publishing API, backed by `KBFiles` in `pyrite/utils/kb_files.py`. It does not decide what the bytes are ([[file-operations]] does); it decides how they reach the disk without losing a concurrent change: compare the file with the bytes the change was computed on, replace it under a momentary lock, or refuse and write nothing.

The invariants it keeps are [[adr-0042]] decision 10 (writes are optimistic: merge against the base, lock only the instant of replace, and its amendments 10a), decision 12 (every write of an entry file goes through this path) and decision 13 (a create refuses an existing target). The module docstring states the behaviour in a KB outside git (no lock, `locked: false` in the result).

## Public functions

- `publish_entry_text(path, text, *, expect, root, lock_timeout=LOCK_TIMEOUT)` replaces the file only if it still contains `expect`, otherwise raising `FileChanged`. It returns whether it ran under the lock.
- `create_entry_text(path, text, *, root)` writes to a new path, raising `FileExistsError` if occupied. `KBFiles.write_bytes` enforces exclusivity at publication with `expect=ABSENT`.
- `move_entry_text(src, expect, dst, text, *, root, lock_timeout=LOCK_TIMEOUT)` publishes to an unused destination and removes the source only if its bytes still match, under a single lock covering both paths in a git work tree.
- `entry_file_state(path, *, root)` captures the state used to check a removal. `remove_entry_files(expected, *, root, lock_timeout=LOCK_TIMEOUT)` removes the names only if they still match their captured states.
- `updated_at_stamp(old, raw=None)` and `raw_scalar(yaml_text, key)` support preserving the timestamp spelling ([[adr-0042]] decision 7). `FileChanged` is re-exported from `pyrite/utils/atomic_write.py`.

## Who calls it

- `KBService` publishes updates and creates new entries (`pyrite/services/kb_service.py`).
- `KBRepository.save` creates entries; `KBRepository.rename` publishes in place and rewrites links (see [[kb-repository]]).
- Schema migration (`pyrite/services/schema_service.py`) and the software-kb `migrate-standards` command (`extensions/software-kb/src/pyrite_software_kb/cli.py`) also use this API.
- `ids pin` reaches the same `KBFiles.write_bytes` implementation directly from `id_pin_service._write_pin`. The writer ratchet in `tests/test_entry_file_writers_are_one_function.py` has no outstanding entries in `ENTRY_FILE_WRITERS_NOT_YET_CONVERTED`.

## Related

- [[file-operations]] — computes the text this module publishes
- [[kb-repository]], [[kb-service]], [[document-manager]]
- [[adr-0042]]
