"""Intent policy and safe speech responses for the Alexa skill."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from services.api.alexa_persistence import (
    enqueue_camera_check,
    response,
    run_database_action,
)
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.alexa.progressive import (
    AlexaProgressiveClient,
    AlexaProgressiveResponseError,
)
from suresight_core.alexa.reminders import AlexaRemindersClient
from suresight_core.alexa.request_models import AlexaEnvelope
from suresight_core.jobs.ids import new_ulid

logger = logging.getLogger(__name__)
_DATABASE_TIMEOUT_SECONDS = 3.5
_PROGRESSIVE_TIMEOUT_SECONDS = 1.5
_SIMPLE_INTENT_RESPONSES = {
    "AMAZON.HelpIntent": "You can ask for a camera check.",
    "HelpIntent": "You can ask for a camera check.",
    "AMAZON.CancelIntent": "Goodbye.",
    "AMAZON.StopIntent": "Goodbye.",
}


async def dispatch_alexa_request(
    settings: Settings,
    envelope: AlexaEnvelope,
    _reminders: AlexaRemindersClient,
    progressive: AlexaProgressiveClient,
) -> dict[str, object]:
    """Apply one supported Alexa request without announcing home or circle data."""
    if envelope.request_type == "LaunchRequest":
        return response("You can ask for a camera check.")
    if envelope.request_type in {"SessionEndedRequest", "System.ExceptionEncounteredRequest"}:
        return response("Goodbye.")
    if envelope.request_type != "IntentRequest":
        return response("I can help with a camera check.")
    intent = envelope.intent_name
    if intent is None:
        raise ValueError("Alexa intent name is missing")
    return await _dispatch_intent(settings, envelope, intent, progressive)


async def _dispatch_intent(
    settings: Settings,
    envelope: AlexaEnvelope,
    intent: str,
    progressive: AlexaProgressiveClient,
) -> dict[str, object]:
    """Route one validated intent to its deterministic action handler."""
    slots = envelope.intent_slots
    simple_response = _SIMPLE_INTENT_RESPONSES.get(intent)
    if simple_response is not None:
        return response(simple_response)
    if intent == "CameraCheckIntent":
        return await _camera_check(settings, envelope, slots, progressive)
    return response("I can help with a camera check.")


async def _camera_check(
    settings: Settings,
    envelope: AlexaEnvelope,
    slots: dict[str, str],
    progressive: AlexaProgressiveClient,
) -> dict[str, object]:
    if envelope.api_access_token is not None and envelope.api_endpoint is not None:
        try:
            await asyncio.wait_for(
                run_in_threadpool(
                    progressive.speak,
                    envelope.api_endpoint,
                    envelope.api_access_token,
                    envelope.request_id,
                    "Checking the camera now.",
                ),
                timeout=_PROGRESSIVE_TIMEOUT_SECONDS,
            )
        except (TimeoutError, ValueError, AlexaProgressiveResponseError):
            logger.info(
                "alexa_progressive_response_skipped",
                extra={"event": "alexa_progressive_response_skipped"},
            )
    else:
        logger.info(
            "alexa_progressive_response_skipped",
            extra={"event": "alexa_progressive_response_skipped"},
        )
    await _database_action(
        settings,
        enqueue_camera_check,
        envelope.alexa_account_id,
        slots.get("question", ""),
        slots.get("device", "all"),
        new_ulid(),
        envelope.request_id,
    )
    return response("Checking now. I'll send the answer through your configured channel.")


async def _database_action(
    settings: Settings,
    action: Callable[..., object],
    *arguments: object,
) -> object:
    return await asyncio.wait_for(
        run_in_threadpool(run_database_action, settings, action, *arguments),
        timeout=_DATABASE_TIMEOUT_SECONDS,
    )
