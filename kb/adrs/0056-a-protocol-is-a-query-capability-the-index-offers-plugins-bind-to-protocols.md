---
id: adr-0056
title: "Protocols are the engine's query capabilities; extensions are the escape hatch"
type: adr
tags:
- architecture
- protocols
- plugins
- index
- search
- extensions
- contract
importance: 5
adr_number: 56
status: proposed
date: "2026-12-17"
revised: "2026-12-24"
links:
- target: adr-0014
  relation: amends
  kb: pyrite
- target: adr-0017
  relation: amends
  kb: pyrite
- target: adr-0045
  relation: amends
  kb: pyrite
- target: adr-0040
  relation: amends
  kb: pyrite
- target: adr-0058
  relation: related
  kb: pyrite
- target: adr-0059
  relation: related
  kb: pyrite
- target: adr-0060
  relation: related
  kb: pyrite
- target: adr-0061
  relation: related
  kb: pyrite
- target: adr-0047
  relation: related
  kb: pyrite
- target: adr-0029
  relation: related
  kb: pyrite
- target: adr-0028
  relation: related
  kb: pyrite
- target: adr-0034
  relation: related
  kb: pyrite
- target: adr-0051
  relation: related
  kb: pyrite
---

# ADR-0056: Protocols are the engine's query capabilities; extensions are the escape hatch

