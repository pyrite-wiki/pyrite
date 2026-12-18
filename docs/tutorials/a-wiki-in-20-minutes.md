# A wiki in 20 minutes, at AI speed

In twenty minutes you install Pyrite, clone a collection of 26 knowledge bases about agile, lean and systems thinking, edit one of its files by hand, start a new knowledge base for Ward Cunningham (the inventor of the wiki), track research about him as tickets, and do one research step yourself, with the same commands an agent's research tick uses. Every output you see is on this page.

<!-- This page is a test. scripts/run_tutorial.py runs every bash block below in order, in a throwaway HOME, in CI and in scripts/release.py, and checks the answers the page promises (the "runner:" comments say which). Steps marked "Ask your agent" use runner: seed fixtures so every command after them still runs for real. -->

**You need:**

- macOS or Linux, `git`, and Python 3.11 or newer.
- About 200 MB of disk for the collection.
- For the agent steps only: a terminal coding agent with its own subscription or API key (Claude Code is the tested example; any agent that can run shell commands works). Pyrite needs no key, and neither do the sources the research uses. Every step without an agent runs as written.

**Safety.** Work in one folder, `wiki-tutorial`. The new knowledge bases are git repositories from the moment they exist, so before you commit you can see everything an agent wrote: `git status --short` lists the files it added (new files, which `git diff` does not show), and `git diff` shows its changes to files that were already there. Install the agent skills into this folder (`./.claude/skills`), not globally, and keep your agent's permission prompts on.

