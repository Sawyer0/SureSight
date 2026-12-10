"""Health and database readiness routes for the ingress API."""

import logging

from fastapi import FastAPI, HTTPException
from psycopg import connect
from services.api.settings import Settings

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
            logger.exception("api_readiness_failed", extra={"event": "api_readiness_failed"})
            raise HTTPException(status_code=503, detail="API is not ready") from error
        return {"status": "ready"}

    @app.get("/metrics")
    def metrics() -> dict[str, int]:
        value = getattr(app.state, "api_metrics", None)
        if value is None or not hasattr(value, "snapshot"):
            raise HTTPException(status_code=503, detail="API metrics are unavailable")
        return value.snapshot()
