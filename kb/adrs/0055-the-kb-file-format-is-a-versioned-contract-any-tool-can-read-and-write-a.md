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

**Your KB files are a stable format any tool can read.** A KB is a folder of
Markdown files, and everything about an entry (its id, its type, its links, its
sources) is in its own file. This ADR writes that down as a contract with a
version number, says what any tool, Pyrite included, may and may not do to the
files, and makes a conformance suite of fixture KBs the test that keeps it. No
existing KB changes: what is on disk today is format 1.

## Status note

Proposed 2026-12-17, for the maintainer's review. It states a contract and
changes no existing KB: every KB Pyrite reads today is a format-1 KB without
edits, and format 1 stays the default. The decisions taken on the proposal are
written into the text and listed in "Decisions recorded on the proposal";
acceptance of the ADR as a whole is the maintainer's.

## Context

ADR-0041 says a KB is a directory of Markdown files with YAML frontmatter that
any tool can use, and that Pyrite is additive. ADR-0042 says what Pyrite does
when it writes one. Neither says what *another* tool may rely on, or what it
must leave alone, when it reads and writes the same directory. That was
tolerable while Pyrite was the only program that wrote KBs with intent. It no
longer is:

- **Readers Pyrite does not own already exist.** KBs are published by static
  site generators that read frontmatter directly (`sources`, `date`, `tags`,
  `id`). Scripts, editors and other agents read the same keys.
- **Other writers exist too, and they can disagree with every reader.** A
  migration that moved fields (`sources`, `claims`, `links`) out of frontmatter
  into a sidecar, derived different ids for files that carry no `id:`, renamed
  types and replaced `kb.yaml` produced KBs that were complete by the migrating
  tool's own reading and incomplete by every other reader's. A site generator
  that reads frontmatter produced pages without their sources.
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

The cause is one missing statement. The format is described by what Pyrite's
code accepts, so any other tool, and any later Pyrite, can only learn it by
trial. A format that is "whatever the reference implementation does" is
compatible with exactly one implementation at one version.

Compatibility is not kept by intent or by a document alone. It is kept by a
test that a tool either passes or does not.

## Decision

### 1. The format is a contract with a version, separate from any implementation

The KB file format is specified in one page, `docs/kb-format.md`, and versioned
by one integer. Today's Pyrite KBs are **format 1**. Pyrite is one
implementation of it. A tool is conforming when it passes the conformance
suite (decision 8), not when it resembles Pyrite.

The contract covers what is on disk: entry files, `kb.yaml`, and what may sit
beside them. It does not cover the index, CLI output, MCP or REST shapes, error
codes, or concurrency tokens; those are each surface's own contract
(`docs/json-contracts.md`).

### 2. What is canonical: the entry file

**The entry file is canonical by default.** An entry is one Markdown file:
optional YAML frontmatter between `---` lines, then a body. The frontmatter
split follows the rule `pyrite/utils/frontmatter.py` documents (Hugo's
convention, with the departures listed there); the spec page restates it and
the suite pins it.

**The entry file alone carries everything a reader of that entry needs.** A
tool that reads one `.md` file and nothing else gets:

| In the file | Spelling in format 1 |
|---|---|
| Identity | `id:` (decision 4) |
| Type | `type:` (decision 5) |
| Title, summary, tags, aliases | `title`, `summary`, `tags`, `aliases` |
| Typed links to other entries | `links:`, a list of `{target, relation, kb?, note?}`; and body wikilinks `[[id]]`, `[[kb:id]]`, `![[id]]` |
| Sources | `sources:`, a list of mappings (keys in the spec page; unknown keys are kept) |
| Claims and corrections | `claims:`, `corrections:` (ADR-0047) |
| Review verdicts on software-kb items | `reviews:` on the reviewed item (ADR-0029 amendment, 2026-12-14). Reviews by core QA are not a contract key here; #2373 decides them |
| Work state a second tool must honour | `status`, `assignee` and the type's other declared fields |
| Any field the type declares, and any key the author added | top-level keys, as written |

These are the **contract keys**. The first six rows are fixed names. The rest
are whatever `kb.yaml` declares for the type plus whatever the file already
carries. Unknown keys are legal, are kept, and are never a reason to refuse a
read (ADR-0041 decision 3).

Frontmatter is a YAML mapping. A tool that cannot read a particular file (a
construct it does not support, such as an anchor or a merge key) refuses *that
file*, untouched and by name. It does not refuse the KB and it does not guess.

