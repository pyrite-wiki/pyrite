# Coordinate tasks with people and agents

Use a registered, writable KB; this walkthrough uses `test-kb`. To initialize a dedicated task tracking KB, run `pyrite init -t task` or `pyrite init -t research-queue`. Start with
[getting started](getting-started.md). Explicit KB names keep identical task
IDs in different KBs unambiguous. Results and refusal fields belong to
[JSON contracts](json-contracts.md), rather than this walkthrough.

## Create, inspect and claim

```bash
pyrite task create "Write intro" -k test-kb
pyrite task list -k test-kb
pyrite task get write-intro -k test-kb
pyrite task claim write-intro -k test-kb --assignee alice
```

Tasks can also be scheduled with `--due-date <YYYY-MM-DD>` (`-d`) and linked to
other entries upon creation with `--link <target[:relation]>` (`-l`, repeatable).
MCP `task_create` accepts optional `due_date` and `links`.

A newly created task always starts in the `open` status. Setting a non-initial
status on creation (via `pyrite create -f status=...`, a body file's frontmatter,
MCP `kb_create`, MCP `kb_bulk_create`, or REST `POST /api/entries`) is refused; use `task claim` or `task update --status` to advance
its status.

A claim is atomic: competing agents do not both acquire an open task. Inspect
the refusal and choose another task when a claim loses the race. The following
second claim exits1; do not treat that as successful ownership.

<!-- expect-exit: 1 -->
```bash
pyrite task claim write-intro -k test-kb --assignee bob
```

## Find the tasks a worker can take now

