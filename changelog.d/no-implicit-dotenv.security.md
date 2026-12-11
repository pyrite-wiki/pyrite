- **Pyrite reads no `.env` file.** Operator settings (`PYRITE_*` variables) come
  only from the operator's environment, the trusted config directory or
  explicit flags. If you kept `PYRITE_*` (or AI provider) variables in a
  `.env`, export them from whatever starts Pyrite instead: a shell profile,
  systemd `EnvironmentFile=`, or Compose `env_file:`.
