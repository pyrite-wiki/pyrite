- **KB export and preset templates now write frontmatter that parses.** A
  title such as `- a dash` produced a file with invalid YAML, `-5` or `0x1F`
  read back as a number, and a type description containing `: ` broke the
  generated template. Both now use the same YAML writer as entry files, so an
  exported date is quoted, as it is in an entry file. (#2755)
