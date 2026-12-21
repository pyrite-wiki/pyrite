- **Pyrite refuses recursive YAML aliases on load (#1602).** Entry frontmatter
  and `kb.yaml` used to read a reference back to its own collection as `null`.
  Run `pyrite index health` locally to find the file and key. Replace the
  recursive reference with the intended value. Shared defaults and other
  non-recursive aliases still work.
