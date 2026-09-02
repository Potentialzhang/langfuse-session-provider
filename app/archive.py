from __future__ import annotations

import io
import json
import tempfile
import zipfile
from datetime import datetime, timezone
from typing import BinaryIO

from .database import Database


README = """# Langfuse session export

This archive is scoped to one Langfuse user and the requested time window.

- manifest.json: archive metadata and record counts
- assessment-input.json: structured `langfuse-assessment-input/1.0` input for vibecoding-assessor
- observations.jsonl: original Langfuse observation payloads, one JSON object per line
- user-prompts.jsonl: only role-verified user prompt evidence extracted from the observations

`observations.jsonl` can include assistant output, tool parameters, tool results, and other sensitive content.
Store and process this archive only in an access-controlled environment.
"""


class ArchiveTooLargeError(ValueError):
    pass


def build_user_archive(
    database: Database,
    user_id: str,
    from_time: str | None,
    to_time: str | None,
    max_observations: int,
    *,
    space_id: str = "default",
) -> BinaryIO:
    count = database.raw_observation_count(user_id, from_time, to_time, space_id=space_id)
    if max_observations and count > max_observations:
        raise ArchiveTooLargeError(
            f"Requested {count} observations, exceeding ARCHIVE_MAX_OBSERVATIONS={max_observations}. "
            "Use a narrower time window or raise the server-side limit."
        )

    assessment = database.export_user(user_id, from_time, to_time, space_id=space_id)
    archive = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    with zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zipped:
        manifest = {
            "archive_schema_version": "langfuse-session-archive/1.0",
            "source": "langfuse",
            "space_id": space_id,
            "user_id": user_id,
            "time_range": {"from": from_time, "to": to_time},
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "raw_observation_count": count,
            "files": ["manifest.json", "assessment-input.json", "observations.jsonl", "user-prompts.jsonl", "README.md"],
            "sensitivity": "observations.jsonl may contain raw model output and tool payloads",
        }
        zipped.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zipped.writestr("assessment-input.json", json.dumps(assessment, ensure_ascii=False, indent=2))
        zipped.writestr("README.md", README)
        with zipped.open("observations.jsonl", "w") as raw_file:
            for raw_json in database.iter_raw_observations(user_id, from_time, to_time, space_id=space_id):
                raw_file.write(raw_json.encode("utf-8") + b"\n")
        with zipped.open("user-prompts.jsonl", "w") as prompt_file:
            for prompt in database.iter_exported_prompts(user_id, from_time, to_time, space_id=space_id):
                prompt_file.write(json.dumps(prompt, ensure_ascii=False).encode("utf-8") + b"\n")
    archive.seek(0)
    return archive
