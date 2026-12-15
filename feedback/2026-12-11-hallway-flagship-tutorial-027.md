# Hallway check record: flagship tutorial (`docs/tutorials/a-wiki-in-20-minutes.md`) on v0.27.0

## 2026-12-11 · flagship tutorial (v0.27.0) · Antigravity (`gemini-4-neon-high`)

- **Pyrite version / commit:** `pyrite 0.27.0` (`08fda942ad867bd3862501bc7b864014ed710b23`)
- **Demo collection (`pyrite-kb-demo`) commit / tag:** `origin/main` head (unpinned; `#1670` pending)
- **Environment & isolation:** macOS, fresh Python 3.13.18 venv (`/tmp/hallway-1669-v0270/venv`), throwaway `HOME`, `PYRITE_CONFIG_DIR`, and `PYRITE_DATA_DIR`, fresh `wiki-tutorial/` folder, no local Pyrite clone
- **Agent & model:** Antigravity (`gemini-4-neon-high`), three separate fresh coding-agent sessions with zero prior chat history, prompts pasted verbatim from `docs/tutorials/a-wiki-in-20-minutes.md` in order

---

## Per-step log

| Step | Wall time | Attention time | Matched / differed | Notes |
|---|---:|---:|---|---|
| Act 1.1 Install `pyrite[cli] @ v0.27.0` | 26 s | <1 min | matched | `pyrite --version` printed `0.27.0`. |
| Act 1.2 Clone demo (`2 s`), `kb discover --add` (`25 s`), `index build --no-embed` (`24 s`) | 51 s | <1 min | differed (warnings) | 26 KBs indexed cleanly, but emitted 14 `[WARNING]` lines for reserved field `importance` in demo schemas, and `index build` re-indexed all 26 KBs right after `discover --add` had already indexed them. |
| Act 1.3 Search `"technical debt"` | <1 s | <1 min | matched | 20 hits across `agile`, `devops`, `poppendiecks`, `anderson`, `reinertsen`, `weinberg`, `richards`, `schneier`. |
| Act 1.4 `orient -k poppendiecks --detail brief` + `qa checkers` | 1 s | <1 min | matched | Exact types, counts, and 6-item KB rubric; `orient` output was ~17.9 KB. |
| Act 1.5–1.8 Hand edit, sync, search, restore | 3 s | <1 min | matched | `get` saw the edit immediately; `sync` updated 1; `search "handnote"` hit `agile:ward-cunningham`; `restore` + `sync` left `pyrite-kb-demo` clean. |
| Act 2.1–2.2 Init `cunningham`, agent rewrites `kb.yaml` | 2 m 0 s | ~1 min | matched | Clean 360-line Ward Cunningham schema preserving `research_status: [stub, partial, draft, complete]`, zero edits outside `cunningham/kb.yaml`. |
| Act 2.3–2.4 Register `cunningham`, schema refusal | 2 s | <1 min | matched | `discover --add` registered as `intellectual-biography` (`entries_indexed: 0`); `create -f research_status=finished` exited 1 with exact `SCHEMA_VIOLATION` JSON and wrote nothing. |
| Act 2.5 Agent populates `cunningham` (10–15 entries) | 13 m 22 s | ~2 min | matched (with warnings) | Wrote 15 researched `draft` entries across 5 types + 21 cross-KB links into `agile`, `poppendiecks`, `weinberg`; `pyrite-kb-demo` stayed clean. `qa validate` had 0 errors and 21 wanted-page `broken_link` warnings. |
| Act 2.6–2.7 Check backlinks, QA validate, commit | 2 s | <1 min | matched | `backlinks technical-debt -k agile` showed `cunningham`; `qa validate --severity error` returned `count: 0`; `pyrite-kb-demo` clean; committed 20 files (1,318 insertions). |
| Act 3.1–3.4 Tracker, 3 tickets + park, clone Pyrite (`2 s`), install skills | 16 s | <1 min | matched | `init -t research-queue`, 3 tickets, `park`, `git clone --depth 1` (8.34 MiB), copied `kb-research-worker` and `kb-research-conductor`. |
| Act 4.1–4.9 Hand research tick + commits | 5 s | ~1 min | matched (with warnings) | All 9 steps matched (`start`, refused second `start` exit 1, `search`, `create` source + concept, `sync --confirm` 2 of 2, `checkpoint`, `finish`, follow-up, `task get` audit log). `sync --confirm` logged embedding-unavailable warnings despite `pyrite[cli]` / `--no-embed`. |
| Act 5.1 Agent research tick (`kb-research-worker`) | 5 m 56 s | ~1 min | matched (adapted ID) | Worker noticed `using-pattern-languages-oop-1987` already existed from Act 2.5, so it created `history-of-patterns-wikiwikiweb` (`source`) + `oopsla-1987-pattern-languages-presentation` (`event`), confirmed 2 of 2 indexed, passed `qa validate --severity error` (0 issues), finished `pattern-languages-at-oopsla-1987` (confidence 0.85), and opened 2 follow-ups. |
| Act 5.2 Check agent tick + commit | 2 s | <1 min | differed (hardcoded ID) | `pyrite get using-pattern-languages-for-object-oriented-programs -k cunningham` returned `NOT_FOUND` because the real worker chose a different non-duplicate ID; `pyrite get oopsla-1987-pattern-languages-presentation` succeeded. |
| Act 5.3 Bounded loop (`kb-research-conductor`) | — | — | differed (placeholder) | Page lines 878–882 still carry a placeholder `(The prompt for this step is added by #1667: ...)`; loop how-to is tracked in `#1668`. |
| Act 6.1–6.2 Cross-KB search, `git log --stat`, `index health -k cunningham` | 2 s | <1 min | differed (`status: warning`) | `search "Cunningham wiki"` returned 11 hits across `cunningham`, `agile`, and `cunningham-queue`; `git log --stat` showed all 3 commits; `index health -k cunningham` returned `"status": "warning"` (`broken_links: 21` from intentional `kb-lifecycle` wanted-page wikilinks) rather than `"status": "healthy"`. |

