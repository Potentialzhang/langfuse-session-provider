#!/usr/bin/env bash
set -euo pipefail

project_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
config_dir=${CONFIG_DIR:-"$project_dir/runtime/config"}
data_dir=${DATA_DIR:-"$project_dir/runtime/data"}
host_port=${HOST_PORT:-8080}
config_file="$config_dir/langfuse-session-provider.env"
template_file="$project_dir/deploy/config/langfuse-session-provider.env.example"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed or not on PATH." >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Docker daemon is not running. Start Docker/Colima, then run this script again." >&2
  exit 1
fi

mkdir -p "$config_dir" "$data_dir"

if [ ! -f "$config_file" ]; then
  cp "$template_file" "$config_file"
  chmod 600 "$config_file"
  echo "Created configuration template: $config_file" >&2
  echo "Fill in Langfuse URL, API keys, and service credentials, then run this command again." >&2
  exit 2
fi

export CONFIG_DIR="$config_dir"
export DATA_DIR="$data_dir"
export HOST_PORT="$host_port"
# Run as the host user so the SQLite data directory remains readable/writable on Linux hosts.
export RUN_AS_UID="${RUN_AS_UID:-$(id -u)}"
export RUN_AS_GID="${RUN_AS_GID:-$(id -g)}"

docker compose --project-directory "$project_dir" -f "$project_dir/docker-compose.yml" up -d --build
echo "Service started: http://127.0.0.1:${HOST_PORT}"
echo "Config directory: $CONFIG_DIR"
echo "Data directory: $DATA_DIR"
echo "Start Codex worker separately on this host: $project_dir/scripts/codex-worker.sh"
