#!/bin/bash
# Update the demo site to main, the latest release, and redeploy it.
# Run as the deploy user: bash ~/pyrite/deploy/demo/update.sh [tag]
# Without a tag, use PYRITE_REF or main. A tag older than the checkout is refused:
# for a rollback, review the printed checkout command and redeploy manually.
set -e

bash "$(dirname "$0")/../checkout-release.sh" "$0" "${1:-${PYRITE_REF:-main}}"

cd ~/pyrite-kb-demo
git pull

cd ~/pyrite
docker compose -f deploy/demo/docker-compose.yml up -d --build

echo "Updated and restarted."
docker compose -f deploy/demo/docker-compose.yml ps
docker compose -f deploy/demo/docker-compose.yml exec pyrite pyrite --version 2>/dev/null || true
