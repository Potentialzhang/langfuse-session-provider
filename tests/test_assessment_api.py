import base64
import tempfile
import unittest
from pathlib import Path

from app.config import Settings
from app.main import create_app
from app.normalizer import extract_user_prompts


def test_settings(root: Path) -> Settings:
    return Settings(
        langfuse_base_url="", langfuse_public_key="", langfuse_secret_key="",
        observations_path="/api/public/v2/observations", observation_fields="core",
        database_path=root / "provider.db", admin_username="admin", admin_password="password", api_token="",
        sync_interval_minutes=60, sync_lookback_minutes=10, sync_page_size=100, archive_max_observations=100,
        assessment_jobs_path=root / "assessment-jobs", assessment_batch_max_users=5,
        codex_command="codex", codex_skill_path=None, codex_exec_extra_args="", codex_worker_timeout_seconds=60, app_env="test",
    )


class AssessmentApiTests(unittest.TestCase):
    def test_creates_personal_and_batch_jobs_from_authenticated_api(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = create_app(test_settings(root))
            database = app.extensions["provider_db"]
            for user_id in ("alice", "bob"):
                observation = {
                    "id": f"obs-{user_id}", "traceId": f"trace-{user_id}", "sessionId": f"session-{user_id}",
                    "userId": user_id, "role": "user", "input": "分析代码", "startTime": "2026-08-21T10:00:00Z",
                }
                database.upsert_observation(observation)
                database.upsert_prompts(extract_user_prompts(observation))
            client = app.test_client()
            basic = base64.b64encode(b"admin:password").decode()
            headers = {"Authorization": f"Basic {basic}", "X-LSP-Action": "assessment"}

            response = client.post("/api/v1/assessments", headers=headers, json={"user_id": "alice"})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.get_json()["jobs"][0]["user_id"], "alice")

            response = client.post(
                "/api/v1/assessments/batch", headers=headers, json={"user_ids": ["alice", "bob"]}
            )
            self.assertEqual(response.status_code, 202)
            self.assertEqual(len(response.get_json()["jobs"]), 2)
            jobs = client.get("/api/v1/assessments", headers={"Authorization": f"Basic {basic}"})
            self.assertEqual(jobs.status_code, 200)
            self.assertEqual(len(jobs.get_json()), 3)

            queued_job = jobs.get_json()[0]
            deleted = client.delete(
                f"/api/v1/assessments/{queued_job['job_id']}", headers=headers
            )
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(deleted.get_json()["status"], "deleted")


if __name__ == "__main__":
    unittest.main()
