"""Direct Alexa skill endpoint with verified requests and safe error speech."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Request
from services.api.alexa_intents import dispatch_alexa_request
from services.api.alexa_verification import (
    AlexaRequestError,
    verify_alexa_signature,
    verify_alexa_timestamp,
)
from services.api.settings import Settings

from suresight_core.alexa.progressive import AlexaProgressiveClient
from suresight_core.alexa.reminders import AlexaApiError, AlexaRemindersClient
from suresight_core.alexa.request_models import AlexaEnvelope
from suresight_core.domain.errors import SureSightError

logger = logging.getLogger(__name__)
SignatureVerifier = Callable[[bytes, str, str], None]
_MAX_BODY_BYTES = 131072
_VERIFY_TIMEOUT_SECONDS = 2.5
ALEXA_RESPONSE_TIMEOUT_SECONDS = 7.0


def register_alexa_routes(
    app: FastAPI,
    settings: Settings,
    *,
    signature_verifier: SignatureVerifier = verify_alexa_signature,
    reminders: AlexaRemindersClient | None = None,
    progressive: AlexaProgressiveClient | None = None,
) -> None:
    """Register `/alexa` directly on FastAPI; no Next.js API route is involved."""
    reminder_client = reminders or AlexaRemindersClient()
    progressive_client = progressive or AlexaProgressiveClient()

    @app.post("/alexa")
    async def receive_alexa_request(request: Request) -> dict[str, object]:
        envelope = await _verify_request(request, settings, signature_verifier)
        return await _dispatch_safely(settings, envelope, reminder_client, progressive_client)


async def _verify_request(
    request: Request,
    settings: Settings,
    signature_verifier: SignatureVerifier,
) -> AlexaEnvelope:
    """Authenticate exact raw bytes, timestamp, and configured skill ID."""
    raw_body = await request.body()
    if len(raw_body) > _MAX_BODY_BYTES:
        raise HTTPException(status_code=400, detail="Alexa request is too large")
    signature = request.headers.get("Signature-256", "")
    certificate_url = request.headers.get("SignatureCertChainUrl", "")
    try:
        await asyncio.wait_for(
            asyncio.to_thread(signature_verifier, raw_body, signature, certificate_url),
            timeout=_VERIFY_TIMEOUT_SECONDS,
        )
        envelope = AlexaEnvelope.model_validate_json(raw_body)
        verify_alexa_timestamp(envelope.request_timestamp, datetime.now(UTC))
    except TimeoutError as error:
        raise HTTPException(
            status_code=400, detail="Alexa request verification timed out"
        ) from error
    except (AlexaRequestError, ValueError) as error:
        raise HTTPException(status_code=400, detail="Alexa request is invalid") from error
    if settings.alexa_skill_id is None:
        raise HTTPException(status_code=503, detail="Alexa skill ID is not configured")
    if envelope.application_id != settings.alexa_skill_id:
        raise HTTPException(status_code=400, detail="Alexa request is invalid")
    return envelope


async def _dispatch_safely(
    settings: Settings,
    envelope: AlexaEnvelope,
    reminders: AlexaRemindersClient,
    progressive: AlexaProgressiveClient,
) -> dict[str, object]:
    """Translate domain and integration failures into privacy-safe speech."""
    try:
        return await asyncio.wait_for(
            dispatch_alexa_request(settings, envelope, reminders, progressive),
            timeout=ALEXA_RESPONSE_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        logger.exception(
            "alexa_request_deadline_exceeded",
            extra={"event": "alexa_request_deadline_exceeded"},
        )
        return _plain_response("I could not complete that request just now. Please try again.")
    except SureSightError as error:
        return _suresight_error_response(error)
    except (ValueError, AlexaApiError) as error:
        logger.info(
            "alexa_request_rejected",
            extra={"event": "alexa_request_rejected", "reason": type(error).__name__},
        )
        return _plain_response(
            "I could not complete that request. Please try again or use the companion app."
        )
    except Exception:
        logger.exception("alexa_request_failed", extra={"event": "alexa_request_failed"})
        raise HTTPException(
            status_code=503, detail="Alexa request could not be completed"
        ) from None


def _suresight_error_response(error: SureSightError) -> dict[str, object]:
    if error.code == "CONSENT_PENDING":
        return _plain_response(
            "Check-ins or camera look-in are off until you accept consent in the companion app."
        )
    if error.code == "NOT_FOUND":
        return _plain_response("There is no check-in waiting for an answer.")
    logger.info(
        "alexa_action_rejected",
        extra={"event": "alexa_action_rejected", "code": error.code},
    )
    return _plain_response(
        "I could not complete that request. Please use the companion app for help."
    )


def _plain_response(text: str) -> dict[str, object]:
    return {
        "version": "1.0",
        "response": {
            "outputSpeech": {"type": "PlainText", "text": text},
            "shouldEndSession": True,
        },
    }
