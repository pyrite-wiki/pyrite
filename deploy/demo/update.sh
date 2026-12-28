#!/bin/bash
# Pull latest release and redeploy the demo site.
# Run as the deploy user: bash ~/pyrite/deploy/demo/update.sh [tag]
# Without a tag, use PYRITE_REF or the newest vX.Y.Z tag.
# For a rollback, review the printed checkout command and redeploy manually.
set -e

bash "$(dirname "$0")/../checkout-release.sh" "$0" "${1:-}"

cd ~/pyrite-kb-demo
git pull

cd ~/pyrite
docker compose -f deploy/demo/docker-compose.yml up -d --build

echo "Updated and restarted."
docker compose -f deploy/demo/docker-compose.yml ps
docker compose -f deploy/demo/docker-compose.yml exec pyrite pyrite --version 2>/dev/null || true