**Licence.** The demo collection is CC BY-SA 4.0 ([`pyrite-wiki/pyrite-kb-demo`](https://github.com/pyrite-wiki/pyrite-kb-demo)). Quote sources sparingly.

**How long it takes.** Measured on macOS in a fresh Python 3.13 virtual environment on `v0.27.0` (recorded 2026-12-11 in `feedback/2026-12-11-hallway-flagship-tutorial-027.md`): about 2 minutes of shell steps (26 s install, ~53 s for cloning and indexing the 26-KB demo collection, ~28 s for Pyrite CLI and git commands) and about 21 minutes across the three fresh coding-agent sessions (Act 2.2 schema rewrite ~2 min, Act 2.5 first-pass population of 15 sourced entries ~13.5 min, Act 5.1 one worker tick ~6 min; roughly 8 minutes of human attention while the agent works). Exact per-step timings and token counts live in the dated feedback record.

Each step is one command block or one prompt, then what you should see, then what to do if you see something else. Each "Why" line names the principle in [`kb/design.md`](../../kb/design.md), Pyrite's design on one page, that makes the step work.

---

## Act 1: A collection you can search, and edit by hand

### 1. Install Pyrite

```bash
pip install "pyrite[cli] @ git+https://github.com/pyrite-wiki/pyrite@v0.27.0"
pyrite --version
```

```text
0.27.0
```

If `pip` refuses to install into your system Python, make a virtual environment first (`python3 -m venv .venv`, then `source .venv/bin/activate`) and run the block again.

### 2. Clone the collection and index it

```bash
mkdir wiki-tutorial
cd wiki-tutorial
# Pinned collection: --branch <tag> is added here once the demo is tagged (#1670).
git clone https://github.com/pyrite-wiki/pyrite-kb-demo.git
pyrite kb discover pyrite-kb-demo --add
pyrite index build --no-embed
```

<!-- runner: expect-text "already_registered": false -->
<!-- runner: expect-text "name": "poppendiecks" -->
<!-- runner: expect-text Index build complete -->

```text
{
  "discovered": [
    {
      "name": "meadows",
      "type": "intellectual-biography",
      "path": ".../wiki-tutorial/pyrite-kb-demo/meadows",
      "already_registered": false
    },
    ...
  ]
}
  ✓ agile: ... entries
  ✓ poppendiecks: ... entries
  ...
Index build complete.
```

`kb discover --add` registers each knowledge base and indexes its files, which takes under a minute or two; `pyrite index build` then rebuilds the whole index once more (`--no-embed` skips the vectors for semantic search, which this page does not need). If `kb discover` lists nothing, check that you ran it from `wiki-tutorial`, the folder that holds `pyrite-kb-demo`.

**Why this works ([`kb/design.md`](../../kb/design.md), Principles 1 and 4: *The files are the KB*; *Derive; do not write*):** every knowledge base is a folder of Markdown files with a `kb.yaml`. The index in `~/.pyrite` is derived from them: delete it and `pyrite index build` makes it again.

### 3. Search every knowledge base at once

```bash
pyrite search "technical debt" --fields id,kb_name
```

<!-- runner: expect-ids agile:technical-debt agile:ward-cunningham agile:refactoring poppendiecks:build-integrity-in -->

```json
{
  "query": "technical debt",
  "count": 20,
  "results": [
    {"id": "technical-debt", "kb_name": "agile"},
    {"id": "ward-cunningham", "kb_name": "agile"},
    {"id": "refactoring", "kb_name": "agile"},
    {"id": "the-phoenix-project", "kb_name": "devops"},
    {"id": "definition-of-done", "kb_name": "agile"},
    {"id": "build-integrity-in", "kb_name": "poppendiecks"},
    ...
  ],
  ...
}
```

The hits come from several knowledge bases (`agile`, `devops`, `poppendiecks`, `anderson`, `reinertsen`, ...). If you see `"count": 0`, the index build in step 2 did not finish: run `pyrite index build --no-embed` again.

**Why this works (Principle 4):** one index covers every registered folder, so one search spans them all; `-k <name>` narrows it to one.

### 4. Let a knowledge base explain itself

```bash
pyrite orient -k poppendiecks --detail brief
pyrite qa checkers -k poppendiecks
```

<!-- runner: expect-text "kb": "poppendiecks" -->
<!-- runner: expect-text "kb_type": "intellectual-biography" -->
<!-- runner: expect-text KB-level rubric -->

```text
{
  "kb": "poppendiecks",
  "description": "Intellectual biography of Mary Poppendieck and Tom Poppendieck ...",
  "kb_type": "intellectual-biography",
  "types": [
    {"type": "person", "count": 19},
    {"type": "writing", "count": 16},
    {"type": "concept", "count": 15},
    ...
  ],
  ...
}

System rubric (4 items):
    "Entry has a descriptive title" → descriptive_title
    ...
KB-level rubric (6 items):
    "Entry traces the TPS-to-software translation for relevant concepts"
    ...
```

`orient` is the one call an agent makes before it writes anything: types, fields, tags and guidelines. `qa checkers` lists the knowledge base's own rubric. If `orient` says the knowledge base is not found, run step 2's `pyrite kb discover` line again.

**Why this works ([`kb/design.md`](../../kb/design.md), Principles 6 and 7: *Types give structure*; *The operator owns everything that is not an entry*):** the types, guidelines and rubric live in `poppendiecks/kb.yaml`, a file you own and can edit, not in Pyrite.

### 5. Edit a file by hand

Any editor will do. To keep the step copy-pasteable on macOS and Linux alike, this one appends a line:

```bash
echo "Handnote: I added this line by hand." >> pyrite-kb-demo/agile/people/ward-cunningham.md
pyrite get ward-cunningham -k agile --fields id,body
```

<!-- runner: expect-text Handnote: I added this line by hand. -->

```json
{
  "id": "ward-cunningham",
  "body": "Ward Cunningham is one of the most consequential software developers ... Handnote: I added this line by hand.",
  ...
}
```

`pyrite get` reads the file, so the edit is there at once. If the line is missing, check that the `echo` ran from `wiki-tutorial`.

**Why this works ([`kb/design.md`](../../kb/design.md), Principles 2 and 5: *Pyrite is additive*; *The file decides*):** a hand edit is a first-class edit. A single-entry read reads the file as it is now.

### 6. Let the index catch up

```bash
pyrite index sync -k agile
```

<!-- runner: expect-text Sync complete -->
<!-- runner: expect-text Updated: 1 -->

```text
Sync complete:
  Added: 0
  Updated: 1
  Removed: 0
```

If `Updated` is `0`, the file did not change: go back to step 5.

### 7. Search for the new word

```bash
pyrite search "handnote" -k agile --fields id,kb_name
```

<!-- runner: expect-ids agile:ward-cunningham -->

```json
{
  "query": "handnote",
  "count": 1,
  "results": [
    {"id": "ward-cunningham", "kb_name": "agile"}
  ],
  ...
}
```

Run before the sync in step 6, this search finds nothing and warns `index may be stale for: agile`: search reads the index, and the index catches up with the files when you sync. If it finds nothing now, run step 6 again.

**Why this works ([`kb/design.md`](../../kb/design.md), "What Pyrite is not": *not a database with instant indexes*):** a search may lag a hand edit until the next sync. A read never does.

### 8. Put the file back

```bash
git -C pyrite-kb-demo restore agile/people/ward-cunningham.md
pyrite index sync -k agile
git -C pyrite-kb-demo status
```

<!-- runner: expect-text Updated: 1 -->
<!-- runner: expect-text nothing to commit, working tree clean -->

```text
Sync complete:
  Added: 0
  Updated: 1
  Removed: 0
On branch main
Your branch is up to date with 'origin/main'.

nothing to commit, working tree clean
```

Restoring the file restored the knowledge base: after the sync, `pyrite search "handnote" -k agile` finds nothing again. If `git status` lists a change, run the `restore` line again. The rest of the page leaves the collection's files untouched.

---

## Act 2: A new knowledge base for Ward Cunningham

The collection has an entry about Cunningham in `agile`, but no knowledge base of his own. You make one next to the collection, not inside it.

### 1. Start from a sibling's schema

```bash
git init cunningham
cp pyrite-kb-demo/poppendiecks/kb.yaml cunningham/kb.yaml
```

<!-- runner: expect-text Initialized empty Git repository -->

```text
Initialized empty Git repository in .../wiki-tutorial/cunningham/.git/
```

`poppendiecks/kb.yaml` is an intellectual biography like the one you are about to write. If `cp` cannot find it, you are not in `wiki-tutorial`.

### 2. Rewrite the schema for Cunningham

**Ask your agent:**

```text
Read the knowledge base schema in cunningham/kb.yaml, which I copied from the sibling knowledge base poppendiecks, and run `pyrite orient -k poppendiecks --detail brief` to see how that schema is used. Then rewrite cunningham/kb.yaml for Ward Cunningham, the inventor of the wiki: set `name: cunningham`, and rewrite `description`, `guidelines`, `goals` and `evaluation_rubric` for him, following the pattern of the poppendiecks file. Keep the `research_status` values `[stub, partial, draft, complete]`. Show me the finished file and wait for my reply before you write any entry. Edit only cunningham/kb.yaml. Do not commit, do not push, and do not touch pyrite-kb-demo.
```

This step edits one file, in this folder, and takes a minute or two; open `cunningham/kb.yaml` and read it before you go on (the file is new to git, so `git diff` shows nothing yet). When your agent asks to run `pyrite` or to read a file, allow it; keep the permission prompts on.

Or do it by hand in an editor: set `name: cunningham`, rewrite `description`, `guidelines`, `goals` and `evaluation_rubric` for Cunningham, and keep the `research_status` values `[stub, partial, draft, complete]`. The finished file this page is tested with is [`tests/fixtures/tutorials/a-wiki-in-20-minutes/schema/kb.yaml`](../../tests/fixtures/tutorials/a-wiki-in-20-minutes/schema/kb.yaml).

Without an agent, copy that finished file into place (Act 3 fetches the same copy of Pyrite; if `pyrite/` already exists, skip the `git clone` line):

```text
git clone https://github.com/pyrite-wiki/pyrite.git --depth 1
cp -r pyrite/tests/fixtures/tutorials/a-wiki-in-20-minutes/schema/. cunningham/
```

In CI, the tutorial runner puts the same file in place:

<!-- runner: seed tests/fixtures/tutorials/a-wiki-in-20-minutes/schema cunningham -->

If your agent's file differs from that one, that is expected; the next steps rely only on `name: cunningham` and on `research_status` being a `select` with those four values.

### 3. Register the new knowledge base

```bash
pyrite kb discover cunningham --add
pyrite orient -k cunningham --detail brief
```

<!-- runner: expect-text "name": "cunningham" -->
<!-- runner: expect-text "total_entries": 0 -->

```text
{
  "discovered": [
    {
      "name": "cunningham",
      "type": "intellectual-biography",
      "path": ".../wiki-tutorial/cunningham",
      "already_registered": false
    }
  ]
}
{
  "kb": "cunningham",
  "description": "Intellectual biography of Ward Cunningham: the inventor of the wiki ...",
  "kb_type": "intellectual-biography",
  "total_entries": 0,
  ...
}
```

If the name comes back as `poppendiecks`, the `name:` line in `cunningham/kb.yaml` was not changed: fix it and run the block again.

### 4. See a bad value refused

<!-- runner: expect-exit 1 -->

```bash
pyrite create -k cunningham -t concept --title "Wiki" -f research_status=finished
```

<!-- runner: expect-text SCHEMA_VIOLATION -->
<!-- runner: expect-text ['stub', 'partial', 'draft', 'complete'] -->

```json
{"outcome": "error", "errors": [{"field": "research_status", "rule": "field_select", "expected": ["stub", "partial", "draft", "complete"], "got": "finished", "origin": "field", "severity": "error"}], "error": "Invalid concept for KB 'cunningham': research_status: 'finished' is not one of ['stub', 'partial', 'draft', 'complete']", "error_code": "SCHEMA_VIOLATION", "retryable": false}
```

The command exits `1` and writes nothing: `ls cunningham` still shows only `kb.yaml`. If it succeeded instead, `research_status` is not a `select` field in your `kb.yaml`.

**Why this works ([`kb/design.md`](../../kb/design.md), Principles 3 and 8: *A write does what was asked, loses nothing, and reports it*; *Each rule lives in one place*):** every write, by a person or an agent, goes through one path that checks the schema in `kb.yaml`. A write does what was asked or nothing, and the refusal names the allowed values.

### 5. Populate it with an agent

**Ask your agent:**

```text
Follow the "First pass" section of the kb-lifecycle skill (https://github.com/pyrite-wiki/pyrite/blob/dev/.claude/skills/kb-lifecycle/SKILL.md) to populate the knowledge base cunningham, which is registered with Pyrite. Write at most 15 entries, and at least 10. Research first, using only public sources you can fetch without a key. Write a `source` entry for every factual claim, and mark anything you could not verify as "unverified" with `research_status: draft`. Link the entries into the existing knowledge bases agile, poppendiecks and weinberg where they relate, for example the debt metaphor to [[agile:technical-debt]]. Run `pyrite qa validate cunningham` and `pyrite index sync` when you finish, and report what you wrote and what you could not verify. Write only inside cunningham/. Do not commit, do not push, and do not edit any file of pyrite-kb-demo.
```

The [`kb-lifecycle`](../../.claude/skills/kb-lifecycle/SKILL.md) skill researches first, writes sourced entries, and links them into the existing knowledge bases. This is the longest agent step: a few minutes of mostly background work, with prompts to allow `pyrite` commands and web fetches; press Escape in the agent to stop it, and what it already wrote stays on disk for you to review (`git -C cunningham status --short`). The agent writes only into this folder. To ask for more later, run the same prompt again with a new bound, such as "add up to 15 more entries on the pattern-language work".

Without an agent, copy the twelve entries this step is tested with into place (the `git clone` is the same one as above):

```text
cp -r pyrite/tests/fixtures/tutorials/a-wiki-in-20-minutes/populate/. cunningham/
pyrite index sync
```

In CI, the tutorial runner seeds the same twelve entries:

<!-- runner: seed tests/fixtures/tutorials/a-wiki-in-20-minutes/populate cunningham -->

If your agent wrote different entries, the next step still works as long as at least one of them links to `[[agile:technical-debt]]`; if none does, ask it to add that link where the entry discusses the debt metaphor.

### 6. Check what the agent wrote, and what it did not

```bash
git -C cunningham status --short
pyrite backlinks technical-debt -k agile
git -C pyrite-kb-demo status
```

<!-- runner: expect-text ?? concepts/ -->
<!-- runner: expect-text "kb_name": "cunningham" -->
<!-- runner: expect-text technical-debt-metaphor -->
<!-- runner: expect-text nothing to commit, working tree clean -->

```text
?? concepts/
?? events/
?? kb.yaml
?? organizations/
?? people/
?? sources/
?? writings/
{
  "entry_id": "technical-debt",
  "entries": [
    ...
    {
      "id": "technical-debt-metaphor",
      "kb_name": "cunningham",
      "title": "The technical debt metaphor",
      "entry_type": "concept",
      "relation": "wikilinked_by",
      "forward_relation": "wikilink",
      "prefix": "agile",
      ...
    },
    {
      "id": "wycash-portfolio-management-system",
      "kb_name": "cunningham",
      ...
    }
  ],
  "total": ...
}
On branch main
Your branch is up to date with 'origin/main'.

nothing to commit, working tree clean
```

The new entries link to `[[agile:technical-debt]]`, so `agile` now shows backlinks from `cunningham`, and the collection's own files are unchanged. If no `cunningham` backlink appears, run `pyrite index sync -k cunningham`.

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 4: *Derive; do not write*):** a backlink is computed from the linking file. Nothing is written into the other knowledge base's files.

### 7. Check the entries, then commit

```bash
pyrite qa validate cunningham --severity error
pyrite qa checkers -k cunningham
git -C cunningham add .
git -C cunningham commit -q -m "First pass: Ward Cunningham"
```

<!-- runner: expect-text "issues": [] -->
<!-- runner: expect-text "count": 0 -->
<!-- runner: expect-text "Every entry has at least one source with a public URL" -->

```text
{
  "issues": [],
  "count": 0
}

System rubric (4 items):
    "Entry has a descriptive title" → descriptive_title
    ...

KB-level rubric (4 items):
    "Claims about Cunningham's views cite a page, paper or talk by him"
    "Entries distinguish what Cunningham originated from later readings of it"
    "Every entry has at least one source with a public URL"
    "Cross-KB links to agile, poppendiecks or weinberg are made where relevant"
...
```

`qa validate` checks structure: required fields, allowed values, links. The rubric items under `qa checkers` need judgment; read a few entries against them, or ask your agent to. If `qa validate` lists issues, fix each named field with `pyrite update <id> -k cunningham -f <field>=<value>` before you commit.

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 6: *Types give structure; protocols give behaviour*):** structural QA is not truth. The rubric is the knowledge base's own policy, written in its `kb.yaml`.

