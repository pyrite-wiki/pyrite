---
id: exception-hierarchy
type: component
title: "Exception Hierarchy"
kind: module
path: "pyrite/exceptions.py"
owner: "markr"
dependencies: []
tags: [core, errors]
---

# Exception Hierarchy

The exception hierarchy provides typed, domain-specific exceptions for all Pyrite error conditions. All exceptions inherit from `PyriteError`, which itself extends Python's built-in `Exception`. This replaces generic `ValueError` / `PermissionError` usage with structured errors that can be caught precisely and mapped to appropriate HTTP status codes at the API boundary.

## Key Files

| File | Purpose |
|------|---------|
| `pyrite/exceptions.py` | Defines `PyriteError` base and all specific exception classes |
| `pyrite/server/endpoints/entries.py` | Maps exceptions to HTTP status codes in API handlers |
| `pyrite/server/mcp_server.py` | Catches `PyriteError` and `ConfigError` in MCP tool handlers |

## API / Key Classes

### Exception Classes

| Exception | Description |
|-----------|-------------|
| `PyriteError` | Base exception for all Pyrite errors |
| `EntryNotFoundError` | Raised when an entry cannot be found by ID |
| `KBNotFoundError` | Raised when a knowledge base cannot be found by name |
| `KBReadOnlyError` | Raised when attempting to write to a read-only (subscribed) KB |
| `ValidationError` | Raised when entry data fails validation (bad frontmatter, missing fields, etc.) |
| `FrontmatterError` | A `ValidationError`: frontmatter that is missing, does not parse, or is not a mapping (`INVALID_FRONTMATTER`) |
| `EntryUnreadableError` | A `FrontmatterError` with code `ENTRY_UNREADABLE` (422): one or more candidate files on disk cannot be read or parsed — broken YAML, non-UTF-8 bytes, unreadable permissions, duplicate keys, non-mapping roots, or broken `__collection.yaml` (#777). Carries `entry_id` and `candidates` (copied via `REFUSAL_FIELDS` as KB-relative dicts with `path`, `reason`, `matched_by`, and optional `line`/`column`); never subclasses `EntryNotFoundError` |
| `EntryLoadError` | An `EntryUnreadableError` sharing `ENTRY_UNREADABLE` (422): the file's frontmatter parses to a mapping but its declared type's loader raised (ADR-0042 8a, #1261). Every write to the file raises it before any validator or hook; a read raises it only when the refusal is not isolated to fields. Carries `path` (absolute, never in a message), `rel_path`, `entry_type`, `fields` (refused key -> loader message) and `loader_message` |
| `PluginError` | Raised when a plugin operation fails |
| `StorageError` | Raised when a storage/database operation fails |
| `ConfigError` | Raised when configuration is invalid |

### HTTP Status Code Mapping

The REST API endpoints in `pyrite/server/endpoints/entries.py` use a consistent pattern to translate exceptions into HTTP responses:

| Exception(s) | HTTP Status | Error Code |
|--------------|-------------|------------|
| `KBNotFoundError`, `EntryNotFoundError` | 404 Not Found | `NOT_FOUND` in these entry handlers (written by hand at each `except`); the class codes below are what everything else sends |
| `KBReadOnlyError` | 403 Forbidden | `READ_ONLY` |
| `ValidationError`, `PyriteError`, `ValueError` | 400 Bad Request | `CREATE_FAILED` / `UPDATE_FAILED` / `DELETE_FAILED` |

This pattern is applied uniformly in the create, update, and delete entry handlers. Each handler wraps its service call in a try/except block that catches the three exception groups in order of specificity.

The code a class carries is its own `error_code` (ADR-0037): `KBNotFoundError` is `KB_NOT_FOUND`, `EntryNotFoundError` is `ENTRY_NOT_FOUND`. The KB-scoped REST routes (`api.kb_not_found`, `GET /kbs/{kb}/orient`), the CLI and, since 0.25.7 (#66), MCP send those; the MCP refusal for a KB outside a caller's readable set and `kb_orient`'s answer for a bad name carry the old code (`NOT_FOUND`, `OPERATION_FAILED`) in `legacy_error_code` for one release. The hand-written `NOT_FOUND` in the entry handlers above is the remaining spelling that predates that decision.

In the MCP server, `PyriteError` is caught generically and returned in the error contract (`error_code` from the class, `VALIDATION_FAILED` for `ValidationError`), since MCP does not use HTTP status codes.

## Design Notes

- **Nested hierarchy.** `PyriteError` is the root; families such as `ConfigError` and `ValidationError` have their own subclasses (for example `KBAlreadyExistsError(ConfigError)`). Catch the most specific class first.
- **Custom attributes.** `PyriteError` subclasses carry a class-level `error_code` (ADR-0037) and contextual fields such as the KB or entry name; the message and `public_message` are rendered from them.
- **Catch ordering matters.** Because `ValidationError` is a subclass of `PyriteError`, endpoint handlers catch it before the generic `PyriteError` fallback to assign the correct HTTP status code.
- **Gradual adoption.** The `ValueError` fallback in endpoint handlers ensures backward compatibility during the migration from generic exceptions to typed ones.

## Consumers

- **KBService** — raises `EntryNotFoundError`, `KBNotFoundError`, `KBReadOnlyError`, `ValidationError`
- **Storage layer** — raises `StorageError` for database failures
- **Plugin system** — raises `PluginError` for extension failures
- **Config loader** — raises `ConfigError` for invalid configuration
- **REST API endpoints** — catches and maps to HTTP responses
- **MCP server** — catches `PyriteError` / `ConfigError` for tool error responses

## Related

- [[rest-api]] — HTTP endpoints that map exceptions to status codes
- [[mcp-server]] — MCP tool handlers that catch PyriteError
- [[storage-layer]] — raises StorageError
- [[plugin-system]] — raises PluginError
- [[schema-validation]] — validation logic that raises ValidationError
