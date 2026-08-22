#!/usr/bin/env bash
set -euo pipefail

# Run this on the host that has Codex CLI and the vibecoding-assessor skill.
# It deliberately does not load the provider's Langfuse credential file.
project_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
data_dir=${DATA_DIR:-"$project_dir/runtime/data"}
config_dir=${CONFIG_DIR:-"$project_dir/runtime/config"}
local_env_file=${PROVIDER_ENV_FILE:-"$project_dir/.env"}
docker_env_file="$config_dir/langfuse-session-provider.env"
config_file="$docker_env_file"
if [ -f "$local_env_file" ]; then
  config_file="$local_env_file"
fi

# Read only queue and worker-specific values without sourcing the credential-bearing file.
if [ -f "$config_file" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      DATABASE_PATH=*|ASSESSMENT_JOBS_PATH=*|CODEX_COMMAND=*|CODEX_SKILL_PATH=*|CODEX_EXEC_EXTRA_ARGS=*|CODEX_WORKER_TIMEOUT_SECONDS=*) export "$line" ;;
    esac
  done < "$config_file"
fi

database_path=${WORKER_DATABASE_PATH:-${DATABASE_PATH:-"$data_dir/provider.db"}}
jobs_path=${WORKER_JOBS_PATH:-${ASSESSMENT_JOBS_PATH:-"$(dirname "$database_path")/assessment-jobs"}}
cd "$project_dir"

exec python3 "$project_dir/scripts/codex-worker.py" \
  --database-path "$database_path" \
  --jobs-path "$jobs_path" \
  "$@"
