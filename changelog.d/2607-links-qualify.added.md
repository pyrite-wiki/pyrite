- **`pyrite links qualify -k <kb>` adds the KB prefix that a bare link needs
  (#2607, experimental).** A bare link means its own KB. For each link that is
  missing there and that exactly one other readable KB holds, the command writes
  the prefix (`[[foo]]` becomes `[[other-kb:foo]]`) or a `links:` item's `kb:`
  key, and changes nothing else in the file. It is a dry run by default.
  `--apply` writes the files and makes one commit; `--no-commit` leaves the
  commit to you. It never guesses: a file or folder that it cannot read may hold
  any target, so the links in doubt are left and the file is named with its fix.
  Every link it leaves is listed with the reason. See
  [docs/links.md](docs/links.md#qualify-bare-links-that-another-kb-holds).
