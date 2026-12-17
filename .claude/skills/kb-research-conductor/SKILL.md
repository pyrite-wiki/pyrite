---
name: kb-research-conductor
description: "Run one bounded tick of a Pyrite research queue: dispatch up to K kb-research-worker agents in parallel, then sync, validate and commit the target KB and the queue (explicit paths only), and report. loop.sh repeats the tick within a tick cap, a time cap, a budget and a stop file."
---

# KB Research Conductor

## Bounds

Every run is bounded. `loop.sh` (next to this file) checks each bound
**before** it starts an agent, and prints the same defaults with `--help`:

| Bound | Flag | Default | Effect |
|---|---|---|---|
| Ticks | `--ticks` | `3` | at most this many conductor ticks |
| Workers | `--workers` | `2` | at most this many workers per tick |
| Budget | `--budget` | `5` | US dollars per tick, passed to the agent as `--max-budget-usd` |
| Time | `--max-minutes` | `60` | no tick starts after this many minutes |
| Stop file | `--stop-file` | `.research-stop` | if this file exists, no tick starts |

The loop also stops when the queue has nothing dispatchable and after a tick
that closes no ticket. To stop it: `touch .research-stop` (it stops before the
next tick), or Ctrl-C (it stops now; the running tick's work stays
uncommitted for you to review).

> **Design.** Pyrite stores, indexes and validates; how agents are
> orchestrated stays out of core (P11, `kb/design.md`). This skill and
> `loop.sh` are a worked example: copy them and change them.

## What it does

One tick: pick up to K tickets, run one
[`kb-research-worker`](../kb-research-worker/SKILL.md) per ticket in parallel,
then sync, validate, commit and report. Only the conductor commits, and only
the target KB and the queue. Task states: [docs/tasks.md](../../../docs/tasks.md).

## Inputs

`<queue>` (the queue KB), `<kb>` (the target KB), `<workers>` (K, default 2),
and the tick number `<n>` if `loop.sh` gave one.

## The tick

### 1. Check the bounds

Stop and report if the stop file exists, if the tick cap is reached, or if
this list is empty (`count: 0`):

```bash
pyrite task list -k <queue> --dispatchable --fields id,title,priority
```

### 2. Take up to K tickets

Take the first `<workers>` rows. The list is already in priority order.

### 3. Dispatch the workers in parallel

Start one worker per ticket, all at once, each with its own name and ticket:

> Use the kb-research-worker skill on ticket `<id>` in queue `<queue>` for KB
> `<kb>`, as agent `w<i>`. Do not commit.

In Claude Code, each worker is a sub-agent; with another agent, each is a
separate process. A worker that loses its claim picks the next ticket itself.

> **Design.** No ticket is worked twice: `pyrite task start` is the one place
> a claim is decided, so the conductor needs no lock of its own (P8).

### 4. After every worker returns: sync, check, commit

```bash
pyrite index sync -k <kb>
pyrite qa validate <kb> --severity error
pyrite task list -k <queue> --status done --fields id,title
pyrite kb list
```

`kb list` gives each KB's `path`: those are `<kb-dir>` and `<queue-dir>`.
Find the repository each one is in:

```bash
git -C <kb-dir> rev-parse --show-toplevel
git -C <queue-dir> rev-parse --show-toplevel
```

Commit only when both print the same path: that path is `<repo>`. If either
fails, or they differ, skip the commit and say so in the report. Otherwise
write the message to `<message-file>` (the file `loop.sh` names, or one from
`mktemp`), for example `research tick 2: closed who-coined-x, what-is-y`, and
stage and commit the two directories by name, in that repository:

```bash
git -C <repo> add -- <kb-dir> <queue-dir>
git -C <repo> commit -F <message-file> -- <kb-dir> <queue-dir>
```

Every git step names `<repo>`, so it acts on the KB's repository wherever
the agent stands. Nothing else is staged or committed, changes the person
staged themselves stay staged, and the conductor never pushes. Under
`loop.sh`, these four commands, with the paths filled in, are the only git
commands the agent is allowed to run.

> **Design.** Pyrite does not replace git: each tick is one reviewable commit
> of exactly the files the workers changed (P3).

### 5. Report

```bash
pyrite task list -k <queue> --status blocked --fields id,title
```

Report: tickets closed and blocked, follow-ups opened, entries written,
`qa validate` errors, the commit (or why there is none), and whether the next
tick should run.

## When a step fails

| What you see | Next step |
|---|---|
| The dispatchable list is empty | Stop: report "queue empty". `loop.sh` stops too. |
| A worker reports `blocked` | Leave it; report the ticket and its reason. A person decides what it needs. |
| A worker exits non-zero | Leave its ticket `in_progress`, report the id and exit status, and finish the tick for the workers that succeeded. |
| `qa validate` shows errors | Do not commit. Report the ids and errors and stop the loop (`touch` the stop file named in the prompt, default `.research-stop`). |
| Not a git work tree | Skip the commit; the changes stay on disk for the person. |

## Scope and limits

- **Writes:** what the workers write, plus one commit of `<kb-dir>` and
  `<queue-dir>`.
- **Never:** push, stage anything outside those two directories, edit an
  entry itself, or run more workers than the bound.

## Running the loop

```bash
.claude/skills/kb-research-conductor/loop.sh --queue <queue> --kb <kb> --ticks 3 --workers 2
```

`loop.sh` calls `${AGENT_CMD:-claude -p}` once per tick with this skill's
prompt, `--max-budget-usd` and an `--allowedTools` list. It never skips
permission prompts: a tool not on the list is refused. Its default list allows
`pyrite`, file reads and writes, web fetch and search, sub-agents, and
`touch` on the exact stop file. For git
it allows only the four commands of step 4, each as an exact string with the
paths it resolved, and none at all when the two directories are not in one
work tree (or a path has a space). So the agent cannot push, reset, clean,
`add -A` or `commit -a`. Set `ALLOWED_TOOLS` (comma-separated) to replace the
list. For another agent, set `AGENT_CMD` to a wrapper that accepts those flags.
