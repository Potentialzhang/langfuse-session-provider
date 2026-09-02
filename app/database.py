from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .normalizer import (
    NormalizedPrompt,
    classify_tool,
    extract_token_usage,
    json_text,
    observation_status,
)


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sync_state (
    source_name TEXT PRIMARY KEY,
    watermark TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    status TEXT NOT NULL,
    from_time TEXT,
    to_time TEXT,
    fetched_count INTEGER NOT NULL DEFAULT 0,
    accepted_count INTEGER NOT NULL DEFAULT 0,
    error TEXT
    ,space_id TEXT NOT NULL DEFAULT 'default'
);

CREATE TABLE IF NOT EXISTS observations (
    observation_id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL DEFAULT 'default',
    trace_id TEXT,
    session_id TEXT,
    user_id TEXT,
    observation_type TEXT,
    start_time TEXT,
    end_time TEXT,
    model TEXT,
    level TEXT,
    input_json TEXT,
    output_json TEXT,
    usage_json TEXT,
    metadata_json TEXT,
    name TEXT,
    status_message TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cached_input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    raw_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_observations_user_time ON observations(user_id, start_time);
CREATE INDEX IF NOT EXISTS idx_observations_session ON observations(user_id, session_id, start_time);

CREATE TABLE IF NOT EXISTS user_prompts (
    prompt_id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL DEFAULT 'default',
    observation_id TEXT NOT NULL REFERENCES observations(observation_id) ON DELETE CASCADE,
    trace_id TEXT,
    session_id TEXT,
    user_id TEXT NOT NULL,
    content TEXT NOT NULL,
    timestamp TEXT,
    model TEXT,
    metadata_json TEXT,
    source TEXT NOT NULL DEFAULT 'explicit_role',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_prompts_user_time ON user_prompts(user_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_prompts_user_session ON user_prompts(user_id, session_id, timestamp);

CREATE TABLE IF NOT EXISTS assessment_batches (
    batch_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'queued',
    from_time TEXT,
    to_time TEXT,
    requested_count INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at TEXT,
    finished_at TEXT
    ,space_id TEXT NOT NULL DEFAULT 'default'
);

CREATE TABLE IF NOT EXISTS assessment_jobs (
    job_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES assessment_batches(batch_id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    from_time TEXT,
    to_time TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    worker_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at TEXT,
    finished_at TEXT,
    error TEXT,
    report_html_name TEXT,
    report_markdown_name TEXT,
    agent_output_name TEXT
    ,space_id TEXT NOT NULL DEFAULT 'default'
);

CREATE INDEX IF NOT EXISTS idx_assessment_jobs_queue ON assessment_jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_assessment_jobs_batch ON assessment_jobs(batch_id, created_at);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def initialize(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA)
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(observations)")}
            migrations = {
                "space_id": "TEXT NOT NULL DEFAULT 'default'",
                "name": "TEXT",
                "status_message": "TEXT",
                "input_tokens": "INTEGER NOT NULL DEFAULT 0",
                "cached_input_tokens": "INTEGER NOT NULL DEFAULT 0",
                "output_tokens": "INTEGER NOT NULL DEFAULT 0",
                "reasoning_output_tokens": "INTEGER NOT NULL DEFAULT 0",
                "total_tokens": "INTEGER NOT NULL DEFAULT 0",
            }
            for column, definition in migrations.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE observations ADD COLUMN {column} {definition}")
            prompt_columns = {row["name"] for row in conn.execute("PRAGMA table_info(user_prompts)")}
            if "source" not in prompt_columns:
                conn.execute("ALTER TABLE user_prompts ADD COLUMN source TEXT NOT NULL DEFAULT 'explicit_role'")
            if "space_id" not in prompt_columns:
                conn.execute("ALTER TABLE user_prompts ADD COLUMN space_id TEXT NOT NULL DEFAULT 'default'")
            for table in ("sync_runs", "assessment_batches", "assessment_jobs"):
                columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
                if "space_id" not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN space_id TEXT NOT NULL DEFAULT 'default'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_observations_space_user_time ON observations(space_id, user_id, start_time)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_prompts_space_user_time ON user_prompts(space_id, user_id, timestamp)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_assessment_jobs_space_queue ON assessment_jobs(space_id, status, created_at)")

    def start_sync_run(self, space_id: str, from_time: str, to_time: str) -> int:
        with self.connection() as conn:
            cursor = conn.execute(
                "INSERT INTO sync_runs(status, from_time, to_time, space_id) VALUES ('running', ?, ?, ?)",
                (from_time, to_time, space_id),
            )
            return int(cursor.lastrowid)

    def finish_sync_run(self, run_id: int, *, fetched: int, accepted: int, error: str | None = None) -> None:
        with self.connection() as conn:
            conn.execute(
                """UPDATE sync_runs
                   SET status = ?, finished_at = CURRENT_TIMESTAMP, fetched_count = ?, accepted_count = ?, error = ?
                   WHERE id = ?""",
                ("failed" if error else "succeeded", fetched, accepted, error, run_id),
            )

    def last_watermark(self, space_id: str) -> str | None:
        with self.connection() as conn:
            row = conn.execute("SELECT watermark FROM sync_state WHERE source_name = ?", (f"langfuse:{space_id}",)).fetchone()
            return row["watermark"] if row else None

    def set_watermark(self, space_id: str, value: str) -> None:
        with self.connection() as conn:
            conn.execute(
                """INSERT INTO sync_state(source_name, watermark, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(source_name) DO UPDATE SET watermark = excluded.watermark, updated_at = CURRENT_TIMESTAMP""",
                (f"langfuse:{space_id}", value),
            )

    def upsert_observation(self, observation: dict[str, Any], *, space_id: str = "default") -> None:
        def value(*names: str) -> Any:
            for name in names:
                result = observation.get(name)
                if result not in (None, ""):
                    return result
            return None

        remote_observation_id = str(value("id", "observationId") or "")
        if not remote_observation_id:
            raise ValueError("Langfuse observation has no id")
        observation_id = self._scoped_id(space_id, remote_observation_id)
        usage = extract_token_usage(observation)
        with self.connection() as conn:
            conn.execute(
                """INSERT INTO observations(
                    observation_id, space_id, trace_id, session_id, user_id, observation_type, start_time, end_time,
                    model, level, input_json, output_json, usage_json, metadata_json, name, status_message,
                    input_tokens, cached_input_tokens, output_tokens, reasoning_output_tokens, total_tokens, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(observation_id) DO UPDATE SET
                    trace_id=excluded.trace_id, session_id=excluded.session_id, user_id=excluded.user_id,
                    observation_type=excluded.observation_type, start_time=excluded.start_time, end_time=excluded.end_time,
                    model=excluded.model, level=excluded.level, input_json=excluded.input_json,
                    output_json=excluded.output_json, usage_json=excluded.usage_json,
                    metadata_json=excluded.metadata_json, name=excluded.name, status_message=excluded.status_message,
                    input_tokens=excluded.input_tokens, cached_input_tokens=excluded.cached_input_tokens,
                    output_tokens=excluded.output_tokens, reasoning_output_tokens=excluded.reasoning_output_tokens,
                    total_tokens=excluded.total_tokens, raw_json=excluded.raw_json,
                    fetched_at=CURRENT_TIMESTAMP""",
                (
                    observation_id, space_id,
                    value("traceId", "trace_id"),
                    value("sessionId", "session_id"),
                    value("userId", "user_id"),
                    value("type", "observationType"),
                    value("startTime", "start_time", "createdAt"),
                    value("endTime", "end_time"),
                    value("model", "providedModelName", "internalModelId", "modelId"),
                    value("level"),
                    json_text(observation.get("input")),
                    json_text(observation.get("output")),
                    json_text(observation.get("usage") or observation.get("usageDetails")),
                    json_text(observation.get("metadata")),
                    value("name"),
                    value("statusMessage", "status_message", "status"),
                    usage["input_tokens"],
                    usage["cached_input_tokens"],
                    usage["output_tokens"],
                    usage["reasoning_output_tokens"],
                    usage["total_tokens"],
                    json_text(observation),
                ),
            )

    def upsert_prompts(self, prompts: list[NormalizedPrompt], *, space_id: str = "default") -> int:
        if not prompts:
            return 0
        with self.connection() as conn:
            for prompt in prompts:
                if not prompt.user_id:
                    continue
                conn.execute(
                    """INSERT INTO user_prompts(
                        prompt_id, space_id, observation_id, trace_id, session_id, user_id, content, timestamp, model, metadata_json, source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(prompt_id) DO UPDATE SET
                        trace_id=excluded.trace_id, session_id=excluded.session_id, user_id=excluded.user_id,
                        content=excluded.content, timestamp=excluded.timestamp, model=excluded.model,
                        metadata_json=excluded.metadata_json, source=excluded.source""",
                    (
                        self._scoped_id(space_id, prompt.prompt_id), space_id, self._scoped_id(space_id, prompt.observation_id), prompt.trace_id, prompt.session_id,
                        prompt.user_id, prompt.content, prompt.timestamp, prompt.model, json_text(prompt.metadata), prompt.source,
                    ),
                )
        return len([prompt for prompt in prompts if prompt.user_id])

    def list_users(self, from_time: str | None = None, to_time: str | None = None, *, space_id: str = "default") -> list[dict[str, Any]]:
        where, values = self._time_clause("o.start_time", from_time, to_time, "o.space_id = ? AND o.user_id IS NOT NULL AND o.user_id <> ''", [space_id])
        prompt_where, prompt_values = self._time_clause("p.timestamp", from_time, to_time, "p.space_id = o.space_id AND p.user_id = o.user_id")
        with self.connection() as conn:
            rows = conn.execute(
                f"""SELECT o.user_id,
                    (SELECT COUNT(*) FROM user_prompts p {prompt_where}) AS prompt_count,
                    COUNT(DISTINCT COALESCE(o.session_id, o.trace_id, o.observation_id)) AS session_count,
                    MIN(o.start_time) AS first_seen_at, MAX(o.start_time) AS last_seen_at
                    FROM observations o {where} GROUP BY o.user_id ORDER BY last_seen_at DESC""",
                prompt_values + values,
            ).fetchall()
        return [dict(row) for row in rows]

    def list_sessions(self, user_id: str, from_time: str | None = None, to_time: str | None = None, *, space_id: str = "default") -> list[dict[str, Any]]:
        where, values = self._time_clause("o.start_time", from_time, to_time, "o.space_id = ? AND o.user_id = ?", [space_id, user_id])
        prompt_where, prompt_values = self._time_clause(
            "p.timestamp", from_time, to_time,
            "p.space_id = o.space_id AND p.user_id = o.user_id AND COALESCE(p.session_id, p.trace_id, p.observation_id) = COALESCE(o.session_id, o.trace_id, o.observation_id)",
        )
        with self.connection() as conn:
            rows = conn.execute(
                f"""SELECT COALESCE(o.session_id, o.trace_id, o.observation_id) AS session_key,
                    (SELECT COUNT(*) FROM user_prompts p {prompt_where}) AS prompt_count,
                    MIN(o.start_time) AS first_seen_at, MAX(o.start_time) AS last_seen_at
                    FROM observations o {where}
                    GROUP BY session_key ORDER BY last_seen_at DESC""",
                prompt_values + values,
            ).fetchall()
        return [dict(row) for row in rows]

    def export_user(self, user_id: str, from_time: str | None = None, to_time: str | None = None, *, space_id: str = "default") -> dict[str, Any]:
        sessions = self.list_sessions(user_id, from_time, to_time, space_id=space_id)
        observation_where, observation_values = self._time_clause(
            "start_time", from_time, to_time, "space_id = ? AND user_id = ?", [space_id, user_id]
        )
        prompt_where, prompt_values = self._time_clause("timestamp", from_time, to_time, "space_id = ? AND user_id = ?", [space_id, user_id])
        with self.connection() as conn:
            prompt_rows = conn.execute(
                f"""SELECT prompt_id, observation_id, trace_id, session_id, content, timestamp, model, metadata_json, source
                    FROM user_prompts {prompt_where} ORDER BY timestamp, prompt_id""",
                prompt_values,
            ).fetchall()
            observation_rows = conn.execute(
                f"""SELECT observation_id, trace_id, session_id, observation_type, start_time, end_time, model, level,
                    name, status_message, input_json, output_json, usage_json, metadata_json,
                    input_tokens, cached_input_tokens, output_tokens, reasoning_output_tokens, total_tokens
                    FROM observations {observation_where} ORDER BY start_time, observation_id""",
                observation_values,
            ).fetchall()
        grouped: dict[str, dict[str, Any]] = {
            row["session_key"]: {
                "session_id": row["session_key"],
                "trace_ids": [],
                "first_seen_at": row["first_seen_at"],
                "last_seen_at": row["last_seen_at"],
                "user_prompts": [],
                "process_events": [],
                "token_fields": self._empty_tokens(),
                "tool_names": {},
                "tool_categories": {},
                "tool_outcomes": {},
                "models": [],
            }
            for row in sessions
        }
        for row in prompt_rows:
            item = dict(row)
            item["prompt_id"] = self._source_id(item["prompt_id"])
            item["observation_id"] = self._source_id(item["observation_id"])
            item["metadata_keys"] = self._metadata_keys(item.pop("metadata_json"))
            key = item["session_id"] or item["trace_id"] or item["observation_id"]
            grouped.setdefault(key, self._new_session(key))["user_prompts"].append(item)

        for row in observation_rows:
            item = dict(row)
            item["observation_id"] = self._source_id(item["observation_id"])
            key = item["session_id"] or item["trace_id"] or item["observation_id"]
            session = grouped.setdefault(key, self._new_session(key))
            if item["trace_id"] and item["trace_id"] not in session["trace_ids"]:
                session["trace_ids"].append(item["trace_id"])
            if item["model"] and item["model"] not in session["models"]:
                session["models"].append(item["model"])
            usage = {
                field: int(item[field] or 0)
                for field in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "total_tokens")
            }
            for field, value in usage.items():
                session["token_fields"][field] += value
            category = classify_tool(str(item["name"] or ""), str(item["observation_type"] or ""))
            status = observation_status({"level": item["level"], "statusMessage": item["status_message"]})
            if category:
                session["tool_names"][item["name"] or "unnamed"] = session["tool_names"].get(item["name"] or "unnamed", 0) + 1
                session["tool_categories"][category] = session["tool_categories"].get(category, 0) + 1
                session["tool_outcomes"][status] = session["tool_outcomes"].get(status, 0) + 1
            session["process_events"].append({
                "observation_id": item["observation_id"],
                "trace_id": item["trace_id"],
                "type": item["observation_type"],
                "name": item["name"],
                "tool_category": category,
                "status": status,
                "level": item["level"],
                "status_message_present": bool(item["status_message"]),
                "start_time": item["start_time"],
                "end_time": item["end_time"],
                "model": item["model"],
                "usage": usage,
                "input_present": item["input_json"] not in (None, "null", '""'),
                "output_present": item["output_json"] not in (None, "null", '""'),
                "output_characters": self._json_content_length(item["output_json"]),
                "code_generation_candidate": bool(item["model"] and item["output_json"] not in (None, "null", '""')),
                "metadata_keys": self._metadata_keys(item["metadata_json"]),
            })

        aggregate_tokens = self._empty_tokens()
        aggregate_tools: Counter[str] = Counter()
        aggregate_tool_names: Counter[str] = Counter()
        aggregate_outcomes: Counter[str] = Counter()
        for session in grouped.values():
            for field, value in session["token_fields"].items():
                aggregate_tokens[field] += value
            aggregate_tools.update(session["tool_categories"])
            aggregate_tool_names.update(session["tool_names"])
            aggregate_outcomes.update(session["tool_outcomes"])
        return {
            "schema_version": "langfuse-assessment-input/1.0",
            "source": "langfuse",
            "space_id": space_id,
            "user_id": user_id,
            "time_range": {"from": from_time, "to": to_time},
            "sessions": list(grouped.values()),
            "session_aggregates": {
                "session_files": len(grouped),
                "records": len(observation_rows),
                "user_prompts": len(prompt_rows),
                "token_fields": aggregate_tokens,
                "tool_categories": dict(aggregate_tools),
                "tool_names": dict(aggregate_tool_names),
                "tool_outcomes": dict(aggregate_outcomes),
                "telemetry_observations": sum(1 for row in observation_rows if row["usage_json"] not in (None, "null", "{}")),
            },
            "filtering": {
                "included": "only explicitly role-labelled user/human/end_user input",
                "excluded": "system, assistant, tool, developer, function, model, and unknown-role content",
            },
            "privacy": {
                "raw_observation_payloads": "retained in the provider database and deliberately omitted from this export",
                "reason": "The assessor needs prompt evidence and structured process telemetry; raw tool arguments, code and assistant output are not required in the standard report input.",
            },
        }

    def raw_observation_count(self, user_id: str, from_time: str | None = None, to_time: str | None = None, *, space_id: str = "default") -> int:
        where, values = self._time_clause("start_time", from_time, to_time, "space_id = ? AND user_id = ?", [space_id, user_id])
        with self.connection() as conn:
            row = conn.execute(f"SELECT COUNT(*) AS count FROM observations {where}", values).fetchone()
        return int(row["count"])

    def iter_raw_observations(self, user_id: str, from_time: str | None = None, to_time: str | None = None, *, space_id: str = "default"):
        where, values = self._time_clause("start_time", from_time, to_time, "space_id = ? AND user_id = ?", [space_id, user_id])
        with self.connection() as conn:
            cursor = conn.execute(
                f"SELECT raw_json FROM observations {where} ORDER BY start_time, observation_id", values
            )
            for row in cursor:
                yield row["raw_json"]

    def iter_exported_prompts(self, user_id: str, from_time: str | None = None, to_time: str | None = None, *, space_id: str = "default"):
        where, values = self._time_clause("timestamp", from_time, to_time, "space_id = ? AND user_id = ?", [space_id, user_id])
        with self.connection() as conn:
            cursor = conn.execute(
                f"""SELECT prompt_id, observation_id, trace_id, session_id, content, timestamp, model, metadata_json, source
                    FROM user_prompts {where} ORDER BY timestamp, prompt_id""", values
            )
            for row in cursor:
                item = dict(row)
                item["prompt_id"] = self._source_id(item["prompt_id"])
                item["observation_id"] = self._source_id(item["observation_id"])
                item["metadata_keys"] = self._metadata_keys(item.pop("metadata_json"))
                yield item

    @staticmethod
    def _scoped_id(space_id: str, source_id: str) -> str:
        """Keep remote identifiers collision-safe without exposing the prefix in exports."""
        # Preserve legacy default-space identifiers so upgrading an existing
        # provider does not duplicate its already-synced observations.
        return source_id if space_id == "default" else f"{space_id}\x1f{source_id}"

    @staticmethod
    def _source_id(storage_id: str | None) -> str | None:
        if storage_id is None:
            return None
        return str(storage_id).partition("\x1f")[2] or str(storage_id)

    @staticmethod
    def _empty_tokens() -> dict[str, int]:
        return {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
            "reasoning_output_tokens": 0,
            "total_tokens": 0,
        }

    def _new_session(self, session_id: str) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "trace_ids": [],
            "first_seen_at": None,
            "last_seen_at": None,
            "user_prompts": [],
            "process_events": [],
            "token_fields": self._empty_tokens(),
            "tool_names": {},
            "tool_categories": {},
            "tool_outcomes": {},
            "models": [],
        }

    @staticmethod
    def _json_content_length(payload: str | None) -> int:
        if not payload:
            return 0
        try:
            value = json.loads(payload)
        except json.JSONDecodeError:
            return 0
        if isinstance(value, str):
            return len(value)
        return len(json.dumps(value, ensure_ascii=False)) if value is not None else 0

    @staticmethod
    def _metadata_keys(payload: str | None) -> list[str]:
        if not payload:
            return []
        try:
            value = json.loads(payload)
        except json.JSONDecodeError:
            return []
        return sorted(str(key) for key in value.keys()) if isinstance(value, dict) else []

    def summary(self, *, space_id: str = "default") -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute(
                """SELECT
                    (SELECT COUNT(*) FROM user_prompts WHERE space_id = ?) AS prompts,
                    (SELECT COUNT(DISTINCT user_id) FROM observations WHERE space_id = ? AND user_id IS NOT NULL AND user_id <> '') AS users,
                    (SELECT COUNT(*) FROM observations WHERE space_id = ?) AS observations,
                    (SELECT COALESCE(SUM(total_tokens), 0) FROM observations WHERE space_id = ?) AS total_tokens,
                    (SELECT MAX(finished_at) FROM sync_runs WHERE space_id = ? AND status = 'succeeded') AS last_success""",
                (space_id, space_id, space_id, space_id, space_id),
            ).fetchone()
            runs = conn.execute(
                "SELECT * FROM sync_runs WHERE space_id = ? ORDER BY id DESC LIMIT 5", (space_id,)
            ).fetchall()
        return {**dict(row), "space_id": space_id, "recent_runs": [dict(run) for run in runs]}

    def create_assessment_batch(
        self, batch_id: str, jobs: list[dict[str, str | None]]
    ) -> None:
        if not jobs:
            raise ValueError("At least one user is required")
        with self.connection() as conn:
            conn.execute(
                """INSERT INTO assessment_batches(batch_id, status, from_time, to_time, requested_count, space_id)
                   VALUES (?, 'queued', ?, ?, ?, ?)""",
                (batch_id, jobs[0].get("from_time"), jobs[0].get("to_time"), len(jobs), jobs[0].get("space_id", "default")),
            )
            conn.executemany(
                """INSERT INTO assessment_jobs(job_id, batch_id, user_id, from_time, to_time, space_id)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (job["job_id"], batch_id, job["user_id"], job.get("from_time"), job.get("to_time"), job.get("space_id", "default"))
                    for job in jobs
                ],
            )

    def fail_assessment_setup(self, job_id: str, message: str) -> None:
        with self.connection() as conn:
            conn.execute(
                """UPDATE assessment_jobs SET status = 'failed', finished_at = CURRENT_TIMESTAMP, error = ?
                   WHERE job_id = ? AND status = 'queued'""",
                (message[:2000], job_id),
            )
            self._refresh_batch_status(conn, self._job_batch_id(conn, job_id))

    def claim_next_assessment_job(self, worker_id: str) -> dict[str, Any] | None:
        """Lease exactly one queued job. A worker intentionally runs jobs serially."""
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT * FROM assessment_jobs WHERE status = 'queued'
                   ORDER BY created_at, job_id LIMIT 1"""
            ).fetchone()
            if row is None:
                return None
            updated = conn.execute(
                """UPDATE assessment_jobs SET status = 'running', worker_id = ?, started_at = CURRENT_TIMESTAMP
                   WHERE job_id = ? AND status = 'queued'""",
                (worker_id, row["job_id"]),
            )
            if updated.rowcount != 1:
                return None
            self._refresh_batch_status(conn, row["batch_id"])
            claimed = conn.execute("SELECT * FROM assessment_jobs WHERE job_id = ?", (row["job_id"],)).fetchone()
            return dict(claimed) if claimed else None

    def finish_assessment_job(
        self,
        job_id: str,
        worker_id: str,
        *,
        succeeded: bool,
        error: str | None = None,
        report_html_name: str | None = None,
        report_markdown_name: str | None = None,
        agent_output_name: str | None = None,
    ) -> None:
        with self.connection() as conn:
            row = conn.execute("SELECT batch_id FROM assessment_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if row is None:
                raise ValueError("Assessment job does not exist")
            result = conn.execute(
                """UPDATE assessment_jobs
                   SET status = ?, finished_at = CURRENT_TIMESTAMP, error = ?, report_html_name = ?,
                       report_markdown_name = ?, agent_output_name = ?
                   WHERE job_id = ? AND status = 'running' AND worker_id = ?""",
                (
                    "succeeded" if succeeded else "failed", error[:2000] if error else None,
                    report_html_name, report_markdown_name, agent_output_name, job_id, worker_id,
                ),
            )
            if result.rowcount != 1:
                raise RuntimeError("Assessment job is not leased by this worker")
            self._refresh_batch_status(conn, row["batch_id"])

    def list_assessment_batches(self, limit: int = 30, *, space_id: str = "default") -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """SELECT b.*, SUM(CASE WHEN j.status = 'queued' THEN 1 ELSE 0 END) AS queued_count,
                          SUM(CASE WHEN j.status = 'running' THEN 1 ELSE 0 END) AS running_count,
                          SUM(CASE WHEN j.status = 'succeeded' THEN 1 ELSE 0 END) AS succeeded_count,
                          SUM(CASE WHEN j.status = 'failed' THEN 1 ELSE 0 END) AS failed_count
                   FROM assessment_batches b LEFT JOIN assessment_jobs j ON j.batch_id = b.batch_id
                   WHERE b.space_id = ? GROUP BY b.batch_id ORDER BY b.created_at DESC LIMIT ?""",
                (space_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_assessment_jobs(self, batch_id: str | None = None, limit: int = 100, *, space_id: str = "default") -> list[dict[str, Any]]:
        with self.connection() as conn:
            if batch_id:
                rows = conn.execute(
                    "SELECT * FROM assessment_jobs WHERE batch_id = ? AND space_id = ? ORDER BY created_at, job_id LIMIT ?",
                    (batch_id, space_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM assessment_jobs WHERE space_id = ? ORDER BY created_at DESC, job_id DESC LIMIT ?", (space_id, limit)
                ).fetchall()
            return [dict(row) for row in rows]

    def assessment_job_status_counts(self) -> dict[str, int]:
        """Return a compact, non-sensitive queue snapshot for Worker startup logs."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS count FROM assessment_jobs GROUP BY status ORDER BY status"
            ).fetchall()
        return {str(row["status"]): int(row["count"]) for row in rows}

    def get_assessment_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM assessment_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def retry_assessment_job(self, job_id: str) -> dict[str, Any]:
        """Return a failed personal job to the serial queue without changing its frozen input."""
        with self.connection() as conn:
            row = conn.execute("SELECT batch_id FROM assessment_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if row is None:
                raise ValueError("Assessment job does not exist")
            updated = conn.execute(
                """UPDATE assessment_jobs
                   SET status = 'queued', worker_id = NULL, started_at = NULL, finished_at = NULL,
                       error = NULL, report_html_name = NULL, report_markdown_name = NULL, agent_output_name = NULL
                   WHERE job_id = ? AND status = 'failed'""",
                (job_id,),
            )
            if updated.rowcount != 1:
                raise ValueError("Only failed assessment jobs can be retried")
            self._refresh_batch_status(conn, row["batch_id"])
            result = conn.execute("SELECT * FROM assessment_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(result)

    def delete_queued_assessment_job(self, job_id: str) -> dict[str, Any]:
        """Delete only a job that has not been claimed by a worker yet."""
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM assessment_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if row is None:
                raise ValueError("Assessment job does not exist")
            if row["status"] != "queued":
                raise ValueError("Only queued assessment jobs can be deleted")
            job = dict(row)
            conn.execute("DELETE FROM assessment_jobs WHERE job_id = ? AND status = 'queued'", (job_id,))
            remaining = conn.execute(
                "SELECT COUNT(*) AS count FROM assessment_jobs WHERE batch_id = ?", (job["batch_id"],)
            ).fetchone()
            if int(remaining["count"]) == 0:
                conn.execute(
                    """UPDATE assessment_batches SET status = 'cancelled', finished_at = CURRENT_TIMESTAMP
                       WHERE batch_id = ?""",
                    (job["batch_id"],),
                )
            else:
                self._refresh_batch_status(conn, job["batch_id"])
        return job

    def invalidate_succeeded_assessment_job(self, job_id: str, reason: str) -> dict[str, Any]:
        """Operational correction for a report known to violate the required report contract."""
        with self.connection() as conn:
            row = conn.execute("SELECT batch_id FROM assessment_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if row is None:
                raise ValueError("Assessment job does not exist")
            updated = conn.execute(
                """UPDATE assessment_jobs SET status = 'failed', finished_at = CURRENT_TIMESTAMP, error = ?,
                       report_html_name = NULL, report_markdown_name = NULL, agent_output_name = NULL
                   WHERE job_id = ? AND status = 'succeeded'""",
                (reason[:2000], job_id),
            )
            if updated.rowcount != 1:
                raise ValueError("Only succeeded assessment jobs can be invalidated")
            self._refresh_batch_status(conn, row["batch_id"])
            result = conn.execute("SELECT * FROM assessment_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(result)

    def recover_interrupted_assessment_jobs(self, reason: str) -> int:
        """A singleton worker uses this at startup after the directory lock confirms no active peer."""
        with self.connection() as conn:
            batches = conn.execute("SELECT DISTINCT batch_id FROM assessment_jobs WHERE status = 'running'").fetchall()
            updated = conn.execute(
                """UPDATE assessment_jobs SET status = 'failed', finished_at = CURRENT_TIMESTAMP, error = ?
                   WHERE status = 'running'""",
                (reason[:2000],),
            )
            for batch in batches:
                self._refresh_batch_status(conn, batch["batch_id"])
        return int(updated.rowcount)

    @staticmethod
    def _job_batch_id(conn: sqlite3.Connection, job_id: str) -> str:
        row = conn.execute("SELECT batch_id FROM assessment_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise ValueError("Assessment job does not exist")
        return str(row["batch_id"])

    @staticmethod
    def _refresh_batch_status(conn: sqlite3.Connection, batch_id: str) -> None:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS count FROM assessment_jobs WHERE batch_id = ? GROUP BY status", (batch_id,)
        ).fetchall()
        counts = {row["status"]: int(row["count"]) for row in rows}
        if counts.get("running"):
            status, started, finished = "running", "COALESCE(started_at, CURRENT_TIMESTAMP)", None
        elif counts.get("queued"):
            status, started, finished = "queued", None, None
        elif counts.get("failed") and counts.get("succeeded"):
            status, started, finished = "partial", None, "CURRENT_TIMESTAMP"
        elif counts.get("failed"):
            status, started, finished = "failed", None, "CURRENT_TIMESTAMP"
        else:
            status, started, finished = "succeeded", None, "CURRENT_TIMESTAMP"
        if started:
            conn.execute(f"UPDATE assessment_batches SET status = ?, started_at = {started} WHERE batch_id = ?", (status, batch_id))
        elif finished:
            conn.execute(f"UPDATE assessment_batches SET status = ?, finished_at = {finished} WHERE batch_id = ?", (status, batch_id))
        else:
            conn.execute("UPDATE assessment_batches SET status = ? WHERE batch_id = ?", (status, batch_id))

    @staticmethod
    def _time_clause(
        column: str,
        from_time: str | None,
        to_time: str | None,
        initial: str | None = None,
        initial_values: list[Any] | None = None,
    ) -> tuple[str, list[Any]]:
        clauses = [initial] if initial else []
        values = list(initial_values or [])
        if from_time:
            clauses.append(f"{column} >= ?")
            values.append(from_time)
        if to_time:
            clauses.append(f"{column} <= ?")
            values.append(to_time)
        return ("WHERE " + " AND ".join(clauses) if clauses else "", values)
