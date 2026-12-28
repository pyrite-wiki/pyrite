- The self-hosted, demo and journalists deployment scripts select the latest
  `vX.Y.Z` release tag by default. Updates stop before redeploying if the
  checkout has local changes or the target would leave commits behind (#2141).
  If you set up from `dev`, set `PYRITE_REF=dev` on every update to keep
  following that branch. Self-hosted and demo setup now stop before seeding
  if the health check times out.
