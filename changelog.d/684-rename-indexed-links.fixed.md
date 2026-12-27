- **`pyrite rename` updates links to the renamed entry throughout its KB (#684).**
  It keeps KB prefixes, headings, block IDs and display text, updates embeds,
  self-links and structured references, and leaves code examples and links to
  other KBs alone. Use `--dry-run` to preview the counts and any files that
  need a manual edit. If the index still shows links to the old ID after
  a complete rewrite, rename reports `STORAGE_ERROR` with a recovery hint.
