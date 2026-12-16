# Run a research queue in a loop

Run the [`kb-research-conductor`](../.claude/skills/kb-research-conductor/SKILL.md)
loop script (`.claude/skills/kb-research-conductor/loop.sh`) to work through a
Pyrite research queue a few tickets at a time, committing each tick into git for
review.

## Bounds (checked before every tick)

Every run is bounded. `loop.sh` checks every cap **before** it starts an agent
process, so a misconfigured schedule or empty queue spends nothing:

| Bound | Flag | Default | Effect |
|---|---|---|---|
| Tick cap | `--ticks` | `3` | Runs at most `N` conductor ticks. |
| Worker cap | `--workers` | `2` | Dispatches at most `K` parallel [`kb-research-worker`](../.claude/skills/kb-research-worker/SKILL.md) agents per tick. Keep `K` small to avoid concurrent index-sync contention on the same KB. |
| Budget cap | `--budget` | `5` | Passed to the agent as `--max-budget-usd` on each tick. |
| Time cap | `--max-minutes` | `60` | Starts no new tick once `M` minutes have elapsed. |
| Stop file | `--stop-file` | `.research-stop` | Starts no new tick while this path exists. Run `touch .research-stop` to stop cleanly after the current tick, or press `Ctrl-C` to stop immediately without committing the running tick. |

The loop also stops automatically when `pyrite task list -k <queue> --dispatchable`
returns zero open tickets, or after a tick that closes nothing (`done` count did
not increase).

Each worker claims its ticket atomically with `pyrite task start` from the
`--dispatchable` list, so no two workers work the same ticket (see
[Tasks](tasks.md) for states, claims, and exclusions, and
[JSON contracts](json-contracts.md) for output shapes).

## Run the loop script

Run `loop.sh` from your workspace directory (after installing the skills into
`.claude/skills/`, as in [A wiki in 20 minutes](tutorials/a-wiki-in-20-minutes.md)):

```bash
.claude/skills/kb-research-conductor/loop.sh --queue <queue> --kb <kb> --ticks 3 --workers 2 --budget 5 --max-minutes 60
```

By default `loop.sh` runs `claude -p` (`AGENT_CMD`) with `--max-budget-usd` and
an explicit `--allowedTools` list: `pyrite`, `mktemp`, file reads and writes,
web fetch and search, sub-agents, `touch <stop-file>`, and — only when `<kb>`
and `<queue>` live in the same git work tree — the conductor's four exact git
commands (`rev-parse` on each KB, `add -- <kb-dir> <queue-dir>`, and
`commit -F <msg> -- <kb-dir> <queue-dir>`). It never grants `git push`, `reset`,
`clean`, `add -A`, or `commit -a`.

- To use another agent CLI, set `AGENT_CMD` to a wrapper command that accepts
  the prompt plus `--max-budget-usd` and `--allowedTools`.
- To replace the default tool allow-list, set `ALLOWED_TOOLS` to a
  comma-separated list.

## Schedule ticks with cron

`cron` has **no budget, tick cap, or overlap guard of its own**. Always pass
explicit `--ticks`, `--workers`, `--budget`, `--max-minutes`, and `--stop-file`
bounds to `loop.sh`, and guard against overlapping runs with a lockfile such as
`flock`:

```text
# Every 30 minutes: run at most 1 bounded tick (2 workers, $2 budget, 15 min cap).
*/30 * * * * cd /path/to/workspace && flock -n /tmp/pyrite-research.lock .claude/skills/kb-research-conductor/loop.sh --queue <queue> --kb <kb> --ticks 1 --workers 2 --budget 2 --max-minutes 15 --stop-file /path/to/workspace/.research-stop >> /tmp/pyrite-research.log 2>&1
```

To pause the cron job without editing your crontab, create its stop file
(`touch /path/to/workspace/.research-stop`); remove it when you want ticks to
resume.

## Watch progress while it runs

Poll the queue from another terminal (`watch -n 30` refreshes every 30 seconds,
or run the `pyrite task list` line once by hand) and check tick commits as they
land:

```bash
watch -n 30 pyrite task list -k <queue> --format rich
pyrite task list -k <queue> --format rich
git log --oneline
```

To stop after the tick currently in progress finishes, create the stop file
(and remove it before your next run):

```bash
touch <stop-file>
rm <stop-file>
```

## Review after a run

Inspect what each tick committed, validate the target KB, and check for blocked
or unfinished tickets:

```bash
git log --stat
pyrite qa validate <kb> --severity error
pyrite task list -k <queue> --status blocked --fields id,title
pyrite task list -k <queue> --status in_progress --fields id,title,assignee
```

- **Blocked tickets** (`--status blocked`): a worker found no usable source and
  stopped instead of guessing. Read the ticket's reason and either add a source
  hint or cancel it.
- **In-progress tickets** (`--status in_progress`): a worker exited non-zero or
  was interrupted before finishing. Because `--dispatchable` skips `in_progress`
  tickets, the loop continues on other tickets without retrying it twice; inspect
  the ticket and either finish it or reset it to `open` (see [Tasks](tasks.md)).
- **QA errors**: if `qa validate` reports errors during a tick, the conductor
  skips the commit and creates the stop file so you can fix the entries before
  starting another run.
