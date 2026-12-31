# KB format conformance suite

Fixture KBs, their expected readings as JSON, and a stdlib-only runner that
compares any tool's answers with them (ADR-0055 decision 8). It imports
nothing from Pyrite, so this directory can be copied out and run on its own.

```
python3 conformance/run.py --adapter conformance/adapters/pyrite --level L0
python3 conformance/run.py --adapter conformance/adapters/stub --level L0
python3 conformance/run.py --adapter conformance/adapters/pyrite --level L0+
python3 -I -S conformance/run.py --adapter "python3 -I -S conformance/adapters/stub" --level L0+
```

The Pyrite adapter runs as `#!/usr/bin/env python3` and drives the `pyrite`
beside that interpreter, else the first on `PATH`: often another checkout's.
In a worktree, name this tree's CLI, or you grade some other Pyrite:
`PYRITE_CONFORMANCE_CLI=$PWD/.venv/bin/pyrite python3 conformance/run.py ...`.

| Path | What it is |
|---|---|
| `run.py` | the runner (L0 reads, L0+ also pins ids, L1–L3 are #2580–#2582) |
| `ADAPTER.md` | the adapter interface |
| `meta-lists.json` | the never-meta keys and the closed split lists (ADR-0055 3a.2, 3a.3), the names no mapping's sub-key may be declared under (`reserved_sub_keys`: `source_key`, `restore` and `moved`; 3.2, rule 9), and what `meta_fields: defaults` expands to, per type, in core (3a.1): the one machine-readable copy |
| `fixtures/<name>/` | a small synthetic KB, as files on disk |
| `expected/<name>/read.json` | per entry file: `path`, `id`, `type`, `frontmatter` (as written, YAML 1.2), `body_sha256`, `links`, or `refuse`; for an opted-in type, `meta` and `meta_deleted` (the declared meta a read rebuilds from `.kb/meta/`, and with it deleted; ADAPTER.md); `not_entries` lists files in the fixture that are not entries (a tool that lists one fails `<name>/list`; one the fixture lacks fails `<name>/manifest`) |
| `expected/<name>/declarations.json` | the `meta_fields` declarations the fixture's `kb.yaml` makes, each `accepted` or `{"refused": "<reason class>"}`; optionally `defaults_types`, the types whose `meta_fields` is `defaults`, each of which a tool must expand to `meta-lists.json`'s list (case `<name>/defaults:<type>`) |
| `expected/<name>/pin/` | one complete file per expected write at its KB-relative path, plus `refusals.json` with each additional input and expected refusal. All other files must stay byte-identical. An absent directory means no writes. |
| `meta/hash/` | `value_hash` vectors, one file per vector (below): the one copy every tool's tests read (ADR-0055 8.7) |
| `meta/filename/` | an entry id's ledger name under `.kb/meta/`, a name read back, and ids that share a ledger by case (ADR-0055 3.2), one file per vector (below) |
| `meta/parse/` | ledger text to the records read, in line order, and the lines skipped (3.2) |
| `meta/rebuild/` | an entry file, its type's `meta_fields` and its ledger, to the meta rebuilt from them (3a.4) |
| `meta/convert/` | an entry file, its type's `meta_fields` and its ledger, to the file and the records `kb meta move` leaves (3a.7, #2571) |
| `meta/inline/` | the same, to the file and the inlined record `kb meta inline` leaves (3a.7, #2571) |
| `adapters/` | `pyrite` (Pyrite's CLI) and `stub` (answers from the manifests) |
| `known-gaps/<adapter>.txt` | cases an adapter does not pass yet, each beside an open issue; shrink-only. `<name>/manifest`, `<name>/meta-deleted` and `hash/` cases cannot be listed: a line for one excuses nothing |

The `hand-written` fixture has no `kb.yaml`. Five entries need pins, covering
a nested path, mixed case, a numeric id, CRLF and a missing title. READMEs
and templates stay untouched. The `typed` fixture needs no pins. It has declared
types, `links:`, `sources:`, `claims:`, a `meta_fields` declaration with
sub-keys on the split lists, and `.kb/meta/` ledgers beside the entries: one
with a record about the entry and one about a whole field, one with a record
that attaches to a source by URL and hash and one orphaned. `defaults` has no entries: a `person` and a `task` type that
take `meta_fields: defaults` (the per-type spelling), which a tool expands to
`meta-lists.json`'s list (`defaults:<type>`). No
fixture contains real names or real reporting.

**The expected files are protected goldens** (`tests/pins_surface.py`, kind
`goldens`). A manifest changes only with a change to the format, in the same
pull request (ADR-0055 8.8; CONTRIBUTING, "Regenerating goldens").

## `meta/hash/`: the value_hash vectors

This directory is the one set of `value_hash` vectors (ADR-0055 3.2, 8.7):
written once, shared, and read by every tool's own tests, Pyrite's included,
rather than copied. It holds only vectors, one per file. `run.py` grades each
as `hash/<name>`, and fails any other file here as its own case (a JSON file in
another shape as `hash/<name>`, anything else as `hash/<file name>`): a second
copy of the vectors in another shape would be a second copy of the rules. A
dotfile (`.DS_Store`, an editor's swap file) is skipped, never graded.

**Adding a vector.** Add `meta/hash/<name>.json`, `<name>` in lowercase words
joined by `-`, holding one JSON object with exactly these keys:

| Key | Required | What it holds |
|---|---|---|
| `description` | yes | one sentence: the case and why its answer is right |
| `input` | yes | exactly one of `yaml` (a YAML 1.2 document whose one key `value` holds the value) or `entry` (a whole entry file, `---` lines and body; its value is the entry's content, 3.2); optionally `item_of` (the list field the value is an item of, so its keys on that field's split list are left out) and `declared` (the `meta_fields` declarations in force, which do not change the hash) |
| `expected` | yes | either `{"json", "jcs", "value_hash"}` (the value as JSON, its RFC 8785 bytes as a string, and `sha256:` with the lowercase hex SHA-256 of those bytes) or `{"refuse": "<reason class>"}` when the value has no canonical JSON |
| `same_hash_as` | no | another vector's `<name>` whose `value_hash` must equal this one's |
| `differs_from` | no | another vector's `<name>` whose `value_hash` must differ from this one's |

Reason classes in use: `non_finite`, `integer_out_of_range`,
`datetime_without_offset`, `non_string_key`, `duplicate_key`. A new class is a
change to the format (ADR-0055 3.2), made there first.

Write the expected side by hand or with a tool independent of the one under
test, never by running `run.py`: the runner checks that `jcs` is the canonical
form of `json` and `value_hash` its hash, and that the `same_hash_as` and
`differs_from` pairs hold; it parses no YAML. The YAML side, `input` to `json`,
is checked by each tool's own tests (Pyrite's: `tests/test_conformance_suite.py`
against a YAML 1.2 reader). Then list the name in that test's `VECTORS`. A
vector is a protected golden: it changes only with a change to the format, in
the same pull request.

## `meta/filename/`, `meta/parse/`, `meta/rebuild/`, `meta/convert/` and `meta/inline/`: the ledger vectors

Written once from ADR-0055 and shared like `meta/hash/` (8.7): one vector per
file, `<name>.json` holding exactly `description`, `input` and `expected`. The
runner grades each as `<class>/<name>`, and no known-gaps line excuses one, except `rebuild/<name>:meta` (below).

| Class | `input` | `expected` | What the runner checks |
|---|---|---|---|
| `filename/` | `{"id"}` | `{"name"}`: the ledger's file name | that the name is the one 3.2's rule gives (its own stdlib reading of the rule) |
| | `{"name"}` | `{"id"}` (a direct name), `{"hashed": true}` (resolved through the index, never decoded) or `{"refuse": "not_a_ledger_name"}` | the same |
| | `{"ids": [a, b]}` | `{"same_ledger"}`: whether the two names are equal after Unicode case folding | the same |
| `parse/` | `{"text"}`: a ledger file's text | `{"records"}`: the record ids read, in order; `{"skipped"}`: the 1-based line numbers reported and skipped | the shape only |
| `rebuild/` | `{"entry", "declared", "ledger"}`: an entry file, its type's `meta_fields` list (a declaration in it that the contract refuses is ignored: `sub-key-without-a-split-list-refused`, 3a.3; `reserved-sub-key-refused`, 3.2), the ledger's text | `fields` (the rebuilt values), `unknown` (the declared split sub-keys with no value, as paths), and the record ids that are `current`, `history`, `stale`, `orphaned`, `duplicates`, and the paths under `both` | the shape (`rebuild/<name>`), and the values: the adapter's `meta` for a KB built from the vector equals `expected` (`rebuild/<name>:meta`, ADAPTER.md; the one vector case a known-gaps line may excuse) |
| `convert/` | `{"entry", "declared", "ledger"}` | `file` (the entry file after the move, byte for byte), `records` (each record appended, without `id`, `ts`, `author`, `note` and `data.restore`, which are the tool's own; `data.moved: true` is not: a conversion by any tool writes it, 3.2 rule 8), `skipped` (`{field, reason}` per value left in the file: `no_key`, `duplicate`, `both`, `unhashable`, `spelled_otherwise`, `spelled_twice`, `empties_mapping`), compared with the number kind kept (`1.0` is not `1`, ADR-0055 3.2 rule 5), `kept` (the fields left in place by rule: timestamps, explicit nulls, empty lists) | the shape only |
| `inline/` | `{"entry", "declared", "ledger"}` | `file` (Pyrite's bytes, which follow each record's `data.restore`), `frontmatter` (what any tool's file must parse to, as JSON; a date as its ISO string; each number of the same kind, int or float), `inlined` (the ids the inlined record names, in line order), `both` (the paths the file kept), and the `stale` and `orphaned` record ids left in the ledger | the shape only |

`parse/`, `convert/` and `inline/` need a JSON and a YAML reader, which the
runner does not have; each tool's own tests read them (Pyrite's:
`tests/test_meta_ledger.py`; `convert/` and `inline/`:
`tests/test_kb_meta_convert_vectors.py`). The runner grades `rebuild/` by value
through the adapter's `read` of a KB it builds from the vector, which needs no
YAML reader (#2652); each tool's own tests may read the vectors too.
The value hashes inside a `rebuild/` ledger were computed with a YAML 1.2
reader and sorted-key JSON, independently of any tool under test.
