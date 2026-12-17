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
importance: 5
adr_number: 55
status: proposed
date: "2026-12-17"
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
---

# ADR-0055: The KB file format is a versioned contract any tool can read and write; a conformance suite is how it is kept

## In short

**Content lives in the file; metadata about the file lives beside it.** A KB
is a folder of Markdown files. What an author or editor says about an entry
(its title, body, links, the fields a person sets, the sources it cites) is in
the entry's own file, and a plain reader needs nothing else. What automation
records *about* an entry (work logs, verification and review records,
timestamps and other derived values, task and lease state) lives in one
directory beside the entries, `.kb/`, never in the entry file. Deleting every
file under `.kb/` loses records about the entries, never the entries.

This ADR writes that down as a contract with a version number, says what any
tool, Pyrite included, may and may not do to the files, and makes a
conformance suite of fixture KBs the test that keeps it. No existing KB
changes: what is on disk today is format 1, existing files are not rewritten
by an upgrade, and moving automation fields already in a file out of it is an
explicit, reversible conversion.

## Status note

Proposed 2026-12-17, for the maintainer's review, and revised the same day
around the maintainer's correction (below). It changes no existing KB: every
KB Pyrite reads today is a format-1 KB without edits. The decisions taken on
the proposal are written into the text and listed in "Decisions recorded on
the proposal". Where this ADR pulls against an accepted ADR or merged
behaviour, "Decisions for the maintainer" lists the conflict, the options and
a recommendation; nothing in that section is decided by this text.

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
- **Other writers exist too, and they can disagree with every reader.** A
  migration that moved *content* (`sources`, `claims`, `links`) out of
  frontmatter into a sidecar, derived different ids for files that carry no
  `id:`, renamed types and replaced `kb.yaml` produced KBs that were complete
  by the migrating tool's own reading and incomplete by every other reader's.
  A site generator that reads frontmatter produced pages without their
  sources. Moving metadata out of the file is the fix for the first problem;
  moving content out is this failure.
- **Pyrite itself is silent where the contract should speak.** Checked on
  `dev`, 2026-12-17:
  - A top-level `version: 2` in `kb.yaml` is ignored without a word. Only
    `schema_version` is read, and only displayed (`kb_schema.py:193`).
  - Unknown `kb.yaml` keys and unknown field `type:` names are dropped at parse
    with no report (`FieldSchema.VALID_TYPES` is referenced nowhere).
  - An entry with no `id:` can be identified three ways: by its path in the
    accepted design (ADR-0042 decision 5), by its title slug in Pyrite's code
    (`read_entry_id`), and by its filename stem in another tool.
  - No document specifies the entry file or `kb.yaml` (#1485 asks for the
    `kb.yaml` half).

The cause of both is one missing statement: what belongs in the file, and what
any tool may rely on there. The format is described by what Pyrite's code
accepts, so any other tool, and any later Pyrite, can only learn it by trial.
A format that is "whatever the reference implementation does" is compatible
with exactly one implementation at one version.

Compatibility is not kept by intent or by a document alone. It is kept by a
test that a tool either passes or does not.

## Decision

### 1. Content is in the file, metadata is beside it, and the format is a versioned contract

**The design rule.** Every value about an entry is one of two kinds, and each
kind has one home:

- **Content** is what an author or editor says: the title, the body, the
  links, the fields a person sets, and the sources the piece cites. It lives
  in the entry file. A plain reader (a site generator, `grep`, an editor)
  needs nothing else to render or understand the entry.
- **Metadata** is what automation records about an entry: work logs,
  verification and claim-check records, review and QA results, timestamps and
  other derived values, task and lease state. It lives beside the file, under
  `.kb/` (decision 3), and not in it.

**The invariant that keeps the contract: a sidecar never holds the only copy
of content.** Deleting every file under `.kb/` loses records about the
entries, never the entries. A KB whose `.kb/` is absent is a complete, valid
KB, and every content reader reads it the same.

**Which fields are metadata is declared**, never inferred from a value's
shape (decision 3a): core declares defaults for the fields Pyrite's own
automation writes, a plugin declares its own, and `kb.yaml` declares per type,
adding or removing names.

**Pyrite's own automation writes new metadata beside the file, not into
frontmatter**, once read support exists. The rollout is in three phases
(decision 3a.5): read support, then Pyrite's own writers, then an explicit,
reversible conversion for metadata already in files. No phase rewrites an
existing file as a side effect of an upgrade.

