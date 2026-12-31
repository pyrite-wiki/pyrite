# The conformance adapter

The runner (`run.py`) drives a tool through an **adapter**, an executable that
answers each call with one JSON document on stdout. L0 reads a KB. L0+ adds
the pin case on a separate copy until the L2 write table lands (#2581,
ADR-0055 decision 8.4). An L0 adapter needs only the three read calls.

```
python3 conformance/run.py --adapter <executable> --level L0 [--fixture NAME]
python3 conformance/run.py --adapter <executable> --level L0+ [--fixture NAME]
```

The operation levels need one more call and none of these: `request`, below.

`--adapter` is split like a shell command line, so `--adapter "python3 my_adapter.py"`
works. The runner needs Python 3.11+ and its standard library only.

## How it is called

For each fixture the runner copies `fixtures/<name>/` to a temporary directory,
runs `git init` there and commits the files, and calls the adapter with that
directory as `<kb-dir>`. L0 does this twice, as given and with `.kb/meta/`
deleted. The second pass's answers must equal the first's, answer against
answer (`<fixture>/meta-deleted`): a known gap in an aspect excuses that aspect
against the manifest, never a difference between the passes. The one aspect
left out of that comparison is `meta` (below), declared meta read from
`.kb/meta/`, which each pass's manifest grades on its own. Each call is

| Call | Prints |
|---|---|
| `<adapter> list <kb-dir>` | `{"paths": ["notes/a.md", ...]}`: every entry file the tool finds, KB-relative, `/`-separated |
| `<adapter> read <kb-dir> <path>` | the tool's reading of one entry file (below), or `{"refuse": "<reason>"}` |
| `<adapter> declarations <kb-dir>` | `{"declarations": [{"scope", "declaration", "answer"}, ...]}` (below) |
| `<adapter> pin <kb-dir>` (L0+ only) | A mapping of refused paths to `{"refuse": "<reason>"}` on a fresh third copy (below) |

- **Exit status.** 0 with a JSON object on stdout is an answer, including a
  refusal. Any other exit is an adapter failure: every case that needed the
  answer fails. Each call has 120 seconds.
- **Environment.** The runner sets `CONFORMANCE_SCRATCH`, a directory outside
  the KB that lasts for one pass over one fixture, where an adapter may keep
  state (a registry, an index). It also sets `CONFORMANCE_FIXTURE` to the
  fixture's name, for the stub; a real adapter must not use it to answer.
- **Read calls** leave `<kb-dir>` as they found it (ADR-0055 6.3, checked at L1).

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
  Leave out only keys your tool fills in when the file has none (a default
  `type`, an id, an index time); keep any other key your read has, wherever
  it came from, so the `meta-deleted` pass below can see it. That includes a
  key your tool marks as its own reading rather than the file's (Pyrite's
  `derived`): a key read from `.kb/meta/` is marked that way too, so leaving
  the marked keys out would hide the leak the pass exists to catch. A key you
  keep that the file does not hold fails `frontmatter`; that failure is your
  tool's gap to list, not the adapter's to repair.
- `body`: the text after the newline that ends the closing `---` line, with
  every whitespace character removed from its start and its end and none
  from inside it. Whitespace here is a fixed set, wider than ASCII's: U+0009
  to U+000D (tab, line feed, vertical tab, form feed, carriage return),
  U+001C to U+001F, U+0020 (space), U+0085, U+00A0 (no-break space), U+1680,
  U+2000 to U+200A, U+2028, U+2029, U+202F, U+205F and U+3000. A zero-width
  space (U+200B) and a byte order mark (U+FEFF) are not whitespace and stay.
  An adapter may answer `"body_sha256"` (lowercase hex SHA-256 of the body's
  UTF-8 bytes) instead.
- `links`: every link the entry makes. `via: "links"` is an item of the
  `links:` key (`relation` as written, `kb` when it names one); `via: "body"`
  is a body wikilink `[[id]]` or `[[kb:id]]` (`relation` null). `kb` is null
  for a link inside the same KB. Links compare as a set: order and repeats do
  not count.
- `meta` (optional): the entry's declared meta rebuilt from `.kb/meta/`
  (ADR-0055 3.2, 3a.4), for a type the KB opts in. Leave it out for a type
  that has not opted in. Its shape is a `meta/rebuild/` vector's `expected`:

  ```json
  {"meta": {
    "fields": {"sources": [{"verified": true, "verified_date": "2026-04-11"}, {}]},
    "unknown": ["sources[1].verified", "sources[1].verified_date"],
    "current": [], "history": [], "stale": [], "orphaned": ["s-0002"],
    "duplicates": [], "both": []
  }}
  ```

  `fields` holds only values read from the ledger, never the file's (an item
  of a list field at its position, `{}` where nothing attached); `unknown`
  names each declared split sub-key no one has a value for; the other keys
  list record `id`s (`both`: paths). `duplicates` is a flat list of the ids of
  the records that attach to neither of two items equal in key and hash, never
  groups: a tool that finds them in groups (Pyrite does) flattens them. The
  runner grades `meta` where the manifest has one, `fields` exactly and the lists as sets. It is the one
  aspect allowed to differ between the passes: in the `meta-deleted` pass it
  is graded against the manifest's `meta_deleted` (case
  `<fixture>/meta-deleted/<path>:meta`), never against the first answer.
