# Getting started with Pyrite and agentic development: give your coding agent a project memory

You have a code repository and a coding agent. In this tutorial you will add a Pyrite software knowledge base (`kb/`) next to your code, let an agent seed a project memory from what the repository already records (components, architecture decision records, and a backlog), work one backlog item end to end, have a second agent review the change against the ADRs, and then verify how a teammate or cloud session clones and queries the same memory.

By the end, a fresh agent session with no chat history answers **"why is this module shaped this way?"** and **"what is in progress?"** from `kb/` in a few commands.

<!-- This page is a test. scripts/run_tutorial.py runs every bash block below in order, in a throwaway HOME, and checks the answers the page promises (the "runner:" comments say which). Steps marked "Ask your agent" use runner: seed fixtures in CI so every verification command after them runs for real. -->

**You need:**

- macOS or Linux, `git`, and Python 3.11.5 or newer.
- Any terminal coding agent (Claude Code is the tested example; the prompts and CLI commands work with any agent that can run shell commands).
- Your own code repository, or the small BSD-3 Python library [`pallets/itsdangerous`](https://github.com/pallets/itsdangerous) pinned at tag `2.2.0` to follow along verbatim (and which CI runs on `dev`).

**How long it takes.** Measured on macOS with a fresh Python 3.13 virtual environment on `v0.27.0` (recorded 2026-12-11 in `feedback/2026-12-11-hallway-agentic-development-027.md`): about 10.5 minutes end to end excluding reading and diff review — about 1.5 minutes for the shell steps (58 s for the two `pip install` steps, 22 s for the repository and skill clones, and ~12 s for Pyrite CLI commands) and about 9 minutes across the three fresh coding-agent sessions (Act 2 bootstrap ~4.5 min, Act 3 dev session ~2.5 min, Act 4 review ~2 min). Exact per-step timings and token counts are in the dated feedback record.

See the [software-kb extension guide](../../extensions/software-kb/README.md) for the complete entry-type reference, link vocabulary, and backlog state machine.

---

## Act 1: Install Pyrite and initialize `kb/` in your repository

### 1. Install Pyrite and the software-kb extension

Install Pyrite and the `pyrite-software-kb` extension directly from the release tag (no clone of Pyrite required):

```bash
pip install "pyrite[server,cli] @ git+https://github.com/pyrite-wiki/pyrite@v0.27.0"
pip install "pyrite-software-kb @ git+https://github.com/pyrite-wiki/pyrite@v0.27.0#subdirectory=extensions/software-kb"
```

### 2. Enter your repository (or clone the pinned example)

To follow every output on this page verbatim, clone `pallets/itsdangerous` at release tag `2.2.0`:

```bash
git clone --branch 2.2.0 https://github.com/pallets/itsdangerous.git
cd itsdangerous
```

### 3. Initialize a software KB

Create a software knowledge base in `./kb` named `itsdangerous`:

```bash
pyrite init -t software -p ./kb --name itsdangerous
```

<!-- runner: expect-text "status": "created" -->
<!-- runner: expect-text "template": "software" -->
<!-- runner: health-kb itsdangerous -->

```json
{
  "status": "created",
  "name": "itsdangerous",
  "path": ".../itsdangerous/kb",
  "template": "software",
  "types": [
    "adr",
    "design_doc",
    "standard",
    "programmatic_validation",
    "development_convention",
    "component",
    "backlog_item",
    "runbook",
    "work_log",
    "milestone",
    "task"
  ],
  "entries_indexed": 0,
  "agent_instructions": {
    "docs_path": "docs/agent-instructions.md",
    "docs_url": "https://github.com/pyrite-wiki/pyrite/blob/dev/docs/agent-instructions.md",
    "block": "## Project memory (Pyrite)\n\n- The KB `itsdangerous` lives in `kb`. ..."
  }
}
```

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 1 — *The files are the KB*):** `kb/kb.yaml` and the subdirectories (`adrs/`, `components/`, `backlog/`, `standards/`, `runbooks/`) are plain files in your repository. If you see an unknown-template error, verify `pyrite sw --help` succeeds.

### 4. Let the KB explain itself (`orient`)

Run `pyrite orient` to see the entry types, recent changes, and operational contracts in one call:

```bash
pyrite orient -k itsdangerous --detail brief
```

<!-- runner: expect-text "kb": "itsdangerous" -->
<!-- runner: expect-text "kb_type": "software" -->
<!-- runner: expect-text "backlog_item" -->

```json
{
  "kb": "itsdangerous",
  "kb_type": "software",
  "total_entries": 0,
  "schema": { ... },
  "operational_contracts": { ... },
  "software": { ... },
  "detail": "brief",
  ...
}
```

