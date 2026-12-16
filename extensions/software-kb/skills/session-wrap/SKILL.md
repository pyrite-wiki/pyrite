---
name: session-wrap
description: "Wrap up work on a claimed Pyrite software KB item: log decisions and rejected approaches, record new ADRs, update components, validate, and submit for review."
---

# Session Wrap

Use this skill after implementing and testing the code change for a claimed backlog item to record decisions in the project memory and move the item to `review`.

See the [software-kb README](https://github.com/pyrite-wiki/pyrite/blob/v0.27.0/extensions/software-kb/README.md) for the backlog lifecycle and link vocabulary, and [JSON contracts](https://github.com/pyrite-wiki/pyrite/blob/v0.27.0/docs/json-contracts.md) for CLI output and refusal shapes.

## Scope and limits

- **Writes under `kb/` only** (work logs, ADRs, component descriptions, links, and the backlog item's transition to `review`, alongside the code changes the claimed item itself required).
- **Never does:** `git push`, `git commit`, edit unrelated files outside `kb/`, delete an entry it did not write in this session, accept a `proposed` item without the developer's instruction, edit an existing accepted ADR's decision in place, or hand-edit YAML frontmatter.

## Steps

### 0. Preflight

Confirm the extension is installed, the KB is registered, and the index is current:

```bash
pyrite sw --help
```

```bash
pyrite kb list
```

- **If `pyrite sw` is missing (exit 2):** print the install line from the [main README](https://github.com/pyrite-wiki/pyrite/blob/v0.27.0/README.md#install) and stop.
- **If `./kb` is not registered:** run `pyrite kb discover --add` (it registers and indexes the KB).
- **If a `pyrite sw` list prints `Warning: index may be stale` on stderr:** its empty answer may be missing entries; run `pyrite index sync` and retry.
- **If a query returns `[]` unexpectedly:** run `pyrite index sync` and `pyrite index health -k <kb>` before continuing.
- **If the session has no claimed item yet:** run `pyrite sw pull-next -k <kb>` and `pyrite sw claim <id> -k <kb> --assignee agent:<name>` first (if `pull-next` is empty or `claim` exits 1, follow the `session-start` skill).

### 1. Log the work session

Record what you built, the design choices you made, approaches you tried and rejected, and any remaining open questions:

```bash
pyrite sw log <id> -k <kb> -s "<summary>" --decisions "<text>" --rejected "<text>" --open-questions "<text>"
```

(MCP equivalent: `sw_log`.)

### 2. Record a new ADR if the work made a lasting decision

If the implementation introduced or changed an architectural decision:

1. Write the ADR body (`## Context`, `## Decision`, `## Consequences`, and `## Alternatives rejected`, citing the code/commit or ticket source for every claim) to a scratch file, then create the ADR in one call:

```bash
pyrite sw new-adr "<title>" -k <kb> --status proposed --tags <tags> --body-file <file>
```

2. Link the backlog item and affected component using the declared vocabulary in the [software-kb README](https://github.com/pyrite-wiki/pyrite/blob/v0.27.0/extensions/software-kb/README.md#entry-types):

```bash
pyrite link <id> <adr-id> -r tracks -k <kb>
```

```bash
pyrite link <component> <adr-id> -r implements -k <kb>
```

3. If the new ADR replaces an earlier ADR, link it with `supersedes` — never overwrite the old ADR's decision text:

```bash
pyrite link <adr-id> <old-adr-id> -r supersedes -k <kb>
```

### 3. Update the component entry if its surface changed

If a component's public interface, path, or dependencies changed, read the existing entry first (`--body-file` replaces the whole body), then update it:

```bash
pyrite get <component> -k <kb>
```

```bash
pyrite update <component> -k <kb> --body-file <file>
```

- **If an update or create is refused with `SCHEMA_VIOLATION`:** read the refusal's `errors` list for the allowed field values, fix the `-f <field>=<value>` flag, and retry.

### 4. Validate the KB

Run structural QA and fix any errors on the entries you wrote or touched:

```bash
pyrite qa validate <kb>
```

### 5. Submit the item for review

Move the claimed item from `in_progress` to `review`:

```bash
pyrite sw submit <id> -k <kb>
```

(MCP equivalent: `sw_submit`.)

### 6. Report changed KB files

List the created and updated entry IDs and show the working tree status under `kb/` (`git status --short -uall kb/`). Leave committing and pushing to the developer's workflow.
