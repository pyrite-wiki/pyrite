---
id: adr-0056
title: A protocol is a query capability the index offers; plugins bind to protocols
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

# ADR-0056: A protocol is a query capability the index offers; plugins bind to protocols

> **Proposed** (2026-12-17). The maintainer accepts or rejects it; nothing here
> is decided until then, and every amendment below is worded as proposed. It
> changes no code and no file format. Evidence was read on `dev` at `4c0f57c3`;
> each claim is marked **checked** (read or run) or **assumed**. The spike
> behind it is in the pull request that adds this file.

## In short

The maintainer's direction (2026-12-17): "Protocols are kinds of search
capability offered by the database. The spelling may be domain specific, but
those kinds of search are what protocols enable."

A protocol is a **declared query capability**. It has three parts:

1. **A slot map.** It says which fields of a type fill the protocol's slots.
   The field names are the domain's; the slots are the protocol's.
2. **A canonical derived table in the index.** A pure, deterministic
   projection of an entry (its file and its declared meta) into zero or more
   rows keyed by `(kb, id)`. It is recomputed and never written to a file.
3. **Typed query operators** over that table (`overlaps`, `within`,
   `sum by unit`, `descendants_of`), exposed through one where-clause algebra
   on the CLI, MCP and REST, and composed with full-text search in one plan.

Plugins follow from that. A **type pack** is files only: types, slot
bindings, state machines, views and a `SKILL.md`. **Plugin code** does only
what data cannot (importers, exporters, linters, tools, CLI verbs), and it
binds to protocols, never to type names.

It is not a cutover blocker. It settles what the plugin contract freezes.

## Context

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
- **Half the plugin protocol is data.** Of `PyritePlugin`'s 20 methods, 10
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

### 1. The definition

**A protocol is a query capability the index offers.** It is defined by core
and has exactly three parts: slots, one canonical derived table, and typed
operators. A set of fields with no table and no operator is not a protocol;
it is fields.

This sharpens ADR-0045's model and does not replace it. ADR-0045's part 1
(the data contract) becomes the slot map. Its part 2 (derived information and
operations) becomes the table and the operators. Its parts 3 and 4 (explicit
operations such as claim, and refusals such as a state machine) are unchanged:
they are operations **bound to** a protocol, and they still never write a file
as a side effect of another write.

**The table is a logical contract.** Callers and plugins see a protocol only
through its operators. Where the rows live is the backend's business: a
protocol with at most one row per entry (`statusable`, `assignable`,
`prioritizable`) may stay as columns on `entry`, as today.

