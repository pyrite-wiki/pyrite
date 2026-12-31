# The KB format: `.kb/meta/`

A Pyrite KB is a folder of Markdown files with YAML frontmatter and an
optional `kb.yaml`. This page specifies the one part of the format that lives
beside the entries rather than in them: `.kb/meta/`, where a KB may keep
**meta** (who checked a claim and when, a task's status history, reviews) out
of the files people read and edit (ADR-0055). The rest of the format
(entries, ids, `kb.yaml`) is #2592's to write down here.

The invariant: **deleting `.kb/meta/` changes no content answer.** Content is
the file. Meta is about the content, and without its ledger it reads as
unknown, never as false.

## Opting in: `meta_fields`

Nothing changes for a KB until its own `kb.yaml` says so. A KB, or a type,
with no `meta_fields` is read, written and answered exactly as before, on
every surface, whatever `.kb/meta/` holds (ADR-0055 recorded decision 29).

```yaml
meta_fields: defaults          # every type: the merged defaults (optional)
types:
  source_note:
    meta_fields:               # this type: exactly this list
    - sources[].verified       # a key of every item of a list
    - sources[].verified_date
    - claims[].outcome
    - provenance.agent_confidence   # a key of a mapping
  task:
    meta_fields: defaults      # this type: the merged defaults
  person:
    meta_fields: []            # this type: nothing, whatever the top level says
```

- **A declaration** names a whole field (`revision_log`), a key of every item
  of a list (`claims[].outcome`, only from the list's split list, below) or a
  key of a mapping (`provenance.agent_confidence`). Nothing deeper. Write the
  list in block style.
- **`defaults`** is the merged defaults for the type, and every engine
  expands it to the same list, published as `defaults` in
  `conformance/meta-lists.json`. **Core's:** every type takes `created_at`,
  `updated_at`, `reviews` and `qa_assessments`; a `task` adds
  `status_change_log`, `agent_context`, `evidence` and `checkpoints`.
  `checkpoints`, `reviews` and `qa_assessments` are the three writer names
  (below). **No split sub-key is a default:** `sources[].verified`,
  `claims[].read` and the rest of the closed lists, and a field such as
  `revision_log`, are meta only where the KB author declares them in a list.
  **A plugin's** defaults come from the plugin
  (`get_meta_field_defaults()`), not from that file: an engine that loads the
  plugin takes them as well. The one in-tree plugin default, a backlog item's
  `reviews`, is already on every type's list. A type's own list replaces the
  defaults whole; `[]` takes the type out. `pyrite orient`, `kb_orient` and
  `pyrite index health` show the list in effect per type and the defaults it
  left out.
- **Never-meta keys** cannot be declared whole: `id`, `type`, `title`, `body`,
  `links`, `tags`, `date`, `status`, `summary`, `sources`, `claims`,
  `corrections`, `aliases`, `assignee`, `assigned_at`, `lifecycle`,
  `_schema_version`.
- **A key of a list's items** may be declared only if it is on that field's
  **closed split list**: `sources[]`: `verified`, `verified_date`,
  `verified_by`, `archive_url`, `confidence`; `claims[]`: `outcome`,
  `checked`, `read`, `found_by`, `verified_by`; every other list, never-meta
  or not (`links`, `steps`, your own): none, so `steps[].done` is refused
  (ADR-0055 3a.3). A plugin may define a split list for any list in its own
  types, never for one of core's; no plugin hook exists yet, so today no
  plugin list has one. Where a list has none, declare the whole field, or keep
  the key in the file. The item's hash leaves the split-list keys out, so what
  `kb.yaml` declares never makes a record stale. The lists are
  `conformance/meta-lists.json`.
- **Three names are reserved** for a mapping's sub-key: `source_key`, `restore`
  and `moved` (ADR-0055 3.2, rule 9). A record keeps a mapping's sub-keys
  beside its own keys, which have these names, so `review.moved` is refused and
  its value stays in the file. The names are exact (`Moved` is another key),
  and a field declared whole may have one. The list is `reserved_sub_keys` in
  `conformance/meta-lists.json`. If an earlier version moved such a value,
  `pyrite index health` names it and its record when the record shows it. For a
  mapping written in flow style (`review: {by: ana, ...}`) the record may not
  show it, so whoever declared one of these names before they were reserved
  checks the entry file's git history.
- A refused declaration is an error in `pyrite schema validate`
  (`schema_meta_fields`) and is ignored everywhere else. A writer name
  (`checkpoints`, `reviews`, `qa_assessments`) that the type also declares as
  a field of its own is refused as ambiguous.
- **A writer name never matches a frontmatter key** (ADR-0055 3.2, rule 7).
  It means only "this writer's output is records". A file's own `reviews:`
  key on an opted-in type is content: `move` leaves it, a bounded read shows
  it, and a rebuild never takes it as meta.

**One home per field per entry.** Declaring a field meta moves nothing: a
value the file carries is the value, in any spelling Pyrite reads as that
key. Only where the file has none is the ledger's value read.

**Starting from an existing KB.** Run `pyrite kb meta propose -k <kb>` (with
optional `--type <type>` and `--format json|text|yaml`) to walk the KB's entry
files without writing anything anywhere. It counts each observed key per type
and sorts it into `default` (on the type's merged default menu), `declared`
(already in `meta_fields`), `split` (on a field's closed split list,
commented out for the owner to decide), `refused` (never-meta or off a split
list, with the refusal text), and `undecided` (everything else, never proposed
by frequency alone). JSON is the default and includes the report, the snippet
and the command's `outcome`. Use `--format text` (or `rich`) for a readable
report. On success, `--format yaml` prints only the `types:` block, including
the commented choices. You can paste its `meta_fields` lists into `kb.yaml`
without introducing `pyrite schema validate` findings. A refusal exits with
code 1 and uses the selected format's standard error output. An explicit
`--format` overrides `PYRITE_FORMAT`.

## Layout

```
my-kb/
  kb.yaml
  notes/river-survey.md
  .kb/
    meta/
      river-survey.jsonl        # one append-only ledger per entry
```

One [JSON Lines](https://jsonlines.org/) file per entry, UTF-8, one record per
line, appended to and never rewritten.

### The ledger's name

| Entry id | Ledger name |
|---|---|
| `river-survey` | `river-survey.jsonl` |
| `notes/intro` | `notes%2Fintro.jsonl` |
| `100%` | `100%25.jsonl` |

- `%` is written `%25`, then `/` is written `%2F`; nothing else is escaped.
  Then `.jsonl` is added.
- That direct form is used when the id is at most 180 bytes of UTF-8 and the
  name at most 240 bytes. Otherwise, and always when the direct form would end
  in `--h` and 32 hex digits **in either case** (`report--h0123…ABCDEF` takes
  the hashed form too: on a case-insensitive disk upper- and lower-case hex
  are one name), the name is `<prefix>--h<hash>.jsonl`: `<hash>` is written
  as 32 lowercase hex digits, the 128-bit FNV-1a hash of the id's UTF-8
  bytes (offset basis `0x6c62272e07bb014262b821756295c58d`, prime
  `0x0000000001000000000000000000013b`), and `<prefix>` is the id's first 96
  characters with `/` made `-`, every character outside `A-Z a-z 0-9 . _ -`
  dropped, trailing `-` and `.` stripped, and `entry` if nothing is left.
- A reader decodes only `%25` and `%2F`. A name with any other `%` sequence
  (`%2f` included), or not ending in `.jsonl`, is not a ledger name: it is
  reported and not read.
- **Ids that differ only in case.** Two live entries whose ledger names are
  equal after Unicode case folding share no ledger: on a case-insensitive
  disk they would be one file. This is decided from the **live ids**, never
  from the names a directory listing shows (a case-insensitive disk lists one
  name for the pair). Records in such a ledger attach to neither,
  `pyrite index health` reports the pair, and a writer refuses to record for
  either.

The vectors are `conformance/meta/filename/`.

### A record

```json
{"id": "r-0002", "ts": "2026-02-01T09:05:00Z", "author": "checker",
 "kind": "verification", "target": "field:sources", "note": "the report resolves",
 "source_ref": "https://example.org/report",
 "value_hash": "sha256:9d0a1d15...",
 "data": {"source_key": "sources", "source_index": 0, "verified": true,
          "verified_date": "2026-02-01"}}
```

- **Required:** `id`, `ts`, `author`, `kind`, `target` (`entry`, or
  `field:<name>`), `note`. A line that is not a JSON object with all six is
  skipped and reported, never an error for the entry. Optional: `quote`,
  `value_hash`, `anchored_excerpt`, `source_ref`, `scope`, `verdict`,
  `resolved`, `supersedes`, `data`.
- **`value_hash`** is `sha256:` and the hex SHA-256 of the checked value's
  RFC 8785 (JCS) canonical JSON, the value read as YAML 1.2 core values with
  every key on the field's closed split list left out, declared or not, so
  editing `kb.yaml` never makes a record stale. About the whole entry, the
  value is `{"body": <body, stripped>, "fields": <the never-meta keys less
  status, assignee, assigned_at, lifecycle and _schema_version>}`. The vectors
  are `conformance/meta/hash/`.
- **The record key** of an item of a list: `data.source_key` (the field) and
  `source_ref` (a source's `url`, else its `title`) or `data.item_id` (the
  item's `id:`). `data.source_index` only orders; it is never the key.
- A record that makes up a whole field is history: `target: entry`, the
  field in `data.source_key`, its value in `data.value` (never flat in
  `data`), no hash (ADR-0055 3.2, "Whole-field records"). **A list is one
  record per item**: each record's `data.value` is the next item of the
  rebuilt list (a task's `status_change_log`, one record per transition).
  **A value that is not a list** (a string, a number, a mapping) is one record
  with `data.shape: "value"`: `data.value` is the field's whole value,
  replacing what earlier lines rebuilt. A writer never puts a list under
  `shape: "value"`.
- **A value in `data` keeps its YAML number kind** (ADR-0055 3.2, rule 5): a
  float is written with a fraction or an exponent (`1.0`), an integer without
  one (`2`), and a numeric-looking string stays a string (`"1.0"`). The record
  is plain JSON, not JCS; only `value_hash` is JCS, so `1` and `1.0` hash
  alike.
- **A reader ignores every `data` key it does not know.** `data.restore`
  (optional) is `pyrite kb meta move`'s note of the exact lines it took out
  of the file and the key they stood before, so `inline` can put them back
  byte for byte. It is a writer's hint with no meaning to a reader, and a
  writer that does not follow it writes the same value. In a mapping's or an
  item's record it is a list, and an item is a hint only if its `key` and its
  `text` are both text. When Pyrite restates a record it keeps the hints of the
  sub-keys the new record gives, and copies a `restore` that holds anything
  else as it stands. What a restated record leaves out is still in the record
  its `supersedes` names: a ledger is only appended to.
- **`data.moved: true` marks a moved record** (ADR-0055 3.2, rule 8). It
  carries values the file held; its `ts` and `author` say when and by what
  they were moved, not when or by whom the value was checked, so no tool
  counts it as a check made then. It rebuilds like any other record. A
  conversion by any tool writes the same marker on every record that holds a
  file's values. A restated record carries it if and only if the record it
  restates is a moved one: a real check never gains it. **A moved record
  written before the marker existed** has `author` `pyrite kb meta` and kind
  `verification`, or kind `work_log` with no `verdict`; do not count it
  either. Its `note` does not decide.

### Rebuilding meta

Pyrite reads the ledger in line order (a line repeated by a merge counts once)
and only the records after the last `work_log` record with
`verdict: "deleted"`, so an id created again does not inherit its
predecessor's records.

- A record **attaches** to the one item whose field, key and current hash all
  equal its own; a later line wins for the same sub-key.
- **Stale:** the key matches and the hash does not (the item was edited).
  **Orphaned:** no item has the key. **Duplicates:** two items with equal key
  and hash; the record attaches to neither. Each is kept, reported by
  `pyrite index health`, and never shown as current.
- A record about a field (`target: field:<name>`) is current when its hash
  is the field's, stale when it is not, and history when it has none.
- A record about the entry is current or stale only when it judges the
  content: `review`, `verification` or `challenge`. Any other kind
  (`work_log`, `pass_log`, `comment`, `sweep`, `absorption`) records what
  happened and is history, whatever hash it carries.
- A record anchored to a block (`block:^<id>`), a heading (`heading:<slug>`)
  or a `quote` is history, whatever its kind or hash: this version defines no
  hash for those values, and the entry's content hash is not theirs.
- A declared split sub-key with no value anywhere is **unknown**: never
  `false`, never `"unverified"`.
- **The file wins, null included.** A sub-key the file writes as null
  (`verified: ~`) is the file's own value: not verified, or cleared. It is
  not unknown. A record attached to that item does not supply that sub-key:
  its value there is not taken, and the path is listed under `both` (the
  record still gives the item's other sub-keys). The record is listed under
  `records` as `history`, with the paths the file overrides as `overridden`.
- **Inlined.** A record named in `data.inlined` by a later `work_log` record
  with `verdict: "inlined"` was written back into the file by `pyrite kb meta
  inline`: it is history (`inlined_by` names the inline record), gives no
  value and attaches to nothing. `data.inlined` holds plain record ids; an
  entry of any other shape is ignored. A partial inline names the whole
  record and restates the sub-keys it left (next rule).
- **Superseded.** A record named by a later record's `supersedes` is a
  corrected record (3.2): history (`superseded_by`), gives no value, and is
  **never stale**, though its `value_hash` no longer matches.
- **The file wins over a whole field too.** A whole-field record whose field
  the file carries is history with `overridden`, the field under `both`.

The vectors are `conformance/meta/parse/` and `conformance/meta/rebuild/`.
Pyrite returns the result under `kb_meta` on every single-entry read
([JSON contracts](json-contracts.md#declared-meta-read-from-kbmeta-kb_meta)).

### `meta_format_version`

A top-level integer in `kb.yaml`, separate from `version:`; absent means 1,
the only version there is. For any other value (`2`, or `"1"`, `1.0`,
`true`), Pyrite reads content as usual, reads and writes no meta, and
`pyrite index health` reports it. Content is never refused because of meta.

## Absent is normal

With `.kb/meta/` missing (deleted, or never cloned because `.gitignore` lists
it), every command works with no error and no warning, and every content
answer is the same. Meta reads as unknown.

## Git: one line, the owner's choice

Pyrite has no setting for whether meta is versioned; the KB owner's git files
decide. Either keep the ledgers in history, and let parallel appends merge:

```
# .gitattributes
.kb/meta/*.jsonl merge=union
```

or keep them local to each clone:

```
# .gitignore
.kb/meta/
```

Opening, reading or indexing a KB writes nothing under `.kb/meta/` and leaves
`git status` clean. Only the two commands below write there, and only when
run; every write is an append through one function
(`pyrite/storage/meta_append.py`), whole lines, under a lock, flushed to disk.

## Moving meta out of the files, and back

A KB that already keeps declared meta in its entry files can move it into
`.kb/meta/`, and back, with two explicit commands. Nothing moves on its own:
no upgrade, sync or other command converts a file.

```bash
pyrite kb meta move -k my-kb --dry-run    # what would move, per field; writes nothing
pyrite kb meta move -k my-kb              # move it: one commit
pyrite kb meta inline -k my-kb --dry-run  # the way back
pyrite kb meta inline -k my-kb
```

- **Only what is declared.** `move` moves the fields `meta_fields` declares
  whole, and the declared sub-keys of items (only ever from the field's
  closed split list) and mappings. A KB that declares none is
  refused, naming `meta_fields: defaults`. `--type` and `--field` narrow a
  run.
- **What stays in the file**, reported with its reason: `created_at` and
  `updated_at` (kept, ADR-0055 decision 14); a value the file writes as
  null (kept, `explicit_null`: the file's own statement, never moved as a
  value); an empty list (kept, `empty_list`: it has no items to record); an
  item with no key (`no_key`;
  give it a `url`, `title` or `id:`); two items equal in key and hash
  (`duplicate`); a value the ledger already gives otherwise (`both`; a value
  it gives equal only leaves the file, with no new record); a value with no
  canonical JSON (`unhashable`); a value written under another spelling,
  `metadata.<field>` or an alias (`spelled_otherwise`); a field the file
  spells twice, at its own name and under `metadata:` (`spelled_twice`:
  neither spelling moves, the file's other fields do; `pyrite qa fix
  --fix-rule field_spelled_twice` merges an equal pair, a pair that disagrees
  is a hand fix); every key of a mapping (`empties_mapping`). A writer name
  (`reviews`) is never a file key, so a `reviews:` the file carries stays
  without a report.
- **The records.** A field declared whole becomes `work_log` records about
  the entry: one per item of a list, in order (a task's `status_change_log`
  gets one per transition), or one record with `data.shape: "value"` for a
  value that is not a list. An item's moved sub-keys become one
  `verification` record keyed as above, with the item's hash as the file now
  holds it. A mapping's become one record with the mapping's hash. Each of
  these carries `data.moved: true` (above): none is a check. A
  mapping's hash covers every key, so a later move of another sub-key
  changes it: that move first appends each record that still gives the
  mapping's values again under the new hash, its `supersedes` naming the old
  one (which then reads as history), so no earlier move goes stale. (An
  item's hash leaves its split list out, so no move changes it.) Only records
  that give a declared sub-key are restated: a record about the whole
  mapping reads as stale after such a move; a writer of those (#2570, #2591)
  restates them the same way.
- **`inline`** writes back only what a read gives as current. Stale and
  orphaned records stay in the ledger and are reported. A sub-key the file
  carries, an explicit null included, is kept (the file wins) and reported
  under `both`. A value an earlier version moved under a name that is reserved
  now is not written back; it is reported (`reserved_name`) with its record
  when the record shows it ("Three names are reserved", above). One `work_log` record with `verdict: "inlined"` then names
  the records written back, so they read as history and the next `move`
  starts clean. When `--field` writes back only some of a record's
  sub-keys, the inline record still names the whole record, and the
  sub-keys it left are restated in a new record whose `supersedes` names it,
  so they still read; every record still giving a mapping's values is
  restated under the mapping's new hash, as `move` does.
- **One commit per run.** A run refuses, naming them, when a file it would
  rewrite (an entry or a ledger) has uncommitted changes, then commits
  exactly the files it wrote. A ledger git ignores (the `.gitignore` line
  above) is written and left out of the commit, and named under
  `not_committed`. What git would refuse up front (a merge or rebase in
  progress, a path git cannot commit) refuses the run before it writes; a
  commit that fails after the writes (no signing key, a held index lock)
  stops the run as below.
  `--no-commit` writes them and leaves the commit to you; outside git it is
  required.
- **A run that stops partway** (a full disk, a file edited after the plan)
  names every file it wrote. Commit them and run the same command again: it
  finishes what is left. `move` appends before it rewrites the file, and
  `inline` rewrites the file before it appends, so a value is never in
  neither place: the re-run takes a value the ledger already gives out of
  the file (`move`), or names the records whose values are already back and
  restates what they still give (`inline`, a partial one included). Or restore them with git to undo (a ledger git
  ignores cannot be restored this way, but the re-run still finishes).
- **Round trip.** `move` then `inline`, with no edit between, gives the entry
  files back byte for byte (comments and quoting included). The exceptions:
  the ledgers keep the records (history now) and the inline record, which is
  the append-only rule; a value that was edited, or whose `data.restore` no
  longer fits, is written by a value-level edit at the end of its mapping,
  and a YAML date or timestamp then comes back as its ISO string; a value
  `move` skipped never left.

The vectors are `conformance/meta/convert/` and `conformance/meta/inline/`.
The report is the [KB meta conversion
answer](json-contracts.md#kb-meta-conversion-answer).
