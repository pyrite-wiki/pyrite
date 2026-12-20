# Architecture tour

How can a search find a word in a note you saved a moment ago? Follow one
note, **Night watch**, through Pyrite. Watch where the title becomes an ID
and where the words in the body become searchable.

```text
CLI / MCP / REST
    │
    ├─ create ──► KBService ──► Markdown file ──► index
    │                                              ▲
    └─ search ──► SearchService ──► search backend ─┘
```

The arrows on the top row follow a write. The bottom row shows where a
keyword query looks for a match. The [code layers](../kb/maps/code-layers.md)
map shows how the packages fit together.

## Create the note

After [development setup](../CONTRIBUTING.md), activate the checkout's
virtual environment. From the repository root, run
`scripts/run_tutorial.py docs/architecture-tour.md` to try all four blocks
in a temporary home. The [runner](../scripts/run_tutorial.py) checks the
file and the search result, then removes the temporary home.

To step through the blocks yourself, use a disposable home and an empty
working directory outside the checkout. The first command registers a
knowledge base (KB) named `harbor` and creates its directory.

<!-- runner: health-kb harbor -->

```bash
pyrite init --template research --path ./harbor
```

```bash
pyrite create -k harbor --type note --title "Night watch" \
  --body "The lighthouse flashes twice."
```
<!-- runner: expect-text "entry_id": "night-watch" -->

```bash
cat harbor/notes/night-watch.md
```
<!-- runner: expect-text id: night-watch -->
<!-- runner: expect-text The lighthouse flashes twice. -->

The command returned `night-watch`. The same ID appears in the front
matter, the fields between the two `---` lines at the top of the file.
Below them is the sentence we'll search for.

### Where did the ID come from?

Start at `create_entry` in
[pyrite/cli/entry_commands.py](../pyrite/cli/entry_commands.py). It puts
the title, type and body in a dictionary called `spec`. It passes
`harbor` separately, so the service knows which KB's schema to use.

In [pyrite/services/kb_service.py](../pyrite/services/kb_service.py),
`KBService.create` finds the writable KB and calls `_prepare_and_save`.
Follow its call to `_prepare`. We supplied a title and left the ID out,
so [`generate_entry_id`](../pyrite/schema/validators.py) turns
`Night watch` into `night-watch`.

There are two useful places to stop if a create fails before writing.

- In `_prepare`, `_validate_write` checks the entry model and asks the
  schema to check the fields. Follow `_schema_result` to
  [`KBSchema.validate_entry`](../pyrite/schema/kb_schema.py) for the
  [type and field checks](../kb/maps/types-and-schema.md) and plugin validators.
- Back in `_prepare_and_save`, a `before_save` hook can change the entry.
  The second call to `_validate_write` sees what came back from the hook.
  Compare the two calls if the original fields look right.

### Where did the file and the searchable copy come from?

[`DocumentManager.save_entry`](../pyrite/storage/document_manager.py)
connects the two steps. Read it in order.

1. [`KBRepository.save`](../pyrite/storage/repository.py) picks the path
   and renders the note as Markdown. Follow `create_entry_text` in
   [pyrite/storage/entry_writer.py](../pyrite/storage/entry_writer.py)
   to see where the bytes reach disk. This is the file you just read.
   For path selection and collisions see [writes and identity](../kb/maps/write-read-path-and-identity.md).
2. [`IndexManager.index_entry`](../pyrite/storage/index.py) turns the
   entry into a database row and calls [`upsert_entry`](../pyrite/storage/crud.py).
   On SQLite, find the `entry_ai` trigger in
   [pyrite/storage/virtual_tables.py](../pyrite/storage/virtual_tables.py).
   When SQLite inserts the row, the trigger copies the words into the
   full-text index. That's how `lighthouse` gets there even though it
   appears nowhere in the title or ID.

If you change the sentence by hand, the file and the last indexed copy can
disagree. The Markdown file is the source for rebuilding this entry's row.
See [ADR-0001](../kb/adrs/0001-git-native-markdown-storage.md) and
[what the index can rebuild](../kb/maps/index-database-and-derived-state.md)
for the boundary between entries and other data in the database.

Return to `_prepare_and_save`. With automatic embedding enabled and a
worker available, `KBService._auto_embed` queues the ID and KB for a
vector representation of the text. The write continues to the `after_save`
hooks without waiting for that calculation. [ADR-0035](../kb/adrs/0035-writes-are-eventually-embedded-auto-embed-guarantees-embedding-not-synchrony.md)
explains when the queue drains.

### What if an agent or the web app creates the note?

Find the same `spec` at two other entry points.

