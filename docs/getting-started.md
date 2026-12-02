# Getting Started with Pyrite

Pyrite is a Knowledge-as-Code platform. You keep structured knowledge in markdown files with YAML frontmatter, validated against schemas, versioned in git, and searchable by any AI through MCP. This tutorial walks you from zero to a working knowledge base in about five minutes.

## Install Pyrite

No PyPI wheel yet — install straight from a release tag, with no clone needed (Python 3.11.5 or newer; the patched `soupsieve` needs it):

```bash
pip install "pyrite[server,cli] @ git+https://github.com/pyrite-wiki/pyrite@v0.26.5"
```

For a code repository (ADRs, components, and a software backlog with `pyrite sw`), install the software extension from the same tag:

```bash
pip install "pyrite-software-kb @ git+https://github.com/pyrite-wiki/pyrite@v0.26.5#subdirectory=extensions/software-kb"
```

(Add `semantic` to the extras — `"pyrite[server,cli,semantic] @ git+https://github.com/pyrite-wiki/pyrite@v0.26.5"` — if you want local vector embeddings; see [README: Install](../README.md#install) for the full extension list.)

To work on Pyrite itself (or build the bundled web UI from source), clone the repository and install in editable mode:

```bash
git clone https://github.com/pyrite-wiki/pyrite.git && cd pyrite
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[all]"   # Core + AI + semantic search + dev tools
```

Or run the bundled Docker image instead (`docker compose up -d`, serves
on `http://localhost:8088`, reachable only from your own machine: the compose
file publishes the port on `127.0.0.1` and runs with no credential) — see the
[README](../README.md#local-docker) for compose, [pyrite.wiki](https://pyrite.wiki)
for the project landing page, [demo.pyrite.wiki](https://demo.pyrite.wiki) for a public demo, and the [one-click cloud options](../README.md#deploy).

## Create Your First Knowledge Base

```bash
pyrite init --template research --path ~/my-kb
cd ~/my-kb
```

This creates:

- **`kb.yaml`** — your KB configuration: name, entry types, field schemas
- Template subdirectories (e.g. `people/`, `organizations/`, `events/`, `notes/`) for the `research` template

The SQLite search index lives outside the KB directory, at `~/.pyrite/index.db` — it's derived from your files and rebuildable anytime (`pyrite index build`), so it's fine to leave out of version control.

`pyrite init` does **not** run `git init` for you. If you want every change versioned from the start (recommended for a git-native product), initialize git yourself:

```bash
git init
git add -A
git commit -m "Initial KB"
```

Templates in core: `research`, `software`, `zettelkasten`, `intellectual-biography`, `movement`, `empty`, `task` and `research-queue`; installed plugins add theirs (`pyrite init --help` lists every one).

Your knowledge base is just a directory of markdown files. You can open them in any editor. After creating empty directories or adding clean entries, run `pyrite ci` to validate your files against the schema:

```bash
pyrite ci --kb my-kb
```
<!-- runner: expect-text Result: PASS -->

```text
pyrite ci — 1 KB, 0 entries validated
  my-kb: 0 entries, 0 errors, 0 warnings

Result: PASS
```

## Create Some Entries

Let's add a few entries to build up some content.

**A person:**

```bash
pyrite create -k my-kb --type person --title "Ada Lovelace" \
  --body "Mathematician and writer. Wrote the first algorithm intended for a machine." \
  --tags "mathematics,computing"
```

**A note:**

```bash
pyrite create -k my-kb --type note --title "Knowledge management principles" \
  --body "Atomic notes. Link liberally. Let structure emerge from connections, not folders."
```

**An event:**

```bash
pyrite create -k my-kb --type event --title "Analytical Engine demonstration" \
  --body "Charles Babbage presented the design of the Analytical Engine." \
  --date "1837-01-01"
```

**A note with tags:**

```bash
pyrite create -k my-kb --type note --title "Use markdown for all entries" \
  --body "Plain text is portable, diffable, and future-proof. Markdown adds just enough structure." \
  --tags "process"
```

Each command creates a markdown file with YAML frontmatter. Here is the person's:

```bash
cat people/ada-lovelace.md
```
<!-- runner: expect-text id: ada-lovelace title: Ada Lovelace type: person -->
<!-- runner: expect-text tags: - mathematics - computing importance: 5 research_status: stub -->
<!-- runner: expect-text role: "" affiliations: [] -->

```markdown
---
id: ada-lovelace
title: Ada Lovelace
type: person
tags:
- mathematics
- computing
importance: 5
research_status: stub
role: ""
affiliations: []
---

Mathematician and writer. Wrote the first algorithm intended for a machine.
```

The `id` is auto-generated from the title. A new file carries every field the type's schema declares, empty until you fill it in (`role`, `affiliations`). Pyrite validates fields against the type schema on every write.

## Commit Your Changes

A write leaves a file in your working tree; it does not make a git commit. Commit when you want the change in history:

```bash
pyrite kb commit -k my-kb -m "Add first entries"
```

The commit holds only the KB's own files: in a KB that is a folder of a
larger repository, nothing outside the KB's folder is staged or committed,
and a symbolic link out of the KB or a file with a second hard link is left
uncommitted and listed in the answer's `skipped`, each with its reason
(`--format rich` prints them under "Left uncommitted"); the exit code is `3`
when a commit was made and something was left out
([KB commit answer](json-contracts.md#kb-commit-answer)).
Use `git add` and `git commit` yourself to commit anything else.

## Share or publish a KB

To hand someone the complete KB, share the directory with its `kb.yaml` and
entry files. If it is in Git, they can clone the repository to get the
committed entries and their history. To try that locally:

```bash
git clone ~/my-kb ~/my-kb-clone
```

### After cloning a repository that has a `kb/`

The SQLite search index lives outside the repository (`~/.pyrite/index.db`), so a fresh clone has the Markdown files on disk but no local index rows yet. An empty answer (`[]`) from a search or list command before indexing means "not indexed yet", not "nothing there". Because `my-kb` is already registered in this walkthrough's single shell, give the local clone its own name before registering it (on another machine, skip renaming because `my-kb` is not registered there yet):

```bash
cd ~/my-kb-clone
python3 -c 'from pathlib import Path; p = Path("kb.yaml"); p.write_text(p.read_text().replace("name: my-kb", "name: my-kb-clone", 1))'
pyrite kb discover --add
```
<!-- runner: expect-text "name": "my-kb-clone" -->
<!-- runner: expect-text "already_registered": false -->

`pyrite kb discover --add` finds `kb.yaml` and registers the KB:

```json
{
  "discovered": [
    {
      "name": "my-kb-clone",
      "type": "generic",
      "path": "/path/to/my-kb-clone",
      "already_registered": false
    }
  ]
}
```

`pyrite index sync` indexes the files on disk (in this walkthrough the clone holds the 4 entries created above; counts vary with the KB, and an `Embedded: N` line follows when `PYRITE_AUTO_EMBED` is enabled):

```bash
pyrite index sync
cd ~/my-kb
```
<!-- runner: expect-text Sync complete -->

```text
Sync complete:
  Added: 4
  Updated: 0
  Removed: 0
```

For a KB outside Git, copy the whole folder to a new destination:

```bash
cp -R ~/my-kb ~/my-kb-copy
```

To prepare a Quartz site, use `--init` once to scaffold the project and export
its entries as Markdown. Run the second command to update current entries. If
you delete an entry from the KB, its exported page stays in the site directory.

```bash
pyrite export site -k my-kb -o ~/my-site --init
pyrite export site -k my-kb -o ~/my-site
```

To prepare the events from this tutorial as a NotebookLM bundle:

```bash
pyrite export collection "q:type:event" -k my-kb -o ~/my-events
```

## Search Your Knowledge Base

**Keyword search** works out of the box:

```bash
pyrite search "algorithm" -k my-kb
```
<!-- runner: expect-ids ada-lovelace -->

Narrow it to one entry type. Search matches an entry's own text (title, summary, body), not its tags, so this finds Ada by the word "Mathematician" in her body:

```bash
pyrite search "mathematician" -k my-kb --type person
```
<!-- runner: expect-ids ada-lovelace -->

A mention that exists only in a field value (say `vendor: Acme`) or a tag is not found by keyword search yet. Every search response lists the entry parts its legs read in `searched`, so an empty result for such a word is a miss, not proof the KB lacks it. (Semantic search embeds only the start of a body: `searched` says `body_prefix` and `body_prefix_chars` gives the length.)

Repeat `--type` to include several types and use `--exclude-type` to remove one: `pyrite search "mathematician" -k my-kb --type person --type event --exclude-type event`.

To run many searches at once (for example, checking twenty candidates for duplicates before filing), put them in a JSON list and use `--batch`; it runs in one process and loads the embedding model once: `pyrite search --batch queries.json -k my-kb`, with `[{"query": "algorithm"}, {"query": "turing", "type": ["person"]}]` in the file. Each slot of the answer is what the single search prints, in input order; a query that is refused fills its own slot, and the exit code is 3 if some were refused. See [the batch contract](json-contracts.md#search---batch-many-searches-in-one-process-cli-only).

**Semantic search** finds conceptually related content, not just keyword matches. It needs the `semantic` extra (in `[all]`; a [release-tag install](../README.md#install) adds it by name) and uses a local embedding model (`all-MiniLM-L6-v2`, ~90 MB) that is downloaded the first time it is needed — expect that one download to take a minute, once.

**Writes never wait on it.** `auto_embed` (on by default) promises that an entry *will be* embedded, not that it is embedded by the time the write returns (ADR-0035): a `pyrite create` or a `POST /api/entries` records the entry, makes it keyword-searchable immediately, and notes the embedding as owed. So on a brand-new KB, a semantic search issued straight after a write may not find that entry yet. Settle the debt — and trigger the download — whenever you like:

<!-- runner: expect-exit 0 1 -->
```bash
pyrite index embed                 # embed everything not yet embedded
```

`pyrite index embed` exits `0` when every entry is embedded. If the model cannot be loaded (no network on the first run, say), it prints `Errors: N`, says the entries are still owed, and exits `1` when none could be embedded (`3` when some were and some were not): what you asked for did not happen. Run it again once the model is reachable. The tutorial's test run is offline, so it sees the `1`; on a machine with the model cached it sees `0`, and the runner accepts either.

```bash
pyrite index sync                  # incremental index update, then embed
```

`pyrite-server` also drains what is owed on every startup and at the end of `POST /api/index/sync`. `GET /api/index/embed-status` reports how much is outstanding, and a semantic search against a KB with no embeddings yet says so in its `warnings` instead of returning a bare empty list. Set `PYRITE_AUTO_EMBED=0` to opt out of embedding entirely and keep keyword search only. Now search by meaning:

```bash
pyrite search "early computer science pioneers" -k my-kb --mode semantic
```
<!-- runner: expect-text pyrite index embed -->

With the embeddings built, that finds Ada Lovelace. Until they are, the search prints `warning: semantic leg skipped ... run pyrite index embed` and returns nothing. The tutorial's test run is offline, so it sees that warning, too. Without the `semantic` extra the warning says instead that sentence-transformers is not installed and suggests `pip install pyrite[semantic]`; there is no PyPI wheel yet, so install it the way you installed Pyrite: `pip install -e ".[semantic]"` in a clone, or `pyrite[server,cli,semantic] @ git+...` from a release tag (see the [README](../README.md#install)).

**Hybrid mode** combines both, and still answers from the keyword leg while the embeddings are missing:

```bash
pyrite search "algorithm machine" -k my-kb --mode hybrid
```
<!-- runner: expect-ids ada-lovelace -->

## Connect an AI via MCP

Pyrite includes a built-in MCP server.

**One-command setup for Claude Code and Claude Desktop:**

```bash
pyrite mcp-setup
```

This points a server entry named `pyrite` at this install, in every client it
finds, and prints a JSON report of what it did to each (`--format rich` or
`PYRITE_FORMAT=rich` for text). Restart the client afterwards.

- **Claude Code**: through `claude mcp add -s user`, which stores the entry in
  `~/.claude.json`. `--project` writes `./.mcp.json` in the current directory
  instead.
- **Claude Desktop**: in its own `claude_desktop_config.json`
  (macOS `~/Library/Application Support/Claude/`, Windows `%APPDATA%\Claude\`).
- **Any other client**: `--config PATH` names its `mcpServers` file.

A new entry runs this install's `pyrite` by absolute path at the `write` tier
(`--tier read` or `--tier admin` to choose).

It is safe to run again, and safe on a config you edited by hand:

- An entry that already points here is left alone and nothing is written,
  unless `--tier` asks for a tier it does not have; then only the tier changes.
- An entry that points somewhere else has its `command` path changed, and its
  tier only if you pass `--tier`. Everything else you put in the entry (`env`,
  extra arguments, other keys) is kept. The report gives the old and new
  values.
- `env` is never added to an entry that exists. If your shell sets
  `PYRITE_CONFIG_DIR` and the entry does not, the report says so and gives the
  line to add. A new entry does pin it.
- Other servers and other keys are never touched. Servers named `pyrite-read`,
  `pyrite-write` or `pyrite-admin` (an older command wrote those) are
  reported and left in place.

The command stops, changes nothing in that client and exits 1 when it cannot
do this safely:

- the file is not valid JSON (comments and trailing commas included), has a
  duplicate key, is read-only or hard-linked, or changed while the command ran;
- the `pyrite` entry's arguments do not begin with `mcp`, or the entry is not
  a server entry at all (`--force` discards it and writes the default entry);
- the entry's own arguments, with this install's path, would not start a
  server: an option `pyrite mcp` does not have, a stray argument, a tier that
  does not exist (it has this install's `pyrite mcp` read them first; an old
  `-t X` is rewritten to `--tier X`);
- in Claude Code's user scope, the entry has `env` or other keys and its path
  must change. Claude Code can only remove and re-add an entry, which would
  drop them, so the report gives the commands to run yourself;
- `~/.claude.json` is empty or unreadable (Claude Code would replace it).

`--force` means one thing: discard the existing `pyrite` entry and write the
default one. The report names what was discarded.

**Reading the report.** Each client has a `status`:

| `status` | What it means |
|---|---|
| `created`, `changed` | The entry is there. For Claude Code, the command read `~/.claude.json` again after `claude mcp` ran and saw it; an exit code alone is not taken as success. For a file Pyrite writes itself (Claude Desktop, `--project`, `--config`) it replaced the file in one step and did not read it back. |
| `unchanged` | The entry already pointed here. Nothing was written. |
| `stopped` | Nothing in that client was changed. `error_code`, `error` and `suggestion` say why. |
| `failed` | Claude Code only: `claude mcp` was run, and the file as last read does not hold the entry as it was or as you asked (or, for `INTERNAL_ERROR`, a bug followed a call and the file was not read again). |

A `stopped` or `failed` client may carry `by_hand`: commands to run yourself,
all of them, in order. `suggestion` says what they do. They are built from
what the file held when it was last read, so each one works on the state the
report describes. `removed` is the entry a `failed` run took out of an
existing entry's place (a `failed` client with `INTERNAL_ERROR` has none).
`entry` is the entry as the file holds it: on `created`, `changed` and
`unchanged` the entry that is there, on a `stopped` client that needs a hand
edit the entry that is there, and on a `failed` client the other entry in the
way, when it is neither the old one nor the new one. A `failed` client looks
like this:

<!-- mcp-setup: a failed client -->
```json
{
  "client": "claude-code",
  "scope": "user",
  "label": "Claude Code (user scope, via `claude mcp`)",
  "location": "/home/you/.claude.json",
  "notes": [],
  "status": "failed",
  "error_code": "CLIENT_COMMAND_FAILED",
  "error": "`claude mcp add` failed: <what claude printed>; restoring the previous entry also failed: <what claude printed>. The previous 'pyrite' entry is not back; `removed` is what it held",
  "suggestion": "to put the previous entry back, run the command in by_hand; or re-run `pyrite mcp-setup` to add this install's entry (the write tier and no extra arguments, not what the previous entry held)",
  "removed": {
    "command": "/old/venv/bin/pyrite",
    "args": ["mcp", "--tier", "admin"]
  },
  "by_hand": [
    "claude mcp add -s user pyrite -- /old/venv/bin/pyrite mcp --tier admin"
  ]
}
```

Here the old entry was removed, `claude mcp add` then failed, and adding the
old entry back failed too. The command in `by_hand` puts it back; running
`pyrite mcp-setup` again adds this install's entry instead. Env values are
never printed: where an entry has `env`, a command shows `KEY=<its value>` and
the suggestion says to fill it in.

`claude` is never run on a `~/.claude.json` it cannot read, and the report
then gives no `claude` command either: Claude Code replaces an empty or
unparseable `~/.claude.json` with fresh state on any `claude mcp` call. The
report says to restore the file and re-run.

**Other Claude Code scopes.** `mcp-setup` writes the user scope (or
`./.mcp.json` with `--project`). If Claude Code has another `pyrite` entry
that differs from the user-scope one, the report lists it under
`other_scopes` and in a note, and does not change it. That is a local-scope
entry, which `claude mcp add` without `-s user` writes for one project, or an
entry in the current directory's `./.mcp.json`. A local-scope entry takes
precedence in its directory, so sessions started there keep using it;
`claude mcp get pyrite`, run there, shows which entry is in use.

A config file that a client wrote comes back byte for byte outside the
`pyrite` entry. A file you formatted by hand keeps every value and its indent,
line endings and trailing newline, but some values are respelled: one-line
arrays and objects are opened out, mixed indentation or line endings are made
uniform, `\/` becomes `/`, a `\u` escape may become
its character, and numbers are written Python's way (`1.10` as `1.1`, `1e5` as
`100000.0`). If a value could not come back equal (a number with more digits
than a float holds), nothing is written.

**Manual setup** (any MCP-compatible client): add this to your config:

```json
{
  "mcpServers": {
    "pyrite": {
      "command": "/absolute/path/to/.venv/bin/pyrite",
      "args": ["mcp", "--tier", "write"]
    }
  }
}
```

Your AI can now search, read, and create entries in your knowledge base, across three permission tiers (read/write/admin, each cumulative on the last, including tools contributed by any installed plugins). Run `pyrite mcp --help` for the current tool count per tier and representative tool names — it's generated from the live tool registry, so it never drifts from what a running server actually exposes. For read-only access:

```json
{
  "mcpServers": {
    "pyrite": {
      "command": "/absolute/path/to/.venv/bin/pyrite",
      "args": ["mcp", "--tier", "read"]
    }
  }
}
```

See also: [Gemini MCP integration](gemini-mcp-integration.md) | [OpenAI MCP integration](openai-mcp-integration.md)

## Use Templates for Domain-Specific KBs

The core templates listed above each work with nothing extra installed; a plugin's preset (for example `journalism-investigation`) is available once that extension is installed:

```bash
cd ..
pyrite init --template software --path my-project
```

The **software** template adds ADRs, components, backlog items, standards, and runbooks — everything you need to manage a software project's knowledge. Its `pyrite sw` commands (`sw adrs`, `sw backlog`, ...) come from the software-kb extension, which is a separate install. In a clone of the repository: `pip install -e extensions/software-kb`. With no clone (you installed from a release tag): `pip install "pyrite-software-kb @ git+https://github.com/pyrite-wiki/pyrite@v0.26.5#subdirectory=extensions/software-kb"`. `pyrite init -t software` and an unknown `pyrite sw` both print the line for your version when the extension is missing. Extensions are never installed by a template; the [README](../README.md#install) lists them. The extension's [README](../extensions/software-kb/README.md) covers the backlog lifecycle, blocked items and review; [Agent instructions](agent-instructions.md) gives the `AGENTS.md` block and example skills for coding agents, and [Getting started with Pyrite and agentic development](tutorials/agentic-development.md) walks through a full session in a code repository.

The `zettelkasten` template gives note-maturity types; the extension behind it is an example plugin, showing how a Pyrite plugin adds entry types, CLI commands, MCP tools and a preset, not a supported product.

## Launch the Web UI

> **Experimental:** `pyrite serve` and the web UI are experimental and outside the supported 0.27 single-operator CLI and MCP surface.

Pyrite ships an optional web interface for browsing, editing, and visualizing your knowledge base. It is built from the `web/` directory of your clone, so from the repository root, once:

```bash
cd web && npm install && npm run build
```

Then, with the `server` extra (included in `[all]`):

```bash
pyrite serve
```

Visit [http://localhost:8088](http://localhost:8088). The web UI includes a markdown editor with wikilink autocomplete, an interactive knowledge graph, collections with kanban/table/gallery views, and an AI chat sidebar.

Signing in and the features that need an AI provider are in [Use the web UI](web-ui.md). To call the API directly, see [Call the REST API](rest-api.md).

An install from a release tag has no web UI yet: the built frontend is not packaged. `pyrite serve` there starts the API and says so. The CLI and the MCP server are unaffected.

## Next Steps

- [Coordinate tasks](tasks.md) and [connect entries](links.md).

- [Next: Pyrite in 20 minutes](tutorials/pyrite-in-20-minutes.md) — a hands-on first tutorial
- [A wiki in 20 minutes, at AI speed](tutorials/a-wiki-in-20-minutes.md) — add a KB to a collection and run its research as tickets
- [Writing a Plugin](tutorials/plugin-writing.md) — extend Pyrite with custom entry types, MCP tools, and CLI commands
- [Awesome Plugins](plugins.md) — community extensions
- [Upgrading](upgrading.md) — what changes between releases and what to run (links [pinning entry ids](pinning-entry-ids.md))
- [Gemini MCP Integration](gemini-mcp-integration.md) — connect Pyrite to Gemini
- [OpenAI MCP Integration](openai-mcp-integration.md) — connect Pyrite to OpenAI-compatible clients
- [Docker Deployment](../README.md#deploy) — deploy for teams with Railway, Render, Fly.io, or self-hosted
