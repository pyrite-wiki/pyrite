# Connect entries and repair broken links

This walkthrough uses a registered, writable `test-kb`. For output shapes and
exit-code contracts, see [JSON contracts](json-contracts.md). Linking is an
explicit file change; discovery only proposes candidates.

## Link two entries and find backlinks

```bash
pyrite create -k test-kb -t note --title Alpha --body "Evidence [[missing]]"
pyrite create -k test-kb -t note --title Beta --body "A supported claim"
pyrite link alpha beta -k test-kb --relation supports --bidi
pyrite backlinks beta -k test-kb
```

`--bidi` writes the reverse relationship too. Without it, the forward link
still appears in backlinks; a backlink is derived and does not require a
second written link. In entry bodies, `[[id]]` is a wikilink and `![[id]]`
is a transclusion. A relation's meaning is separate from whether the target
currently exists.

### Which entries appear in backlinks?

Backlinks follow links only, including frontmatter `links:`, `[[wikilinks]]`
and Markdown links to entry files. IDs in fields such as `actors` or
`dependencies` are not links. Add a link with `pyrite link` or
`pyrite create --link`.

This event has `actors: [person-a]`. The first lookup omits `bid-opening`
because the event has no link to Person A.

```bash
pyrite create -k test-kb -t person --title "Person A"
pyrite create -k test-kb -t event --title "Bid opening" --date 2026-11-16 -f 'actors=["person-a"]'
pyrite backlinks person-a -k test-kb
```

After you link the event to Person A, the same lookup lists `bid-opening`.

```bash
pyrite link bid-opening person-a -k test-kb
pyrite backlinks person-a -k test-kb
```

## Embed an asset

An embed with a file extension other than `.md`, such as `![[diagram.png]]`
or `![[assets/diagram.png]]`, refers to an asset. It creates no entry link
and never counts toward `broken_links`. Entry transclusions such as
`![[some-entry]]` and `![[some-entry#heading]]` still work as before.
The suffix rule also treats `![[release-0.27]]` as an asset even if
`release-0.27` is an entry ID.
In `![[otherkb:diagram.png]]`, QA looks for the literal filename
`otherkb:diagram.png` in the current KB.

`pyrite qa validate` looks for the file in the entry's folder first, then
at the KB root. For example, in `notes/intro.md`, `![[diagram.png]]` searches
`notes/diagram.png` and then `diagram.png`. To use a file in the root's
`assets` folder, write `![[assets/diagram.png]]`.

If neither location has the file, the `missing_asset` warning lists the paths
searched. An absolute path, a `..` component, or a symbolic link leading
outside the KB stops the search with an `asset_outside_kb` warning. On Windows,
QA also rejects reparse points, including junctions, anywhere in the asset path.

Without directory descriptors (including on Windows), QA rechecks that the
resolved path is inside the KB and tests that path directly. If another process
replaces a directory during resolution or between the check and the test, QA
can still probe a file outside the KB.

## Markdown links to entry files

An ordinary Markdown link to another entry's file is a link too, so a KB
written by hand or by another editor needs no wikilinks:

```bash
pyrite create -k test-kb -t note --title Gamma --body "See [Beta](beta.md#Claim)"
pyrite backlinks beta -k test-kb
```

Beta's backlinks now list Gamma with relation `markdown_link` (the reverse,
`markdown_linked_by`). The path is relative to the linking file's folder, as
a Markdown viewer reads it. It may carry a `#fragment`, `<angle brackets>`, a
title or `%20`, or be a reference-style link (`[Beta][b]` with `[b]: beta.md`).
The link follows the file, not its name: if Beta's id changes while the file
stays, the link names the new id; if the file moves or is deleted, the link is
broken. A path through a symbolic link inside the KB names the file it leads
to.

These are not entry links: a URL, a `#fragment` alone, an image, a link inside
code, a link to the file itself, a root-relative or absolute path such as
`/x.md` (the site's root may not be the KB's), a path that leaves the KB, and a
path the index walk does not list (`README.md`, `_templates/`, hidden folders,
other suffixes). The rule is about the path, not about what is in the file: a
listed `.md` file that is not indexed as an entry (its frontmatter does not
load, or another file wins its duplicate id) is a broken link.

A link whose path has no suffix (`beta`, not `beta.md`) counts only when
`beta.md` exists when the linking file is indexed; a target created later is
seen the next time the linking file is read. Likewise, a link through a
symbolic link names the file the symbolic link pointed at when the linking
file was indexed: point the symbolic link elsewhere and the link keeps the old
file until the linking file is read again. A `.md` link with nothing at its
path is a broken link, which `links check` reports under the path. The path is
compared as written: on a case-insensitive or normalising filesystem, a link
spelled `A.md` to the file `a.md` is reported broken.

## Check broken targets

Alpha's example body deliberately names a missing entry. The check below
returns its findings and exits1, so handle that exit in `set -e` automation.
Repair the target spelling or create the intended entry; checking itself does
not repair files.

<!-- expect-exit: 1 -->
```bash
pyrite links check -k test-kb
```

## Link many entries

Save this as `links.yaml`. Source and target are required. Quote IDs such as
`"2024"` or `"yes"` so YAML does not turn them into numbers or booleans.

```yaml
- source: alpha
  target: beta
  relation: references
- source: alpha
  relation: supports
```

A dry run shows the plan without changing entries. Each bad specification is
reported independently; the missing target in this example makes both runs
partial, exit3. In the real run, valid specifications are still written.

<!-- expect-exit: 3 -->
```bash
pyrite links bulk-create links.yaml -k test-kb --dry-run
```

<!-- expect-exit: 3 -->
```bash
pyrite links bulk-create links.yaml -k test-kb
```

## Find candidates and one-way links

