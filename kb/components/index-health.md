---
id: index-health
title: Index Health
type: component
tags:
- core
- services
importance: 5
kind: module
path: pyrite/services/index_health.py
owner: core
---

One verdict and network-shaping module over index health and reconcile reports. `pyrite index health`, `pyrite-admin index health`, QA's `index_out_of_date` gate, and `KBRegistryService` all read `IndexManager.check_health`; none of them decides for itself whether the report is healthy. Before this module the admin command ignored `duplicates`, `content_changed` and error-severity `off_list_values`, and QA ignored `orphaned_entries`, so one report read unhealthy on one surface and healthy on another (#1119, #1147).

`health_verdict(health)` (`pyrite/services/index_health.py:health_verdict`) returns `status` (`healthy`, `warning` or `unhealthy`), `is_unhealthy` and `has_warning`. Unhealthy means search or a read would answer from something other than the files: `missing_files`, `unindexed_files`, `stale_entries`, `content_changed`, `duplicates` ([[adr-0038]] decided question 3), `unreadable_files`, `unreadable_kbs` (#1542), `unreadable_folders` (#1546), `schema_errors` rows with `error_code` equal to `KB_CONFIG_INVALID` or `OUTSIDE_KB_ROOT` (#1547), `orphaned_entries`, and `off_list_values` with `severity == "error"`. `has_warning` is set for any nonempty `schema_errors` list (including `KB_CONFIG_INVALID` and `OUTSIDE_KB_ROOT` rows, where `is_unhealthy` is also `True` and `status` resolves to `unhealthy`), as well as `broken_links`, `undeclared_types`, `type_name_drift_total`, `missing_required_fields`, `subdirectory_mismatches`, `malformed_frontmatter`, `invalid_statuses`, `off_list_values` with `severity == "warning"`, `removed_extensions`, `unmodellable_frontmatter` (see [[file-operations]]), `undetermined_ids` (a file whose `id:` is a list or a mapping, #2688), `double_spellings` ([[adr-0051]]), `links_stale_kb` (links whose KB a rebuild would change), `dangling_links` (#1262), and `unlisted_entry_files` (#1552). Add any new report key in `pyrite/services/index_health.py:health_verdict` and nowhere else.

`network_shape(result, roots=())` (`pyrite/services/index_health.py:network_shape`) is the single path-redaction and shaping helper for network callers (REST and MCP) over reconcile or health results (#1546, #1552, #1691). It converts `unreadable_folders` (and `unreadable_files` when present) from path rows to counts, drops unreadable-file rows from `malformed`, places `skipped` and `malformed` row paths inside the innermost matching root in `roots` via `kb_files.location_for_caller` (omitting `path` when none matches), and shapes any `confirm` block row by row (`_network_confirm_row`: `skipped` becomes `not_found` with `path` and `reason` set to `None`, `duplicate` drops `paths`, and `malformed` with `CONFIRM_UNREADABLE` clears `path`).

## Public functions

- `health_verdict(health)` (`pyrite/services/index_health.py:health_verdict`)
- `network_shape(result, roots=())` (`pyrite/services/index_health.py:network_shape`)

## Who calls it

`health_verdict`:

- `pyrite index health` (`pyrite/cli/index_commands.py:index_health`)
- `pyrite-admin index health` (`pyrite/admin_cli.py:index_health`)
- `QAService` `index_out_of_date` (`pyrite/services/qa_service.py:QAService._report_index_out_of_date`)
- `KBRegistryService` KB health (`pyrite/services/kb_registry_service.py:KBRegistryService._health_kb`), which requires both `path_exists` and `not health_verdict(health)["is_unhealthy"]` for `healthy`

`network_shape`:

- `KBRegistryService` KB health (`pyrite/services/kb_registry_service.py:KBRegistryService._health_kb`)
- REST `POST /api/index/sync` (synchronous `wait=true` path) and `POST /api/kbs/{name}/reindex` (`pyrite/server/endpoints/admin.py:sync_index`, `pyrite/server/endpoints/admin.py:reindex_kb`)
- REST `KBReindexResponse` validator (`pyrite/server/schemas.py:KBReindexResponse._unreadable_as_counted`)
- MCP `kb_index_sync` (synchronous `background=false` path) and `kb_registry_reindex` (`pyrite/server/mcp_server.py:PyriteMCPServer._kb_index_sync`, `pyrite/server/mcp_server.py:PyriteMCPServer._kb_registry_reindex`)

The health report itself is built by `IndexManager.check_health` (`pyrite/storage/index.py:IndexManager.check_health`); this module only reads and shapes it.

## Related

- [[index-manager]] - builds the report
- [[adr-0038]]