`--dispatchable` lists the open tasks nobody holds: unassigned, not parked,
every dependency resolved, and no children (a parent's work is in its
children, which are listed instead). A park written in the file counts even
before the next `index sync`, read by the same rule as an indexed one (below,
"Park a task until a date"): a file park whose `--retest-after` date has come
is due, not parked. An index row that still says parked keeps the task out
until that sync, even if the file no longer parks it. The most
important come first, then the oldest. For a caller who may claim, every
listed task is one `task claim` accepts now. `counts` says how many tasks were left out for each reason, and
`excluded` names each open one with its reason. A dependency written
`kb:id` (the KB's full name or its shortname, as in a link) is resolved in
that KB when you may read it; a KB you may not read counts as one that does
not exist, so the task stays `blocked`. A shortname comes from `config.yaml`:
a KB added with `pyrite kb add` has none, so name it in full. `--fields` keeps only the
keys you name, plus `id` and `kb_name`. MCP `task_list` takes `dispatchable`
and `fields`; REST takes `?dispatchable=true&fields=...`.

```bash
pyrite task create "Write outro" -k test-kb --priority 8
pyrite task list -k test-kb --dispatchable --fields id,priority
```

### Assignees, parents, and direct claims

Dispatch is deliberately stricter than a direct claim. With an otherwise open,
unparked task, resolved dependencies and a readable file, these are the outcomes
for the local operator (`pyrite task claim`):

| Assignee or parent shape | Dispatchable list | Direct claim |
|---|---|---|
| Assignee absent, empty or only whitespace; no children | Listed | Accepted |
| Plain-name assignee, such as `mark`; no children | Held back: `assigned` | Accepted |
| Agent assignee, such as `agent:x`; no children | Held back: `assigned` | Accepted |
| Account assignee, such as `user:holder`; no children | Held back: `assigned` | Accepted by the local operator |
| All children resolved (`done` or `cancelled`) | Not open: derived completion | Refused: nothing left to claim |
| Some children still open | Held back: `has_children` | Accepted |

`assigned` keeps an existing assignment out of the automatic queue; `has_children`
sends workers to the children instead of their parent. These are queue exclusions,
not claim refusals. Each held-back open task appears in `excluded` with that
reason. A parent whose children are all resolved counts as `not_open` in `counts`
and does not appear in `excluded`, which contains only open tasks.

For an account-held task, the holder rule still applies outside the local
operator's CLI: a different account or an unidentified caller cannot replace a
`user:` assignee; the holder can. Dispatch excludes the assignment regardless of
who asks. The table assumes no other exclusion applies; when several do, the
listing reports its first reason, not every reason.

## Park a task until a date

A task often waits on something outside the queue: a reply, a ruling, a
person's decision, a date. `task park` records why (`--reason`), who must act
(`--kind person` for a person, `--kind external` for the world, the default)
and when to look again (`--retest-after YYYY-MM-DD`). It writes
`parked_awaiting`, `park_kind` and `retest_after` in one write and never
changes the status, so an open or an in-progress task can be parked. A new
park replaces the old one; `task unpark` removes the three keys.

Park and unpark follow the holder rule `task finish` follows. A task another
caller holds is parked or unparked only by its holder (`--by <holder>`; over
MCP the signed-in account, or `by`) or by the operator with
`--operator-override` (MCP `operator_override: true`); anyone else is refused
with `FORBIDDEN` and nothing is written. A task no one holds may be parked by
anyone. A task that is already `done` or `cancelled` is not parked (the
refusal writes nothing); it can still be unparked, to clear a stale park.

One predicate reads a park, given today's date, and every view uses it. A
task is parked when `parked_awaiting` gives a reason or `retest_after` is
set. Empty, whitespace-only and `''` reasons are not reasons, and text in the
body never parks a task:

| Park state | When |
|---|---|
| `none` | not parked |
| `parked` | waiting; no date yet, a date still ahead, or a `retest_after` that is not a date |
| `due` | an external park whose `retest_after` is today or earlier: an agent's recheck |
| `person` | `--kind person` (or a kind Pyrite does not know): never handed back to agents by date |

`--dispatchable` leaves a `parked` or `person` task out (reason `parked`). On
its date an open external park comes back in `tasks` with `recheck: true`.
Every other live task whose park is due (in progress, claimed, blocked, or
open but assigned) is listed under `due_rechecks`, so a recheck is never lost
because its task is in progress. "Due" is derived, never written: the
recheck worker unparks the task or parks it again with a new date.
`task list --parked` lists every parked task, due and person parks
included, with its `park_state`; `--unparked` lists the rest. MCP `task_list`
takes `parked: true|false`, REST `?parked=true|false`, and MCP has
`task_park` and `task_unpark` (write tier). `qa validate` reports an unknown
`park_kind`, a `retest_after` that is not a date, and a `retest_after` with no
reason (rule `task_park`) and changes nothing.

```bash
pyrite task create "Await records" -k test-kb
pyrite task park await-records -k test-kb --reason foia-response --retest-after 2099-01-01
pyrite task list -k test-kb --parked --fields id,park_state,retest_after
pyrite task unpark await-records -k test-kb
```

## Start and finish in one call

An agent working a queue makes the same walk on every task. `task start` claims
an open task and starts it in one write: the same compare-and-set as `task
claim` decides it, so a lost start exits 1 with `claimed: false`, like a lost
claim, and changes nothing. It records open → claimed → in_progress in the
task's `status_change_log` and returns the task with its body and its parent's.
Retrying `start` on a task you already claimed moves it on to in_progress. Only
the holder moves a claimed task on: if the claim changes hands meanwhile, the
retry is refused, naming who holds it now, and their claim stays.

`task finish` moves a held task to `done` in one write. Without `--walk` it
takes only a direct edge (in_progress → done, review → done); with `--walk` it
passes through every intermediate state of the task workflow and records each
edge, so no state is skipped. A refusal names the path `--walk` would take. A
task nothing holds (open) is not finished; cancel it instead.

Finish requires the caller to hold the task; operators have an explicit
override. The caller is `--by` (MCP: the signed-in account, or `by` with no
signed-in user) and must be the task's assignee; anyone else, or no caller at
all, is refused with `FORBIDDEN` and nothing is written. The operator (the
CLI, stdio MCP, an operator key) can finish a task it does not hold with
`--operator-override` (MCP `operator_override: true`); its log items record
`by: operator` and `override: true`.

Every edge is judged by the task workflow that applies to every update: the
KB's own `state_machine` where its `kb.yaml` declares one for tasks, else the
core table. `--walk` follows that same workflow, so a declared table's
intermediate states are walked and recorded too.

### The holder rule holds on every write path

The rule finish, park and unpark follow is not theirs alone: every write to a
task file meets it, whichever surface makes it (CLI `update -f` and `task
update`, MCP `kb_update` and `task_update`, REST `PATCH` and `PUT
/api/entries/{id}`, the task commands). A held task's holder-governed fields
change only through its holder, or through the operator:

- a status moving into a completed status. `done`, and any state the KB's
  declared `state_machine` makes terminal (a declared state no transition
  leaves), follows finish: holder only, and a task nothing holds is not
  completed this way. `cancelled` follows park: holder only while the task is
  held, open to anyone when nothing holds it (that is how an unheld task is
  retired);
- any park key (`parked_awaiting`, `park_kind`, `retest_after`) set or
  cleared, at the top level or under `metadata:`: holder only while held;
- the assignee of a held task, whoever it names (an account or a label).

A done or cancelled task takes no new park value; a stale one can be
cleared. A refusal is `FORBIDDEN` (403 over REST) and the file keeps its bytes.

Removing a task file follows the rule `cancelled` follows, on CLI `delete`, MCP
`kb_delete`, REST `DELETE /api/entries/{id}` and a delete in a change set:
while the file being removed names an assignee (a `done` or `cancelled` task
that still names one included), only its holder or the operator removes it,
and a task nothing holds can be removed by any caller who may write the KB.
The rule is judged on every file the delete would remove before the first
goes, and the files removed are the bytes judged: if any of them changes
before the removal, the delete is refused as `CONFLICT` (retry it). A refusal
before the first file is removed leaves every file and the entry's index row in
place; an OS error on the unlink of a later file can leave a multi-file delete
partial, answered as `STORAGE_ERROR` (not retryable) with the index row kept.

The operator is the local process (the CLI, the admin CLI, stdio MCP), a
caller on an instance with auth off, and every operator API key. A signed-in
account is never the operator, whatever its role: an admin signed in to the
web app is held to the rule like any other account. The operator passes the
generic updates without a flag; the task commands ask it for
`--operator-override`. Over the network a task whose assignee is a label (such
as `agent:worker`) is held by no account, so only the operator completes,
parks or reassigns it.

In a KB whose writes land in a change set (`landing: review`), the holder is
read from the caller's own copy of the task. That copy can be stale; a stale
holder is caught by an admin's review in the merge queue. Merging or rejecting
a change set takes the admin role (a signed-in admin, who is not the operator,
or an operator API key at that role), and the merge does not judge the task
changes again by the holder rule: the admin reading the change set is the
check.

```bash
pyrite task create "Fix typo" -k test-kb
pyrite task start fix-typo -k test-kb --assignee alice
pyrite task finish fix-typo -k test-kb --by alice --reason "Typo fixed"
pyrite task create "Fix link" -k test-kb
pyrite task claim fix-link -k test-kb --assignee bob
pyrite task finish fix-link -k test-kb --by bob --walk --reason "Link fixed"
```

## Record progress and release a stale claim

A checkpoint records work without pretending the task is complete. Reset is an
operator action for an abandoned in-progress or blocked task: it clears the
assignee and records why. It is not a routine way to steal a live agent's work.

```bash
pyrite task update write-intro -k test-kb --status in_progress
pyrite task checkpoint write-intro -k test-kb --message "Outline ready" --confidence 0.7
pyrite task reset write-intro -k test-kb --reason "Worker stopped" --operator reviewer
```

## Ticket text from a file

A long ticket, or one with backticks, `$` and quotes, belongs in a file. Save it as
`ticket.md`:

```markdown
Outline the guide.

Run `make docs` with $HOME set; keep "quotes" intact.
```

`task create` and `task update` take `--body-file <path>` (`-` reads stdin) or
`--stdin`, and write the text as the body. Give one body source only: `--body`
with `--body-file`, or `--body-file` with `--stdin`, is a usage error (exit 2).
A path that is missing or a directory is refused as for any input file (exit 1,
`NOT_FOUND` or `VALIDATION_FAILED`). A file that opens with a `---` frontmatter block is refused; `pyrite create -t task
--body-file <file>` reads frontmatter.

```bash
pyrite task create "Guide outline" -k test-kb --body-file ticket.md
pyrite task update guide-outline -k test-kb --body-file ticket.md
```

## Split work and inspect completion

```bash
pyrite task create "Publish guide" -k test-kb
pyrite task decompose publish-guide -k test-kb --child "Draft guide" --child "Review guide"
pyrite task claim draft-guide -k test-kb --assignee alice
pyrite task update draft-guide -k test-kb --status in_progress
pyrite task update draft-guide -k test-kb --status done
pyrite task claim review-guide -k test-kb --assignee bob
pyrite task update review-guide -k test-kb --status in_progress
pyrite task update review-guide -k test-kb --status done
pyrite task get publish-guide -k test-kb
```

The normal stored-state path is open → claimed → in_progress → done (or failed,
blocked or review). Follow the transition refusal rather than skipping states;
`task start` and `task finish --walk` walk the same states in one call and
record each one.
A parent's completion is derived from its children. Completing the children
makes the derived result complete without rewriting the parent's stored
status. Read both the stored status and `derived`; do not infer parent
completion from a stored status alone. `task status` is a deprecated alias;
new workflows use `task get`.

A cancelled child does not count toward its parent's completion. A parent is
complete by its children only when at least one child is `done` and every
other child is `done` or `cancelled`; one `done` child and one `cancelled`
child complete it. A parent whose remaining children are all cancelled, even a
single cancelled child, is not complete: it keeps its own status and stays in
`task list --status open`. A grandparent follows the same rule over its
children's derived completion. To close such a parent on purpose, set its
status yourself: `cancelled` is allowed from any unfinished state, and `done`
means walking claimed → in_progress → done (the `open` → `done` shortcut is
only for a parent already complete by its children). Below, `spike`, whose
only child is cancelled, reads `complete: false` with `1/1` children resolved
until it is cancelled itself; `publish-guide` stays complete after a cancelled
child is added, because its other children are done.

```bash
pyrite task create "Spike" -k test-kb
pyrite task decompose spike -k test-kb --child "Try library"
pyrite task update try-library -k test-kb --status cancelled
pyrite task get spike -k test-kb
pyrite task update spike -k test-kb --status cancelled
pyrite task create "Drop old importer" -k test-kb --parent publish-guide
pyrite task update drop-old-importer -k test-kb --status cancelled
pyrite task get publish-guide -k test-kb
```

## Dependencies and MCP equivalents

Transitive dependency traversal (`task_blocked_by`, `task_critical_path`) and
full hierarchy traversal (`task_ancestors`, `task_subtree`) are exposed by MCP.
The CLI `task get` result returns only the task's immediate `parent`, direct
`children`, and `dependencies` IDs; full multi-hop traversal from the CLI
requires repeated `task get` calls. Use full KB names for tool arguments.

| Job | CLI subcommand | MCP tool | Tier |
|---|---|---|---|
| Create | task create | task_create | write |
| List | task list | task_list | read |
| Inspect | task get | task_status | read |
| Claim | task claim | task_claim | write |
| Claim and start | task start | task_start | write |
| Finish (walk to done) | task finish | task_finish | write |
| Park until a date | task park | task_park | write |
| Unpark | task unpark | task_unpark | write |
| Update status | task update | task_update | write |
| Release claim | task reset | — (operator CLI) | — |
| Checkpoint | task checkpoint | task_checkpoint | write |
| Split | task decompose | task_decompose | write |
| Blocking dependencies | get result | task_blocked_by | read |
| Critical path | get result | task_critical_path | read |
| Parent chain (ancestors) | none (MCP only; `task get` has immediate `parent`, repeat for chain) | task_ancestors | read |
| Descendant subtree | none (MCP only; `task get` has direct `children`, repeat for subtree) | task_subtree | read |

Dependency tools include an unresolved reference as `{"id": "<reference>", "dangling": true}` in `blocked_by` or `critical_path`. A task is unblocked only when every referenced task can be read and is done or cancelled. A reference of the form `kb:id` can resolve in another readable KB by name or shortname; an id matching a task in the current KB takes precedence.

For the model behind these operations, see
[work coordination](../kb/maps/work-coordination-and-agent-teams.md).
