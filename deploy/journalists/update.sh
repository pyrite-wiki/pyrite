#!/bin/bash
# Deploy the newest v* tag, or set PYRITE_REF to choose a ref.
# Run as the deploy user: bash ~/pyrite/deploy/journalists/update.sh
set -e

bash "$(dirname "$0")/../checkout-release.sh"
cd ~/pyrite
docker compose -f deploy/journalists/docker-compose.yml up -d --build
echo "Updated and restarted."