---

## Act 3: Track research as tickets

### 1. Make the tracker

```bash
pyrite init -t research-queue -p cunningham-queue --name cunningham-queue
git init -q cunningham-queue
```

<!-- runner: expect-text "status": "created" -->
<!-- runner: expect-text "template": "research-queue" -->

```json
{
  "status": "created",
  "name": "cunningham-queue",
  "path": ".../wiki-tutorial/cunningham-queue",
  "template": "research-queue",
  "types": [
    "task"
  ],
  "entries_indexed": 0
}
```

If `init` says the template is unknown, check `pyrite --version` against step 1.

### 2. Write three tickets, and park one

```bash
mkdir -p scratch
printf '%s\n\n%s\n' "Where does \"do the simplest thing that could possibly work\" come from, and what did Cunningham mean by it?" "Sources wanted: Cunningham's own words, in an interview or on the c2 wiki." > scratch/simplest-thing.md
pyrite task create "Simplest thing that could possibly work" -k cunningham-queue --priority 8 --field target_kb=cunningham --body-file scratch/simplest-thing.md
pyrite task create "Pattern languages at OOPSLA 1987" -k cunningham-queue --priority 5 --field target_kb=cunningham
pyrite task create "Federated Wiki versus the first wiki" -k cunningham-queue --priority 3 --field target_kb=cunningham
pyrite task park federated-wiki-versus-the-first-wiki -k cunningham-queue --kind person --reason "Decide whether Federated Wiki is in the first pass"
pyrite task list -k cunningham-queue --format rich
```

