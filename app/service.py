from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from .config import Settings
from .database import Database
from .langfuse_client import LangfuseClient
from .normalizer import extract_user_prompts


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class SyncService:
    def __init__(self, settings: Settings, database: Database, client: LangfuseClient):
        self.settings = settings
        self.database = database
        self.client = client
        self._lock = threading.Lock()

    def resolve_window(self, from_time: str | None, to_time: str | None) -> tuple[str, str]:
        end = _parse_time(to_time) if to_time else datetime.now(timezone.utc)
        if from_time:
            start = _parse_time(from_time)
        elif watermark := self.database.last_watermark():
            start = _parse_time(watermark) - timedelta(minutes=self.settings.sync_lookback_minutes)
        else:
            start = end - timedelta(minutes=self.settings.sync_interval_minutes)
        if start > end:
            raise ValueError("from must not be later than to")
        return _iso(start), _iso(end)

    def sync(self, from_time: str | None = None, to_time: str | None = None) -> dict[str, object]:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("A sync is already running in this process")
        try:
            start, end = self.resolve_window(from_time, to_time)
            run_id = self.database.start_sync_run(start, end)
            fetched = accepted = 0
            try:
                for observation in self.client.iter_observations(start, end):
                    fetched += 1
                    self.database.upsert_observation(observation)
                    accepted += self.database.upsert_prompts(extract_user_prompts(observation))
                self.database.set_watermark(end)
                self.database.finish_sync_run(run_id, fetched=fetched, accepted=accepted)
            except Exception as exc:
                self.database.finish_sync_run(run_id, fetched=fetched, accepted=accepted, error=str(exc))
                raise
            return {"from": start, "to": end, "fetched_observations": fetched, "accepted_user_prompts": accepted}
        finally:
            self._lock.release()


def start_periodic_worker(service: SyncService) -> None:
    """Run one in-process scheduler. Use exactly one web worker, or call the CLI from cron."""
    def worker() -> None:
        while True:
            try:
                service.sync()
            except Exception as exc:  # Keep the service alive; failures remain in sync_runs.
                print(f"periodic sync failed: {exc}", flush=True)
            threading.Event().wait(service.settings.sync_interval_minutes * 60)

    thread = threading.Thread(target=worker, name="langfuse-sync", daemon=True)
    thread.start()
