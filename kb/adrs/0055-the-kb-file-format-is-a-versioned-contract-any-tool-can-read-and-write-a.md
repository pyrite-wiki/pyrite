---
id: adr-0055
title: The KB file format is a versioned contract any tool can read and write; a conformance suite is how it is kept
type: adr
tags:
- architecture
- storage
- files
- format
- compatibility
- testing
- meta
importance: 5
adr_number: 55
status: accepted
date: "2026-12-18"
links:
- target: adr-0041
  relation: related
  kb: pyrite
- target: adr-0042
  relation: related
  kb: pyrite
- target: adr-0038
  relation: related
  kb: pyrite
- target: adr-0045
  relation: related
  kb: pyrite
- target: adr-0047
  relation: related
  kb: pyrite
- target: adr-0029
  relation: related
  kb: pyrite
- target: adr-0034
  relation: related
  kb: pyrite
- target: adr-0051
  relation: related
  kb: pyrite
- target: adr-0054
  relation: related
  kb: pyrite
- target: adr-0052
  relation: related
  kb: pyrite
---

# ADR-0055: The KB file format is a versioned contract any tool can read and write; a conformance suite is how it is kept

## In short

**Content lives in the file; meta about the file lives beside it.** A KB is a
folder of Markdown files. What an author or editor says about an entry (its
title, body, links, the fields a person sets, the sources it cites, the
claims it makes) is in the entry's own file, and a plain reader needs nothing
else. Records *about* an entry, including who did what to it (work logs,
verification and review records, check results, whether a program or a person
made them), live as meta records in one directory beside the entries,
`.kb/meta/`, never in the entry file. Deleting `.kb/meta/` loses records about
the entries, never the entries.

A fixed list of keys can never be meta. Beyond that list, the KB author
decides where the line between content and meta falls, in `kb.yaml`; core and
plugins only give defaults. A list's items, never-meta or not, can be split
only by its closed list of check sub-keys (a source's `verified`, a claim's
`outcome`; most lists have none): the citation or the assertion stays in the
file, and those checks may go to `.kb/meta/`. A record about an item or a
field carries the hash of the value it checked, so a record about a value
that has since changed reads as stale, never as current.

**Every meta behaviour is opt-in.** A KB that declares no `meta_fields`
behaves exactly as today: no read, write, file or result shape changes for a
KB that has not opted in. A KB opts in with one key in `kb.yaml`:
`meta_fields: defaults` takes the core and plugin defaults for every type, and
a type's own `meta_fields` list says exactly what is meta for that type
(decision 3a.1).

This ADR writes that down as a contract with a version number, says what any
tool, Pyrite included, may and may not do to the files, and makes a
conformance suite of fixture KBs the test that keeps it. No existing KB
changes: what is on disk today is format 1, existing files are not rewritten
by an upgrade, a KB that does not opt in sees no meta behaviour at all, and
moving automation fields already in a file out of it is an explicit,
reversible conversion.

## Status note

Accepted by the maintainer, 2026-12-18. Proposed 2026-12-17 and revised the
same day around the maintainer's correction and his decisions on three cold reads'
blocking findings (all below). It changes no existing KB: every KB Pyrite
reads today is a format-1 KB without edits, and every meta behaviour waits
for the KB to opt in (recorded decision 29). The decisions taken on the
proposal, including how each conflict with an accepted ADR or merged
behaviour is resolved, are written into the text and listed in "Decisions
recorded on the proposal". The amendments that travel with acceptance (decision 9, and the 2026-12-14 amendment of ADR-0029) are made in the pull request that accepts it. The rollout is #2569 (read), #2570 (writers) and #2571
(conversion); the other tickets are listed under "Tickets".