<!-- runner: expect-text "entry_id": "simplest-thing-that-could-possibly-work" -->
<!-- runner: expect-text "park_kind": "person" -->
<!-- runner: expect-text pattern-languages-at-oopsla-1987 -->

```text
{
  "created": true,
  "entry_id": "simplest-thing-that-could-possibly-work",
  ...
}
...
{
  "task_id": "federated-wiki-versus-the-first-wiki",
  "kb_name": "cunningham-queue",
  "status": "open",
  "parked_awaiting": "Decide whether Federated Wiki is in the first pass",
  "park_kind": "person",
  ...
}
Tasks
┏━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━┳━━━━━━━━━━┳━━━━━━━━┓
┃ ID                  ┃ Title               ┃ Status ┃ Pri ┃ Assignee ┃ Parent ┃
┡━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━╇━━━━━━━━━━╇━━━━━━━━┩
│ federated-wiki-vers │ Federated Wiki      │ open   │   3 │          │        │
│ us-the-first-wiki   │ versus the first    │        │     │          │        │
│                     │ wiki                │        │     │          │        │
│ pattern-languages-a │ Pattern languages   │ open   │   5 │          │        │
│ t-oopsla-1987       │ at OOPSLA 1987      │        │     │          │        │
│ simplest-thing-that │ Simplest thing that │ open   │   8 │          │        │
│ -could-possibly-wor │ could possibly work │        │     │          │        │
│ k                   │                     │        │     │          │        │
└─────────────────────┴─────────────────────┴────────┴─────┴──────────┴────────┘
```

