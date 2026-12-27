- **`qa validate` and `ci` skip rubric checks for an unreadable KB (#1606).**
  They used to report rubric violations even when they could not load `kb.yaml`.
  They still report `kb_unreadable`, run structural checks on the index and
  validate the other KBs.