**Amended 2026-12-20** (section 3.2, "Whole-field records, corrections and
inlined records"), on the maintainer's four rulings for #2571 (PR #2628):
`data.value` is the whole-field shape and a list is written one record per
item; the inlined record takes plain ids; readers ignore unknown `data` keys
(`data.restore` is a writer's hint); a superseded record is history. No
Pyrite release had written these records. The same section then took the
maintainer's three rulings on #2653 (rules 5 to 7): a record's `data` keeps
the YAML number kind (`value_hash` unchanged); `move` leaves a field spelled
twice alone and reports `spelled_twice`; a writer name never matches a
frontmatter key.

**Amended 2026-12-29** (sections 3a.3 and 3.2, rule 4), on the maintainer's
decision on #3021: a sub-key of **any** list's items may be declared meta only
if it is on that field's split list. Until then the rule was written for the
never-meta fields alone, so `steps[].done` could be read as allowed. Restating
records (rule 4) is therefore needed for a mapping's sub-keys only. On the
maintainer's decision on #3022 the same day, a plugin may define a split list
for any list in its own types, not only for their never-meta keys, and never
for one of core's (3a.3).

**Amended again 2026-12-29** (section 3.2, rules 8 and 9; 3a.3), on #3028 and
#3029: a moved record says so in `data.moved`, so no tool reads a conversion as
a check, and `source_key`, `restore` and `moved` are reserved names, which no
declaration may use for a mapping's sub-key.

## Context

The maintainer, 2026-12-17: "The real reason is that if you have automation
storing data about the file in the file you get a lot of bloat. Some data is
meta-data which belongs alongside the file, not in it."

That is the motivating problem, and it holds for every KB, not only heavy
ones:

- **Automation writes into the author's file.** Pyrite's task protocol
  appends a `status_change_log` item on every transition, merges
  `agent_context` and `evidence` on every checkpoint, and appends a
  checkpoint section to the body (`pyrite/services/task_service.py:317`,
  `:1486-1509`, `:1566`, `:1792`). The accepted 2026-12-14 amendment of
  ADR-0029 adds a `reviews` list to reviewed items, and an open pull request
  builds it (#2474). ADR-0047, proposed, records each claim's `outcome` and
  `checked` on the claim in frontmatter. Editorial and research KBs carry
  fact-check, revision and audit logs the same way.
- **The cost is paid by the people and readers who never asked for it.** On
  a long-lived entry the records run to hundreds of lines above the body. A
  person scrolls past them to edit. An agent pays for them on every read. A
  one-line status change arrives in `git diff` beside machine timestamps, and
  two agents appending to the same log conflict in the author's file. Machine
  records are mixed into human text, and a site generator has to be told which
  keys to ignore.

A second problem shapes the contract:

- **Readers Pyrite does not own already exist.** KBs are published by static
  site generators that read frontmatter directly (`sources`, `date`, `tags`,
  `id`). Scripts, editors and other agents read the same keys.
- **Moving content out of the file breaks those readers.** A migration that
  moved fields out of frontmatter left a site generator producing pages
  without sources. A tool that moves *content* into a sidecar produces a KB
  that is complete by its own reading and incomplete by every other reader's.
  Moving meta out of the file is the fix for the first problem; moving content
  out is this failure.
- **Pyrite itself is silent where the contract should speak.** Checked on
  `dev`, 2026-12-17:
  - A top-level `version: 2` in `kb.yaml` is ignored without a word. Only
    `schema_version` is read, and only displayed (`kb_schema.py:193`).
  - Unknown `kb.yaml` keys and unknown field `type:` names are dropped at parse
    with no report (`FieldSchema.VALID_TYPES` is referenced nowhere in
    `pyrite/`).
  - An entry with no `id:` is identified by its path in the accepted design
    (ADR-0042 decision 5) and by its title slug in Pyrite's code
    (`read_entry_id`). A third tool could pick a third rule, and nothing says
    it may not.
  - No document specifies the entry file or `kb.yaml` (#1485 asks for the
    `kb.yaml` half).

The cause of both is one missing statement: what belongs in the file, and what
any tool may rely on there. The format is described by what Pyrite's code
accepts, so any other tool, and any later Pyrite, can only learn it by trial.
A format that is "whatever the reference implementation does" is compatible
with exactly one implementation at one version.

Compatibility is not kept by intent or by a document alone. It is kept by a
test that a tool either passes or does not.

**How this refines ADR-0041.** ADR-0041 decision 1 says what a site generator
expects is "the exporter's concern, not a property of the KB". That stays
true of layout and templates. This ADR adds one property that is the KB's:
whatever a plain frontmatter reader got from a file before a conforming tool
touched it, it still gets after.

## Decision

### 1. Content is in the file, meta is beside it, and the format is a versioned contract

**The opt-in invariant** (recorded decision 29). A KB that declares no
`meta_fields` behaves exactly as today. Every meta behaviour is opt-in: no
read, write, file or result shape changes for a KB that has not opted in.
Every decision below is held to it. Its only exceptions are named:

- the `version:` refusal (7.5), which touches only a KB whose `kb.yaml` has
  a `version:` other than 1 (the earlier warning release is dropped,
  recorded decision 33);
- pure reports, which change no data and no exit code unless the decision
  says so: unknown `kb.yaml` keys (7.3), unknown field types (7.6), a type
  filter that matches nothing (5.3), an embed not reported as a broken link
  (2), a `.kb/meta/` found on a KB that has not opted in (3a.7);
- ADR-0042's path-id rule for files with no `id:` (4.4, #2579), which is
  not a meta behaviour and has its own rollout (recorded decision 31).

What else in this ADR reaches a KB that has not opted in is listed under
Consequences, each with its ticket; none is a meta behaviour.

"Opted in" is per type, and the KB author's alone (3a.1): a type is opted in
when its effective `meta_fields` comes from `kb.yaml`, its own list or the
KB-wide `meta_fields: defaults`. Core and plugin defaults are what
`defaults` takes; on their own they move, hide or write nothing.

**The design rule.** Every value about an entry is one of two kinds, and each
kind has one home:

- **Content** is what an author or editor says: the title, the body, the
  links, the fields a person sets, the sources the piece cites, and what the
  text asserts. It lives in the entry file. A plain reader (a site generator,
  `grep`, an editor) needs nothing else to render or understand the entry.
- **Meta** is records about an entry, including who did what to it: work
  logs, verification and claim-check records, review and QA results. What
  makes a value meta is what it is about, not who writes it: a person's
  review verdict is a record about the entry, as a program's check is. Meta
  lives beside the file as meta records under `.kb/meta/` (decision 3), not
  in it. (This is the wording of the amended principle 5, recorded decision
  9.)
  Derived values (timestamps not in the file, cached checks, rollups) are not
  meta records: they are recomputed into the index (principle 4). Lease and
  task-runtime state is not meta either: it stays in the database (ADR-0029
  §4).

**The invariant that keeps the contract.** The never-meta keys (decision
3a.2), and every key the KB has not declared meta, are always in the entry
file. A meta record is never the only copy of either. Deleting `.kb/meta/`
loses meta records about the entries, never the entries; a KB with no
`.kb/meta/` is a complete, valid KB, and every content reader reads it the
same. The invariant holds because the declaration is bounded by two closed
lists, not independently of it: the never-meta list (3a.2) says which fields
can never be declared meta whole, and each list's split list (3a.3) says
which sub-keys of its items may be declared meta, none for most. A
declaration naming anything outside those bounds is refused, after it is
resolved to its canonical key (3a.5), and the conformance suite checks every
fixture's declarations against both lists (decision 8.2, L0). Within those
bounds the author's declaration is trusted: a key the author declares meta
leaves the file only by the explicit conversion (3a.7, phase 3).

**Where the line falls is declared**, never inferred from a value's shape
(decision 3a): core and plugins declare defaults for what their own
automation writes, and the KB author's `kb.yaml` governs, taking the
defaults, naming its own list, or splitting a list by one of the sub-keys its
split list allows.

**On a KB that has opted in, Pyrite's own automation writes new meta beside
the file, not into frontmatter**, once read support exists. On a KB that has
not, it writes where it writes today. The rollout is in three phases
(decision 3a.7): read support, then Pyrite's own writers, then an explicit,
reversible conversion for meta already in files. No phase rewrites an
existing file as a side effect of an upgrade, and no phase changes anything
for a KB that has not opted in.

**The format is a contract with a version.** It is specified in one page,
`docs/kb-format.md`, and versioned by one integer. Today's Pyrite KBs are
**format 1**, and the split above is format 1: it moves no content, so a
format-1 reader reads every converted KB's content correctly. Pyrite is one
implementation of the format. A tool is conforming when it passes the
conformance suite (decision 8), not when it resembles Pyrite.

The contract covers what is on disk: entry files, `kb.yaml`, and `.kb/meta/`.
It does not cover the index, CLI output, MCP or REST shapes, error codes, or
concurrency tokens; those are each surface's own contract
(`docs/json-contracts.md`). Where a decision here changes one of those shapes,
it says so and gives the change its deprecation (decision 3a.8).

### 2. The entry file holds the content

An entry is one Markdown file: optional YAML frontmatter between `---` lines,
then a body. The frontmatter split follows the rule
`pyrite/utils/frontmatter.py` documents (Hugo's convention, with the
departures listed there); the spec page restates it and the suite pins it.

**Which files are entries.** Below the KB root, a path is an entry file unless
one of these holds (the rule of `pyrite/storage/entry_paths.py:10-20`, stated
here so another tool can apply it): a path part starts with `.`; a part is
`_templates` in any letter case; the file name is `README.md` in any letter
case; the file name does not end in `.md`, compared case-sensitively. Hugo's
`_index.md` is an entry (its id is its `id:`, or its path, decision 4.4).

**The entry file alone carries the entry's content.** A tool that reads one
`.md` file and nothing else gets:

| In the file | Spelling in format 1 |
|---|---|
| Identity | `id:` (decision 4) |
| Type | `type:` (decision 5) |
| Title, summary, tags, aliases, date, status | `title`, `summary`, `tags`, `aliases`, `date`, `status` |
| Typed links to other entries | `links:`, a list of `{target, relation, kb?, note?}`; and body wikilinks `[[id]]`, `[[kb:id]]`, `![[id]]` |
| Sources the text cites | `sources:`, a list of mappings (keys in the spec page; unknown keys are kept) |
| What the text asserts, and published corrections | `claims:` (each claim's assertion) and `corrections:` (each correction's published text), ADR-0047 |
| The fields a person sets | the type's other declared fields that the KB has not declared meta |
| Any key the author added | top-level keys, as written |

`![[x.png]]`, an embed whose target names a file with an extension other than
`.md`, is an embedded file, not a link to an entry; it is never reported as a
broken link (the backlog item on embedded images).

These are the **contract keys**. Unknown keys are legal, are kept, and are
never a reason to refuse a read (ADR-0041 decision 3).

**`sources` cited by the text are content; checks about them are meta.** A
source's identity and what the piece takes from it (its URL, title,
publisher, date, the passage quoted) stay in the file, because a page that
renders the piece renders them. Whether the URL still resolves, when it was
last fetched, a checker's archive snapshot, a verifier's verdict on whether
the source supports the claim: those are meta about the source, and a KB that
wants them out of the file declares them as sub-keys (decision 3a.3). Pyrite's
URL checker already keeps its results in a cache file, not in entries
(`pyrite/services/url_checker.py:270-300`).

**How the YAML is read.** Frontmatter is a YAML mapping, read as YAML 1.2,
with a plain scalar in date form read as a date (what Pyrite reads today).
YAML 1.1 reads some plain scalars differently (`yes`, `on`, `0o7`, a leading
zero). A conforming writer quotes any string a YAML 1.1 reader would read as
something else (Pyrite does, `pyrite/utils/yaml.py:54-118`), so what a tool
writes reads the same under either. For such scalars in hand-written files,
the spec page lists each spelling, and the manifests record the YAML 1.2
value and mark the case as one where readers differ.

A tool that cannot read a particular file (a construct it does not support,
such as an anchor or a merge key) refuses *that file*, untouched and by name.
It does not refuse the KB and it does not guess. The manifests mark such cases
"may refuse": a tool passes by reading the file correctly or by refusing it
by name.

### 3. Meta lives under `.kb/meta/`: additive, never the only copy of content

1. **One directory, owned by the format.** Meta records about entries live
   under `.kb/meta/` at the KB root. The directory, its file naming and its
   record envelope are part of this contract, not Pyrite's private layout: any
   conforming tool reads and appends there, and two tools read the same
   records the same way. The rest of `.kb/` is reserved by the contract; a
   conforming tool keeps nothing else there, preserves anything it finds
   there, and never reads it as meta. Every conforming tool skips
   dot-directories when it looks for entries (decision 2).
2. **One ledger per entry.** An entry's meta records are one append-only JSON
   Lines file, `.kb/meta/<encoded-id>.jsonl`, one compact UTF-8 JSON object
   per line. Per-entry files keep two agents working on different entries
   from conflicting.
   - **Encoding.** In the id, `%` becomes `%25` and `/` becomes `%2F`,
     nothing else changes, and `.jsonl` is appended. That direct form is used
     when the id is at most 180 bytes and the file name is at most 240 bytes.
     Otherwise the name is `<prefix>--h<32 hex digits>.jsonl`: the digits are
     the 128-bit FNV-1a hash of the id's UTF-8 bytes, and the prefix is the
     id's first 96 characters with `/` written as `-` and every character
     other than ASCII letters, digits, `.`, `_` and `-` dropped, trailing `-`
     and `.` removed, and `entry` if nothing is left. An id whose direct form
     would itself end in `--h` and 32 hex digits always takes the hashed form,
     so every name of that shape is a hashed name. A writer spells the escapes
     only as `%25` and `%2F`; decoding reverses the direct form (`%2F` to `/`,
     then `%25` to `%`), so one id has one name. A name with any other `%`
     sequence (`%2f` included) is not a ledger name: it is reported and not
     read. A hashed name is resolved through the index.
   - **Ids that differ only in letter case.** The encoding keeps case, and a
     case-insensitive file system (the macOS default) stores `Foo.jsonl` and
     `foo.jsonl` as one file. Two live entries whose ledger names are equal
     after Unicode case folding share no ledger: a writer refuses to record
     meta for either, naming both ids, and `index health` reports the pair
     (ADR-0042 decision 5 already asks it to report ids that differ only in
     case). Records found in such a ledger are reported and attached to
     neither entry. Renaming one id ends the refusal.
   - **Record envelope.** Required: `id` (the record's own id), `ts` (UTC,
     RFC 3339), `author` (who recorded it), `kind`, `target`, `note`.
     Optional: `quote`, `value_hash`, `anchored_excerpt`, `source_ref`,
     `scope`, `verdict`, `resolved`, `supersedes`, `data`. Kinds:
     `verification`, `sweep`, `challenge`, `work_log`, `pass_log`, `review`,
     `absorption`, `comment`; a KB may declare more. `target` says what the
     record is anchored to: `entry`, `field:<name>`, `block:^<id>`,
     `heading:<slug>` or `quote`. Records that make up a whole field declared
     meta (the `work_log` records a task's `status_change_log` is rebuilt
     from, recorded decision 10) are history, not checks of a value: they
     use `target: entry`, name the field they rebuild in `data.source_key`,
     carry no `value_hash`, and hold the value in `data.value` (below,
     "Whole-field records").
   - **`value_hash`, the value a record checked** (recorded decision 23).
     Required on every record about a field (`target: field:<name>`) or
     about one item of a list field (3a.4), and on every `review`,
     `verification` and `challenge` record about the whole entry (`target: entry`, the
     entry's content below); optional elsewhere. It is `sha256:` followed by
     the lowercase hex SHA-256 of the UTF-8 bytes of the checked value's
     canonical JSON, which is RFC 8785 (JSON Canonicalization Scheme, JCS):
     keys sorted by UTF-16 code units, JCS's number and string forms, no
     insignificant whitespace.
     - **The checked value.** For an item, the item; for a field, the
       field's value. **Every key on the field's closed split list (3a.3) is
       left out, declared or not** (for `sources[]` items, `verified`,
       `verified_date`, `verified_by`, `archive_url`, `confidence`; for
       `claims[]` items, `outcome`, `checked`, `read`, `found_by`,
       `verified_by`). The hash therefore does not depend on `kb.yaml`:
       declaring a sub-key meta, or taking it back, makes no record stale,
       and recording a check, in the file or as a record, never changes the
       hash it is judged by. For the entry, the checked value is the JSON
       object `{"body": <the body as a string>, "fields": <the frontmatter
       mapping, keeping only the never-meta keys of 3a.2 (and a plugin's
       additions), less status, assignee, assigned_at, lifecycle and
       _schema_version, with split-list keys left out of each item>}`. A
       review judges the text and what it cites and claims; the left-out
       keys are what a verdict, a claim or an archive moves, so moving them
       makes no review stale. The list is fixed by this contract, never by
       `kb.yaml`, and an edit to a field outside it does not make a review
       stale.
     - **YAML to JSON** (decision 2's YAML 1.2 core-schema reading). A null
       (`~`, `null`, empty) is `null`; `true` and `false` are booleans and
       `yes`, `on` and the rest are strings; an integer (`012` is 12, `0o7`
       is 7, `0x1F` is 31) is a JSON number and must lie within
       ±(2^53 − 1); a float is a JSON number in JCS's form (`1.0` is `1`,
       `1e3` is `1000`, `-0.0` is `0`); a plain scalar in date form is the
       string `YYYY-MM-DD`; a datetime with an offset is the RFC 3339 string
       of that instant in UTC, `YYYY-MM-DDTHH:MM:SS[.fraction]Z`, with the
       fraction's trailing zeros dropped; anchors and aliases are expanded;
       a mapping key must read as a string. A quoted string that looks like
       a date is that string, so it hashes as the date does.
     - **What cannot be hashed.** An item or field holding `.inf`, `-.inf` or
       `.nan`, an integer outside ±(2^53 − 1), a datetime without an offset,
       a non-string mapping key (`1:`, `true:`, `null:`) or a duplicate key
       has no canonical JSON. It cannot carry split meta and no record can be
       about it: a writer refuses, naming the item and the reason, as it does
       for an item with no key (3a.4).
     The vectors (8.7, `hash/`) fix the bytes for each case above. A record
     whose `value_hash` differs from the hash of the current value is
     **stale** (3a.4).
   - **Append-only.** A record is never edited in place. A correction is a new
     record whose `supersedes` names the old one. A line that does not parse
     is skipped and reported, never repaired.
   - **Whole-field records, corrections and inlined records** (amended
     2026-12-20, the maintainer's rulings on #2571, rules 1 to 4, and on
     #2653, rules 5 to 7; rules 8 and 9 added 2026-12-29, #3028 and #3029).
     Nine rules, each with vectors under `rebuild/`,
     `convert/` and `inline/` (8.7):
     1. **Whole-field records.** A record that makes up a whole field holds
        its value in `data.value`, never in `data` itself. A **list** field is
        written one record per item, in order: each record's `data.value` is
        the next item of the rebuilt list (a task's `status_change_log` gets
        one record per transition, recorded decision 10). For a field whose
        value is **not a list** (a string, a number, a mapping), a writer
        writes one record with `data.shape: "value"`: its `data.value` is the
        field's whole value and replaces what the lines before it rebuilt. A
        writer uses `shape: "value"` only for a value that is not a list. An
        item record after a whole value that is not a list has nothing to
        append to: it is history and the value stands. An empty list has no
        items to record, so a conversion leaves it in the file.
     2. **Inlined records.** A `work_log` record with `verdict: "inlined"`
        records that its records were written back into the entry file (3a.7,
        phase 3). Its `data.inlined` is a list of record ids, plain strings;
        each one names a record earlier in line order, which is history from
        then on (it attaches to nothing and gives no value). An entry of any
        other shape is ignored. A **partial** inline (some of a record's
        sub-keys written back) names the whole record, and restates the
        sub-keys it did not write back as a new record whose `supersedes`
        names it (rule 4). A reader therefore needs two rules for what
        conversion leaves, this one and rule 4, and no third.
     3. **Unknown `data` keys.** A reader ignores every `data` key it does not
        know. `data.restore` is an optional writer key: the exact lines a
        conversion took out of the file and where they stood, so the way back
        can put them back byte for byte. It means nothing to a reader, and a
        writer that ignores it writes the same value.
     4. **A superseded record is history.** A record named by the
        `supersedes` of a later record (in line order; a record cannot
        supersede itself) is history: it attaches to nothing, gives no value,
        and is **never stale**, though its `value_hash` no longer matches the
        item. Only the superseding record is read as current. A conversion
        that changes a mapping's hash (a mapping has no split list, so
        moving or writing back one sub-key changes it) restates every record
        that still gives that mapping's values under the new hash,
        superseding the old one, so no record goes stale for it. A list
        item's hash never changes this way: only keys on its field's split
        list may be declared (3a.3), and the hash leaves those out. A
        `target: field:<name>` record about a whole mapping, which gives no
        declared sub-key, is not restated and reads as stale after such a
        change: a writer of those records (#2570, #2591) restates them under
        the same rule if it changes a mapping's hash.
     5. **A value keeps its number kind** (#2653, N4). The values a record
        holds in `data` (`data.value`, and a moved sub-key's value) keep the
        YAML number kind of the value they came from: a writer writes a float
        as a JSON number with a fraction or an exponent (`1.0`, `2935308.0`)
        and an integer without one (`2`), and a reader maps them back, so a
        conversion and its way back give an int as an int and a float as a
        float (ADR-0051: `1` and `1.0` are two values). A numeric-looking
        string stays a string (`'1.0'` is written `"1.0"`). The record is
        not JCS: only `value_hash` is, unchanged, so `1` and `1.0` still hash
        alike (recorded decision 23, `hash/float-one`). What has no canonical
        JSON (`.inf`, `.nan`, an integer outside ±(2^53 − 1)) is refused in
        `data` as in the hash. A YAML core reader keeps no trailing zeros
        (`2935308.00` reads as `2935308.0`); only a byte hint such as
        `data.restore` (rule 3) gives them back.
     6. **A field spelled twice is not converted** (#2653, N5). A declared
        field a file spells twice, at its own name and as `metadata.<field>`
        (or an alias), is ADR-0051's double spelling, and a conversion is a
        write to it. `move` leaves that field on that entry alone: neither
        spelling moves, no record is written for it, and it is reported as
        skipped with reason `spelled_twice`, naming the file and the field,
        and pointing to `qa fix` (rule `field_spelled_twice`), which merges
        an equal pair; a pair that disagrees is a hand fix. The file's other
        fields still move. A field spelled only as `metadata.<field>` stays
        skipped as `spelled_otherwise`. A reader is unchanged.
     7. **A writer name never matches a frontmatter key** (#2653, N6). In a
        declaration, `checkpoints`, `reviews` and `qa_assessments` (3a.1)
        mean only "this writer's output is records": they never select a file
        key for `move`, a bounded read or a rebuild. A file key of that name
        on an opted-in type is content, read as any undeclared key is.
        Pyrite keeps them in a set of their own (`MetaSpec.writers`), apart
        from the fields declared whole. A type that declares a field of one of
        these names still has the declaration refused as ambiguous (3a.1).
     8. **A moved record is not a check** (#3028). Moving a value changes
        where it is kept; it does not say that anyone checked anything. A
        record a conversion writes carries values the file held: its `ts` and
        `author` say when and by what they were moved, not when or by whom
        the value was checked, and no tool counts it as a check made then. It
        says so with `data.moved: true` (the JSON `true`; any other value is
        not the marker). It rebuilds as any other record does.
        - **Who writes it.** Every conversion that puts a file's values into
          a ledger, by any tool, on every such record: an item's or a
          mapping's sub-keys, and each record of a whole field. The inlined
          record (rule 2) holds no value and has no marker.
        - **Restating** (rules 2 and 4) copies a record, so the copy carries
          the marker if and only if the record it restates is a moved one. A
          check that a person or a program made never gains it.
        - **Records written before the marker.** A record with `author`
          `pyrite kb meta` and kind `verification`, or kind `work_log` with
          no `verdict`, is a moved record without it. The `note` does not
          decide, because a restated record's differs. A reader adds nothing
          to such a record; a writer that restates it adds the marker.
     9. **Reserved names** (#3029). A record holds a mapping's sub-keys at the
        top level of `data`, beside its own keys, so a sub-key with the name
        of one of those would overwrite it, or be overwritten. The names
        `source_key`, `restore` and `moved` are therefore reserved: a
        declaration of a mapping's sub-key with one of them (`review.moved`,
        in any spelling 3a.5 folds) is refused, by name, and the value stays
        in the file. The names are exact (`Moved` is another key), and a
        field declared whole may have one, because its value is in
        `data.value`. No split list may hold one. A new key of a record's own
        at the top level of `data` joins this list in the same amendment. A
        value a conversion took out under such a name before it was reserved
        is not read. Pyrite names it when the record shows it (`index health`,
        `kb meta inline`, and the read's `kb_meta.skipped` where the type
        declares anything else), while the declaration stands and the file has
        the mapping without the key. For a mapping written in flow style the
        record may not show it, because a value shaped like the record's own
        key leaves no trace that it was the file's. So whoever declared one of
        these names before they were reserved checks the entry file's git
        history.
   - **Order.** A ledger's records are read in line order; "before" and
     "after" in this contract mean line order, never `ts`. A line repeated
     with the same record `id` (as a merge can leave it) is read once.
     **A git merge** of two clones' ledgers keeps both sides' lines in an
     order git chooses; the spec page recommends `.kb/meta/*.jsonl
     merge=union` in the KB's `.gitattributes` so it does so without a
     conflict (a recommendation to the owner; no tool writes that file
     unasked). After a merge, line order is not the order records were
     written, so nothing presented as current rests on line order alone:
     every record that can be presented as current (a check of an item or a
     field, a review, verification or challenge of the entry) carries `value_hash` and
     attaches only to content with that hash (3a.4). A record without one is
     history and is shown as history, with its `ts`.
   The spec page and the vectors (decision 8.7) fix the byte-level details.
3. **Whether meta is versioned is the KB owner's choice, made with one line
   of git.** Commit `.kb/meta/` to version and share it; list it in
   `.gitignore` to keep it local. Pyrite has no setting of its own for this and
   works correctly either way: reads work when `.kb/meta/` is absent (after a
   fresh clone of a KB that ignores it, for example), and nothing treats a
   missing ledger as an error or as lost content. `index sync` rebuilds what
   the present files hold and reports nothing missing. **What "either way"
   does not cover:** an action that must know a split value refuses while the
   value is unknown, rather than guess. On a KB that splits
   `claims[].found_by` and ignores `.kb/meta/`, a fresh clone has those
   `found_by` values unknown, so ADR-0047's rule 5(a) refuses every verdict
   that is judged against one (recorded decision 12) until the ledgers are
   present. This is decided (recorded decision 24): such a KB refuses those
   verdicts; it does not fall back to signing them unchecked. A KB
   that wants verdicts signed on any clone commits `.kb/meta/`, or does not
   split `found_by`.
4. **Never the only copy of content.** A tool does not remove a contract key
   from an entry file because it wrote the value somewhere else, except the
   explicit conversion of declared meta (decision 3a.7, phase 3). A tool that
   wants content in its own store **copies** it; the file stays as it was,
   byte for byte.
5. **The file wins on content.** Where a meta record and an entry file
   disagree about a contract key, the file is right and the record is stale
   (principle 5).
6. **Reads keep the two apart.** A read returns the file's own fields as
   `fields`, what the file says (the rule of #2402), and meta rebuilt from
   `.kb/meta/` under a separate key that marks where it came from, never mixed
   in (the one temporary exception is the deprecation of decision 3a.8). On
   a KB that has not opted in, the separate key is absent, not empty, and
   the read is today's.
7. **Reach over the network.** A ledger under `.kb/meta/` is part of its
   entry's read. It is served only to a caller who may read that entry, by
   the same grant, and through the same read (principle 7, ADR-0052). Nothing
   else under `.kb/` is served over the network.
8. **Temporary and lock files** are dot-prefixed, never committed, and kept
   outside `.kb/meta/` and preferably outside the KB's tree (Pyrite's are
   under the git directory).

Moving a **content** key out of the files is a format change. It needs a new
format version (decision 7) and is not proposed. Moving a declared **meta**
key is not a format change: no content reader's reading changes.

### 3a. Declaring meta, splitting a field, and the rollout

1. **Declaration, and the opt-in** (recorded decisions 24 and 30). The
   opt-in is the declaration itself: one key, `meta_fields`, with two
   spellings.
   - **`meta_fields: defaults`**, top-level in `kb.yaml`, opts every type in
     to the merged core and plugin defaults. It is the one line a KB adds to
     take what Pyrite's automation would move.
   - **`types.<t>.meta_fields`**, per type, is either `defaults` (that type's
     merged defaults) or a list, which is the whole list for that type and
     replaces the defaults (decided, recorded decision 24). It overrides the
     top-level spelling for that type; `[]` takes a type back out.
   - **No `meta_fields` anywhere: nothing is meta**, and the KB behaves
     exactly as today (decision 1's opt-in invariant). A type with no
     effective declaration is not opted in, even when the KB opts other
     types in.
   Core declares defaults for what its own automation writes (recorded
   decisions 8 to 14), once, on the model (3a.11). A plugin declares its
   own through the same schema merge as its fields (`get_field_schemas()`).
   **The defaults are a menu, not a behaviour:** they take effect only
   through `defaults`. An author who writes a list restates the defaults
   they keep: a task list of `[status_change_log, agent_context, evidence,
   checkpoints, revision_log]` adds `revision_log`, and `[status_change_log,
   revision_log]` adds it and keeps `agent_context`, `evidence` and the
   checkpoint text where they are written today.
   **Names that are not frontmatter keys.** Three defaults name a writer
   whose output is not a frontmatter field today: `checkpoints` (the
   checkpoint section a task's body gains), `reviews` (review records,
   recorded decision 8) and `qa_assessments` (QA assessments, recorded
   decision 13). They are declared like fields and mean "this writer's
   output about an entry of this type is meta records". A type that also
   declares a field of one of these names has the declaration refused, by
   name, as ambiguous.
   So that leaving a default out is never silent, `pyrite orient`,
   `kb_orient` and `index health` show, for each opted-in type, the list in
   effect and any default its list leaves out (#2569); for a KB that has not
   opted in they show nothing new. A reader learns from `kb.yaml` and the
   defaults alone where every field lives. (The key is not ADR-0051's
   `metadata:` spelling, which is a second spelling of a field; #2568's
   bounded reads use the same `meta_fields` key.)
   **Why one key, not a switch.** A separate `meta: true` would be a second
   fact that can disagree with the first (`meta: false` beside a list, or a
   list with no switch), and a reader would need both to know where a field
   lives; the same reason a Pyrite setting for versioning meta was
   rejected. With one key, opting in, choosing what moves and taking a type
   back out are the same edit, and "this KB has opted in" is "this KB's
   `kb.yaml` has `meta_fields`".
2. **Never-meta keys.** These are content in every KB and can never be
   declared meta, whole: `id`, `type`, `title`, the body, `links`, `tags`,
   `date`, `status`, `summary`, `sources`, `claims`, `corrections`; and, found
   when the list was checked against core and extension schemas on `dev`
   (`4c0f57c3`):
   - `aliases`: a plain reader resolves `[[alias]]` links with it (Pyrite's
     own resolver matches alias elements, `pyrite/services/wikilink_service.py:173-190`);
   - `assignee` and `assigned_at`: the claim compare-and-set is judged on the
     file's bytes, which is how two clones see one claim through git, and
     `assigned_at` is part of that claim, read by the Assignable index column
     and `find assigned` (recorded decision 11);
   - `lifecycle`: whether an entry is archived is the author's statement, and
     renderers and lists filter on it (`pyrite/models/base.py:300`);
   - `_schema_version`: a reader needs it to read the file's fields under the
     right migration.
   A plugin may add its own types' keys to the list (journalism-investigation's
   claim `assertion` is the case found), never remove one. A declaration that
   names a never-meta key whole is refused with a validation error naming the
   key, and the conformance suite checks every fixture's declarations against
   the list.
3. **Splitting a field: closed split lists** (recorded decision 20). A
   declaration may name a sub-key instead of a whole field:
   `sources[].verified` declares the `verified` key of every item of `sources`
   as meta; `provenance.agent_confidence` declares one key of a mapping. The
   spelling is the field path writes already take (`sources[0].verified`,
   `pyrite/utils/field_path.py`), with `[]` for "every item"; the same parser
   reads it, extended with `[]` for declarations only, so a refusal and a
   write cannot read one path two ways. **For any list, never-meta or not, a
   sub-key of its items (`field[].key`) may be declared meta only if it is on
   that field's split list** (amended 2026-12-29, #3021):

   | Field | Split list (the only sub-keys that may be declared meta) |
   |---|---|
   | `sources[]` | `verified`, `verified_date`, `verified_by`, `archive_url`, `confidence` |
   | `claims[]` | `outcome`, `checked`, `read`, `found_by`, `verified_by` |
   | every other never-meta field of core (`links`, `tags`, `aliases`, `corrections`, `title`, `status`, and the rest of 3a.2) | none |
   | every other list of core or of a KB (`steps`, `status_change_log`) | none |
   | a list in a plugin's own types, never-meta or not | what the plugin defines; none today, because no plugin hook exists yet |

   **Plugins.** A plugin may define a split list for any list in its own
   types, never-meta or not, and never for one of core's. No plugin hook
   exists yet, so today no plugin list has one, and every sub-key of a
   plugin's list is refused.

   A declaration naming any other sub-key of a never-meta field
   (`sources[].url`, `links[].relation`, `corrections[].why`, `tags[]`), or
   any sub-key of a list with no split list (`steps[].done`), is refused with
   a validation error naming the path and the field's split list, or saying
   it has none. **Why every list:** `value_hash` leaves out the split-list
   keys and nothing else (3.2), so on a list without one, moving a declared
   sub-key would change the item's hash, and a record's `value_hash` would
   depend on what `kb.yaml` declares. Not covered: a whole field (`steps`),
   which its own rule governs (3a.2), and a mapping's sub-key
   (`provenance.agent_confidence`), whose records are restated when its hash
   changes (3.2, rule 4), and which may have any name but the reserved ones
   (3.2, rule 9).

   Each entry on a list is a check key that core or an extension schema
   shows, with its reason:
   - `sources[].verified`, `verified_date`, `verified_by`, `confidence`: the
     verification fields of core's `Source` (`pyrite/schema/provenance.py:24-29`).
     `verified_date` and `verified_by` are written only beside `verified`
     (`provenance.py:46-50`), so they are that verdict's date and signer.
     `verified_date` is kept on the list (recorded decision 24): it is the
     date of the `verified` verdict.
   - `sources[].archive_url`: a checker's snapshot. It is content when the
     author cites an archived copy, so it stays in the file unless the author
     declares it; the declaration is how the author says which.
   - `claims[].outcome`, `checked`, `read`: ADR-0047's check keys on a claim
     (`kb/adrs/0047-claims-are-content-pyrite-checks-them-deterministically-verifiers-are-callers.md:57-60`).
   - `claims[].found_by`, `verified_by`: who raised a check on the claim and
     who signed its verdict. ADR-0047 names these keys on a correction today;
     its amendment adds them to the claim's check keys (backlog item
     `adr-0047-is-amended-claim-check-keys-may-be-split-out-as-meta-adr-0055`).
   Not on a list: `sources[].key_facts_confirmed`, whose values are statements
   of fact a page may render as what the piece takes from the source;
   `Source`'s `type`, `access` and any unknown key, which describe the
   source; and every key of a correction, which is published text with its
   attribution (`found_by` and `verified_by` included: a published correction
   says who found it). A list grows only by an amendment to this ADR, for a
   check key a schema shows; a plugin's lists are the plugin's (above).
   Core declares no source or claim split by default; the author declares it.
   **A declaration with an index or without `[]` is refused, by name.**
   `sources[0].verified` names one item, not every item, and
   `claims.outcome` names a key of a list as if it were a mapping; each is
   refused with a validation error that names the path. The error gives the
   `[]` spelling (`sources[].verified`) only for a list that has a split list.
   For one that has none (`steps[0].done`, `steps.done`) it says so instead,
   because `steps[].done` is refused too.
   **One machine-readable copy of the lists.** The never-meta keys (3a.2),
   the split lists and the reserved names (3.2, rule 9) live as one JSON file,
   `conformance/meta-lists.json` (`{"never_meta": [...], "split_lists":
   {"sources": [...], "claims": [...]}, "reserved_sub_keys": [...]}`). Pyrite's check, its test and the conformance runner all read or
   pin against that file; none parses this ADR or the spec page. #2568 adds
   the file, and an amendment to a list changes it in the same pull request.
4. **The record key** (recorded decisions 17 and 22). A meta record about one
   item of a list field names the field in `data.source_key` (`sources`,
   `claims`; the spelling already in use, kept beside `data.source_index`
   and `source_ref`) and the item by its key:
   - for `sources`, `source_ref`: the source's `url` as written, or its
     `title` when it has no `url`;
   - for any other list with a split list (`claims`, or one a plugin defines
     one for, 3a.3), `data.item_id`: the item's own `id:`.
   Fields with no split list (`corrections`, `links`, `tags`, `aliases`,
   `steps`) never carry split meta, so they need no record key. A
   correction has no `id:` in ADR-0047's shape and needs none.
   The record also carries the item's position (`data.source_index`,
   `data.claim_index`) to order a rebuild; the position is never the key.
   Every such record carries `value_hash` (3.2), the hash of the item it
   checked. **A record attaches to the one item, in the entry's own ledger,
   whose field, key and current hash all equal the record's.**
   - **Stale.** A record whose field and key match an item but whose
     `value_hash` matches no item with that key is stale: the value it
     checked has changed. That covers a claim's `value` edited under the same
     `id:`, a source removed and re-added under the same `url` with a
     different passage, and a reused claim id. A stale record is kept, never
     presented as current: it is left out of the rebuilt value, so the
     sub-key reads as unknown (recorded decision 12), and it is reported as
     stale, under its own marker in the read and once by `index health`. A
     new check writes a new record. An item re-added with exactly the content
     it had has the same hash, and its records attach again: they checked
     that value.
   - **Unknown is never false** (recorded decision 26). A declared split
     sub-key that neither the file nor an attached record gives a value is
     unknown, and every surface says so rather than fill in a default.
     Today `Source.from_dict` fills a missing `verified` with `False` and
     `confidence` with `"unverified"` (`pyrite/schema/provenance.py:24-29`,
     `:96`), and the index writes a missing `verified` as `0`
     (`pyrite/storage/index.py:338`). For a sub-key the KB has declared
     split, #2569 changes that: the model holds no value (not `False`, not
     `"unverified"`); the JSON read leaves the key out of the item in
     `fields` and names its path under `unknown` in the rebuilt-meta key
     (3.6); the rich CLI read prints `unknown`; the index's source `verified`
     column is `NULL`, never `0`; a QA rule or a count of verified sources
     counts it as neither verified nor unverified; a renderer shows no
     badge. On a KB that does not declare the sub-key split, a missing key
     keeps today's meaning. ADR-0047's derived level `unknown` (recorded
     decision 12) is the same rule for claims.
   - **One URL cited twice.** Two citations of one document share a
     `source_ref` and differ in what they take from it (the passage, the
     date), so their hashes differ and each record attaches to the one it
     checked. Position plays no part. Only two items equal in key and in
     hash are duplicates: records for them attach to neither and are
     reported, and a writer refuses to record about either (there is nothing
     to tell them apart by). The way out is to give them different keys:
     for items keyed by `id:`, #2571's `pin-ids` subcommand gives every item
     that shares an `id:` with an earlier one a fresh `id:`, as a reported
     content write; for two sources equal in `url` and content, the author
     removes one (3a.12's `remove`, or an edit of the file).
   - **Edited key or removed item.** When no item has the record's key (its
     URL or `id:` was edited, or the item was removed), the record is
     orphaned: kept, never deleted, never reattached by a guess, left out of
     the rebuilt value, and reported once by `index health`. Reattaching is
     an explicit command (phase 3).
   - **No key.** An item with no key (a claim with no `id:`, a source with
     neither `url` nor `title`) cannot carry split meta. A writer refuses to
     record about it and says so; giving the item an `id:` is a content write
     the author makes (or an explicit pin command, phase 3), never a side
     effect of recording.
   - **A re-created entry** (recorded decision 28). A delete appends a
     `work_log` record with `verdict: "deleted"` (4.3), and that record is a
     boundary: a reader rebuilding an entry's meta reads only records after
     the last such record, in line order (3.2, "Order"). Records before it
     stay in the ledger as history, are never read as the new entry's meta,
     and are listed as history only when asked. Line order is the boundary's
     only order, and it is not enough on its own, so the hash decides what
     is current:
     - **After a git merge**, a record that another clone wrote about the
       old entry can land after the boundary. If it is a check or a review,
       its `value_hash` is the old content's, so it reads as stale against
       the new entry (or attaches, correctly, if the new entry's content is
       exactly what it checked). If it is history (a work log), it is shown
       as history with its `ts`, never as a verdict.
     - **A file deleted by hand** writes no boundary. Its ledger is then a
       ledger with no entry, which `index health` reports. When a conforming
       writer creates an entry whose id has such a ledger and no boundary at
       its end, it first appends the boundary (`verdict: "deleted"`, note
       `entry absent when re-created`), then writes the new entry's records.
       A re-creation by hand, or by a tool that does not, is covered by the
       hash as above.
     - **Entry-level records.** `review`, `verification` and `challenge`
       records about the entry carry the entry's content hash (3.2), so a re-created id
       does not inherit its predecessor's reviews unless its content is the
       one reviewed. Other entry-level records (`work_log`, `pass_log`,
       `comment`, `sweep`, `absorption`) record what happened, not a
       judgement of content; they need no hash and are never presented as a
       current verdict.
   The same rules hold for a record about a whole field (`target:
   field:<name>`): its `value_hash` is the field's, and a mismatch is stale.
5. **Every spelling counts, and checks run on the canonical key.** "The file
   carries key `k`" means any spelling Pyrite reads as `k`: ADR-0051's
   `metadata.k`, and a declared field alias (ADR-0045 decision 8). A
   declaration is resolved to its canonical key before anything is judged:
   the path is parsed by `parse_field_path`, then folded the way a write's
   path is (`pyrite/schema/field_aliases.py:field_at`: a leading `metadata.`
   and an alias name the field they spell). The never-meta check (3a.2) and
   the split-list check (3a.3) run on the folded key, so
   `meta_fields: [metadata.status]`, or `headline` where `headline` is an
   alias of `title`, is refused as `status` or `title` is. A declaration of
   `k` then covers every spelling of `k`.
6. **One home per value per entry.** Where an entry file already carries a
   declared key (in any spelling), the value stays there and a write goes
   where the value is (ADR-0042: a write changes what was asked, where it is),
   until the owner converts it. Where the file does not carry it, new records
   go under `.kb/meta/`. A reader takes the file's key when present, else the
   rebuilt meta, and reports an entry that has both. **For a declared
   sub-key, "carries" is decided per item:** if source 1 carries `verified`
   in the file and source 2 does not, a verdict on source 1 is written in the
   file and a verdict on source 2 is a record keyed to source 2. **A write
   path matches a `[]` declaration** when, after both are resolved (3a.5),
   they have the same segments with each `[]` standing for any one index:
   `sources[0].verified` matches `sources[].verified`. Such a write is
   routed, never refused for its spelling: to the file if that item carries
   the key, else to a record keyed to that item with its `value_hash`. If
   the item has no key or is a duplicate (3a.4), the write is refused with
   the reason. **The order of a check's writes** (recorded decision 23):
   one check that writes some sub-keys to the file and others to records
   (`claims[].outcome` declared, `checked` not) computes `value_hash` once,
   from the item before the check; writes the file's sub-keys first; then
   appends the record (6.7). The hash leaves out every split-list key, so
   the file write does not change it, and the record attaches the moment it
   lands. **Exception, timestamps (recorded decision 14):** `created_at`
   and `updated_at` are stamped in the file where the file carries them, and
   where it does not, nothing is recorded anywhere; the time is derived from
   git.
7. **Phases, each its own ticket, each gated on the opt-in** (recorded
   decision 30). Existing KBs keep working unchanged: an upgrade rewrites no
   file and moves no field, and a KB never converted keeps its automation
   fields in frontmatter, where Pyrite keeps reading and writing them. A KB
   that has not opted in (3a.1) sees none of the three phases.
   1. **Read support.** The `.kb/meta/` spec section and vectors. On an
      opted-in KB, Pyrite reads ledgers, returns rebuilt meta under its own
      key (3.6), rebuilds the index from them, and works with them absent. No
      writer changes. On a KB that has not opted in, Pyrite does not read
      `.kb/meta/` and its reads carry no meta key; if the directory exists
      (another tool wrote it), `index health` says so once, a pure report.
      #2569.
   2. **Pyrite's own writers.** On an opted-in type, new meta from Pyrite's
      automation that the type's effective `meta_fields` names is appended
      under `.kb/meta/`, for every entry whose file does not already carry
      the key (3a.6). Everything else, and every type of a KB that has not
      opted in, is written exactly where it is written today: a task's
      `status_change_log`, `agent_context`, `evidence` and checkpoint text in
      the file, QA assessments as `qa_assessment` entries, review records
      where they are kept today. This needs the ADR-0041 decision-5
      amendment (recorded decision 9). #2570; QA assessments, #2587.
   3. **Conversion of existing data.** One command moves the declared meta
      fields and sub-keys out of entry files into `.kb/meta/`, per field, as
      one change of its own, reporting per field what moved; a conversion with
      nothing declared changes no file. Its inverse writes them back. "Move,
      then inline" returns every file to an equal parsed value, and that round
      trip is a conformance case. It is never run by an upgrade. #2571.
8. **Read shapes change only when the KB opts in; opting in is the
   consent** (recorded decisions 30 and 33). Core and plugin defaults do not
   by themselves change what any read returns. A bounded read (ADR-0034,
   #2568) leaves out only the keys the KB's own `kb.yaml` makes meta, by a
   list or by `defaults`: the author opted in. On a KB that has not, `kb_get`
   keeps returning `created_at`, `updated_at` and `agent_context` where it
   returns them today, and every other shape below stays as it is.
   No shape change here gets a warning release first. CONTRIBUTING,
   "Removing or renaming a public option", protects a caller from an option
   or shape that changes under it on upgrade; here nothing changes on
   upgrade, and the shape changes only when the KB's owner edits `kb.yaml`
   to ask for it, with the opt-in docs in hand. That edit is the notice and
   the consent, and taking it back (removing the key, or the conversion's
   inverse) is the way back. Each change has a changelog line and is in the
   opt-in docs (the spec page and `docs/agent-write-path.md`):
   - **A task's bookkeeping.** On a task type whose list names them, #2570
     writes a task's `status_change_log`, `evidence`, `agent_context` and
     checkpoint text under `.kb/meta/`, and a read returns the rebuilt
     values under the separate key (3.6), not at their old place in
     `fields`. There is no mirror at the old place.
   - **QA assessments** (recorded decision 13). Today `qa assess` returns an
     `assessment_id` that is an entry id (`pyrite/services/qa_service.py:815-826`),
     the MCP tool says it "Creates qa_assessment entries"
     (`pyrite/server/tool_schemas.py:1321`), `get_assessments`
     (`qa_service.py:1012`) reads entries, and `link_qa_assessment` appends
     that id to a task's `evidence` as an entry reference
     (`pyrite/services/task_service.py:1548-1566`). On a KB that has not
     opted in, all of that stays as it is, with no warning. When the
     assessed entry's type names `qa_assessments`, `qa assess` writes a
     `verification` record under `.kb/meta/` instead, `assessment_id` is
     that record's id, and `get_assessments` and a task's `evidence` name
     records; `get_assessments` reads existing entries and new records in
     one shape. It ships with the opt-in, in #2587.
   - **Review records** (recorded decision 8). When the reviewed entry's
     type names `reviews`, a verdict's record is a `review` record under
     `.kb/meta/`; otherwise reviews are kept where they are kept today.
9. **Every conforming tool rebuilds the same value.** Two tools asked for the
   same entry's rebuilt meta return equal values; the vectors are the test.
10. **The meta layout has its own version**, separate from the format version:
    top-level `meta_format_version:` in `kb.yaml`, an integer, absent meaning
    1. A tool that meets a meta layout version it does not know reads content
    as usual, reads and writes no meta, and says so. Content is never refused
    because of meta (recorded decision 15).
11. **Core's default list and `managed_fields` are two facts.**
    `managed_fields` (declared on `Entry`, `pyrite/models/base.py:464`; a
    task's at `pyrite/models/task.py:587-590`) says who may write a key: the
    service, never a caller's field update. `meta_fields` says where the key
    lives. They overlap and are not the same list: `adr_number` and
    `assigned_at` are managed and stay in the file. Core's defaults are
    declared once, on the model, beside `managed_fields`; a test pins that
    every core default is a key Pyrite's own automation writes (a managed
    field, or a timestamp) or one of 3a.1's three writer names. Declaring
    them moves nothing; only a KB's opt-in does (3a.1).
12. **Writing back a bounded read never drops split sub-keys, and never keeps
    a stale one as current** (recorded decisions 21, 22 and 25). A bounded
    read leaves a declared sub-key out of each item (`claims[].outcome`), so
    an agent that reads, edits one item and sends the whole field back does
    not hold those sub-keys. A whole-field update of a field that has
    declared meta sub-keys therefore matches items by their record key
    (3a.4: `source_ref` for a source, `id:` for any other item) and then
    compares each matched item's `value_hash` (3.2), old against new:
    - **Value unchanged** (equal `value_hash`): the item keeps its declared
      sub-keys, in the file if the file carries them there, and its records
      under `.kb/meta/` stay attached. A sub-key the update names explicitly
      is the caller's write and wins.
    - **Value changed** (the hashes differ): the check keys were given on
      the old value, so they are not kept beside the new one. **In 0.27.2
      (#2568), which writes nothing under `.kb/meta/`** (recorded decision
      32), such an update is refused with `META_ITEM_UNMATCHED`, `reason:
      value_changed`, and nothing is written. Its `suggestion` gives two
      ways on: send the update with those sub-keys cleared explicitly (the
      caller's write, `"outcome": null`, which drops the old checks
      knowingly), or `remove` the item by key and `append` the edited one.
      **From 0.28 (#2591)** the update is accepted as follows. The declared
      sub-keys the file carries on that item are removed from the item in
      the file; they are preserved as one meta record under `.kb/meta/`
      (kind `verification`, `data.source_key` and the item's key, the
      removed keys and their values in `data`, and the **old** item's
      `value_hash`), which by 3a.4 reads as stale: kept, reported, never
      presented as current. The item's existing records go stale by the same
      hash rule, with nothing to move. The update's result names each such
      item under `stale_meta` (`field`, `key`, the sub-keys, the record
      `id`). A sub-key the update sends with a value different from the
      stored one is the caller's new check and is written; one it sends
      equal to the stored value, beside a changed value, is an echo of the
      old check and is treated as not sent.
    - **Several existing items share the key**: the update's item matches the
      one with the same `value_hash`; if that does not single one out, the
      item is unmatched with reason `key_ambiguous` (below).
    - **An existing item that carries declared meta sub-keys (in the file, or
      as live records) and that no item of the update matches refuses the
      whole update** with error code `META_ITEM_UNMATCHED` (category
      `VALIDATION_FAILED`). Nothing is written. The error names the field
      and, per unmatched existing item, its key, the sub-keys that would be
      lost, and a `reason`, which tells the dead ends apart (0.27.2 adds
      `value_changed`, above, until #2591):
      - `key_not_in_update`: no item of the update has that key. The
        `suggestion` gives the item-level `remove` that drops it, ready to
        run, for example `pyrite update c1 -k <kb> --remove
        'claims={"id": "k1"}'` (MCP and REST: the same `remove` argument,
        `{"claims": {"id": "k1"}}`); then the whole-field update is sent
        again.
      - `key_ambiguous`: several existing items share the key and the
        update's item singles out none of them. The `suggestion` names the
        way out: give the items distinct `id:`s with #2571's `pin-ids`
        subcommand (`pyrite kb meta pin-ids -k <kb> --entry c1 --field
        claims`), or remove the one meant with `remove`, sending the keys
        that tell them apart from an unbounded read (#2568's `--fields claims`, or its full flag).
        Before #2571 ships (0.28), the error names `--unset 'claims[<i>]'`,
        by index, for a field that allows it.
    - **Item-level `remove` matches by record key** on a field with declared
      split sub-keys, not by whole-item equality
      (`pyrite/storage/file_operations.py:278-279`, `_remove` `:1842-1853`,
      which today finds nothing when the caller's item lacks the omitted
      sub-keys, and answers `done`). The caller's item gives the key (`id`;
      for a source `url`, else `title`). Every other key the caller's item
      carries must equal the stored item's, split-list keys included when
      given; keys it leaves out are not compared. Then:
      - one stored item matches: it is removed, and the result names it
        under `removed` with the declared sub-keys the file carried on it.
        In 0.27.2 (#2568) those sub-keys are reported and dropped with the
        item; nothing is written under `.kb/meta/`. From 0.28 (#2591) they
        are preserved as one record, as above (orphaned by 3a.4 unless the
        key is used again), and `removed` names the record `id`; the item's
        existing records stay;
      - several match and they are equal in every key, split-list keys
        included: the first in file order is removed (they cannot be told
        apart);
      - several match and they differ: refused, `META_ITEM_UNMATCHED` with
        reason `key_ambiguous` and the way out above;
      - none matches: nothing is written, the result is `"outcome":
        "nothing"` (CLI exit 1) and names the field and key under
        `not_found`. It is never `done`.
      A caller's item with no key is matched by whole-item equality as
      today, and a miss is reported the same way, never as `done`.
    - **Sources.** `sources` is refused as a whole-field set on update, and so
      is any path under it, such as `--unset 'sources[0]'` (`VALIDATION_FAILED`,
      rule `managed`, `pyrite/services/kb_service.py:209-218`), so this rule's
      whole-field half never reaches a source in Pyrite. The agent's path for
      a source is item-level: `--append 'sources={...}'` adds one;
      `--remove 'sources={"url": "<url>"}'` drops one by key, as above;
      changing a source's citation is that remove, then the append of the
      corrected item, in a second update (the corrected item's records
      attach again only if its content is what they checked). On a KB that
      declares a `sources[]` sub-key, the `managed` refusal for `sources`
      names this path in its `suggestion`; on any other KB the refusal is
      today's, word for word (decision 1's invariant). A check
      sub-key is written by the check's own command, never by a field
      update.
    Items with no declared sub-keys, and fields with no declared sub-keys,
    follow today's whole-field and `remove` rules unchanged, and so does
    every field of a KB that has not opted in. **The rule ships in two
    halves** (recorded decision 32). #2568 (0.27.2) ships the file's own
    sub-keys: matching by key, `value_hash` and its vectors, the unchanged
    case, every refusal (`value_changed` included), `remove` by key and the
    sources path. It writes nothing under `.kb/meta/`, so it does not wait
    on this ADR's acceptance or the ADR-0041 decision-5 amendment. #2591
    (0.28) replaces the `value_changed` refusal with the stale record and
    `stale_meta`, and keeps a removed item's sub-keys as a record; it is the
    first writer of a ledger line from this rule, so it carries the ledger
    naming and the envelope and needs the amendment (recorded decision 9).
    #2569 and #2570 extend the rule to sub-keys held as records.

**Fields the declaration does not settle by default**, classified so no
reader has to guess (checked on `dev` at `4c0f57c3`):

| Key | Default | Why |
|---|---|---|
| `provenance` (`pyrite/models/base.py:73`, `pyrite/schema/provenance.py:211-227`) | content | Who wrote an entry is content (principle 5, as amended keeps "or who wrote it"), and a person may write it. A KB may split sub-keys such as `provenance.agent_confidence`. |
| encyclopedia `review_status`, `quality` (`extensions/encyclopedia/src/pyrite_encyclopedia/preset.py:30-31`) | content | A person sets them, and they gate publication (`validators.py:16-27`). |
| `_schema_version` | never meta | 3a.2. |
| `lifecycle` | never meta | 3a.2. |
| task `evidence` (`task_service.py:1566`) | core default: meta once the type opts in, in the file until then | It records what an agent cited while working. Its entry ids are indexed as references from meta, labelled so; an author's own references go in `links`. |
| `qa_assessment` entries (`pyrite/models/core_types.py:328`) | read as today | New assessments are meta records once the assessed type opts in (`qa_assessments`, recorded decisions 13 and 30); until then, and on every KB that has not opted in, they are entries as today. Existing entries move only by conversion. |

### 4. Ids are stable

1. **`id:` is the identity.** A file that carries `id:` has exactly that id, in
   every tool, compared as an exact string. The filename, the folder and the
   title do not enter into it.
2. **An id may contain `/`** (ADR-0042 decision 5). No segment may be empty,
   `.`, `..` or `-`, or start with `.`; `\` and NUL are refused; the path built
   from the id stays inside the KB. **Known gap in Pyrite:**
   `_validate_entry_id` (`pyrite/storage/repository.py:569-585`) still refuses
   every `/`. It is ticketed (#2578) and listed in Pyrite's known-gaps
   file, as the id-less cases are; the format does not adopt it.
3. **No tool changes an id** except a command whose stated purpose is to rename
   one. Opening, indexing, converting and upgrading change no id. A converter
   that would change one reports it and stops. A rename carries the entry's
   ledger with it as part of one write (one change set on a `landing: review`
   KB). The order makes an interruption visible, never lossy: write the
   ledger under the new id, move the entry file, then remove the old ledger.
   Interrupted, it leaves a ledger with no entry, which `index health` reports;
   it never loses one. A delete appends a `work_log` record with
   `verdict: "deleted"` and keeps the ledger (git keeps the rest); a deleted
   entry's ledger is not reported as an orphan. That record is a boundary: an
   entry later created with the same id reads none of the records before it
   (3a.4).
4. **A file with no `id:`** is identified by its path relative to the KB root,
   without `.md`, with `/` separators (ADR-0042 decision 5), and is reported
   as missing one. That is the contract, and a path id in a subfolder contains
   `/` (`posts/intro`), which 4.2 allows. Pyrite's code still derives a title
   slug here (`kb/design.md`, "Where the code does not match yet"); this is a
   **known gap in Pyrite, to close in 0.28** (#2579), and the format
   does not adopt it. Until the switch ships, an id-less file's id is **not
   portable**: the portable KB is one whose ids are pinned (`pyrite ids pin`).
   **The switch reaches KBs that never opted in to anything**, so it is not
   a meta behaviour and the opt-in does not gate it (decision 1); it gets a
   release of notice instead (recorded decision 31):
   - **0.27.2 announces it.** A changelog row under `deprecated` names 0.28
     and the two commands below; `index sync` and `index health` say once,
     on a KB with id-less files whose id would change, how many there are,
     that 0.28 changes them, and to run `pyrite ids pin` (a report: no
     data and no exit code changes).
   - **0.27.2 gives the dry run.** `pyrite ids missing` lists, per id-less
     file, the id it has today and the path id it takes in 0.28, and marks
     the ones that differ (additive JSON keys; its exit codes are
     unchanged). `pyrite ids pin --dry-run` already writes nothing and shows
     each line a file would gain.
   - **The one-time conversion already exists:** `pyrite ids pin` writes
     each id-less file's current id into it as an explicit `id:` line and
     changes no other byte (`docs/pinning-entry-ids.md`). A pinned file's
     id does not move in 0.28.
   - **0.28 switches** (#2579): an id-less file's id is its path.
   A tool must not persist a derived id into any *other* file (a link, a
   ledger under `.kb/meta/`) unless that id is pinned in its own file first.
5. **Duplicates.** Two files with one id: the file whose KB-relative path
   (`/` separators, as written on disk, no Unicode normalisation) sorts first
   by its UTF-8 bytes holds the id, and the duplicate is reported loudly
   (ADR-0038, decided 2026-09-26). A read by a duplicated id never silently
   picks one without the report.

### 5. Type names are stable

1. **`type:` is an exact string.** `timeline_event` and `timeline-event` are
   two types. No tool normalises a type name on read, on write or on
   conversion, except by a command whose stated purpose is to rename a type,
   as one change of its own.
2. **A missing `type:`** reads as `note` and is reported.
3. **A type `kb.yaml` does not declare** is read, indexed and reported. It is
   never a reason to refuse a read. A filter on a type name that matches
   nothing declared and nothing on disk says so; it is not an empty success
   (#2576).
4. **Type-name aliases, when added (#59), are declared in `kb.yaml`** on the
   type they point to, are additive, and rewrite no file, as field aliases
   already are (ADR-0045 decision 8).

### 6. Writes by any tool

ADR-0042 is Pyrite's rule. The contract asks the same of any conforming
writer, in the form another tool can be tested on:

1. A one-field change produces a diff of that field's lines.
2. A change that is already true writes nothing.
3. **Opening is not writing.** Registering, indexing, searching and reading a
   KB leave `git status` clean, `.kb/meta/` included.
4. **Strictness is opt-in.** A tool does not refuse a write only because the
   file or the KB carries a key the schema does not declare. A KB may ask for
   that in `kb.yaml`; it is never the default.
5. A value's spelling is not changed as a side effect: a number stays a number
   (`priority: 7` is not rewritten as a label), a list stays the list it was.
6. **Recording meta is not editing content.** Appending a meta record leaves
   the entry file byte-identical.
7. **A write with both parts orders them.** Where one operation changes
   content and records meta about it (a review verdict moves `status` and
   records the review), the content write is judged and made first and the
   record is appended only after it succeeds, as one write (one change set on
   a `landing: review` KB). Interrupted between the two, the content change
   stands without its record; a record never stands without its content
   change, and a lost compare-and-set records nothing.

### 7. `kb.yaml` and the format version

1. **`kb.yaml` is optional.** A directory of Markdown files with none is a
   format-1 KB with no declared types (principle 1). A tool that requires
   `kb.yaml` to open a KB is not conforming.
2. **The version key is top-level `version:`, an integer.** Absent means 1.
   `schema_version` keeps its present meaning, the KB author's own revision
   counter, and is not the format version. A type's own `version:` (entry
   migrations) is unchanged. `meta_format_version` (3a.10) is the meta
   layout's. The spec page says which is which.
3. **Additive changes do not bump the version.** A new optional top-level key,
   type key or field key is format 1 as long as a reader that ignores it still
   reads every entry correctly. Unknown keys are ignored on read, **preserved
   on rewrite**, and reported once by `index health`, not on every command
   (#2574). The meta declaration (3a.1) is such a key.
4. **The version is bumped only when an older reader would misread the
   files.** Moving a content key, changing how an id or type is determined,
   or changing the meaning of an existing key are bumps.
5. **A reader that meets a version it does not know refuses, clearly, for
   reads and writes alike.** That is a higher integer, or a `version:` that is
   not a positive integer (`"1.0"`, `1.5`, `true`, `0`). A quoted `"1"` is a
   string, not an integer, and is unknown too: one spelling of the version is
   accepted, so two tools cannot disagree on what a value means. Nothing is read,
   nothing is written, and the refusal names the value found and the highest
   version this tool reads. Reading "the subset it understands" is rejected:
   under rule 4 a higher version means exactly that the subset would be
   misread, and a partial read that looks complete is the failure this ADR
   exists to prevent. Because additive keys never bump the version, refusals
   stay rare. **In Pyrite this is one change, in 0.28** (#2573; recorded
   decision 33): a KB whose `version:` Pyrite does not know is refused with
   that message. No release warns first: such a KB exists only where an
   author or another tool wrote a `version:` other than 1, and the refusal
   is the clear message. #2572 (the 0.27.2 warning) is superseded.
6. **Field type names are a closed, documented list** (`text`, `number`,
   `date`, `datetime`, `checkbox`, `select`, `multi-select`, `object-ref`,
   `list`, `tags`, `object`). A name outside it is read as `text` and reported
   (#2575). A tool may accept synonyms on read; it writes only listed names
   into a format-1 `kb.yaml`.
7. **`kb.yaml` is the author's file.** A tool that edits it changes the keys it
   was asked to change and keeps the rest (Pyrite's `_save_kb_yaml` keeps
   unknown keys; it re-serialises the document, which is a known gap against
   ADR-0042 and not made worse here). No tool replaces `kb.yaml` wholesale
   outside a command whose stated purpose is to convert it.
8. **`read_only`.** The operator's registry flag is the rule
   (`knowledge_bases[].read_only`, enforced by `KBConfig.refuse_writes`). A
   `read_only: true` in `kb.yaml` is the author's request and may only add a
   restriction: a KB is read-only if either says so. Pyrite reads only the
   registry's flag today (`pyrite/config.py:89`); honouring the `kb.yaml` key
   is #2577.

Other additive ideas (a `state_machine` per type, which Pyrite already reads;
protocol bindings; id templates; declared inverse relations; orient profiles)
are not format changes. Each can arrive as an optional format-1 key, by its
own ticket, when Pyrite has a use for it.

### 8. The conformance suite is the mechanism

1. **Fixture KBs.** A directory of small KBs, each with a manifest of expected
   results as plain JSON. No fixture contains real names or real reporting;
   they are synthetic. The set, at minimum:
   - `hand-written`: no `kb.yaml`, files made in an editor;
   - `typed`: a `kb.yaml` with declared types, links, sources, claims;
   - `hugo-shaped`: dated ids (`2026-01-01--slug`), `_index.md`, sources in
     frontmatter, as a published timeline KB is laid out;
   - `spellings`: BOM, CRLF, comments, quoting styles, YAML 1.1/1.2
     differences, anchors and merge keys (seeded from
     `tests/fixtures/roundtrip/`);
   - `identity`: id differs from filename, id-less files, ids with `/`,
     duplicate ids, two ids that differ only in letter case;
   - `types`: `_` and `-` type names side by side, a missing type, an
     undeclared type;
   - `kb-yaml`: unknown keys, an unknown field type, no version, `version: 1`,
     `version: 2`, `version: "1.0"`, `version: "1"`, a meta declaration with
     sub-keys on the split lists, and declarations the tool must refuse: a
     never-meta key whole, a sub-key off its field's split list
     (`sources[].url`), and a never-meta key in another spelling
     (`metadata.status`);
   - `meta`: a populated `.kb/meta/`, a file elsewhere under `.kb/`, split
     sources and claims, an orphaned record, a stale record (a claim's
     `value` edited under the same `id:`), two sources citing one URL, a
     deleted-then-recreated id, and entries that also carry legacy automation
     keys in frontmatter.
   Each fixture's manifest records, as JSON, the `meta_fields` declarations
   its `kb.yaml` makes and the expected answer for each, `accepted` or
   `refused` with the reason class, so the runner can check declarations
   without parsing YAML (8.4).
2. **Levels.** A tool states the level it passes.
   - **L0 Read.** For every entry file: the id, the type, the frontmatter
     mapping (as the manifest records it under decision 2's YAML reading), the
     body's bytes, the links. Refusals match the manifest, where a case marked
     "may refuse" passes either way. **Every fixture is also read with
     `.kb/meta/` deleted, and the content answers are equal**: decision 1's
     invariant as a test. **Declarations:** the runner checks each manifest
     entry marked `accepted` against the never-meta list and the split lists
     (3a.2, 3a.3), read from `conformance/meta-lists.json`, and fails the suite if one breaks them, so a fixture cannot
     rely on a declaration the contract refuses. The adapter reports each
     declaration's answer, and the runner compares it with the manifest:
     the `kb-yaml` fixture's declarations marked `refused` pass when the tool
     refuses them, and fail when it accepts them.
   - **L1 Open.** Register, index, list, search and read every fixture, with
     `.kb/meta/` present and with it absent; `git status` is clean afterwards,
     including `kb.yaml` and `.kb/`, and nothing reports an error for the
     missing directory.
   - **L2 Write.** A table of operations (set, append, remove, unset, replace
     body, rename, delete, record meta), each with the expected state
     afterwards. Entry files are compared by bytes. The adapter's `apply`
     takes a fixed clock and actor; under them, ledger lines are compared by
     bytes too. A tool that cannot fix its clock or actor declares so, and its
     ledger lines and any stamped timestamp line are compared by parsed value
     with `id`, `ts` and `author` masked. Create is compared by re-reading, not
     by bytes: create is the one place a tool chooses spelling (ADR-0042
     decision 13).
   - **L3 Round trip.** Tool A applies the L2 table; tool B then passes L0 and
     L1 on the result, and the reverse.
3. **The outside-reader check.** A reader of about fifty lines that knows only
   "split the frontmatter, parse YAML" extracts the contract keys from every
   entry file. It parses with PyYAML's `safe_load`, the YAML 1.1 reader most
   scripts use, and it is its own script with that one dependency, run in the
   same CI job as the runner, not part of the stdlib-only runner. Its output is
   recorded before and after each tool opens, writes to, upgrades or converts
   a fixture. The two must be equal for every file the operation did not name,
   and, for a meta conversion, equal on every key that is not declared meta.
   This stands in for every site generator and script the project will never
   see, and it is the check a migration that moved content out of frontmatter
   would have failed.
4. **How a tool is run.** The runner is one stdlib-only Python script that
   imports nothing from Pyrite and parses no YAML: it compares the adapter's
   JSON with the manifests' JSON. What it knows of a fixture's `kb.yaml`
   comes from the manifest's JSON copy of the declarations (8.1); the
   adapter, which does parse `kb.yaml`, is what shows the copy matches the
   file, by answering each declaration as the manifest expects. It drives a
   tool through a small adapter, an executable that answers `read`, `list`,
   `declarations`, `open` and `apply` with JSON on stdout
   (`conformance/ADAPTER.md` specifies them). Pyrite's adapter wraps its CLI and lives beside the fixtures. A
   second implementation writes its own. The runner compares answers with the
   manifests.
5. **Known gaps are a shrinking list.** Each adapter may ship a list of
   fixture cases it does not pass yet, each with an issue number. The list may
   only shrink (ADR-0054's rule). Pyrite's starts with the id-less cases
   (decision 4.4), the ids-with-`/` cases (4.2), the read-defaults cases until
   #2402 slice 2 lands, and the meta cases until phase 1 (3a.7) lands.
6. **Where it lives.** In this repository, under `conformance/`, named for the
   format rather than for Pyrite, and run in CI on every pull request at L0 to
   L2 for Pyrite. The fixtures and runner carry no Pyrite dependency, so the
   directory can become its own repository when a second implementation needs
   to vendor it. L3 runs wherever two conforming tools are installed; it is not
   a gate on Pyrite's pull requests.
7. **Meta vectors are part of the same suite.** The `.kb/meta/` cases are
   language-neutral JSON files of `{input, expected}` under
   `conformance/meta/`, one directory per class: `filename/` (id to ledger
   name, both forms, 180 and 181 bytes, `%` and `/`, non-ASCII, an id whose
   direct form ends in `--h` and 32 hex digits, a `%2f` name that is not
   read, a case-only pair), `parse/`
   (ledger lines to records, blank and malformed lines skipped, a line
   repeated by a merge read once), `hash/` (YAML values to their JCS bytes
   and `value_hash`, and the values that cannot be hashed: `012`, `0o7`,
   `0x1F`, `1e3`, `1.0`, `-0.0`, `yes`, `~`, a date, a datetime with an
   offset, a quoted date-like string, a key order where UTF-16 and code
   point order differ, escapes and a control character, an integer of
   2^53, and refusals for `.inf`, `.nan`, a datetime without an offset and
   `1:` and `true:` keys; an item hashed with and without its split-list
   keys, and with and without a declaration, giving one hash; an entry's
   content hash with `status` changed and with the body changed),
   `rebuild/` (records to field values, ordering, orphans, stale records,
   one URL cited twice, the deletion boundary, a merge that puts an old
   check after the boundary, a hand delete), `convert/` (frontmatter and
   declarations to records, untouched keys byte-identical) and `inline/`
   (move-then-inline round trips). They are written once and shared; no tool
   keeps a private copy of the rules.
8. **A format change is a fixture change first.** A pull request that changes
   what Pyrite reads or writes on disk changes a manifest in the same pull
   request, and the manifests are protected goldens (`tests/pins_surface.py`,
   kind `goldens`).

## Decisions recorded on the proposal

Taken by the maintainer on 2026-12-17 and written into the decisions above:

1. **Content in the file, meta beside it** (correction of 2026-12-17,
   replacing the earlier "entry file canonical; an opt-in second format for
   heavy KBs"). The split is the design rule for every KB; Pyrite's own
   automation writes new meta beside the file; which fields are meta is
   declared; the rollout is read support, then writers, then conversion;
   existing files are not rewritten by an upgrade (decisions 1, 3, 3a).
2. **`sources`** cited by the text are content; verification records about
   them are meta (decisions 2 and 3a.3).
3. **Versioning meta is ordinary git.** "If you want that metadata versioned
   keep the sidecar in git, if not gitignore it." Pyrite has no setting for it
   and works either way; the choice is one `.gitignore` line for `.kb/meta/`
   (decision 3.3).
4. **The version key** is top-level `version`. `schema_version` keeps its
   current meaning (decision 7.2).
5. **A version the reader does not know** is refused for both reads and
   writes, in 0.28 (decision 7.5). Revised by decision 33: the 0.27.2
   warning release is dropped; the refusal is one change (#2573).
6. **Id-less files.** The contract states ADR-0042's path rule; today's
   title-slug behaviour is a known gap in Pyrite, to close in 0.28 (decision
   4.4), after a release of notice in 0.27.2 (decision 31).
7. **The suite** lives in `conformance/` in this repository, with no Pyrite
   dependency (decision 8.6).

Recorded 2026-12-17, the maintainer answering "as recommended" on each
conflict with an accepted ADR, a proposed ADR or merged behaviour, and revised
the same day by his decisions on the cold read (16 to 19) and on the second
cold read (20 to 22), on the third (23 to 28), and after it (29 to 33).
Line numbers were
read on `dev` at `4c0f57c3`.

8. **Review records are meta records** (kind `review`) under `.kb/meta/`, for
   software-kb and core QA reviews alike. This supersedes the in-file
   `reviews` list of ADR-0029's 2026-12-14 amendment
   (`kb/adrs/0029-libraries-kb-lifecycles-and-runtime-state.md:276-305`), and
   #2373's one entry file per review (decided 2026-12-15); ADR-0029's amendment carries a
   dated note of this supersession (made on acceptance, 2026-12-18). The amendment's aim, a review that survives a clone, holds
   whenever `.kb/meta/` is committed, which a team that wants reviews
   versioned does. The in-file status a reader sees is the item's own
   `status`, which a verdict moves and which stays content. Writing a review
   no longer changes the reviewed file, which removes #2373's stale-hash
   problem. A verdict follows decision 6.7: the status change, judged by the
   compare-and-set, then the record, appended only after the compare-and-set
   is won. Rejected: a second short review key in frontmatter (it duplicates
   `status`), and keeping the amendment (the bloat this ADR exists to stop).
   **Gated on the opt-in** (revised by decision 30): a verdict is a
   `review` record under `.kb/meta/` when the reviewed entry's type names
   `reviews` in its effective `meta_fields` (`defaults` includes it). On a
   type or KB that has not opted in, reviews are kept where they are kept
   today: in the index only (#2362's report), with no warning release
   (decision 33). So #2362 closes for opted-in KBs only; whether a KB that
   never opts in should also get reviews that survive a clone, and where,
   is the maintainer's call, recorded on #2362.
   **The rollout runs one way:** #2570 builds the shared record writer;
   #2474 (software-kb reviews) and #2373 (core QA reviews) are reworked to
   write through it and depend on #2570, not the reverse. **#2362**
   (labelled 0.27.1: reviews lost on clone) therefore closes with #2570's
   review slice in 0.28, not in 0.27.1; this is said on #2362, whose label is
   the maintainer's to move. #2373 (labelled 0.27.2) now depends on #2570
   (0.28); its label is the maintainer's too. Whether #2570 ships its review
   writer as its first slice, so #2362 closes early in 0.28, is the
   maintainer's call.
9. **ADR-0041 decision 5 and `kb/design.md` principle 5 are amended** in the
   pull request that accepted this ADR (2026-12-18), with a dated note. The amended
   principle keeps both halves: "Pyrite keeps no record outside the KB's files
   about what is in an entry or who wrote it. Records about an entry,
   including who did what to it (a review, a transition, a check), are meta
   records under `.kb/meta/`, which are KB files; they are never the only copy
   of content, and the index is never the tiebreaker." Authorship that is
   content (a byline, `author`, `provenance` a person wrote) stays in the
   entry file (`kb/adrs/0041-a-kb-is-files-any-tool-can-use-pyrite-is-additive.md:103-105`;
   `kb/design.md:47-50`). The standard
   `kb/standards/pyrite-is-a-guest-in-state-it-does-not-own.md` (property 1,
   "record nothing outside it") gets a dated note in the same pull request:
   `.kb/meta/` holds records about entries in the KB's own format, and Pyrite
   never consults one to decide what a file holds or who owns an entry in a
   host file. Principle 4 needs no amendment: derived values stay in the index
   (decision 1). The amendment is made; phase 2 may proceed.
10. **The task protocol's bookkeeping is meta and moves in phase 2** (#2570):
    `status_change_log` (`pyrite/services/task_service.py:317`,
    `:1776-1792`), `evidence` (`:1506-1509`, `:1566`), checkpoint text, today
    appended to the body (`:1486-1493`), and `agent_context` (`:1495-1505`),
    each as `work_log` records under `.kb/meta/`. **Only on a task type that
    has opted in** and whose effective list names them (`defaults` names
    all four; revised by decision 30); on every other task, and every task
    of a KB that has not opted in, they are written in the file as today.
    Existing tasks keep theirs in the file until converted (3a.6). Reads
    follow 3a.8: no mirror at the old place (decision 33).
11. **`status`, `assignee` and `assigned_at` stay in the file; lease state
    stays in the database** (revised by decision 19). `claim_entry`
    (`pyrite/services/kb_service.py:5021`) judges its compare-and-set on the
    file's bytes, which is how two clones see one claim through git.
    `assigned_at` is part of that claim, read by the Assignable index column
    and `find assigned` (`pyrite/models/protocols.py:22-30`). Lease expiry and
    renewal are runtime state: they live in the database's state tables
    (ADR-0029 §4, #1487), never in a file and never under `.kb/`.
12. **ADR-0047 is amended before its acceptance** (replaced by decision 17's
    wording). A claim's assertion (`id`, `type`, `value`, `qualifier`, `span`,
    `url`) and a correction's published text (`date`, `was`, `now`, `why`)
    are content and always stay. A claim's `outcome`, `checked`, `read`,
    `found_by` and `verified_by` may be split out as sub-keys (3a.3), keyed by
    the claim's `id:` (3a.4). A correction is never split: its split list is
    empty (recorded decision 20), so its `found_by` and `verified_by` stay in
    the file with its published text, and it needs no `id:`
    (`kb/adrs/0047-claims-are-content-pyrite-checks-them-deterministically-verifiers-are-callers.md:57-73`).
    **Absent meta is unknown, not false.** A KB that ignores `.kb/meta/`, or a
    fresh clone without it, has unknown claim outcomes. ADR-0047's derived
    verification level then reads as `unknown`, a level the amendment adds to
    ADR-0047's vocabulary, not `reported`; the
    `status_exceeds_claims` rule does not fire and `qa fix` does not lower
    `status` on unknown outcomes; and rule 5(a) (a verdict signed by the
    finding's `found_by` is refused) refuses when `found_by` is unknown, since
    it cannot show the signer is someone else. KBs that carry these keys in
    frontmatter keep them there until converted. The amendment has its own
    backlog item.
13. **New QA assessments are meta records under `.kb/meta/`**, not new
    `qa_assessment` entries (`pyrite/services/qa_service.py:758-826`;
    `pyrite/models/core_types.py:328`), **when the assessed entry's type has
    opted in** and names `qa_assessments` (revised by decisions 30 and 33:
    no 0.28 warning and 0.29 switch; the switch ships with the opt-in,
    #2587). On a KB that has not opted in, `qa assess` writes entries and
    returns their ids as today, with no warning. Existing `qa_assessment`
    entries are still read, and move only by conversion.
14. **Timestamps stay where present; nothing new is recorded.** Core declares
    `created_at` and `updated_at` meta by default. Where a file carries one,
    it stays and is stamped there as today (`pyrite/storage/entry_writer.py:101`;
    ADR-0042 decision 7, unchanged); where it does not, Pyrite records
    nothing and derives the time from git (principle 4). This is the stated
    exception to 3a.6.
15. **The meta layout has its own version**, separate from the format
    version: `meta_format_version` in `kb.yaml`. An unknown layout is read as
    content only, with no meta read or written (3a.10). The declaration key
    is `meta_fields`.

Taken by the maintainer on 2026-12-17 on the cold read's blocking findings:

16. **Never-meta keys, and the author's line** (B1). `id`, `type`, `title`,
    the body, `links`, `tags`, `date`, `status`, `summary`, `sources`,
    `claims` and `corrections` can never be declared meta. Checked against
    core and extension schemas, `aliases`, `assignee`, `lifecycle` and
    `_schema_version` are added, each with its reason (3a.2); `assigned_at`
    joins `assignee` in round 5, because recorded decision 11 already keeps
    it in the file as part of the claim. Beyond the list,
    the KB author decides where the split between content and meta lives,
    through `kb.yaml`; core and plugins give defaults and the author's
    declaration governs. The conformance suite checks that no never-meta key
    is declared meta, and (decision 20) that no sub-key off a split list is.
    **The invariant:** the never-meta keys, and anything the
    author has not declared meta, are always in the file (decision 1).
17. **Splitting a field** (B2). Part of a field may be content that stays in
    the file and part meta that goes to `.kb/meta/`: a source's citation
    (`url`, `title`, publisher) stays, and its `verified`, `verified_by`,
    `archive_url` and `confidence` may go. The KB author declares the split by
    sub-key, `sources[].verified` (3a.3); the spelling is the field-path
    syntax writes already use, so one parser reads both. Records are keyed to
    the item they describe by a stable key, with a stated rule for an edited
    or removed item (3a.4). A never-meta field is split only by sub-key; the
    citation or assertion itself always stays. For claims: the assertion
    stays; `outcome`, `checked`, `read`, `found_by` and `verified_by` may be
    split out (decision 12 as rewritten). Bounded by decision 20's closed
    lists, and keyed with decision 22's `value_hash`.
18. **Ids with `/`** (B3). The contract states ADR-0042 decision 5's rule
    (4.2). Today's `_validate_entry_id` is a known gap, treated as the id-less
    files are, with a ticket.
19. **No state directory** (B4). Leases and task-runtime state stay in the
    database (ADR-0029 §4 holds), and derived values are recomputed into the
    index (principle 4 holds). `.kb/` holds meta records only, so the commit
    or ignore choice is about one directory, `.kb/meta/`. Decision 11 is
    revised to match.

Taken by the maintainer on 2026-12-17 on the second cold read's blocking
findings:

20. **Closed split lists for never-meta fields** (X1). Each never-meta field
    has a closed list of check sub-keys that may be split out; nothing else
    in that field may be. `sources[]`: `verified`, `verified_date`,
    `verified_by`, `archive_url`, `confidence`. `claims[]`: `outcome`, `checked`, `read`,
    `found_by`, `verified_by`. Every other never-meta field (`links`, `tags`,
    `aliases`, `corrections` and the rest) has an empty list. An entry is
    added only where core or an extension schema shows a real check key, with
    its reason; `sources[].verified_date` was added on that rule (3a.3) and
    is kept (decision 24). A declaration naming any other
    sub-key of a never-meta field is refused, and L0 checks every fixture's
    declarations against the lists. Decision 1's invariant holds because of
    the closed lists, not independently of the declaration.
    **Widened 2026-12-29** (#3021, #3022): the rule holds for every list,
    never-meta or not, and a plugin may define a split list for any list in
    its own types, never for one of core's (3a.3).
21. **Writing back a bounded read** (X2). A whole-field update of a field that
    has declared meta sub-keys preserves those sub-keys, matching items by
    their record key (`source_ref` for a source, `item_id` for any other
    item). If an existing item that had meta sub-keys cannot be matched to an
    item of the update, the update is refused with `META_ITEM_UNMATCHED`; it
    never drops them silently (3a.12). This is in #2568's acceptance, which
    stays in 0.27.2, with a test that reproduces the cold read's probe.
    **Revised by decision 25:** the sub-keys are kept only on an item whose
    `value_hash` is unchanged, so the probe's update (`value` 7 to 8) no
    longer keeps `outcome` and `checked` beside `8`; they become a stale
    record, and the update reports it.
22. **Staleness** (X3). A record about a list item or a field carries
    `value_hash`, the hash of the value it checked (3.2). When the current
    value's hash differs, the record is stale: reported, and never presented
    as current. Re-created ids and reused keys are covered the same way, with
    the delete record as the boundary for a re-created entry. Two citations
    of one URL are told apart by their hashes; two items equal in key and
    hash are duplicates and are reported (3a.4). Corrections are never-meta
    with an empty split list, so they need no record key.

Taken by the maintainer on 2026-12-17 on the third cold read (Y1, Y2, S1 to
S6) and on the three calls left open by round 5:

23. **`value_hash` is fixed across tools** (S1, S2). It is `sha256:` over the
    RFC 8785 (JCS) canonical JSON of the checked value, read under decision
    2's YAML 1.2 core schema, with a stated mapping from YAML scalars to JSON
    (non-finite numbers and datetimes without an offset cannot be hashed,
    dates are strings) and conformance vectors for each case (3.2, 8.7). The
    hash leaves out every key on the field's closed split list, not the
    author's declaration, so editing `kb.yaml` never makes a record stale,
    and a check that writes to both the file and a record has one order
    (3a.6). Records that make up a whole meta field are history, `target:
    entry`, with no hash (3.2).
24. **The three round-5 calls.** `sources[].verified_date` stays on the
    split list: it is the date of the `verified` verdict (3a.3). On a KB that
    splits `claims[].found_by` but does not commit `.kb/meta/`, verdicts
    judged against an unknown `found_by` are refused (ADR-0047's rule 5(a);
    3.3; decision 12 unchanged). The KB author's `meta_fields` list replaces
    the defaults; the author restates the ones they keep, and `orient`,
    `kb_orient` and `index health` show any left out (3a.1).
25. **Write-back meets staleness; the escape hatch works** (Y1, Y2, S3). A
    whole-field update keeps an item's split sub-keys only when that item's
    `value_hash` is unchanged. When the value changed, the old check keys
    are removed from the item in the file, preserved as a meta record that
    reads as stale (kept, reported, never presented as current), and the
    update reports it. This makes decisions 21 and 22 agree. Item-level
    `remove` on a field with declared sub-keys matches by record key, not by
    whole-item equality, and a `remove` that finds nothing says so.
    `META_ITEM_UNMATCHED` names the exact `remove` to run, with an example,
    and tells "key not in the update" from "key ambiguous", whose way out is
    distinct `id:`s through #2571's `pin-ids`. For `sources`, which a
    whole-field set and `--unset 'sources[0]'` refuse as managed, the
    agent's path is item-level append and remove by key (3a.12). #2568
    stays in 0.27.2 and its acceptance gains an end-to-end test that
    follows the error's own advice to a successful update. **Revised by
    decision 32:** 0.27.2 refuses the changed-value case (`value_changed`)
    and drops a removed item's sub-keys with a report; the stale record and
    the record on `remove` are #2591, in 0.28.
26. **Unknown is never false** (S4). A split sub-key with no value in the
    file and no attached record reads as unknown or absent on every
    surface; `Source`'s defaults (`verified: False`, `confidence:
    "unverified"`) do not fill it in, and the index column is `NULL` (3a.4,
    #2569).
27. **`data.source_key`** (S5). The record key's field name keeps the
    spelling already in use, `data.source_key`, in this ADR and in #2569 to
    #2571; round 5's `data.field` is reverted.
28. **The deletion boundary has an order** (S6). Line order in the ledger;
    a merge can reorder lines, so what is presented as current rests on
    `value_hash`, which `review`, `verification` and `challenge` records
    about the whole entry now carry over the entry's content. A writer that
    re-creates an id whose ledger has no closing boundary (a hand delete)
    appends one first (3.2, 3a.4).

Taken by the maintainer on 2026-12-17 after the third cold read's round:

29. **The opt-in invariant.** "A KB that declares no `meta_fields` behaves
    exactly as today. Every meta behaviour is opt-in: no read, write, file or
    result shape changes for a KB that has not opted in." Stated in decision
    1 and in Consequences, and every decision is held to it. The allowed
    exceptions: the `version:` refusal, which touches only a KB with a
    `version:` other than 1; pure reports (unknown `kb.yaml` keys, unknown
    field types, a type filter that matches nothing), which change no data
    and no exit code unless stated; and ADR-0042's path-id rule for files
    with no `id:` (#2579), which is not a meta behaviour (decision 31).
30. **Phase 2 is gated on the opt-in, and the opt-in is `meta_fields`.**
    Core and plugin defaults (a task's `status_change_log`,
    `agent_context`, `evidence` and checkpoint text; QA assessments; review
    records) define what moves only once a KB opts in. The opt-in is the
    `meta_fields` declaration itself, not a second switch: top-level
    `meta_fields: defaults` takes the core and plugin defaults for every
    type; `types.<t>.meta_fields` is `defaults` or a list that replaces them
    (consistent with decision 24), and `[]` takes a type back out (3a.1).
    A switch such as `meta: true` was not taken: it is a second fact that
    can disagree with the list. With no opt-in, Pyrite's writers write
    exactly where they do today. The same gate holds for #2587 (QA
    assessments) and review records (decision 8); decisions 8, 10 and 13
    and the rollout are revised to match. Three defaults that name a writer
    rather than a frontmatter key are spelled `checkpoints`, `reviews` and
    `qa_assessments` (3a.1).
31. **#2579 gets a release of notice.** It touches KBs that never opted in,
    so it is announced in 0.27.2, the release before it changes: a
    changelog row under `deprecated`, a one-time line from `index sync` and
    `index health` on a KB it affects, and `pyrite ids missing` listing each
    id-less file's id today and its 0.28 path id, marking those that
    differ. The one-time conversion is the existing `pyrite ids pin`,
    which writes today's ids into the files as explicit `id:` so nothing
    moves. 0.28 switches (4.4). #2579 keeps its 0.28 label; its 0.27.2
    half needs a 0.27.2 slot, which is the maintainer's to give.
32. **#2568 is split.** 0.27.2 (#2568) writes nothing under `.kb/meta/`. A
    changed value that carries split sub-keys is refused with
    `META_ITEM_UNMATCHED`, `reason: value_changed`; `remove` by key drops
    the item's sub-keys and reports them. The stale-record writes move to
    #2591 (0.28). 3a.12 and decision 25 say so.
33. **An opt-in behaviour needs no warning release; opting in is the
    consent.** CONTRIBUTING, "Removing or renaming a public option", asks a
    release that warns before a public option or shape changes, because the
    caller did not ask for the change and meets it on upgrade. An opt-in
    behaviour reaches no one on upgrade: it starts only when the KB's owner
    adds `meta_fields`, an edit that is itself the notice, and removing it
    is the way back. So: the task fields' deprecation mirror is dropped (a
    changelog line and the opt-in docs say where an opted-in task's
    bookkeeping is read); QA assessments and review records move when the
    KB opts in, with no 0.28 warning and 0.29 switch (#2587 ships with the
    opt-in); and the `version:` warning and refusal collapse into one
    change, the refusal in 0.28 (#2573; #2572 is superseded). The rule does
    not reach #2579, which touches KBs that never opted in and keeps its
    release of notice (decision 31).

Already consistent, no decision needed: the URL checker's results are in a
cache file (`url_checker.py:270-300`); the software-kb `work_log` type
(`pyrite/cli/init_command.py:213`) is a session note a person writes, its own
entry, and stays content.

Bounded reads (ADR-0034) of declared meta are #2568, which uses the same
`meta_fields` declaration and leaves out only what the KB's own `kb.yaml`
declares (3a.8); writing such a read back is 3a.12. Once meta is under
`.kb/meta/`, an omitted meta key is the
default shape of a bounded read (3.6), so #2568 matters most for the legacy
keys still in frontmatter.

## Tickets

Each behaviour change or report this ADR names has its own ticket, linked to
#2565:

Every rollout ticket is gated on the opt-in (recorded decision 30): on a KB
that declares no `meta_fields`, none of them changes anything.

- Rollout: #2568 (bounded reads of declared meta, and writing them back
  without writing under `.kb/meta/`, 3a.12; 0.27.2), #2591 (the write-back's
  stale records, 0.28), #2569 (phase 1, read, 0.28), #2570 (phase 2,
  writers, 0.28), #2571 (phase 3, conversion, 0.28), and QA assessments as
  records once a KB opts in (3a.8), #2587 (no milestone set; it no longer
  waits on a 0.28 warning).
- `version:` (7.5): the 0.28 refusal #2573; #2572 (a 0.27.2 warning) is
  superseded by it (recorded decision 33), for the maintainer to close.
- Reports: unknown `kb.yaml` keys (7.3) #2574, unknown field types (7.6)
  #2575, a type filter that matches nothing (5.3) #2576; `read_only` in
  `kb.yaml` (7.8) #2577.
- Ids: `/` in ids (4.2) #2578, and the switch to path ids for id-less files
  (4.4) #2579: announced with its dry run in 0.27.2, switched in 0.28
  (recorded decision 31).
- Conformance: L0 and the first fixtures (backlog item
  `format-conformance-suite-fixtures-runner-pyrite-s-adapter-and-the-read-level-l0`),
  L1 #2580, L2 #2581, L3 #2582, and the outside-reader check #2583.
- ADR-0047's amendment (recorded decisions 12 and 17): backlog item
  `adr-0047-is-amended-claim-check-keys-may-be-split-out-as-meta-adr-0055`.


## Acceptance

Written as the passage the docs will carry; its claims are the suite's levels.

> **Your KB files are a stable format**
>
> A KB is a folder of Markdown files. What you write about an entry is in its
> own file: its id, its type, its text, its links, the sources it cites, the
> claims it makes. Any tool that reads frontmatter can read a KB. What
> Pyrite's automation records about an entry (work logs, checks, reviews) can
> go in `.kb/meta/` beside your entries, not into your files: add
> `meta_fields: defaults` to `kb.yaml`. Until you do, nothing about your KB
> changes. Commit `.kb/meta/`
> if you want those records versioned and shared; add it to `.gitignore` if
> you do not. Delete it and you lose those records, never an entry. You decide
> which fields count as meta in `kb.yaml`; a title, a status or a source's
> citation never does. Open a KB with Pyrite and `git status` is clean.
> Upgrade Pyrite and your files do not change. If a KB was written in a newer
> format than your Pyrite reads, Pyrite says so and touches nothing.

1. Every fixture KB passes L0, L1 and L2 for Pyrite in CI, except the cases
   on Pyrite's known-gaps list (8.5), each beside an open issue.
2. Every fixture's L0 content answers are equal with `.kb/meta/` present and
   with it deleted, and L1 passes with `.kb/meta/` absent without an error.
3. A `kb.yaml` that declares a never-meta key whole, or a sub-key off that
   field's split list (`sources[].url`, `corrections[].why`), in any spelling,
   is refused, naming the key, and so is one that declares a sub-key of a
   list with no split list (`steps[].done`); one that declares
   `sources[].verified` reads, and a conversion moves only that sub-key.
4. The outside-reader check is equal before and after every operation in the
   L2 table, and across an upgrade from the oldest fixture in
   `tests/fixtures/user-kbs/`. An upgrade of a fixture is: install the
   release under test over a copy of that fixture last written by the older
   release, then run L1's open sequence (register, index, list, search, read)
   on it.
5. A `kb.yaml` with `version: 2`, `version: "1.0"` or `version: "1"` is
   refused with the message of decision 7.5, from 0.28 (#2573); one with unknown keys is read,
   reported once, and survives `kb schema add-type` with those keys intact.
6. After phase 2, on a KB with `meta_fields: defaults` and an entry whose
   file carries none of their keys, a task transition and a review verdict
   change only the file's `status` line, and the rest of the file is
   byte-identical; a task checkpoint and a QA check leave the file
   byte-identical.
7. `docs/kb-format.md` exists, and every example in it is a fixture.
8. The adapter interface (`read`, `list`, `declarations`, `open`, `apply`,
   JSON on stdout) is
   specified in `conformance/ADAPTER.md`, and a stub adapter that answers
   from the manifests passes L0 when the runner is run from a copy of
   `conformance/` outside the repository, with only the stdlib: the suite
   needs nothing of Pyrite's to run.
9. A whole-field update written back from a bounded read keeps an item's
   declared sub-keys when its `value_hash` is unchanged; when the value
   changed, 0.27.2 refuses it (`value_changed`, nothing written) and from
   0.28 (#2591) the file no longer carries them beside the new value, a
   stale record holds them and the result names it under `stale_meta`; an
   update
   that cannot match an item carrying them is refused with
   `META_ITEM_UNMATCHED`, and following that error's own `suggestion` from a
   bounded read ends in a successful update, not a loop (3a.12, #2568).
10. A record whose `value_hash` no longer matches its item reads as stale and
    is reported, never as current (3a.4, the `rebuild/` vectors), and two
    tools hash every `hash/` vector to the same bytes.
11. A declared split sub-key with no value in the file and no attached
    record reads as unknown on every surface, never as `false` or
    `unverified` (3a.4, #2569).
12. **The opt-in invariant as a test** (recorded decision 29). On a copy of
    each fixture with every `meta_fields` removed from its `kb.yaml`, every
    read, write, file and result shape on CLI, MCP and REST equals the
    previous release's (the same operations, compared as L2 compares them),
    except the named exceptions of decision 1; nothing is written under
    `.kb/`.

## Consequences

- **A KB that declares no `meta_fields` behaves exactly as today.** Every
  meta behaviour is opt-in: no read, write, file or result shape changes for
  a KB that has not opted in (decision 1, recorded decision 29). Opting in
  is one line, `meta_fields: defaults`, and is the consent: no meta
  behaviour has a warning release (recorded decision 33).
- **What still reaches a KB that has not opted in**, none of it a meta
  behaviour, each with its ticket:
  - a `version:` other than 1 is refused in 0.28 (#2573), where it is
    ignored today;
  - an id-less file's id becomes its path in 0.28 (#2579), after 0.27.2's
    notice, dry run and `pyrite ids pin`;
  - pure reports: unknown `kb.yaml` keys (#2574), an unknown field type
    (#2575), a type filter that matches nothing (#2576, a warning in the
    result, same exit code), a `.kb/meta/` present on a KB that has not
    opted in (#2569); and an `![[x.png]]` embed no longer reported as a
    broken link (one false report fewer);
  - `/` allowed in ids (#2578): a create refused today succeeds; nothing
    that works today changes;
  - `read_only: true` in `kb.yaml` refuses writes (#2577), only on a KB
    whose author wrote that key;
  - #2575 reads an unknown field type as `text`. Its ticket calls that a
    report; if its build finds that the validation of a value changes, that
    is a behaviour change and the ticket must say so.

- **No existing KB changes on upgrade.** Format 1 is what is on disk now. No
  file is rewritten and no field moves unless the owner runs the conversion,
  which has an inverse.
- **Entry files stop growing with machine records** on a KB that opts in,
  once phase 2 ships, for new records; existing records move when the owner
  converts. A KB that does not opt in keeps today's bloat, by its owner's
  choice.
- **Diffs read as edits.** A status change or a review is a one-line change in
  the entry and an append to its ledger, not a timestamped block in the
  author's file. Appends for different entries land in different files.
- **Publishing keeps working.** A generator that reads frontmatter reads the
  same content keys after any conforming tool has touched the KB, and has no
  machine keys to skip. The outside-reader check is the test.
- **Versioning meta is the owner's git choice**, and Pyrite must be correct
  for both answers. Every reader of meta tolerates its absence, and treats
  absent meta as unknown.
- **Pyrite becomes a writer of files beside entries.** That needs the
  ADR-0041 decision-5 amendment, made with this ADR's acceptance
  (recorded decision 9), and moves review records out of frontmatter
  (recorded decision 8).
- **Accepted and open work changes course:** ADR-0029's 2026-12-14 amendment
  is superseded by decision 8 (dated note made), #2474 and #2373 are reworked against #2570, #2362 closes
  with #2570 rather than in 0.27.1, and ADR-0047 is amended before its
  acceptance.
- **Read shapes change only on opt-in, with no warning release** (3a.8,
  recorded decision 33): an opted-in task's moved bookkeeping is read under
  the separate meta key, with no mirror at its old place; an opted-in
  type's QA assessments and reviews are records. A changelog line and the
  opt-in docs say so.
- **#2362 (reviews lost on clone) closes only for opted-in KBs** (recorded
  decision 8): a KB that never opts in keeps its reviews in the index, as
  today. Whether it should get a fix of its own is the maintainer's call.
- **On a KB with declared sub-keys, some writes are refused or answered
  differently than today:** a
  whole-field update that would drop an item carrying declared meta sub-keys
  (`META_ITEM_UNMATCHED`, 3a.12); on a field with declared sub-keys, a
  `remove` that matches by key where it found nothing before, and that
  answers `nothing` rather than `done` when it finds nothing; check keys on
  an item whose value changed (refused as `value_changed` in 0.27.2, kept as
  a stale record from 0.28); a declaration off the split lists (3a.3), and a
  record about an entry whose id differs only in case from another's (3.2).
- **Behaviour changes in Pyrite, each ticketed:** a `version:` Pyrite does not
  know is refused where it is ignored today (one change, in 0.28); ids may
  contain `/`; an id-less file's id becomes its path (0.28, after 0.27.2's
  notice).
- **Reports appear where there was silence:** unknown `kb.yaml` keys, unknown
  field types, a type filter that matches nothing, an entry with a meta key in
  both places, orphaned and stale meta records, defaults an author's
  `meta_fields` list leaves out.
- **Format work gets slower on purpose.** A change to the on-disk format now
  needs a fixture, and a breaking one needs a version and an ADR.
- **The id-less and `/` gaps become visible** as named known gaps with issues,
  where today one is a line in "Where the code does not match yet" and the
  other is not written down.
- **Pyrite stops being the definition.** A bug in Pyrite that contradicts a
  manifest is a bug in Pyrite.
- **Cost:** the suite is new code to keep (a runner, an adapter, an
  outside-reader script, eight fixture KBs); the `.kb/meta/` layout needs a
  spec, vectors, a reader and, later, writers and a conversion command with
  its inverse; a rename and a delete must carry an entry's ledger with them.

## Alternatives considered

- **Keep automation data in frontmatter; hide it from bounded reads**
  (ADR-0034). Rejected as the answer: it helps agents only. A person editing,
  a `git diff`, a merge and a site generator still see every machine record.
- **Sidecars as a second format for KBs that opt in (the earlier draft's
  "format 2").** Rejected by the maintainer's correction: the split is one
  format-1 design rule for every KB, not a second format with its own
  readers. Revisited by recorded decision 29: the *behaviour* is now
  opt-in, so Pyrite's writers do keep putting records into files on a KB
  that never opts in. What stays rejected is the second format: an opted-in
  KB is format 1, every content reader reads it the same, and opting in is
  one `kb.yaml` line, not a migration.
- **Core and plugin defaults that apply without an opt-in** (rounds 3 to 6).
  Not taken (recorded decisions 29 and 30): they change what Pyrite writes
  and returns for every KB on upgrade, which needs a warning release per
  shape and still surprises an owner who never asked.
- **A separate switch, `meta: true`, beside `meta_fields`.** Not taken
  (recorded decision 30): a second fact that can disagree with the list.
- **A warning release before each opt-in behaviour** (round 6's task mirror,
  the 0.28 QA warning, the 0.27.2 `version:` warning). Not taken (recorded
  decision 33): an opt-in behaviour reaches only an owner who asked for it,
  so the warning has no one to warn; #2579, which reaches everyone, keeps
  its notice.
- **Move content to a sidecar too (meta canonical for `sources`, `claims`,
  `links`).** Rejected. Every reader that is not the tool that wrote the
  sidecar loses the content: a site generator renders a piece with no
  sources, `grep` and the repository's web view see an entry without its
  evidence. That is the failure in Context.
- **Let any field be declared meta, with no fixed list.** Rejected (recorded
  decision 16): the invariant would then hold by definition, since a declared
  field stops being content, and a declaration could move `status` or
  `summary` out of every reader's sight.
- **Let any sub-key of a never-meta field be split, refusing only named
  content keys.** Rejected (recorded decision 20): the content keys of a
  field are open-ended (`links[].note`, a correction's `why`, an unknown key
  a site reads), so a deny-list leaves the same hole one level down. The
  split lists are allow-lists.
- **Key a record by the item's key alone, or disambiguate a shared URL by
  position.** Rejected (recorded decision 22): a key names the item, not what
  was checked, so an edited value under the same key would inherit the old
  verdict, and position moves when a list is reordered. The key and the
  `value_hash` together name what was checked.
- **Make the author's `meta_fields` list add to the defaults.** Not taken:
  it needs a second key to take a default back, and the replace rule with a
  report of left-out defaults says the same with one key (3a.1).
- **Declare sub-keys under a separate per-field key** (`meta_subkeys:
  {sources: [verified]}`). Not taken: it is a second shape for one fact, and a
  second path reading beside the one writes use.
- **Leave the declared keys out of `value_hash`** (round 5). Rejected
  (recorded decision 23): the hash then changes when `kb.yaml` does, so a
  declaration made or taken back makes records stale with nothing checked
  changed. The closed split list is fixed by this contract.
- **Hash a canonical JSON of the tool's own making** (sorted keys, the
  serialiser's number form). Rejected (recorded decision 23): two
  serialisers write `1000.0` and `1000`, and two YAML readers read `012` as
  12 and 10, so two tools hash one file differently. JCS and the stated YAML
  1.2 mapping fix the bytes.
- **Refuse a write-back that changes a matched item's value** (the third
  cold read's suggestion). Not taken (recorded decision 25): the maintainer
  chose to take the old check keys off the item and keep them as a stale
  record, so the agent's edit lands and no verdict is lost or shown as
  current.
- **Keep `remove` as whole-item equality and point the error at an
  unbounded read.** Not taken (recorded decision 25): the agent's item from
  a bounded read never equals the stored one, so the escape hatch would
  depend on a second read the error has to explain; matching by the record
  key is what the agent holds.
- **Key item records by position.** Rejected: reordering a list would move
  every record to the wrong item. The position is kept only to order a
  rebuild.
- **A `.kb/state/` directory for lease and derived state.** Rejected (recorded
  decision 19): leases are runtime state in the database (ADR-0029 §4), and
  derived values belong to the index (principle 4).
- **Infer meta from a value's shape** (any list of dated mappings is a log).
  Rejected: ADR-0041 refused "a marker inferred from an entry's shape", and a
  person's own dated list is content.
- **A Pyrite setting for whether meta is versioned.** Rejected: git already
  answers it with one `.gitignore` line, and a second switch could disagree
  with it.
- **Two formats and a one-way converter.** Rejected. It splits every
  downstream reader into before and after and makes rollback a restore from a
  tag. The conversion here has an inverse and moves no content.
- **A newer version is read as the subset the reader understands.** Rejected
  in decision 7.5: with additive changes exempt from version bumps, the
  subset is by definition a misreading.
- **No version key; detect by shape.** Rejected, as above.
- **`format_version` as the key name.** Not taken. It cannot be confused with
  a type's `version:` or with `schema_version`, but `version` is shorter, and
  the spec page says which key is which.
- **Read-only access to a higher version** (refuse writes, allow `get` of
  single files with a warning). Rejected in decision 7.5 for the same reason
  as the subset read.
- **Document the format and skip the suite.** Rejected. The format was already
  described in ADRs 0038, 0041, 0042 and 0047; two id rules exist anyway.
- **Put the suite in its own repository now.** Deferred. One repository keeps
  the fixture and the change that needs it in one pull request while there is
  one conforming implementation.
