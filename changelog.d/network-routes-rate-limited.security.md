- **Every REST route that reaches the network or starts git is rate limited.**
  The `/api/repos` routes are limited per principal: subscribe, fork, sync and
  pull request at 5 a minute, the GitHub repository listing at 10, unsubscribe
  at 30, and the repository reads at 100; `/auth/github/callback` (10) and
  `/auth/github/status` (30) per client. An over-limit request gets 429 with
  `Retry-After` and starts no git or GitHub work. A test fails for any new
  route registered without a limit.
