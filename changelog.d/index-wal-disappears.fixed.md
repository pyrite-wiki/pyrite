- Opening an index while another process closes it no longer fails on a
  missing SQLite write-ahead log or reports a healthy index as truncated
  when the last writer checkpoints its pages (#3002).
