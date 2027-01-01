---
id: wikilink-service
title: Wikilink Service
type: component
kind: service
path: pyrite/services/wikilink_service.py
owner: core
dependencies:
- pyrite.storage
tags:
- core
- service
---

Wikilink resolution, autocomplete, wanted-page queries, and link checking. Extracted from KBService to keep it focused on CRUD. All methods are read-only and use `PyriteDB.execute_sql()` for queries. Read scoping follows ADR-0037 (see `kb/maps/who-can-do-what.md`).

## Key Methods

- `list_entry_titles(kb_name=None, query=None, limit=500, *, readable_kbs)` — entry IDs and titles for editor autocomplete
- `resolve_entry(target, kb_name=None, *, readable_kbs)` — resolves a wikilink target (by ID, title, or alias; supports `kb:id` cross-KB form)
- `resolve_batch(targets, kb_name=None, *, readable_kbs)` — batch resolution for multiple wikilinks
- `get_wanted_pages(kb_name=None, limit=100, *, readable_kbs)` — entries referenced by wikilinks but not yet created
- `check_links(kb_name=None, limit=500)` — broken links, grouped by missing target

## Consumers

- REST API: `/api/entries/resolve`, `/api/entries/resolve-batch`, `/api/entries/wanted`, `/api/entries/titles`, reached through `KBService` (`pyrite/server/endpoints/entries.py`)
- CLI: `pyrite links check` (`pyrite/cli/link_commands.py`, calls `check_links`)
- CLI: `pyrite links qualify` (#2607, experimental) does not go through this service: `pyrite/services/link_qualify_service.py` reads the files, asks `storage.index.links_read` what the index reads in each, and writes prefixes with `utils.wikilinks.rewrite_targets`, the function `rename` uses. The files decide, not the index.
- Web UI: editor autocomplete, wikilink pills

## Related

- [[kb-service]] — CRUD operations
- [[storage-layer]] — SQL queries for link resolution