Each ticket is a Markdown file in `cunningham-queue/tasks/`; open one. If a `task create` is refused, read its `error`: the most common cause is a priority outside 1-10.

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 6: *Types give structure; protocols give behaviour*):** a tracker is just another knowledge base. A ticket is an entry of type `task`, and the task protocol gives it states, claims and a queue order.

### 3. Fetch the research skills

The two agent skills this page uses live in the Pyrite repository. Fetch a copy (not needed to run Pyrite itself):

```bash
git clone https://github.com/pyrite-wiki/pyrite.git --depth 1
```

```text
Cloning into 'pyrite'...
```

If the clone fails, check your network; nothing else on this page needs the copy until the next step.

### 4. Install them into this folder

The `.claude/skills/` path is Claude Code's; any other agent reads the same `SKILL.md` files from disk:

```bash
mkdir -p .claude/skills
cp -r pyrite/.claude/skills/kb-research-worker .claude/skills/
cp -r pyrite/.claude/skills/kb-research-conductor .claude/skills/
ls .claude/skills
```

<!-- runner: expect-text kb-research-worker -->
<!-- runner: expect-text kb-research-conductor -->

```text
kb-research-conductor
kb-research-worker
```

[`kb-research-worker`](../../.claude/skills/kb-research-worker/SKILL.md) works one ticket; [`kb-research-conductor`](../../.claude/skills/kb-research-conductor/SKILL.md) runs several workers in a bounded loop. If `cp` cannot find them, your copy of Pyrite predates them: delete `pyrite` and run step 3 again.

---

## Act 4: One research step, by hand

You now do one tick of [`kb-research-worker`](../../.claude/skills/kb-research-worker/SKILL.md) yourself, from its step 2 (Pick) to its step 9 (Report), in its order, so you know what an agent does when you hand it the skill. Its step 1, Orient, is the `pyrite orient -k cunningham` and `pyrite qa checkers -k cunningham` you already ran in Act 2; an agent starting cold also runs `pyrite orient -k cunningham-queue --detail brief`. Task states and claims are in [Tasks](../tasks.md).

### 1. Pick the next ticket

```bash
pyrite task list -k cunningham-queue --dispatchable --fields id,title,priority
```

<!-- runner: expect-text "id": "simplest-thing-that-could-possibly-work" -->
<!-- runner: expect-text "reason": "parked" -->

```json
{
  "count": 2,
  "tasks": [
    {
      "id": "simplest-thing-that-could-possibly-work",
      "kb_name": "cunningham-queue",
      "title": "Simplest thing that could possibly work",
      "priority": 8
    },
    {
      "id": "pattern-languages-at-oopsla-1987",
      "kb_name": "cunningham-queue",
      "title": "Pattern languages at OOPSLA 1987",
      "priority": 5
    }
  ],
  ...
  "excluded": [
    {
      "id": "federated-wiki-versus-the-first-wiki",
      "kb_name": "cunningham-queue",
      "reason": "parked"
    }
  ],
  ...
}
```

The list holds only tickets nobody holds and nothing blocks, highest priority first; the parked ticket is left out and says why. Take the first row. If the list is empty, step 2 of Act 3 did not run.

### 2. Start it

```bash
pyrite task start simplest-thing-that-could-possibly-work -k cunningham-queue -a agent:me
```

<!-- runner: expect-text "claimed": true -->
<!-- runner: expect-text "status": "in_progress" -->

