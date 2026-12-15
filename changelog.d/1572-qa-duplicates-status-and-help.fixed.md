`pyrite qa duplicates` compares a status without the spaces round it, so
`status: " done "` is settled work like `done`. Its `--threshold` help says the
value is a number from 0 to 1. `qa validate` reports the unknown names of one
`settled_statuses` list in one warning (the first ten and the count of the
rest), and the QA component page lists the `rubric_action` error among the
sources of `config_error` (#1572).
