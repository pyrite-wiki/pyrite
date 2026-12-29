# Type packs (experimental)

A type pack is a folder of files that makes a KB of one kind. Nothing in it is run.

| File | What it holds |
|---|---|
| `kb.yaml` | The types: their fields (type, options, default, required), `slots`, `relationship_types`, and the `validation` rules |
| `collections/*.md` | Saved views: a `collection` entry whose `entry_filter` has a `type` and `where` clauses |
| `.claude/skills/<name>/SKILL.md` | How an agent or a person works in such a KB, one command per job. Not at the top of the folder: Pyrite would index it as an entry |

Install: copy the folder, set `name:` in `kb.yaml`, run `pyrite kb discover --add <folder>`.
`pyrite init --schema-file` is not enough today: it keeps `types`, `policies` and `validation`, and
drops `relationship_types` and the saved views.

## What a pack can say

- **A field's rule**: `type`, `options`, `required`, `default`, on the field.
- **A rule for some entries**: `when: {type: zettel, zettel_type: hub}` with `required: true` or
  `min_items: 3`, and `severity: warning` for advice.
- **A report**: a saved view (a list) or one `--agg` line in `SKILL.md` (a count or a sum).
- **A relation and its inverse**: `relationship_types`.

## zettelkasten: what each part became

| Today, in Python | In the pack |
|---|---|
| 2 entry classes | `types`, field by field |
| `validate_zettel` (8 rules) | 4 are field options or `required`; 3 are `when` rules; 1 falls out of the default |
| 6 relationship types | `relationship_types` |
| `zettel new` | `create -t zettel` |
| `zettel inbox`, `zettel_inbox` | `collections/inbox.md` |
| `zettel maturity` | `list-entries --agg "count(*) by maturity"` |
| `zettel orphans` | nothing yet: no clause asks for the *absence* of a link, and no core command lists such entries |
| `zettel_graph` | `links_to` and `linked_from` list neighbours; the nested answer, with each neighbour's own links, stays code (or a core graph tool) |

`tests/packs/test_zettelkasten_pack.py` holds the two to the same rows, refusals and reports.

Where they still differ:

- A class puts its default into the index row of a file that leaves the field out; a default in
  `kb.yaml` is written by `create` only. So `zettel_type = fleeting` misses such a file.
- The inverse stored with a link comes from core and the plugins only. Clauses read `kb.yaml`'s
  inverses, but `backlinks` prints `related_to`.