**The format is a contract with a version.** It is specified in one page,
`docs/kb-format.md`, and versioned by one integer. Today's Pyrite KBs are
**format 1**, and the split above is format 1: it moves no content, so a
format-1 reader reads every converted KB's content correctly. Pyrite is one
implementation of the format. A tool is conforming when it passes the
conformance suite (decision 8), not when it resembles Pyrite.

The contract covers what is on disk: entry files, `kb.yaml`, and `.kb/`. It
does not cover the index, CLI output, MCP or REST shapes, error codes, or
concurrency tokens; those are each surface's own contract
(`docs/json-contracts.md`).

### 2. The entry file holds the content

An entry is one Markdown file: optional YAML frontmatter between `---` lines,
then a body. The frontmatter split follows the rule
`pyrite/utils/frontmatter.py` documents (Hugo's convention, with the
departures listed there); the spec page restates it and the suite pins it.

**The entry file alone carries the entry's content.** A tool that reads one
`.md` file and nothing else gets:

| In the file | Spelling in format 1 |
|---|---|
| Identity | `id:` (decision 4) |
| Type | `type:` (decision 5) |
| Title, summary, tags, aliases | `title`, `summary`, `tags`, `aliases` |
| Typed links to other entries | `links:`, a list of `{target, relation, kb?, note?}`; and body wikilinks `[[id]]`, `[[kb:id]]`, `![[id]]` |
| Sources the text cites | `sources:`, a list of mappings (keys in the spec page; unknown keys are kept) |
| What the text asserts, and published corrections | `claims:` (each claim's assertion and its span) and `corrections:` (ADR-0047; the split of their check records is "Decisions for the maintainer", item 5) |
| The fields a person sets | `status` and the type's other declared fields that are not declared metadata |
| Any key the author added | top-level keys, as written |

These are the **contract keys**. The first five rows are fixed names. The rest
are whatever `kb.yaml` declares for the type plus whatever the file already
carries. Unknown keys are legal, are kept, and are never a reason to refuse a
read (ADR-0041 decision 3).

**`sources` cited by the text are content; records about checking them are
metadata.** A source's identity and what the piece takes from it (its URL,
title, publisher, date, the passage quoted) stay in the file, because a page
that renders the piece renders them. Whether the URL still resolves, when it
was last fetched, an archive snapshot taken by a checker, a verifier's verdict
on whether the source supports the claim: those are records about the source,
and they live beside the file. Pyrite's URL checker already keeps its results
in a cache file, not in entries (`pyrite/services/url_checker.py:270-300`).

Frontmatter is a YAML mapping. A tool that cannot read a particular file (a
construct it does not support, such as an anchor or a merge key) refuses *that
file*, untouched and by name. It does not refuse the KB and it does not guess.

### 3. Metadata lives under `.kb/`: additive, never the only copy of content

1. **One directory.** Metadata about entries, Pyrite's and any other tool's,
   lives under `.kb/` at the KB root, reserved by this contract. Every
   conforming tool skips dot-directories when it looks for entries (Pyrite
   does: `entry_paths.py:10-20`) and never modifies or deletes another tool's
   files there. A tool keeps its own records under its own subdirectory.
2. **Two classes, one line each.** Pyrite's layout keeps two classes apart so
   that the owner's choice of what to version is one `.gitignore` line:
   - `.kb/records/`: records a team usually wants to keep and share, such as
     verification and claim-check records, review and QA results, work logs.
     Typically **versioned** (committed).
   - `.kb/state/`: task and lease bookkeeping and derived values (timestamps,
     cached checks), which can be recomputed or which matter only on one
     machine. Typically **ignored**.
   The spec page fixes the file naming inside each (filename encoding for
   every legal id, the long-id form, the record envelope, append-only
   semantics) before any writer ships (decision 3a.5).
3. **Whether metadata is versioned is the KB owner's choice, made with
   ordinary git.** A sidecar that is committed is versioned and shared. A
   sidecar listed in `.gitignore` is local and unversioned. Pyrite has no
   setting of its own for this and works correctly either way: reads work
   when `.kb/` or any part of it is absent (after a fresh clone of a KB whose
   sidecars are ignored, for example), and nothing treats a missing sidecar
   as an error or as lost content. `index sync` rebuilds what the present
   files hold and reports nothing missing.
4. **Never the only copy of content.** A sidecar never holds the only copy of
   a contract key. A tool does not remove a content key from an entry file
   because it wrote the value somewhere else. A tool that wants content in its
   own store **copies** it; the file stays as it was, byte for byte.
