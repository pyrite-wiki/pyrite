---
id: ephemeral-service
type: component
title: "Ephemeral KB Service"
kind: service
path: "pyrite/services/ephemeral_service.py"
owner: "core"
dependencies: ["pyrite.config", "pyrite.storage"]
tags: [core, services, ephemeral]
---

`EphemeralKBService` manages temporary knowledge bases with TTL-based expiration. Extracted from `KBService` in 0.18.

For the registry/config ownership rules, see [[map-registry-config-and-state]] (`kb/maps/registry-config-and-state.md`) and [[adr-0039]] (ADR-0039).

## Methods

| Method | Description |
|---|---|
| `create_ephemeral_kb(...)` | Create an ephemeral KB with TTL, registering it in DB and `config.yaml` |
| `list_ephemeral_kbs()` | List active ephemeral KBs with expiry metadata |
| `force_expire_kb(name)` | Immediately expire an ephemeral KB |
| `gc_ephemeral_kbs()` | Garbage-collect expired ephemeral KBs, removing files, DB rows, and `config.yaml` entries |

## Known Gap vs ADR-0039

On `dev`, `EphemeralKBService` still writes ephemeral KBs to `config.yaml` via `save_config` (in `create_ephemeral_kb`, `force_expire_kb`, and `gc_ephemeral_kbs`). Accepted [[adr-0039]] (and the amendment banner on [[adr-0029]]) specifies that ephemeral KBs are database rows only and the server never writes `config.yaml` — tracked in issue `#1486`.

## Related

- [[map-registry-config-and-state]] — topic map for registry, config, and state rules
- [[adr-0039]] — config/registry ownership contract
- [[adr-0029]] — KB lifecycles and runtime state
- [[kb-service]] — facade delegator for ephemeral methods
- [[per-kb-permissions]] — ephemeral KBs used for sandboxed access
