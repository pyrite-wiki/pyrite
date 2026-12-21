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
  of a list (`claims[].outcome`) or a key of a mapping
  (`provenance.agent_confidence`). Nothing deeper. Write the list in block
  style.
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
  `_schema_version`. A sub-key of one may be declared only if it is on that
  field's **closed split list**: `sources[]`: `verified`, `verified_date`,
  `verified_by`, `archive_url`, `confidence`; `claims[]`: `outcome`,
  `checked`, `read`, `found_by`, `verified_by`; every other never-meta field:
  none. The lists are `conformance/meta-lists.json`.
- A refused declaration is an error in `pyrite schema validate`
  (`schema_meta_fields`) and is ignored everywhere else. A writer name
  (`checkpoints`, `reviews`, `qa_assessments`) that the type also declares as
  a field of its own is refused as ambiguous.

**One home per field per entry.** Declaring a field meta moves nothing: a
value the file carries is the value, in any spelling Pyrite reads as that
key. Only where the file has none is the ledger's value read.

**Starting from an existing KB.** Run `pyrite kb meta propose -k <kb>` (with
optional `--type <type>` and `--format json|text|yaml`) to walk the KB's entry
files without writing anything anywhere. It counts each observed key per type
and sorts it into `default` (on the type's merged default menu), `declared`
(already in `meta_fields`), `split` (on a never-meta field's closed split list,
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
- A record that makes up a whole field (a task's `status_change_log`) is
  history: `target: entry`, the field in `data.source_key`, its value in
  `data.value`, no hash.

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
  record still gives the item's other sub-keys).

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

Pyrite only reads `.kb/meta/` in this release: it writes nothing there, and
opening a KB leaves `git status` clean (#2569; the writers are #2570).