```json
{
  "claimed": true,
  "task_id": "simplest-thing-that-could-possibly-work",
  "assignee": "agent:me",
  "status": "in_progress",
  "task": {
    "id": "simplest-thing-that-could-possibly-work",
    "kb_name": "cunningham-queue",
    "entry_type": "task",
    "title": "Simplest thing that could possibly work",
    "body": "Where does \"do the simplest thing that could possibly work\" come from, and what did Cunningham mean by it?\n\nSources wanted: Cunningham's own words, in an interview or on the c2 wiki.",
    ...
  },
  "parent": null,
  "outcome": "done"
}
```

The reply carries the ticket's body: that is your question. If it says `claimed: false`, someone else holds the ticket; go back to step 1.

### 3. See a second start refused

<!-- runner: expect-exit 1 -->

```bash
pyrite task start simplest-thing-that-could-possibly-work -k cunningham-queue -a agent:someone-else
```

<!-- runner: expect-text "claimed": false -->
<!-- runner: expect-text "outcome": "nothing" -->

```json
{
  "claimed": false,
  "error": "Entry 'simplest-thing-that-could-possibly-work' is 'in_progress', not 'open'",
  "current_status": "in_progress",
  "outcome": "nothing"
}
```

It exits `1` and changes nothing. If it succeeded, step 2 did not run.

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 8: *Each rule lives in one place*):** the claim and the state change are one write, decided in one place, so two workers can never both hold a ticket.

### 4. Search before you write

```bash
pyrite search "simplest" --fields id,kb_name
```

<!-- runner: expect-ids agile:extreme-programming -->

```json
{
  "query": "simplest",
  "results": [
    ...
    {"id": "extreme-programming", "kb_name": "agile"},
    ...
  ],
  ...
}
```

The collection mentions the phrase under Extreme Programming, so your entry should link there rather than repeat it. If nothing comes back, the index is missing: run Act 1, step 2's `index build`.

### 5. Write the source, then the entry

```bash
printf '%s\n' "Bill Venners' 2004 interview with Ward Cunningham for Artima, retrieved 2026-12-02, in which Cunningham describes where the phrase came from." > scratch/artima-source.md
printf '%s\n' "In his 2004 interview with Bill Venners ([[artima-interview]]), Cunningham describes \"what's the simplest thing that could possibly work?\" as a question he and Kent Beck ([[kent-beck]]) asked each other while programming together, to get unstuck and make progress, not as permission for a careless solution. Extreme Programming made it a practice: [[agile:extreme-programming]]." > scratch/simplest-thing-entry.md
pyrite create -k cunningham -t source --title "Artima interview" --body-file scratch/artima-source.md --tags interview -f source_type=interview -f date=2026-12-02 -f author="Bill Venners" -f url=https://www.artima.com/articles/the-simplest-thing-that-could-possibly-work
pyrite create -k cunningham -t concept --title "Do the simplest thing that could possibly work" --body-file scratch/simplest-thing-entry.md --tags xp --link artima-interview -f research_status=draft
```

<!-- runner: expect-text "entry_id": "artima-interview" -->
<!-- runner: expect-text "entry_id": "do-the-simplest-thing-that-could-possibly-work" -->

```json
{
  "created": true,
  "entry_id": "artima-interview",
  ...
}
{
  "created": true,
  "entry_id": "do-the-simplest-thing-that-could-possibly-work",
  ...
}
```

