---
id: adr-0060
title: "The plugin contract on the engine interface: two tiers, a narrowed session, never the database (amends ADR-0040)"
type: adr
tags:
- architecture
- plugins
- extensions
- api
importance: 5
adr_number: 60
status: proposed
date: "2026-12-23"
---

# ADR-0060: The plugin contract on the engine interface: two tiers, a narrowed session, never the database (amends ADR-0040)

## Status note

Proposed 2026-12-23 as part of the core-hardening plan (`kb/roadmap.md`,
"Core hardening: the phases", Phase 4). Nothing here is built. It depends on
ADR-0058 (the engine interface) and ADR-0059 (the caller as data), both
proposed.

It amends ADR-0040 (accepted, unbuilt) in one section and adds to it. It
adopts the two-tier model proposed on #2614, with thanks to its author. It
is written to sit beside ADR-0056 (proposed: a protocol is a query
capability the index offers; plugins bind to protocols); if the two are
accepted in a different form, this one is reconciled to it.

## In short

ADR-0040's contract is kept: one module to import, a test kit a plugin runs
on itself, a compatibility policy, and no sandbox. One thing changes: what a
plugin is handed. It gets a session on the engine interface, scoped to what
its caller may do and narrowed to what the plugin declared, and never the
database. Plugins come in two tiers: a declarative pack with no code, and a
thin executable plugin that binds to protocols. The first real behaviour
plugin is Pyrite's own verification layer.

## Context

ADR-0040 promised `pyrite.plugin_api`, `pyrite.plugins.testing`, a fixture
plugin and a snapshot test of the public names. None exists yet.
`PluginContext` (`pyrite/plugins/context.py`) still exposes `db`. Across
`extensions/*/src`: `_raw_conn` 51 uses, `PyriteDB(` 43, `load_config(` 53,
`KBService(` 21, `pyrite.storage` imports 55, `ctx.kb_service` 1.
`get_db_tables` is implemented by three bundled extensions (encyclopedia,
social, software-kb).

ADR-0040's contract promises a `plugin_db` handle "limited to the plugin's
own tables". A contract built on that is shaped like SQL: a plugin that owns
tables does not run unchanged on any other implementation of the interface,
and its reads do not pass the points core's reads pass (#1315).

#2614 observed that stabilising the present imperative plugin surface in
0.29 would fix its cost in place, and proposed two tiers over declarative
protocols.

## Decision

**1. What ADR-0040 keeps.** Sections 1 (extensions are separate projects;
core publishes one contract), 3 (how a plugin registers things), 4
(compatibility policy), 5 (trust model: installed code, no sandbox) and 6
(the tests a plugin runs in its own CI).

**2. Section 2, "Context", changes.**

- `ctx.kb` is an engine session for this call (ADR-0059 decision 6): reads
  and writes within the caller's grants, narrowed to the verbs the plugin
  declared. A plugin gets a narrowed session, never the database.
- `ctx.kb_service` stays for the alpha as the write path (ADR-0042
  decision 12).
- `ctx.db` leaves the contract. It first warns at run time for one release,
  naming `ctx.kb` and the release that removes it (CONTRIBUTING, "Removing
  or renaming a public option"). The removal release is the maintainer's to
  name.
- `config` is a read-only view, as ADR-0040 already says.

**3. A plugin declares the verbs it needs,** as data on the plugin class
beside `capabilities`. The operator can see them at install. Narrowing
enforces them: a plugin that declared only `read` cannot write, even for the
operator. This is not a sandbox (ADR-0040 section 5 stands) and the docs say
so.

**4. Plugin state has two portable forms:** entries of the plugin's own
types, and records under `.kb/meta/` (ADR-0055), appended through core's
primitive. Meta storage, the ledger format, and reading and rebuilding meta
are core, part of the engine interface (ADR-0058 decision 1). A plugin never
writes a ledger file itself.

**5. Plugin-owned index tables stay, as a capability of Pyrite's native
engine only** (maintainer, 2026-12-23). `get_db_tables`, `get_db_columns`
and `get_migrations` keep working and are **not deprecated**. They become
one declared capability, "native index tables", that the test kit reports. A
plugin that does not declare it runs on any implementation of the interface;
one that does runs on the native engine. The engine interface and protocols
(ADR-0056) are meant to reduce the need for the capability over time.
Removing it would be a public-option removal and is not proposed.

**6. Two tiers** (from #2614).

| Tier | What it holds | Code |
|---|---|---|
| Declarative pack | Types, protocol bindings, state machines, orient profiles, saved views, skills | None. Readable by any tool that reads `kb.yaml` |
| Executable plugin | Importers and connectors, exporters, linters, tools, workflows | Thin, above `pyrite.plugin_api`; binds to protocols (any type that is temporal and verifiable, say), not to type names |

#2614's open question (b), where protocol indexing lives, is answered by
ADR-0058: in the Index port, beneath the line.

**7. The design test,** as this ADR's acceptance: the fixture plugin passes
the kit against two implementations of the engine interface, the native one
and a test-only in-memory one, importing only `pyrite.plugin_api`. Issue
#2723.

**8. The proving plugin is the verification layer.** The workflows built on
meta (verifying claims, checkers, staleness, ledger-heavy review flows)
move out of core into a bundled plugin written only against
`pyrite.plugin_api` (maintainer, 2026-12-23). It is the first real behaviour
plugin, and it is held to decision 7's test. Core keeps meta itself and is
tuned for KBs that use ordinary metadata and no checkers, which is most of
them. No command, tool or field is removed or renamed by the move. Issue
#2724.

**9. An early integration plugin.** Proviso (evidence capture; ADR-0053) is
a good candidate for an early in-process integration plugin: it turns
captured evidence into typed entries, which exercises the importer shape of
the executable tier without owning any index table. It is a candidate, not
a commitment of this ADR.

## Alternatives considered

- **Build ADR-0040 as accepted.** The `plugin_db` handle would then be part
  of a contract others build on, and decision 7's test could not pass for
  any plugin that used it.
- **Deprecate plugin-owned tables now.** Rejected by the maintainer for now:
  three bundled extensions use them, and what software-kb's tables hold has
  not been shown to be derivable from files and meta records (#2362 suggests
  some of it is not).
- **Defer the plugin contract until many users is done.** The plugin handle
  and the many-users rules are the same session (ADR-0059); designing them
  apart risks two enforcement points.

## Consequences

- The five bundled extensions convert one at a time (#384), each lowering
  the extension-boundary baseline by a counted number. The three that own
  tables declare the native capability and keep them.
- `tests/test_plugin_api_snapshot.py` and the kit are created under #1529.
- The contracts stay alpha until the design test passes.
- Cost falls mostly on software-kb, the heaviest user of raw reads.

## This ADR is wrong if

software-kb's tables hold state that cannot be derived from files or
`.kb/meta/` records. Then the most-used plugin is native-only for good, and
"runs on any implementation" is true of the fixture plugin and the
verification plugin but not of it. That is acceptable under decision 5; it
should be said in the docs rather than discovered.

## Questions for the maintainer

1. The release that removes `ctx.db` (decision 2).
2. Is the verification plugin bundled and on by default, so every existing
   command keeps working with no configuration? Recommended: yes.
3. Should writes fold into `ctx.kb`, with `ctx.kb_service` warned too?
   Recommended: no, not in the alpha; it reopens ADR-0042 decision 12.
4. Does this ADR wait for ADR-0056, or may the two be accepted in either
   order?
