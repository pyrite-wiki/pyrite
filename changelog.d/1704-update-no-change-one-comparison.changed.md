- **An update that only respells a number is reported unchanged (#1704).**
  One comparison now decides whether an update changes a value, for the
  write itself and for the `unchanged` report alike, where the two used
  to disagree. A number in another spelling is the same value: sending
  `5` or `5.0` over a file's `importance: 5.0` is reported unchanged and
  the file is left untouched, on MCP `kb_update`, REST `PUT`/`PATCH` and
  CLI `update -f`. The file also keeps its own wording: a file holding
  `importance: high`, which reads back as `5`, echoed with `5.0` over
  MCP or REST `PUT` is reported unchanged and still says `high`, instead
  of being rewritten to `importance: 5`. An accepted importance is still
  stored as an int when the update actually changes the value (#1588).
