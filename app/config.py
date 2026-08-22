from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _integer(name: str, default: int, minimum: int = 1) -> int:
    value = int(os.getenv(name, str(default)))
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


@dataclass(frozen=True)
class Settings:
    langfuse_base_url: str
    langfuse_public_key: str
    langfuse_secret_key: str
    observations_path: str
    observation_fields: str
    database_path: Path
    admin_username: str
    admin_password: str
    api_token: str
    sync_interval_minutes: int
    sync_lookback_minutes: int
    sync_page_size: int
    archive_max_observations: int
    assessment_jobs_path: Path
    assessment_batch_max_users: int
    codex_command: str
    codex_skill_path: Path | None
    codex_exec_extra_args: str
    codex_worker_timeout_seconds: int
    app_env: str

    @classmethod
    def from_environment(cls) -> "Settings":
        database_path = Path(os.getenv("DATABASE_PATH", "./data/provider.db")).expanduser().resolve()
        jobs_path = Path(os.getenv("ASSESSMENT_JOBS_PATH", str(database_path.parent / "assessment-jobs"))).expanduser().resolve()
        skill_path_value = os.getenv("CODEX_SKILL_PATH", "").strip()
        return cls(
            langfuse_base_url=os.getenv("LANGFUSE_BASE_URL", "").rstrip("/"),
            langfuse_public_key=os.getenv("LANGFUSE_PUBLIC_KEY", ""),
            langfuse_secret_key=os.getenv("LANGFUSE_SECRET_KEY", ""),
            observations_path=os.getenv("LANGFUSE_OBSERVATIONS_PATH", "/api/public/v2/observations"),
            observation_fields=os.getenv("LANGFUSE_OBSERVATION_FIELDS", "core,basic,time,io,metadata,model,usage"),
            database_path=database_path,
            admin_username=os.getenv("APP_ADMIN_USERNAME", "admin"),
            admin_password=os.getenv("APP_ADMIN_PASSWORD", ""),
            api_token=os.getenv("APP_API_TOKEN", ""),
            sync_interval_minutes=_integer("SYNC_INTERVAL_MINUTES", 60),
            sync_lookback_minutes=_integer("SYNC_LOOKBACK_MINUTES", 10, 0),
            sync_page_size=min(_integer("SYNC_PAGE_SIZE", 100), 1000),
            archive_max_observations=_integer("ARCHIVE_MAX_OBSERVATIONS", 200000, 0),
            assessment_jobs_path=jobs_path,
            assessment_batch_max_users=_integer("ASSESSMENT_BATCH_MAX_USERS", 200, 1),
            codex_command=os.getenv("CODEX_COMMAND", "codex"),
            codex_skill_path=Path(skill_path_value).expanduser().resolve() if skill_path_value else None,
            codex_exec_extra_args=os.getenv("CODEX_EXEC_EXTRA_ARGS", ""),
            codex_worker_timeout_seconds=_integer("CODEX_WORKER_TIMEOUT_SECONDS", 3600, 60),
            app_env=os.getenv("APP_ENV", "production").lower(),
        )

    def validate_for_sync(self) -> None:
        missing = [
            name
            for name, value in (
                ("LANGFUSE_BASE_URL", self.langfuse_base_url),
                ("LANGFUSE_PUBLIC_KEY", self.langfuse_public_key),
                ("LANGFUSE_SECRET_KEY", self.langfuse_secret_key),
            )
            if not value
        ]
        if missing:
            raise RuntimeError("Missing Langfuse configuration: " + ", ".join(missing))

    def validate_for_server(self) -> None:
        if self.app_env != "development" and not self.admin_password and not self.api_token:
            raise RuntimeError(
                "Configure APP_ADMIN_PASSWORD or APP_API_TOKEN before starting in production."
            )
