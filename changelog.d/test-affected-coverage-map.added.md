- For contributors: `scripts/test-affected --run` runs the tests that CI recorded
  running the functions you changed, those that catch most failures first, in
  about a minute, and says what it left to CI and when to widen. `--pins`,
  `--wide`, `--affected` and `--full` widen it; the pre-push hook always adds core
  and pins. Without a coverage map it selects as before and says so (#2695).
