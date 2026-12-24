- **A long-running server no longer grows with every frontmatter parse.**
  ruamel.yaml keeps a record for each document a `YAML` instance has parsed,
  and Pyrite reuses one instance per thread for writes and listing checks
  (about 170 bytes retained per parse). The list is now emptied each time the
  instance is used. (#2939)
