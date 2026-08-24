#!/usr/bin/env bash
set -euo pipefail

# Manage the host-side Codex Worker as one detached process. It deliberately
# delegates configuration loading to codex-worker.sh, so this script never
# reads or prints Langfuse/application credentials.
project_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
data_dir=${DATA_DIR:-"$project_dir/runtime/data"}
pid_file=${CODEX_WORKER_PID_FILE:-"$data_dir/codex-worker.pid"}
log_file=${CODEX_WORKER_LOG_FILE:-"$data_dir/codex-worker.log"}
worker_script="$project_dir/scripts/codex-worker.sh"
action=${1:-status}

is_running() {
  [ -f "$pid_file" ] && kill -0 "$(<"$pid_file")" 2>/dev/null
}

case "$action" in
  start)
    mkdir -p "$data_dir"
    if is_running; then
      echo "Codex Worker is already running (PID $(<"$pid_file"))."
      exit 0
    fi
    rm -f "$pid_file"
    nohup "$worker_script" >>"$log_file" 2>&1 < /dev/null &
    worker_pid=$!
    echo "$worker_pid" >"$pid_file"
    sleep 1
    if ! kill -0 "$worker_pid" 2>/dev/null; then
      echo "Codex Worker exited during startup. Inspect: $log_file" >&2
      rm -f "$pid_file"
      exit 1
    fi
    echo "Codex Worker started in background (PID $worker_pid)."
    echo "Log file: $log_file"
    ;;
  stop)
    if ! is_running; then
      echo "Codex Worker is not running."
      rm -f "$pid_file"
      exit 0
    fi
    worker_pid=$(<"$pid_file")
    kill "$worker_pid"
    for _ in {1..20}; do
      if ! kill -0 "$worker_pid" 2>/dev/null; then
        rm -f "$pid_file"
        echo "Codex Worker stopped."
        exit 0
      fi
      sleep 0.5
    done
    echo "Codex Worker did not stop in time (PID $worker_pid)." >&2
    exit 1
    ;;
  status)
    if is_running; then
      echo "Codex Worker is running (PID $(<"$pid_file"))."
      echo "Log file: $log_file"
    else
      echo "Codex Worker is not running."
      rm -f "$pid_file"
      exit 1
    fi
    ;;
  logs)
    touch "$log_file"
    exec tail -n 100 -f "$log_file"
    ;;
  *)
    echo "Usage: $(basename "$0") {start|stop|status|logs}" >&2
    exit 2
    ;;
esac