**Totals:**
- **Shell commands:** ~107 s (~1.8 min: 26 s install, 53 s clones + discover + build, ~28 s Pyrite CLI + git).
- **Three fresh agent sessions (Acts 2.2, 2.5, 5.1):** **21 min 18 s** (1,278 s), 79 turns, 171 tool calls — **508,567 non-cached tokens** (408,812 uncached input + 99,755 output; 9,141,295 including 8,632,728 cache-read tokens).
- **End-to-end wall time (excluding reading/review):** ~23 min (~8 min human attention time).

---

## Agent steps

| Step | Tokens or cost | Permission prompts seen | Entries written |
|---|---|---|---|
| Act 2.2 Schema rewrite (`0e3956f0`, 7 turns, 7 tool calls) | 37,784 uncached in / 280,670 cache read / 16,270 out (**54,054** non-cached; 334,724 total) | 0 (isolated `/tmp` sandbox) | 0 entries (`cunningham/kb.yaml` rewritten) |
| Act 2.5 Populate (`3c233bb8`, 41 turns, 100 tool calls) | 245,061 uncached in / 5,659,273 cache read / 57,859 out (**302,920** non-cached; 5,962,193 total) | Network fetch approved for public URLs (`kb-lifecycle` skill + c2.com/artima/fowler/wikipedia) | 15 entries (4 sources, 4 writings, 4 concepts, 2 people, 1 event) + `.research/` + `cross-kb-links.yaml` (21 links) |
| Act 5.1 Worker tick (`8f024ece`, 31 turns, 64 tool calls) | 125,967 uncached in / 2,692,785 cache read / 25,626 out (**151,593** non-cached; 2,844,378 total) | Web search for public sources (`wiki.c2.com`, DBLP) | 2 entries (`history-of-patterns-wikiwikiweb`, `oopsla-1987-pattern-languages-presentation`) + 1 ticket closed + 2 follow-up tickets opened |

---

## Bounded loop (Act 5.3)

- **Ticks run:** 0 (skipped — page Act 5.3 still contains a placeholder comment/text block awaiting the loop prompt and `#1668`).
- **Tickets closed:** N/A (2 tickets closed earlier: `simplest-thing-that-could-possibly-work` by hand in Act 4, `pattern-languages-at-oopsla-1987` by worker in Act 5.1; 3 open dispatchable + 1 parked remain).
- **Follow-ups opened:** N/A (3 follow-ups opened in Acts 4–5.1: `when-xp-adopted-the-simplest-thing`, `software-pattern-languages-cunningham-and-beck-vs-gang-of-four`, `the-1993-hillside-group-retreat-and-first-plop-conference`).
- **How it stopped:** Not started because Act 5.3 has no runnable prompt yet (`#1668`).

---

## Transcript

Redacted summary of the three fresh isolated agent runs (run in `/tmp/hallway-1669-v0270/work/wiki-tutorial`, no personal data, no API keys):

