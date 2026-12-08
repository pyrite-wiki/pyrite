`task_checkpoint` and `task_decompose` now return `ENTRY_NOT_FOUND` (with `legacy_error_code: "OPERATION_FAILED"` until 0.28) when the target task is missing, instead of `OPERATION_FAILED` (#2268).
