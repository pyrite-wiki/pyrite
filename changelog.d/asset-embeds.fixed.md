- **`pyrite qa validate` no longer reports `broken_link` for asset embeds (#2595).**
  It warns with `missing_asset` when it cannot find or check the file and
  `asset_outside_kb` when the path would leave the KB.
  The next `pyrite index sync` re-reads entries with transclusions once to remove old asset links.
