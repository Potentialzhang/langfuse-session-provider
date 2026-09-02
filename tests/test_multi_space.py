import tempfile
import unittest
from pathlib import Path

from app.assessment import AssessmentService
from app.config import LangfuseSpace, Settings
from app.database import Database
from app.main import create_app
from app.normalizer import extract_user_prompts


def settings(root: Path) -> Settings:
    return Settings(
        langfuse_base_url="", langfuse_public_key="", langfuse_secret_key="",
        observations_path="/api/public/v2/observations", observation_fields="core",
        database_path=root / "provider.db", admin_username="admin", admin_password="password", api_token="",
        sync_interval_minutes=60, sync_lookback_minutes=10, sync_page_size=100, archive_max_observations=100,
        assessment_jobs_path=root / "assessment-jobs", assessment_batch_max_users=5,
        codex_command="codex", codex_skill_path=None, codex_exec_extra_args="", codex_worker_timeout_seconds=60, app_env="test",
    )


class MultiSpaceTests(unittest.TestCase):
    def test_same_remote_ids_and_user_ids_are_isolated_by_space(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = Database(root / "provider.db")
            database.initialize()
            for space_id, prompt in (("engineering", "修复交易链路"), ("support", "整理客服知识库")):
                observation = {
                    "id": "same-observation", "traceId": "same-trace", "sessionId": "same-session",
                    "userId": "alice", "role": "user", "input": prompt,
                    "startTime": "2026-09-01T10:00:00Z", "usageDetails": {"total": 20},
                }
                database.upsert_observation(observation, space_id=space_id)
                database.upsert_prompts(extract_user_prompts(observation), space_id=space_id)

            self.assertEqual(database.summary(space_id="engineering")["observations"], 1)
            self.assertEqual(database.summary(space_id="support")["observations"], 1)
            self.assertEqual(database.export_user("alice", space_id="engineering")["space_id"], "engineering")
            self.assertEqual(database.export_user("alice", space_id="engineering")["sessions"][0]["user_prompts"][0]["content"], "修复交易链路")
            self.assertEqual(database.export_user("alice", space_id="support")["sessions"][0]["user_prompts"][0]["content"], "整理客服知识库")

            service = AssessmentService(settings(root), database)
            job = service.create_jobs(["alice"], space_id="support")["jobs"][0]
            self.assertEqual(job["space_id"], "support")
            content = (service.job_directory(job["job_id"]) / "input" / "assessment-input.json").read_text(encoding="utf-8")
            self.assertIn('"space_id": "support"', content)
            self.assertIn("整理客服知识库", content)
            self.assertNotIn("修复交易链路", content)

    def test_api_filters_users_and_jobs_by_requested_space(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_settings = settings(root)
            app_settings = Settings(**{**app_settings.__dict__, "spaces": (
                LangfuseSpace("engineering", "研发", "https://example.test", "pk-1", "sk-1"),
                LangfuseSpace("support", "客服", "https://example.test", "pk-2", "sk-2"),
            )})
            app = create_app(app_settings)
            database = app.extensions["provider_db"]
            for space_id, user_id in (("engineering", "alice"), ("support", "bob")):
                observation = {"id": f"obs-{space_id}", "userId": user_id, "role": "user", "input": "分析", "startTime": "2026-09-01T00:00:00Z"}
                database.upsert_observation(observation, space_id=space_id)
                database.upsert_prompts(extract_user_prompts(observation), space_id=space_id)
            response = app.test_client().get("/api/v1/users?space=support", headers={"Authorization": "Basic YWRtaW46cGFzc3dvcmQ="})
            self.assertEqual(response.status_code, 200)
            self.assertEqual([row["user_id"] for row in response.get_json()], ["bob"])
            response = app.test_client().post("/api/v1/assessments", headers={"Authorization": "Basic YWRtaW46cGFzc3dvcmQ=", "X-LSP-Action": "assessment"}, json={"user_id": "bob", "space_id": "support"})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.get_json()["jobs"][0]["space_id"], "support")


if __name__ == "__main__":
    unittest.main()
