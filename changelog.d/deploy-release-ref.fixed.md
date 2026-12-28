- The self-hosted, demo and journalists deployment scripts select the latest
  `v*` tag by default. Set `PYRITE_REF` to choose a different ref. Updates
  stop before redeploying if the checkout has local changes or the target
  would leave commits behind (#2141).
