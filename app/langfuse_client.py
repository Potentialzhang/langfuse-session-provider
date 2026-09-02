from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import LangfuseSpace, Settings


class LangfuseAPIError(RuntimeError):
    pass


class LangfuseClient:
    def __init__(self, settings: Settings, space: LangfuseSpace | None = None):
        self.settings = settings
        self.space = space or settings.space(None)

    def iter_observations(self, from_time: str, to_time: str) -> Iterator[dict[str, Any]]:
        """Read v2 observations with a defensive paginator for Langfuse-compatible servers."""
        if not all((self.space.base_url, self.space.public_key, self.space.secret_key)):
            raise RuntimeError(f"Missing Langfuse configuration for space '{self.space.id}'")
        cursor: str | None = None
        while True:
            query = {
                "fromStartTime": from_time,
                "toStartTime": to_time,
                "limit": self.settings.sync_page_size,
                "cursor": cursor,
                "fields": self.settings.observation_fields,
            }
            payload = self._get(self.settings.observations_path, query)
            items = self._extract_items(payload)
            if not items:
                return
            for item in items:
                if isinstance(item, dict):
                    yield item
            cursor = self._next_cursor(payload)
            if not cursor:
                return

    def _get(self, path: str, query: dict[str, Any]) -> dict[str, Any]:
        encoded = urlencode({key: value for key, value in query.items() if value is not None})
        url = f"{self.space.base_url}{path}?{encoded}"
        token = base64.b64encode(
            f"{self.space.public_key}:{self.space.secret_key}".encode()
        ).decode()
        request = Request(
            url,
            headers={"Authorization": f"Basic {token}", "Accept": "application/json"},
            method="GET",
        )
        try:
            with urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:1000]
            raise LangfuseAPIError(f"Langfuse returned HTTP {exc.code}: {body}") from exc
        except (URLError, TimeoutError) as exc:
            raise LangfuseAPIError(f"Could not reach Langfuse: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise LangfuseAPIError("Langfuse response was not valid JSON") from exc

    @staticmethod
    def _extract_items(payload: dict[str, Any]) -> list[Any]:
        for key in ("data", "observations", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        return []

    @staticmethod
    def _next_cursor(payload: dict[str, Any]) -> str | None:
        meta = payload.get("meta") or payload.get("pagination") or {}
        if isinstance(meta, dict):
            value = meta.get("cursor") or meta.get("nextCursor") or meta.get("next_cursor")
            return str(value) if value else None
        return None


def utc_now() -> str:
    return datetime.now().astimezone().isoformat()
