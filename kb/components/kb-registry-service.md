---
id: kb-registry-service
type: component
title: "KB Registry Service"
kind: service
path: "pyrite/services/kb_registry_service.py"
owner: "core"
dependencies: ["pyrite.config", "pyrite.storage.database", "pyrite.storage.index"]
tags: [core, service, kb]
---

DB-first unified KB lifecycle management. All surfaces (CLI, REST API, MCP, Web UI) delegate KB CRUD here. Config.yaml KBs are seeded as `source="config"`; user-added KBs are `source="user"`.

For the registry/config ownership rules (why config KBs are protected and how `config.yaml` and the DB relate), see [[map-registry-config-and-state]] (`kb/maps/registry-config-and-state.md`) and [[adr-0039]] (ADR-0039).

## Methods

| Method | Description |
|---|---|
| `is_registered(name)` | Return whether `name` is registered in the DB |
| `registered_default_role(name)` | Return the DB-stored `default_role` for `name` (or `None`) |
| `seed_from_config()` | Upsert `config.yaml` KBs into DB with `source='config'`. Idempotent |
| `list_kbs(type_filter)` | List all KBs from DB, enriched with config metadata (`read_only`, `shortname`) |
| `get_kb(name)` | Get a single KB from DB with config enrichment |
| `add_kb(name, path, kb_type, description)` | Register a new user KB in DB (all-or-nothing: materialises a matching plugin preset into the folder, registers an existing `kb.yaml` as it stands, and undoes what it created via `_Created` on any failure). Raises `KBAlreadyExistsError` (a `ConfigError`) if a KB with the same name exists |
| `remove_kb(name)` | Remove a user-added KB. Raises `KBProtectedError` for config KBs |
| `update_kb(name, **updates)` | Update KB metadata (`description`, `kb_type`, `default_role`) |
| `count_entry_files(kb)` | Count entry files in a KB folder |
| `reindex_kb(name)` | Reindex a specific KB via `IndexManager` |
| `health_kb(name, max_age)` | Check KB health: path exists, file count vs index count, staleness |
| `get_kb_config(name)` | Build a `KBConfig` from a DB row (for DB-only KBs) |
| `user_kb_config(name)` | Return a `KBConfig` for a user-added KB |

## Architecture

Constructor takes `PyriteConfig`, `PyriteDB`, and an optional `IndexManager` (needed only by `add_kb`, `reindex_kb`, and `health_kb`).

`list_kbs()` enriches DB rows with config metadata (`read_only`, `shortname`) by looking up `KBConfig` for each KB.

## Consumers

- `GET /api/kbs` and KB CRUD endpoints in `pyrite/server/endpoints/kbs.py`
- MCP tools `kb_registry_add`, `kb_registry_remove`, `kb_registry_reindex`, and `kb_registry_health` in `pyrite/server/mcp_server.py`
- Access policy and write-target resolution in `pyrite/services/access_policy.py` and `pyrite/services/write_target.py`
- KB management web UI at `/settings/kbs`
- Admin endpoints for KB creation/deletion

## Related

- [[map-registry-config-and-state]] — topic map for registry, config, and state rules
- [[adr-0039]] — config/registry ownership contract
- [[kb-service]] — domain operations on KB entries (CRUD, search, export)
- [[storage-layer]] — `PyriteDB` stores KB registry rows
- [[rest-api]] — KB endpoints delegate to `KBRegistryService`
