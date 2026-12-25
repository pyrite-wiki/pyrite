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

It adopts the two-tier model proposed on #2614, with thanks to its author.

**ADR-0056 was accepted on 2026-12-25** (#2589). This ADR stays proposed.
ADR-0056's accepted text settles conflicts 1–5 below, and the
protocol/workflow split of conflict 6 (its section "Reconciled with
ADR-0060"); the ADR-0047 line in conflict 6 stays open. It follows the
maintainer's framing that extensions are the supported escape hatch; the
table below is kept as the record of what was open. Before ADR-0056's
rewrite of 2026-12-24, **the two did not agree.** Both amend ADR-0040's
sections 2 and 3.

**This ADR now carries the extension boundary's mechanism.** On acceptance
the maintainer moved here, from ADR-0056, how extension code is held to the
caller: ADR-0056's former section 1 properties 2–6 (decisions 10–14 here) and
its D14, D15, D16, D17 and D21 (questions 6–10 here), in the section "Moved
from ADR-0056 (2026-12-25)". They stay open as the maintainer's decisions.
The kit test that holds the boundary stays defined in ADR-0056 (section 1,
property 2); this ADR points to it.

Sections of ADR-0040 (accepted, unbuilt) this ADR would amend:

| Section | What changes |
|---|---|
| 1, "Extensions are separate projects" | It says every extension except software-kb moves out of tree. Decision 8 adds a second bundled, in-tree plugin: the verification workflow. It is held to the contract through the kit, as software-kb is |
| 2, "What is public", Context row | `kb` is added (a narrowed engine session), and `index` is defined as part of it (decision 2). `plugin_db` gains three conditions (decision 5) and is scoped like the session (decision 10); `kb_service` is narrowed and the unscoped reads answer within the caller's read set or leave with a warned release (decisions 11 and 12, question 6). Not a change: the row already says "`ctx.db` is deprecated for plugins and leaves the contract when #384 lands"; this ADR adds only the warned release before it goes |
| 2, Protocol row | A plugin gains a declared verb set, as data (decision 3) |
| 3, "Storage" | Plugin-owned tables become a declared capability of the native engine (decision 5). The `<name>_` prefix rule is already there and is unchanged |
| 7, "Migration order", step 0 | The #384 prerequisite "`ctx.kb_service`, `ctx.index` and `ctx.plugin_db`" becomes those three plus `ctx.kb`, with `ctx.index` defined as part of it. Step 3 (social needs `plugin_db` in hook context) stands and is why decision 5 keeps a table handle |

It keeps sections 4 (compatibility policy), 5 (trust model: installed code,
no sandbox), 6 (the tests a plugin runs in its own CI) and 8.

## In short

ADR-0040's contract is kept: one module to import, a test kit a plugin runs
on itself, a compatibility policy, no sandbox, `ctx.db` leaving, and
`plugin_db` for a plugin's own tables. What this ADR adds is the thing a
plugin reads and writes the KB through: a session on the engine interface,
scoped to what its caller may do and narrowed to what the plugin declared.
A plugin that keeps tables of its own reaches them through `plugin_db`, as
ADR-0040 decided, now marked as a capability of the native engine only. Plugins come in two tiers: a
type pack with no code, and plugin code that prefers binding to protocols. The
first real behaviour plugin is Pyrite's own verification workflow.

## Context

ADR-0040 promised `pyrite.plugin_api`, `pyrite.plugins.testing`, a fixture
plugin and a snapshot test of the public names. None exists yet.
`PluginContext` (`pyrite/plugins/context.py`) still exposes `db`. Across
`extensions/*/src`: `_raw_conn` 51 uses, `PyriteDB(` 43, `load_config(` 53,
`KBService(` 21, `pyrite.storage` imports 55, `ctx.kb_service` 1.
`get_db_tables` is implemented by three bundled extensions (encyclopedia,
social, software-kb). ADR-0056's count gives `get_db_columns` and
`get_migrations` no implementer among the five.

A plugin that reads core's index through a raw connection does not pass the
points core's reads pass (#1315), and breaks when storage's insides move.

#2614 observed that stabilising the present imperative plugin surface in
0.29 would fix its cost in place, and proposed two tiers over declarative
protocols.

The maintainer ruled on 2026-12-23: plugin-owned SQL tables stay, as a
capability of Pyrite's native engine only, and are not deprecated; the
protocol interface is meant to reduce the need for them.

## Decision

**1. What ADR-0040 keeps.** Sections 4, 5, 6 and 8, and everything in
sections 1 to 3 and 7 that the table above does not name.

**2. What a plugin is handed.**

- `ctx.kb` is an engine session for this call (ADR-0059 decision 6): reads
  and writes within the caller's grants, narrowed to the verbs the plugin
  declared.
- `ctx.index` is not a second handle. It is the index port of that same
  session: the reads ADR-0040 section 7 and ADR-0056 put on `ctx.index`
  (`query`, `types_satisfying`) are reads on the narrowed session, scoped
  the same way. Whether the contract spells this `ctx.index`, `ctx.kb.index`
  or both is conflict 4 below.
- `ctx.kb_service` stays for the alpha as the write path (ADR-0042
  decision 12).
- `ctx.db`, core's database handle, leaves the contract. ADR-0040 section 2
  already decided that ("deprecated for plugins and leaves the contract when
  #384 lands"). This ADR adds only the manner: it first warns at run time
  for one release, naming its replacements and the release that removes it
  (CONTRIBUTING, "Removing or renaming a public option"). The removal
  release is the maintainer's to name.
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

**5. Plugin-owned tables stay, as a capability of Pyrite's native engine
only, and are not deprecated** (the maintainer's ruling).

- `get_db_tables()` keeps working. A plugin that implements it declares one
  capability, "native tables", which the kit reports. A plugin without it
  runs on any implementation of the interface; one with it runs on the
  native engine.
- **The handle that reaches them is `ctx.plugin_db`, which ADR-0040
  already decided:** section 2 defines it as "SQL limited to the tables the
  plugin declared in `get_db_tables()`", section 3 requires each table name
  to start with `<name>_`, and section 7 says social needs it in hook
  context. None of that is new here. This ADR adds three conditions and
  nothing else: `plugin_db` is a capability of the native engine only; it
  is present only for a plugin that declared the capability; and on an
  implementation without the capability it is absent, and the kit says so.
  It is not built yet (`PluginContext` has no `plugin_db` today), so the
  tables that stay depend on it landing before `ctx.db` goes.
- What becomes of `get_db_columns()` and `get_migrations()` is conflicts 1
  and 2 below. This ADR does not decide them.

**6. Two tiers** (from #2614; the names are ADR-0056's).

| Tier | What it holds | Code |
|---|---|---|
| Type pack | Types, slot bindings to protocols, state machines, relationship types, orient profiles, saved views, a skill file | None. Readable by any tool that reads `kb.yaml` |
| Plugin code | Importers and connectors, exporters, linters, CLI verbs, MCP tools, workflows, its own tables and queries | Above `pyrite.plugin_api`; prefers binding to protocols (any type that is temporal and verifiable, say) over naming types, which is allowed (ADR-0056 section 6) |

#2614's open question (b), where protocol indexing lives, is answered by
ADR-0058: in the index port, beneath the line.

**7. The design test,** as this ADR's acceptance: the fixture plugin passes
the kit against two implementations of the engine interface, the native one
and a test-only in-memory one, importing only `pyrite.plugin_api`. Issue
#2723.

**8. The proving plugin is the verification workflow** (maintainer,
2026-12-23). What moves out of core into a bundled plugin written only
against `pyrite.plugin_api` is behaviour built on meta: running checkers,
deciding what to check and when, staleness *policy*, and ledger-heavy review
flows. What stays in core:

- meta itself: storage, the ledger format, append, read and rebuild
  (ADR-0058);
- reporting a record as stale when its `value_hash` no longer matches
  (ADR-0055 3a.4 and recorded decision 22): that is part of reading meta;
- **the `verifiable` protocol.** ADR-0056 lists it among the first-party
  protocols and its D7 recommends that a plugin may not define a protocol.
  So the plugin cannot own `verifiable`. Core keeps the protocol, its slot,
  its derived level and its operators; the plugin supplies behaviour that
  binds to it, like any other plugin code.

ADR-0047 (proposed: claims are content; Pyrite checks them deterministically
and applies verdicts; verifiers are callers) draws its line in a different
place, and that is conflict 6 below. No command, tool or field is removed
or renamed by the move. Core is tuned for KBs that use ordinary metadata and
no checkers, which is most of them. Issue #2724.

**9. An early integration plugin.** Proviso (evidence capture; ADR-0053) is
a good candidate for an early in-process integration plugin: it turns
captured evidence into typed entries, which exercises the importer shape of
plugin code without owning any table. It is a candidate, not a commitment
of this ADR.

## Moved from ADR-0056 (2026-12-25)

The maintainer accepted ADR-0056 on 2026-12-25 and moved here the questions
of how extension code is held to the caller. ADR-0056 keeps the boundary
(its section 1, property 1: every handle is the caller's) and the one kit
test that holds it (its section 1, property 2). What follows is the
mechanism: ADR-0056's former section 1 properties 2–6, now decisions 10–14
of this ADR, and its former D14, D15, D16, D17 and D21, now questions 6–10.
The text is ADR-0056's, with cross-references renumbered. Like the rest of
this ADR they are proposed, and each stays open as the maintainer's decision,
with its recommendation.

### Decisions 10–14: the required properties

Each is a statement of what must be true, not of how. Today's façade meets
none of them yet.

**10. `ctx.plugin_db` is scoped like the session** (formerly ADR-0056
property 2). This is the required property; how it is met is open
(question 10). Whichever option question 10 takes, every declared extension
table records the KB each row belongs to, so the read set and the kit test
(ADR-0056 section 1, property 2) have something to filter by. A read through
`plugin_db` returns only rows of KBs the caller may read. A write under a
change set leaves the canonical rows unchanged and is visible only inside
that change set until it lands, as entry writes are (#1315, #1840). A derived
extension table, being a copy of entry data, is held to this most strictly.
Today's `plugin_db` is a SQL handle on the extension's tables: free SQL over
it meets none of this, and a contract's wording cannot make it.

**11. `ctx.kb_service` is narrowed too** (formerly ADR-0056 property 3).
While it stays as the alpha write path (decision 2), its reads and writes are
bound to the same session: the caller's read set, the extension's declared
verbs and the caller's landing (question 6).

**12. The façade has no unscoped read** (formerly ADR-0056 property 4). The
`UNSCOPED` value of `index` reads, `search_semantic(kb_name=None)` (which
means the context's own KB, or every KB when the context has none,
`plugins/context.py:99`), and `ctx.config`'s KB listing and `get_kb` all
answer within the caller's read set, or leave the contract with a warned
release (question 6). This ADR's amendment of ADR-0040 section 2 carries it
(ADR-0056's amendment 2 to ADR-0040 points here).

**13. The session arrives per call** (formerly ADR-0056 property 5).
`set_context` runs once, at load, and one context serves every caller of a
server process. The session for the current caller reaches each handler,
hook, validator and tool call by a defined route (question 7), never by a
context stored at load.

**14. Refilling a derived extension table runs above the engine line**
(formerly ADR-0056 property 6). The engine never calls up (ADR-0058
decision 4). After the engine rebuilds its own tables, the service that ran
the rebuild calls each extension's refill, under the session of whoever asked
for the rebuild, one KB at a time. The refill is named by declaration, not by
a method (ADR-0056 D20): a table declared `derived` in `get_db_tables()` names
its refill callable in that table's declaration.

*Recommended: accept decisions 10–14 as stated.* ADR-0056 recommended them as
required properties; that ADR's kit test is how they are checked.

### Questions 6–10

These continue the numbering of "Questions for the maintainer" below.

**6. The unscoped handles** (formerly ADR-0056 D14). `ctx.kb_service`,
`UNSCOPED`, `search_semantic` with no KB on a context that has none, and
`config`'s KB listing. *Recommended:* narrow each to the caller's session
where it can be; where it cannot, warn for one release and withdraw it from
the extension contract. `ctx.kb_service` is excluded from withdrawal during
the alpha: it is the alpha write path, so it is narrowed (decision 11) and
not warned, as question 5 recommends (ADR-0042 decision 12).

**7. How the per-call session reaches extension code** (formerly ADR-0056
D15). Passed to each handler, hook, validator and tool call, or bound
ambiently for the call as the write target is today. *Recommended: passed
explicitly*, with the ambient form only as a shim for code written before
it.

**8. Extension tables' shape changes** (formerly ADR-0056 D16).
*Recommended:* a version and named migration steps on each `get_db_tables()`
declaration; the extension migrates its own tables through `plugin_db`,
limited to its `<name>_` tables, at install or upgrade, under the operator's
session, as an explicit administrative step (`pyrite` refuses to serve an
extension whose tables are behind its declaration until the step has run),
never inside a caller's request and never as part of `set_context`; native
only. Not "on load": that would need the context stored at load that
decision 13 forbids. This is not `get_migrations`, which migrates entry-type
schemas (ADR-0056 section 6; conflict 2 below).

**9. Where extension state tables live** (formerly ADR-0056 D17). In the
index database, as today, or in the application-state store of ADR-0058
decision 6. *Recommended:* the application-state store for `state` tables,
so a rebuild or a lost index never takes them; `derived` tables stay with the
index. Portable state remains entries and meta (decision 4). Either way a
`state` table can be the only copy of a record, which principles 5 and 7
allow only for machinery, not content (ADR-0056's `kb/design.md` amendment).
What a restore does to a `state` table follows from this: while it lives in
the index database, a restore of the index loses it unless it is backed up
with the index; in the application-state store, it follows that store's
backup. How `plugin_db` reaches a moved table, and its change-set overlay, is
question 10.

**10. How `plugin_db` meets decision 10** (formerly ADR-0056 D21). Free SQL
on a raw handle cannot be scoped by the contract's wording, so one of:
(i) the native engine wraps `plugin_db`: every declared table has a `kb`
column the engine filters on reads, and writes under a change set land in a
shadow table the engine overlays on reads inside that change set;
(ii) `plugin_db` becomes a structured handle: named reads and writes on
declared tables, no free SQL;
(iii) decision 10 binds only `derived` tables, and `state` tables are scoped
by the extension itself, checked by the kit test (ADR-0056 section 1,
property 2).
*Recommended: (i) for the alpha.* It keeps the SQL the three table-owning
extensions already have and puts the rule at one point, the engine's wrapper
(principle 8), where (ii) rewrites every extension and (iii) leaves state
tables to each author's care. Its cost: the engine must see every statement
to filter and overlay it (and refuse one that names an undeclared table),
each declared table needs a shadow table and overlay logic, and it is one
more native-engine mechanism to test. If question 9 moves `state` tables to
ADR-0058 decision 6's application-state store, `plugin_db` reaches them
through that store's handle and decision 10 binds that handle; the
change-set overlay for that store is undefined today and must be defined by
whichever ticket moves them.

## Conflicts with ADR-0056 (accepted 2026-12-25, #2589), and with ADR-0047 (proposed)

Each row was open. ADR-0056's rewrite of 2026-12-24 (its "Reconciled with ADR-0060" table), accepted 2026-12-25, settles rows 1–5; row 6's protocol/workflow split is settled, the ADR-0047 line stays open. Row 2 below misreads `get_migrations`, which migrates entry-type schemas, not tables; see ADR-0056 section 6. "The ruling" is the maintainer's of 2026-12-23 (plugin-owned
SQL tables stay, native-only, not deprecated).

| # | ADR-0056 says | This ADR said or implies | Which way the ruling points | Recommendation |
|---|---|---|---|---|
| 1 | `get_db_columns()` is withdrawn (its class (a): it becomes a protocol projection; no bundled extension implements it) | An earlier draft of this ADR listed it as "not deprecated" beside `get_db_tables` | Not clearly either way. The ruling is about plugin-*owned tables*. `get_db_columns` adds columns to *core's* tables, which is not a table a plugin owns | Follow ADR-0056: it is outside the ruling, and it cannot sit behind an interface that may not assume a plugin can alter the engine's tables (ADR-0058 decision 7) |
| 2 | `get_migrations` is in class (b): keeps working, warns, leaves on the schedule of its D6 (recommended: warn in 0.29, remove in 0.30); migrations follow ADR-0045 decision 8 | An earlier draft listed it as "not deprecated" | Towards keeping *some* way to change the shape of a table that stays. Not necessarily this method: no bundled extension implements it | The maintainer chooses: (i) `get_migrations` stays, limited to the plugin's own tables, as part of the native capability; or (ii) it leaves as ADR-0056 says and table shape changes go through `ctx.plugin_db`. Recommended (i): removing the only declared migration path for tables that stay contradicts "not deprecated" in effect |
| 3 | D8: plugin tables are **state only**; a plugin that wants a derived table asks core for a projection | Silent | Compatible. "Stay, not deprecated" does not say derived data may live in them, and state-only narrows what goes in a table without removing the tables | Accept D8, with one check first: what software-kb's tables hold has not been classified (#2362 shows review records there that exist nowhere else, which is state). A table that turns out to hold derived data needs a named path before D8 binds it |
| 4 | Freezes `ctx.index` with `query(text=, where=, agg=)` and `types_satisfying(*protocols)` in the 0.29 contract | Introduces `ctx.kb` and did not say what happens to `ctx.index` | The ruling is silent | One object, not two: `ctx.index` is the index port of the session `ctx.kb` (decision 2), so both ADRs' reads pass one scope check. Which spelling is frozen is the maintainer's; recommended: freeze `ctx.index` as ADR-0056 has it, and `ctx.kb` as the session it belongs to |
| 5 | Its amendment 2 to ADR-0040 narrows `plugin_db` from "the tables the plugin declared in `get_db_tables()`" (ADR-0040 as accepted) to the plugin's **state** tables | Keeps `plugin_db` as ADR-0040 has it and adds native-only, present only if declared, absent elsewhere (decision 5). It does not say "state only" | Towards the handle existing. Silent on state-only | The two amendments stack without contradiction if row 3 (D8) is accepted: then every declared table is a state table and the two definitions name the same set. If D8 is not accepted, ADR-0056's wording would hide a declared table from its own plugin; decide row 3 first. "Never the database" in this ADR's title means never core's handle |
| 6 | Freezes the 8 methods of its class (c), which includes `get_db_tables`, `get_hooks` and `get_rubric_checkers`; lists `verifiable` as first-party core; D7: no plugin-defined protocols | Decision 8 moves verification workflow to a plugin | Towards the plugin (maintainer, 2026-12-23: the workflows on meta are plugin territory) | Core keeps the `verifiable` protocol; the plugin supplies behaviour (decision 8). **The line with ADR-0047 is not settled:** ADR-0047 has Pyrite itself run the deterministic checks and apply verdicts, with verifiers as callers. Recommended reading: the deterministic check and the verdict write are core *primitives* (they are operations on the file and on meta), and the plugin is the caller that decides when to run them and what a review flow does. The inventory on #2724 is the evidence for where that line falls; the maintainer draws it |

**Where this stands:** rows 1 to 5, and row 6's split between the
`verifiable` protocol (core) and the verification workflow (a plugin), are
settled in ADR-0056's rewrite of 2026-12-24, which the maintainer accepted on
2026-12-25 (question 1). Ownership follows the recommendation both ADRs
carry: ADR-0056 owns the protocol model, the method sort and the query
algebra; ADR-0060 owns the handle a plugin is given, the declared verbs, the
native-tables capability and the design test; each cites the other for the
rest. Since 2026-12-25 ADR-0060 also owns how each handle is held to the
caller: decisions 10–14 and questions 6–10, moved from ADR-0056 and open
here. ADR-0056 keeps the boundary and its kit test. **Still open:** those
moved items, and the ADR-0047 line in row 6, where core's deterministic
checks and verdict writes end and the plugin's workflow begins. The
maintainer draws that line from the inventory on #2724.

## Alternatives considered

- **Build ADR-0040 as accepted, with no engine session.** ADR-0040 already
  removes `ctx.db` and gives a plugin `kb_service`, `index` and `plugin_db`.
  What it lacks is a statement of what `index` is scoped by: its reads take
  `readable_kbs` as an argument the plugin passes, so scoping is still the
  plugin's to remember, and nothing narrows a plugin to the verbs it
  declared. It would work; it would leave #1315's class of fault to review.
- **Deprecate plugin-owned tables now.** Rejected by the maintainer for now.
- **No table handle: plugins with tables keep `ctx.db`.** Then `ctx.db`
  never leaves, and every plugin keeps a route around the scope check.
- **Defer the plugin contract until many users is done.** The plugin handle
  and the many-users rules are the same session (ADR-0059); designing them
  apart risks two enforcement points.

## Consequences

- The five bundled extensions convert one at a time (#384), each lowering
  the extension-boundary baseline by a counted number. The three that own
  tables declare the native capability and keep them, reached through
  `ctx.plugin_db`.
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

1. **Reconcile with ADR-0056 and ADR-0047:** rows 1 to 6 above are settled in
   ADR-0056's rewrite of 2026-12-24, accepted 2026-12-25. The ADR-0047 line
   (row 6) stays open.
2. The release that removes `ctx.db` (decision 2).
3. Are the three conditions decision 5 adds to ADR-0040's `plugin_db`
   (native-only, present only if declared, absent elsewhere) right?
4. Is the verification plugin bundled and on by default, so every existing
   command keeps working with no configuration? Recommended: yes. This adds
   a second in-tree plugin to ADR-0040 section 1.
5. Should writes fold into `ctx.kb`, with `ctx.kb_service` warned too?
   Recommended: no, not in the alpha; it reopens ADR-0042 decision 12.

Questions 6 to 10 (the unscoped handles, how the per-call session reaches
extension code, extension tables' shape changes, where extension state tables
live, how `plugin_db` is scoped), and decisions 10 to 14 they serve, moved
here from ADR-0056 on 2026-12-25. They are in the section "Moved from
ADR-0056 (2026-12-25)", each with its recommendation.
