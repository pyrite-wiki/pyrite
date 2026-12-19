- An update of an entry whose `importance` is a whole number outside SQLite's 64-bit
  integer is refused before the file is written, with a validation error that names
  the field, instead of rewriting the file and then answering `NO_OUTCOME` (#1584).
