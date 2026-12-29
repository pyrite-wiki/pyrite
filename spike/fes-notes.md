# fes2 behind the engine contract: what was found

`pyrite/engine/fes.py` is the adapter, `tests/engine/test_fes.py` holds it
against the native engine. `FesEngine.supports()` lists each operation's limit.

## Making a `slots:` map known to fes2

fes2 reads a KB's schema from `<kb root>/kb.yaml` and nowhere else, so a
generated schema file in scratch is not a supported way. It ignores `slots:`
until the type also names its protocols:

```yaml
types:
  deal:
    protocols: [temporal, quantifiable, connective]   # each one in `slots:`
    slots:
      temporal: {start: signed, end: ends, due: deadline}
      quantifiable: {value: amount, unit: currency, kind: purpose}
      connective: {from: buyer, to: seller, relation: {const: paid}}
```

- `protocols:` has to list every protocol of `slots:`. One that is missing is a
  parse error.
- fes2 knows temporal, locatable, claimable, verifiable, connective,
  identifiable, financial, quantifiable and synthesizing. It has no statusable,
  assignable, prioritizable or parentable, so a type with slots for one of these
  cannot be made known to it.
- One kb.yaml it cannot parse stops it for every KB of the library.
- With no `protocols:` at all the KB opens and no protocol is bound. The adapter
  then refuses a protocol query: an empty answer would look like a true one.
- A Pyrite slot called `at` is fes2's `point`. fes2 ignores `at`, and `due`.

## Where one word means two things

| | Pyrite (ADR-0056) | fes2 |
|---|---|---|
| `overlaps(a, b)` | `b` is the first moment outside | the whole unit named by `b` is inside |
| `end` | compared with the start of the value | compared with the end of the value |
| an end and no start | a span open at its start | no row |
| an end before its start | no row | one second at the start |
| an amount with no unit | no row | a row, with the slot's name in capitals or `UNIT` |
| an amount of more decimals than its currency | no row | a row |
| an amount | exact | a float in millionths, at most about 9.2e12 |
| a kind with no value | the amount's field | the kind's field |
| `x != y` | an entry with no `x` matches | it does not |
| a relation and its inverse | one edge | two |
| walk with no relation | every edge | not the links in a body |
| a file with no frontmatter | no entry | an entry of type `note` |
| a YAML anchor | read | the file is not indexed |

The adapter moves the first two by a day. For the rows about amounts and spans it
compares each entry's values under both rules, and refuses the query when one
differs.

## Transport

Medians in ms, one KB of 1,034 entries, 4 shared cores:

| | first answer | get | query of 50 |
|---|---|---|---|
| a process for each call | - | 15.9 | 27.9 |
| `fes batch` over a pipe | 25.7 | 10.7 | 22.8 |
| `fes mcp` over stdio | - | 11.1 | 23.2 |
| `fes serve --socket`, one connection kept | 42.1 | 0.6 | 11.6 |
| `fes serve --socket`, one connection a call | - | 15.2 | - |

The kept connection is used. A read over it does not look at every file first,
which is where the other three spend some 10 ms; `index.sync` is the contract's
way to ask for that. What it costs: `serve` also opens a loopback TCP port, held
by a token; there is a process and an index for each set of KBs some caller
reads; and its watcher takes in changes by itself, so a sync counts only what
the watcher had not.

## What the adapter does for it in a write

- fes2 reads no `validation:`, no `when`, and no `min` or `max` of a field. The
  adapter asks Pyrite's own `KBSchema.validate_entry` about the entry as it would
  become: the request's fields on the ones fes2 gave. The write then names the
  hash of what was judged.
- fes2 reads no `subdirectory` (its own word is `default_path`) and no
  `file_pattern`. A new entry is written at the top of the KB, then moved. A type
  with a `file_pattern` is refused, and so is an edit after which Pyrite would
  move the file.
- fes2 makes an id from a title in another way: "Café" is `caf`, and a title with
  no Latin letter is `untitled`. The adapter always gives it Pyrite's id.
- A whole number or a truth value in a text field becomes text in fes2. Refused.

One process at a time uses a folder of fes2's state, held by a lock; the next one
finds the index there. Two at once would answer over one socket, each for the
other's KBs.

## What it leaves in a KB

A write leaves `.kb/.write.lock`, `.kb/.tmp/.gitignore` and
`.kb/.pending-delete/.gitignore`; a delete also `.kb/meta/<id>.jsonl`. No setting
that moves them was found. Everything else (index, configuration, token, log) is
in the scratch folder.
