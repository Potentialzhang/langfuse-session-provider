from __future__ import annotations

import hmac
import os
import re
from datetime import datetime
from functools import wraps
from typing import Any, Callable

from flask import Flask, Response, jsonify, render_template, request, send_file

from .assessment import AssessmentService
from .archive import ArchiveTooLargeError, build_user_archive
from .config import Settings
from .database import Database
from .service import SyncService, start_periodic_worker


def _authorized(settings: Settings) -> bool:
    api_token = request.headers.get("X-API-Key", "")
    if settings.api_token and hmac.compare_digest(api_token, settings.api_token):
        return True
    auth = request.authorization
    return bool(
        auth
        and settings.admin_password
        and hmac.compare_digest(auth.username or "", settings.admin_username)
        and hmac.compare_digest(auth.password or "", settings.admin_password)
    )


def require_auth(settings: Settings) -> Callable:
    def decorator(view: Callable) -> Callable:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any):
            if _authorized(settings):
                return view(*args, **kwargs)
            return Response("Authentication required", 401, {"WWW-Authenticate": 'Basic realm="session-provider"'})
        return wrapped
    return decorator


def archive_download_name(user_id: str, from_time: str | None, to_time: str | None, *, space_id: str = "default") -> str:
    """Return a readable, filesystem-safe archive name scoped to data dates and user."""
    def date_part(value: str | None, fallback: str) -> str:
        if not value:
            return fallback
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%Y%m%d")
        except ValueError:
            return fallback

    start = date_part(from_time, "all")
    end = date_part(to_time, start)
    period = start if start == end else f"{start}-{end}"
    safe_user = re.sub(r"[^\w.-]+", "_", user_id, flags=re.UNICODE).strip("._")[:80] or "unknown-user"
    if space_id == "default":
        return f"langfuse_{period}_{safe_user}.zip"
    safe_space = re.sub(r"[^\w.-]+", "_", space_id, flags=re.UNICODE).strip("._")[:64] or "space"
    return f"langfuse_{safe_space}_{period}_{safe_user}.zip"


