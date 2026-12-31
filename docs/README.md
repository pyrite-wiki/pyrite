# Documentation

Choose the page for your job. Tutorials walk through a first attempt; how-to
guides solve a task; references describe contracts; explanations describe why.

## New users

- [Getting started](getting-started.md) — how-to: how do I install Pyrite, create a KB, and connect an AI?
- [Software KB relations](software-kb-relations.md)
- [Pyrite in 20 minutes](tutorials/pyrite-in-20-minutes.md) — tutorial: how do I ask Pyrite about its own project knowledge?
- [A wiki in 20 minutes, at AI speed](tutorials/a-wiki-in-20-minutes.md) — tutorial: how do I start a KB in an existing collection, track its research as tickets and work one ticket the way an agent does?
- [Agentic development: give your coding agent a project memory](tutorials/agentic-development.md) — tutorial: how do I seed a software KB in a code repository and run the backlog cycle with an agent?
- [Troubleshooting](troubleshooting.md) — diagnose read/write and upgrade symptoms.

## Organize work

- [`kb.yaml` reference](kb-yaml.md) — reference: which keys can a `kb.yaml` declare?
- [Tasks](tasks.md) — create, claim, checkpoint and split work.
- [Run a research queue in a loop](research-queue-loop.md) — how-to: how do I run research workers in a bounded, stoppable loop?
- [Links](links.md) — connect entries, inspect backlinks and repair broken targets.

## Operators

- [Web UI](web-ui.md) — how-to: how do I sign in and enable AI features? Experimental in 0.27, with `pyrite serve`.
- [MCP setup reports](mcp-setup.md) — how-to: what did `pyrite mcp-setup` do, and what do I do when it stopped?
- [Configuration](configuration.md) — reference: which config keys and environment variables control my installation?
- [Upgrading](upgrading.md) — how-to: how do I upgrade Pyrite, and what stops working when I do?
- [Pinning entry IDs](pinning-entry-ids.md) — how-to: how do I pin the identity of files before upgrading?
- [White labeling](deployment/white-labeling.md) — how-to: how do I configure branding for a deployment?

## Agent and API integrators

- [Agent instructions](agent-instructions.md) — how-to: what do I put in `AGENTS.md`, and how do I install the developer skills?
- [JSON contracts](json-contracts.md) — reference: what result and error shapes do CLI, MCP, and REST return?
- [KB format: `.kb/meta/`](kb-format.md) — reference: how does a KB keep meta beside its entries, and how is it read back?
- [REST API](rest-api.md) — how-to: how do I authenticate to the REST API and find its reference?
- [Agent write path](agent-write-path.md) — how-to: how does an agent request a safe entry change?
- [OpenAI / Codex MCP integration](openai-mcp-integration.md) — how-to: how do I connect an OpenAI-compatible client?
- [Gemini CLI MCP integration](gemini-mcp-integration.md) — how-to: how do I connect Gemini CLI?

## Plugin authors

- [Plugin writing](tutorials/plugin-writing.md) — tutorial: how do I build an extension step by step?
- [Plugins directory](plugins.md) — reference: which official and community plugins are available?

## Contributors

- [Architecture tour](architecture-tour.md) — explanation: how does a note get from a command to a file and into search results?
- [How Pyrite edits your files](how-pyrite-edits-your-files.md) — explanation: what does Pyrite promise when it writes an entry?
- [Testing](testing.md) — reference: which tests should I run for a change?
- [Design principles](../kb/design.md) — explanation: which principles should guide a contribution?
- [Changelog](../CHANGELOG.md) — reference: what changed between releases?
