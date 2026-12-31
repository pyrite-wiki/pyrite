- **`NON_SLUG_ID` no longer warns on `{date}--{slug}` dated ids (#2634).**
  `non_slug_id_warning` now exempts dated event ids matching `YYYY-MM-DD--slug`,
  so `import`, `add`, `create`, `bulk-create`, `rename`, and MCP writes no
  longer emit `NON_SLUG_ID` for valid dated ids.
