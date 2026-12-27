---
name: kb-research-worker
description: "Work one research ticket from a Pyrite task queue into a target KB: orient, pick, start (an atomic claim), research, write sourced entries, verify they indexed, close the ticket with evidence, and open follow-up tickets. Never commits."
---

# KB Research Worker

Use this skill to run **one tick on one ticket**: a question in a research
queue becomes sourced entries in a target KB. The queue is a Pyrite KB made by
`pyrite init -t research-queue -p <dir> --name <queue>`; each ticket is a `task` with a `target_kb`,
a `question` and `sources_wanted`. To run several workers in a loop, use
[`kb-research-conductor`](../kb-research-conductor/SKILL.md), which calls this
skill once per worker.

Task states and claim rules: [docs/tasks.md](../../../docs/tasks.md). Output
and error shapes: [docs/json-contracts.md](../../../docs/json-contracts.md).
Sourcing and fabrication rules for entries:
[`kb-lifecycle`](../kb-lifecycle/SKILL.md), "Known Risk: Subagent Fabrication"
and "Stage 1: Research First". Pyrite's design:
[kb/design.md](../../../kb/design.md).

## Inputs

- `<queue>`: the queue KB's name. `<kb>`: the target KB's name (the ticket's
  `target_kb`). `<agent>`: your worker name, for example `w1`.
- `<id>`: a ticket id, if you were given one. Otherwise step 2 picks one.
- A follow-up limit, default **2** new tickets per tick.

## Scope and limits

- **Writes only** new entries in `<kb>` and the ticket files in `<queue>`.
- **Never** `git add`, `git commit` or `git push`; never delete or rename an
  entry you did not write in this tick; never edit another KB or a file
  outside `<kb>` and `<queue>`; never hand-edit frontmatter. Scratch body
  files go in a scratch directory outside the repository (`mktemp -d`).
- **Never writes a claim without a source.** Material you could not verify is
  written with `research_status: draft` (or `stub`) and says "unverified".

## The tick

Run the steps in order. Each command prints JSON; read it before the next step.

### 1. Orient

```bash
pyrite orient -k <kb> --detail brief
pyrite orient -k <queue> --detail brief
pyrite qa checkers -k <kb>
```

Read the target KB's types, fields, `guidelines` and `ai_instructions` from
`orient`, and the rubric from `qa checkers`. Write to that schema.

### 2. Pick

Given `<id>`, skip to step 3. Otherwise take the **first row** of:

```bash
pyrite task list -k <queue> --dispatchable --fields id,title,priority
```

The list holds only open, unassigned, unparked, unblocked tickets with no
children, highest priority first, so its first row is the next ticket.

### 3. Start

```bash
pyrite task start <id> -k <queue> -a agent:<agent>
```

`claimed: true` and `status: in_progress` mean the ticket is yours. The reply
carries the ticket's body and its parent's: that is your question.

> **Design.** The claim and the state change are one write, decided in one
> place, so two workers can never both hold a ticket (P8, `kb/design.md`).

### 4. Research

Search the target KB and its neighbours before the web, so you link to what
exists and do not write a duplicate:

```bash
pyrite search "<query>" -k <kb> --fields id,title
pyrite search "<query>" --fields id,title
```

Then use sources you can fetch without keys (public pages, papers, archives).
Note each source's URL and what it supports.

### 5. Write

Write each body to a file in your scratch directory. The source comes first,
so content entries can link to it. Drop any `-f` field the type does not
declare (orient lists them).

```bash
pyrite create -k <kb> -t <source-type> --title "<source-title>" --body-file <source-body-file> -f url=<url>
pyrite create -k <kb> -t <type> --title "<title>" --body-file <body-file> --link <source-id> -f research_status=draft
```

Link existing entries in the body with `[[entry-id]]`, or `[[other-kb:entry-id]]`
for another KB; for a file you wrote with full frontmatter, use
`pyrite add <file> -k <kb>`. Each `create` returns the new `entry_id`.

> **Design.** Every write goes through one path that checks the KB's schema
> and either does what was asked or nothing (P3, P6). A link into another KB
> is derived as a backlink there; its files are never touched (P4).

### 6. Verify

```bash
pyrite index sync -k <kb> --confirm <source-id> <entry-id>
pyrite qa validate <kb> --severity error
```

`index sync --confirm` must exit 0: every named entry is indexed and
searchable (exit 3 names the one that is not). `qa validate` must show no
issue for your ids. If it exits 1, ignore issues on other workers' ids and
KB-wide issues with no entry id, such as `index_out_of_date` while another
worker's write is landing.

> **Design.** The files are the KB; the index catches up with them. `--confirm`
> is how a writer knows the catch-up happened (P1, P5).

### 7. Close

```bash
pyrite task checkpoint <id> -k <queue> -m "<finding>" --confidence <confidence> -e <kb>:<entry-id> -e <kb>:<source-id>
pyrite task finish <id> -k <queue> --by agent:<agent>
```

The checkpoint is the human note and the evidence; `finish` moves the ticket
to `done` in one write. Close as `done` only when the entries answer the
question with sources.

> **Design.** The ticket file keeps its own audit log (who, when, which
> entries), so a person can check every claim from the queue (P3, P5).

### 8. Follow up

Open at most the follow-up limit of new tickets, one question each:

```bash
pyrite task create "<follow-up-question>" -k <queue> --link <id>:follows --field target_kb=<kb> --priority <priority>
```

### 9. Report

```bash
pyrite task get <id> -k <queue>
```

Report the ticket id and final status, the entries written (`<kb>:<id>`), the
follow-ups opened, and what you could not source. Leave the changes
uncommitted: the person, or the conductor, reviews and commits them.

## When a step fails

| What you see | Next step |
|---|---|
| `task start` exits 1 with `claimed: false` (a lost claim) | Another worker took it. Return to step 2 and take the next first row; after three lost claims, stop and report. |
| An empty list at step 2 (`count: 0`) | Nothing to work. Stop and report "queue empty"; do not create tickets to fill it. |
| `SCHEMA_VIOLATION` on `create` | Nothing was written. Read `errors` (each names the field, the rule and the allowed values), fix that value, and run the same `create` again. |
| `ENTRY_EXISTS` on `create` | Another worker or an earlier tick wrote that id. `pyrite get <entry-id> -k <kb>`: if it covers your finding, link to it instead; otherwise choose a more specific title. Never overwrite it. |
| No source found for the question | Write nothing unsourced. `pyrite task update <id> -k <queue> --status blocked --reason "<what is missing>" --by agent:<agent>`; the ticket ends `blocked`, never `done`. |
| `index sync --confirm` exits 3 | Read the named entry's findings, fix it with `pyrite update <entry-id> -k <kb> -f <field>=<value>`, and verify again. |
