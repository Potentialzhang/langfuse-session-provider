from __future__ import annotations

import json
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .database import Database


class AssessmentService:
    """Create immutable, per-user inputs for the separately deployed Codex worker."""

    def __init__(self, settings: Settings, database: Database):
        self.settings = settings
        self.database = database

    def create_jobs(
        self, user_ids: list[str], from_time: str | None = None, to_time: str | None = None, *, space_id: str = "default"
    ) -> dict[str, Any]:
        normalized_users = self._normalize_users(user_ids)
        if not normalized_users:
            raise ValueError("At least one user_id is required")
        if len(normalized_users) > self.settings.assessment_batch_max_users:
            raise ValueError(f"A batch may contain at most {self.settings.assessment_batch_max_users} users")
        self._validate_window(from_time, to_time)

        batch_id = str(uuid.uuid4())
        jobs = [
            {
                "job_id": str(uuid.uuid4()),
                "batch_id": batch_id,
                "user_id": user_id,
                "from_time": from_time,
                "to_time": to_time,
                "space_id": space_id,
            }
            for user_id in normalized_users
        ]
        self.database.create_assessment_batch(batch_id, jobs)
        for job in jobs:
            try:
                self._write_job_input(job)
            except Exception as exc:
                self.database.fail_assessment_setup(job["job_id"], f"Unable to prepare assessment input: {exc}")
        return {
            "batch_id": batch_id,
            "jobs": [item for item in self.database.list_assessment_jobs(batch_id, limit=len(jobs), space_id=space_id)],
        }

    def job_directory(self, job_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f-]{36}", job_id):
            raise ValueError("Invalid assessment job id")
        return self.settings.assessment_jobs_path / job_id

    def report_path(self, job: dict[str, Any], report_name: str) -> Path:
        if report_name not in {"report.html", "report.md"}:
            raise ValueError("Unsupported report file")
        return self.job_directory(str(job["job_id"])) / "output" / report_name

    def delete_job_directory(self, job_id: str) -> None:
        """Remove only the exact UUID-scoped job directory after its queued job is deleted."""
        directory = self.job_directory(job_id).resolve()
        root = self.settings.assessment_jobs_path.resolve()
        if directory.parent != root:
            raise ValueError("Invalid assessment job directory")
        if directory.exists():
            shutil.rmtree(directory)

    def _write_job_input(self, job: dict[str, str | None]) -> None:
        assessment = self.database.export_user(job["user_id"] or "", job.get("from_time"), job.get("to_time"), space_id=str(job.get("space_id") or "default"))
        input_dir = self.job_directory(job["job_id"] or "") / "input"
        input_dir.mkdir(parents=True, exist_ok=False)
        manifest = {
            "job_schema_version": "langfuse-codex-assessment-job/1.0",
            "job_id": job["job_id"],
            "batch_id": job.get("batch_id"),
            "user_id": job["user_id"],
            "space_id": job.get("space_id"),
            "time_range": {"from": job.get("from_time"), "to": job.get("to_time")},
            "prepared_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "scope": "Only assessment-input.json and user-prompts.jsonl are approved input for this assessment.",
        }
        (input_dir / "assessment-input.json").write_text(
            json.dumps(assessment, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (input_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        with (input_dir / "user-prompts.jsonl").open("w", encoding="utf-8") as prompt_file:
            for prompt in self.database.iter_exported_prompts(job["user_id"] or "", job.get("from_time"), job.get("to_time"), space_id=str(job.get("space_id") or "default")):
                prompt_file.write(json.dumps(prompt, ensure_ascii=False) + "\n")

    @staticmethod
    def _normalize_users(user_ids: list[str]) -> list[str]:
        unique: list[str] = []
        for user_id in user_ids:
            if not isinstance(user_id, str):
                continue
            value = user_id.strip()
            if value and value not in unique:
                unique.append(value)
        return unique

    @staticmethod
    def _validate_window(from_time: str | None, to_time: str | None) -> None:
        if not from_time or not to_time:
            return
        start = datetime.fromisoformat(from_time.replace("Z", "+00:00"))
        end = datetime.fromisoformat(to_time.replace("Z", "+00:00"))
        if start > end:
            raise ValueError("from must not be later than to")
