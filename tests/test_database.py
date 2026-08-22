import tempfile
import unittest
from pathlib import Path

from app.database import Database
from app.normalizer import extract_user_prompts


class DatabaseTests(unittest.TestCase):
    def test_user_export_groups_prompts_by_session(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "provider.db")
            database.initialize()
            first = {
                "id": "obs-1", "traceId": "trace-1", "sessionId": "session-1", "userId": "alice",
                "startTime": "2026-08-21T10:00:00Z", "role": "user", "input": "先分析问题",
                "usageDetails": {"input": 100, "output": 50, "total": 150}, "model": "gpt-test",
            }
            second = {
                "id": "obs-2", "traceId": "trace-2", "sessionId": "session-1", "userId": "alice",
                "startTime": "2026-08-21T10:01:00Z", "type": "tool", "name": "apply_patch",
                "input": "继续执行", "metadata": {"role": "user"},
                "usageDetails": {"input": 20, "output": 10, "total": 30},
            }
            for observation in (first, second):
                database.upsert_observation(observation)
                database.upsert_prompts(extract_user_prompts(observation))

            self.assertEqual(database.list_users()[0]["user_id"], "alice")
            exported = database.export_user("alice")
            self.assertEqual(len(exported["sessions"]), 1)
            self.assertEqual(
                [prompt["content"] for prompt in exported["sessions"][0]["user_prompts"]],
                ["先分析问题", "继续执行"],
            )
            self.assertEqual(exported["session_aggregates"]["token_fields"]["total_tokens"], 180)
            self.assertEqual(exported["sessions"][0]["tool_categories"]["change"], 1)


if __name__ == "__main__":
    unittest.main()
