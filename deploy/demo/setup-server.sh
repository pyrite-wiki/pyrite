#!/bin/bash
# Bootstrap script for a fresh Hetzner CX32 running Ubuntu 24.04
# Run as root: bash setup-server.sh
# Deploy the newest vX.Y.Z tag unless PYRITE_REF names a different ref.
set -e

echo "=== Installing Docker ==="
curl -fsSL https://get.docker.com | sh

echo "=== Creating deploy user ==="
useradd -m -s /bin/bash -G docker deploy

echo "=== Cloning repos and starting services ==="
su - deploy -c '
  set -e
  git clone --no-checkout https://github.com/pyrite-wiki/pyrite.git ~/pyrite
  cd ~/pyrite
  ref=${1:-$(git tag --list "v*" --sort=-v:refname | grep -E "^v[0-9]+\.[0-9]+\.[0-9]+$" | head -n1)}
  if [ -z "$ref" ]; then
    echo "No release tag (vX.Y.Z) found. Set PYRITE_REF to select a ref." >&2
    exit 1
  fi
  if ! target=$(git rev-parse -q --verify --end-of-options "$ref^{commit}" ||
                git rev-parse -q --verify "refs/remotes/origin/$ref^{commit}"); then
    echo "Unknown Pyrite ref $ref" >&2
    exit 1
  fi
  git checkout --detach "$target"
  printf "Deploying Pyrite %s (%s)\n" "$ref" "$(git rev-parse --short HEAD)"
  git clone https://github.com/pyrite-wiki/pyrite-kb-demo.git ~/pyrite-kb-demo
  docker compose -f deploy/demo/docker-compose.yml up -d --build

  echo "Waiting for Pyrite to become healthy..."
  timeout 120 bash -c "until docker compose -f deploy/demo/docker-compose.yml exec -T pyrite python -c \"import urllib.request; urllib.request.urlopen(\\\"http://localhost:8088/health\\\")\" 2>/dev/null; do sleep 5; done"

  echo "Seeding demo KBs..."
  docker compose -f deploy/demo/docker-compose.yml exec -T pyrite bash /app/deploy/demo/seed.sh
' -- bash "${PYRITE_REF:-}"

echo ""
echo "=== Setup complete ==="
echo "Point demo.pyrite.wiki DNS (A record) to this server's IP."
echo "Caddy will provision TLS automatically once DNS propagates."