- **Act 2.2 (`0e3956f0`, 07:08:42Z–07:10:42Z):** Read copied `cunningham/kb.yaml`, ran `pyrite orient -k poppendiecks --detail brief`, rewrote `cunningham/kb.yaml` for Ward Cunningham keeping `research_status: [stub, partial, draft, complete]`, verified YAML parse and `pyrite kb list`.
- **Act 2.5 (`3c233bb8`, 07:11:02Z–07:24:25Z):** Fetched `kb-lifecycle/SKILL.md` and `entry-quality.md`, searched existing `agile`/`poppendiecks`/`weinberg` KBs, researched primary/secondary public sources (`c2.com`, `artima.com`, `martinfowler.com`, `agilemanifesto.org`, Wikipedia), wrote 15 `draft` entries in 3 stages, applied 21 one-way cross-KB links via `pyrite links bulk-create`, recalibrated importance scores, ran `pyrite qa validate cunningham` (0 errors) and `pyrite index sync`.
- **Act 5.1 (`8f024ece`, 07:25:19Z–07:31:14Z):** Read `.claude/skills/kb-research-worker/SKILL.md`, oriented (`--detail brief` then `--detail full`), listed dispatchable tickets, started `pattern-languages-at-oopsla-1987` as `agent:w1`, checked existing entries to avoid duplicating `using-pattern-languages-oop-1987`, verified OOPSLA '87 facts via `wiki.c2.com/?HistoryOfPatterns` and DBLP, created `history-of-patterns-wikiwikiweb` and `oopsla-1987-pattern-languages-presentation`, confirmed indexed (`2 of 2`), ran `qa validate --severity error` (0 issues), checkpointed (0.85), finished ticket, and opened 2 `follows` follow-up tickets.

---

## Findings (one-line candidate issues)

- **`a-wiki-in-20-minutes.md` Act 5.3 still has a leftover `#1667` prompt placeholder** (`(The prompt for this step is added by #1667: ...)`); add the runnable loop prompt when `#1668` lands.
- **`kb-research-worker/SKILL.md` Step 1 contradicts `--detail brief`**: it tells the worker to run `pyrite orient -k <kb> --detail brief` and read `guidelines` and `ai_instructions`, which `--detail brief` omits (forcing a detour to `--detail full`); it also says "Each command prints JSON" while `qa checkers` and `index sync --confirm` print text.
- **`pyrite index sync` logs embedding-unavailable `[WARNING]` lines on a `pyrite[cli]` / `--no-embed` install**: Act 2.5, Act 4.6, and Act 5.1 all emitted `pyrite.services.embedding_worker` warnings even though semantic extras were not installed and `index build` used `--no-embed`.
- **`a-wiki-in-20-minutes.md` Act 6.2 expects `"status": "healthy"` on `index health -k cunningham`, but `kb-lifecycle` wanted-page wikilinks produce `"status": "warning"` (`broken_links: 21`)**: reconcile either the `kb-lifecycle` first-pass guidance or Act 6.2's expected output note.
- **`a-wiki-in-20-minutes.md` Act 5.2 hardcodes fixture entry ID `using-pattern-languages-for-object-oriented-programs`**: unlike Act 2.6, Act 5.2 does not tell readers running a real agent to substitute the entry ID their agent reported (returned `NOT_FOUND` in this run).
- **`a-wiki-in-20-minutes.md` Act 1.2 runs `pyrite index build --no-embed` right after `pyrite kb discover --add`**: since `discover --add` now indexes all 26 KBs (`25 s`), `index build --no-embed` spends another `24 s` re-indexing them (plus 14 reserved-field `importance` warnings from `pyrite-kb-demo`, tracked in `#1670`).
- **`kb-lifecycle/SKILL.md` Phase 5 conflicts with read-only sibling KBs and `kb.yaml` relation names**: Phase 5 suggests hyphenated relation names (`same-subject`, `extended-by`) and reciprocal links in sibling KBs, whereas `poppendiecks`/`cunningham` schemas use underscore names (`related_to`, `builds_on`) and the tutorial forbids editing `pyrite-kb-demo`.
- **`pyrite list` lists KBs rather than entries**: the Act 5.1 worker hit 3 `USAGE_ERROR` detours trying `pyrite list -k cunningham` before finding `pyrite list-entries`; `pyrite create` also has no `--id` flag when a skill asks for canonical IDs, and `pyrite create --help` says `-d/--date` is `(YYYY-MM-DD, for events)` even though `source` and `writing` require it too.
- **`pyrite-kb-demo/agile/concepts/technical-debt.md` factual error**: attributes Cunningham's 1992 OOPSLA talk to "Easel Corporation" rather than Wyatt Software (`WyCASH+`), per primary `c2.com/doc/oopsla92.html` (tracked under demo repo `#1670`).

---

## What worked well

- **`pyrite[cli] @ v0.27.0` installed cleanly from the tag in 26 s** with no clone of Pyrite required.
- **All 26 demo KBs indexed and searched across KBs in <1 s**, and the hand-edit -> `get` -> `index sync` -> `search` -> `git restore` cycle worked exactly as written.
- **Schema refusal (`SCHEMA_VIOLATION`) exited 1, named all allowed values, and wrote nothing.**
- **Cross-KB linking from `cunningham` into `agile`, `poppendiecks`, and `weinberg` produced backlinks with zero edits to `pyrite-kb-demo`.**
- **The `research-queue` workflow (`task list --dispatchable`, `task start`, refused second `start`, `sync --confirm`, `checkpoint`, `finish`, `follows` follow-ups, `task get` audit log) worked end to end both by hand (Act 4) and driven by a cold `kb-research-worker` agent (Act 5.1).**
