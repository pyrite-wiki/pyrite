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

## L8. "The surface's row" is not something another engine can produce

A row a surface prints mixes what the file says with what Pyrite made up: `importance: 5` and
`lifecycle: active` appear on entries that have neither, and only a single read says which are
defaults (`derived`). A listing cannot tell. So two engines can agree on every file and still
print different rows. The engine line carries a neutral record; the row is rendered above it.
Listing rows should carry `derived` too, or stop inventing.

## L9. The guards caught real mistakes in the new code

Ten design guards failed on the first full run of the pinned tests. Three were right about faults:
the engine's scan read files past the KB's link checks, a driver's text would have reached a
caller, and an exception's `public_message` was read around the logger. Two were name clashes
(`path` in a clause, `origin=` as an argument) and cost an hour of classifying. Guards keyed on a
word need a cheap way to say "a different thing with this name".

## L10. There is no error envelope to reuse below a surface

The CLI, MCP and REST each build the envelope themselves, and the CLI's may not be imported by the
others. The engine line needed a fourth. Invariant 8 (one envelope) wants one function that turns
a `PyriteError` into the envelope, owned by `pyrite.exceptions`, with each surface adding only its
own frame.

## L11. An edge table is empty until somebody binds an edge

Parity on this repository's KB (1,034 entries): `origin=wikilink` loses nothing, and `origin=all`
adds nothing, because software-kb declares no reference field and no slots. The value is all in the
extensions' declarations. Shipping the table first shows no user any change.

## L12. SQLite can hold a plugin's SQL to its caller without parsing it, with three catches

Temporary views, `INSTEAD OF` triggers and the authorizer callback do it; opening the handle costs
half a millisecond. The catches: (1) the authorizer reports *who* is reading a table by a name the
statement can choose (a common table expression called like the view), so the view that may read
the real table needs a random name; my first version leaked core tables this way until a test
tried it. (2) A view takes no `ON CONFLICT`, so upsert has to be a method. (3) Postgres would do
this with row security instead: the plugin sees the same thing, the engine code is different.
It is a scope, not a sandbox: a plugin is Python in the same process.

## L13. What an extension loses is the join, and that is the real cost

`social` works on the interface alone, but "top writeups" joined votes to entries in one 7 ms SQL
statement. On the interface it reads every writeup and joins in Python: 1.5 s for 5,000. What is
missing is a lookup by a set of ids (`id in (...)`). An extension author's way round is to keep in
the plugin's own table whatever it groups by. (I first wrote that a type's own field could not be
filtered on either. It can: a plain clause, `author_id = ann`, reads any declared field. I had
written the port before trying it.)

## L14. A listing re-reads every file it lists

The first version of the same tool took 5 s. Two thirds was `attach_importance_warnings`, which
parses the YAML of every listed file to say when `importance` is not a whole number; every
`kb_list` and `pyrite list-entries` on `dev` pays it, about 3 ms an entry. The warning could be a
column written at index time. Most of the rest is working out a type's field aliases again for
each field of each row.

## L15. Hooks above the line cost a second and third request

An edit with hooks is get, dry run, dry run under the hash, write: 44 ms against 15 ms for
`KBService` on 5,000 entries. The first dry run is there only to skip hooks when nothing changes.
What it buys: the engine never calls up, a hook judges exactly the bytes that are written, and the
same code runs on both engines. One operation, "prepare", returning the result and a token, would
bring it back to two requests.

## L16. The pre-push hook takes unstaged work away for as long as it runs

`pre-commit` sets unstaged changes to tracked files aside before it runs and puts them back
after. At push it runs the tests, so for ten minutes the files of everyone else working in that
checkout (here, sub-agents) were gone, and an edit made meanwhile would have conflicted with the
restore. **Way round:** push from a second worktree that nobody edits. `scripts/new-worktree.sh`
exists for this; the brief's "sub-agents share your worktree" and "push often" do not fit together
without it.

## L17. zettelkasten as files: the validators were the last part, and two rule forms cover them

The types, reports and relations moved to `kb.yaml` at once. The validator did not: "a fleeting
note needs a stage" and "a hub needs three links" depend on another field. Two forms of a
`validation` rule (`when` with `required`, `when` with `min_items`) say all of it. What still has
no form is asking for the *absence* of something (`zettel orphans`): the algebra has no `not`, so
each such question needs its own word, as `assignable.unassigned` has.