**A projection is a pure function** of one entry's file, its declared meta
records and the KB's schema. It reads no other entry, no clock and no index
state. Two rebuilds of the same files give the same rows. Anything that needs
another entry (a parent's completion, a subtree total) is an operator over the
tables, computed at query time.

### 2. The first-party set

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

### 3. How slots are declared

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
  schema. During the transition it may return the same mapping from
  `get_type_metadata()`, as `field_aliases` does (#697). No method is added.
- **Satisfaction is structural, against the schema, through the slot map**
  (ADR-0045 decision 5). A type satisfies a protocol when each required slot is
  bound to a declared field of a compatible field type. The nominal tier stops
  being tried first, and then stops being a tier.
- **A constant may fill a slot** (`kind: payment` above), so one type can
  carry two quantities of different kinds by listing two bindings.
- **What is not declared is not guessed**, with one exception that keeps
  today's behaviour: see decision D4.

### 4. The query algebra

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
| MCP | a `where` string (or list of strings) and an `agg` string on `kb_search` and `kb_list` |
| REST | `where` and `agg` query parameters on the search and list routes |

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

### 5. Plugin tiers

**A type pack** is files only: a `kb.yaml` fragment (types, fields, `slots`,
state machines, relationship types with their topology, type mappings, saved
views) and a `SKILL.md`. It has no Python. It is installed by copying or by a
preset, works in any Pyrite, and is exactly as trusted as a KB's own
`kb.yaml`: it can name no module, entry point or URL (ADR-0040, P-K1). It is
the default way to add a domain.

**Plugin code** adds only what data cannot: importers and connectors,
exporters, protocol-aware linters (validators and rubric checkers), CLI
verbs, MCP tools and UI lenses.

**Plugin code binds to protocols, not to type names.** It asks the registry
which types satisfy `temporal` and `quantifiable`, and queries through the
algebra. ADR-0047 decision 1 already works this way ("keeps no list of
types"). A plugin that names an entry type in code is asked why in review,
and the conformance kit counts such names as a list that may only shrink.

**The 20 methods, sorted** (implementers out of the five in-tree extensions):

| Class | Methods | Count |
|---|---|---|
| (a) Becomes a protocol projection or operator | `get_db_columns` (0) | 1 |
| (b) Becomes data in a type pack | `get_entry_types` (5), `get_type_mappings` (1), `get_kb_types` (5), `get_kb_presets` (5), `get_field_schemas` (1), `get_type_metadata` (2), `get_relationship_types` (3), `get_workflows` (2), `get_collection_types` (0), `get_migrations` (0) | 10 |
| (c) Stays plugin code | `get_cli_commands` (5), `get_mcp_tools` (5), `get_validators` (5), `get_rubric_checkers` (0), `get_hooks` (2), `get_orient_supplement` (1), `get_db_tables` (3), `set_context` (5) | 8 |
| (d) Removed | `get_protocols` (0) | 1 |

- **(c) is narrowed, not just kept.** `get_hooks` is for refusals and for a
  plugin's own state (ADR-0045 decision 9); journalism's one hook,
  `enrich_connection_links`, becomes the reference origin of the edge table.
  `get_db_tables` declares **state** tables only (#1487): a plugin that wants
  a derived table is asking for a projection, and asks core.
  `get_validators` and `get_rubric_checkers` receive the protocols a type
  satisfies, so a linter can say "any `quantifiable` entry needs a unit".
- **(d)** `get_protocols` returns mixin classes, which no longer define a
  protocol, and has no implementer. See D7.
- **Within the tools that stay:** the extensions serve 58 MCP tools (37 read,
  20 write, 1 admin). About 27 of the 37 read tools are a filter, an aggregate
  or a traversal over entry fields (`investigation_timeline`, `sw_board`,
  `zettel_graph`) and reduce to a saved view over the algebra. That count is
  an **estimate** made from tool names and from reading journalism's
  `queries.py`; each extension's ticket confirms it.

**What the 0.29 contract freezes:**

- the 8 methods of class (c), with the narrowings above;
- the façade of ADR-0040 and the context services, with two additions to
  `ctx.index`: `query(text=, where=, agg=)` and `types_satisfying(*protocols)`;
- the slot-map shape, the where-clause grammar, and each first-party
  protocol's operators and the attributes they expose;
- the type-pack file layout.

It does **not** freeze the 10 methods of class (b), `get_db_columns` or
`get_protocols`. They keep working, warn, and leave on the schedule the
maintainer sets (D6). The physical tables are never part of the contract.

**One rule holds from now, before any of this is accepted:** no method is
added to `PyritePlugin`.

### 6. Derived, never in files (ADR-0055 and #1487)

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
  are declared `state`. Plugin tables are `state`. A table declared neither
  fails #1487's test, which is the guard for this section.
- **Derived values keep their label on reads** (ADR-0045 decision 3). An
  operator's result is returned under a derived key and is refused if sent
  back as a field.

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

Superseded on acceptance, except "Not a protocol: Categorizable" and
"`TypeSchema` gains a `protocols: list[str]` field", which stand.

1. **"Implement 5 protocol mixins as Python dataclass mixins"**: the mixins
   stop defining a protocol. They stay importable through one deprecation
   window (ADR-0040 section 4) for in-Python typing.
2. **"DB column promotion"**: promoted columns are one possible layout of a
   one-row protocol, not the mechanism. No new protocol adds a column to
   `entry` by this rule.
3. **"Plugin protocol extension"** (`get_protocols`): withdrawn (D7).

### ADR-0045

1. **"The model: what a protocol is"**, part 1, "A data contract: fields in
   the file" becomes "A slot map: which of the type's fields fill the
   protocol's slots". Part 2 becomes "One canonical derived table and typed
   operators over it, exposed through one where-clause algebra". Parts 3 and
   4 are unchanged.
2. **Decision 4**, "Plugins contribute types, protocols, derived operations,
   explicit operations, validators, tools and CLI commands" becomes "A type
   pack contributes types and their slot bindings as data. Plugin code
   contributes explicit operations, validators, tools and CLI commands.
   Protocols and their derived operations are core's."
3. **Decision 5** gains "through the slot map", and the nominal tier is no
   longer described as a convenience that is tried first.
4. **The decision of 2026-10-03** that "a dependency protocol and an evidence
   protocol are defined now" is carried out as bindings: dependency is a `dag`
   relation in the edge table; evidence is `verifiable`. "References stays a
   candidate" becomes the reference origin of the edge table.
5. **"What must be learned first"**, question 1, is answered in part: 26 of
   27 extension classes define no method beyond serialisation (cascade's 10
   classes were deleted after ADR-0045 counted 37).

### ADR-0040

1. **Section 2, "Protocol" row**: "`PyritePlugin`, with its 20 methods"
   becomes the 8 methods of class (c); the other 12 are listed as deprecated,
   with their replacement.
2. **Section 2, "Context" row**: `index` gains `query` and
   `types_satisfying`; `plugin_db` reaches the plugin's **state** tables.
3. **Section 2, "Models" row**: the mixins `Assignable`, `Locatable`,
   `Statusable`, `Temporal` leave the façade after their window.
4. **Section 2, "Schema" row**: the `TypedDict`s for types, field schemas,
   presets, relationship types and workflows become the schema of the
   type-pack files.
5. **Section 3, "Types"**: "A plugin registers types through
   `get_entry_types`, ..." becomes "A domain's types come from a type pack".
6. **Section 3, "Storage"**: `get_db_columns()` is withdrawn; `get_db_tables()`
   declares state tables only; migrations follow ADR-0045 decision 8.
7. **Section 3, "Plugin to plugin"**: "It should use ADR-0014 protocols where
   it can" becomes "It binds to protocols and names no type of another plugin".
8. **Section 6**: a check that every slot binding names a declared field of a
   compatible type, and a shrinking count of entry-type names in plugin code.
9. **Section 8**: the template gains a `pack/` directory; `entry_types.py` and
   `preset.py` leave it.
10. **The 2026-11-17 amendment** (`get_type_mappings`): the mapping is
    declared in the pack, by the `type_map:` key that amendment's point 5
    already names.

### Not amended, and why

- **ADR-0047** (proposed): its `verifiable` is this ADR's `verifiable`, and
  its derived level is the protocol's table. Consistent as written.
- **ADR-0029 section 4**: leases are state. Consistent as written.
- **ADR-0026**: `fips` and `state` keep their columns until `locatable`'s
  table lands; whether they then leave is a later decision.
- **ADR-0028** (deferred): see D5.

## Migration, and the deprecation path

Nothing public is removed in one step (CONTRIBUTING, "Removing or renaming a
public option"), and every removal below is the maintainer's to schedule.

1. **Additive first (0.28).** `slots:` is read; the projections are built
   beside the promoted columns; `--where` arrives marked experimental. A
   parity test holds each existing query (`find_overdue`, `find_by_status`,
   `find_by_assignee`, `find_by_location`, `get_timeline`, backlinks) equal to
   its algebra form on the same KB. No option, tool, column or method changes.
2. **Satisfaction.** `pyrite protocol check` reports the schema binding
   first. A type that satisfies a protocol only by inheriting a mixin still
   passes, with a warning that names the `kb.yaml` declaration to add and the
   release in which inheritance stops counting.
3. **Plugin methods.** Each of the 12 methods outside class (c) warns once per
   plugin at registration, naming the type-pack key that replaces it and the
   removal release, with a `DeprecationWarning` shim for the window ADR-0040
   section 4 sets. The in-tree extensions are converted before the warning
   ships, so the warning is first seen by out-of-tree code.
4. **Existing query surfaces.** The `kb_find_*` tools, `kb_timeline`, the
   search filters and the `sw` and `investigation` read tools keep their names
   and shapes and are reimplemented on the algebra. Retiring any of them is a
   separate decision with its own two releases.
5. **Per extension.** zettelkasten is re-expressed as a pack with no Python
   as the proof. journalism-investigation, the 0.29 pilot, rebinds its
   timeline, network and money-flow reads. software-kb becomes a pack plus the
   `sw` verbs.

## Rollout (backlog items, linked to this ADR)

**0.28**

- `PyritePlugin` gains no method: a pin on its method names.
- Slot maps in `kb.yaml`, and satisfaction through them.
- A registry of protocol tables, with `temporal` as the first projection.
- The where-clause algebra, first cut, on the CLI, MCP and REST.
- One edge table for links, references and relationship entries.
- A type pack with no Python: zettelkasten as the proof.

**0.29**

- `quantifiable`: fixed-point values and sums by unit and kind.
- `locatable` as a table with a spatial index, and `identifiable`.
- `ctx.index.query` and `types_satisfying`; the journalism pilot rebinds.
- The deprecation warnings, and the amendment text for ADR-0040.
- software-kb as a pack plus the `sw` verbs.

## Consequences

**Easier**

- A domain is added by writing a schema. Its timeline, map, totals and graph
  come from the protocols it binds, on both backends, inside the caller's
  read scope and change set.
- A linter or exporter written once works for every type that binds the
  protocol, in any KB.
- The frozen plugin contract is 8 methods instead of 20.
- Raw SQL in plugins loses its reason: the read a plugin wanted is an
  operator.

**Harder**

- Core owns a query compiler for two backends, and its tests.
- A protocol is expensive to add: a table, operators on both backends, a
  parity test and documentation. That cost is the intended brake.
- The projection must be pure. A value that depends on another entry cannot
  be stored in a row and has to be an operator.
- Spatial and interval types differ between backends; the operators must
  give equal answers, and a conformance test has to say so.
- Out-of-tree plugin authors meet a deprecation of 12 methods while the
  contract is still alpha.

**Not changed**

- The files. No entry is rewritten and no key is added to one.
- ADR-0045's rules for writes, hooks and derived labels.
- What a rebuild loses: nothing a protocol table held.

## Alternatives considered

- **Keep one promoted column per field name (ADR-0017 as written).** A column
  cannot hold an interval with a precision, two quantities with units, or an
  edge, and it fixes the field's name. Rejected.
- **Let plugins own derived tables and write SQL for them** (today's
  `_raw_conn`). It is what #384 removes: no read scope, no overlay (#1315),
  one dialect. Rejected.
- **Filter on metadata by JSON path at query time, with no projection.**
  Measured at 48 ms against 1.9 ms for one predicate over 100,000 entries, and
  it has no interval, spatial or exact-sum semantics. Kept only as the route
  for a plain field with no protocol.
- **Fielded filters inside the search string (ADR-0028).** The text and the
  filter share one lexer, which is the problem that ADR spends its escaping
  rules on. A separate `where` argument has no such problem. See D5.
- **Protocols as KB entries, or protocols a KB can define.** An operator
  needs compiler code on two backends, so a protocol cannot be only data.
  Rejected for the alpha.
- **Expose a general query language.** It cannot be bounded, scoped or kept
  equal across backends, and it is a far larger supported surface (principle
  9). Rejected.
- **Require a declaration for every binding, defaults included.** It would
  empty the timeline of every KB that has `date:` fields and no `protocols:`
  key, which is every KB in this repository. Rejected for the six existing
  protocols; adopted for new ones (D4).

## Decisions left for the maintainer

- **D1. The definition.** A protocol has a slot map, one derived table and
  typed operators; without a table and an operator it is not a protocol.
  *Recommended: accept.*
- **D2. The set and the names.** Keep the six names; add `quantifiable`,
  `identifiable` and a graph protocol; take `verifiable` from ADR-0047; treat
  `parentable` and the dependency relation as bindings into one edge table.
  *Recommended: accept, and choose the graph protocol's name;* `connective`
  is a working name only.
- **D3. The slot spelling.** A `slots:` key beside an unchanged
  `protocols: [...]`, or `protocols:` accepting a mapping. *Recommended:
  `slots:`*, because an older reader then meets an unknown key instead of a
  known key in a new shape.
- **D4. Default bindings without a declaration.** *Recommended: keep them for
  the six existing protocols*, since the index already promotes by field name
  and stopping would empty existing timelines; *require a declaration for
  every new protocol*, which is ADR-0055's rule that the line is declared and
  never inferred.
- **D5. One encoding of the algebra, and ADR-0028.** *Recommended: the same
  string grammar on the CLI, MCP and REST* (one parser, one error), and
  *ADR-0028's fielded filters are superseded by `where`* while its literal
  handling of search text stands.
- **D6. The method sort and its schedule.** 1 projection, 10 data, 8 code, 1
  removed. *Recommended: accept the sort; warn in 0.29 and remove in 0.30*, so
  the 12 are never in the frozen contract. Removing a public option is the
  maintainer's call, and so is the release.
- **D7. May a plugin define a protocol?** *Recommended: no, for the alpha.* A
  new protocol is a core change with its own ADR; `get_protocols` is
  withdrawn. Revisit when a second backend-neutral way to declare an operator
  exists.
- **D8. Plugin tables are state only.** *Recommended: yes.* A derived need is
  a request for a projection. This is #1487's classification with one option
  removed for plugins.
- **D9. Money.** Integer minor units with a per-unit scale, or a decimal
  column. *Recommended: integer minor units*, exact on both backends in the
  measurement, with SQLite having no decimal type.
- **D10. Spatial support on Postgres.** Built-in `point` and `box` with GiST,
  or a spatial extension. *Recommended: built-in types*, measured with no
  extension installed; boxes and points first, polygons deferred until a KB
  needs them.
- **D11. ADR-0017's status** becomes `superseded` when this is accepted.
  *Recommended: yes.*
- **D12. Type packs and `get_orient_supplement`.** software-kb's supplement
  is 170 lines of code today. Static orient text belongs in a pack; whether a
  computed supplement stays a method or becomes saved views is not settled by
  the spike. *Recommended: keep the method in class (c) for 0.29 and decide
  after software-kb's conversion.*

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