def create_app(settings: Settings | None = None, *, start_scheduler: bool = False) -> Flask:
    settings = settings or Settings.from_environment()
    settings.validate_for_server()
    database = Database(settings.database_path)
    database.initialize()
    service = SyncService(settings, database)
    assessments = AssessmentService(settings, database)

    app = Flask(__name__)
    app.config["JSON_AS_ASCII"] = False
    app.extensions["provider_settings"] = settings
    app.extensions["provider_db"] = database
    app.extensions["provider_service"] = service
    app.extensions["assessment_service"] = assessments

    @app.get("/healthz")
    def healthz():
        return jsonify({"status": "ok"})

    @app.get("/")
    @require_auth(settings)
    def dashboard():
        try:
            selected_space = settings.space(request.args.get("space"))
        except ValueError:
            selected_space = settings.space(None)
        return render_template("dashboard.html", summary=database.summary(space_id=selected_space.id), spaces=settings.configured_spaces(), default_space=selected_space)

    def active_space(value: str | None):
        return settings.space(value)

    @app.get("/api/v1/summary")
    @require_auth(settings)
    def summary():
        try:
            space = active_space(request.args.get("space"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(database.summary(space_id=space.id))

    @app.get("/api/v1/spaces")
    @require_auth(settings)
    def spaces():
        return jsonify([{"id": space.id, "label": space.label} for space in settings.configured_spaces()])

    @app.post("/api/v1/sync")
    @require_auth(settings)
    def sync():
        # Avoid accidental cross-site form submission from a browser using Basic auth.
        if request.authorization and request.headers.get("X-LSP-Action") != "sync":
            return jsonify({"error": "X-LSP-Action: sync header is required"}), 400
        body = request.get_json(silent=True) or {}
        try:
            return jsonify(service.sync(body.get("space_id"), body.get("from"), body.get("to")))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 409
        except Exception as exc:
            return jsonify({"error": "sync failed", "detail": str(exc)}), 502

    @app.get("/api/v1/users")
    @require_auth(settings)
    def users():
        try:
            space = active_space(request.args.get("space"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(database.list_users(request.args.get("from"), request.args.get("to"), space_id=space.id))

    @app.get("/api/v1/users/<user_id>/sessions")
    @require_auth(settings)
    def sessions(user_id: str):
        try:
            space = active_space(request.args.get("space"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(database.list_sessions(user_id, request.args.get("from"), request.args.get("to"), space_id=space.id))

    @app.get("/api/v1/users/<user_id>/export")
    @require_auth(settings)
    def export_user(user_id: str):
        try:
            space = active_space(request.args.get("space"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(database.export_user(user_id, request.args.get("from"), request.args.get("to"), space_id=space.id))

    @app.get("/api/v1/users/<user_id>/download")
    @require_auth(settings)
    def download_user_archive(user_id: str):
        from_time, to_time = request.args.get("from"), request.args.get("to")
        try:
            space = active_space(request.args.get("space"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        filename_from, filename_to = from_time, to_time
        if not filename_from or not filename_to:
            sessions = database.list_sessions(user_id, from_time, to_time, space_id=space.id)
            if sessions:
                starts = [item["first_seen_at"] for item in sessions if item["first_seen_at"]]
                ends = [item["last_seen_at"] for item in sessions if item["last_seen_at"]]
                filename_from = filename_from or (min(starts) if starts else None)
                filename_to = filename_to or (max(ends) if ends else None)
        try:
            archive = build_user_archive(
                database, user_id, from_time, to_time, settings.archive_max_observations, space_id=space.id
            )
        except ArchiveTooLargeError as exc:
            return jsonify({"error": str(exc)}), 413
        name = archive_download_name(user_id, filename_from, filename_to, space_id=space.id)
        response = send_file(
            archive,
            mimetype="application/zip",
            as_attachment=True,
            download_name=name,
            conditional=False,
            max_age=0,
        )
        response.call_on_close(archive.close)
        return response

    def assessment_action_allowed() -> bool:
        # Browser Basic Auth is otherwise vulnerable to cross-site form submissions.
        return not request.authorization or request.headers.get("X-LSP-Action") == "assessment"

    @app.post("/api/v1/assessments")
    @require_auth(settings)
    def create_assessment():
        if not assessment_action_allowed():
            return jsonify({"error": "X-LSP-Action: assessment header is required"}), 400
        body = request.get_json(silent=True) or {}
        user_id = body.get("user_id")
        if not isinstance(user_id, str):
            return jsonify({"error": "user_id is required"}), 400
        try:
            space = active_space(body.get("space_id"))
            result = assessments.create_jobs([user_id], body.get("from"), body.get("to"), space_id=space.id)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result), 202

    @app.post("/api/v1/assessments/batch")
    @require_auth(settings)
    def create_assessment_batch():
        if not assessment_action_allowed():
            return jsonify({"error": "X-LSP-Action: assessment header is required"}), 400
        body = request.get_json(silent=True) or {}
        user_ids = body.get("user_ids")
        if not isinstance(user_ids, list):
            return jsonify({"error": "user_ids must be an array"}), 400
        try:
            space = active_space(body.get("space_id"))
            result = assessments.create_jobs(user_ids, body.get("from"), body.get("to"), space_id=space.id)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result), 202

    @app.get("/api/v1/assessments/batches")
    @require_auth(settings)
    def assessment_batches():
        try:
            space = active_space(request.args.get("space"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(database.list_assessment_batches(space_id=space.id))

    @app.get("/api/v1/assessments")
    @require_auth(settings)
    def assessment_jobs():
        try:
            space = active_space(request.args.get("space"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(database.list_assessment_jobs(request.args.get("batch_id"), space_id=space.id))

    @app.get("/api/v1/assessments/<job_id>")
    @require_auth(settings)
    def assessment_job(job_id: str):
        job = database.get_assessment_job(job_id)
        if job is None:
            return jsonify({"error": "Assessment job not found"}), 404
        return jsonify(job)

    @app.post("/api/v1/assessments/<job_id>/retry")
    @require_auth(settings)
    def retry_assessment_job(job_id: str):
        if not assessment_action_allowed():
            return jsonify({"error": "X-LSP-Action: assessment header is required"}), 400
        try:
            return jsonify(database.retry_assessment_job(job_id)), 202
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.delete("/api/v1/assessments/<job_id>")
    @require_auth(settings)
    def delete_assessment_job(job_id: str):
        if not assessment_action_allowed():
            return jsonify({"error": "X-LSP-Action: assessment header is required"}), 400
        try:
            job = database.delete_queued_assessment_job(job_id)
            assessments.delete_job_directory(job_id)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except OSError as exc:
            return jsonify({"error": f"Job deleted but its restricted data directory could not be removed: {exc}"}), 500
        return jsonify({"deleted_job_id": job["job_id"], "status": "deleted"})

    @app.get("/api/v1/assessments/<job_id>/report")
    @require_auth(settings)
    def assessment_report(job_id: str):
        job = database.get_assessment_job(job_id)
        if job is None:
            return jsonify({"error": "Assessment job not found"}), 404
        if job["status"] != "succeeded":
            return jsonify({"error": "Report is not ready", "status": job["status"]}), 409
        report_type = request.args.get("format", "html")
        report_name = "report.html" if report_type == "html" else "report.md" if report_type == "md" else None
        if report_name is None:
            return jsonify({"error": "format must be html or md"}), 400
        try:
            report = assessments.report_path(job, report_name)
        except ValueError:
            return jsonify({"error": "Invalid assessment job id"}), 400
        if not report.is_file():
            return jsonify({"error": "Report file is unavailable"}), 404
        return send_file(
            report,
            mimetype="text/html" if report_type == "html" else "text/markdown",
            as_attachment=report_type == "md",
            download_name=f"{job['user_id']}-vibecoding-report.{report_type}",
            max_age=0,
        )

    if start_scheduler:
        start_periodic_worker(service)
    return app


def main() -> None:
    app = create_app(start_scheduler=True)
    port = int(os.getenv("PORT", "8080"))
    app.run(host="0.0.0.0", port=port, debug=app.extensions["provider_settings"].app_env == "development")


if __name__ == "__main__":
    main()