### 3. Sidecars: allowed, additive, never the only copy

A tool may keep extra records beside the entries. The rules:

1. **Reserved location.** Tool-owned files inside a KB live under a
   dot-directory at the KB root. `.kb/` is reserved by this contract for
   records meant to travel with the KB in git. Every conforming tool skips
   dot-directories when it looks for entries (Pyrite does:
   `entry_paths.py:10-20`) and never modifies or deletes another tool's files
   there.
2. **Never the only copy.** A sidecar never holds the only copy of a contract
   key. A tool does not remove a key from an entry file because it wrote the
   value somewhere else. A tool that wants a value in its own store **copies**
   it; the file stays as it was, byte for byte.
3. **Supplementary by definition.** Records that have no frontmatter home (a
   work log, an anchored annotation, a tool's own history) may live only in a
   sidecar. They are supplementary: a KB with every sidecar deleted is still a
   complete, valid KB, and a reader that ignores them is not wrong.
4. **The file wins.** Where a sidecar and an entry file disagree about a
   contract key, the file is right and the sidecar is stale (principle 5).
5. **Not Pyrite's own.** ADR-0041 decision 5 stands: Pyrite writes no sidecar
   about what is in a file. This decision lets other tools keep one without
   breaking a KB; it does not start Pyrite keeping one.
6. **Temporary and lock files** are dot-prefixed, never committed, and
   preferably outside the KB's tree (Pyrite's are under the git directory).

Moving a contract key out of the files is a format change. It needs a new
format version (decision 7). In format 1 no key moves.

A KB with a particular problem may opt into a second format in which fields
it declares do live elsewhere. That is decision 3a. It is a capability for
the few KBs that need it, not a direction for the format.

### 3a. Format 2 (opt-in per KB, outlined, not accepted): declared fields live in a record file

Editorial and research KBs accumulate append-only histories in frontmatter
(revision logs, fact-check logs, review and audit passes, work logs). On long
pieces they run to hundreds of lines above the body. A person scrolls past them
to edit, and an agent pays for them on every read. That is a case where the
files, as format 1 keeps them, are worse to maintain by hand (principle 2), and
it is the reason for a second format.

1. **Format 1 is unchanged and stays the default.** `pyrite init` writes it.
   No existing KB becomes format 2 except by its owner's command.
2. **A format-2 KB says so and says what moved.** Its `kb.yaml` carries
   `version: 2`, the record format's own version, and, per type, the list of
   fields kept in the record file. A reader learns from `kb.yaml` alone where
   every field lives. A field not declared there is in the entry file,
   exactly as in format 1.
3. **For a declared field, the record file is canonical** and the entry file
   does not carry the key. For every other field, decision 3's rules hold: the
   entry file is canonical and the record file is supplementary.
4. **What a KB declares is its owner's choice, within two limits.** `id`,
   `type`, `title`, `tags`, `aliases` and `links` are never declared: every
   tool needs them to find and relate entries. Anything else may be, including
   `sources` and `claims`. The owner of a KB that is published or read by
   other tools takes on one obligation with each field it declares: every
   reader of that field is ported to the rebuild rule, or the build runs the
   inverse command of item 7 first. `kb.yaml` is where a reader finds out.
   **A KB whose repository is itself read by the public keeps `sources` in the
   entry files** until its site build runs the inverse command and the
   outside-reader check (decision 8.3) passes on the build output. The general
   advice in the docs is short: declare histories; leave in the file what a
   page or a person reads.
5. **The record format has a written spec and shared conformance vectors**
   before any KB is converted: filename encoding for every legal id (including
   the long-id form), the record envelope, the rules that rebuild a field's
   value from its records, and append-only semantics. A tool that meets a
   record-format version it does not know refuses.