The full answer is about 15 KB and returns the merged type schemas (`adr`, `backlog_item`, `component`, and the rest of the software types), the operational contracts (indexing, error shape, search quoting, task claims), and the `software` board summary.

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 6 — *Types give structure; protocols give behaviour*):** The schema and operational rules live in the KB itself, so every new agent session reads them in one call instead of learning from trial and error.

### 5. Install the developer skills and `AGENTS.md` block

Copy the three single-file developer skills ([`extensions/software-kb/skills/`](../../extensions/software-kb/skills/)) from the `v0.27.0` release tag into your repository using a shallow temporary checkout, and add the project-memory block to `AGENTS.md` (see [Add Pyrite to your project's agent instructions](../agent-instructions.md)). The `.claude/skills/` path below is specific to Claude Code; any other coding agent reads the same three `SKILL.md` files from disk:

```bash
PYRITE_TMP="$(mktemp -d)"
git clone https://github.com/pyrite-wiki/pyrite.git --branch v0.27.0 --depth 1 "$PYRITE_TMP"
mkdir -p .claude/skills
cp -r "$PYRITE_TMP"/extensions/software-kb/skills/project-memory-bootstrap .claude/skills/
cp -r "$PYRITE_TMP"/extensions/software-kb/skills/session-start .claude/skills/
cp -r "$PYRITE_TMP"/extensions/software-kb/skills/session-wrap .claude/skills/
rm -rf "$PYRITE_TMP"
ls .claude/skills
```

---

## Act 2: Seed a project memory from the repository

### 1. Ask your agent to bootstrap the KB

Give your coding agent one prompt to read the repository's existing docs, changelog, package layout, and git history and seed `kb/`:

**Ask your agent:**

```text
Use the project-memory-bootstrap skill to seed the `itsdangerous` software KB in `./kb` from this repository:
1. Read `README.md`, `CHANGES.rst`, `src/itsdangerous/`, and `git log --oneline -n 50`.
2. Create component entries (`pyrite create -k itsdangerous -t component --title "<title>" -f kind=module -f path=<path> --tags <tags> --body-file <file>`) for the core signing modules (`signer-core` for `src/itsdangerous/signer.py`, `timed-serialization` for `src/itsdangerous/timed.py`).
3. Create accepted ADRs (`pyrite sw new-adr "<title>" -k itsdangerous --status accepted --tags <tags> --body-file <file>`) for full Unix timestamps rather than the 2011 epoch offset in `TimestampSigner` (`adr-0001`) and secret key rotation via ordered `secret_keys` and `fallback_signers` (`adr-0002`). Cite the exact file or `CHANGES.rst` version for every claim, include `## Alternatives rejected`, and mark any unrecorded rationale as an open question.
4. Link components to the ADRs they implement (`pyrite link <component> <adr-id> -r implements -k itsdangerous`).
5. Create two `proposed` backlog items (`fallback-signer-verification` and `url-safe-compression-threshold`). Link each to its ADR with `-r tracks` and to the component it changes with `-r related_to`, then run `pyrite qa validate itsdangerous`.
```

In CI, the tutorial runner seeds the entries that prompt produces:

<!-- runner: seed tests/fixtures/tutorials/agentic-development/kb kb -->

Check the files on disk:

```bash
git status --short -uall kb/
```

<!-- runner: expect-text kb/adrs/ -->
<!-- runner: expect-text kb/components/ -->
<!-- runner: expect-text kb/backlog/ -->

```text
?? kb/adrs/0001-timestamp-signer-epoch-and-64-bit-timestamps.md
?? kb/adrs/0002-secret-key-rotation-via-fallback-signers.md
?? kb/backlog/fallback-signer-verification.md
?? kb/backlog/url-safe-compression-threshold.md
?? kb/components/signer-core.md
?? kb/components/timed-serialization.md
?? kb/kb.yaml
```

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 3 — *A write does what was asked, loses nothing, and reports it*):** Every entry the agent creates is a readable Markdown file in `kb/` that you inspect with `git status` and `git diff` before committing.

### 2. Answer "why is this module shaped this way?" in a fresh session

A new session with zero conversation history can now ask why `TimestampSigner` encodes timestamps the way it does:

```bash
pyrite search "TimestampSigner" -k itsdangerous --fields id,title,entry_type
```

<!-- runner: expect-ids itsdangerous:timed-serialization itsdangerous:adr-0001 -->
<!-- runner: expect-text "count": 2 -->

```json
{
  "query": "TimestampSigner",
  "count": 2,
  "results": [
    {
      "id": "timed-serialization",
      "kb_name": "itsdangerous",
      "title": "Timed signing and serialization",
      "entry_type": "component"
    },
    {
      "id": "adr-0001",
      "kb_name": "itsdangerous",
      "title": "ADR-0001: Full Unix timestamps in TimestampSigner",
      "entry_type": "adr"
    }
  ],
  "match": "strong",
  "match_basis": "keyword: every term matched",
  "legs_run": ["keyword"],
  "searched": ["id", "kb_name", "entry_type", "title", "body", "summary", "location"],
  "keyword_match": "all_terms"
}
```

Inspect what links to `adr-0001`:

```bash
pyrite backlinks adr-0001 -k itsdangerous
```

<!-- runner: expect-text timed-serialization -->
<!-- runner: expect-text implements -->

```json
{
  "entry_id": "adr-0001",
  "entries": [
    {
      "id": "timed-serialization",
      "kb_name": "itsdangerous",
      "title": "Timed signing and serialization",
      "entry_type": "component",
      "relation": "implemented_by",
      "forward_relation": "implements",
      "prefix": null,
      "note": "",
      "inverse_relation": "implemented_by",
      "resolved": true
    },
    {
      "id": "url-safe-compression-threshold",
      "kb_name": "itsdangerous",
      "title": "Benchmark URLSafeSerializer zlib compression overhead on small payloads",
      "entry_type": "backlog_item",
      "relation": "tracked_by",
      "forward_relation": "tracks",
      "prefix": null,
      "note": "",
      "inverse_relation": "tracked_by",
      "resolved": true
    }
  ],
  "total": 2
}
```

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 4 — *Derive; do not write*):** The component `timed-serialization` stores one forward link (`implements` -> `adr-0001`), and Pyrite derives the reverse link on `adr-0001` automatically.

---

## Act 3: Work one backlog item end to end

You can run the development cycle either by giving your agent the `session-start` and `session-wrap` prompt below, or by running the exact CLI commands yourself. Both follow the same `pyrite sw` verb sequence (`board` -> `backlog` -> `pull-next` -> `transition` -> `context-for-item` -> `claim` -> `log` -> `submit`).

**Ask your agent (after you accept an item in Step 2 below):**

```text
Use the session-start skill on the `itsdangerous` KB to inspect the board, pull the next accepted item (`fallback-signer-verification`), read its context and component ADRs, and claim it as `agent:dev-1`. After verifying the key-rotation order in `src/itsdangerous/signer.py`, use the session-wrap skill to log the session decisions, validate the KB, and submit the item for review.
```

### 1. Check the board and try `pull-next`

Inspect the kanban board and active `in_progress` items:

```bash
pyrite sw board -k itsdangerous
pyrite sw backlog -k itsdangerous --status in_progress --format json
```

<!-- runner: expect-text "name":"Backlog","count":2 -->
<!-- runner: expect-text [] -->

Now ask `pull-next` for the next item to work:

```bash
pyrite sw pull-next -k itsdangerous
```

<!-- runner: expect-text No accepted items available -->

```json
{
  "recommendation": null,
  "reason": "No accepted items available",
  "wip_status": {
    "current": 0,
    "limit": 5,
    "policy": "warn"
  }
}
```

### 2. Accept the item and pull it

New backlog items start as `proposed`. Accepting work onto the Ready lane (`accepted`) is the developer's decision:

```bash
pyrite sw transition fallback-signer-verification accepted -k itsdangerous
pyrite sw check-ready fallback-signer-verification -k itsdangerous
pyrite sw pull-next -k itsdangerous
```

<!-- runner: expect-text "id": "fallback-signer-verification" -->

```json
{
  "recommendation": {
    "id": "fallback-signer-verification",
    "kb_name": "itsdangerous",
    "title": "Document and test key-rotation order with fallback_signers",
    "kind": "improvement",
    "priority": "high",
    "effort": "S"
  },
  "context_preview": {
    "adr_count": 1,
    "component_count": 1,
    "validation_count": 0
  },
  "wip_status": {
    "current": 0,
    "limit": 5,
    "policy": "warn"
  }
}
```

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 6 — *Types give structure; protocols give behaviour*):** Agents can propose follow-up items freely without polluting the work queue; `pull-next` only recommends items that have crossed the `accepted` gate.

### 3. Gather context and component ADRs

Assemble the item's linked ADRs, components, dependencies, and prior reviews in one call:

```bash
pyrite sw context-for-item fallback-signer-verification -k itsdangerous
```

<!-- runner: expect-text signer-core -->

Inspect the affected component. Its `outlinks` holds the ADRs it implements; `backlinks` shows the backlog items that touch it:

```bash
pyrite get signer-core -k itsdangerous
pyrite backlinks signer-core -k itsdangerous
```

<!-- runner: expect-text adr-0002 -->
<!-- runner: expect-text fallback-signer-verification -->

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 4 — *Derive; do not write*):** The agent receives the governing ADR (`adr-0002`) from the link graph instead of guessing how `secret_keys` and `fallback_signers` interact.

### 4. Claim the item (and see a second claim refused)

Lock the item as `agent:dev-1`:

```bash
pyrite sw claim fallback-signer-verification -k itsdangerous --assignee agent:dev-1
```

<!-- runner: expect-text Assignee: agent:dev-1 -->
<!-- runner: expect-text Status: in_progress -->

```text
Claimed: Document and test key-rotation order with fallback_signers
  Assignee: agent:dev-1
  Status: in_progress
```

If a second agent tries to claim the same item while it is `in_progress`, Pyrite refuses the write with exit code `1`:

<!-- runner: expect-exit 1 -->

```bash
pyrite sw claim fallback-signer-verification -k itsdangerous --assignee agent:dev-2
```

<!-- runner: expect-text Cannot transition from 'in_progress' to 'in_progress' -->
<!-- runner: expect-text only accepted items can be claimed. -->

```text
Error: Cannot transition from 'in_progress' to 'in_progress' by a claim; only accepted items can be claimed.
```

> **Version note:** The output above is from `dev` (post-`v0.27.0`, #2364), where `claim_refusal` limits claims to `accepted` items. On the `v0.27.0` tag installed in Act 1, `can_transition` prints `Error: Cannot transition from 'in_progress' to 'in_progress'. Allowed: review, done, accepted` (also exit code `1`).

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 8: *Each rule lives in one place*):** On `dev` (post-`v0.27.0`), `claim_refusal` rejects claims for items not in `accepted` before any write (on `v0.27.0`, `can_transition` checked state transitions), and `claim_entry` performs the atomic file claim under lock so concurrent agents cannot overwrite each other's claim.

### 5. Log the session, validate, and submit for review

Record what was decided, what was rejected, and any open questions, then validate the KB and move the item to `review`:

```bash
pyrite sw log fallback-signer-verification -k itsdangerous -s "Verified key rotation order against ADR-0002" --decisions "Keep newest key last in Signer.secret_keys and iterate reversed(secret_keys) before fallback_signers" --rejected "Mutating secret_keys in place during verification" --open-questions "None"
pyrite qa validate itsdangerous
pyrite sw submit fallback-signer-verification -k itsdangerous
```

<!-- runner: expect-text Status: review -->

```text
Submitted for review: Document and test key-rotation order with fallback_signers
  Status: review
```

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 5 — *The file decides*):** `sw log` writes a `work_log` Markdown file under `kb/work-logs/` linked to the item via `session_for`, so the next session sees both what worked and what was ruled out.

---

## Act 4: Review the work in a second agent session

Start a separate reviewer session with no memory of Act 3.

**Ask your agent:**

```text
Check `pyrite sw review-queue -k itsdangerous`, inspect the full context and work log for `fallback-signer-verification` with `pyrite sw context-for-item fallback-signer-verification -k itsdangerous`, verify that the recorded decisions comply with `adr-0002`, and record your verdict with `pyrite sw review`.
```

Run the same review commands directly:

```bash
pyrite sw review-queue -k itsdangerous
```

<!-- runner: expect-text fallback-signer-verification -->

```bash
pyrite sw context-for-item fallback-signer-verification -k itsdangerous
```

<!-- runner: expect-text Verified key rotation order against ADR-0002 -->

Approve the item and move it to `done`:

```bash
pyrite sw review fallback-signer-verification -k itsdangerous --outcome approved --reviewer agent:reviewer-1 --feedback "Matches ADR-0002 key rotation contract; work log is complete."
```

<!-- runner: expect-text Outcome: approved -->
<!-- runner: expect-text New status: done -->

```text
Reviewed: fallback-signer-verification
  Outcome: approved
  New status: done
```

Commit `kb/` to the repository so the project memory travels with the code:

```bash
git add kb
git commit -m "kb: seed project memory and complete fallback-signer-verification"
```

**Why this works ([`kb/design.md`](../../kb/design.md), "What Pyrite is not" — *Not a replacement for git*):** Pyrite manages the files and their local index; changes are reviewed and shared as ordinary git commits and pull requests.

---

## Act 5: Scale out — a teammate clone, MCP, and a second tracker

### 1. A teammate or cloud session clones the repository

When a teammate or a cloud worker clones the repository, `kb/` is on disk, but `~/.pyrite/index.db` on that machine has not indexed the clone yet (until they register and index the clone, Pyrite does not know about its `kb/` yet). Give the clone its own fresh `HOME`, config directory and data directory (simulating a teammate's machine; if `PYRITE_DATA_DIR` still named your own `~/.pyrite`, the clone would read your `config.yaml`, where the KB is already registered, and `discover` would answer `"already_registered": true`), and register the KB with `pyrite kb discover --add`. It reads the type from `kb/kb.yaml` (`kb_type: software`, which the `init` step in Act 1 wrote) and indexes the files, so no separate `pyrite index sync` is needed:

```bash
cd ..
git clone itsdangerous itsdangerous-teammate
cd itsdangerous-teammate
OLD_HOME="$HOME"
mkdir -p ../teammate-home
export HOME="$PWD/../teammate-home"
export PYRITE_CONFIG_DIR="$HOME/.pyrite"
export PYRITE_DATA_DIR="$HOME/.pyrite"
pyrite kb discover --add
```

<!-- runner: expect-text "already_registered": false -->
<!-- runner: expect-text itsdangerous-teammate -->
<!-- runner: expect-text "type": "software" -->
<!-- runner: expect-text "entries_indexed" -->

Now query the ADR from the clone's own index:

```bash
export HOME="$PWD/../teammate-home"
export PYRITE_CONFIG_DIR="$HOME/.pyrite"
export PYRITE_DATA_DIR="$HOME/.pyrite"
pyrite search "TimestampSigner" -k itsdangerous --fields id,title
```

<!-- runner: expect-ids itsdangerous:adr-0001 -->

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 5 — *The file decides*):** The committed Markdown files are authoritative and carry the entire KB; `~/.pyrite/index.db` is a local derived cache that any machine can rebuild from `kb/` in seconds.

### 2. Connect an MCP client

If your coding agent uses MCP tools (`kb_orient`, `sw_pull_next`, `sw_context_for_item`, `sw_claim`, `sw_log`, `sw_submit`) in addition to shell commands, return to your original repository and `HOME`, then configure MCP. `pyrite mcp-setup --project` writes a project-scoped `.mcp.json` file for any MCP client; bare `pyrite mcp-setup` registers Pyrite in your user configuration for Claude Code or Claude Desktop (and exits `1` with `CLIENT_NOT_FOUND` if neither client is installed):

```bash
cd ../itsdangerous
export HOME="${OLD_HOME:-$HOME}"
export PYRITE_CONFIG_DIR="$HOME/.pyrite"
export PYRITE_DATA_DIR="$HOME/.pyrite"
pyrite mcp-setup
pyrite mcp-setup --project
```

<!-- runner: expect-text .mcp.json -->

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 8 — *Each rule lives in one place*):** Both CLI and MCP call the same service methods so schema and lifecycle rules are enforced once.

### 3. Add a lightweight `task` tracker alongside the software KB

Your software KB holds lasting architecture decisions, components, and the feature backlog. For ephemeral execution queues (such as a release checklist or a batch of file migrations), you can register a separate `task` KB alongside it:

```bash
pyrite init -t task -p ./tasks-kb --name itsdangerous-tasks
pyrite task create "Verify wheel metadata on 2.2.0 tag" -k itsdangerous-tasks --priority 2
pyrite task list -k itsdangerous-tasks
```

<!-- runner: expect-text verify-wheel-metadata-on-2-2-0-tag -->

**Why this works ([`kb/design.md`](../../kb/design.md), Principle 6 — *Types give structure; protocols give behaviour*):** One index spans multiple KBs, keeping transient execution tasks out of your permanent architectural history while letting agents query both.

---

## Where to read next

- **[Add Pyrite to your project's agent instructions](../agent-instructions.md):** the copy-pasteable `AGENTS.md` block and the three developer skills (`project-memory-bootstrap`, `session-start`, `session-wrap`).
- **[Pyrite software-kb guide](../../extensions/software-kb/README.md):** entry types, the backlog lifecycle, `blocked_by` links, and quality gates.
- **[Agent write path](../agent-write-path.md) and [JSON contracts](../json-contracts.md):** how partial updates, item operations (`--append`, `--remove`, `--unset`), `content_hash` preconditions, and refusal envelopes work.
- **[Tasks](../tasks.md) and [Links](../links.md):** task DAG orchestration and cross-KB link management.
