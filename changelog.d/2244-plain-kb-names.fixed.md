- **`pyrite kb discover --add` skips a discovered KB whose name is not plain
  (#2244).** A `kb.yaml`, or a folder, named such as `My Notes` is left
  unregistered and named on stderr with the rule; its row carries
  `registration_error` in `--format json`, and the run carries on with the KBs
  it can register.
- **`pyrite kb add` refuses a KB name that is not a plain name (#2244).**
  A new registration through the CLI, `POST /api/kbs` or the MCP
  `kb_registry_add` tool now refuses a blank name, a name holding a path
  separator (such as `a/b` or `..`), a name starting with `-` and a name
  longer than 64 characters. The rule is the one ephemeral and subscribed KBs
  already follow: 1-64 letters, digits, `-` or `_`, starting with a letter or
  digit. `kb add` without `--name` uses the directory's name, so a directory
  such as `My Notes` is now refused with a hint to pass `--name`. KBs already
  written by hand in `config.yaml` are untouched; only new registrations are
  checked.
