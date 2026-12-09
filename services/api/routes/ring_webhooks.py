"""Raw-body Ring webhook verification and durable acknowledgement routes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Request
from psycopg import connect
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.ring.settings import RingSettings
from suresight_core.ring.webhooks import ingest_ring_webhook, verify_ring_signature

logger = logging.getLogger(__name__)


def register_ring_webhook_routes(
    app: FastAPI,
    settings: Settings,
    ring_settings: RingSettings,
) -> None:
    """Register Ring's raw-body signed webhook endpoint."""

    @app.post("/webhooks/ring", status_code=200)
    async def receive_ring_webhook(request: Request) -> dict[str, str]:
        raw_body = await request.body()
        signature_header = request.headers.get("X-Signature")
        if signature_header is None or not verify_ring_signature(
            raw_body,
            signature_header,
            ring_settings.webhook_signing_key.get_secret_value(),
        ):
            raise HTTPException(status_code=401, detail="Invalid Ring webhook signature")

        try:
            inserted = await run_in_threadpool(_persist_webhook, settings, raw_body)
        except ValueError as error:
            raise HTTPException(status_code=400, detail="Invalid Ring webhook payload") from error
        except Exception as error:
            logger.exception(
                "ring_webhook_persistence_failed",
                extra={"event": "ring_webhook_persistence_failed"},
            )
            raise HTTPException(
                status_code=503, detail="Ring webhook could not be stored"
            ) from error
        return {"status": "accepted" if inserted else "duplicate"}


def _persist_webhook(settings: Settings, raw_body: bytes) -> bool:
    """Persist one valid signed webhook and its follow-up job in Postgres."""
    with connect(
        settings.database_url,
        autocommit=True,
        prepare_threshold=None,
    ) as connection:
        return ingest_ring_webhook(connection, raw_body, datetime.now(UTC))
