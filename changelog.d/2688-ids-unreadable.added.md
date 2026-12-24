- **`pyrite ids unreadable -k <kb>` lists every file Pyrite cannot load** (#2688):
  each once, with a reason code, the line and column where known, the ids it may
  hold (null when they cannot be determined, ADR-0057) and a one-line fix. JSON or
  `--format rich`; exits `0` for an empty list, `1` otherwise. It needs no index and
  writes nothing. `kb meta move`'s `undetermined_id` refusal names it.
- `pyrite index health` rows for these files gain `ids` and `fix`. A new key,
  `undetermined_ids`, warns of a file whose `id:` is a list or a mapping, which no
  report showed. A duplicate-key file's `id` under `unmodellable_frontmatter` is now
  null; it was the filename, which the file does not state.
