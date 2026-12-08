Every deprecation or compatibility bridge that was due to leave in 0.27 now leaves in 0.28 (maintainer decision, 2026-12-08). Each one keeps working and keeps warning through 0.27; nothing is removed and no behaviour changes. The warnings, code comments and docs now name 0.28 (#2259):

- MCP `legacy_error_code` (use `error_code`), and the MCP code transitions table in `docs/json-contracts.md`: 0.28.
- The search `distance` key, kept beside `similarity`: 0.28.
- `pyrite task status` (use `task get`): the warning now says it is removed in 0.28.
- `pyrite export --format` / `-f`, a hidden alias for `--target`: the warning now says 0.28.
- `-f` as `--format` on the `task` commands: the warning now says 0.28.
- The deprecated `orient` guidance keys (`schema.guidelines`, `schema.goals`, `schema.evaluation_rubric`, the per-type `ai_instructions`, `guidelines`, `goals`, `evaluation_rubric`, and top-level `guidelines`): 0.28.
