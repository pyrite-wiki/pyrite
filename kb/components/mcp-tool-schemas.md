---
id: mcp-tool-schemas
title: MCP Tool Schemas
type: component
kind: module
path: pyrite/server/tool_schemas.py
owner: core
dependencies: []
tags:
- core
- mcp
---

# MCP Tool Schemas

`pyrite/server/tool_schemas.py` defines the MCP tool metadata (descriptions and JSON Schema input shapes) advertised to clients during capability negotiation, and fills runtime description placeholders via `render_tool_schemas`.

## Key Symbols (`pyrite/server/tool_schemas.py`)

- `READ_TOOLS` — read-only tool schemas (`kb_list`, `kb_search`, `kb_get`, and related query tools)
- `WRITE_TOOLS` — mutation tool schemas (`kb_create` and related write operations)
- `ADMIN_TOOLS` — administrative tool schemas (`kb_index_sync`, `kb_manage`, and related ops)
- `CORE_TOOL_NAMES` — `frozenset[str]` of all core tool names across the three tiers
- `render_tool_schemas(schemas, **values)` — substitutes runtime limit/budget placeholders in tool descriptions at server startup

## Consumers

- `pyrite/server/mcp_server.py` — imports `READ_TOOLS`, `WRITE_TOOLS`, `ADMIN_TOOLS`, `CORE_TOOL_NAMES`, and `render_tool_schemas` for tool registration and capability advertisement
- `pyrite/plugins/registry.py` — imports `CORE_TOOL_NAMES` to protect core tool names from plugin collisions
- `pyrite/cli/mcp_setup_command.py` and `pyrite/cli/__init__.py` — import `READ_TOOLS`, `WRITE_TOOLS`, and `ADMIN_TOOLS` to compute per-tier tool counts

## Related

- [[mcp-server]] — MCP server that uses these schemas for dispatch
- [[pyrite-plugin-protocol]] — plugin protocol that extends the tool surface
