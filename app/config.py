from __future__ import annotations

import os
import json
import re
from dataclasses import dataclass
from pathlib import Path


def _integer(name: str, default: int, minimum: int = 1) -> int:
    value = int(os.getenv(name, str(default)))
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


@dataclass(frozen=True)
class LangfuseSpace:
    """One isolated Langfuse project/credential pair.

    The browser only receives ``id`` and ``label``. API keys stay in this
    server-side configuration object and never enter an API response.
    """

    id: str
    label: str
    base_url: str
    public_key: str
    secret_key: str


def _space_id(value: object) -> str:
    result = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", result):
        raise ValueError("Langfuse space id must use 1-64 letters, numbers, '.', '_' or '-'")
    return result


def _spaces_from_environment() -> tuple[LangfuseSpace, ...]:
    """Load the optional multi-space JSON file, or preserve legacy variables."""
    config_path = os.getenv("LANGFUSE_SPACES_FILE", "").strip()
    if not config_path:
        return ()
    path = Path(config_path).expanduser().resolve()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Could not read LANGFUSE_SPACES_FILE: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"LANGFUSE_SPACES_FILE is not valid JSON: {exc}") from exc
    items = payload.get("spaces") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not items:
        raise ValueError("LANGFUSE_SPACES_FILE must contain a non-empty 'spaces' array")
    spaces: list[LangfuseSpace] = []
    ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each Langfuse space must be a JSON object")
        space_id = _space_id(item.get("id"))
        if space_id in ids:
            raise ValueError(f"Duplicate Langfuse space id: {space_id}")
        base_url = str(item.get("base_url") or "").rstrip("/")
        public_key = str(item.get("public_key") or "")
        secret_key = str(item.get("secret_key") or "")
        if not all((base_url, public_key, secret_key)):
            raise ValueError(f"Langfuse space '{space_id}' requires base_url, public_key and secret_key")
        spaces.append(LangfuseSpace(space_id, str(item.get("label") or space_id), base_url, public_key, secret_key))
        ids.add(space_id)
    return tuple(spaces)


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
    spaces: tuple[LangfuseSpace, ...] = ()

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
            spaces=_spaces_from_environment(),
        )

    def configured_spaces(self) -> tuple[LangfuseSpace, ...]:
        if self.spaces:
            return self.spaces
        return (LangfuseSpace("default", "默认空间", self.langfuse_base_url, self.langfuse_public_key, self.langfuse_secret_key),)

    def space(self, space_id: str | None) -> LangfuseSpace:
        requested = space_id or self.configured_spaces()[0].id
        for space in self.configured_spaces():
            if space.id == requested:
                return space
        raise ValueError("Unknown Langfuse space")

    def validate_for_sync(self) -> None:
        for space in self.configured_spaces():
            missing = [name for name, value in (("base_url", space.base_url), ("public_key", space.public_key), ("secret_key", space.secret_key)) if not value]
            if missing:
                raise RuntimeError(f"Missing Langfuse configuration for space '{space.id}': " + ", ".join(missing))

    def validate_for_server(self) -> None:
        if self.app_env != "development" and not self.admin_password and not self.api_token:
            raise RuntimeError(
                "Configure APP_ADMIN_PASSWORD or APP_API_TOKEN before starting in production."
            )
