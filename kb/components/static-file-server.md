---
id: static-file-server
title: Static File Server
type: component
kind: module
path: pyrite/server/static.py
owner: core
tags:
- core
- server
---

# Static File Server

`pyrite/server/static.py` serves the built SvelteKit web UI (`resolve_dist_dir`, `mount_static`), handles SPA routing fallback while returning 404 for reserved API paths, and applies Content-Security-Policy and security headers.

## Key Symbols (`pyrite/server/static.py`)

- **Mounting & resolution**: `resolve_dist_dir()`, `mount_static(app, dist_dir)`
- **Reserved API prefixes**: `API_PREFIXES` (`("/api", "/mcp", "/auth", "/ws", "/config")`), `API_PATHS`, `is_api_path(path)`, `spa_may_answer(path)` — requests under reserved prefixes answer 404 rather than falling back to the SPA
- **Security headers & CSP**: `build_site_csp(extra)`, `security_headers(config, extra)`, `add_csp_extra(request, extra)`, `SecurityHeadersMiddleware`, `install_security_headers(app)`
