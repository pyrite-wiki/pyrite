- **`pyrite qa validate` no longer reports `broken_link` for asset embeds (#2595).**
  It warns with `missing_asset` when it cannot find or check the file and
  `asset_outside_kb` when the path would leave the KB. If you indexed entries
  with an earlier version, run `pyrite index build --force -k <kb-name>` once
  per KB to remove old asset links.
