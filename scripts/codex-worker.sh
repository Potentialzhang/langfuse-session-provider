#!/usr/bin/env bash
set -euo pipefail

# Run this on the host that has Codex CLI and the vibecoding-assessor skill.
# It deliberately does not load the provider's Langfuse credential file.
project_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
data_dir=${DATA_DIR:-"$project_dir/runtime/data"}
config_dir=${CONFIG_DIR:-"$project_dir/runtime/config"}
local_env_file=${PROVIDER_ENV_FILE:-"$project_dir/.env"}
docker_env_file="$config_dir/langfuse-session-provider.env"
config_file=""
config_kind="none"
if [ -f "$docker_env_file" ]; then
  # Prefer the Docker deployment configuration. A leftover project .env can
  # otherwise make the host Worker silently point at a different local DB.
  config_file="$docker_env_file"
  config_kind="docker"
elif [ -f "$local_env_file" ]; then
  config_file="$local_env_file"
  config_kind="local"
fi

# Read only queue and worker-specific values without sourcing the credential-bearing file.
if [ -n "$config_file" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      CODEX_COMMAND=*|CODEX_SKILL_PATH=*|CODEX_EXEC_EXTRA_ARGS=*|CODEX_WORKER_TIMEOUT_SECONDS=*|WORKER_DATABASE_PATH=*|WORKER_JOBS_PATH=*) export "$line" ;;
      # A local, non-Docker deployment may store host paths in .env. Docker's
      # /data paths are intentionally never imported into the host Worker.
      DATABASE_PATH=*|ASSESSMENT_JOBS_PATH=*)
        if [ "$config_kind" = "local" ]; then export "$line"; fi
        ;;
    esac
  done < "$config_file"
fi

database_path=${WORKER_DATABASE_PATH:-${DATABASE_PATH:-"$data_dir/provider.db"}}
jobs_path=${WORKER_JOBS_PATH:-${ASSESSMENT_JOBS_PATH:-"$(dirname "$database_path")/assessment-jobs"}}

# Print only operational, non-secret settings.  In particular, do not print the
# Langfuse key, application password or API token contained in the same config
# file.  These lines make it easy to verify that the host Worker is looking at
# the same mounted SQLite database and jobs directory as the web container.
echo "Codex Worker starting with the following effective configuration:"
echo "  project directory: $project_dir"
echo "  config file: ${config_file:-<none>} ($config_kind mode)"
echo "  DATA_DIR: $data_dir"
echo "  database path: $database_path"
echo "  assessment jobs path: $jobs_path"
echo "  CODEX_COMMAND: ${CODEX_COMMAND:-codex}"
echo "  CODEX_SKILL_PATH: ${CODEX_SKILL_PATH:-<not set>}"
echo "  CODEX_WORKER_TIMEOUT_SECONDS: ${CODEX_WORKER_TIMEOUT_SECONDS:-3600}"
if [ -n "${CODEX_EXEC_EXTRA_ARGS:-}" ]; then
  echo "  CODEX_EXEC_EXTRA_ARGS: <configured; value hidden>"
else
  echo "  CODEX_EXEC_EXTRA_ARGS: <not set>"
fi
echo "  LANGFUSE/APP credentials: <not loaded by Worker>"
echo "Worker process is launching; the next line reports the queue status read from this database."
cd "$project_dir"

exec python3.11 "$project_dir/scripts/codex-worker.py" \
  --database-path "$database_path" \
  --jobs-path "$jobs_path" \
  "$@"
