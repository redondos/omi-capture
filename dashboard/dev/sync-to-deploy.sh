#!/usr/bin/env bash
# Copy the dashboard source into a deployment repo worktree's docker/omi-dashboard/,
# where build.sh builds the image in-cluster.
#   dashboard/dev/sync-to-deploy.sh ../deploy-repo-worktree
set -euo pipefail
DEST="${1:?usage: sync-to-deploy.sh <deployment repo worktree>}/docker/omi-dashboard"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$DEST"
rsync -a --delete \
  --exclude .venv --exclude __pycache__ --exclude node_modules --exclude dist \
  --exclude screenshots --exclude build.sh \
  "$HERE/Dockerfile" "$HERE/API.md" "$HERE/api" "$HERE/web" "$DEST/"
echo "synced to $DEST"
