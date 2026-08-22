#!/usr/bin/env bash
set -euo pipefail

project_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
  echo "Docker daemon is not running." >&2
  exit 1
fi
export CONFIG_DIR=${CONFIG_DIR:-"$project_dir/runtime/config"}
export DATA_DIR=${DATA_DIR:-"$project_dir/runtime/data"}
docker compose --project-directory "$project_dir" -f "$project_dir/docker-compose.yml" down