Four things on `dev` stand in a pack's way, whatever ADR-0056 becomes:
- `relationship_types` in `kb.yaml` is parsed and then ignored: a link that uses one is reported
  as `UNDECLARED_RELATION`, and its inverse is stored as `related_to`. (The first is fixed here.)
- `pyrite init --schema-file` keeps `types`, `policies` and `validation` and drops the rest.
- A default in `kb.yaml` is written by `create`, and not seen by a query on a file that leaves
  the field out. A class's default is in the index row. The same field answers differently
  depending on whether it was declared in Python.
- `pyrite get` prints a class's fields at the top of the row and a pack's under `metadata`. The
  engine's record (S8) puts both in `fields`: `test_zettelkasten_pack.py` finds the records equal,
  hash and all, where the rows are not.

## L18. A saved view already existed, and it could be wrong

A `collection` entry with an `entry_filter` is a saved query. It is evaluated by reading one page
(limit + 500 rows) and filtering that in Python, so matches past the page are missed and `total`
is the number of matches in the page: with 19 matches at the end of 900 notes it answers 0 of 0.
With `where` in the filter the database answers all of it.

## L19. The core commands needed no rewrite to run on the line

`PYRITE_ENGINE=native` hands a CLI command a service made of a `Session` and a database that
refuses every call (`pyrite/engine/surface.py`, about 400 lines). The bodies of `get`, `create`,
`update`, `delete`, `link`, `list-entries`, `search`, `tags`, `backlinks`, `timeline` and `recent`
did not change; `search` and `index sync`, which build their own services, got a branch each. 25
commands print the same JSON and leave the same bytes (`tests/engine/test_surface.py`). Two facts
get lost: whether a git lock was held, and symbolic links left by a delete.

`PYRITE_ENGINE=fes` runs the same commands on the Rust engine. What that run found, beyond the
gaps the adapter lists: fes2 puts a new entry at the top of the KB, not in its type's
`subdirectory`; a listing has no times (`created_at`, `updated_at`); a search has no verdict
(`match`); matches are marked `[so]`, not `<mark>so</mark>`.

## L20. A dry run before every write was my mistake

The host asked for a dry run of each write so that hooks could judge it, also when no plugin had
a hook or a validator there. That tripled the requests, and made every create impossible on fes2,
which cannot show a create without doing it. Now the host asks only when somebody is listening.
What is left is real: a KB whose type has a hook or validator cannot be created in through fes2
until it has `create --dry-run` that shows the file.

## L21. "Nothing above the line touches the index" can be watched, not only read off imports

Python announces every file it opens and every database it connects to (`sys.addaudithook`), and
SQLite every statement. `tests/engine/test_invariants.py` runs 25 commands and fails when one of
those comes with no engine on the stack. A plugin written to cheat is caught reading a file,
writing one, connecting, and using a connection it kept. An import check sees none of that.

It found one thing at once: **every command opens Pyrite's index before it does anything, also
when the engine is fes2**, because the list of registered KBs is in it (`get_config_and_db`,
`merge_registered_kbs`). That is state that cannot be rebuilt, kept in the store that can. ADR-0039
(#1486) already decides that the registry is the operator's file; the engine line depends on it.

## L22. Two columns of the index are not derived

After a series of writes, a forced rebuild gives equal rows in every table, protocol tables
included, but for `created_at` and `updated_at`: an entry whose file has neither gets the moment
it is indexed. A rebuild makes every such entry new, and `recent` forgets its order. Known as
#670 for `orient`; the rule "derived state is derived" is what it breaks.

## L23. The CLI's own conformance adapter, on the line

`PYRITE_ENGINE=native`, level L0+, no change to the adapter or a vector: 217 passed, the usual 9
gaps, 3 real failures (`orient` twice, `ids pin` once: no operation, and `ids pin` writes files
from above the line today). `PYRITE_ENGINE=fes`: 171 passed at first; six more once the stand-in
listed links as a read does. What stays is 34 `meta` cases (fes2 rebuilds declared meta in a shape
of its own, and the adapter says so rather than translate), the same three, and one title. fes2
passes three id cases that Pyrite has on its gaps list (#2579).
