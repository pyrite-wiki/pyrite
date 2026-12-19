# White-labeling a Pyrite deployment

> **Experimental:** the web UI and `pyrite serve` are experimental in 0.27.

Pyrite ships as "Pyrite" out of the box, but an operator running a
branded instance (for example, a hostname like `investigate.transparencycascade.org`) can
re-skin the UI and rendered output under a custom identity. This is
**cosmetic re-skinning, not attribution removal** — Pyrite is open
source and the "Powered by Pyrite" credit always remains visible in
the web UI footer and in KB export trailers.

## Quick start

1. Create a branding folder:

   ```
   /etc/pyrite/branding/
   ├── branding.yaml
   ├── logo.png          # optional, 512×512
   └── wordmark.png      # optional, wide banner
   ```

2. Point Pyrite at it:

   ```bash
   export PYRITE_BRANDING_DIR=/etc/pyrite/branding
   pyrite serve
   ```

3. The web UI, KB README footer, and MCP
   `research_topic` prompt message all render under the new identity.

Unsetting `PYRITE_BRANDING_DIR` restores defaults — no code changes
needed.

See `deploy/branding-examples/transparency-cascade/` for a complete,
production-ready example with real assets and an annotated
`branding.yaml`.

## The branding folder

```
branding/
├── branding.yaml          # canonical config (required to brand)
├── logo.png               # square icon (sidebar and home page)
├── wordmark.png           # horizontal wordmark (login and register)
├── favicon.ico            # optional; serialized as favicon_url when set (no fallback from logo; not yet wired in web UI)
├── apple-touch-icon.png   # optional; reserved (parsed-only; omitted from /config/branding and not wired in web UI)
└── og-image.png           # optional; 1200×630 social-share card
```

All files except `branding.yaml` are optional. If an asset is not
shipped, the corresponding surface falls back gracefully to a text
rendering of the brand name.

## `branding.yaml` fields

Fields below are marked by their current wiring status:

- **Wired**: serialized by `/config/branding` (or read on the server for `mcp.agent_prompt_brand`) and rendered/applied today.
- **Serialized only**: parsed, validated, and returned by `/config/branding` (and stored on `brandStore`), but not yet rendered by any component under `web/src/`.
- **Parsed-only (reserved)**: parsed and validated as a string in `branding.yaml`, omitted from `/config/branding`, and not yet read or rendered by `web/src/`.

| Field | Status | Purpose |
|-------|--------|---------|
| `name` | Wired | Display name. Replaces "Pyrite" in the sidebar, page titles, home/login/register headings, entry pages' JSON-LD publisher, and KB export footer. |
| `tagline` | Serialized only | Optional subtitle. Returned by `/config/branding` in `brandStore.tagline`, but not yet rendered in `web/src/` (the landing page currently shows static copy). |
| `primary_color` | Wired | Hex color. Drives the `--brand-primary` CSS custom property used for accent coloring (such as login/register fallback headings). |
| `site_url` | Wired | Canonical URL for `<meta property="og:url">` and `<link rel="canonical">` on the home page and entry pages. An absolute `http(s)` URL or empty. |
| `support_url` | Serialized only | Optional support/contact URL. Validated (`http(s)` URL, `mailto:` URI, or empty) and returned by `/config/branding` in `brandStore.support_url`, but not yet rendered in `web/src/`. |
| `footer_credit_url` | Wired | Where the "Powered by Pyrite" footer link points. An absolute `http(s)` URL or empty. Default: `https://pyrite.wiki`. |
| `logo` | Wired | Filename of the square icon (relative to the branding folder). Serialized as `logo_url` and rendered in the sidebar and home page hero. |
| `wordmark` | Wired | Filename of the horizontal wordmark (relative to the branding folder). Serialized as `wordmark_url` and rendered on the login and register pages. |
| `favicon` | Serialized only | Filename of the browser-tab favicon (relative to the branding folder). Serialized as `favicon_url` when set (`null` when unset; not derived from `logo`), but no component under `web/src/` binds `brandStore.favicon_url` yet. |
| `apple_touch_icon` | Parsed-only (reserved) | Filename of the iOS home-screen icon. Validated as a string in `branding.yaml`, but omitted from `/config/branding` and not wired in `web/src/`. |
| `logo_light`, `logo_dark`, `wordmark_light`, `wordmark_dark` | Parsed-only (reserved) | Theme-specific logo/wordmark filenames. Validated as strings in `branding.yaml`, but omitted from `/config/branding` and not wired in `web/src/`. |
| `invert_on_dark` | Wired | When `true`, the UI applies `filter: invert(1)` to `logo_url` and `wordmark_url` on dark theme. Ship a single black-on-transparent asset and let CSS invert it for dark mode. |
| `meta.description` | Wired | Page-level meta description (`description`, `og:description`, and `twitter:description` on the home page). |
| `meta.og_image_path` | Wired | Filename of the social-share card. Serialized as `og_image_url` and rendered in `og:image` on the home page and entry pages. |
| `mcp.agent_prompt_brand` | Wired (backend MCP) | Brand name injected into the MCP `research_topic` prompt's `user` message (not exposed on `/config/branding`). Defaults to `name`. The MCP protocol handshake server name stays `pyrite-{tier}`. |