```bash
pyrite links suggest alpha -k test-kb
pyrite links discover alpha -k test-kb --mode keyword --include-empty
pyrite links batch-suggest --source-kb test-kb --target-kb test-kb --mode keyword --include-empty
pyrite links asymmetric -k test-kb
pyrite links orphans -k test-kb
```

`discover` and `batch-suggest` normally omit entries with neither body nor
summary; `--include-empty` includes them. Suggestions are not automatic links.
Asymmetric links and orphans are review aids, not instructions to add every
possible edge.

## Link across KBs

A body prefix in `[[other-kb:id]]` may be the full KB name or its `shortname`.
A frontmatter link's `kb:` field resolves the same way. Resolution only sees
KBs the reader may read. In CLI options such as `-k` and `--target-kb`, use
full registered names: shortnames are link syntax, not alternate KB names.
See the [KB_NOT_FOUND contract](json-contracts.md#error-shape).

After adding or changing a shortname, run an index build: an incremental sync
does not reread an unchanged source file. `links_stale_kb` in index health
helps identify this condition. For a cross-KB CLI link, pass the source KB with
`-k` and the full destination name with `--target-kb`.

### Qualify bare links that another KB holds

> **Experimental:** `pyrite links qualify` is new, and its options and answer
> may change.

A link without a prefix, such as `[[foo]]`, means the KB it is written in. When
that KB has no `foo` and another KB does, `links check` reports the link as
missing. `pyrite links qualify` finds those links and, where exactly one other
KB you can read holds the target, writes that KB's prefix: `[[other-kb:foo]]`.

Start with the dry run. It writes nothing, and lists each link it would change
and each link it would leave, with the reason:

<!-- expect-exit: 3 -->
```bash
pyrite links qualify -k test-kb
```

Add `--format text` for a list to read. When the plan is right, write it:

<!-- expect-exit: 3 -->
```bash
pyrite links qualify -k test-kb --apply
```

Both runs exit 3 here because the target `missing` is in no KB, so its link is
left. The command exits 0 when every such link is qualified or there are none,
3 when links were left or the index could not be updated, and 1 on an error.

`--apply` commits the files it wrote, and only those, as one commit. It refuses
to start, and names the files, when a file it would write has uncommitted
changes. `--no-commit` writes the files and leaves the commit to you. A KB
outside git is written without a commit. A second run finds nothing to change.
The dry run does not ask git, so it does not say that `--apply` would refuse.

Once files are written, the answer always says which, and whether they are
committed. If git does not commit them, the error is `COMMIT_FAILED`. It names
the files written and the links left. The files stay written, and a second run
does not commit them: commit them yourself, or restore them with git. If they are
committed and the index then cannot be updated, the answer gives the commit,
`indexing_error` names the `pyrite index sync` command to run, and the exit code
is 3.

The command changes links in entry bodies (`[[foo]]`, `[[foo#Heading|text]]`,
`![[foo]]`), items of `links:` (which gain a `kb:` key), `references:` values,
and fields declared `object-ref`. The prefix is the full KB name, or the
`shortname` where the full name is not a valid prefix. Nothing else in the file
changes. A link that already names a KB is never changed, nor is a Markdown link
to a file such as `foo.md`.

A link in code is skipped where the index recognises the code: a code span on one
line, and a fence of exactly three backticks or tildes that starts, and ends, at
the left margin. The index does not recognise other code: a code span over two
lines, a fence of four or more backticks or tildes, a fence indented under a list item, or
an indented code block. A link there is a link to the index, and the command
rewrites it too ([#3052](https://github.com/pyrite-wiki/pyrite/issues/3052)). Look for such
links in the dry run.

It never guesses. It writes a prefix only after it has read every place that
could hold the target: every entry file, every `__collection.yaml` and every
folder of this KB and of each other KB you can read. A file that does not load
may hold any target, whatever its name, its title or a line in it suggests. So
one broken file, in this KB or in a KB that does not hold the target, leaves
every link that would otherwise be qualified. The same goes for a file or folder
you have no permission to read, a file with a second hard link, a link that
leads out of the KB, and a KB whose folder cannot be listed or whose `kb.yaml`
does not load. Each is listed
under `unreadable` with its KB and its fix, and each link's `detail` names it
and the command to run: `pyrite ids unreadable -k <that KB>`, or
`pyrite kb validate <that KB>` for a whole KB. Repair it and run again.

Two cases do not stop a link. A file that parses and is refused only by its type,
or only by the index, still states its id, so it leaves only the links to that id. And an unread file
in the KB that holds the target in another file is listed, but changes nothing:
the target is in that KB either way. A KB whose folder is gone counts as absent,
and is not named.

A link it leaves has one of these reasons:

| Reason | What it means | What to do |
|---|---|---|
| `ambiguous` | More than one KB holds the target, or a file or folder that could not be read may hold it; `detail` names it | Write the prefix you mean, or repair what `detail` names and run again |
| `missing_everywhere` | Everything was read, and no other KB you can read holds the target. A name that differs only in letter case does not count | Correct the link or create the entry |
| `target_not_pinned` | The target's file states no `id:`, so its id can change with its title | Run `pyrite ids pin -k <that KB>`, then run again |
| `no_link_prefix` | Neither the KB's name nor its `shortname` can be written as a prefix there | Give the KB a `shortname` of lowercase letters, digits and hyphens |
| `unpatchable_frontmatter` | The value cannot be changed without touching more than the prefix, or the item takes no `kb:` | Edit it by hand |
| `changed_since_read` | The file changed while the command ran | Run again |
| `write_refused` | The file could not be written; `detail` says why | Fix that, then run again |

For the answer's fields, see
[JSON contracts](json-contracts.md#links-qualify-answer).
