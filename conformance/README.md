# KB format conformance suite

Fixture KBs, their expected readings as JSON, and a stdlib-only runner that
compares any tool's answers with them (ADR-0055 decision 8). It imports
nothing from Pyrite, so this directory can be copied out and run on its own.

```
python3 conformance/run.py --adapter conformance/adapters/pyrite --level L0
python3 conformance/run.py --adapter conformance/adapters/stub --level L0
python3 conformance/run.py --adapter conformance/adapters/pyrite --level L0+
python3 -I -S conformance/run.py --adapter "python3 -I -S conformance/adapters/stub" --level L0+
python3 conformance/run.py --adapter "conformance/adapters/engine --engine native" --level L2,Q,O3,O4
```

The last line is the operation levels: requests to a running engine
("Operation levels", below).

The Pyrite adapter runs as `#!/usr/bin/env python3` and drives the `pyrite`
beside that interpreter, else the first on `PATH`: often another checkout's.
In a worktree, name this tree's CLI, or you grade some other Pyrite:
`PYRITE_CONFORMANCE_CLI=$PWD/.venv/bin/pyrite python3 conformance/run.py ...`.

| Path | What it is |
|---|---|
| `run.py` | the runner (L0 reads, L0+ also pins ids, L1 and L3 are #2580 and #2582; L2, Q, O3 and O4 are below) |
| `side_by_side.py` | two results of `run.py --json` as one table, with every case on which they differ |
| `operations/<level>/` | the operation vectors, one per file |
| `operations/fixtures/<name>/` | a folder of small KBs those vectors ask about |
| `operations/callers.json` | the callers a vector names |
| `ADAPTER.md` | the adapter interface |
| `meta-lists.json` | the never-meta keys and the closed split lists (ADR-0055 3a.2, 3a.3), and what `meta_fields: defaults` expands to, per type, in core (3a.1): the one machine-readable copy |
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
| `adapters/` | `pyrite` (Pyrite's CLI), `stub` (answers from the manifests) and `engine` (any engine behind Pyrite's contract, for the operation levels) |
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
| `rebuild/` | `{"entry", "declared", "ledger"}`: an entry file, its type's `meta_fields` list (a declaration in it that the contract refuses is ignored: `sub-key-without-a-split-list-refused`, 3a.3), the ledger's text | `fields` (the rebuilt values), `unknown` (the declared split sub-keys with no value, as paths), and the record ids that are `current`, `history`, `stale`, `orphaned`, `duplicates`, and the paths under `both` | the shape (`rebuild/<name>`), and the values: the adapter's `meta` for a KB built from the vector equals `expected` (`rebuild/<name>:meta`, ADAPTER.md; the one vector case a known-gaps line may excuse) |
| `convert/` | `{"entry", "declared", "ledger"}` | `file` (the entry file after the move, byte for byte), `records` (each record appended, without `id`, `ts`, `author`, `note` and `data.restore`, which are the tool's own), `skipped` (`{field, reason}` per value left in the file: `no_key`, `duplicate`, `both`, `unhashable`, `spelled_otherwise`, `spelled_twice`, `empties_mapping`), compared with the number kind kept (`1.0` is not `1`, ADR-0055 3.2 rule 5), `kept` (the fields left in place by rule: timestamps, explicit nulls, empty lists) | the shape only |
| `inline/` | `{"entry", "declared", "ledger"}` | `file` (Pyrite's bytes, which follow each record's `data.restore`), `frontmatter` (what any tool's file must parse to, as JSON; a date as its ISO string; each number of the same kind, int or float), `inlined` (the ids the inlined record names, in line order), `both` (the paths the file kept), and the `stale` and `orphaned` record ids left in the ledger | the shape only |

`parse/`, `convert/` and `inline/` need a JSON and a YAML reader, which the
runner does not have; each tool's own tests read them (Pyrite's:
`tests/test_meta_ledger.py`; `convert/` and `inline/`:
`tests/test_kb_meta_convert_vectors.py`). The runner grades `rebuild/` by value
through the adapter's `read` of a KB it builds from the vector, which needs no
YAML reader (#2652); each tool's own tests may read the vectors too.
The value hashes inside a `rebuild/` ledger were computed with a YAML 1.2
reader and sorted-key JSON, independently of any tool under test.

## Operation levels

ADR-0061 adds levels that ask a running engine instead of reading its files.
Every vector is a list of requests, each with its caller, the answer it must
get and the bytes it must leave.

| Level | What it holds | Case |
|---|---|---|
| L2 | writes: each edit, create, delete, rename, claim, and the whole file afterwards (ADR-0055 8.2, ADR-0042) | `L2/<vector>` |
| Q | protocol queries, totals and walks (ADR-0056) | `Q/<vector>` |
| O3 | refusals: the code, the exit code, the envelope, and that no byte changed | `O3/<vector>` |
| O4 | authorization: every operation by caller and KB (`matrix`), and what a read that spans KBs may show (ADR-0059) | `O4/<vector>`, `O4/matrix/<operation>` |

```
A='conformance/adapters/engine --engine'
python3 conformance/run.py --adapter "$A native" --level L2,Q,O3,O4 --json native.json
python3 conformance/run.py --adapter "$A fes" --level L2,Q,O3,O4 --json fes.json
python3 conformance/side_by_side.py native.json fes.json
python3 conformance/run.py --adapter "$A native" --level Q --vector Q/graph-hop-limit -v
```

A run ends with one line per level: passed, known gaps, failed, unsupported. A
case the tool answers "not supported" is `UNSUP`: a gap, counted apart and never
a pass. It does not fail the run; a wrong answer does. The requests after an
unsupported read are still asked, so one that is answered wrongly is a failure.

**The expected side is written by hand** from the rule its `why` names, never
copied from an engine. When an engine disagrees, first decide who is wrong: the
vector, the engine, or the contract. Only the first is a reason to change a
vector; the others are a line in `known-gaps/<engine>.txt` that says which.

### A vector

```json
{
  "why": "One sentence: the rule, and where it is written.",
  "fixture": "writes",
  "files": {"notes/one.md": ["---\n", "id: one\n", "type: note\n", "title: One\n", "---\n", "Text.\n"]},
  "requests": [
    {
      "op": "entry.edit",
      "params": {"kb": "notes", "id": "one", "ops": [{"op": "set", "field": "title", "value": "Two"}]},
      "expect": {"result": {"changed": true, "entry": {"title": "Two"}}},
      "after": {"notes/one.md": ["---\n", "id: one\n", "type: note\n", "title: Two\n", "---\n", "Text.\n"]}
    }
  ]
}
```

- **`files`** are laid over a fresh copy of the fixture. A file's text is a
  string, or strings that follow each other; each has its own line end, so a
  CRLF or a missing last newline is written out. The vectors of one fixture run
  in one process on one copy, so a vector's files are named after it and it
  must not count on what others leave. `"alone": true` gives it a copy to itself.
- **A request** has `op`, `params`, and `as`, a name in `callers.json` (the
  operator when absent), or `caller`, the caller itself (`null` sends none).
  `{"$answer": [0, "entry", "content_hash"]}` in `params` is that value from the
  result of request 0. `{"by_hand": {"<path>": <text>}}` in place of a request
  is somebody editing the file.
- **`expect`** is `{"result": <pattern>}`, or `{"refused": "<code>", "exit": <n>}`
  with, when the vector is about them, `retryable` and `mentions`: words the
  message must hold. Other wording is never compared.
- **`after`** maps each path the request may change to its whole text, to `null`
  (gone), to `{"$any_of": [<text>, ...]}` where the rule leaves a choice, or to
  `{"$changed": true}`. `creates` names the KB that gets one new entry file, whose
  spelling is the tool's own. **Every path not named must stay byte for byte as
  it was**, after every request, reads and refusals included. The one exception
  is a tool's own files under `.kb/`, outside `.kb/meta/`: a tool should leave
  none, and the vector with `"tool_files": true` grades that, so that no other
  fails for it.
- **`never`** lists text the raw answer must not hold. **`alike`** says the raw
  answer must equal an earlier one's but for the names in `but_for`.

### Patterns

An object lists the keys that must match and is silent about the rest, so
timings and a tool's own additions are never compared. A scalar must be equal
and of the same JSON kind (`1` is not `1.0`). A bare list is refused: it does
not say whether its order counts.

| Pattern | Holds when |
|---|---|
| `{"$exactly": v}` | the value is `v`, with no other key |
| `{"$ordered": [p, ...]}` | a list of these, in this order |
| `{"$unordered": [p, ...]}` | a list of these and no others, in any order |
| `{"$contains": [p, ...]}` | a list with at least these |
| `"$by": "id"` beside one of the three | the items are compared by that key alone (or list of keys) |
| `{"$decimal": "-3.20"}` | text that is this number; a JSON number fails |
| `{"$mentions": "quantifiable"}` | a text, or one text of a list, with this whole word |
| `{"$sha256_of": "<path>"}` | the hash of that file as it is after the request |
| `{"$one_of": [p, ...]}`, `{"$nonempty": true}`, `{"$absent": true}` | one of these holds; not empty; no such key |

### The matrix

`O4/matrix.json` has `rows`, one per operation, in place of `requests`: its
`params`, the `keys` a success has, and which callers of a readable KB are `ok`,
`forbidden` or `not_found`. `unreadable` and `missing` say the same for every
operation on the other two KBs. `{op}` and `{caller}` in a row's params and in
`files` give each write an entry of its own. For a caller who may not read a
KB, the runner also compares the raw answers for the unreadable and the missing
KB: they must be equal but for the name.
