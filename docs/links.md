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

If you indexed the entries with an older version, run
`pyrite index build --force -k <kb-name>` once to remove old asset link rows.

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
