# Getting Started with Pyrite

Pyrite is a Knowledge-as-Code platform. You keep structured knowledge in markdown files with YAML frontmatter, validated against schemas, versioned in git, and searchable by any AI through MCP. This tutorial walks you from zero to a working knowledge base in about five minutes.

## Install Pyrite

No PyPI wheel yet — install straight from a release tag, with no clone needed (Python 3.11.5 or newer; the patched `soupsieve` needs it):

```bash
pip install "pyrite[server,cli] @ git+https://github.com/pyrite-wiki/pyrite@v0.27.0"
```

For a code repository (ADRs, components, and a software backlog with `pyrite sw`), install the software extension from the same tag:

```bash
pip install "pyrite-software-kb @ git+https://github.com/pyrite-wiki/pyrite@v0.27.0#subdirectory=extensions/software-kb"
```

(Add `semantic` to the extras — `"pyrite[server,cli,semantic] @ git+https://github.com/pyrite-wiki/pyrite@v0.27.0"` — if you want local vector embeddings; see [README: Install](../README.md#install) for the full extension list.)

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

- **`kb.yaml`** — your KB configuration: name, entry types, field schemas (every key is in the [`kb.yaml` reference](kb-yaml.md))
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

`pyrite init` does not run `git init`. If `kb commit` answers `NOT_A_GIT_REPO`,
the KB directory is not in a git repository: run `git init` in it (on the CLI the error
names the path), or point the KB at a path inside an existing repository.

## Share or publish a KB

To hand someone the complete KB, share the directory with its `kb.yaml` and
entry files. If it is in Git, they can clone the repository to get the
committed entries and their history. To try that locally:

```bash
git clone ~/my-kb ~/my-kb-clone
```

### After cloning a repository that has a `kb/`

The registry and the SQLite search index live outside the repository (`~/.pyrite/`), so a fresh clone has the Markdown files on disk but no local registration or index rows yet. `pyrite kb discover --add` bridges both: it finds `kb.yaml`, registers the KB with the type its `kb_type` names (`generic` when it names none), and indexes its files. Because `my-kb` is already registered in this walkthrough's single shell, give the local clone its own name before registering it (on another machine, skip renaming because `my-kb` is not registered there yet):

```bash
cd ~/my-kb-clone
python3 -c 'from pathlib import Path; p = Path("kb.yaml"); p.write_text(p.read_text().replace("name: my-kb", "name: my-kb-clone", 1))'
pyrite kb discover --add
cd ~/my-kb
```
<!-- runner: expect-text "name": "my-kb-clone" -->
<!-- runner: expect-text "already_registered": false -->
<!-- runner: expect-text "entries_indexed" -->

Each KB it added carries `entries_indexed` (in this walkthrough the clone holds the 4 entries created above; counts vary with the KB):

```json
{
  "discovered": [
    {
      "name": "my-kb-clone",
      "type": "generic",
      "path": "/path/to/my-kb-clone",
      "already_registered": false,
      "entries_indexed": 4
    }
  ]
}
```

If indexing a KB fails, its row carries `indexing_error`, stderr names `pyrite index sync -k <kb>`, and the exit code is 3; the KB stays registered. Run `pyrite index sync` after that, and after pulling changes others made. Until a KB is indexed, a `pyrite sw` list that finds nothing still prints `[]`, and adds a `Warning: index may be stale` line on stderr naming `pyrite index sync`, as `pyrite search` does.

A KB made with `pyrite init -t software` before 0.27 has no `kb_type` in its `kb.yaml`, so a clone registers it as `generic`; add `kb_type: software` to the file once and commit it (see [Upgrading](upgrading.md)).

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

When a default hybrid or semantic `kb_search` warns that no embeddings exist,
an MCP admin can call `kb_index_sync` with `background` left false, then retry
the search. With automatic embedding enabled, this handles
both queued writes and files added by hand. Allow time for the first model
download. If the model was unavailable when a file was first indexed by hand,
or if your client lacks admin access, ask the operator to run
`pyrite index embed`. A background sync only updates the file index.

`pyrite-server` also drains queued writes on startup and at the end of
`POST /api/index/sync?wait=true`. That request only embeds queued entries.
`GET /api/index/embed-status` reports outstanding work across the
KBs the caller can read. A semantic search against a KB without embeddings
explains the missing results in `warnings`. Set `PYRITE_AUTO_EMBED=0` to disable
automatic embedding. Now search by meaning:

```bash
pyrite search "early computer science pioneers" -k my-kb --mode semantic
```
<!-- runner: expect-text pyrite index embed -->

With the embeddings built, that finds Ada Lovelace. Until they are, the search prints `warning: semantic leg skipped ... run pyrite index embed` and returns nothing. The tutorial's test run is offline, so it sees that warning, too. Without the `semantic` extra the warning says instead that sentence-transformers is not installed and names the install command for your kind of install; there is no PyPI wheel yet, so install it the way you installed Pyrite: `pip install -e ".[semantic]"` in a clone, or `pyrite[server,cli,semantic] @ git+...` from a release tag (see the [README](../README.md#install)).

**Hybrid mode** combines both, and still answers from the keyword leg while the embeddings are missing:

```bash
pyrite search "algorithm machine" -k my-kb --mode hybrid
```
<!-- runner: expect-ids ada-lovelace -->

## Connect an AI via MCP

Clients can use [tool annotations](json-contracts.md#mcp-tool-annotations)
to distinguish reads such as `kb_search` from writes such as `kb_delete`.
Only read-tier tools advertise `readOnlyHint: true`. Keep server permissions
in place even when a client uses hints to decide when to prompt.

Pyrite includes a built-in MCP server.

**One-command setup for Claude Code and Claude Desktop:**

```bash
pyrite mcp-setup
```

This points a server entry named `pyrite` at this install, in every client it
finds, and prints a JSON report of what it did to each (`--format rich` or
`PYRITE_FORMAT=rich` for text). Restart the client afterwards. If the report says `stopped` or `failed`, see [mcp-setup reports](mcp-setup.md).

- **Claude Code**: through `claude mcp add -s user`, which stores the entry in
  `~/.claude.json`. `--project` writes `./.mcp.json` in the current directory
  instead.
- **Claude Desktop**: in its own `claude_desktop_config.json`
  (macOS `~/Library/Application Support/Claude/`, Windows `%APPDATA%\Claude\`).
- **Any other client**: `--config PATH` names its `mcpServers` file.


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

The **software** template adds ADRs, components, backlog items, standards, and runbooks — everything you need to manage a software project's knowledge. Its `pyrite sw` commands (`sw adrs`, `sw backlog`, ...) come from the software-kb extension, which is a separate install. In a clone of the repository: `pip install -e extensions/software-kb`. With no clone (you installed from a release tag): `pip install "pyrite-software-kb @ git+https://github.com/pyrite-wiki/pyrite@v0.27.0#subdirectory=extensions/software-kb"`. `pyrite init -t software` prints a copy-pasteable `AGENTS.md` project-memory block and a link to [Agent instructions](agent-instructions.md) (without writing to `AGENTS.md`; pass `--agents-md` to create or append to `./AGENTS.md` directly), and both `pyrite init -t software` and an unknown `pyrite sw` print the extension install line for your version when the extension is missing. Extensions are never installed by a template; the [README](../README.md#install) lists them. The extension's [README](../extensions/software-kb/README.md) covers the backlog lifecycle, blocked items and review; [Agent instructions](agent-instructions.md) gives the `AGENTS.md` block and example skills for coding agents, and [Getting started with Pyrite and agentic development](tutorials/agentic-development.md) walks through a full session in a code repository.

Use `pyrite sw relations` to see the [software relation vocabulary](software-kb-relations.md), including the source and target entry types.

The `zettelkasten` template gives note-maturity types; the extension behind it is an example plugin, showing how a Pyrite plugin adds entry types, CLI commands, MCP tools and a preset, not a supported product.

## Launch the Web UI

> **Experimental:** the web UI and `pyrite serve` are experimental in 0.27.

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

- [Next: Pyrite in 20 minutes](tutorials/pyrite-in-20-minutes.md) — ask Pyrite about itself from the terminal or with Claude Code
- [A wiki in 20 minutes, at AI speed](tutorials/a-wiki-in-20-minutes.md) — add a KB to a collection and run its research as tickets
- [Writing a Plugin](tutorials/plugin-writing.md) — extend Pyrite with custom entry types, MCP tools, and CLI commands
- [Awesome Plugins](plugins.md) — community extensions
- [Upgrading](upgrading.md) — what changes between releases and what to run (links [pinning entry ids](pinning-entry-ids.md))
- [Gemini MCP Integration](gemini-mcp-integration.md) — connect Pyrite to Gemini
- [OpenAI MCP Integration](openai-mcp-integration.md) — connect Pyrite to OpenAI-compatible clients
- [Docker Deployment](../README.md#deploy) — deploy for teams with Railway, Render, Fly.io, or self-hosted
