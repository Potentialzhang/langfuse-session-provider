#!/usr/bin/env bash
set -euo pipefail

project_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed or not on PATH." >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Docker daemon is not running. Start Docker/Colima, then run this script again." >&2
  exit 1
fi

echo "Building langfuse-session-provider image..."
docker compose --project-directory "$project_dir" -f "$project_dir/docker-compose.yml" build
echo "Build complete: langfuse-session-provider:local"