The source comes first, so the entry can link to it. Its `date` is the day the source was retrieved (the type's `date` field takes a publication or a retrieval date), not the interview's 2004 publication date: put the day you read it. If a `create` is refused with `SCHEMA_VIOLATION`, nothing was written: fix the field its `errors` name and run that line again.

**Why this works (Principles 3 and 4):** each write goes through the schema check you saw refuse a bad value in Act 2. The link into `agile` becomes a backlink there; `agile`'s files are not touched.

### 6. Verify it indexed

```bash
pyrite index sync -k cunningham --confirm artima-interview do-the-simplest-thing-that-could-possibly-work
pyrite qa validate cunningham --severity error
```

<!-- runner: expect-text 2 of 2 confirmed -->
<!-- runner: expect-text "issues": [] -->

```text
Sync complete:
  Added: 0
  Updated: 0
  Removed: 0
Confirm (named): 2 of 2 confirmed
  ok artima-interview (sources/artima-interview.md): indexed
  ok do-the-simplest-thing-that-could-possibly-work (concepts/do-the-simplest-thing-that-could-possibly-work.md): indexed
{
  "issues": [],
  "count": 0
}
```

`--confirm` exits `0` only when every named entry is indexed and searchable; exit `3` names the one that is not. If `qa validate` lists an issue for one of your ids, fix it with `pyrite update` and run the block again.

**Why this works (Principles 1 and 5):** the files are the knowledge base and the index catches up with them; `--confirm` is how a writer knows the catch-up happened.

### 7. Close the ticket with its evidence

```bash
pyrite task checkpoint simplest-thing-that-could-possibly-work -k cunningham-queue -m "Phrase traced to Cunningham's pairing with Kent Beck, per his 2004 Artima interview" --confidence 0.8 -e cunningham:do-the-simplest-thing-that-could-possibly-work -e cunningham:artima-interview
pyrite task finish simplest-thing-that-could-possibly-work -k cunningham-queue --by agent:me
```

<!-- runner: expect-text "checkpointed": true -->
<!-- runner: expect-text "finished": true -->

```json
{
  "checkpointed": true,
  "task_id": "simplest-thing-that-could-possibly-work",
  "message": "Phrase traced to Cunningham's pairing with Kent Beck, per his 2004 Artima interview",
  "confidence": 0.8,
  "evidence": [
    "cunningham:do-the-simplest-thing-that-could-possibly-work",
    "cunningham:artima-interview"
  ],
  ...
}
{
  "finished": true,
  "task_id": "simplest-thing-that-could-possibly-work",
  "status": "done",
  "path": [
    "in_progress",
    "done"
  ],
  ...
}
```

The checkpoint is the human note and the evidence; `finish` moves the ticket to `done` in one write. If `finish` is refused, the ticket is not held by `agent:me`: check `--by`.

### 8. Open a follow-up

```bash
printf '%s\n' "Find a source for when Extreme Programming first wrote the phrase down as a practice." > scratch/follow-up.md
pyrite task create "When XP adopted the simplest thing" -k cunningham-queue --link simplest-thing-that-could-possibly-work:references --field target_kb=cunningham --priority 4 --body-file scratch/follow-up.md
```

<!-- runner: expect-text "entry_id": "when-xp-adopted-the-simplest-thing" -->

```json
{
  "created": true,
  "entry_id": "when-xp-adopted-the-simplest-thing",
  "status": "open",
  "priority": 4,
  ...
}
```

One question per follow-up; a worker opens at most two per tick. If it is refused, read the `error`.

### 9. Read the ticket's audit log, then commit

```bash
pyrite task get simplest-thing-that-could-possibly-work -k cunningham-queue
git -C cunningham add .
git -C cunningham commit -q -m "Tick: simplest thing that could possibly work"
git -C cunningham-queue add .
git -C cunningham-queue commit -q -m "Tick: simplest thing that could possibly work"
```

<!-- runner: expect-text "status": "done" -->
<!-- runner: expect-text cunningham:artima-interview -->

```json
{
  "id": "simplest-thing-that-could-possibly-work",
  "status": "done",
  "evidence": [
    "cunningham:artima-interview",
    "cunningham:do-the-simplest-thing-that-could-possibly-work"
  ],
  ...
  "body": "Where does ... \n\n## Checkpoint ...\n\nPhrase traced to Cunningham's pairing with Kent Beck, per his 2004 Artima interview\n\n**Confidence**: 80%\n\n**Evidence**: ...",
  "outcome": "done"
}
```

The ticket file keeps who did what and when, with the entries as evidence, so you can check every claim from the queue. A worker never commits; you, or the conductor, do. If `evidence` is empty, run step 7's `checkpoint` line again.

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 3, and "What Pyrite is not": *not a replacement for git*):** the write reports what it did, in the file, and git is how you review and share it.

---

## Act 5: Let an agent do the next one

### 1. One research tick by an agent

**Ask your agent:**

```text
Use the kb-research-worker skill (installed in .claude/skills) to work one ticket from cunningham-queue, writing into cunningham. Take the next ticket from `pyrite task list -k cunningham-queue --dispatchable`; I expect `pattern-languages-at-oopsla-1987`. Claim it with `pyrite task start`, search before you write, write a `source` entry and the entry it supports, verify they indexed, close the ticket with its evidence, and open at most 2 follow-up tickets. Write only inside cunningham/ and cunningham-queue/. Do not commit, do not push, and do not edit any other knowledge base. Report the ids you wrote.
```

The agent takes `pattern-languages-at-oopsla-1987`, the next row of the dispatchable list, and does what you did in Act 4. It takes a few minutes, writes only into `cunningham` and `cunningham-queue`, and asks to run `pyrite` commands and fetch the source page: allow both. Review `git status --short` in both folders before you commit.

Without an agent, copy what that tick produces (two entries in `cunningham`, the closed ticket and one follow-up) into place:

```text
cp -r pyrite/tests/fixtures/tutorials/a-wiki-in-20-minutes/agent-tick/. .
pyrite index sync
```

In CI, the tutorial runner seeds the same files:

<!-- runner: seed tests/fixtures/tutorials/a-wiki-in-20-minutes/agent-tick . -->

