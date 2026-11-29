- `pyrite tags` and `pyrite-read tags` apply `--prefix` before `--limit`
  (#1417). Prefixes follow SQL `LIKE` semantics. `_` and `%` are wildcards,
  and SQLite matches ASCII letters without regard to case.
- When no tags match, both commands emit an empty `tags` list and `count: 0`
  in JSON and YAML, or an empty CSV stream (#1417).
