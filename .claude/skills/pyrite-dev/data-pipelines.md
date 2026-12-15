# Data Pipelines

## Entry Lifecycle

Every entry flows through this pipeline. Understanding it prevents the most common bugs.

```
Create request (CLI/MCP/API)
    │
    ▼
Schema Validation (schema.py)
    │  KBSchema.validate_entry() checks field types, options, required fields
    │  allow_other=true fields produce warnings instead of errors
    │
    ▼
Type Resolution (_resolve_entry_type)
    │  Maps core types when declared:
    │    event → investigation_event (journalism-investigation, declared by get_type_mappings)
    │    otherwise the type named
    │
    ▼
build_entry (factory.py)
    │  Two paths:
    │  1. Plugin path: resolved class != GenericEntry
    │     - Introspects dataclass fields to separate known kwargs from unknown
    │     - Unknown kwargs go into metadata dict (not top-level frontmatter)
    │     - Calls resolved_cls.from_frontmatter(fm, body)
    │  2. Core path: uses GenericEntry
    │     - Direct construction, metadata passed as-is
    │
    ▼
before_save hooks, validation
    │
    ▼
KBRepository.save (storage/repository.py), a create only
    │  _infer_subdir() picks the folder: CORE_TYPES first, else the MRO's core type
    │  new_entry_text(entry): Set operations applied to an `id:` skeleton
    │  entry_writer.create_entry_text(): publishes only if nothing is at the path
    │
    ▼
Index (database.py → PyriteDB.upsert_entry)
    │  Inserts/updates SQLite row, updates FTS5 index, syncs tags
    │
    ▼
Embed (embedding_service.py → EmbeddingWorker / settle_embed_queue)
    SQLite embed_queue table: writes enqueue pending rows; synchronous drain via
    settle_embed_queue(db) (called on server startup, POST /api/index/sync, and
    pyrite index embed/sync/build) generates vectors and stores them in sqlite-vec
```

## Update Path

An update never serialises the entry. It patches the file's own bytes
([ADR-0042](../../../kb/adrs/0042-a-write-changes-what-was-asked-and-nothing-else.md);
examples in [How Pyrite edits your files](../../../docs/how-pyrite-edits-your-files.md)).

```
update_entry / update (field updates)  or  apply_operations (Set, Append, Remove, Unset, ...)
    │
    ▼
KBService._update (services/kb_service.py)
    │  read_for_write(): the file's bytes are the base
    │  _resolve_operation(): field_aliases.field_at() names the field,
    │    spelling_in() the key the file already uses (an alias, or metadata.k: ADR-0051)
    │
    ▼
file_operations.apply(text, ops, span) (storage/file_operations.py)
    │  Changes only the named values' bytes; comments, order, quoting stay
    │
    ▼
before_save hooks (may refuse; their return value is ignored), index row built
    │
    ▼
entry_writer.publish_entry_text(path, text, expect=raw) (storage/entry_writer.py)
    Compare-and-replace under the momentary lock; FileChanged → re-read, retry
```

`entry_writer` is the only module that writes an entry file's bytes.
`tests/test_entry_file_writers_are_one_function.py` enforces it. Its unconverted
ratchet (`ENTRY_FILE_WRITERS_NOT_YET_CONVERTED`) is now empty; `ids pin`
delegates through `KBFiles.write_bytes` (the entry writer's own write with
compare-and-replace).
Rename, `schema migrate` and the extensions' migrations publish through
`entry_writer`. `metadata.k` is a second
spelling of field `k`, not a separate field:
[ADR-0051](../../../kb/adrs/0051-metadata-is-not-a-field-metadata-k-is-a-second-spelling-of-field-k-one-level.md).

## Type Resolution Details

`_resolve_entry_type()` in `kb_service.py` calls `resolve_entry_type()`, which maps a type only if an active plugin explicitly declares the mapping in `get_type_mappings()`, and, when the KB's `kb.yaml` declares types, only if it declares the target type (the core type need not be declared); otherwise, the type named by the caller is stored directly without any subclass-based inference. See [Pyrite Plugin Protocol](../../../kb/components/pyrite-plugin-protocol.md) for the contract.

## build_entry Factory

The factory (`pyrite/models/factory.py`) is the single point where entries are constructed. It handles two tricky problems:

1. **Plugin type dispatch**: Uses `get_entry_class()` from the registry to find the right class, then calls `from_frontmatter()`.

2. **Known vs unknown kwargs**: Plugin entry classes have specific dataclass fields. Extra kwargs (like `source_url`, `linkedin`) that aren't dataclass fields must go into the `metadata` dict, not as top-level frontmatter keys. The factory introspects `dataclasses.fields()` to make this separation.

**Common failure mode**: If a new field is added to a plugin entry class but `from_frontmatter()` doesn't handle it, the field silently ends up in metadata instead of where it belongs. Always check both the dataclass definition and `from_frontmatter()` when adding fields to entry types.

## Search Pipeline

```
Query (MCP/CLI/API)
    │
    ▼
SearchService.search()
    │  Routes by mode: keyword, semantic, hybrid
    │
    ├─ Keyword: FTS5 query → db.search() → results (no body field)
    │
    ├─ Semantic: EmbeddingService.search_similar() → vector KNN
    │   sqlite-vec doesn't support SQL OFFSET, so fetches limit+offset and slices
    │
    └─ Hybrid: RRF fusion of keyword + semantic
       Both legs fetch max(limit*2, offset+limit) candidates
       Reciprocal Rank Fusion (k=60) combines scores
       Final slice: sorted_keys[offset : offset + limit]
```

**Important**: FTS search (`queries.py:search()`) returns all entry columns *except* `body` to save tokens. Use `kb_get` to fetch full entry content.

## Embedding Pipeline

SQLite queue table (`embed_queue`) managed by `EmbeddingWorker` (not a background thread):

1. Writes with `auto_embed: true` enqueue `pending` rows into `embed_queue` via `EmbeddingWorker.enqueue()`
2. `settle_embed_queue(db)` synchronously drains pending rows via `EmbeddingWorker.process_batch()` / `drain()` (invoked on server startup, `POST /api/index/sync`, and `pyrite index embed`/`sync`/`build`)
3. `EmbeddingService.embed_entry()` generates vectors via configured provider and stores them in the sqlite-vec virtual table
4. `search_similar()` does KNN search against stored vectors

The pipeline is optional — if embeddings are unavailable, `hybrid` search gracefully degrades to keyword-only, whereas pure `semantic` mode returns empty results with `actual_mode = "none"` and a warning (it never silently falls back to keyword).
