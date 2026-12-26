# How Pyrite edits your files

A knowledge base is a folder of Markdown files with YAML frontmatter, kept in
git. You can edit those files by hand, with Hugo, with a script or with any
other tool, and Pyrite should be one more such tool. When Pyrite writes to one
of your files, it changes what it was asked to change and nothing else:

- an edit to one field changes that field's lines; your comments, key order,
  quoting, blank lines, list style and line endings stay as you wrote them;
- a write that changes nothing writes nothing, so `git diff` stays empty;
- a save hook may refuse a write, but it does not add to it;
- if the file changed after you read it, a write that would overwrite that
  change is refused, and the change is kept;
- a file keeps its identity when you edit it, with or without an `id:` line.

The design behind this is [ADR-0042](../kb/adrs/0042-a-write-changes-what-was-asked-and-nothing-else.md).

## Files Pyrite does not edit

The entry scan skips paths with a dot-prefixed component, files under
`_templates/`, files named `README.md` (regardless of case), and non-Markdown
files (files without a `.md` extension). A tool can keep its own files in a
dot-directory such as `.obsidian/`: they are not indexed as entries, and
Pyrite leaves them in place when it updates, renames, or deletes an entry.
Index health can still flag skipped Markdown that declares an entry ID; it
does not index or repair it.

Under [ADR-0055](../kb/adrs/0055-the-kb-file-format-is-a-versioned-contract-any-tool-can-read-and-write-a.md),
`.kb/meta/` is the location for metadata records *about* entries, such as
reviews or work logs. The entry file holds the content; a metadata record
is never its only copy. The KB owner can commit `.kb/meta/` or add
`.kb/meta/` to the KB's `.gitignore`. Pyrite works either way, including in
a fresh clone with no `.kb/` directory. The rest of `.kb/` is reserved and
preserved.

## Reading the examples

Each example below is three blocks:

- `file`: a file as it sits in your KB before the edit;
- `update`: the edit sent to Pyrite, written as operations (`set`, `append`,
  `replace`). Each surface spells them its own way; the table below gives the
  spelling for `set`, `append`, `remove` and `unset`. `replace` stands for
  sending back a whole document with the `content_hash` of the read it came
  from, which the stale example below shows Pyrite refuses when the file changed
  in between;
- `diff`: every line the edit changes in the file, `-` for a line removed and
  `+` for a line added. An empty `diff` means the file is byte for byte as it
  was.

| Operation | CLI (`pyrite update <id> -k <kb>`) | MCP `kb_update` | REST `PATCH /api/entries/{id}` |
|---|---|---|---|
| `set` a field | `--title "New"`, or `-f key=value` | `"title": "New"` | `op: set` (the default), `field`, `value` |
| `append` one item | `--append tags=gamma`, or `--append 'tags=["a","b"]'` for several | `"append": {"tags": "gamma"}` | `op: append`, `field`, `value` |
| `remove` one item | `--remove tags=alpha` | `"remove": {"tags": "alpha"}` | `op: remove`, `field`, `value` |
| `unset` a key | `--unset extra` | `"unset": ["extra"]` | `op: unset`, `field` |

