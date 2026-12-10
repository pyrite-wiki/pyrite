- `pyrite links bulk-create` now puts `error_code: ENTRY_NOT_FOUND` on a spec
  whose source entry does not exist, so a `--format json` caller can tell it
  from a refused relation (`VALIDATION_FAILED`) or a missing `target_kb`
  (`KB_NOT_FOUND`) without parsing English (#2290). The `error` text, `status`,
  counts and exit code are unchanged.
