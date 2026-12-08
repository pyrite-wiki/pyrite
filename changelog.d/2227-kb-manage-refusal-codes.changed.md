- MCP `kb_manage` schema refusals now carry their own `error_code`: a duplicate
  `add_type`, a reserved field name (`add_type`/`set_schema`) and a `remove_type`
  of a type that is not declared answer `VALIDATION_FAILED`, and a registered KB
  whose folder is gone answers `KB_NOT_FOUND`. Where a caller used to see
  `OPERATION_FAILED`, that code stays in `legacy_error_code` until its
  removal in 0.28.
  `SchemaService.remove_type` raises `ValidationError` instead of returning an
  error dict, and the CLI's dead `"error" in result` branch is gone (#2227).