> **Proposed** (2026-12-17; rewritten 2026-12-24 to the maintainer's framing).
> The maintainer accepts or rejects it; nothing here is decided until then, and
> every amendment below is worded as proposed. It changes no code and no file
> format. Each claim is marked **checked** (read or run) or **assumed**. The
> spike behind it is in the pull request that adds this file.

## In short

The maintainer's direction (2026-12-17): "Protocols are kinds of search
capability offered by the database. The spelling may be domain specific, but
those kinds of search are what protocols enable." And (2026-12-24): "What we
have is extensions mixed with protocol mixins. Extensions are not backed 100%
by the engine, and can do custom things. Protocols should be extracted into a
fixed central engine, and what is done now is still supported, but as an
extension rather than as core machinery. Protocols are designed to handle most
information, but you need an escape hatch sometimes."

So there are **two layers with two different promises**:

| | Protocols | Extensions |
|---|---|---|
| What | A fixed, central set of query capabilities: slot map, one derived table, typed operators | Custom types, tables, queries, hooks, verbs and tools: today's plugin machinery, mixins included |
| Owned by | Core; part of the engine interface (ADR-0058), so every engine implements all of it | The extension's author |
| Promise | The same answers on every engine, within the caller's read scope and change set, rebuilt from files | Supported and versioned, but not engine-backed: it may be engine-specific and declares so |
| For | Most information | What protocols cannot express |

A protocol is a **declared query capability** with three parts:

1. **A slot map.** It says which fields of a type fill the protocol's slots.
   The field names are the domain's; the slots are the protocol's.
2. **A canonical derived table in the index.** A pure, deterministic
   projection of an entry (its file and its declared meta) into zero or more
   rows keyed by `(kb, id)`. It is recomputed and never written to a file.
3. **Typed query operators** over that table (`overlaps`, `within`,
   `sum by unit`, `descendants_of`), exposed through one where-clause algebra
   and composed with full-text search in one plan.

An extension is everything else, and it is not second class: it is the escape
hatch, kept on purpose. What it may not do is reach past the caller: whatever
an extension reads or writes goes through the session ADR-0059 and ADR-0060
give it. Section 1 lists the properties that make that hold, and the handles
of today's façade that must change before it does. It is not a sandbox.

It is not a cutover blocker. It settles what the engine promises and what the
plugin contract freezes.

## Context

> Evidence below was read on `dev` at `4c0f57c3` (2026-12-17). Since then
> ADR-0055 was accepted and ADRs 0057 to 0061 (the engine interface, the caller
> as data, the plugin contract, conformance) were proposed. Line numbers may
> have moved; the first implementation ticket rechecks every citation it uses.

### What a protocol is today (checked)

- **Six mixin classes.** `PROTOCOL_REGISTRY` (`pyrite/models/protocols.py:176`)
  holds `assignable`, `temporal`, `locatable`, `statusable`, `prioritizable`
  and `parentable`. Each is a dataclass with fixed field names
  (`temporal` is `date`, `start_date`, `end_date`, `due_date`, `:43-51`).
- **Satisfaction is checked by two CLI commands and nothing else.**
  `check_protocol_satisfaction` (`protocols.py:244`) is called from
  `pyrite protocol check` (`cli/protocol_commands.py:113`) and `pyrite schema`
  (`cli/schema_commands.py:613`). No query, service, validator or tool asks
  which types satisfy a protocol.
- **The check tries the nominal tier first** (`protocols.py:291-293`), then
  dataclass fields, then the schema. ADR-0045 decision 5 makes the schema the
  authority; the code order is still the reverse. A protocol is satisfied only
  when the type has **every** field under the mixin's own name, so a type whose
  date is `filed_on` cannot be `temporal`.
- **Nobody declares one.** `pyrite protocol check -k pyrite` on this
  repository's own KB (1,009 entries) prints "No types with protocol
  declarations found". No `kb.yaml` and no extension preset in the repository
  has a `protocols:` key. No extension implements `get_protocols`.
- **The index ignores the declaration.** It promotes a field to a column
  because of its **name** (`for key in PROTOCOL_COLUMN_KEYS`,
  `storage/index.py:775`), whether or not the type declares the protocol.
- **Four queries read those columns:** `find_by_assignee`, `find_overdue`,
  `find_by_status`, `find_by_location` (`storage/queries.py:362-488`), each an
  equality, `<` or `LIKE` on one column, each with its own MCP tool
  (`server/tool_schemas.py:503-586`). `get_timeline` reads `date` and
  `importance` (`backends/base_backend.py:1570`). Search takes a fixed list of
  filters (`queries.py:24-42`: type, tags, date range, lifecycle, `fips`,
  `state`, `status`).
- **Three edge stores, one traversed.** Wikilinks and typed links are in
  `link`, typed references in `entry_ref`, reified relationship entries in
  `edge_endpoint` (`storage/models.py:159`, `:203`, `:226`). Backlinks,
  outlinks, the graph and orphans read `link` only
  (`base_backend.py:1155-1470`).

So a protocol today is a field-name convention with a checker beside it. The
capability the direction describes exists only as six promoted columns.

### What the extensions do instead (checked)

- **Queries are rebuilt in Python, per type name.** The journalism timeline
  loads up to 5,000 rows for each of three hard-coded types and filters dates
  and actors in a loop (`queries.py:38-58` in `pyrite_journalism_investigation`).
  Money flow loads up to 5,000 transactions (`money_flow.py:17`), sums amounts
  as floats (`:231`) and adds the totals with no partition by currency
  (`:261-263`), although each transaction carries one (`:38`).
- **Or in raw SQL on core tables.** software-kb has 25 `_raw_conn` sites in
  `plugin.py`, starting with `SELECT * FROM entry WHERE entry_type = 'adr'`
  (`plugin.py:892`). Raw reads bypass the change-set overlay (#1315) and are
  what #384 removes.
- **Everything binds to type names.** The five validators hold 27
  `entry_type == "<name>"` branches between them; across the five extensions'
  sources there are 92 comparisons of `entry_type` with a literal.
- **Types are almost pure data.** Of the 27 extension entry classes, 26 define
  no method beyond `to_frontmatter` and `from_frontmatter`. The exception is
  journalism's `ClaimEntry` (`valid_transitions`, `can_transition_to`,
  `auto_confidence`), as ADR-0045 already noted.
- **Half the plugin protocol is data.** Of `PyritePlugin`'s 20 methods at that ref (21 now, section 6), 10
  return static data about types, 5 have no implementer in tree
  (`get_db_columns`, `get_collection_types`, `get_migrations`,
  `get_protocols`, `get_rubric_checkers`), and 8 are code that data cannot
  replace. The table is under "Plugin tiers".

### Feasibility (measured; synthetic, so sizes are real and shapes are not)

One seeded script, 100,000 entries, 700,000 projected rows (one interval, one
point and one quantity per entry, a 4-ary parent tree and 300,000 random
links). SQLite 3.53.1 in memory through Python's `sqlite3`; PostgreSQL 16.15
with no extension installed. Best of five runs.

| Measure | SQLite | Postgres |
|---|---|---|
| Interval overlap, 472 hits | 1.9 ms (B-tree on start, end) | 0.7 ms (`int4range`, GiST) |
| The same filter by `json_extract` over metadata (today's only route for a field with no column) | 48 ms | not run |
| Points in a 2 by 2 degree box | under 0.01 ms (R-tree); 3.2 ms by scan | 0.06 ms (`point <@ box`, GiST) |
| Sum by (unit, kind), integer minor units, 100,000 rows | 14.7 ms, exact | 17.8 ms, exact; `numeric(20,2)` agrees |
| Descendants in a tree, 18,079 found | 16 ms | 24 ms |
| Reachable within 3 hops, 300,000 edges | 0.05 ms | 0.2 ms |
| Full text and interval and quantity in one statement, top 20 | 24 ms | 17 ms |
| Recursive walk down a 200,000-deep chain | 106 ms, no limit hit | 378 ms, no limit hit |
| A three-node cycle under `UNION` | terminates | terminates |
| Compute the projections in Python | 3.2 microseconds per entry | same code |
| Load and index all 700,000 rows | 1.0 s | 4.6 s |

- **R-tree:** compiled into this build (`ENABLE_RTREE`, `ENABLE_GEOPOLY`,
  `ENABLE_FTS5`). It is a compile option, so a build without it must fall back
  to the scan, which the table shows is acceptable at this size.
- **Fixed point:** integer minor units are exact on both backends and the
  100,000-row total used 1.7e13 of the 9.2e18 an `int64` holds. A running
  Python float sum of the same amounts was off by 0.0003; SQLite's own
  `sum()` over floats showed no error at this size.
- **Rebuild cost:** `pyrite index build` on this repository's KB took 9.0 s
  for 1,009 entries, about 9 ms per entry end to end. Projecting and loading
  seven rows per entry adds about 13 microseconds (**estimate**, from the two
  measurements above), under 0.2 percent.

## Decision

### 1. Two layers

**Protocols are core machinery; extensions are not.** The protocol set, its
tables and its operators live beneath the engine line (ADR-0058), behind the
index port. They are the only query capabilities the engine promises, and an
engine conforms only if it offers all of them with equal answers (ADR-0061).

**Today's machinery stays, as extension machinery.** The protocol mixins, the
21 `PyritePlugin` methods, plugin-declared tables and custom queries keep
working. They move out of *core's* contract into the *extension* contract: a
supported, versioned API that is allowed to depend on Pyrite's native engine.
Nothing in use is removed by this ADR. The one withdrawal is `get_protocols`,
which no in-tree extension implements (section 6, D13). Where a type pack or a
protocol does the same job with less code, the docs and the template say so,
and that is the only pressure.

**The escape hatch has one boundary it cannot cross: the caller.** This is
where the authorization design (ADR-0059) meets this ADR. It is **not a
sandbox** (ADR-0040 section 5, ADR-0059 decision 6): extensions are installed
code, and the boundary holds because of the handles an extension is given and
the kit's checks on what it imports, not because the process stops it. Today's
façade does not yet meet it. The required properties, each a statement of what
must be true, not of how:

1. **Every handle is the caller's.** An extension reads and writes only
   through the narrowed engine session for the current call (`ctx.kb`,
   ADR-0060 decision 2), its index port (`ctx.index`), `ctx.plugin_db` and,
   while it stays as the alpha write path, `ctx.kb_service` (property 3).
   Core's database handle is not among them (ADR-0040 section 2).
2. **`ctx.plugin_db` is scoped like the session.** This is the required
   property; how it is met is open (D21). Whichever option D21 takes, every
   declared extension table records the KB each row belongs to, so the read
   set and the kit test (property 7) have something to filter by. A read
   through `plugin_db` returns
   only rows of KBs the caller may read. A write under a change set leaves the
   canonical rows unchanged and is visible only inside that change set until
   it lands, as entry writes are (#1315, #1840). A derived extension table,
   being a copy of entry data, is held to this most strictly. Today's
   `plugin_db` is a SQL handle on the extension's tables: free SQL over it
   meets none of this, and a contract's wording cannot make it.
3. **`ctx.kb_service` is narrowed too.** While it stays as the alpha write
   path (ADR-0060 decision 2), its reads and writes are bound to the same
   session: the caller's read set, the extension's declared verbs and the
   caller's landing (D14).
4. **The façade has no unscoped read.** The `UNSCOPED` value of `index`
   reads, `search_semantic(kb_name=None)` (which means the context's own KB,
   or every KB when the context has none, `plugins/context.py:99`), and
   `ctx.config`'s KB listing and `get_kb` all answer within the caller's read
   set, or leave the contract with a warned release (D14). ADR-0040's
   section 2 amendment below carries this.
5. **The session arrives per call.** `set_context` runs once, at load, and one
   context serves every caller of a server process. The session for the
   current caller reaches each handler, hook, validator and tool call by a
   defined route (D15), never by a context stored at load.
6. **Refilling a derived extension table runs above the engine line.** The
   engine never calls up (ADR-0058 decision 4). After the engine rebuilds its
   own tables, the service that ran the rebuild calls each extension's refill,
   under the session of whoever asked for the rebuild, one KB at a time. The
   refill is named by declaration, not by a method (D20): a table declared
   `derived` in `get_db_tables()` names its refill callable in that table's
   declaration.
7. **One test holds it.** The kit runs the fixture extension's reads through
   `ctx.kb`, `ctx.index`, `plugin_db` and `kb_service` as two callers with
   different read sets, in and out of a change set. The oracle: each read run
   under the operator's session and then filtered to the caller's read set
   and landing must equal the same read run under the caller's session; the
   test fails on any difference (principle 8). This works for state tables
   and custom tables as well as entry data. Where the protocol algebra can
   express the read, the answer is also compared with the algebra's, as an
   extra check. That test, not this text, is the boundary.

### 2. The definition of a protocol

**A protocol is a query capability the engine offers.** It is defined by core
and has exactly three parts: slots, one canonical derived table, and typed
operators. A set of fields with no table and no operator is not a protocol;
it is fields, which an extension may still index for itself.

This sharpens ADR-0045's model and does not replace it. ADR-0045's part 1
(the data contract) becomes the slot map. Its part 2 (derived information and
operations) becomes the table and the operators. Its parts 3 and 4 (explicit
operations such as claim, and refusals such as a state machine) are unchanged:
they are operations **bound to** a protocol, and they still never write a file
as a side effect of another write.

**The table is a logical contract.** Callers and extensions see a protocol
only through its operators. Where the rows live is the engine's business: a
protocol with at most one row per entry (`statusable`, `assignable`,
`prioritizable`) may stay as columns on `entry`, as today.

**A projection is a pure function** of one entry's file, its declared meta
records and the KB's schema. It reads no other entry, no clock and no index
state. Two rebuilds of the same files give the same rows. Anything that needs
another entry (a parent's completion, a subtree total) is an operator over the
tables, computed at query time.

**The set is fixed by core.** A new protocol is a core change with its own ADR
and its own conformance vectors. An extension that needs a capability the set
lacks builds it for itself, as an extension, and that is a signal to core
that a protocol may be missing (the growth rule in section 3).

### 3. The first-party set

The six existing names are kept (the maintainer's decision of 2026-10-03).
Slot names in the first column of each row are illustrative until the first
implementation ticket fixes them.

| Protocol | Slots | Canonical table, one row per | Operators |
|---|---|---|---|
| `temporal` (exists) | `at`, or `start` and `end`; `due` | bound slot: half-open interval `[start, end_excl)`, a precision (`year`, `month`, `day`, `timestamp`), an open-ended flag, a role (`span` or `due`) | `overlaps`, `before`, `after`, `during`; `due.before(now)` is today's "overdue" |
| `locatable` (exists) | `place`, `point`, `area`, `jurisdiction` | bound slot: kind (`point`, `address`, `area`, `jurisdiction`), label, lat, lon, bounding box, code; a spatial index where the backend has one | `within(box)`, `near(point, km)`, `in(jurisdiction)`. ADR-0026's `fips` and `state` columns are jurisdiction rows |
| `quantifiable` (new) | `value`, `unit`, `kind`, `as_of`, `period` | bound quantity: value as integer minor units with a scale, unit, kind, a `summable` flag, `as_of`, a period interval | comparisons; `sum`, `avg`, `min`, `max`, `count`, always partitioned by `(unit, kind)`. A sum across units, or of a non-summable kind (a balance, a percentage), is refused |
| the graph protocol (new; working name `connective`) | `from`, `to`, `relation`; a reference field; a `parent` field | edge: source, target, relation, origin (`wikilink`, `reference`, `relationship entry`), the entry that asserts it, and the relation's topology (`tree`, `dag`, `network`, `symmetric`) | `links_to`, `linked_from`, `descendants_of`, `ancestors_of`, `reachable(from, relation, hops)`, and for a `dag` relation `blocked` and `ready` |
| `parentable` (exists) | `parent` | a binding into the edge table, relation `parent`, topology `tree` | the graph operators; derived completion stays `derive_completion` (ADR-0045 decision 7) |
| `identifiable` (new) | `aliases`, `identifiers` | alias: the text, its normalised form, kind (`name` or `identifier`), scheme | `resolves(text)`, `shares_identifier_with` |
| `verifiable` (ADR-0047, proposed) | `claims` | entry: derived level, counts by outcome, oldest check; inputs are the claims in the file and the check records ADR-0055 puts in meta | `level = confirmed`, `stale(max_age)` |
| `statusable` (exists) | `status` | entry: status and its category from the type's state machine (open, settled) | `=`, `in`, `settled`, `open` |
| `assignable` (exists) | `assignee`, `assigned_at` | entry | `=`, `unassigned` |
| `prioritizable` (exists) | `priority` | entry: the value and its rank in the field's declared order | `=`, ordering by rank |
| `claimable` (a bundle; ADR-0014's name) | `statusable` and `assignable` | **state, not derived**: the queue and lease rows of ADR-0029 section 4 | `available`, `lease.expired`; the explicit operation is the claim |

Notes that the table cannot carry:

- **One edge table.** `link`, `entry_ref` and `edge_endpoint` become one
  projection. ADR-0045's two "defined now" candidates land here: the
  dependency protocol is a relation with `dag` topology, and the References
  derivation is the `reference` origin. Neither needs a table of its own.
  Backlinks, outlinks, the graph and orphans read only `link` today. Each
  gains an `origin` option on the CLI, MCP and REST, not only on the algebra:
  `origin=wikilink` gives today's answer, `origin=all` adds typed references
  and relationship entries. **If D19 makes `all` the default, users see a
  change:** those edges appear and some "orphans" stop being orphans. In
  0.29, as D19 recommends, `all` is opt-in and `wikilink` stays the default.
  Either way the edge table ships with a parity test that names every
  difference between the two answers on this repository's KB, and a
  changelog entry.
- **`claimable` is the one table that is not a projection.** `status`,
  `assignee` and `assigned_at` stay in the file and the claim is still judged
  on the file's bytes (ADR-0055, recorded decision 11). Lease expiry and
  renewal are runtime state in the database and are lost by a restore, not a
  rebuild. It is listed so that nobody models a lease as derived.
- **`prioritizable` needs the order.** The mixin types `priority` as an
  integer (`protocols.py:133`), the column is a string (`models.py:70`), and
  software-kb stores `high`, `medium`, `low`. The slot map carries the order.
- **The set grows by ADR-0045's rule**, restated for this model: a protocol
  is added when a query needs a table and an operator that no existing
  protocol gives. It is not added to match a list.

### 4. How slots are declared

A type keeps naming its protocols as today, and binds slots only where its
field names differ from the protocol's defaults:

```yaml
types:
  transaction:
    protocols: [temporal, quantifiable]
    fields:
      date: {type: date}
      amount: {type: number}
      currency: {type: text}
      sender: {type: object-ref}
      receiver: {type: object-ref}
    slots:
      quantifiable: {value: amount, unit: currency, kind: payment}
      connective: {from: sender, to: receiver, relation: paid}
```

- **`protocols: [...]` does not change shape.** It is already in `kb.yaml`
  files (ADR-0017). `slots:` is a new optional key beside it, so an older
  reader meets an unknown key and reports it (ADR-0055 decision 7.3) instead of
  misreading a key it knows.
- **Default slots are today's field names.** `temporal` with no `slots:` entry
  binds `date`, `start_date`, `end_date` and `due_date`, which is what the
  index already promotes. No existing KB has to change.
- **A plugin declares slots for its own types as data**, in the type pack's
  schema. It may also return the same mapping from `get_type_metadata()`, as
  `field_aliases` does (#697). No method is added.
- **Satisfaction is structural, against the schema, through the slot map**
  (ADR-0045 decision 5). A type satisfies a protocol when each required slot is
  bound to a declared field of a compatible field type. The schema binding is
  tried first. Inheriting a mixin (the nominal tier) still counts after it,
  as an extension's way to satisfy a protocol, and the report names the
  `kb.yaml` binding that would make the type portable.
- **A constant may fill a slot** (`kind: payment` above), so one type can
  carry two quantities of different kinds by listing two bindings.
- **What is not declared is not guessed**, with one exception that keeps
  today's behaviour: see decision D4.

### 5. The query algebra

One where-clause grammar, the same on every surface:

```
where     := clause ("and" clause)*
clause    := path op value | path "." operator "(" args ")"
path      := field | "metadata." field | protocol "." attribute
aggregate := fn "(" path ")" "by" path ("," path)*
```

```
temporal.overlaps(2024-01, 2024-04)
quantifiable.value >= 10000 and quantifiable.unit = USD
connective.reachable(acme-holdings, relation=owns, hops=3)
connective.descendants_of(epic-plugin-contract) and statusable.open
sum(quantifiable.value) by quantifiable.unit, quantifiable.kind
```

| Surface | Spelling |
|---|---|
| CLI | `pyrite search "merger" -k kb --where '<clause>'` (repeat for `and`), `--agg '<aggregate>'`; the same two options on `pyrite list` |
| MCP | `where` and `agg` arguments on `kb_search` and `kb_list`; their encoding is open (below) |
| REST | `where` and `agg` parameters on the search and list routes; encoding open (below) |

- **`and` only, for now; `or` and `not` are reserved.** The grammar names
  them as keywords so that adding them later is not a breaking change; until
  then a clause that uses them is refused with the same error as any unknown
  operator.
- **The CLI spelling comes first; the MCP and REST encodings are open.** The
  string grammar above is the CLI's. Whether MCP and REST take the same string
  or a structured form of the same clauses (a JSON list an agent can build
  without quoting) is decided by the first ticket that adds them, with this
  rule fixed now: every surface parses to the same clause tree and is refused
  with the same error code.
- **It is a separate argument, never part of the search text.** The text stays
  literal, which avoids the lexical problem ADR-0028 was written around.
- **One parser, one compiler per backend, one error.** A clause that names an
  unknown protocol, attribute or operator, or gives a value of the wrong type,
  is refused with one error code and the position of the fault. A clause that
  names a protocol no type in the KB satisfies returns nothing and says so, as
  a type filter that matches nothing does (ADR-0055 decision 5.3).
- **A plain field is a path.** `status = open` and `metadata.k = v` follow
  ADR-0051: one level, a second spelling of the same field.
- **Full text composes in one plan.** The compiler joins the full-text table
  to the protocol tables it needs (measured above at 24 ms and 17 ms).
- **Reads stay bounded** (ADR-0034). A traversal has a hop limit with a
  documented default and maximum; an aggregate returns a bounded number of
  groups; a truncated answer says it is truncated.
- **Read scope is applied by the compiler**, once: every operator is limited
  to the KBs the caller can read, and an edge to an unreadable entry reads as
  an edge to a missing one, as `get_graph_data` does now
  (`base_backend.py:1276-1284`). The change-set overlay (#1315, #1840) is
  applied at the same point.
- **Existing options stay.** `--type`, `--tag`, `--status`, the date range,
  `kb_find_overdue` and the rest keep working and compile to the same algebra.
  This ADR proposes no removal of any of them.

### 6. Extensions: the escape hatch

**Two shapes, one contract.**

- **A type pack** is files only: a `kb.yaml` fragment (types, fields,
  `slots`, state machines, relationship types with their topology, type
  mappings, saved views) and a `SKILL.md`. It has no Python, works on any
  engine, and is exactly as trusted as a KB's own `kb.yaml`: it can name no
  module, entry point or URL (ADR-0040, P-K1). It is the recommended way to
  add a domain whose needs the protocols cover.
- **Extension code** does anything else: importers and connectors,
  exporters, linters, CLI verbs, MCP tools, hooks, workflows, custom types
  with their own classes, its own tables and its own queries over them.

**Binding to protocols is preferred, not required.** Code that asks the
registry which types satisfy `temporal` works for every KB; code that names an
entry type works for the KBs that have that type. Both are allowed. The
conformance kit counts entry-type names in extension code and reports the
count, so an author can see how much of the extension is portable; it does not
fail on them.

**Engine-specific is declared.** An extension that uses a capability only
Pyrite's native engine has (its own SQL tables through `ctx.plugin_db`, columns
on core's tables through `get_db_columns`) declares the capability "native", as ADR-0060
decision 5 has it. The kit reports it, the extension runs on the native
engine, and on any other engine it is refused at load with the capability
named. An extension that declares nothing native runs on any conforming
engine.

**The 21 methods, sorted by layer** (implementers out of the five in-tree
extensions; the first draft counted 20 at `4c0f57c3`, before
`get_meta_field_defaults` arrived with #2620):

| Where it lives | Methods | Count |
|---|---|---|
| Extension API, supported: code | `get_cli_commands` (5), `get_mcp_tools` (5), `get_validators` (5), `get_rubric_checkers` (0), `get_hooks` (2), `get_orient_supplement` (1), `get_db_tables` (3), `set_context` (5), `get_migrations` (0) | 9 |
| Extension API, supported: data a type pack can also declare | `get_entry_types` (5), `get_type_mappings` (1), `get_kb_types` (5), `get_kb_presets` (5), `get_field_schemas` (1), `get_type_metadata` (2), `get_relationship_types` (3), `get_workflows` (2), `get_collection_types` (0), `get_meta_field_defaults` (1) | 10 |
| Extension API, native only | `get_db_columns` (0): it alters core's own tables, which the engine interface may not assume (ADR-0058 decision 7) | 1 |
| Withdrawn | `get_protocols` (0): it returns mixin classes, which no longer define a protocol (section 2), and no extension implements it | 1 |

- **The ten data methods are not deprecated.** A type pack is the simpler
  route and the template uses it; the methods keep working for code that
  prefers them. Each reads into the same schema a pack declares, so a KB sees
  one merged schema either way.
- **`get_db_columns`** keeps working on the native engine and is marked
  native. New code is pointed at a slot binding (if a protocol fits) or its
  own table (if not). Whether it is later deprecated is the maintainer's
  decision, not this ADR's (D6).
- **`get_migrations`** is what its docstring says: migrations of an entry
  type's *schema* (`entry_type`, `from_version`, `to_version`, a Python
  `fn`), so it is code, not data, and has nothing to do with tables. It stays
  supported. ADR-0045 decision 8 (a migration is declared by the schema, so a
  removed plugin takes none with it) remains the target for type packs; how a
  pack declares one is the type-pack ticket's question.
- **An extension table changes shape through its own declaration.** A table
  declared in `get_db_tables()` carries a version and names its migration
  steps. The migration runs at install or upgrade, under the operator's
  session, as an explicit administrative step (`pyrite` refuses to serve an
  extension whose tables are behind its declaration until it has run), never
  inside a caller's request and never as part of `set_context`: the extension migrates its own
  tables through `plugin_db`, limited to its `<name>_` tables (D16). Running
  it at load would need the context stored at load that section 1, property
  5, forbids.
  ADR-0060's conflict 2 read `get_migrations` as this path; it is not.
- **Extension tables may hold derived data** as well as state. That is part of
  the escape hatch. Each table is declared `derived` or `state` in its
  `get_db_tables()` declaration, which feeds #1487's registry, so a rebuild
  knows to refill or keep it. A `derived` declaration names its refill
  callable (section 1, property 6). Both are keys on the existing
  declaration; no method is added.
- **`get_validators` and `get_rubric_checkers`** can learn the protocols a
  type satisfies, as a key in the context they already receive, so a linter
  can say "any `quantifiable` entry needs a unit" without naming types. No
  signature changes.
- **Within the tools that stay:** the extensions serve 58 MCP tools (37 read,
  20 write, 1 admin). About 27 of the 37 read tools are a filter, an aggregate
  or a traversal over entry fields and could become saved views over the
  algebra (an **estimate** from tool names and journalism's `queries.py`).
  Doing so is an option each extension takes for its own reasons (fewer tools
  installed, #2614's point that installed extensions push MCP from about 52
  tools to about 110); this ADR requires none of it.

**One rule holds from now, before any of this is accepted:** no method is
added to `PyritePlugin`. A new need is met by a protocol, a type-pack key or
the session the extension is handed.

### 7. Derived, never in files (ADR-0055 and #1487)

- **A projection is never written to an entry file and never under
  `.kb/meta/`.** ADR-0055 decision 1 already says derived values "are not
  meta records: they are recomputed into the index". Deleting the index loses
  no projection that a rebuild does not restore.
- **Meta is an input, not an output.** A projection may read a declared meta
  record (`verifiable` reads claim-check records); it writes none.
- **Three declarations stay three facts** (extending ADR-0055 decision
  3a.11): `managed_fields` says who may write a key, `meta_fields` says where
  it lives, `slots` says which query capability reads it.
- **The format contract does not cover projections.** ADR-0055 scopes itself
  to what is on disk. `slots:` is an additive `kb.yaml` key and is documented
  in the format page; the tables and operators are the index's contract.
- **Every protocol table is declared `derived`** in #1487's registry of
  tables, and a rebuild drops and refills it. The claim queue and lease rows
  are declared `state`. An extension's own table is declared `derived` (a
  rebuild calls the refill callable its `get_db_tables()` declaration names,
  above the engine line, as section 1 property 6 says) or `state` (a rebuild
  keeps it). What a restore does to a `state` table depends on D17: while it
  lives in the index database, as today, a restore of the index loses it
  unless it is backed up with the index; if D17 moves it to the
  application-state store, it follows that store's backup. A table declared
  neither fails #1487's test, which is the guard for this section.
- **Derived values keep their label on reads** (ADR-0045 decision 3). An
  operator's result is returned under a derived key and is refused if sent
  back as a field.

### 8. What the 0.29 contract freezes

Two contracts, with different promises:

- **The engine contract (frozen, every engine):** the protocols built and
  released by the freeze, each with its slots, operators and the attributes
  they expose; the slot-map shape in `kb.yaml`; the where-clause clause tree
  and its error; the derived-label rule. A protocol that lands later joins the
  engine contract in the release that ships it, with its vectors (D18).
  Conformance vectors grade it; ADR-0061 (proposed) has no protocol or query
  level yet and needs one.
- **The extension contract (frozen as an API, native engine assumed where
  declared):** the 19 supported methods with the narrowings above, including
  `get_db_tables`, which needs the native capability; the façade of ADR-0040
  and the context services as section 1 narrows them, with
  `ctx.index.query(text=, where=, agg=)` and
  `ctx.index.types_satisfying(*protocols)` as reads on the narrowed session
  `ctx.kb` (ADR-0060 decision 2); the type-pack file layout; the "native"
  capability declaration. `get_db_columns` is supported on the native engine
  but not frozen: it may change, with a warned release.

The physical tables are never part of either contract.

## Amendments to accepted ADRs (each proposed)

### ADR-0014

1. **"Platform-backed behavior"** gains: "Platform support means a derived
   table in the index and at least one typed operator over it. A contract
   with neither is a set of fields, not a protocol."
2. **"Structural, not nominal"**: "A type satisfies a protocol if it has the
   required fields" becomes "if its schema binds each required slot to a
   declared field". The example "if it has `status`, `assignee`" stands as the
   default binding.
3. **The "Primitive protocols" table**: the "Platform Operation" column is
   read as the table and operators of decision 2. `has_parent` and `rollup`
   are the `parent` relation of the edge table and the derived completion.
4. **Phase 1** ("`protocol` entry type, core primitives and bundles as KB
   entries"): withdrawn. A protocol is defined by core; its documentation is
   generated from the registry. `pyrite protocol list` stays and gains `show`.
5. **Phase 2** (`requires_protocols`, `provides_protocols`): `provides` is the
   slot maps of a pack's types and is not declared twice. `requires` is the
   list of protocols a plugin's code binds to, declared as an attribute of the
   plugin beside `capabilities`.

### ADR-0017

Amended on acceptance (D11). "Not a protocol: Categorizable" and
"`TypeSchema` gains a `protocols: list[str]` field" stand unchanged.

1. **"Implement 5 protocol mixins as Python dataclass mixins"**: the mixins
   stop *defining* a protocol and become extension machinery: they stay
   importable and supported for in-Python typing and for extensions that
   prefer classes.
2. **"DB column promotion"**: promoted columns are one possible layout of a
   one-row protocol, not the mechanism. No new protocol adds a column to
   `entry` by this rule.
3. **"Plugin protocol extension"** (`get_protocols`): withdrawn (D6, D13).

### ADR-0045

1. **"The model: what a protocol is"**, part 1, "A data contract: fields in
   the file" becomes "A slot map: which of the type's fields fill the
   protocol's slots". Part 2 becomes "One canonical derived table and typed
   operators over it, exposed through one where-clause algebra". Parts 3 and
   4 are unchanged.
2. **Decision 4**, "Plugins contribute types, protocols, derived operations,
   explicit operations, validators, tools and CLI commands" becomes "Protocols
   and their derived operations are core's, beneath the engine line.
   Extensions contribute types and slot bindings (as data or code), explicit
   operations, validators, tools, CLI commands, and their own tables and
   queries where the protocols do not reach."
3. **Decision 5** gains "through the slot map", and the nominal tier is no
   longer described as a convenience that is tried first.
4. **The decision of 2026-10-03** that "a dependency protocol and an evidence
   protocol are defined now" is carried out as bindings: dependency is a `dag`
   relation in the edge table; evidence is `verifiable`. "References stays a
   candidate" becomes the reference origin of the edge table.
5. **"What must be learned first"**, question 1, is answered in part: 26 of
   27 extension classes define no method beyond serialisation.

### ADR-0040

1. **Section 2, "Protocol" row**: `PyritePlugin`'s 21 methods are sorted by
   layer as in section 6: 19 supported, `get_db_columns` native only,
   `get_protocols` withdrawn.
2. **Section 2, "Context" row**: as ADR-0060 decision 2 has it; `index` gains
   `query` and `types_satisfying`, as reads on the narrowed session; the
   unscoped reads (`UNSCOPED`, `search_semantic` with no KB on a context that
   has none, `config`'s KB listing) answer within the caller's read set or
   leave with a warned release; `kb_service` is bound to the session, not
   withdrawn (section 1, D14).
3. **Section 2, "Models" row**: the mixins stay on the façade as extension
   machinery; they no longer define protocols.
4. **Section 2, "Schema" row**: the `TypedDict`s for types, field schemas,
   presets, relationship types and workflows are also the schema of the
   type-pack files.
5. **Section 3, "Types"**: "A plugin registers types through
   `get_entry_types`, ..." gains "or declares them in a type pack".
6. **Section 3, "Storage"**: as ADR-0060 decision 5 has it, plus: an
   extension table is declared `derived` (naming its refill callable) or
   `state`, with a version and migration steps (D16), all in its
   `get_db_tables()` declaration; `get_db_columns` is native only.
7. **Section 3, "Plugin to plugin"**: "It should use ADR-0014 protocols where
   it can" stands, with "and names another plugin's types only when it must".
8. **Section 6**: a check that every slot binding names a declared field of a
   compatible type; a reported (not failing) count of entry-type names in
   extension code; the native capability reported.
9. **Section 8**: the template gains a `pack/` directory and uses it for
   types; `entry_types.py` and `preset.py` remain possible, not shown.
10. **The 2026-11-17 amendment** (`get_type_mappings`): the mapping may also
    be declared in the pack, by the `type_map:` key that amendment's point 5
    already names.

### kb/design.md

Principle 6, "Types give structure; protocols give behaviour", keeps its
title and its first and last sentences ("A type is a schema." and
"Serialising a file is not a type's job."). Its two middle sentences change:

- "A protocol is a set of fields plus the derived and explicit operations the
  platform provides for them." becomes "A protocol is a query capability core
  defines: slots a type's fields fill, one derived table in the index, and
  typed operators over it; explicit operations may be bound to it. Fields
  alone are not a protocol."
- "Extensions add types, protocols and tools." becomes "Extensions add types
  and tools, and may keep their own tables and queries where the protocols do
  not reach; they do not add protocols."

One tension stays open: an extension's `state` table is a record outside the
files, sometimes the only copy, which principles 5 and 7 ("never the only
copy of content") do not allow for content; where such tables live, and
whether what they hold is content or machinery, is D17.

### Not amended, and why

- **ADR-0047** (proposed): its `verifiable` is this ADR's `verifiable`, and
  its derived level is the protocol's table. Where the verification
  *workflow* lives is ADR-0060 decision 8 and its conflict 6.
- **ADR-0029 section 4**: leases are state. Consistent as written.
- **ADR-0026**: `fips` and `state` keep their columns until `locatable`'s
  table lands; whether they then leave is a later decision.
- **ADR-0028** (deferred): see D5.

## Reconciled with ADR-0060 (proposed)

ADR-0060 lists six conflicts with the first draft of this ADR and asks that
they be settled once, in one of the two. This rewrite settles them here, in
line with the maintainer's ruling of 2026-12-23 (plugin-owned tables stay,
native only, not deprecated) and framing of 2026-12-24 (extensions are the
supported escape hatch):

| ADR-0060 conflict | Settled as |
|---|---|
| 1. `get_db_columns` | Kept, native only, not deprecated by this ADR (section 6). It alters core's tables, so it can never be part of the engine contract |
| 2. `get_migrations` | Both ADRs misread it: it migrates entry-type schemas, not tables. It stays, as code (section 6). Extension tables change shape through a versioned `get_db_tables()` declaration and `plugin_db` (D16) |
| 3. D8, state-only tables | Dropped. Extension tables may be derived or state, declared either way |
| 4. `ctx.index` and `ctx.kb` | One object: `ctx.index` is the index port of the narrowed session `ctx.kb` |
| 5. `plugin_db` narrowed to state | Not narrowed: `plugin_db` reaches every table the extension declared, as ADR-0040 and ADR-0060 have it |
| 6. `verifiable` and the workflow | Core keeps the `verifiable` protocol (its table and operators); the workflow on it is an extension, as ADR-0060 decision 8 says. The line between core primitives and the workflow stays ADR-0047's and ADR-0060's to draw |

Ownership, as ADR-0060 recommends: this ADR owns the protocol model, the
method sort and the query algebra; ADR-0060 owns the handle an extension is
given, the declared verbs, the native-tables capability and the design test.

## Migration

Nothing public is removed in one step (CONTRIBUTING, "Removing or renaming a
public option"), and this ADR removes nothing in use. `get_protocols`, which no
in-tree code implements, warns in 0.29 naming its removal in 0.30 (D13).

1. **Additive first.** `slots:` is read; the projections are built beside the
   promoted columns; `--where` arrives on the CLI marked experimental. A
   parity test holds each existing query (`find_overdue`, `find_by_status`,
   `find_by_assignee`, `find_by_location`, `get_timeline`) equal to its
   algebra form on the same KB. No option, tool, column or method changes.
2. **Satisfaction.** `pyrite protocol check` reports the schema binding
   first. A type that satisfies a protocol only by inheriting a mixin still
   passes, and the report names the `kb.yaml` declaration that would make it
   portable.
3. **Extensions keep working.** The in-tree extensions are not rewritten to
   satisfy this ADR. Each may move reads onto the algebra, or types into a
   pack, when that makes it simpler; zettelkasten as a pack is the proof that
   the pack route works, not a requirement on the others.
4. **Existing query surfaces.** The `kb_find_*` tools, `kb_timeline`, the
   search filters and the `sw` and `investigation` read tools keep their
   names and shapes. Reimplementing any of them on the algebra is an internal
   change with a parity test; retiring one is a separate decision.

## Rollout (backlog items, linked to this ADR)

**0.28**

- `PyritePlugin` gains no method: a pin on its method names (does not wait
  for acceptance).
- Slot maps in `kb.yaml`, and satisfaction through them.
- A registry of protocol tables, with `temporal` as the first projection.
- The where-clause algebra, first cut, on the CLI only, experimental.

**0.29**

- The algebra on MCP and REST, with their encoding decided.
- One edge table for links, references and relationship entries, with its
  parity test and the `origin` option (`wikilink` or `all`) on backlinks,
  outlinks, the graph and orphans. As D19 recommends, `all` is opt-in in
  0.29 and `wikilink` stays the default; the visible change ships only if
  D19 makes `all` the default.
- A type pack with no Python: zettelkasten as the proof.
- `quantifiable`: fixed-point values and sums by unit and kind.
- `locatable` as a table with a spatial index, and `identifiable`.
- `ctx.index.query` and `types_satisfying` on the narrowed session.
- The extension contract written down: the method sort, the native
  capability, `get_protocols` warned (removal 0.30), and ADR-0040's
  amendment text.
- The escape-hatch properties of section 1, the `plugin_db` mechanism D21
  chooses, and their kit test, before the extension contract freezes.

## Consequences

**Easier**

- A domain whose needs the protocols cover is added by writing a schema, and
  its timeline, map, totals and graph work on every engine, inside the
  caller's read scope and change set.
- A linter or exporter that binds to protocols works for every type that
  binds them, in any KB.
- The engine contract is small and testable: a fixed protocol set with
  vectors, not 21 methods.
- Extension authors lose nothing they have today, and can see from the kit
  how portable their extension is.

**Harder**

- Core owns a query compiler for two backends, and its tests.
- A protocol is expensive to add: a table, operators on both backends, a
  parity test, vectors and documentation. That cost is the intended brake;
  the escape hatch is what keeps it from blocking anyone.
- Two contracts to document and keep straight, and a "native" capability that
  some extensions will carry for a long time.
- The projection must be pure. A value that depends on another entry cannot
  be stored in a row and has to be an operator.
- Spatial and interval types differ between backends; the operators must
  give equal answers, and a conformance test has to say so.
- Holding `plugin_db` to section 1 property 2 needs engine work that does not
  exist today (D21), and an extension `state` table that is the only copy of
  a record sits uneasily with principles 5 and 7 (D17).

**Not changed**

- The files. No entry is rewritten and no key is added to one.
- ADR-0045's rules for writes, hooks and derived labels.
- What a rebuild loses: nothing a protocol table held.
- Any extension that works today, unless it implements `get_protocols`.

## Alternatives considered

- **Keep one promoted column per field name (ADR-0017 as written).** A column
  cannot hold an interval with a precision, two quantities with units, or an
  edge, and it fixes the field's name. Rejected.
- **Retire the plugin machinery in favour of protocols and packs** (this
  ADR's first draft: warn in 0.29, remove twelve methods in 0.30, plugin
  tables state only). It assumed protocols could cover everything. They are
  designed to cover most things, and an escape hatch is needed for the rest.
  Rejected by the maintainer, 2026-12-24.
- **Let extensions reach core's database directly** (today's `_raw_conn`). No
  read scope, no overlay (#1315), one dialect. Rejected: the escape hatch goes
  through the session and `plugin_db`, never core's handle.
- **Filter on metadata by JSON path at query time, with no projection.**
  Measured at 48 ms against 1.9 ms for one predicate over 100,000 entries, and
  it has no interval, spatial or exact-sum semantics. Kept only as the route
  for a plain field with no protocol.
- **Fielded filters inside the search string (ADR-0028).** The text and the
  filter share one lexer. A separate `where` argument has no such problem. See
  D5.
- **Protocols as KB entries, or protocols an extension can define.** An
  operator needs compiler code on every engine, so a protocol cannot be only
  data, and one defined by an extension would not be the engine's promise.
  Rejected for the alpha; an extension builds the capability for itself
  instead.
- **Expose a general query language.** It cannot be bounded, scoped or kept
  equal across engines, and it is a far larger supported surface (principle
  9). Rejected.
- **Require a declaration for every binding, defaults included.** It would
  empty the timeline of every KB that has `date:` fields and no `protocols:`
  key. Rejected for the six existing protocols; adopted for new ones (D4).

## Decisions left for the maintainer

- **D1. The two layers.** Protocols are core machinery beneath the engine
  line with equal answers on every engine; extensions are the supported escape
  hatch, possibly engine-specific, never past the caller. *Recommended:
  accept.*
- **D2. The protocol set and the names.** Keep the six names; add
  `quantifiable`, `identifiable` and a graph protocol; take `verifiable` from
  ADR-0047; treat `parentable` and the dependency relation as bindings into
  one edge table. *Recommended: accept, and choose the graph protocol's name;*
  `connective` is a working name only.
- **D3. The slot spelling.** *Recommended: a `slots:` key* beside an
  unchanged `protocols: [...]`.
- **D4. Default bindings without a declaration.** *Recommended: keep them for
  the six existing protocols; require a declaration for every new one.*
- **D5. The algebra and ADR-0028.** *Recommended:* the string grammar on the
  CLI now; the MCP and REST encodings decided by their first ticket, parsing to
  the same clause tree with one error; `or` and `not` reserved; ADR-0028's
  fielded filters superseded by `where`, its literal handling of search text
  standing.
- **D6. The method sort.** 19 supported, `get_db_columns` native only,
  `get_protocols` withdrawn. *Recommended: accept.* Whether any supported
  method is ever deprecated later is a separate decision, with its own warned
  release.
- **D7. May an extension define a protocol?** *Recommended: no, for the
  alpha;* it builds the capability for itself instead.
- **D8. Extension tables.** *Recommended:* derived or state, declared either
  way, reached only through `ctx.plugin_db`, native only.
- **D9. Money.** *Recommended: integer minor units* with a per-unit scale.
- **D10. Spatial support on Postgres.** *Recommended: built-in `point` and
  `box` with GiST;* polygons deferred.
- **D11. ADR-0017** is amended, not superseded: its mixins stay as extension
  machinery. *Recommended: amend.*
- **D12. `get_orient_supplement`.** *Recommended:* it stays supported; static
  orient text may also live in a pack.
- **D13. `get_protocols`'s removal.** *Recommended:* warn in 0.29, remove in
  0.30.
- **D14. The unscoped handles.** `ctx.kb_service`, `UNSCOPED`,
  `search_semantic` with no KB on a context that has none, and `config`'s KB
  listing. *Recommended:* narrow each to the caller's session where it can
  be; where it cannot, warn for one release and withdraw it from the
  extension contract. `ctx.kb_service` is excluded from withdrawal during the
  alpha: it is the alpha write path, so it is narrowed (section 1, property
  3) and not warned, as ADR-0060 question 5 recommends (ADR-0042 decision
  12).
- **D15. How the per-call session reaches extension code.** Passed to each
  handler, hook, validator and tool call, or bound ambiently for the call as
  the write target is today. *Recommended: passed explicitly*, with the
  ambient form only as a shim for code written before it.
- **D16. Extension tables' shape changes.** *Recommended:* a version and
  named migration steps on each `get_db_tables()` declaration; the extension
  migrates its own tables through `plugin_db` at install or upgrade, under the
  operator's session, as an explicit administrative step (an extension whose
  tables are behind its declaration is refused until the step has run), never
  inside a caller's request; native only. Not
  "on load": that would need the context stored at load that section 1
  property 5 forbids.
- **D17. Where extension state tables live.** In the index database, as
  today, or in the application-state store of ADR-0058 decision 6.
  *Recommended:* the application-state store for `state` tables, so a rebuild
  or a lost index never takes them; `derived` tables stay with the index.
  Portable state remains entries and meta (ADR-0060 decision 4). Either way
  a `state` table can be the only copy of a record, which principles 5 and 7
  allow only for machinery, not content (the `kb/design.md` amendment). How
  `plugin_db` reaches a moved table, and its change-set overlay, is D21.
- **D18. Freezing unbuilt protocols.** *Recommended:* freeze in 0.29 only the
  protocols built and released by then; each later protocol joins the engine
  contract in the release that ships it.
- **D19. The edge table's default.** The `origin` option on backlinks,
  outlinks, the graph and orphans takes `wikilink` (today's answer) or `all`.
  *Recommended:* in 0.29 `all` is opt-in, with a warning that names the
  release in which it becomes the default; `wikilink` stays the default until
  then.
- **D20. The rule in force before acceptance.** `PyritePlugin` gains no
  method from now, and the 0.28 pin enforces it before this ADR is decided.
  *Recommended: yes.*
- **D21. How `plugin_db` meets section 1 property 2.** Free SQL on a raw
  handle cannot be scoped by the contract's wording, so one of:
  (i) the native engine wraps `plugin_db`: every declared table has a `kb`
  column the engine filters on reads, and writes under a change set land in a
  shadow table the engine overlays on reads inside that change set;
  (ii) `plugin_db` becomes a structured handle: named reads and writes on
  declared tables, no free SQL;
  (iii) property 2 binds only `derived` tables, and `state` tables are scoped
  by the extension itself, checked by the kit test (property 7).
  *Recommended: (i) for the alpha.* It keeps the SQL the three table-owning
  extensions already have and puts the rule at one point, the engine's
  wrapper (principle 8), where (ii) rewrites every extension and (iii) leaves
  state tables to each author's care. Its cost: the engine must see every
  statement to filter and overlay it (and refuse one that names an
  undeclared table), each declared table needs a shadow table and overlay
  logic, and it is one more native-engine mechanism to test. If D17 moves
  `state` tables to ADR-0058 decision 6's application-state store, `plugin_db`
  reaches them through that store's handle and property 2 binds that handle;
  the change-set overlay for that store is undefined today and must be
  defined by whichever ticket moves them.

## Checked versus assumed

**Checked** (read or run on `dev` `4c0f57c3`): every file and line cited in
Context; the method inventory (an AST walk of each `plugin.py`); the tool
counts (each plugin's `get_mcp_tools` called per tier); the 27 classes; both
`pyrite protocol` commands; the feasibility table.

**Assumed, or estimated:**

- The 27-of-37 read-tool figure (names, plus one module read).
- The 13-microsecond rebuild overhead (derived from two measurements, not
  measured inside `IndexManager`).
- That every extension type reduces to a schema: 26 classes have no extra
  method, but their `from_frontmatter` coercions were not read here. ADR-0045's
  parity test is still the proof.
- Real KB shapes. The benchmark is uniform random data; skewed dates, deep
  ownership chains and hub entities were not modelled.
- Postgres through SQLAlchemy and the real `PostgresBackend`: the measurement
  used a scratch server and `psycopg2` directly.
- Area and polygon containment, on either backend: not measured.
- Out-of-tree plugins: none was inspected.
- That the evidence still holds on today's `dev`: it was read at `4c0f57c3`
  (2026-12-17) and not re-read for the 2026-12-24 rewrite, which changed the
  decisions, not the measurements.
