---
id: web-frontend
type: component
title: "Web Frontend"
kind: application
path: "web/"
owner: "markr"
dependencies: ["svelte5", "sveltekit", "tailwindcss", "codemirror", "tiptap", "marked", "fuse.js", "cytoscape"]
tags: [web, frontend, svelte, ui]
---

# Web Frontend

Single-page application for browsing, editing, and managing knowledge bases. Built with Svelte, SvelteKit, Tailwind CSS, a dual-mode editor (CodeMirror and Tiptap), and a Cytoscape.js knowledge graph. See `web/package.json` for pinned dependency versions and scripts.

## Architecture (`web/src/`)

- **`routes/`** — SvelteKit file-based routes:
  - `+layout.svelte`, `+layout.ts`, `+page.svelte` (root layout and dashboard)
  - `overview/`, `orient/` — KB overview and orientation views
  - `entries/` — entry list, `[id]/` view/edit, `new/`, `wanted/`, `clip/`
  - `search/`, `tags/`, `tasks/`, `daily/`, `timeline/`, `graph/` — discovery, task, temporal, and graph views
  - `collections/` — collection list, `new/`, `[id]/`
  - `changes/`, `merge-queue/`, `qa/` — uncommitted changes, review-KB merge queue, and QA dashboard
  - `login/`, `register/` — authentication routes
  - `settings/` — general/AI provider settings (`web/src/routes/settings/+page.svelte` supports Anthropic, OpenAI, Gemini, OpenRouter, Ollama, or None), plus `api-keys/`, `index/`, `kbs/` (and `kbs/[name]/`), `plugins/`, and `users/`
- **`lib/api/`** — typed REST/WebSocket clients (`client.ts`, `qa.ts`, `tasks.ts`, `types.ts`, `websocket.ts`).
- **`lib/stores/`** — Svelte 5 rune class stores (`ai.svelte.ts`, `auth.svelte.ts`, `brand.svelte.ts`, `collections.svelte.ts`, `entries.svelte.ts`, `kbs.svelte.ts`, `saved-searches.svelte.ts`, `search.svelte.ts`, `settings.svelte.ts`, `starred.svelte.ts`, `ui.svelte.ts`).
- **`lib/components/`** — UI components organized by domain:
  - `ai/` (`ChatSidebar.svelte`), `charts/`, `collection/` (Gallery, Kanban, Table views, QueryBuilder), `common/` (toasts, tags, theme toggle, KB switcher, `KeyboardShortcutsModal.svelte`, loading/empty/error states), `entry/` (cards, list, metadata, backlinks, outline, version history, templates, delete/ambiguity/AI panels), `graph/` (`GraphView.svelte`, `GraphControls.svelte`, `LocalGraphPanel.svelte`), `kb/`, `layout/` (`Sidebar.svelte`, `Topbar.svelte`, `SplitPane.svelte`), plus top-level shell components (`Calendar.svelte`, `CommandPalette.svelte`, `DailyNote.svelte`, `QuickSwitcher.svelte`, `StarButton.svelte`, `StarredSidebar.svelte`).
- **`lib/editor/`** — dual-mode Markdown/WYSIWYG editor; see [[editor-system]].
- **`lib/utils/`** — shared helpers including `keyboard.ts` (global shortcut manager), `entry-fields.ts`, `entry-href.ts`, `kb-navigation.ts`, `safe-url.ts`, `sanitize.ts`, and `seo.ts`.

## Store Pattern

All stores in `web/src/lib/stores/` use Svelte 5 runes (`$state`) inside class-based singletons that wrap `lib/api/` calls with `loading` and `error` state.

## User Features

User-facing AI features (provider setup, chat sidebar, summarize, auto-tag, link suggestions) and global keyboard shortcuts live in `docs/web-ui.md` rather than here.

## CSS Conventions

- Tailwind CSS with `dark:` variants throughout (`zinc-*` neutrals, `blue-*` interactive, `purple-*` AI features, `red-500` errors, `amber-500` warnings).

## Build

```bash
cd web && npm run build     # → dist/ (static adapter)
cd web && npm run dev       # Dev server with Vite proxy to FastAPI
cd web && npm run test:unit # Vitest unit tests
```
