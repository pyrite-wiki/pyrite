---
id: websocket-server
type: component
title: "WebSocket Server"
kind: service
path: "pyrite/server/websocket.py"
owner: "markr"
dependencies: ["fastapi", "starlette"]
tags: [server, realtime]
---

# WebSocket Server

The WebSocket server provides authenticated, KB-scoped real-time push notifications to connected browser tabs over `@application.websocket("/ws")` in `pyrite/server/api.py`. Every socket is authenticated at handshake, scoped to the KBs its credential may read, and closed when its credential expires or is revoked.

For the authorization and socket-lifetime rules, see [[adr-0036]] (ADR-0036) and [[map-who-can-do-what]] (`kb/maps/who-can-do-what.md`).

## Key Symbols (`pyrite/server/websocket.py`)

- **Handshake & websocket authentication**: `origin_allowed(conn, config)`, `resolve_socket_scope(conn, config, db) -> SocketScope`, `HandshakeRejectedError`.
- **`ConnectionManager` & `manager` singleton**: stores `self._connections: dict[WebSocket, SocketScope]` (with `ScopeEpoch` and `ChangeEpochs` tracking).
  - Methods: `connect`, `disconnect`, `revoke(change)`, `close_expired(now)`, `broadcast(event)`, `epoch()`, `anonymous_count()`, `connection_count()`.
  - Anonymous socket caps and close codes: `MAX_ANONYMOUS_SOCKETS`, `MAX_ANONYMOUS_SOCKETS_PER_CLIENT`, `CAP_CLOSE_CODE`, `CREDENTIAL_CLOSE_CODE`, `EXPIRY_SWEEP_SECONDS`.
- **Loop binding & event dispatch**: `bind_loop`, `unbind_loop`, `broadcast_event(event_type, **data)`, `on_credential_change(change)`.

## Events and Scoping

Event routing is governed by two constants in `pyrite/server/websocket.py` (grep `GLOBAL_EVENTS`, `UNSCOPED_ONLY_EVENTS`, and `broadcast_event(` for the live set):

- `GLOBAL_EVENTS` (`{"kb_synced"}`) — delivered to every connected socket.
- `UNSCOPED_ONLY_EVENTS` (`{"index_progress"}`) — delivered only to unscoped (full-access) sockets.
- All other events are KB-scoped: `broadcast()` skips sockets whose `SocketScope` may not read the event's `kb_name`.

Callers of `broadcast_event(...)`:
- `pyrite/server/endpoints/entries.py` (`entry_created`, `entry_updated`, `entry_deleted`)
- `pyrite/server/endpoints/clipper.py` (`entry_created`)
- `pyrite/server/endpoints/admin.py` (`kb_synced`)
- `pyrite/server/api.py` (index progress events from the background index worker, plus the `/ws` endpoint)

## Consumers

- **Web frontend** (`web/`) — connects to `/ws` to refresh entry lists and caches.
- **REST API endpoints & `api.py`** — call `broadcast_event(...)` after mutations or index progress.
- **`AuthService`** — calls `on_credential_change(...)` on revocation or credential updates.

## Related

- [[adr-0036]] — socket authentication, KB scoping, and credential-lifetime contract
- [[map-who-can-do-what]] — topic map for authentication and authorization
- [[rest-api]] — endpoints that trigger broadcasts
- [[web-frontend]] — WebSocket client consumer
- [[kb-service]] — the service whose operations trigger the events
- [[websocket-multi-tab]] — backlog item that delivered the initial component
