# KB format conformance suite

Fixture KBs, their expected readings as JSON, and a stdlib-only runner that
compares any tool's answers with them (ADR-0055 decision 8). It imports
nothing from Pyrite, so this directory can be copied out and run on its own.

```
python3 conformance/run.py --adapter conformance/adapters/pyrite --level L0
python3 conformance/run.py --adapter conformance/adapters/stub --level L0
```

| Path | What it is |
|---|---|
| `run.py` | the runner (L0 today; L1–L3 are #2580–#2582) |
| `ADAPTER.md` | the adapter interface |
| `meta-lists.json` | the never-meta keys and the closed split lists (ADR-0055 3a.2, 3a.3): the one machine-readable copy |
| `fixtures/<name>/` | a small synthetic KB, as files on disk |
| `expected/<name>/read.json` | per entry file: `path`, `id`, `type`, `frontmatter` (as written, YAML 1.2), `body_sha256`, `links`, or `refuse`; `not_entries` lists files in the fixture that are not entries (a tool that lists one fails `<name>/list`; one the fixture lacks fails `<name>/manifest`) |
| `expected/<name>/declarations.json` | the `meta_fields` declarations the fixture's `kb.yaml` makes, each `accepted` or `{"refused": "<reason class>"}` |
| `meta/hash/` | `value_hash` vectors, one file per vector (below): the one copy every tool's tests read (ADR-0055 8.7) |
| `adapters/` | `pyrite` (Pyrite's CLI) and `stub` (answers from the manifests) |
| `known-gaps/<adapter>.txt` | cases an adapter does not pass yet, each beside an open issue; shrink-only. `<name>/manifest`, `<name>/meta-deleted` and `hash/` cases cannot be listed: a line for one excuses nothing |

Fixtures: `hand-written` (no `kb.yaml`, made in an editor, one file with no
`id:`, a README and a template that are not entries) and `typed` (declared
types, `links:`, `sources:`, `claims:`, a `meta_fields` declaration with
sub-keys on the split lists, and a `.kb/meta/` ledger beside the entries). No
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
