- **`task list --dispatchable` resolves a `kb:id` dependency in the KB it names (#1739).**
  A dependency on a task in another KB, written with that KB's full name or its shortname,
  is resolved by that task's status when the caller may read that KB; done or cancelled makes
  the dependent dispatchable. A KB the caller may not read answers as a KB that does not
  exist: the task stays `blocked`. The local CLI reads every registered KB, so an operator
  with cross-KB dependencies now sees tasks dispatchable that were `blocked` before. MCP
  `task_list` and REST `GET /api/tasks` resolve only in the KBs the caller may read.
