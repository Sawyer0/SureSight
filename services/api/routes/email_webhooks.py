"""Authenticated Resend email event webhook endpoint."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Request
from psycopg import connect
from services.api.settings import Settings

from suresight_core.channels.resend_webhooks import apply_resend_webhook

logger = logging.getLogger(__name__)


def register_email_webhook_routes(app: FastAPI, settings: Settings) -> None:
    """Register the raw-body Resend webhook endpoint."""

    @app.post("/webhooks/resend")
    async def resend_webhook(request: Request) -> dict[str, bool]:
        secret = settings.resend_webhook_secret
        if secret is None:
            raise HTTPException(
                status_code=503,
                detail="Resend webhook verification is not configured",
            )
        raw_body = await request.body()
        headers = {
            key: request.headers.get(key, "")
            for key in ("svix-id", "svix-timestamp", "svix-signature")
        }
        try:
            with (
                connect(
                    settings.database_url,
                    autocommit=True,
                    prepare_threshold=None,
                ) as connection,
                connection.transaction(),
            ):
                accepted = apply_resend_webhook(
                    connection,
                    raw_body,
                    headers,
                    secret.get_secret_value(),
                    datetime.now(UTC),
                )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except Exception as error:
            logger.exception(
                "resend_webhook_processing_failed",
                extra={"event": "resend_webhook_processing_failed"},
            )
            raise HTTPException(
                status_code=500, detail="Email event could not be recorded"
            ) from error
        return {"accepted": True, "duplicate": not accepted}
