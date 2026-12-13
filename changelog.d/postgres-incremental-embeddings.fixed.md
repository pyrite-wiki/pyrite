- The experimental Postgres backend can embed individual entries and run batch
  embedding again without recomputing existing vectors. Entries with the same
  ID in different knowledge bases are tracked separately (#2136).
