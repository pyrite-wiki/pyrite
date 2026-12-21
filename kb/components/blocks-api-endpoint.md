---
id: blocks-api-endpoint
title: Blocks API Endpoint
type: component
kind: endpoint
path: pyrite/server/endpoints/blocks.py
owner: core
dependencies: [storage-layer, block-service]
tags:
- api
- block-refs
---

REST endpoint for block-level access to entry content.

- `GET /api/entries/{entry_id}/blocks` — returns blocks for an entry
  - Query params: `kb` (required, KB name), `heading` (filter by heading), `block_type` (filter by type), `block_id` (filter by block ID)
  - Reads through `BlockService` (see [[block-service]])
  - Returns `BlockListResponse` with `blocks[]` and `total` count
  - Ordered by position within the entry
  - A blank `kb` names no KB: the lookup then walks only the caller's readable KBs, so a private id answers exactly as a missing one

The web editors call this endpoint for heading and block lookups and for transclusion. Resolving the `[[entry#heading]]` link itself is `WikilinkService.resolve_entry` (see [[wikilink-service]]).