### Theme variants (reserved)

`branding.yaml` parses and validates explicit light/dark asset variant fields,
but they are **parsed-only / reserved** today:

```yaml
logo_light: "logo-black.png"
logo_dark: "logo-white.png"
wordmark_light: "wordmark-black.png"
wordmark_dark: "wordmark-white.png"
invert_on_dark: false
```

`/config/branding` (`BrandingConfig.to_public_dict()`) does not serialize
`logo_light`, `logo_dark`, `wordmark_light`, or `wordmark_dark`, and the web UI
only reads `logo_url` and `wordmark_url`. Until theme variants are wired in a
future release, use `logo` / `wordmark` with `invert_on_dark: true` when dark
mode inversion is needed.

## What gets branded

| Surface | Branded? |
|---------|----------|
| Web UI sidebar, login/register/home headings | Yes — rendered from the store |
| Browser tab title | Yes — updated on hydration (brief "Pyrite" flash before) |
| Entry page `<title>`, og tags and JSON-LD publisher (the web app) | Yes |
| KB export (README) footer | Yes — "Generated by {brand} (powered by Pyrite) on DATE" |
| MCP `research_topic` prompt (`user` message) | Yes: "access to {brand} knowledge bases (powered by Pyrite)" |
| `<footer>Powered by Pyrite</footer>` | **Always visible** — cannot be disabled |
| HTTP User-Agents (clipper, URL checker) | **Stays `Pyrite-*`** — honest on-the-wire identity |
| MCP protocol handshake server name | **Stays `pyrite-{tier}`** (machine identity) |
| CLI (`pyrite …`), Python package name, log prefixes | **Unchanged** |

## Operational notes

- **Branding URLs.** A `branding.yaml` whose `site_url`, `support_url` or
  `footer_credit_url` uses any other scheme is rejected as invalid, like any
  other malformed field. Files under `/branding/` are served with `nosniff`
  and the server's Content-Security-Policy plus `sandbox`.
- **CDN caching.** `/config/branding` and `/branding/{file}` are
  public endpoints with no explicit cache headers in V1. Behind a CDN,
  assume these may be cached for a few minutes after edits.
- **Asset path safety.** The `/branding/{filename}` endpoint rejects
  any path containing `..` or absolute-path components. Only files
  directly inside the configured branding folder are served.
- **Env-var precedence.** `PYRITE_BRANDING_DIR` is read at startup
  only. Restart the Pyrite server after changing the env var.

## Example folders shipped in-tree

| Path | Description |
|------|-------------|
| `deploy/branding-examples/default/` | Documents the config format with inline comments. Pyrite's defaults are compiled in — this folder isn't loaded automatically. |
| `deploy/branding-examples/transparency-cascade/` | Complete working example for an example hostname (`investigate.transparencycascade.org`): real logo + wordmark, tuned color, full metadata. |

## Out of scope (V1)

- Full theme palette customization beyond a single `primary_color`
- Per-KB branding (multi-tenant use case)
- Runtime admin UI for editing branding
- Email template branding (no emails sent today)

If you need any of these, file a ticket against the
`epic-pyrite-publication-strategy` epic.
