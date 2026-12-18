# The conformance adapter

The runner (`run.py`) never reads a KB itself. It drives a tool through an
**adapter**: an executable that answers questions about a KB directory with one
JSON document on stdout. This page is the whole interface at level L0
(ADR-0055 decision 8.4). `open` and `apply` join at L1 and L2 (#2580, #2581).

```
python3 conformance/run.py --adapter <executable> --level L0 [--fixture NAME]
```

`--adapter` is split like a shell command line, so `--adapter "python3 my_adapter.py"`
works. The runner needs Python 3.11+ and its standard library only.

## How it is called

For each fixture the runner copies `fixtures/<name>/` to a temporary directory,
runs `git init` there and commits the files, and calls the adapter with that
directory as `<kb-dir>`. It does this twice: as given, and with `.kb/meta/`
deleted. Each call is

| Call | Prints |
|---|---|
| `<adapter> list <kb-dir>` | `{"paths": ["notes/a.md", ...]}`: every entry file the tool finds, KB-relative, `/`-separated |
| `<adapter> read <kb-dir> <path>` | the tool's reading of one entry file (below), or `{"refuse": "<reason>"}` |
| `<adapter> declarations <kb-dir>` | `{"declarations": [{"scope", "declaration", "answer"}, ...]}` (below) |

- **Exit status.** 0 with a JSON object on stdout is an answer, including a
  refusal. Any other exit is an adapter failure: every case that needed the
  answer fails. Each call has 120 seconds.
- **Environment.** The runner sets `CONFORMANCE_SCRATCH`, a directory outside
  the KB that lasts for one pass over one fixture, where an adapter may keep
  state (a registry, an index). It also sets `CONFORMANCE_FIXTURE` to the
  fixture's name, for the stub; a real adapter must not use it to answer.
- **Opening is not writing.** An adapter leaves `<kb-dir>` as it found it
  (ADR-0055 6.3; checked at L1).

## `read`

```json
{
  "id": "river-survey",
  "type": "source_note",
  "frontmatter": {"id": "river-survey", "type": "source_note", "title": "River survey"},
  "body": "The river rose in March, as [[ada-example]] recorded.",
  "links": [
    {"via": "links", "target": "ada-example", "kb": null, "relation": "authored_by"},
    {"via": "body", "target": "ada-example", "kb": null, "relation": null}
  ]
}
```

- `id`: the entry's id (ADR-0055 decision 4). A file with no `id:` has its
  path, without `.md`, as its id.
- `type`: the `type:` as written; `note` when the file has none (5.2).
- `frontmatter`: the mapping as written, as JSON, read as YAML 1.2 (decision 2):
  a plain scalar in date form is the string `YYYY-MM-DD`, `012` is `12`, `yes`
  is the string `"yes"`. Only what the file says: no defaults, no index times.
  `1`, `1.0` and `true` are three different answers.
- `body`: the text after the closing `---` line, with leading and trailing
  whitespace removed (the rule of `pyrite/utils/frontmatter.py`, which the
  spec page restates). An adapter may answer `"body_sha256"` (lowercase hex
  SHA-256 of the body's UTF-8 bytes) instead.
- `links`: every link the entry makes. `via: "links"` is an item of the
  `links:` key (`relation` as written, `kb` when it names one); `via: "body"`
  is a body wikilink `[[id]]` or `[[kb:id]]` (`relation` null). `kb` is null
  for a link inside the same KB. Links compare as a set: order and repeats do
  not count.
- `{"refuse": "<reason>"}`: the tool will not read this file (a construct it
  does not support). The manifest says whether a refusal is expected, allowed
  (`"may_refuse": true`) or a failure.

## `declarations`

Each `meta_fields` declaration in the KB's `kb.yaml` (ADR-0055 3a.1), and the
tool's answer to it:

```json
{"declarations": [
  {"scope": "types.source_note", "declaration": "sources[].verified", "answer": "accepted"},
  {"scope": "kb", "declaration": "status", "answer": {"refused": "never_meta"}}
]}
```

- `scope`: `kb` for the top-level `meta_fields`, `types.<type>` for a type's.
- `declaration`: the path as written (`defaults` for the keyword).
- `answer`: `"accepted"`, or `{"refused": "<reason class>"}`. The runner
  compares accepted against refused; the reason class is reported, not
  graded. Classes the runner itself uses: `never_meta`, `not_on_split_list`,
  `indexed_path`, `needs_brackets`, `unparsable`.

The adapter reports every declaration the file makes, so a manifest whose JSON
copy has drifted from its `kb.yaml` fails `<fixture>/declarations`.

## What the runner checks on its own

- `<fixture>/manifest`: every declaration a manifest marks `accepted` keeps to
  `meta-lists.json` (never-meta keys whole, sub-keys off a field's split list,
  an index or a missing `[]` are refused). A known-gaps line cannot excuse it.
- `hash/<vector>`: each `meta/hash/` vector's `jcs` is the RFC 8785 form of
  its `json`, and its `value_hash` is `sha256:` over those bytes. The YAML side
  of a vector (`input.yaml` to `json`) is for a tool's own tests: the runner
  parses no YAML.

## Known gaps

`known-gaps/<adapter file name>.txt` (or `--known-gaps FILE`) lists the cases a
tool does not pass yet, one `<case>  #<issue>` per line. A listed case that
fails is reported `GAP`; a listed case that passes, or no longer exists, fails
the run, so the list only shrinks (ADR-0055 8.5).

## Writing an adapter

Read the files with your tool, not with the manifests. `adapters/pyrite` wraps
Pyrite's CLI; `adapters/stub` answers from the manifests and exists to show the
runner needs nothing else.
