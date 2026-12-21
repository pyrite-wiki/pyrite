- **`pyrite orient` now reports a tagged list of merge sources (#1636).**
  A field such as `guidelines: {<<: !note [{a: 1}], b: 2}` used to appear in
  `kb_authored` with the tag silently dropped. Orient now withholds the whole
  field and lists it in `kb_authored.malformed` with the YAML tag reason.
  Remove the tag from the list to return the merged value.
