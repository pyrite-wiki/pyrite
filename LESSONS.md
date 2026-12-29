# Lessons

One per entry, written when learned. Dead ends included.

**L1. The port line in ADR-0058 is too low for a second engine.** Entry files, index, meta and
lock as separate ports describe how the Python engine is built. fes2's write is one operation
that does all four atomically. Asking it for a lock port would mean two processes sharing a lock
protocol, which is a format matter (ADR-0055), not an engine interface.

**L2. Extensions, not surfaces, are what goes around the engine.** The CLI and server make 134
calls on `KBService` and 7 on the DB. Extensions make 24 on `KBService`, 78 on `ctx.db` and 51
through `_raw_conn`. Fixing the plugin context fixes most of invariant 1.

## L3. A scoped walk cannot pass ADR-0056's kit oracle as it is written

Section 1 says a read under the operator's session, filtered to the caller's
read set, must equal the read under the caller's session. That is true of a
filter and false of anything that looks at a second entry. `a` (readable) owns
`mid` (hidden), and `mid`'s own file says it owns `b` (readable). The operator
reaches `b`; filtered to the caller's KBs, `b` is still there. Under the
caller's session it must not be, or the answer tells them `mid` links the two.
The same holds for `blocked` (a hidden dependency), for a sum, and for
`shares_identifier_with`.

The rule that works: an edge counts when the caller can read the entry that
*asserts* it. The oracle then has to be "the same read by an operator over an
index holding only the caller's KBs", not "filter afterwards". Test:
`tests/backends/test_protocol_tables.py::test_a_read_sees_only_its_kbs`.

## L4. A view over `link` would have pinned `link`

The one edge table started as a SQL view over `link` and the protocol rows.
SQLite refuses to rename or rebuild a table a view names, so every later
migration of `link` would have had to know about it, and Postgres could not
drop `entry` in the existing test teardown. It is now a table expression the
compiler writes into each statement: the same plan, nothing to migrate.

## L5. "A pure function of one entry's file" is not true of an edge

`owner: "kb2:acme"` names an entry of `kb2` only when a KB of that name is
registered; otherwise the whole text is an id. So an edge is a function of the
file, the schema **and which KBs are registered**. Markdown-link targets are
worse: they resolve by path as other entries come and go. ADR-0056 section 2
should say so. Here the projection is handed a resolver, and `link`'s rows are
read where they are instead of being projected a second time.

## L6. Change sets break on clauses about a second entry

A change set is two databases. A clause about an entry's own rows can be asked
of each and merged. `blocked`, `reachable` and `shares_identifier_with` cannot:
the dependency can be in one half and its status in the other. They have to be
answered across both first and handed down as a set of keys. The random test
that applies the same edits to a change set and to a copy of main found nothing
wrong once it was built that way, and it also found two bugs that are in `dev`
today: an entry edited out of a filter kept its old row in the answer (list,
count and search), and the merge crashed on an entry with no `updated_at`.

## L7. Two test runs at once need two Postgres databases

The Postgres fixtures separate xdist workers by schema (`gw0`, `gw1`), so two
`pytest -n` runs in one database drop each other's tables. Cost: twenty
minutes, and doubt over the baseline's Postgres results. Each parallel part now
gets its own database.
