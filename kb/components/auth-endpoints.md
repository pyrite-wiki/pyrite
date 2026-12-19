---
id: auth-endpoints
title: Auth Endpoints
type: component
kind: endpoint
path: pyrite/server/auth_endpoints.py
owner: core
tags:
- core
- auth
- endpoint
---

FastAPI auth routes: login, logout, register, session management, OAuth callbacks. Mounted outside /api prefix (no verify_api_key dependency on the router). Routes that need a signed-in user decide who the caller is through the one credential resolver (`session_user`, on `credentials.resolve_session`), never by reading the session cookie; see auth-service, "Credential Resolution".
