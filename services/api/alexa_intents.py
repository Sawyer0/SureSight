"""Intent policy and safe speech responses for the Alexa skill."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from services.api.alexa_persistence import (
    AlexaCurrentState,
    read_alexa_current_state,
    response,
    run_database_action,
)
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.alexa.request_models import AlexaEnvelope

_DATABASE_TIMEOUT_SECONDS = 3.5
_SIMPLE_INTENT_RESPONSES = {
    "AMAZON.HelpIntent": (
        "You can ask if all cameras are watching, which camera needs attention, "
        "or if a package is waiting."
    ),
    "HelpIntent": (
        "You can ask if all cameras are watching, which camera needs attention, "
        "or if a package is waiting."
    ),
    "AMAZON.CancelIntent": "Goodbye.",
    "AMAZON.StopIntent": "Goodbye.",
}
_CURRENT_STATE_INTENTS: dict[str, AlexaCurrentState] = {
    "AllCamerasWatchingIntent": "all_cameras_watching",
    "CameraNeedsAttentionIntent": "camera_needs_attention",
    "PackageWaitingIntent": "package_waiting",
}


async def dispatch_alexa_request(
    settings: Settings,
    envelope: AlexaEnvelope,
) -> dict[str, object]:
    """Apply one supported Alexa request without announcing home or circle data."""
    if envelope.request_type == "LaunchRequest":
        return response(_SIMPLE_INTENT_RESPONSES["AMAZON.HelpIntent"])
    if envelope.request_type in {"SessionEndedRequest", "System.ExceptionEncounteredRequest"}:
        return response("Goodbye.")
    if envelope.request_type != "IntentRequest":
        return response(_SIMPLE_INTENT_RESPONSES["AMAZON.HelpIntent"])
    intent = envelope.intent_name
    if intent is None:
        raise ValueError("Alexa intent name is missing")
    return await _dispatch_intent(settings, envelope, intent)


async def _dispatch_intent(
    settings: Settings,
    envelope: AlexaEnvelope,
    intent: str,
) -> dict[str, object]:
    """Route one validated intent to its deterministic action handler."""
    simple_response = _SIMPLE_INTENT_RESPONSES.get(intent)
    if simple_response is not None:
        return response(simple_response)
    question = _CURRENT_STATE_INTENTS.get(intent)
    if question is not None:
        return await _current_state(settings, envelope, question)
    return response(_SIMPLE_INTENT_RESPONSES["AMAZON.HelpIntent"])


async def _current_state(
    settings: Settings,
    envelope: AlexaEnvelope,
    question: AlexaCurrentState,
) -> dict[str, object]:
    result = await _database_action(
        settings, read_alexa_current_state, envelope.alexa_account_id, question
    )
    if not isinstance(result, str):
        raise RuntimeError("Alexa current-state query returned an invalid response")
    return response(result)


async def _database_action(
    settings: Settings,
    action: Callable[..., object],
    *arguments: object,
) -> object:
    return await asyncio.wait_for(
        run_in_threadpool(run_database_action, settings, action, *arguments),
        timeout=_DATABASE_TIMEOUT_SECONDS,
    )
