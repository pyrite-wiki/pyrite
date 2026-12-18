# Hallway check record: flagship tutorial (`docs/tutorials/a-wiki-in-20-minutes.md`)

Copy this template to `feedback/YYYY-MM-DD-hallway-flagship-tutorial-<version>.md` and commit the finished record in its own commit (see `feedback/README.md`). Procedure: `CONTRIBUTING.md#hallway-check-of-the-flagship-tutorial-before-each-release`.

## YYYY-MM-DD · flagship tutorial (vX.Y.Z) · <agent and model>

- **Pyrite version / commit:** `pyrite --version` (`<sha>`)
- **Demo collection (`pyrite-kb-demo`) commit / tag:** `<sha-or-tag>`
- **Environment & isolation:** `<OS>, Python <X.Y.Z> fresh venv, throwaway HOME + PYRITE_CONFIG_DIR + PYRITE_DATA_DIR, fresh folder wiki-tutorial/`
- **Agent & model:** `<agent name> (<model>)`, prompts pasted verbatim from the page's `text` blocks in order

---

## Per-step log

| Step | Wall time | Attention time | Matched / differed | Notes |
|---|---:|---:|---|---|
| Act 1.1 Install Pyrite | | | matched / differed | |
| Act 1.2 Clone demo, discover, `index build --no-embed` | | | matched / differed | |
| Act 1.3 Search `"technical debt"` | | | matched / differed | |
| Act 1.4 `orient` + `qa checkers` | | | matched / differed | |
| Act 1.5–1.8 Hand edit, sync, search, restore | | | matched / differed | |
| Act 2.1–2.2 Init `cunningham`, agent rewrites `kb.yaml` | | | matched / differed | |
| Act 2.3–2.4 Register `cunningham`, schema refusal | | | matched / differed | |
| Act 2.5 Agent populates `cunningham` (10–15 entries) | | | matched / differed | |
| Act 2.6–2.7 Check backlinks, QA validate, commit | | | matched / differed | |
| Act 3.1–3.4 Tracker, 3 tickets + park, install skills | | | matched / differed | |
| Act 4.1–4.9 Hand research tick + commits | | | matched / differed | |
| Act 5.1 Agent research tick (`kb-research-worker`) | | | matched / differed | |
| Act 5.2 Check agent tick + commit | | | matched / differed | |
| Act 5.3 Bounded loop (`kb-research-conductor`) | | | matched / differed | |
| Act 6.1–6.2 Cross-KB search, `git log`, `index health` | | | matched / differed | |

**Totals:** shell steps `<N> s`, agent steps `<N> min`, end-to-end wall time `<N> min`, attention time `<N> min`.

---

## Agent steps

| Step | Tokens or cost | Permission prompts seen | Entries written |
|---|---|---|---|
| Act 2.2 Schema rewrite | | | |
| Act 2.5 Populate (`kb-lifecycle`) | | | |
| Act 5.1 Worker tick (`kb-research-worker`) | | | |

---

## Bounded loop (Act 5.3)

- **Ticks run:** `<count or N/A>`
- **Tickets closed:** `<ids or N/A>`
- **Follow-ups opened:** `<ids or N/A>`
- **How it stopped:** `<tick cap / time cap / budget / stop file / empty queue / skipped — reason>`

---

## Transcript

Link to or summarise the session transcript(s), redacted of anything personal (paths, tokens, usernames, private repo names):

- `<redacted summary or link>`

---

## Findings (one-line candidate issues)

- `<one-line candidate issue or link to existing #N>`

---

## What worked well

- `<what landed cleanly>`