6. **Every conforming tool rebuilds the same value.** A read of a format-2
   entry returns declared fields rebuilt from records, under a key that marks
   them as coming from the record file, never among the file's own fields
   (the rule of #2402: `fields` is what the file says). Two tools asked for
   the same entry return equal values; the vectors are the test.
7. **The move is explicit, per field, and has an inverse.** Converting a KB is
   one command that moves the fields `kb.yaml` declares and nothing else, in
   its own commit, and reports per field what moved. A conversion with
   nothing declared changes no frontmatter. The inverse command writes
   declared fields back into the entry files; "move, then inline" returns
   every file to an equal parsed value, and that round trip is a conformance
   case. The inverse is also the export a site generator uses if it ever
   needs a moved field.
8. **A write to a declared field appends a record** and leaves the entry file
   byte-identical. That makes Pyrite a writer of a file beside the entry, which
   ADR-0041 decision 5 ("no sidecar") forbids today. Format 2 therefore needs
   an amendment of that decision, limited to declared fields in KBs that opted
   in, and it is proposed with the build ticket, not assumed here.
9. **Format 2 is not accepted by this ADR.** This section states the shape it
   must have. It becomes real when the spec and vectors exist and the
   maintainer accepts the ADR-0041 amendment. Until then `version: 2` is
   refused (decision 7.5).

### 4. Ids are stable

1. **`id:` is the identity.** A file that carries `id:` has exactly that id, in
   every tool, compared as an exact string. The filename, the folder and the
   title do not enter into it.
2. **An id is path-safe.** No `/`, `\` or NUL, no leading `.`, non-empty
   (`_validate_entry_id`). A tool does not create ids outside that set.
3. **No tool changes an id** except a command whose stated purpose is to rename
   one. Opening, indexing, converting and upgrading change no id. A converter
   that would change one reports it and stops.
4. **A file with no `id:`** is identified by its path relative to the KB root
   (ADR-0042 decision 5) and is reported as missing one. That is the contract.
   Pyrite's code still derives a title slug here (`kb/design.md`, "Where the
   code does not match yet"); this is a **known gap in Pyrite, to close in
   0.28**, and the format does not adopt it. Until the switch ships, an id-less
   file's id is **not portable**: the portable KB is one whose ids are pinned
   (`pyrite ids pin`). A tool must not persist a derived id into any *other*
   file (a link, a sidecar) unless that id is pinned in its own file first.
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
   KB leave `git status` clean.
4. **Strictness is opt-in.** A tool does not refuse a write only because the
   file or the KB carries a key the schema does not declare. A KB may ask for
   that in `kb.yaml`; it is never the default.
5. A value's spelling is not changed as a side effect: a number stays a number
   (`priority: 7` is not rewritten as a label), a list stays the list it was.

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
4. **The version is bumped only when an older reader would misread the
   files.** Moving a contract key, changing how an id or type is determined,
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

**Format 2 is outlined in decision 3a and not yet accepted.** Other additive
ideas (a `state_machine` per type, which Pyrite already reads; protocol
bindings; id templates; declared inverse relations; orient profiles) are not
format changes. Each can arrive as an optional format-1 key, by its own
ticket, when Pyrite has a use for it.

### 8. The conformance suite is the mechanism

1. **Fixture KBs.** A directory of small KBs, each with a manifest of expected
   results as plain JSON and YAML. No fixture contains real names or real
   reporting; they are synthetic. The set, at minimum:
   - `hand-written`: no `kb.yaml`, files made in an editor;
   - `typed`: a `kb.yaml` with declared types, links, sources, claims, reviews;
   - `hugo-shaped`: dated ids (`2026-01-01--slug`), `_index.md`, sources in
     frontmatter, as a published timeline KB is laid out;
   - `spellings`: BOM, CRLF, comments, quoting styles, anchors and merge keys
     (seeded from `tests/fixtures/roundtrip/`);
   - `identity`: id differs from filename, id-less files, duplicate ids;
   - `types`: `_` and `-` type names side by side, a missing type, an
     undeclared type;
   - `kb-yaml`: unknown keys, an unknown field type, no version, `version: 1`,
     `version: 2`;
   - `sidecar`: a populated `.kb/` directory that must be skipped and
     preserved.
2. **Levels.** A tool states the level it passes.
   - **L0 Read.** For every file: the id, the type, the frontmatter mapping as
     written, the body's bytes, the links. Refusals match the manifest.
   - **L1 Open.** Register, index, list, search and read every fixture;
     `git status` is clean afterwards, including `kb.yaml` and `.kb/`.
   - **L2 Write.** A table of operations (set, append, remove, unset, replace
     body, rename, delete), each with the exact expected bytes afterwards.
     Create is compared by re-reading, not by bytes: create is the one place a
     tool chooses spelling (ADR-0042 decision 13).
   - **L3 Round trip.** Tool A applies the L2 table; tool B then passes L0 and
     L1 on the result, and the reverse.
3. **The outside-reader check.** A reader of about fifty lines that knows only
   "split the frontmatter, parse YAML" extracts the contract keys from every
   file. Its output is recorded before and after each tool opens, writes to,
   upgrades or converts a fixture. The two must be equal for every file the
   operation did not name. This stands in for every site generator and script
   the project will never see, and it is the check the migration described in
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
   (decision 4.4) and the read-defaults cases until #2402 slice 2 lands.
6. **Where it lives.** In this repository, under `conformance/`, named for the
   format rather than for Pyrite, and run in CI on every pull request at L0 to
   L2 for Pyrite. The fixtures and runner carry no Pyrite dependency, so the
   directory can become its own repository when a second implementation needs
   to vendor it. L3 runs wherever two conforming tools are installed; it is not
   a gate on Pyrite's pull requests.
7. **Record-format vectors are part of the same suite.** If format 2 is taken
   up, its cases (id to filename, record lines to parsed records, records to
   rebuilt field values, move and inline round trips) are language-neutral
   data files under `conformance/records/`, run through the same adapter. They
   are written once and shared; no tool keeps a private copy of the rules.
8. **A format change is a fixture change first.** A pull request that changes
   what Pyrite reads or writes on disk changes a manifest in the same pull
   request, and the manifests are protected goldens (`tests/pins_surface.py`,
   kind `goldens`).

## Decisions recorded on the proposal

Taken by the maintainer on 2026-12-17 and written into the decisions above:

1. **Canonical.** The entry file is canonical by default (decision 2). Format
   2, declared fields in a record file, is an opt-in per-KB capability,
   outlined in decision 3a and not accepted by this ADR.
2. **`sources` and `claims` in format 2.** A format-2 KB may declare them as
   moved. A KB whose repository is read by the public keeps `sources` in the
   file until its site build runs the inverse command and passes the
   outside-reader check (decision 3a.4).
3. **The version key** is top-level `version`. `schema_version` keeps its
   current meaning (decision 7.2).
4. **A higher version** is refused for both reads and writes: a warning in
   0.27.2, the refusal in 0.28 (decision 7.5).
5. **Id-less files.** The contract states ADR-0042's path rule; today's
   title-slug behaviour is a known gap in Pyrite, to close in 0.28 (decision
   4.4).
6. **The suite** lives in `conformance/` in this repository, with no Pyrite
   dependency (decision 8.6).
7. **`claims`** is a contract key. **`reviews`** is one for software-kb items
   only; reviews by core QA are left to #2373 (decision 2).

Left open, for its own ticket: a bounded read may omit fields a type declares
as logs unless asked (ADR-0034). It needs no format change and would use the
same declaration format 2 would; the recommendation is to build it in 0.28.

## Acceptance

Written as the passage the docs will carry; its claims are the suite's levels.

> **Your KB files are a stable format**
>
> A KB is a folder of Markdown files. Everything about an entry is in its own
> file: its id, its type, its links, its sources. Any tool that reads
> frontmatter can read a KB, and nothing Pyrite does moves that information
> somewhere else. Open a KB with Pyrite and `git status` is clean. Upgrade
> Pyrite and your files do not change. If a KB was written in a newer format
> than your Pyrite reads, Pyrite says so and touches nothing.

1. Every fixture KB passes L0, L1 and L2 for Pyrite in CI.
2. The outside-reader check is equal before and after every operation in the
   L2 table, and across an upgrade from the oldest fixture in
   `tests/fixtures/user-kbs/`.
3. A `kb.yaml` with `version: 2` is refused with the message of decision 7.5;
   one with unknown keys is read, reported once, and survives
   `kb schema add-type` with those keys intact.
4. `docs/kb-format.md` exists, and every example in it is a fixture.
5. A second implementation can run the suite from the directory alone.

## Consequences

- **No existing KB changes.** Format 1 is what is on disk now. No migration,
  no deprecation release.
- **Publishing keeps working.** A generator that reads frontmatter reads the
  same keys after any conforming tool has touched the KB. The outside-reader
  check is the test.
- **One behaviour change in Pyrite:** a top-level `version:` above 1 in
  `kb.yaml` is refused where it is ignored today. It warns in 0.27.2, naming
  0.28 as the release that refuses.
- **Reports appear where there was silence:** unknown `kb.yaml` keys, unknown
  field types.
- **Format work gets slower on purpose.** A change to the on-disk format now
  needs a fixture, and a breaking one needs a version and an ADR.
- **The id-less gap becomes visible** as a named known gap with an issue,
  where today it is a line in "Where the code does not match yet".
- **Pyrite stops being the definition.** A bug in Pyrite that contradicts a
  manifest is a bug in Pyrite.
- **Cost:** the suite is new code to keep (a runner, an adapter, eight fixture
  KBs). It replaces nothing yet; later it can absorb
  `tests/fixtures/roundtrip/` and the upgrade fixtures.

## Alternatives considered

- **Two formats and a one-way converter.** Rejected. It splits every
  downstream reader into before and after, makes rollback a restore from a
  tag, and makes "files any tool can use" true of one format only.
- **Records move to a sidecar for every KB.** Rejected for format 1. It gives
  a smaller merge-conflict surface at the price of every reader that is not
  the tool that wrote the sidecar. The gain is available without the price:
  copy to the sidecar, leave the file; or, for the few KBs that need it, opt
  into format 2 by declaration.
- **A newer version is read as the subset the reader understands.** Rejected
  in decision 7.5: with additive changes exempt from version bumps, the
  subset is by definition a misreading.
- **No version key; detect by shape.** Rejected. ADR-0041 already refused
  "a marker inferred from an entry's shape".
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

## Why format 2 is opt-in and not the default

Where does a field that leaves frontmatter become canonical? Three positions
were weighed:

**(A) The entry file is always canonical.** A record file is derived or
supplementary. Nothing ever leaves frontmatter.

**(B) The record file is canonical for every moved field, by default.** Every
reader would have to adopt the rebuild rules; it is an alternative considered,
not taken.

**(M) Two formats.** Format 1 is (A) and is every existing KB. A KB may opt
into format 2, in which the fields its `kb.yaml` declares are canonical in
the record file (decision 3a).

| | (A) file canonical | (B) records canonical by default | (M) opt-in per KB, declared fields |
|---|---|---|---|
| Existing KBs | unchanged | converted KBs change for every reader | unchanged until their owner opts in |
| A site generator (Hugo) reading `sources` | works | renders nothing until a build step re-inlines the fields: Hugo cannot call an API, read JSON Lines, or look in a dot-directory, so the site build gains a required export command and the engine as a build dependency | works in every KB that has not declared `sources`; a KB that declares it takes on the export step |
| `grep`, an editor, the repository's web view, a script | see everything | see an entry with no sources or claims; the evidence is in a file named by an encoded id | see everything the KB did not declare |
| Reviewing a change in a pull request | a source's diff is beside the claim it supports | the source's diff is a JSON line in another file | unchanged for undeclared fields; an append to a declared one is one added line |
| Editing by hand | as today | adding a source by hand means appending a JSON record correctly; renaming a file by hand orphans its records | as today for undeclared fields; declared ones are appended by a tool |
| "Remove Pyrite and lose nothing" (principle 1) | true | the bytes remain; reading them needs the rebuild rules | true for format-1 KBs; a format-2 KB's declared fields need the rules |
| "A read shows what the file says" (#2402) | true | a read must merge two sources to be useful | true: rebuilt fields come back under their own marked key |
| Long logs above the body | not fixed (a bounded read hides them from agents only) | fixed | fixed where the KB opts in |
| Concurrent appends | touch the same region of the file | one line each | one line each for declared fields |
| New obligations | none | spec, vectors, a rebuild API in every tool, an export step in every published KB's build, a rule for hand renames | spec and vectors for the record format; a declaration in `kb.yaml`; an inverse command; an ADR-0041 decision 5 amendment |

**Why (M), and not (B) as a default.** The problem that motivates the move
(frontmatter grown long with sources, claim bindings and pass logs across
thousands of entries) is real in a few heavy KBs and absent from most. (B)
would charge every KB for it at the most visible place: an entry that shows
no sources to anyone reading the repository, and a site build that renders
nothing when an export step is skipped. (M) gives the heavy KB everything (B)
does, by its own declaration, and asks nothing of anyone else.

**What format 2 is not.** It is not where Pyrite is heading, not a
recommendation, and not something `pyrite init`, the tutorials or the docs'
main path mention. It is a documented capability with a spec and tests, like
a registry option. Most KBs should never need it.

**What is the same whatever is chosen,** and comes first: the format-1
contract, the conformance suite, and the rule that a tool refuses a version it
does not know.
