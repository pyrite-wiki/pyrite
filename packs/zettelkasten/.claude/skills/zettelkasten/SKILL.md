---
name: zettelkasten
description: Keep atomic notes in a Pyrite KB made from the zettelkasten pack. Use to capture, process and connect notes, and to see the inbox or how mature the notes are.
---

# Zettelkasten

A note goes from capture to connection: `capture`, `elaborate`, `question`, `review`, `connect`.

| To | Run |
|---|---|
| Capture a thought | `pyrite create -k KB -t zettel --title "..." -b "..." -f processing_stage=capture` |
| Note a source | `pyrite create -k KB -t literature_note --title "..." -b "..." -f source_work="..."` |
| See the inbox | `pyrite collections entries inbox -k KB` |
| Move a note on | `pyrite update ID -k KB -f processing_stage=elaborate` |
| Make it permanent | `pyrite update ID -k KB -f zettel_type=permanent -f maturity=sapling` |
| Connect two notes | `pyrite link FROM TO -k KB -r elaborates` (or `branches_from`, `synthesizes`) |
| See how mature the notes are | `pyrite list-entries -k KB -t zettel --agg "count(*) by maturity"` |
| What elaborates on a note | `pyrite list-entries -k KB --where "connective.links_to(ID, relation=elaborates)"` |

A fleeting note needs a `processing_stage`. A hub needs three links; a permanent note should have
one. Pyrite refuses or warns by these rules, which are in `kb.yaml` under `validation`.
