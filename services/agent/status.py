"""Health and checkpoint readiness routes for the agent service."""

import logging

from fastapi import FastAPI, HTTPException
from psycopg import connect
from services.agent.settings import Settings

from suresight_core.db.readiness import check_agent_readiness

logger = logging.getLogger(__name__)


def register_status_routes(app: FastAPI, settings: Settings) -> None:
    """Register process-health and LangGraph checkpoint readiness routes."""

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
                check_agent_readiness(connection)
        except Exception as error:
            logger.exception("agent_readiness_failed", extra={"event": "agent_readiness_failed"})
            raise HTTPException(status_code=503, detail="Agent is not ready") from error
        return {"status": "ready"}

    @app.get("/metrics")
    def metrics() -> dict[str, object]:
        """Expose tool metrics with bounded tool/outcome/error-code labels."""
        value = getattr(app.state, "agent_metrics", None)
        if value is None or not hasattr(value, "snapshot"):
            raise HTTPException(status_code=503, detail="Agent metrics are unavailable")
        return value.snapshot()