The result of each call is in [Write success shapes](json-contracts.md#update);
this page does not repeat it. The steps, run end to end, are in
[Write an entry as an agent](agent-write-path.md).

A word after `file` sets up the situation: `crlf` means the file uses Windows
line endings; `concurrent` means two writers start from the same file at the
same time; `stale` means the file is edited by hand between the read and the
write; `noid` means the file has no `id:` line. After `update`, `echo` means
the edit sends back exactly what a read of the entry returned.

These examples are run, not just read: `tests/test_doc_write_as_patch.py`
writes each `file` into a fresh KB, sends the `update` through the MCP
server's `kb_update`, and checks the file's diff against the `diff` block.

A passing example has to be passing for the reason it names, so some examples
carry controls the page does not show:

- the stale example also replaces with the hash of a re-read after the hand
  edit, in the same KB, and expects that write to happen: a refusal because
  the hash is stale must not look like a refusal because the file changed;
- the hook example needs the link to each entry the connection names to
  show up in that entry's backlinks or as a link under a derived key of a
  read. Today the backlink exists only because the journalism-investigation
  plugin writes a `links:` block that is then indexed; the example does not
  read that block directly, and a read's normalised field value is not a
  link;
- an example that watches the YAML emitter looks at the top-level keys of
  every mapping either library emits (limits: #741), and counts as not entered a run whose update opens an emitter the
  watch cannot see. An update that quotes one value passes; one that emits
  the whole frontmatter does not;
- the stale example also checks that a replace carrying the old hash is
  refused even after the entry was read again, so the hash carried, not the
  last read, is what decides.

## A new file

A create writes the file in the same way: `id:` first, then the type's keys
in order, then the body. A value YAML would misread is double-quoted. Nothing
renders the whole document from a model, so a new file holds only what you
sent and what the type puts there.

```create
{"entry_type": "note", "title": "Notes: week 1", "body": "First note.", "tags": ["a", "b"]}
```
```written
---
id: notes-week-1
title: "Notes: week 1"
type: note
tags:
- a
- b
importance: 5
---

First note.
```

## Where Pyrite does not keep this promise yet

An update changes only the fields it names, two writers on different keys both
land, and an update or whole-document replace carrying a stale `content_hash`
is refused rather than written over a hand edit. One example below still fails,
and the test module lists it in `KNOWN_DIVERGENCES`, marked as an expected
failure:

- [An id-less file keeps its identity when its title changes](#an-id-less-file-keeps-its-identity-when-its-title-changes):
  a file with no `id:` line is known by the slug of its title, not by its
  path, and an update by that id adds an `id:` line. Pin the ids first:
  [Pin your entry ids before upgrading](pinning-entry-ids.md).

Until it is fixed, keep your KB in git and read `git diff` after Pyrite
writes. When the write path is fixed and an example starts to pass, the test
suite fails until its mark is removed, so the list only shrinks; another test
fails if this section stops naming exactly that list.

## One field edit yields that field's lines

Changing the title changes the title's line, and keeps its trailing comment.
The comment at the top, the blank line, the inline tag list, the indented
first line of the body and `flag: no` are left exactly as they were.

```file
---
# reviewed by hand, do not reorder
id: field-notes
title: Field notes   # working title
type: note

tags: [alpha, beta]
links:
- target: other-entry
  relation: related
flag: no
---

    an indented first line

Text.
```
```update
{"set": {"title": "Field notes, second draft"}}
```
```diff
-title: Field notes   # working title
+title: Field notes, second draft   # working title
```

## Appending to a list leaves the existing items alone

A link written by hand in an older spelling stays as it was; the new link is
added after it, in the spelling Pyrite writes.

```file
---
id: legacy-links
title: Legacy links
type: note
links:
- to: foo          # legacy spelling, hand written
  type: related
  since: 2020
---

Text.
```
```update
{"append": {"links": {"target": "bar", "relation": "related"}}}
```
```diff
+- target: bar
+  relation: related
```

## A save does not add what a hook used to add

A `membership` in a journalism-investigation KB, whose plugin links a
connection to the entries it names. The plugin may check the entry, and may
refuse a save; it does not write links into your file that you did not ask
for.

```file
---
id: jane-at-acme
title: Jane at Acme
type: membership
person: "[[jane-doe]]"
organization: "[[acme]]"
---

Text.
```
```update
{"set": {"title": "Jane at Acme, renewed"}}
```
```diff
-title: Jane at Acme
+title: Jane at Acme, renewed
```

## Two writers on different keys both survive

Two writers start from the same file at the same moment: one changes the
summary, the other the importance. Both changes are in the file afterwards.

```file concurrent
---
id: shared
title: Shared
type: note
summary: one
importance: 3
---

Text.
```
```update
[{"set": {"summary": "two"}}, {"set": {"importance": 5}}]
```
```diff
-summary: one
+summary: two
-importance: 3
+importance: 5
```

## Sending a read back changes nothing

A tool that reads an entry and sends it straight back has asked for no
change, so the file is not written: the CRLF line endings, the quotes, the
comments and the date stay as they are.

```file crlf
---
# header comment
id: echo-me
title: "Quoted title"
type: note
date: 2026-01-15
tags: [alpha, beta]  # trailing
---

Body.
```
```update echo
{}
```
```diff
```

## A stale whole-document replace is refused

You read the entry, then someone edits the file by hand, then you send back a
whole new version of it, carrying the hash of what you read. Pyrite refuses
the write, says the file changed and to read it again, and the hand edit is
intact.

```file stale
---
id: stale-me
title: Stale me
type: note
status: draft
---

Text.
```
```update stale
{"replace": {"title": "Stale me, renamed", "status": "draft"}, "content_hash": "<hash at read>"}
```
```diff
```

## An id-less file keeps its identity when its title changes

A file with no `id:` line is known by its path, here `posts/intro`. Renaming
its title does not change that: reading `posts/intro` still returns it, and
no `id:` line is added.

```file noid
---
title: Intro
---

Text.
```
```update
{"set": {"title": "Introduction"}}
```
```diff
-title: Intro
+title: Introduction
```
