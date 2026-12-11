# Hallway test, 2026-12-11: agentic-development tutorial on v0.27.0 (#1896, epic #1868 slice 5)

## 2026-12-11 · agentic-development tutorial (v0.27.0) · Antigravity (`gemini-4-neon-high`)

**Setup and isolation.** Fresh Python 3.13.18 virtual environment (`/tmp/hallway-1896-v0270/venv`), no Pyrite clone, throwaway `HOME=/tmp/hallway-1896-v0270/home` with `PYRITE_CONFIG_DIR=$HOME/.pyrite` and `PYRITE_DATA_DIR=$HOME/.pyrite`, following [`docs/tutorials/agentic-development.md`](../docs/tutorials/agentic-development.md) verbatim from top to bottom. Installed directly from tag `v0.27.0` (commit `08fda942ad867bd3862501bc7b864014ed710b23`): `pyrite 0.27.0` and `pyrite-software-kb 0.1.0`. Each agent step (Act 2 bootstrap, Act 3 dev session, Act 4 reviewer session) ran in a separate fresh coding-agent session with zero prior chat history.

---

## Per-step timings, tokens, and outcomes

| Step | Wall time | Tokens (uncached in / cache read / out) | What happened & any detour |
|---|---:|---|---|
| **Act 1.1** `pip install` (`pyrite[server,cli]` + `pyrite-software-kb` @ `v0.27.0`) | 58 s (42 s + 16 s) | — | Installed cleanly into fresh Python 3.13.18 venv; `pyrite --version` printed `0.27.0`. |
| **Act 1.2** `git clone --branch 2.2.0 --depth 1 pallets/itsdangerous` | 7 s | — | Cloned at tag `2.2.0` (`096c8d4`, detached HEAD, 1 commit). Printed `warning: refs/tags/2.2.0 ... is not a commit!`. |
| **Act 1.3** `pyrite init -t software -p ./kb --name itsdangerous` | ~1 s | — | Created `kb/kb.yaml` and printed `agent_instructions.block`; `git status` showed only `?? kb/kb.yaml`. |
| **Act 1.4** `pyrite orient -k itsdangerous --detail brief` | ~1 s | — | **Contradicted page JSON** (`"kb": "itsdangerous"` string + 14,302-byte schema/software output; `"name": "itsdangerous"`, `"entry_types"`, and `"outcome": "done"` absent — see Page contradictions found on the release & #2365). |
| **Act 1.5** Clone skills into `.claude/skills/` + write `AGENTS.md` | 15 s | — | Full unshallow `git clone` of Pyrite (30,614 objects, 25.62 MiB) into `/tmp/pyrite-src`; copied 3 skills and wrote `AGENTS.md` from `init`'s `agent_instructions.block` (#2365). |
| **Act 2.1** Bootstrap agent session (fresh session, `gemini-4-neon-high`, 27 turns / 43 tool calls) | 4 m 37 s (277 s) | 127,467 / 1,720,530 / 22,786 (**150,253** non-cached; 1,870,783 total) | Created `signer-core`, `timed-serialization`, `adr-0001`, `adr-0002`, `fallback-signer-verification`, `url-safe-compression-threshold`. Detours: `README.rst` missing (`README.md` used), shallow clone had 1 commit, initial `qa validate` flagged all 6 entries for missing tags (agent ran 6 `pyrite update --tags` calls), leaving 2 `has no outgoing links` warnings on ADRs (#2363, #2365). |
| **Act 2.2** `git status`, `pyrite search "TimestampSigner"`, `pyrite backlinks adr-0001` | 1 s | — | `git status --short -uall kb/` showed all 7 files. `search` ranked `adr-0001` #1 (count 3: `adr-0001`, `timed-serialization`, `url-safe-compression-threshold`). `backlinks adr-0001` returned both `timed-serialization` (`implemented_by`) and `url-safe-compression-threshold` (`tracked_by`). |
| **Act 3.1–3.2** `sw board`, `sw backlog`, `sw pull-next`, `sw transition accepted`, `sw check-ready`, `sw pull-next` | 3 s | — | `pull-next` before accept returned `null` without naming `sw transition` (#1517). After accepting `fallback-signer-verification`, `pull-next` recommended it, but showed `"component_count": 0` (page shows `1`) and `context-for-item` returned `"components": []` because Act 2 never linked the item to `signer-core` (#2365, #1863). |
| **Act 3.3–3.5** Dev agent session (`session-start` + verify `signer.py` + `session-wrap`; fresh session, `gemini-4-neon-high`, 15 turns / 31 tool calls) | 2 m 21 s (141 s) | 79,529 / 655,810 / 11,166 (**90,695** non-cached; 746,505 total) | Claimed as `agent:dev-1`, verified `Signer.verify_signature()` and `Serializer.iter_unsigners()`, logged `work_log`, ran `qa validate`, submitted to `review`. Detours: `backlinks signer-core` returned 0 entries (ADRs are in `outlinks`, not `backlinks`, #2365); `sw log` created an untagged work log that `qa validate` immediately flagged (#2363). |
| **Act 3.4 check** Second-claim refusal (`sw claim ... --assignee agent:dev-2` / `agent:dev-3`) | 1 s | — | While `in_progress`, second `sw claim` refused cleanly (exit 1, exact page error). Unexpectedly, while in `review`, `sw claim --assignee agent:dev-2` exited 0, overwrote `assignee`, and pulled the item back to `in_progress` (#2364); re-submitted to `review` before Act 4. |
| **Act 4** Reviewer agent session (fresh session, `gemini-4-neon-high`, 10 turns / 22 tool calls) | 1 m 49 s (109 s) | 35,359 / 399,475 / 11,041 (**46,400** non-cached; 445,875 total) | Checked `review-queue`, inspected `context-for-item`, verified against `adr-0002` and source, ran `sw review --outcome approved --reviewer agent:reviewer-1` (`status: done`). Detours: `context-for-item` truncated `adrs` and `work_logs` to ~200-char `body_preview` and omitted work-log `decisions`/`rejected`/`open_questions`, requiring separate `pyrite get` calls (#1863). Review record was written only to SQLite, not `kb/` (#2362). |
| **Act 4 commit** `git add kb && git commit` | 1 s | — | Committed 8 files (511 insertions) on detached HEAD. |
| **Act 5.1** Teammate clone + `kb discover --add` + `search` + review check | 2 s | — | `discover --add` detected `type: "software"`, `already_registered: false`, indexed 7 entries; `search "TimestampSigner"` ranked `adr-0001` #1. **However, `sw context-for-item` returned `"reviews": []` — the Act 4 review did not survive the clone (#2362).** |
| **Act 5.2** `pyrite mcp-setup` + `pyrite mcp-setup --project` | 1 s | — | Bare `pyrite mcp-setup` exited `1` (`CLIENT_NOT_FOUND` — no `claude` on PATH / no Claude Desktop dir); `pyrite mcp-setup --project` exited `0` and wrote `.mcp.json` (67 tools, write tier) inside `itsdangerous-teammate/` (#2365). |
| **Act 5.3** `init -t task` + `task create` + `task list` | 1 s | — | Created `itsdangerous-tasks` in `./tasks-kb`, added `verify-wheel-metadata-on-2-2-0-tag` (priority 2), listed cleanly. |

**Totals:**
- **Deterministic shell commands:** ~92 s (~1.5 min; 58 s install, 22 s clones, ~12 s Pyrite CLI + git).
- **Three fresh agent sessions (Acts 2–4):** **8 m 47 s** (527 s), 52 turns, 96 tool calls — **242,355 uncached input + 2,775,815 cache-read + 44,993 output tokens** (**287,348 non-cached**, 3,063,163 total).
- **End-to-end wall time (excluding reading/typing):** ~10.5 min.

---

## Aha moments reached (against the #1868 payoff table)

Target from #1868: **8 aha moments visible by the end of Act 3.**

| # | Act | Payoff (#1868 table) | Reached? | Notes |
|---:|---:|---|---|---|
| 1 | 1 | `init -t software` makes `kb/` beside code; `git status` touches nothing else | **Yes** | Clean `kb/kb.yaml` plus `agent_instructions.block` (#1867). |
| 2 | 1 | `orient -k <kb> --detail brief` explains the KB in one call | **Partial** | Returns schema, contracts, and `software` board in one call, but contradicts the page's JSON block (#2365) and is 14–17 KB (#1865). |
| 3 | 2 | One prompt seeds ADRs, components, backlog; `git status` is the review | **Yes** | All 6 entries + `kb.yaml` created and inspectable as plain Markdown. |
| 4 | 2 | Fresh session `search` ranks the right ADR first; `backlinks` lists components | **Yes** | `adr-0001` ranked #1; `backlinks adr-0001` derived `timed-serialization` and `url-safe-compression-threshold`. |
| 5 | 3 | `sw pull-next` offers nothing while `proposed`; accept one and it is recommended | **Yes** | Transition gate worked cleanly (`proposed` -> `accepted`); empty message still omits transition hint (#1517). |
| 6 | 3 | `sw context-for-item` hands agent ADRs and components in one call | **Partial** | Returned `adr-0002` (200-char preview), but `components: []` because Act 2 omitted the item->component link (#2365, #1863). |
| 7 | 3 | `sw claim` twice refuses the second claim | **Yes** | Exit 1 with exact error while `in_progress`. (Caveat: `sw claim` while in `review` overwrites `assignee`, #2364.) |
| 8 | 3 | `sw log` writes decisions/rejected/open questions; `sw submit` moves to review | **Yes** | Created `work_log` file linked via `session_for` and moved item to `review`. (`qa validate` warns it has no tags, #2363.) |
| 9 | 4 | Second agent reviews; review is in the KB and in `git diff` | **Partial (contradiction)** | Reviewer approved and set `status: done`, but the review record is SQLite-only and lost on clone (#2362). |
| 10 | 5 | Teammate clone `kb discover --add` gives the same answers | **Yes (files)** | Kept `type: software`, indexed 7 entries, search matched; SQLite-only review missing (#2362). |
| 11 | 5 | `mcp-setup --project` writes `.mcp.json` | **Partial** | `--project` wrote `.mcp.json`; bare `pyrite mcp-setup` exited 1 without Claude installed (#2365). |
| 12 | 5 | Second `task` tracker beside software KB | **Yes** | `init -t task`, `task create`, and `task list` worked in <1 s. |

**By Act 3:** **6 fully reached + 2 partial** (rows 2 and 6 worked in spirit but hit page-contradiction / missing-component-link friction). All 8 are easily reachable once #2365 and #1863 are fixed.

---

## Page contradictions found on the release

`v0.27.0` is already tagged; these three steps produced outputs that contradicted the page and are tracked for 0.27.1:

1. **Act 1 Step 4 (`pyrite orient -k itsdangerous --detail brief`, lines 89–106) — #2365.**
   - The page shows `{"kb": {"name": "itsdangerous", "type": "software", "entry_count": 0}, "entry_types": {...}, "outcome": "done"}` and `<!-- runner: expect-text "name": "itsdangerous" -->`.
   - `v0.27.0` actually outputs `"kb": "itsdangerous"` (string), `"kb_type": "software"`, `"total_entries": 0`, `"schema": {...}`, `"operational_contracts": {...}`, `"software": {...}`, and `"detail": "brief"` (14,302 bytes). The phrase `"name": "itsdangerous"` never appears in `orient` output; CI only passed because `scripts/run_tutorial.py` splits `expect-text` on whitespace (`"name":` matched `board_summary`, `"itsdangerous"` matched `"kb": "itsdangerous"`).
2. **Act 2 Step 1 prompt vs Act 3 Steps 2–3 (`component_count`, `context-for-item`, `backlinks signer-core`) — #2365, #1863.**
   - Following the Act 2 prompt verbatim creates no link from `fallback-signer-verification` to `signer-core`. Act 3 Step 2 therefore prints `"component_count": 0` (page shows `1`), Step 3 `context-for-item` returns `"components": []` (page expects `signer-core`), and `pyrite backlinks signer-core` returns `{"entries": [], "total": 0}` (page expects `fallback-signer-verification` and says `backlinks` shows ADRs linked to the component — whereas components link *out* to ADRs via `implements`, so ADRs appear in `pyrite get signer-core`'s `outlinks`).
3. **Act 4 -> Act 5 review persistence (`pyrite sw review` is SQLite-only) — #2362.**
   - `pyrite sw review` updates `status: done` in `kb/backlog/fallback-signer-verification.md` but stores the review verdict/feedback only in `~/.pyrite/index.db`, not in any file under `kb/`. After `git add kb && git commit` and a teammate clone (`pyrite kb discover --add`), `pyrite sw context-for-item fallback-signer-verification -k itsdangerous` returns `"reviews": []`, contradicting Principle 1 (*The files are the KB*), Principle 5 (*The file decides*), and #1868 Payoff 9 (*"The review is in the KB and in git diff"*).

---

## Friction log (all linked to filed issues or comments)

**Friction 1 — `orient --detail brief` JSON on page contradicts `v0.27.0` output and output size is 14–17 KB.**
- **Command:** `pyrite orient -k itsdangerous --detail brief`
- **Expected:** Compact brief JSON matching lines 92–106 of the tutorial.
- **Got:** 14,302 bytes (17,439 bytes after seeding) with `"kb": "itsdangerous"`, full `schema`, `operational_contracts`, and `software` blocks; truncated in agent tool output.
- **Would have helped:** Update the page's JSON block and `expect-text` directive; tighten `--detail brief` schema output.
- **Severity:** lost time (page contradiction). **Tracked:** #2365, #1865.

**Friction 2 — `sw review` does not persist review records into `kb/` files.**
- **Command:** `pyrite sw review fallback-signer-verification -k itsdangerous --outcome approved --reviewer agent:reviewer-1 --feedback "..."` followed by teammate clone + `pyrite kb discover --add`.
- **Expected:** Review verdict and feedback stored in `kb/` and visible after cloning.
- **Got:** Only `status: done` was written to Markdown; `reviews` became `[]` in the teammate clone.
- **Would have helped:** Write reviews into `kb/` (frontmatter or review entry file) and index them on `discover`/`sync`.
- **Severity:** lost time (page contradiction for #1868 Payoff 9). **Tracked:** #2362.

**Friction 3 — Act 2 prompt omits backlog-item -> component link; Act 3 & `session-start` tell readers to use `backlinks <component>` to find ADRs.**
- **Command:** `pyrite sw pull-next`, `pyrite sw context-for-item fallback-signer-verification`, `pyrite backlinks signer-core`.
- **Expected:** `component_count: 1`, `signer-core` in `context-for-item`, ADRs/item in `backlinks signer-core`.
- **Got:** `component_count: 0`, `components: []`, `backlinks signer-core` returned `total: 0` (ADRs were in `outlinks` of `pyrite get signer-core`).
- **Would have helped:** Instruct linking backlog items to affected components in Act 2, update Act 3 & `session-start/SKILL.md` to inspect `outlinks` on `pyrite get <component>`, and add 2-hop component/ADR traversal in `context-for-item`.
- **Severity:** slowed (page contradiction). **Tracked:** #2365, #1863 (comment).

**Friction 4 — `sw log` vs `qa validate` self-contradiction, missing `--tags` in bootstrap skill, and ADRs flagged for no outgoing links.**
- **Command:** `pyrite sw log ...` then `pyrite qa validate itsdangerous`.
- **Expected:** Clean QA validation after following the skills verbatim.
- **Got:** 6 `has no tags` warnings after Act 2 (`project-memory-bootstrap/SKILL.md` omits `--tags`), 1 `has no tags` warning on the newly created `work_log` (`sw log` has no `--tags` flag), and 2 `has no outgoing links` warnings on `adr-0001` and `adr-0002` despite 2–3 incoming links each.
- **Would have helped:** Add `--tags` or default tags to `sw log` (or exempt `work_log` from tag warnings), pass `--tags` in `project-memory-bootstrap/SKILL.md`, and count incoming backlinks in the link rubric check.
- **Severity:** slowed. **Tracked:** #2363, #2365.

**Friction 5 — `sw context-for-item` truncates ADRs and work logs to ~200-char previews and omits `decisions`/`rejected`/`open_questions`.**
- **Command:** `pyrite sw context-for-item fallback-signer-verification -k itsdangerous`
- **Expected:** Enough ADR and work-log detail to verify compliance in one call (per Act 4 prompt).
- **Got:** Truncated `body_preview` (~200 chars) with no structured work-log fields; reviewer had to run separate `pyrite get adr-0002` and `pyrite get <work-log-id>` calls.
- **Would have helped:** Include full (or structured) work-log `decisions`/`rejected`/`open_questions` and fuller ADR summaries in `context-for-item`, or tell the reviewer to call `pyrite get`.
- **Severity:** slowed. **Tracked:** #1863 (comment).

**Friction 6 — `sw claim` on an item in `review` silently overwrites `assignee` and pulls it back to `in_progress`.**
- **Command:** `pyrite sw claim fallback-signer-verification -k itsdangerous --assignee agent:dev-2` (while in `review`).
- **Expected:** Refusal (exit 1) because the item is already submitted for review.
- **Got:** Exit `0`, `assignee` overwritten (`agent:dev-1` -> `agent:dev-2`), status reverted `review` -> `in_progress`.
- **Would have helped:** Restrict `sw claim` to ready/unclaimed statuses (e.g. `accepted`) and refuse `review` items unless explicitly reopened.
- **Severity:** slowed. **Tracked:** #2364.

**Friction 7 — Inverted `implements`/`implemented_by` descriptions in `orient` and missing `affects` relation.**
- **Command:** `pyrite orient -k itsdangerous --detail brief`
- **Expected:** `"implements"` described as component implementing an ADR/design doc.
- **Got:** `"implements": "Design doc implemented by a component"`, `"implemented_by": "Component implements a design doc"`.
- **Would have helped:** Fix the inverted descriptions and declare `affects`.
- **Severity:** annoyed. **Tracked:** #1864 (comment).

**Friction 8 — `sw pull-next` empty reason omits transition hint; `sw check-ready` says `ready: true` with missing-section hints.**
- **Command:** `pyrite sw pull-next -k itsdangerous` (while items are `proposed`), `pyrite sw check-ready fallback-signer-verification -k itsdangerous`.
- **Expected:** Empty `pull-next` names `sw transition <id> accepted`; `check-ready` distinguishes unevaluated judgment criteria from passed ones.
- **Got:** `"No accepted items available"` with no command; `"ready": true` alongside `"Add an ## Acceptance Criteria section"` hints.
- **Severity:** annoyed. **Tracked:** #1517 (comment).

**Friction 9 — `sw` write commands emit plain text while read commands emit compact JSON; `-f` means `--format` on `sw new-adr` vs `--field` on `create`/`update`.**
- **Command:** `pyrite sw new-adr`, `pyrite sw claim`, `pyrite sw log`, `pyrite sw submit`, `pyrite sw review`, `pyrite sw transition`.
- **Expected:** Consistent non-TTY JSON output and flag meaning across core and `sw` commands.
- **Got:** `sw` writes print plain/rich text while `sw` reads print compact JSON; `sw new-adr -f` is `--format` rather than `--field`.
- **Severity:** annoyed. **Tracked:** #1288 (comment).

**Friction 10 — Stale/minor tutorial and skill details (`README.rst`, `--depth 1`, unshallow `/tmp/pyrite-src` clone, broken relative links in installed skills, `mcp-setup` without Claude, `git status kb/`).**
- **Commands:** Act 1.2, Act 1.5, Act 2.1, Act 3.5 (`session-wrap`), Act 5.2 (`pyrite mcp-setup`).
- **Got:** `itsdangerous 2.2.0` has `README.md` (not `README.rst`); `--depth 1` leaves 1 commit on detached HEAD; Act 1.5 clones 25.6 MiB of full Pyrite history despite `v0.27.0` being tagged; installed `SKILL.md` files have broken `../../README.md` / `../../../../docs/json-contracts.md` links; `git status kb/` hides untracked files without `-uall`; bare `pyrite mcp-setup` exits 1 (`CLIENT_NOT_FOUND`) when Claude is absent, and Act 5.2 resets `HOME` without `cd ../itsdangerous` so `.mcp.json` and `./tasks-kb` land in `itsdangerous-teammate/`.
- **Severity:** annoyed to slowed. **Tracked:** #2365.

---

## What worked well

- **No-clone install from `v0.27.0` worked on the first try** (58 s total for `pyrite[server,cli]` + `pyrite-software-kb` into a clean Python 3.13.18 venv, zero errors).
- **`pyrite init -t software` emitted a useful, copy-pasteable `AGENTS.md` block** (#1867) and kept `git status` clean (`kb/kb.yaml` only).
- **Act 2 bootstrap produced genuinely grounded, verifiable memory** — real file paths, `CHANGES.rst` citations, rejected alternatives, and open questions that a fresh session retrieved with `pyrite search "TimestampSigner"` (ranking `adr-0001` #1) and `pyrite backlinks adr-0001`.
- **Backlog state machine and atomic claim refusal held for `in_progress` items** — `pull-next` respected the `accepted` gate, and a second `sw claim` while `in_progress` exited `1` with the exact documented error.
- **Teammate clone (`pyrite kb discover --add`) worked in one command** — preserved `kb_type: software`, indexed all 7 Markdown files automatically with `already_registered: false`, and answered searches immediately without a separate `index sync`.
- **Secondary `task` tracker (`init -t task`, `task create`, `task list`) worked out of the box** alongside the software KB in <1 s.
