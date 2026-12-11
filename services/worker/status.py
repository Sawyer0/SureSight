"""Health and database readiness routes for the worker service."""

import logging
from time import monotonic

from fastapi import FastAPI, HTTPException
from services.worker.settings import Settings
from services.worker.supervision import LoopHealth

from suresight_core.db.readiness import check_app_readiness
from suresight_core.db.worker_connections import connect_worker_database

logger = logging.getLogger(__name__)


def register_status_routes(
    app: FastAPI, settings: Settings, loop_health: dict[str, LoopHealth] | None = None
) -> None:
    """Register process-health and app-schema readiness routes."""

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "healthy"}

    @app.get("/readyz")
    def readyz() -> dict[str, str]:
        try:
            if loop_health is not None:
                now = monotonic()
                for name, health in loop_health.items():
                    stale_after = max(60.0, 3 * health.poll_interval_seconds)
                    if (
                        health.task_done
                        or health.state == "degraded"
                        or health.last_heartbeat_at is None
                        or now - health.last_heartbeat_at > stale_after
                    ):
                        raise HTTPException(
                            status_code=503, detail=f"Worker loop is not ready: {name}"
                        )
            with connect_worker_database(settings.database_url) as connection:
                check_app_readiness(connection, settings.app_alembic_head)
        except HTTPException:
            raise
        except Exception as error:
            logger.exception("worker_readiness_failed", extra={"event": "worker_readiness_failed"})
            raise HTTPException(status_code=503, detail="Worker is not ready") from error
        return {"status": "ready"}
