---
id: editor-system
type: component
title: "Editor System"
kind: module
path: "web/src/lib/editor/"
owner: "markr"
dependencies: ["@codemirror/state", "@codemirror/view", "@codemirror/autocomplete", "@codemirror/lang-markdown", "@tiptap/core", "@tiptap/starter-kit", "@tiptap/pm", "marked"]
tags: [web, editor]
---

# Editor System

The editor system provides a dual-mode editing experience for knowledge base entries. Users can switch between a **CodeMirror** source mode (raw Markdown with line numbers and syntax highlighting) and a **Tiptap** WYSIWYG mode (rich-text ProseMirror-based editing). Both modes share a common wikilink syntax and persist entries as Markdown.

## Key Files (`web/src/lib/editor/`)

| File | Purpose |
|------|---------|
| `Editor.svelte` | CodeMirror source-mode wrapper component (Svelte 5 runes API) |
| `TiptapEditor.svelte` | Tiptap WYSIWYG wrapper component with StarterKit, Link, Placeholder, TaskList, Wikilink, and Transclusion extensions |
| `wikilink-utils.ts` | Shared wikilink parsing and HTML rendering (`parseWikilinks`, `renderWikilinks`, `WIKILINK_REGEX`) |
| `transclusion-utils.ts` | Shared transclusion parsing and resolution helpers |
| `callouts.ts` | Post-processor that converts Obsidian-compatible `> [!type] Title` blockquotes into styled callout divs |
| `codemirror/setup.ts` | `createEditorExtensions()` — assembles all CM6 extensions (line numbers, history, markdown lang, slash commands, wikilinks, theme) |
| `codemirror/slash-commands.ts` | Notion-style `/` menu with headings, callouts, code blocks, tables, wikilinks, dates, dividers, tasks, and blockquotes |
| `codemirror/theme.ts` | `darkTheme` / `lightTheme` — Zinc-based color scheme for CM6 |
| `codemirror/wikilinks.ts` | CM6 wikilink extension: `[[` autocomplete and `WikilinkWidget` pill decorations that hide when cursor is inside the link |
| `tiptap/wikilink-extension.ts` | Custom Tiptap `Node` for wikilinks — inline atom node, click-to-navigate ProseMirror plugin, input-rule highlighting |
| `tiptap/transclusion-extension.ts` | Custom Tiptap `Node` for block/entry transclusions (fetches via the blocks endpoint) |
| `tiptap/markdown.ts` | `markdownToHtml` (via `marked`, pre-processes wikilinks into `<span data-wikilink>`) and `htmlToMarkdown` (recursive DOM-to-Markdown converter) |

## API / Key Components

- **`Editor.svelte`** — Props: `content: string`, `onchange`, `onsave`, `readonly`. Exposes `getContent()` and `focus()`. Reactively syncs external content changes via `$effect`.
- **`TiptapEditor.svelte`** — Same prop interface. Internally converts Markdown to HTML on mount and back to Markdown on every update. Includes Ctrl/Cmd+S save handler.

### Wikilink Syntax

Both editors support `[[target]]`, `[[target|display text]]`, and `[[kb:target]]` cross-KB syntax via `WIKILINK_REGEX` (`wikilink-utils.ts`). `parseWikilinks()` extracts structured `WikilinkMatch` objects; `renderWikilinks()` replaces wikilinks in rendered HTML with anchor tags, supporting red links for missing entries via an optional `existingIds` set.

### Slash Commands (CodeMirror)

`slashCommandCompletions` in `web/src/lib/editor/codemirror/slash-commands.ts` defines the `/` completion menu triggered at line start or after whitespace (headings, callouts, code blocks, tables, wikilinks, dates, dividers, tasks, blockquotes).

### Callout Rendering

`renderCallouts()` in `web/src/lib/editor/callouts.ts` post-processes HTML output from `marked` to transform Obsidian-compatible blockquote callouts (`> [!info] Title`) into styled `<div class="callout callout-info">` elements.

## Design Notes

- **Markdown persistence (known round-trip rewrite: `#2139`).** `TiptapEditor.svelte` converts Markdown to HTML via `markdownToHtml` on load and back via `htmlToMarkdown` on save. That round-trip is not byte-identical and can rewrite Markdown formatting on load/save (tracked in `#2139`).
- **Wikilink pill decorations in CodeMirror** use `MatchDecorator` with `Decoration.replace` to show styled pills, hiding the decoration when the cursor is inside a wikilink so the user can edit the raw syntax.
- **Entry title autocomplete** in CodeMirror fetches titles from the REST API (`api.getEntryTitles`) with a TTL cache.
- **Theme integration** respects `uiStore.theme`, toggling between dark and light CodeMirror themes.

## Consumers

- **Entry edit page** — switches between `Editor.svelte` and `TiptapEditor.svelte` based on user preference
- **Rendered Markdown views** — use `renderWikilinks()` and `renderCallouts()` to post-process displayed content

## Related

- [[web-frontend]] — parent SvelteKit application
- [[search-service]] — entry title autocomplete relies on search/listing endpoints
- [[entry-model]] — wikilinks reference entry IDs defined by the entry model
