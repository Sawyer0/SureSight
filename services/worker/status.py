"""Health and database readiness routes for the worker service."""

import logging

from fastapi import FastAPI, HTTPException
from psycopg import connect
from services.worker.settings import Settings

from suresight_core.db.readiness import check_app_readiness

logger = logging.getLogger(__name__)


def register_status_routes(app: FastAPI, settings: Settings) -> None:
    """Register process-health and app-schema readiness routes."""

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "healthy"}

    @app.get("/readyz")
    def readyz() -> dict[str, str]:
        try:
            with connect(
                settings.database_url,
                autocommit=True,
                prepare_threshold=None,
            ) as connection:
                check_app_readiness(connection, settings.app_alembic_head)
        except Exception as error:
            logger.exception("worker_readiness_failed", extra={"event": "worker_readiness_failed"})
            raise HTTPException(status_code=503, detail="Worker is not ready") from error
        return {"status": "ready"}
