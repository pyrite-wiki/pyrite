# Deployment scripts

`selfhost/`, `journalists/` and `demo/` set up and update real servers. Before
changing them:

- **Existing servers keep their history.** Setup has cloned `dev`, so servers
  already running update from it. A change to the default ref (the branch or tag that
  setup and update check out) must say how those servers move over: what the
  update prints, and what the operator runs to keep their current behaviour.
  The changelog fragment should say the same.
- **The demo tracks `main`, the latest release.** `selfhost/` and `journalists/`
  use the newest `vX.Y.Z` tag. [ADR-0025](../kb/adrs/0025-release-workflow.md)
  sets what the demo tracks and how it rolls back. A change to either is the
  maintainer's decision. Ask on the issue first, and update the ADR to match
  once it is decided.
- **Refuse rather than clobber.** An update should stop before redeploying when
  the checkout has local changes or the switch would leave commits behind, and
  should never run `git reset --hard` or `git clean` on a server.
