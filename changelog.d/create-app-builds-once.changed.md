- The REST server answers each request with less work: it no longer re-reads
  every dependency of a route on each request. A process that builds several
  apps checks the shared routes once (each app still builds its handlers on
  its first request), and an app that is dropped is freed (#2695).
- `pyrite.server.api`'s dependency providers (`get_config`, `get_db`,
  `get_index_mgr`, `get_index_worker`) now read the app from the request
  connection and no longer fall back to `load_config()` when called outside a
  request; overriding `get_index_mgr` now also changes the index manager the
  KB registry uses.
