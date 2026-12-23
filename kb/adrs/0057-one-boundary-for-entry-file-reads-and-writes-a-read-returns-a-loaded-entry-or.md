---
id: adr-0057
title: "One boundary for entry-file reads and writes: a read returns a loaded entry or an Unreadable, and only a loaded entry can be written"
type: adr
tags:
- architecture
- storage
- files
- testing
importance: 5
adr_number: 57
status: accepted
date: "2026-12-22"
---

# ADR-0057: One boundary for entry-file reads and writes: a read returns a loaded entry or an Unreadable, and only a loaded entry can be written

## Status note

Accepted by the maintainer 2026-12-22, with option (a) ("The question decided"). #2628 round 10 (head `601828bd`) applies the (a) rule inside `KBRepository.ids_file_may_hold` for `kb meta`, and deletes `provable_frontmatter_ids`; the boundary itself (`Unreadable`, the slices below) is still to build.

Proposed 2026-12-22 at the maintainer's request, after the Andon on #2628
(issue #2682). Nothing here was built when it was proposed. It amends no accepted ADR; it changes
how ADR-0042 decision 8a and ADR-0055 §3.2 are enforced, not what they say.
Figures are measured on dev `97c0b75f` and on #2628's head `c9cdbba7`.

## Context

Three properties concern a file Pyrite cannot read as an entry:

1. No write lands on it (ADR-0042 8a; #777, #1261).
2. It still counts wherever its id matters. `kb meta move` must refuse to
   write a ledger the file may share by letter case (ADR-0055 §3.2).
3. Only an id that is proven counts as its id. A guessed id fails open.

Today each property holds because every caller handles the failure itself,
and tests enumerate the callers.

- `tests/test_unloadable_file_is_never_written.py` has a `CALL_SITES` table
  of 50 hand-classified functions on dev: 13 `WRITER`, 18 `READER`, 14
  `SAFE` and 5 `NOT_ENTRY`. An AST scan finds calls of five loader names,
  three byte writers and five `KBFiles` methods, and fails on any call the
  table does not list. #2628 adds a fifth kind, `SKIPPER`, and two rows
  (`kb_meta_convert.execute`, `_scan`). The maintainer had to rule on them
  in round 7.
- `tests/test_entry_file_writers_are_one_function.py` classifies byte writes
  into `THE_WRITE_FUNCTION` (5 rows) and `NOT_AN_ENTRY_FILE` (11).
  `tests/test_kb_reads_are_one_function.py` classifies reads into
  `DECIDED_INSIDE` (66), `SAME_ANSWER` (26), `NOT_A_KB_FILE` (71) and
  `LOCAL_ONLY` (7).
- Outside `utils/yaml.py` and `utils/frontmatter.py`, 15 modules under
  `pyrite/` call `load_yaml(` or `split_frontmatter(`. Twelve call
  `split_frontmatter`, so they parse entry text themselves. Five of the
  fifteen are CLI modules and five are services. (Some `load_yaml` calls
  read `kb.yaml`, which is not an entry file.)
- Outside `utils/kb_files.py`, 18 modules make 42 calls that open a file for
  writing (`open` in a write mode, `write_text`, `write_bytes`, `os.open`).
  Entry bytes already reach disk through one path: `entry_writer`, plus
  `id_pin_service._write_pin`, which calls `KBFiles.write_bytes` with the
  same compare. **The write side is nearly one function. The read side is
  not.**
- 93 test files read source code (`import ast`, `ast.parse` or
  `inspect.getsource`) to enforce rules like these.

#2628 shows the cost. `kb_meta_convert._scan` reads the bytes itself and
catches four exception types. It then asks `KBRepository.ids_file_may_hold`
for the ids the file may hold and adds them to `plan.live_ids` itself. The
property holds only if every caller repeats those three steps. Nine rounds
each found a step that was missing or spelled wrong:

- Round 7 (`7587182e`): a skipped file dropped out of `live_ids`.
- Round 8 (`d9d8d5a9`): a broken `__collection.yaml` that stated its id
  indented, in a multi-line flow mapping or through a merge key fell back
  to its folder's id.
- The conductor added a regex for those spellings (`975e1eab`). The next
  read found `? id`, `"i\x64":`, block-scalar keys and alias keys. All four
  still failed open.

The id scan on dev, `_scan_raw_id_lines` in `pyrite/models/core_types.py`,
is a line regex. That is fine for naming a file in a message. It is not
enough for deciding that no other id exists. YAML has more ways to spell a
key than any list can hold.

## Decision

**1. One module owns entry-file I/O:** `pyrite/storage/entry_files.py`
(name open). Only this module turns entry-file bytes into frontmatter, a
body or an `Entry`, and only it publishes them. `KBFiles`, `entry_writer`,
`file_operations.apply`, the frontmatter splitter and the repository's
loaders become its internals. Reads stay inside the root (ADR-0052). Writes
stay operations published with compare-before-replace (ADR-0042 decisions
10 and 12).

**2. A read returns a value. It does not raise for the file's own state.**

```
read(path)  -> Loaded | Unreadable
scan(kb)    -> Iterator[Loaded | Unreadable]     # one per entry file, collections included
Loaded(path, entry, raw, text, span, content_hash)
Unreadable(path, reason, ids_may_hold: tuple[str, ...] | None, detail)
```

`reason` uses `index health`'s vocabulary (`unreadable_files`,
`malformed_frontmatter`, a loader refusal). `ids_may_hold` takes one of
three forms:

- `()`: the file holds no entry.
- A tuple: the ids are proven.
- `None`: the ids cannot be determined, so the file may hold any id.

Problems outside the file still raise: a missing root, or a path that leaves
the root. A file whose type loader refuses it (8a) parses, so its id is
known. 8a.7's partial read becomes a method with its own result type, and
that type cannot be passed to a writer.

**3. Text that does not parse proves no id, by construction.** A YAML
parser decides; a list of spellings never does. Two cases:

- A `__collection.yaml` that does not parse is `None`, the rule the
  maintainer approved on #2682.
- Frontmatter that does not parse is `None`, always (the maintainer chose
  option (a), 2026-12-22; see "The question decided").

No id is derived for broken input: not from the title, not from the folder.
The regex scan stays only as a hint for messages, such as #777's
diagnosis of which broken file a `get` may have meant. It is a separate
field. No refusal and no check that "no other id exists" may read it.

What a write does with `None` (the maintainer chose #2698 option B,
2026-12-23): a whole-KB conversion (`kb meta move`, inline) refuses and
names the file. `create` and `rename` go ahead while some file's id is
undetermined, with a warning that names each such file and points to
`pyrite ids unreadable`; they still refuse when a file is known to hold the
id. No write proceeds silently past a `None`.

**4. The writer takes a `Loaded`, not a path.** It offers
`write(loaded, ops)`, `delete(loaded)` and `move(loaded, dest)`. A create
takes no `Loaded` and requires the file to be absent. There is no
`write(path)`. The compare against `loaded.raw` that ADR-0042 decision 10
already makes keeps the proof valid: if the bytes changed since the read,
the write is refused. The type checker turns away an `Unreadable`. At
runtime, any other argument is refused with `ENTRY_UNREADABLE` before
anything runs.

**5. Live ids come from the boundary, not from the caller.**
`live_ids(scan)` returns `LiveIds(ids, undetermined: list[path])`. A check
over live ids (`sharing_ids`, the case-twin refusal in `meta_append`) takes
a `LiveIds` and refuses while `undetermined` is not empty, except that
`create` and `rename` go ahead with a warning, as decision 3 says. A caller may skip
an `Unreadable` in its own work, as `kb meta move` does by the maintainer's
ruling of 2026-12-22. It cannot drop that file from the set.

**6. One guard, by import, not by call site.** A single rule lists the
names private to the boundary: the frontmatter splitter and loaders, the
repository's entry loaders, `entry_writer`, and the raw-id hints. No module
outside the boundary may import them. Its allow list holds what is not yet
migrated and only shrinks (ADR-0054). Limit, stated: the guard is by name.
A module that writes its own frontmatter splitter escapes it. `load_yaml`
stays public for `kb.yaml` and other config.

## Alternatives considered

- **Keep enumerating:** more `CALL_SITES` rows and more spellings. Rejected.
  #2682 is the evidence: each round found what the last list missed.
- **Exceptions instead of a result type.** This is dev today. Each caller
  chooses what to catch, and a skip is a `pass`. A value that the walk
  yields for every file cannot be lost by a caller that forgets.
- **Lenient loading,** so that nothing is ever unreadable. Contradicts
  8a.1: no fallback type, no defaults.
- **Make `KBFiles` refuse to write what does not load.** `KBFiles` works on
  bytes, knows no types and also writes non-entry files. The refusal
  belongs one layer up, where the type is known.

## Consequences

**Retired, each with the maintainer's agreement**, since all three test
files below are protected (`tests/pins_surface.py`, `tests/wide_surface.py`):

- The `CALL_SITES` table, its scan and its five kinds in
  `test_unloadable_file_is_never_written.py`. The shape × write-method
  matrix stays. It tests behaviour, and every slice must pass it unchanged.
- `THE_WRITE_FUNCTION` in `test_entry_file_writers_are_one_function.py`
  becomes the boundary. `NOT_AN_ENTRY_FILE` stays until the import rule
  covers it.
- The raw id scan stops deciding anything. `ids_file_may_hold` (from
  #2628) is replaced by `Unreadable`. (`provable_frontmatter_ids` was
  already deleted by #2628 round 10, under option (a).)

`test_kb_reads_are_one_function.py` stays. It pins network reach
(ADR-0052), a different property. Its `DECIDED_INSIDE` rows shrink as
callers move behind the boundary.

**Migration, one reviewable PR per slice:**

1. *Storage reads.* Add `Loaded`, `Unreadable`, `read`, `scan` and
   `live_ids`. Make `KBRepository`'s loaders and `diagnose_unreadable`
   their callers. No behaviour change.
2. *Storage writes.* Make the writer take a `Loaded`. Move `entry_writer`
   and `_write_pin` behind it.
3. *Services.* `KBService._update`, delete, link, the task services,
   `qa fix`, `schema migrate`, and `kb_meta_convert` once #2628 merges.
   The import guard lands here with an allow list of what is left.
4. *CLI, MCP, server and extensions.* Covers the five CLI modules that parse
   entry text and software-kb's `entry_writer` call. At the end, the allow
   list is empty and `CALL_SITES` is deleted.

**Cost.** Slice 3 is the large one. Every 8a and #777 test, and every
`ENTRY_UNREADABLE` payload in `docs/json-contracts.md`, stays as it is.
That is each slice's acceptance. Public error shapes do not change.

**Risks.**

- *Performance.* The indexer walks every file. One local KB measured in 8a
  holds 39,576 files. `scan` must be a generator, and the indexer must not
  keep each `Loaded`. Time `index sync` on a large KB before and after
  slice 1. The slice ships only within noise.
- *Format.* The boundary changes no file format and no rule a reader
  follows. The conformance vectors and `known-gaps/` must not change in
  any slice. A diff under `conformance/` in a migration PR means the slice
  changed behaviour.
- *Plugins.* Plugin loaders run inside the boundary (ADR-0045), and
  `ctx.kb_service` writes keep their contract (ADR-0042 decision 12).
- *#2628* lands with round 10's (a) rule and nothing more of the boundary. Slice 3 moves it.

**Builds on:** ADR-0038 (identity), ADR-0042 (8a, decisions 10 and 12),
ADR-0052 (reads inside the root), ADR-0054 (ratchets only shrink),
ADR-0055 §3.2 (ledgers and case twins), and the layer ratchet of ADR-0037
(#380). Ledgers and runtime state under `.kb/` are not entry files
(ADR-0039, ADR-0055 §3). `meta_append` stays their only writer.

## The questions decided

**What `create` and `rename` do while an id is undetermined:** go ahead and
warn, naming the file (#2698 option B, maintainer, 2026-12-23). Decisions 3
and 5 carry it.
Refusing would let one broken file block the most common write in the whole
KB; going ahead silently would hide the gap.

**Whether frontmatter that does not parse can ever prove an id:** no,
option (a), decided by the maintainer on 2026-12-22. Markdown and collections follow one
rule. A single broken entry file blocks `kb meta move` across the KB until
someone fixes it, and the report names the file.

The rejected option (b) would have kept #2628's round 9 `provable_frontmatter_ids`,
which proved an id when each run of lines parsed on its own. That was a second
rule reviewers had to keep proving, and the round 9 read broke it with a quote
that one line opened and a later line closed.
