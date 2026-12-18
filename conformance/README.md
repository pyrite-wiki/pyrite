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
| `expected/<name>/read.json` | per entry file: `path`, `id`, `type`, `frontmatter` (as written, YAML 1.2), `body_sha256`, `links`, or `refuse`; `not_entries` lists the files that are not entries |
| `expected/<name>/declarations.json` | the `meta_fields` declarations the fixture's `kb.yaml` makes, each `accepted` or `{"refused": "<reason class>"}` |
| `meta/hash/` | `value_hash` vectors: a YAML value, its JSON, its JCS bytes and its hash, or the reason it cannot be hashed |
| `adapters/` | `pyrite` (Pyrite's CLI) and `stub` (answers from the manifests) |
| `known-gaps/<adapter>.txt` | cases an adapter does not pass yet, each beside an open issue; shrink-only |

Fixtures: `hand-written` (no `kb.yaml`, made in an editor, one file with no
`id:`, a README and a template that are not entries) and `typed` (declared
types, `links:`, `sources:`, `claims:`, a `meta_fields` declaration with
sub-keys on the split lists, and a `.kb/meta/` ledger beside the entries). No
fixture contains real names or real reporting.

**The expected files are protected goldens** (`tests/pins_surface.py`, kind
`goldens`). A manifest changes only with a change to the format, in the same
pull request (ADR-0055 8.8; CONTRIBUTING, "Regenerating goldens").
