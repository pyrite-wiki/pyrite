- **On Postgres, two writers adding the same new tag at once no longer fail.**
  The second write used to raise `UniqueViolation` on `ix_tag_name` and the
  entry was not indexed. The tag is now inserted with `ON CONFLICT DO NOTHING`
  and read back. (#2947)
