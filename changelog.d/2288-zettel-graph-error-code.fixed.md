- `zettel_graph` now carries `error_code` on its two refusals (#2288): a bad
  `depth` is `VALIDATION_FAILED` and a missing entry is `ENTRY_NOT_FOUND`,
  so an MCP caller can branch on the code instead of parsing English. The
  `error` text and a successful graph answer are unchanged.
