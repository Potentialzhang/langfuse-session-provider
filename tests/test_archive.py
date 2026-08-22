import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from app.archive import build_user_archive
from app.database import Database
from app.main import archive_download_name
from app.normalizer import extract_user_prompts


class ArchiveTests(unittest.TestCase):
    def test_download_name_uses_period_and_safe_user(self):
        self.assertEqual(
            archive_download_name("张 三/test", "2026-08-01T00:00:00Z", "2026-08-31T23:59:59Z"),
            "langfuse_20260801-20260831_张_三_test.zip",
        )

    def test_archive_contains_raw_and_assessment_inputs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "provider.db")
            database.initialize()
            observation = {
                "id": "obs-1", "traceId": "trace-1", "sessionId": "session-1", "userId": "alice",
                "role": "user", "input": "请分析这段代码", "output": "assistant output",
                "startTime": "2026-08-21T10:00:00Z", "usageDetails": {"input": 10, "output": 5, "total": 15},
            }
            database.upsert_observation(observation)
            database.upsert_prompts(extract_user_prompts(observation))

            archive = build_user_archive(database, "alice", None, None, max_observations=10)
            with zipfile.ZipFile(archive) as zipped:
                self.assertEqual(
                    set(zipped.namelist()),
                    {"README.md", "assessment-input.json", "manifest.json", "observations.jsonl", "user-prompts.jsonl"},
                )
                manifest = json.loads(zipped.read("manifest.json"))
                self.assertEqual(manifest["raw_observation_count"], 1)
                self.assertIn('"assistant output"', zipped.read("observations.jsonl").decode())
                assessment = json.loads(zipped.read("assessment-input.json"))
                self.assertEqual(assessment["session_aggregates"]["user_prompts"], 1)
            archive.close()


if __name__ == "__main__":
    unittest.main()
