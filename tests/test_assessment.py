import json
import tempfile
import unittest
from pathlib import Path

from app.assessment import AssessmentService
from app.config import Settings
from app.database import Database
from app.normalizer import extract_user_prompts


def settings_for(root: Path) -> Settings:
    return Settings(
        langfuse_base_url="", langfuse_public_key="", langfuse_secret_key="",
        observations_path="/api/public/v2/observations", observation_fields="core",
        database_path=root / "provider.db", admin_username="admin", admin_password="password", api_token="",
        sync_interval_minutes=60, sync_lookback_minutes=10, sync_page_size=100, archive_max_observations=100,
        assessment_jobs_path=root / "assessment-jobs", assessment_batch_max_users=5,
        codex_command="codex", codex_skill_path=None, codex_exec_extra_args="", codex_worker_timeout_seconds=60, app_env="test",
    )


class AssessmentServiceTests(unittest.TestCase):
    def _database_with_user(self, root: Path) -> Database:
        database = Database(root / "provider.db")
        database.initialize()
        observation = {
            "id": "obs-1", "traceId": "trace-1", "sessionId": "session-1", "userId": "alice",
            "role": "user", "input": "请分析这个项目的风险", "startTime": "2026-08-21T10:00:00Z",
            "usageDetails": {"input": 10, "output": 5, "total": 15},
        }
        database.upsert_observation(observation)
        database.upsert_prompts(extract_user_prompts(observation))
        return database

    def test_creates_frozen_input_and_serial_job_lifecycle(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = self._database_with_user(root)
            service = AssessmentService(settings_for(root), database)
            created = service.create_jobs(["alice"])
            self.assertEqual(len(created["jobs"]), 1)
            job = created["jobs"][0]
            input_dir = service.job_directory(job["job_id"]) / "input"
            self.assertTrue((input_dir / "assessment-input.json").is_file())
            self.assertTrue((input_dir / "user-prompts.jsonl").is_file())
            self.assertEqual(json.loads((input_dir / "assessment-input.json").read_text())["user_id"], "alice")

            claimed = database.claim_next_assessment_job("worker-1")
            self.assertEqual(claimed["job_id"], job["job_id"])
            self.assertIsNone(database.claim_next_assessment_job("worker-2"))
            database.finish_assessment_job(
                job["job_id"], "worker-1", succeeded=True,
                report_html_name="report.html", report_markdown_name="report.md", agent_output_name="codex-transcript.log",
            )
            self.assertEqual(database.get_assessment_job(job["job_id"])["status"], "succeeded")
            self.assertEqual(database.list_assessment_batches()[0]["status"], "succeeded")

    def test_failed_job_can_be_requeued_using_its_existing_input(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = self._database_with_user(root)
            service = AssessmentService(settings_for(root), database)
            job = service.create_jobs(["alice"])["jobs"][0]
            database.claim_next_assessment_job("worker-1")
            database.finish_assessment_job(job["job_id"], "worker-1", succeeded=False, error="temporary failure")
            retried = database.retry_assessment_job(job["job_id"])
            self.assertEqual(retried["status"], "queued")
            self.assertTrue((service.job_directory(job["job_id"]) / "input" / "assessment-input.json").is_file())

    def test_batch_creates_one_personal_job_per_unique_user(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = self._database_with_user(root)
            service = AssessmentService(settings_for(root), database)
            created = service.create_jobs(["alice", "alice", "bob"])
            self.assertEqual(len(created["jobs"]), 2)
            self.assertEqual({job["user_id"] for job in created["jobs"]}, {"alice", "bob"})

    def test_queued_job_can_be_deleted_with_its_frozen_input(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = self._database_with_user(root)
            service = AssessmentService(settings_for(root), database)
            queued = service.create_jobs(["alice"])["jobs"][0]
            deleted = database.delete_queued_assessment_job(queued["job_id"])
            service.delete_job_directory(deleted["job_id"])
            self.assertIsNone(database.get_assessment_job(queued["job_id"]))
            self.assertFalse(service.job_directory(queued["job_id"]).exists())
            self.assertEqual(database.list_assessment_batches()[0]["status"], "cancelled")

    def test_running_job_is_recovered_as_failed_after_worker_interrupt(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = self._database_with_user(root)
            service = AssessmentService(settings_for(root), database)
            job = service.create_jobs(["alice"])["jobs"][0]
            database.claim_next_assessment_job("worker-1")
            self.assertEqual(database.recover_interrupted_assessment_jobs("worker stopped"), 1)
            self.assertEqual(database.get_assessment_job(job["job_id"])["status"], "failed")


if __name__ == "__main__":
    unittest.main()