If the agent stops early, its report says why: a lost claim, an empty queue, or no source found (the worker skill's "When a step fails" table lists each case and what it does next).

### 2. Check the agent's tick

```bash
pyrite task list -k cunningham-queue --format rich
pyrite get using-pattern-languages-for-object-oriented-programs -k cunningham --fields id,title,metadata
```

<!-- runner: expect-text "id": "using-pattern-languages-for-object-oriented-programs" -->
<!-- runner: expect-text http://c2.com/doc/oopsla87.html -->

```text
...
{
  "id": "using-pattern-languages-for-object-oriented-programs",
  "kb_name": "cunningham",
  "title": "Using Pattern Languages for Object-Oriented Programs",
  "metadata": {
    "writing_type": "paper",
    "date": "1987-10-04",
    "coauthors": [
      "Kent Beck"
    ],
    "publication": "OOPSLA '87 workshop",
    "url": "http://c2.com/doc/oopsla87.html",
    "research_status": "draft"
  }
}
```

Before you commit what the agent wrote, review it in both repositories: `git -C cunningham status --short` and `git -C cunningham-queue status --short` list the files it added (here the two new entries and the follow-up ticket, which `git diff` does not show; open them), and `git -C cunningham-queue diff` shows its change to the ticket that already existed. If the entry is missing, read the agent's report: a worker that found no source leaves the ticket `blocked`, never `done`.

### 3. Run it in a loop

```bash
.claude/skills/kb-research-conductor/loop.sh --queue cunningham-queue --kb cunningham --ticks 3 --workers 2 --budget 5
```

```text
loop.sh: tick 1 of 3 (2 dispatchable, up to 2 workers)
loop.sh: tick 1 closed 2 ticket(s)
...
loop.sh: tick cap (3) reached; stopping.
```

This runs at most 3 ticks, 2 workers per tick, and $5 per tick (at most $15 total), stopping early if the queue empties, a tick closes nothing, or `.research-stop` exists. The [`kb-research-conductor`](../../.claude/skills/kb-research-conductor/SKILL.md) skill runs workers in parallel, then syncs, validates, and commits when the KB and queue share a repository, within those caps; see [Run a research queue in a loop](../research-queue-loop.md) for all bounds, cron scheduling, watching progress, stopping, and reviewing runs.

If you have no agent installed, `claude` is not found and `loop.sh` prints `the agent exited 127; stopping.` — skip this step and continue to Act 6. Because `cunningham` and `cunningham-queue` are separate git repositories on this page, `loop.sh` tells the conductor to skip committing and leaves its changes on disk; review them with `git -C cunningham status --short` and `git -C cunningham-queue status --short` (as in step 2). If you want the loop to stop before the next tick, run `touch .research-stop` (or press `Ctrl-C` to stop the current tick uncommitted).

---

## Act 6: Inspect what was built

### 1. Search across everything

```bash
pyrite search "Cunningham wiki" --fields id,kb_name
```

<!-- runner: expect-ids cunningham:wiki agile:ward-cunningham -->

```json
{
  "query": "Cunningham wiki",
  "results": [
    ...
    {"id": "ward-cunningham", "kb_name": "agile"},
    {"id": "wikiwikiweb", "kb_name": "cunningham"},
    {"id": "wiki", "kb_name": "cunningham"},
    ...
  ],
  ...
}
```

The new knowledge base and the collection answer together. If `cunningham` is missing, run `pyrite index sync -k cunningham`.

### 2. Read the history, and the health of what you built

```bash
git -C cunningham log --stat
pyrite index health -k cunningham
```

<!-- runner: health-kb cunningham -->
<!-- runner: expect-text First pass: Ward Cunningham -->
<!-- runner: expect-text Tick: simplest thing that could possibly work -->
<!-- runner: expect-text "status": "healthy" -->

```text
commit ...
Author: ...

    Tick: simplest thing that could possibly work

 .../do-the-simplest-thing-that-could-possibly-work.md  | 18 ++++++++++++++++++
 sources/artima-interview.md                            | 15 +++++++++++++++
 2 files changed, 33 insertions(+)

commit ...
Author: ...

    First pass: Ward Cunningham

 concepts/crc-cards.md                              |  16 ++
 ...
 13 files changed, ...
{
  "status": "healthy",
  ...
  "checks": {
    ...
  }
}
```

`git log --stat` is the history of what you and the agents did, one commit per tick you committed (the loop's ticks in Act 5.3 stay on disk until you review and commit them, because `cunningham` and `cunningham-queue` are separate repositories). `index health -k cunningham` checks only your new knowledge base (the collection's own health is tracked in #1670). If it says `unhealthy`, its `checks` name the entry and the problem.

**Why this works ([`kb/design.md`](../../kb/design.md), "What Pyrite is not": *not a replacement for git*):** changes are shared as commits, branches and pull requests. Pyrite keeps the files and the index; git keeps the history.

---

## Where to read next

- **[`kb-research-worker`](../../.claude/skills/kb-research-worker/SKILL.md) and [`kb-research-conductor`](../../.claude/skills/kb-research-conductor/SKILL.md):** the tick you did by hand, and the bounded loop.
- **[`kb-lifecycle`](../../.claude/skills/kb-lifecycle/SKILL.md):** building out a knowledge base like `cunningham`, with sources first.
- **[Tasks](../tasks.md) and [Links](../links.md):** task states, claims, parking and the queue order; cross-KB links and backlinks.
- **[Pyrite's design, on one page](../../kb/design.md):** the principles this page names.
- **[Pre-release hallway check procedure](../../CONTRIBUTING.md#hallway-check-of-the-flagship-tutorial-before-each-release):** how to re-run and record this page with a real agent before each minor release (`feedback/TEMPLATE-hallway-flagship-tutorial.md`).
