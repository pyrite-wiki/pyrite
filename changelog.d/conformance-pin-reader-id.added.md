- **The format conformance suite now checks id pinning (#2609).** Run
  `conformance/run.py` with `--level L0+` to check that a pin preserves ids
  and links, adds just one frontmatter line and leaves files with an empty
  `id:` or no frontmatter untouched.
