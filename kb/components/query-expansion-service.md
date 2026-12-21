---
id: query-expansion-service
title: Query Expansion Service
type: component
kind: service
path: pyrite/services/query_expansion_service.py
owner: core
tags:
- core
- search
---

Search query expansion using an LLM. `QueryExpansionService.expand` generates synonym expansions and related terms to improve search recall, building its own provider client (`is_available`, `_get_client`) rather than going through `LLMService`. `SearchService` runs it only when the caller asks, with `expand=True` (CLI: `pyrite search --expand`/`-x`), in any search mode; the expanded query feeds the keyword (FTS5) leg, and the semantic leg always uses the original query.
