- A collection query with a `date_to:` bound no longer returns entries that
  have no date. Undated entries already fell out of `date_from:` and out of
  the SQL `date <= :date_to` path; `_post_filter` now drops them for
  `date_to:` too, so the CLI, REST query-preview, virtual collections and
  export agree (#2456).