- `{"refuse": "<reason>"}`: the tool will not read this file (a construct it
  does not support). The manifest says whether a refusal is expected, allowed
  (`"may_refuse": true`) or a failure.

### `meta/rebuild/` vectors are read through `read`

The runner also grades each `meta/rebuild/` vector by value (ADR-0055 3a.9,
#2652), through the interface above and nothing more. For each vector it builds
a one-entry KB in a temporary directory (`entries/<id>.md` holding the
vector's `entry`; a `kb.yaml` declaring the vector's `declared` list for the
entry's type; the vector's `ledger`, when it has one, under `.kb/meta/`),
runs `git init` there, and calls `read` on the entry. The answer's `meta` must
equal the vector's `expected`: `fields` and `unknown` as in a fixture's `meta`,
every list as a set. The case is `rebuild/<vector>:meta`; a tool that does not
pass one yet lists it in its known-gaps file, beside an issue. The vector's
shape is a separate case, `rebuild/<vector>`, which no line excuses. The
`CONFORMANCE_FIXTURE` an adapter must not use is `rebuild/<vector>` on these
calls. Values are graded on a full run, not with `--fixture`.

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
- `answer`: your tool's own answer: `"accepted"`, or `{"refused": "<reason
  class>"}`. Ask the tool's check; do not answer for it. The runner compares
  accepted against refused; the reason class is reported, not graded. Classes
  the runner itself uses: `never_meta`, `not_on_split_list`, `indexed_path`,
  `needs_brackets`, `not_a_declaration` (`steps[]`, `review.agent.note`,
  `metadata`: not a field, `field[].key` or `field.key`), `unparsable`.
  Pyrite's adapter answers from `pyrite schema validate` and reports Pyrite's
  message as the class.

The adapter reports every declaration the file makes, so a manifest whose JSON
copy has drifted from its `kb.yaml` fails `<fixture>/declarations`.

### `defaults`: what `meta_fields: defaults` expands to

When a fixture's manifest has `defaults_types`, the answer also carries
`defaults`, an object from each of those types to the list of names `defaults`
takes for it in your tool, as your tool expands it (not read from
`meta-lists.json`):

```json
{"declarations": [...], "defaults": {"person": ["created_at", "qa_assessments", "reviews", "updated_at"]}}
```

The runner compares each list, as a set, with `meta-lists.json`'s `defaults`
(ADR-0055 3a.1): `every_type`, plus the type's own entry in `types`. Core's
expansion has no split sub-key (`sources[].verified`, `claims[].read`) and no
field such as `revision_log`; a tool that expands further fails
`<fixture>/defaults:<type>`, as does one that expands to less. A plugin's
defaults come from the plugin, not from that file, so a fixture names no
plugin type. The fixture uses the per-type spelling (`types.<name>.meta_fields:
defaults`); the top-level `meta_fields: defaults` is not covered yet (#2641), so
do not assume a fixture can use it. `writer_names` in the file is read by the
runner: it must be a list that some default list carries, and an answer that
drops one is reported by name. A tool that does not yet expand as published lists
`<fixture>/defaults:<type>` in its known-gaps file, beside an open issue.

## `pin` (L0+)

Run `<adapter> pin <kb-dir>` once for the whole KB. For each listed entry
with frontmatter and no `id` key, insert the exact string its `read` just
returned as `id`. Add one last line before the closing `---`, with the
preceding line's ending. Use a plain scalar for `[A-Za-z][A-Za-z0-9._-]*`
except for YAML 1.1 words (`y`, `n`, `yes`, `no`, `on`, `off`, `true`, `false`,
`null`, in any case). Otherwise single-quote it, doubling embedded quotes.
For example, `2026.md` gains `id: '2026'`. Keep all other bytes. A collision
requires an operator's choice. Never append a numeric suffix.

Print an object keyed by refused paths only, or `{}` if none. Leave each
refused file untouched. An empty `id:` stays empty and a file without
frontmatter stays without it. The hand-written case expects

```json
{
  "empty-id.md": {"refuse": "empty_id"},
  "no-frontmatter.md": {"refuse": "no_frontmatter"}
}
```

The runner adds the inputs in `expected/<fixture>/pin/refusals.json` to the
pin copy before the first read. It checks each reason and every file's bytes,
including unlisted paths and `.kb/`. It calls `list`, `read` and `declarations`
again using the same scratch directory, so refresh any cached listing or
index. Every answer must agree, including links and declared meta. Only the
new `frontmatter.id` may differ, and it must equal the pre-pin `id`.

The `<fixture>/pin/<path>:line` case checks the tool's own pre-pin id.
`:value` separately compares the file to the byte golden under
`expected/<fixture>/pin/`. Only `:value` can be a known pin gap. For example,
Pyrite currently reads `notes/untitled-idea.md` as `an-untitled-idea`. It
must pin that id even while the format expects `'notes/untitled-idea'`.
L0 skips pin cases and their gap lines.

## `request` (L2, Q, O3, O4)

```
<adapter> request <kbs-dir>
```

`<kbs-dir>` holds one folder per KB, each with a `kb.yaml`; a KB is named by its
folder. The adapter reads one JSON request per line on stdin and writes one JSON
answer per line on stdout, in order, flushed after each, until stdin ends. All
requests of a run go to one engine, so each sees the writes before it.

```json
{"op": "entry.get", "params": {"kb": "notes", "id": "one"}, "caller": {"acting": null, "reach": "local", "grants": null}}
{"ok": true, "exit": 0, "result": {"entry": {"id": "one"}}}
{"ok": false, "exit": 1, "error": "KB not found: nowhere", "error_code": "KB_NOT_FOUND", "retryable": false}
```

- **`caller`** is who asks, already resolved (ADR-0059): `acting` (a name or
  null), `reach` (`local` or `network`) and `grants`, the verbs held on each KB
  out of `read`, `write`, `claim`, `meta-append` and `admin`. `null` grants are
  the operator: every verb on every KB. A request with no caller is refused.
- **`exit`** is what a command line would end with (ADR-0046): 0 answered, 2 the
  request itself is wrong (`INVALID_PARAMETER`), 1 every other refusal and a
  fault of the tool's own. A refusal has `error`, `error_code` and `retryable`
  and may have more; it has no `result`.
- **The envelope is closed.** `op`, `params` and `caller` are all a request has;
  any other key is a wrong request, as an unknown parameter is, and so is a line
  that is no JSON object in UTF-8. `NaN` and `Infinity` are not JSON, on the way
  in or out. Either way there is one answer for the line, and the next is read.
- **Not supported.** An engine that lacks an operation, a protocol or an option
  answers `error_code` `ENGINE_UNSUPPORTED`; an adapter may answer
  `{"unsupported": "<reason>"}` for it. An adapter with no `request` at all
  exits 64. The case is then `UNSUP`, a gap. Checks of the request and the
  caller come first: an engine may not answer "not supported" about a KB the
  caller cannot read. A request answered so must have changed nothing.
- **The files.** The runner reads every file under `<kbs-dir>` before and after
  each request, `.git` apart. A tool keeps its own state under
  `CONFORMANCE_SCRATCH`, and locks and temporary files out of the KB's tree
  (ADR-0055 decision 3.8).
- **A process that ends, or gives no answer in 60 seconds,** fails the case that
  asked. The rest go on with a new process on a fresh copy.

The operations, their params and their results are Pyrite's engine contract,
version 0 and experimental (`pyrite/engine/contract.py`). `adapters/engine` is
the adapter for any engine behind it: `--engine native` or `--engine fes`, or
`PYRITE_ENGINE`. A known-gaps file is named by the last word of `--adapter`, so
name the engine there to have its own list read.

## What the runner checks on its own

- `<fixture>/manifest`: every declaration a manifest marks `accepted` keeps to
  `meta-lists.json` (never-meta keys whole, sub-keys off a field's split list,
  an index or a missing `[]` are refused). A known-gaps line cannot excuse it.
- `hash/<vector>`: each `meta/hash/` vector's `jcs` is the RFC 8785 form of
  its `json`, and its `value_hash` is `sha256:` over those bytes. The YAML side
  of a vector (`input.yaml` to `json`) is for a tool's own tests: the runner
  parses no YAML. A file there that is not a vector fails as its own case;
  `README.md` gives the vector format. No known-gaps line excuses a `hash/`
  case.

## Known gaps

`known-gaps/<adapter file name>.txt` (or `--known-gaps FILE`) lists the cases a
tool does not pass yet, one `<case>  #<issue>` per line. A listed case that
fails is reported `GAP`; a listed case that passes, or no longer exists, fails
the run, so the list only shrinks (ADR-0055 8.5).

## Writing an adapter

Read the files with your tool, not with the manifests. `adapters/pyrite` wraps
Pyrite's CLI; `adapters/stub` answers from the manifests and exists to show the
runner needs nothing else.