- **Model Context Protocol (MCP)** — the `kb_create` tool reaches
  [`PyriteMCPServer._kb_create`](../pyrite/server/mcp_server.py).
  It pulls the KB name out of the tool arguments.
- **REST** — `POST /api/entries` reaches
  [`create_entry`](../pyrite/server/endpoints/entries.py).
  It builds the dictionary from the request, leaving out missing fields
  so the service can apply defaults.

Both call `KBService.create`. If the same title produces an unexpected ID
on all three paths, start at `_prepare`. If it happens only over HTTP,
compare the request with the `spec` the endpoint passed in.

## Find the note

```bash
pyrite search lighthouse -k harbor --mode keyword --fields id,kb_name,title
```
<!-- runner: expect-ids harbor:night-watch -->

Look in `results` for `id` equal to `night-watch` and `kb_name` equal to
`harbor`. We left the body out of the displayed fields. The word in it
still matched. The `legs_run` field tells you which searches ran.

### Where did the match come from?

1. The `search` command in [pyrite/cli/search_commands.py](../pyrite/cli/search_commands.py)
   passes the query, KB name and mode to
   [`SearchService.search_response`](../pyrite/services/search_service.py).
   This is the place to look for the result list and the explanation of
   how well it matched.
2. Inside `SearchService.search`, follow the keyword branch to
   `_db_search`. The database object, [`PyriteDB`](../pyrite/storage/database.py),
   gets its `search` method from [`QueryMixin`](../pyrite/storage/queries.py).
   That method hands the query and filters to the configured
   [`SearchBackend`](../pyrite/storage/backends/protocol.py).
3. In [`SQLiteBackend.search`](../pyrite/storage/backends/sqlite_backend.py),
   look for `entry_fts MATCH`. SQLite's FTS5 full-text index finds the word
   and a join supplies the entry fields. [`PostgresBackend.search`](../pyrite/storage/backends/postgres_backend.py)
   uses PostgreSQL's full-text search for the same job.

The keyword query can run as soon as the text is indexed. For a semantic
query, follow the vector search instead (sqlite-vec on SQLite, pgvector on
PostgreSQL). The [search and embeddings map](../kb/maps/search-and-embeddings.md)
covers both paths and how hybrid search combines them.

### Which KBs can contribute a result?

The CLI example chose `harbor` with `-k`. On the server, follow the KB
filter from the caller all the way to the backend.

- The MCP tool `kb_search` reaches
  [`PyriteMCPServer._kb_search`](../pyrite/server/mcp_server.py).
  Without a named KB it passes `readable_kbs` as `kb_names`.
- For `GET /api/search`, [`search`](../pyrite/server/endpoints/search.py)
  receives a [read scope](../pyrite/services/access_policy.py). Without a
  named KB it passes `scope.as_set()` as `kb_names`.

Both call `SearchService.search_response`. For a single authorized KB,
look for `kb_name` instead. In the keyword query above, the backend
filters rows by KB before it limits the page. If a caller sees fewer
results than you expected, compare the KB filter with the caller's
[read access](../kb/maps/who-can-do-what.md) first. See
[ADR-0037](../kb/adrs/0037-one-authorization-policy-point-and-one-error-contract.md)
for how Pyrite makes that decision.

## Where plugins join the tour

Suppose an extension adds a logbook entry with a required ship name.
Start with [`PyritePlugin`](../pyrite/plugins/protocol.py) and see how
[`PluginRegistry`](../pyrite/plugins/registry.py) collects each contribution.

| What the extension adds | Where to look |
|---|---|
| A logbook entry class | `get_entry_types` supplies the type used to build an entry. |
| A check on the ship name | `get_validators` supplies checks for schema validation. |
| Work before or after saving | `get_hooks` supplies callbacks for the two points in the write above. |
| An agent tool for the logbook | `get_mcp_tools` supplies tools for the requested access tier. |

## Where to go next

| I'm changing… | Topic map | Component |
|---|---|---|
| How a note is saved | [Writes and identity](../kb/maps/write-read-path-and-identity.md) | [Entry writer](../kb/components/entry-writer.md) |
| How an entry gets indexed | [Index and derived state](../kb/maps/index-database-and-derived-state.md) | [Index manager](../kb/components/index-manager.md) |
| Which results match | [Search and embeddings](../kb/maps/search-and-embeddings.md) | [Search service](../kb/components/search-service.md) |
| What a client sends or sees | [Interfaces and output](../kb/maps/surfaces-and-output-contracts.md) | [MCP server](../kb/components/mcp-server.md) · [REST API](../kb/components/rest-api.md) |
| How an extension plugs in | [Plugins and protocols](../kb/maps/plugins-protocols-and-extensions.md) | [Plugin protocol](../kb/components/pyrite-plugin-protocol.md) |
