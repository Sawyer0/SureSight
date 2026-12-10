"""Private operator controls for durable worker jobs."""

from __future__ import annotations

import hmac
from datetime import datetime, timedelta

from fastapi import FastAPI, Header, HTTPException
from services.worker.runner import Clock, SystemClock
from services.worker.settings import Settings

from suresight_core.db.worker_connections import connect_worker_database


def register_admin_job_routes(
    app: FastAPI, settings: Settings, *, clock: Clock | None = None
) -> None:
    """Register operator-authenticated dead-job replay and worker metrics routes."""

    @app.post("/admin/jobs/{job_id}/requeue", status_code=202)
    def requeue_dead_job(
        job_id: int, authorization: str | None = Header(default=None)
    ) -> dict[str, str]:
        token = settings.admin_operator_token
        if token is None:
            raise HTTPException(status_code=503, detail="Operator replay is not configured")
        expected = f"Bearer {token.get_secret_value()}"
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="Operator authentication required")
        if job_id < 1:
            raise HTTPException(status_code=422, detail="Job ID must be positive")
        now = (clock or SystemClock()).now()
        if now.tzinfo is None or now.utcoffset() != timedelta(0):
            raise HTTPException(status_code=500, detail="Worker clock must return UTC")
        _requeue_job(settings, job_id, now)
        return {"status": "queued"}

    @app.get("/metrics")
    def worker_metrics() -> dict[str, object]:
        """Expose bounded-cardinality in-process observations for scraping."""
        return app.state.worker_metrics.snapshot()


def _requeue_job(settings: Settings, job_id: int, now: datetime) -> None:
    operator_id = "configured_operator"
    with (
        connect_worker_database(settings.database_url) as connection,
        connection.transaction(),
    ):
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (operator_id,))
        row = connection.execute(
            "SELECT status FROM app.worker_jobs WHERE id = %s FOR UPDATE", (job_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Worker job not found")
        if row[0] != "dead":
            raise HTTPException(status_code=409, detail="Only dead jobs can be requeued")
        count_row = connection.execute(
            """SELECT count(*) FROM app.worker_job_requeue_audit
               WHERE operator_id = %s AND requeued_at > %s""",
            (operator_id, now - timedelta(hours=1)),
        ).fetchone()
        if count_row is None or not isinstance(count_row[0], int):
            raise RuntimeError("Postgres returned an invalid replay rate count")
        if count_row[0] >= 10:
            raise HTTPException(status_code=429, detail="Operator replay rate limit exceeded")
        connection.execute(
            """UPDATE app.worker_jobs SET status = 'queued', attempts = 0,
               run_at = %s, locked_by = NULL, lease_until = NULL, last_error = NULL,
               result = NULL, updated_at = %s WHERE id = %s AND status = 'dead'""",
            (now, now, job_id),
        )
        connection.execute(
            """INSERT INTO app.worker_job_requeue_audit
               (job_id, operator_id, previous_status, requeued_at)
               VALUES (%s, %s, 'dead', %s)""",
            (job_id, operator_id, now),
        )