5. **The file wins on content.** Where a sidecar and an entry file disagree
   about a contract key, the file is right and the sidecar is stale
   (principle 5).
6. **Reads keep the two apart.** A read returns the file's own fields as
   `fields`, what the file says (the rule of #2402), and metadata from `.kb/`
   under a separate key that marks where it came from, never mixed in.
7. **Temporary and lock files** are dot-prefixed, never committed, and
   preferably outside the KB's tree (Pyrite's are under the git directory).

Moving a **content** key out of the files is a format change. It needs a new
format version (decision 7) and is not proposed. Moving a declared
**metadata** key is not a format change: no content reader's reading changes.

### 3a. Declaring metadata, and the rollout

1. **Declaration.** Core declares the metadata fields its own automation
   writes (the defaults; the list is the task protocol's bookkeeping, review
   and QA records, claim-check results and timestamps, settled by "Decisions
   for the maintainer"). A plugin declares its own through the same schema
   merge as its fields (`get_field_schemas()`). `kb.yaml` declares per type,
   under a key of its own (working name `metadata_fields`, chosen so it is not
   confused with the `metadata:` spelling of ADR-0051), and may add a name or
   take a default back into the file (a KB whose site build reads `updated_at`
   as a page date keeps it there). A reader learns from `kb.yaml` and the
   defaults alone which fields are metadata.
2. **Limits.** `id`, `type`, `title`, `tags`, `aliases`, `links`, `sources`
   and the body are content and are never declared metadata.
3. **One home per field per entry.** Where an entry file already carries a
   declared key, the value stays there and a write goes where the value is
   (ADR-0042: a write changes what was asked, where it is), until the owner
   converts it. Where the file does not carry it, the value lives under
   `.kb/`. A reader takes the file's key when present, else the sidecar's,
   and reports an entry that has both.
4. **Existing KBs keep working unchanged.** An upgrade rewrites no file and
   moves no field. A KB never converted keeps its automation fields in
   frontmatter, and Pyrite keeps reading and writing them there.
5. **Phases, each its own ticket:**
   1. **Read support.** The spec and shared vectors for `.kb/` (naming,
      envelope, append-only rules). Pyrite reads `.kb/` metadata, returns it
      under its own key (3.6), rebuilds the index from it, and works with it
      absent. No writer changes.
   2. **Pyrite's own writers.** New metadata from Pyrite's automation is
      written under `.kb/`, for every entry whose file does not already carry
      the key (3a.3). This needs the ADR-0041 decision-5 amendment
      ("Decisions for the maintainer", item 2).
   3. **Conversion of existing data.** One command moves the declared
      metadata fields out of entry files into `.kb/`, per field, in its own
      commit, reporting per field what moved; a conversion with nothing
      declared changes no file. Its inverse writes them back. "Move, then
      inline" returns every file to an equal parsed value, and that round
      trip is a conformance case. It is never run by an upgrade.
6. **Every conforming tool rebuilds the same value.** Two tools asked for the
   same entry's metadata return equal values; the vectors are the test.
7. **`.kb/` has its own layout version**, separate from the format version,
   recorded inside `.kb/`. A tool that meets a layout version it does not know
   reads content as usual, writes no metadata, and says so. Content is never
   refused because of metadata ("Decisions for the maintainer", item 8).

### 4. Ids are stable

1. **`id:` is the identity.** A file that carries `id:` has exactly that id, in
   every tool, compared as an exact string. The filename, the folder and the
   title do not enter into it.
2. **An id is path-safe.** No `/`, `\` or NUL, no leading `.`, non-empty
   (`_validate_entry_id`). A tool does not create ids outside that set.
3. **No tool changes an id** except a command whose stated purpose is to rename
   one. Opening, indexing, converting and upgrading change no id. A converter
   that would change one reports it and stops. A rename moves the entry's
   records under `.kb/` with it, in the same commit.
4. **A file with no `id:`** is identified by its path relative to the KB root
   (ADR-0042 decision 5) and is reported as missing one. That is the contract.
   Pyrite's code still derives a title slug here (`kb/design.md`, "Where the
   code does not match yet"); this is a **known gap in Pyrite, to close in
   0.28**, and the format does not adopt it. Until the switch ships, an id-less
   file's id is **not portable**: the portable KB is one whose ids are pinned
   (`pyrite ids pin`). A tool must not persist a derived id into any *other*
   file (a link, a record under `.kb/`) unless that id is pinned in its own
   file first.
5. **Duplicates.** Two files with one id: the lexicographically first
   KB-relative path holds the id, and the duplicate is reported loudly
   (ADR-0038, decided 2026-09-26). A read by a duplicated id never silently
   picks one without the report.

### 5. Type names are stable

1. **`type:` is an exact string.** `timeline_event` and `timeline-event` are
   two types. No tool normalises a type name on read, on write or on
   conversion, except by a command whose stated purpose is to rename a type,
   in its own commit.
2. **A missing `type:`** reads as `note` and is reported.
3. **A type `kb.yaml` does not declare** is read, indexed and reported. It is
   never a reason to refuse a read. A filter on a type name that matches
   nothing declared and nothing on disk says so; it is not an empty success.
4. **Aliases, when added, are declared in `kb.yaml`** on the type they point
   to, are additive, and rewrite no file (ADR-0045 decision 8).

### 6. Writes by any tool

ADR-0042 is Pyrite's rule. The contract asks the same of any conforming
writer, in the form another tool can be tested on:

1. A one-field change produces a diff of that field's lines.
2. A change that is already true writes nothing.
3. **Opening is not writing.** Registering, indexing, searching and reading a
   KB leave `git status` clean, `.kb/` included.
4. **Strictness is opt-in.** A tool does not refuse a write only because the
   file or the KB carries a key the schema does not declare. A KB may ask for
   that in `kb.yaml`; it is never the default.
5. A value's spelling is not changed as a side effect: a number stays a number
   (`priority: 7` is not rewritten as a label), a list stays the list it was.
6. **Recording metadata is not editing content.** A write of declared
   metadata to `.kb/` leaves the entry file byte-identical.

### 7. `kb.yaml` and the format version

1. **`kb.yaml` is optional.** A directory of Markdown files with none is a
   format-1 KB with no declared types (principle 1). A tool that requires
   `kb.yaml` to open a KB is not conforming.
2. **The version key is top-level `version:`, an integer.** Absent means 1.
   `schema_version` keeps its present meaning, the KB author's own revision
   counter, and is not the format version. A type's own `version:` (entry
   migrations) is unchanged. The spec page says which is which.
3. **Additive changes do not bump the version.** A new optional top-level key,
   type key or field key is format 1 as long as a reader that ignores it still
   reads every entry correctly. Unknown keys are ignored on read, **preserved
   on rewrite**, and reported once by `index health`, not on every command.
   The metadata declaration (3a.1) is such a key.
4. **The version is bumped only when an older reader would misread the
   files.** Moving a content key, changing how an id or type is determined,
   or changing the meaning of an existing key are bumps.
5. **A reader that meets a higher version than it knows refuses, clearly, for
   reads and writes alike.** Nothing is read, nothing is written, and the
   refusal names the version found, the highest version this tool reads, and
   the release that reads it. Reading "the subset it understands" is rejected:
   under rule 4 a higher version means exactly that the subset would be
   misread, and a partial read that looks complete is the failure this ADR
   exists to prevent. Because additive keys never bump the version, refusals
   stay rare. **In Pyrite this arrives in two steps:** 0.27.2 warns on a
   `version:` above 1, naming 0.28 as the release that refuses; 0.28 refuses.
6. **Field type names are a closed, documented list** (`text`, `number`,
   `date`, `datetime`, `checkbox`, `select`, `multi-select`, `object-ref`,
   `list`, `tags`). A name outside it is read as `text` and reported. A tool
   may accept synonyms on read; it writes only listed names into a format-1
   `kb.yaml`.
7. **`kb.yaml` is the author's file.** A tool that edits it changes the keys it
   was asked to change and keeps the rest (Pyrite's `_save_kb_yaml` keeps
   unknown keys; it re-serialises the document, which is a known gap against
   ADR-0042 and not made worse here). No tool replaces `kb.yaml` wholesale
   outside a command whose stated purpose is to convert it.
8. **`read_only`.** The operator's registry flag is the rule
   (`knowledge_bases[].read_only`, enforced by `KBConfig.refuse_writes`). A
   `read_only: true` in `kb.yaml` is the author's request and may only add a
   restriction: a KB is read-only if either says so.

Other additive ideas (a `state_machine` per type, which Pyrite already reads;
protocol bindings; id templates; declared inverse relations; orient profiles)
are not format changes. Each can arrive as an optional format-1 key, by its
own ticket, when Pyrite has a use for it.

### 8. The conformance suite is the mechanism

1. **Fixture KBs.** A directory of small KBs, each with a manifest of expected
   results as plain JSON and YAML. No fixture contains real names or real
   reporting; they are synthetic. The set, at minimum:
   - `hand-written`: no `kb.yaml`, files made in an editor;
   - `typed`: a `kb.yaml` with declared types, links, sources, claims;
   - `hugo-shaped`: dated ids (`2026-01-01--slug`), `_index.md`, sources in
     frontmatter, as a published timeline KB is laid out;
   - `spellings`: BOM, CRLF, comments, quoting styles, anchors and merge keys
     (seeded from `tests/fixtures/roundtrip/`);
   - `identity`: id differs from filename, id-less files, duplicate ids;
   - `types`: `_` and `-` type names side by side, a missing type, an
     undeclared type;
   - `kb-yaml`: unknown keys, an unknown field type, no version, `version: 1`,
     `version: 2`, a metadata declaration;
   - `metadata`: a populated `.kb/records/` and `.kb/state/`, another tool's
     subdirectory under `.kb/`, and entries that also carry legacy automation
     keys in frontmatter.
2. **Levels.** A tool states the level it passes.
   - **L0 Read.** For every file: the id, the type, the frontmatter mapping as
     written, the body's bytes, the links. Refusals match the manifest.
     **Every fixture is also read with its `.kb/` deleted, and the content
     answers are equal**: that is the invariant of decision 1 as a test.
   - **L1 Open.** Register, index, list, search and read every fixture, with
     `.kb/` present and with it absent; `git status` is clean afterwards,
     including `kb.yaml` and `.kb/`, and nothing reports an error for the
     missing directory.
   - **L2 Write.** A table of operations (set, append, remove, unset, replace
     body, rename, delete, record metadata), each with the exact expected
     bytes afterwards, in the entry file and under `.kb/`. Create is compared
     by re-reading, not by bytes: create is the one place a tool chooses
     spelling (ADR-0042 decision 13).
   - **L3 Round trip.** Tool A applies the L2 table; tool B then passes L0 and
     L1 on the result, and the reverse.
3. **The outside-reader check.** A reader of about fifty lines that knows only
   "split the frontmatter, parse YAML" extracts the contract keys from every
   file. Its output is recorded before and after each tool opens, writes to,
   upgrades or converts a fixture. The two must be equal for every file the
   operation did not name, and for a metadata conversion equal on every
   content key. This stands in for every site generator and script the
   project will never see, and it is the check the migration described in
   Context would have failed.
4. **How a tool is run.** The runner is one stdlib-only Python script that
   imports nothing from Pyrite. It drives a tool through a small adapter, an
   executable that answers `read`, `list`, `open` and `apply` with JSON on
   stdout. Pyrite's adapter wraps its CLI and lives beside the fixtures. A
   second implementation writes its own. The runner compares answers with the
   manifests.
5. **Known gaps are a shrinking list.** Each adapter may ship a list of
   fixture cases it does not pass yet, each with an issue number. The list may
   only shrink (ADR-0054's rule). Pyrite's starts with the id-less cases
   (decision 4.4), the read-defaults cases until #2402 slice 2 lands, and the
   metadata cases until phase 1 (3a.5) lands.
6. **Where it lives.** In this repository, under `conformance/`, named for the
   format rather than for Pyrite, and run in CI on every pull request at L0 to
   L2 for Pyrite. The fixtures and runner carry no Pyrite dependency, so the
   directory can become its own repository when a second implementation needs
   to vendor it. L3 runs wherever two conforming tools are installed; it is not
   a gate on Pyrite's pull requests.
7. **Metadata vectors are part of the same suite.** The `.kb/` cases (id to
   filename, record lines to parsed records, records to rebuilt values, move
   and inline round trips) are language-neutral data files under
   `conformance/records/`, run through the same adapter. They are written once
   and shared; no tool keeps a private copy of the rules.
8. **A format change is a fixture change first.** A pull request that changes
   what Pyrite reads or writes on disk changes a manifest in the same pull
   request, and the manifests are protected goldens (`tests/pins_surface.py`,
   kind `goldens`).

## Decisions recorded on the proposal

Taken by the maintainer on 2026-12-17 and written into the decisions above:

1. **Content in the file, metadata beside it** (correction of 2026-12-17,
   replacing the earlier "entry file canonical; an opt-in second format for
   heavy KBs"). The split is the design rule for every KB; Pyrite's own
   automation writes new metadata beside the file; which fields are metadata
   is declared; the rollout is read support, then writers, then conversion;
   existing files are not rewritten by an upgrade (decisions 1, 3, 3a).
2. **`sources`** cited by the text are content; verification records about
   them are metadata (decision 2).
3. **Versioning metadata is ordinary git.** "If you want that metadata
   versioned keep the sidecar in git, if not gitignore it." Pyrite has no
   setting for it and works either way; the layout makes the choice one
   `.gitignore` line (decision 3.2, 3.3).
4. **The version key** is top-level `version`. `schema_version` keeps its
   current meaning (decision 7.2).
5. **A higher version** is refused for both reads and writes: a warning in
   0.27.2, the refusal in 0.28 (decision 7.5).
6. **Id-less files.** The contract states ADR-0042's path rule; today's
   title-slug behaviour is a known gap in Pyrite, to close in 0.28 (decision
   4.4).
7. **The suite** lives in `conformance/` in this repository, with no Pyrite
   dependency (decision 8.6).

Left open, for its own ticket: a bounded read may omit declared metadata
unless asked (ADR-0034). Once metadata is under `.kb/` this is the default
shape of a read (3.6), so the ticket shrinks to the legacy keys still in
frontmatter.

## Decisions for the maintainer

Each item is an accepted ADR, a proposed ADR or merged behaviour that writes
automation data into the entry file, or a rule that forbids the sidecar. Line
numbers were read on `dev` at `4c0f57c3`.

1. **Review records: ADR-0029's amendment of 2026-12-14, "reviews are in the
   files", and #2373.** The amendment puts a software-kb review into the
   reviewed item's frontmatter as a `reviews` list
   (`kb/adrs/0029-libraries-kb-lifecycles-and-runtime-state.md:276-305`); the
   build is open as #2474. #2373 (decided 2026-12-15) keeps core QA reviews
   out of the reviewed entry, as one entry file per review, because a QA
   review stores the reviewed file's blob hash and a review written into that
   file would make itself stale. Today both live only as rows
   (`pyrite/storage/errors.py:42-46`, `INDEX_ONLY_STATE`; software-kb
   `plugin.py:2042`, `:2755`). Options:
   - **(a) Review records are metadata beside the file**, under
     `.kb/records/`, for both software-kb and core QA reviews. A team that
     wants reviews versioned and shared commits `.kb/records/` (the typical
     case); a team that does not, ignores it.
   - **(b) A short review status stays in the file; the record goes beside
     it.** For example `review: approved` in frontmatter, with reviewer,
     feedback and hash under `.kb/records/`.
   - **(c) Keep the amendment as it is**: `reviews` in frontmatter for
     software-kb items; QA reviews as entries per #2373.

   **Recommendation: (a).** The amendment's aim, that a review survives a
   clone, holds under (a) whenever the sidecar is committed, and committing it
   is the owner's one-line choice. The short status (b) asks for already
   exists: a review verdict moves the item's own `status` field (`done`,
   `in_progress`), which is content and stays in the file, so a second key
   would duplicate it. (a) also removes #2373's hash problem, since writing a
   review no longer changes the reviewed file, and keeps review records out of
   entry lists and search without a type filter. Cost: #2474 is reworked to
   write under `.kb/records/` (after phase 1); #2373's "one file per review"
   moves from the entry tree to `.kb/records/`; and a verdict becomes two
   files in one commit (the status change in the entry, judged by the
   compare-and-set, and the record beside it), so the record is written only
   after the compare-and-set is won. (c) keeps the bloat this ADR exists to
   stop, on exactly the long-lived items that go through many review rounds.

2. **ADR-0041 decision 5 and `kb/design.md` principle 5.** "Pyrite keeps no
   record outside a file of what is in it or who wrote it. No sidecar"
   (`kb/adrs/0041-a-kb-is-files-any-tool-can-use-pyrite-is-additive.md:103-105`;
   `kb/design.md:47-50`). Phase 2 contradicts it. Options: amend both with a
   dated note ("no record outside a file of *what is in it*; records *about*
   it live under `.kb/`, never the only copy of content, and the index is
   never the tiebreaker"); or keep them and stop at phase 1 (Pyrite reads
   other tools' metadata but writes none). **Recommendation: amend**, in the
   same pull request that accepts this ADR. The principle's purpose (no hidden
   tiebreaker, nothing lost on a rebuild from the files) is kept by the
   invariant of decision 1.

3. **The task protocol's bookkeeping** (merged behaviour):
   - `status_change_log`, appended on every transition
     (`pyrite/services/task_service.py:317`, `:1776-1792`; model
     `pyrite/models/task.py:576`, `:629-630`);
   - `agent_context` and `evidence`, merged on every checkpoint
     (`task_service.py:1495-1509`) and on `link_qa_assessment`
     (`task_service.py:1566`);
   - `assigned_at` (`pyrite/models/protocols.py:22-30`);
   - a `## Checkpoint <timestamp>` section appended to the **body**
     (`task_service.py:1486-1493`).

   **Recommendation:** all are metadata in core's defaults and move in phase
   2: `status_change_log`, `evidence` and checkpoint text to `.kb/records/`;
   `agent_context` and `assigned_at` to `.kb/state/`. Existing tasks keep
   theirs in the file until converted (3a.3).

4. **Claims and leases: `assignee` and `status`.** `claim_entry`
   (`pyrite/services/kb_service.py:5021`) writes `status` and `assignee` into
   the file, and "the file decides": the compare-and-set is judged on the
   file's bytes, which is how two clones see one claim through git. Options:
   (i) `status` and `assignee` stay in the file (`status` is a field a person
   sets and a reader filters on; `assignee` is the holder another tool must
   honour), and only lease bookkeeping (`assigned_at`, any expiry) goes to
   `.kb/state/`; (ii) the whole lease moves to `.kb/state/`, which needs its
   own compare-and-set over a sidecar and does not travel when that directory
   is ignored (ADR-0029's state registry, #1487). **Recommendation: (i)** now;
   revisit with #1487.

5. **Claim-check records: ADR-0047 (proposed).** Each claim carries `outcome`,
   `checked` and `read`; each correction `found_by` and `verified_by`, in
   frontmatter (`kb/adrs/0047-claims-are-content-pyrite-checks-them-deterministically-verifiers-are-callers.md:57-73`).
   **Recommendation:** amend ADR-0047 before it is accepted: a claim's
   assertion (`id`, `type`, `value`, `qualifier`, `span`, `url`) and a
   correction's published text (`date`, `was`, `now`, `why`) are content;
   `outcome`, `checked`, `read`, `found_by` and `verified_by` are metadata,
   kept under `.kb/records/` keyed by entry and claim id. KBs that carry them
   in frontmatter today keep them there until converted.

6. **QA assessments are written as entries.** `assess_entry` creates a
   `qa_assessment` entry per check (`pyrite/services/qa_service.py:758-826`;
   `pyrite/models/core_types.py:328`), and renderers and exports filter them
   back out (`pyrite/renderers/quartz.py:179`,
   `pyrite/cli/export_commands.py:335`). They do not bloat the assessed file,
   but they are machine records in the content tree. **Recommendation:** new
   assessments go to `.kb/records/` in phase 2, read alongside existing
   `qa_assessment` entries; existing ones move only by conversion.

7. **Timestamps: `created_at`, `updated_at`** (`pyrite/models/base.py:77-88`;
   stamped by `pyrite/storage/entry_writer.py:101`, `updated_at_stamp`;
   ADR-0042 decision 7). Pyrite already stamps them only where the file
   carries the key and never adds them. **Recommendation:** core declares
   them metadata; where a file carries one it stays and is stamped there as
   today (a site generator may read it as a page date), and where it does not,
   Pyrite records nothing new and derives the time from git (principle 4).
   ADR-0042 decision 7 needs no change.

8. **The `.kb/` layout version and the declaration key's name.**
   **Recommendation:** a layout version inside `.kb/`, separate from the
   format version, with an unknown layout read as "content only, no metadata
   writes" (3a.7), so that metadata never blocks a content read; and
   `metadata_fields` as the working key name, which a reader cannot confuse
   with ADR-0051's `metadata:`.

Already consistent, no decision needed: the URL checker's results are in a
cache file (`url_checker.py:270-300`); the software-kb `work_log` type
(`pyrite/cli/init_command.py:213`) is a session note a person writes, its own
entry, and stays content.

## Acceptance

Written as the passage the docs will carry; its claims are the suite's levels.

> **Your KB files are a stable format**
>
> A KB is a folder of Markdown files. What you write about an entry is in its
> own file: its id, its type, its text, its links, the sources it cites. Any
> tool that reads frontmatter can read a KB. What Pyrite's automation records
> about an entry (work logs, checks, reviews, timestamps) goes in `.kb/`
> beside your entries, not into your files. Commit `.kb/` if you want those
> records versioned and shared; add it to `.gitignore` if you do not. Delete
> it and you lose those records, never an entry. Open a KB with Pyrite and
> `git status` is clean. Upgrade Pyrite and your files do not change. If a KB
> was written in a newer format than your Pyrite reads, Pyrite says so and
> touches nothing.

1. Every fixture KB passes L0, L1 and L2 for Pyrite in CI.
2. Every fixture's L0 content answers are equal with `.kb/` present and with it
   deleted, and L1 passes with `.kb/` absent without an error.
3. The outside-reader check is equal before and after every operation in the
   L2 table, and across an upgrade from the oldest fixture in
   `tests/fixtures/user-kbs/`.
4. A `kb.yaml` with `version: 2` is refused with the message of decision 7.5;
   one with unknown keys is read, reported once, and survives
   `kb schema add-type` with those keys intact.
5. After phase 2, a task transition, a review and a QA check on an entry whose
   file carries none of their keys leave that file byte-identical.
6. `docs/kb-format.md` exists, and every example in it is a fixture.
7. A second implementation can run the suite from the directory alone.

## Consequences

- **No existing KB changes on upgrade.** Format 1 is what is on disk now. No
  file is rewritten and no field moves unless the owner runs the conversion,
  which has an inverse.
- **Entry files stop growing with machine records** once phase 2 ships, for
  new records; existing records move when the owner converts.
- **Diffs read as edits.** A status change or a review is a one-line change in
  the entry and an append under `.kb/`, not a timestamped block in the
  author's file. Concurrent appends land in separate record files.
- **Publishing keeps working.** A generator that reads frontmatter reads the
  same content keys after any conforming tool has touched the KB, and has no
  machine keys to skip. The outside-reader check is the test.
- **Versioning records is the owner's git choice**, and Pyrite must be correct
  for both answers. Every reader of metadata tolerates its absence.
- **Pyrite becomes a writer of files beside entries.** That needs the
  ADR-0041 decision-5 amendment and settles the review-records conflict
  ("Decisions for the maintainer").
- **One behaviour change in Pyrite now:** a top-level `version:` above 1 in
  `kb.yaml` is refused where it is ignored today. It warns in 0.27.2, naming
  0.28 as the release that refuses.
- **Reports appear where there was silence:** unknown `kb.yaml` keys, unknown
  field types, an entry with a metadata key in both places.
- **Format work gets slower on purpose.** A change to the on-disk format now
  needs a fixture, and a breaking one needs a version and an ADR.
- **The id-less gap becomes visible** as a named known gap with an issue,
  where today it is a line in "Where the code does not match yet".
- **Pyrite stops being the definition.** A bug in Pyrite that contradicts a
  manifest is a bug in Pyrite.
- **Cost:** the suite is new code to keep (a runner, an adapter, eight fixture
  KBs); the `.kb/` layout needs a spec, vectors, a reader and, later, writers
  and a conversion command with its inverse; a rename and a delete must carry
  an entry's records with it.

## Alternatives considered

- **Keep automation data in frontmatter; hide it from bounded reads**
  (ADR-0034). Rejected as the answer: it helps agents only. A person editing,
  a `git diff`, a merge and a site generator still see every machine record.
- **Sidecars only for KBs that opt in (the earlier draft's "format 2").**
  Rejected by the maintainer's correction: the bloat comes from automation,
  which every KB Pyrite works on has, and a split that most KBs never adopt
  leaves Pyrite's own writers putting records into files by default.
- **Move content to a sidecar too (records canonical for `sources`,
  `claims`, `links`).** Rejected. Every reader that is not the tool that
  wrote the sidecar loses the content: a site generator renders a piece with
  no sources, `grep` and the repository's web view see an entry without its
  evidence. That is the migration in Context.
- **Infer metadata from a value's shape** (any list of dated mappings is a
  log). Rejected: ADR-0041 refused "a marker inferred from an entry's shape",
  and a person's own dated list is content.
- **A Pyrite setting for whether metadata is versioned.** Rejected: git
  already answers it with one `.gitignore` line, and a second switch could
  disagree with it.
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
  described in ADRs 0038, 0041, 0042 and 0047; three id rules exist anyway.
- **Put the suite in its own repository now.** Deferred. One repository keeps
  the fixture and the change that needs it in one pull request while there is
  one conforming implementation.
