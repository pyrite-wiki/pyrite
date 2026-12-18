# Pyrite in 20 minutes

You will ask Pyrite about itself, using its own project knowledge and a collection of demo knowledge bases. By the end you will know what Pyrite is for: **knowledge that agents write and that a person can trust**, kept as plain files you can read, diff and keep without Pyrite.

Pyrite is alpha. This tutorial uses only what the project lists as supported: files, the index, search, the CLI and the core MCP tools.

<!-- This page is a test. scripts/run_tutorial.py runs every bash block below in order, in a throwaway HOME, and checks the answers the page promises (the "runner:" comments say which). Steps marked "Ask Claude" cannot run without a person and an agent; the commands after them check the result. -->

**You need:**

- macOS or Linux, `git`, and Python 3.11.5 or newer. `python3 --version` tells you; the Python that ships with macOS is older, so use Homebrew's (`brew install python`).
- [Claude Code](https://docs.claude.com/en/docs/claude-code) for the steps marked **Ask Claude**. Any MCP client works the same way, but only Claude Code is covered here. Without an agent you can still run every command; the page says what the agent would have found.
- About 2 GB of disk. Most of it is the local embedding model's libraries.

**How long it takes.** On a MacBook with a fast connection and nothing installed beforehand, the commands took about three and a half minutes, mostly for the install and index build. Claude's five answers took about two more minutes. Allow time for reading and typing.

Commands you type are in `bash` blocks. Things you say to Claude are in `text` blocks under an **Ask Claude** heading. Stay in one terminal tab, in the tutorial folder, until the page tells you to open a new one.

## Act one: ask Pyrite about itself

### Install Pyrite

There is no PyPI package yet, so install from git, into a folder of its own.

```bash
mkdir pyrite-tutorial
cd pyrite-tutorial
```

```bash
git clone https://github.com/pyrite-wiki/pyrite.git
python3 -m venv pyrite/.venv
source pyrite/.venv/bin/activate
pip install -e "./pyrite[cli,semantic]"
```

`[cli,semantic]` is the smallest set that does everything here. `[all]`, which the README uses, adds the web server and the developer tools; you can add them later.

```bash
pyrite --version
```

You should see a version number. If the shell says `command not found`, you are in a new terminal: run `source pyrite/.venv/bin/activate` from the tutorial folder first. You will need that line every time you open a new terminal.

### Get some knowledge bases

A knowledge base (a KB) is a folder of Markdown files with a little YAML at the top of each, plus a `kb.yaml` that says what types of entry it holds. Pyrite's own project knowledge lives in one: `pyrite/kb/`, with its design page, its architecture decision records (ADRs), topic maps and standards.

For something to read it against, there are 26 more, mostly written about the thinkers whose ideas Pyrite's design and process draw on: Goldratt, Reinertsen, the Poppendiecks, Deming, Toyota's production system and others. They are in a separate repository, under a CC BY-SA 4.0 licence.

```bash
git clone https://github.com/pyrite-wiki/pyrite-kb-demo.git
```

Tell Pyrite where all of them are. Use `--format rich` here to see a table and registration summary; `--add` also registers KBs in the default JSON format and the other output formats.

```bash
pyrite kb discover pyrite-kb-demo --add --format rich
pyrite kb discover pyrite/kb --add --format rich
```

You should see a table of KBs marked `New`, `Added 26 KB(s) to registry` and an `Indexed <kb>: N entries` line for each, and then the same for the one KB in `pyrite/kb`.

### Build the index

Pyrite does not search your files directly. It builds an index (a SQLite file under `~/.pyrite/`) from them, and the index can be deleted and rebuilt at any time because the files are the source of truth. The same command also builds the embeddings that semantic search uses. The first time, it downloads a small embedding model (about 90 MB).

```bash
pyrite index build
```

This reads about 5,300 entries and writes their embeddings; on the machine this page was written on it took a little over two minutes, the download included. You will see a progress bar per KB, then `Generating embeddings...` and a count of the entries embedded.

### Search from the terminal

```bash
pyrite search "andon" -k tps --fields id,title
```

You should see the `andon` entry first: Toyota's cord that lets any worker stop the line. Keyword search matches the words you give it. Semantic search matches what you mean:

```bash
pyrite search "too much going on at once slows everything down" -k reinertsen --mode semantic --fields id,title -n 5
```

The entries that come back are about batch size and fast feedback, though the sentence uses neither phrase. Run it again with `--mode keyword` and compare: keyword search is looking for those words, not that meaning.

### Connect Claude Code

```bash
pyrite mcp-setup
```

This tells Claude Code (and Claude Desktop, if it finds it) to start Pyrite's MCP server, the part that lets an agent search, read and write your KBs. It prints a JSON report of what it changed. The entry runs this install's `pyrite` by its full path, so it works from any folder, at the `write` tier: the agent can read and create entries. `pyrite mcp-setup --tier read` gives an agent that can only read. Running the command again is safe. For another MCP client, `--config PATH` names the file that holds its `mcpServers`.

Check that Claude Code can start it:

```text
$ claude mcp list
pyrite: …/pyrite-tutorial/pyrite/.venv/bin/pyrite mcp --tier write - ✔ Connected
```

(This one is not run by the page's test, which has no Claude Code to ask.)

### Ask Pyrite about itself

Start Claude Code from the tutorial folder, so that it can see both the KBs and the source in `./pyrite`:

```text
$ claude
```

The first time, it asks whether you trust the folder and whether it may use the `pyrite` tools. The read tools are safe to allow.

Each question below shows what to ask, which entries a good answer cites, and the terminal command that finds the same entries without an agent. If Claude's answer does not cite them, ask it to look again, or run the command and read the entries yourself: `pyrite get <id> -k <kb>`. Agents are fluent and sometimes wrong, and a citation you can open is the reason to prefer this over an answer from memory.

#### 1. Why are knowledge bases plain files?

**Ask Claude:**

```text
Why does Pyrite keep knowledge bases as plain files? Cite the entries you used by id.
```

A good answer cites `adr-0001` (Git-Native Markdown Storage), `founding-design-principles-why-markdown-yaml-in-git` and the design page, `design`. It says that the files are the source of truth and the index is a rebuildable cache.

```bash
pyrite search "markdown git files" -k pyrite --fields id,title
```

<!-- runner: expect-ids pyrite:adr-0001 pyrite:founding-design-principles-why-markdown-yaml-in-git -->

The design page, on one page, is `pyrite get design -k pyrite --format markdown`. Read it when you finish here.

#### 2. How should an agent change an entry?

**Ask Claude:**

```text
How should an agent change an entry in a Pyrite knowledge base, and what should it never do? Look at Pyrite's design page and its topic maps, and say which parts are decided and which the code does not do yet.
```

A good answer cites `design` (principle 3: a write does what was asked, loses nothing, and reports it), `map-write-read-path-and-identity` and `adr-0042`. The last section of the design page lists where the code is behind the design; a good answer says so rather than describing the design as if it all worked.

```bash
pyrite search "write read path identity" -k pyrite --fields id,title
```

<!-- runner: expect-ids pyrite:map-write-read-path-and-identity pyrite:adr-0042 -->

#### 3. What is the Andon cord in Pyrite's process, and where does it come from?

**Ask Claude:**

```text
What is the Andon cord in Pyrite's own development process, and where does the idea come from? Cite the entry ids.
```

A good answer cites the process map `map-development-process-and-releases` for the rule (anyone can stop the work when it churns, by commenting on the ticket with the evidence) and `andon` in the `tps` KB for where the idea comes from.

```bash
pyrite search "andon" -k tps --fields id,title
```

<!-- runner: expect-ids tps:andon -->

```bash
pyrite search "Andon cord" -k pyrite --fields id,title
```

<!-- runner: expect-ids pyrite:map-development-process-and-releases -->

#### 4. What did Pyrite take from Goldratt?

**Ask Claude:**

```text
What did Pyrite take from Eliyahu Goldratt? Cite entry ids from the pyrite and goldratt knowledge bases.
```

A good answer cites `adr-0019` (the pull-based kanban workflow, which treats human review attention as the constraint and applies the Five Focusing Steps to it) and `five-focusing-steps` or `theory-of-constraints` in `goldratt`.

```bash
pyrite search "Goldratt" -k pyrite --fields id,title
```

<!-- runner: expect-ids pyrite:adr-0019 -->

```bash
pyrite search "focusing steps" -k goldratt --fields id,title
```

<!-- runner: expect-ids goldratt:five-focusing-steps -->

#### 5. How do Pyrite's contributors test, and who argued for building quality in?

**Ask Claude:**

```text
In what order does a change to Pyrite get tested on its way to dev and main, and why is the cheapest check first? Which thinkers in the demo knowledge bases argued for building quality in? Cite entry ids.
```

A good answer cites `adr-0032` (branch flow and test progression: the cheap checks first, the expensive ones nearer release) and `testing-standards` from the `pyrite` KB, and from the demo KBs `build-integrity-in` (Poppendiecks) and `the-14-points-for-management` (Deming; "cease dependence on inspection"). Pyrite's own entries do not say that these ideas came from those thinkers; if the answer says so, it should say it is connecting them, not quoting a source.

```bash
pyrite search "branch flow" -k pyrite --fields id,title
```

<!-- runner: expect-ids pyrite:adr-0032 -->

```bash
pyrite search "integrity" -k poppendiecks --fields id,title
```

<!-- runner: expect-ids poppendiecks:build-integrity-in -->

```bash
pyrite search "14 points" -k deming --fields id,title
```

<!-- runner: expect-ids deming:the-14-points-for-management -->

That is the first thing Pyrite is for: an agent that answers from entries you can open and check, in KBs somebody wrote down on purpose.

## Next

Build a knowledge base of your own in [A wiki in 20 minutes, at AI speed](a-wiki-in-20-minutes.md). You already have Pyrite and the demo collection, so you can start at [Act 2](a-wiki-in-20-minutes.md#act-2-a-new-knowledge-base-for-ward-cunningham). Stay in `pyrite-tutorial` and reuse your `pyrite/` checkout when you reach the research-skills step.
