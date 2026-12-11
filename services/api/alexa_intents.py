"""Intent policy and safe speech responses for the Alexa skill."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import time
from typing import cast
from uuid import UUID

from services.api.alexa_persistence import (
    answer_action,
    anything_counts_enabled_action,
    enqueue_camera_check,
    help_action,
    response,
    run_database_action,
    synchronize_reminder,
    voice_change_action,
)
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.alexa.progressive import (
    AlexaProgressiveClient,
    AlexaProgressiveResponseError,
)
from suresight_core.alexa.reminders import AlexaApiError, AlexaRemindersClient
from suresight_core.alexa.request_models import AlexaEnvelope
from suresight_core.jobs.ids import new_ulid

logger = logging.getLogger(__name__)
_HELP_DISCLAIMER = "SureSight does not call 911. If this is an emergency, call 911 now."
_DATABASE_TIMEOUT_SECONDS = 3.5
_PROGRESSIVE_TIMEOUT_SECONDS = 1.5
_SIMPLE_INTENT_RESPONSES = {
    "AMAZON.HelpIntent": "You can say, I'm okay, I need help, or ask for a camera check.",
    "HelpIntent": "You can say, I'm okay, I need help, or ask for a camera check.",
    "AMAZON.CancelIntent": "Goodbye.",
    "AMAZON.StopIntent": "Goodbye.",
}


async def dispatch_alexa_request(
    settings: Settings,
    envelope: AlexaEnvelope,
    reminders: AlexaRemindersClient,
    progressive: AlexaProgressiveClient,
) -> dict[str, object]:
    """Apply one supported Alexa request without announcing home or circle data."""
    if envelope.request_type == "LaunchRequest":
        return _checkin_prompt("Are you okay? You can say you are okay, you need help, or later.")
    if envelope.request_type in {"SessionEndedRequest", "System.ExceptionEncounteredRequest"}:
        return response("Goodbye.")
    if envelope.request_type != "IntentRequest":
        return response("I can help with your check-in, camera question, or a simple setting.")
    intent = envelope.intent_name
    if intent is None:
        raise ValueError("Alexa intent name is missing")
    return await _dispatch_intent(settings, envelope, intent, reminders, progressive)


async def _dispatch_intent(
    settings: Settings,
    envelope: AlexaEnvelope,
    intent: str,
    reminders: AlexaRemindersClient,
    progressive: AlexaProgressiveClient,
) -> dict[str, object]:
    """Route one validated intent to its deterministic action handler."""
    if intent == "AMAZON.FallbackIntent":
        return await _dispatch_anything_counts(settings, envelope)
    slots = envelope.intent_slots
    simple_response = _SIMPLE_INTENT_RESPONSES.get(intent)
    if simple_response is not None:
        return response(simple_response)
    checkin_response = await _dispatch_checkin_intent(settings, envelope, intent)
    if checkin_response is not None:
        return checkin_response
    setting_response = await _dispatch_setting_intent(settings, envelope, intent, slots, reminders)
    if setting_response is not None:
        return setting_response
    if intent == "CameraCheckIntent":
        return await _camera_check(settings, envelope, slots, progressive)
    if intent in {"SetLookInAccessIntent", "SetMediaSharingIntent", "ManageCircleIntent"}:
        return response("For that change, please use the companion app.")
    return response("I can help with check-ins, pause, away mode, and camera questions.")


def _checkin_prompt(text: str) -> dict[str, object]:
    """Keep Alexa listening after presenting the routine-launched check-in."""
    result = response(text)
    payload = cast(dict[str, object], result["response"])
    payload["shouldEndSession"] = False
    payload["reprompt"] = {"outputSpeech": {"type": "PlainText", "text": text}}
    return result


async def _dispatch_anything_counts(
    settings: Settings, envelope: AlexaEnvelope
) -> dict[str, object]:
    """Apply the saved default for any unrecognized check-in response."""
    enabled = await _database_action(
        settings, anything_counts_enabled_action, envelope.alexa_account_id
    )
    if enabled is True:
        return await _answer_intent(settings, envelope, "okay")
    if enabled is False:
        return _checkin_prompt("Please say you are okay, you need help, or later.")
    raise RuntimeError("The Alexa anything-counts preference is not a boolean")


async def _dispatch_checkin_intent(
    settings: Settings, envelope: AlexaEnvelope, intent: str
) -> dict[str, object] | None:
    if intent in {"ImOkayIntent", "CheckInOkayIntent"}:
        return await _answer_intent(settings, envelope, "okay")
    if intent in {"NeedHelpIntent", "INeedHelpIntent"}:
        await _database_action(settings, help_action, envelope.alexa_account_id)
        return response(f"I requested that your circle be notified. {_HELP_DISCLAIMER}")
    if intent == "CheckInHelpIntent":
        await _answer_intent(settings, envelope, "help")
        return response(f"I requested that your circle be notified. {_HELP_DISCLAIMER}")
    if intent in {"CheckInLaterIntent", "AwayIntent"}:
        answer = "later" if intent == "CheckInLaterIntent" else "away"
        return await _answer_intent(settings, envelope, answer)
    return None


async def _dispatch_setting_intent(
    settings: Settings,
    envelope: AlexaEnvelope,
    intent: str,
    slots: dict[str, str],
    reminders: AlexaRemindersClient,
) -> dict[str, object] | None:
    if intent in {"PauseIntent", "ResumeIntent"}:
        value = "pause" if intent == "PauseIntent" else "resume"
        return await _voice_change(settings, envelope, "pause", value)
    if intent == "SetAwayIntent":
        until = slots.get("until")
        if until is None:
            return response("Please provide a date and time for when away mode should end.")
        return await _voice_change(settings, envelope, "away", until)
    if intent == "SetCheckInTimeIntent":
        return await _set_checkin_time(settings, envelope, slots, reminders)
    if intent == "SetCheckInReminderIntent":
        return response(await _synchronize_reminder(settings, envelope, reminders))
    return None


async def _answer_intent(
    settings: Settings, envelope: AlexaEnvelope, answer: str
) -> dict[str, object]:
    result = cast(
        tuple[UUID, str, UUID],
        await _database_action(settings, answer_action, envelope.alexa_account_id, answer),
    )
    if answer == "okay" and result[1] == "CONFIRMED":
        return response("Thanks. I recorded that you're okay.")
    return response("I recorded your check-in response.")


async def _voice_change(
    settings: Settings,
    envelope: AlexaEnvelope,
    change: str,
    value: str,
) -> dict[str, object]:
    await _database_action(settings, voice_change_action, envelope.alexa_account_id, change, value)
    return response("I updated that setting.")


async def _set_checkin_time(
    settings: Settings,
    envelope: AlexaEnvelope,
    slots: dict[str, str],
    reminders: AlexaRemindersClient,
) -> dict[str, object]:
    value = slots.get("time")
    if value is None:
        return response("Please say a check-in time in 24-hour format, such as 09:00.")
    try:
        parsed = time.fromisoformat(value)
    except ValueError:
        return response("Please say a check-in time in 24-hour format, such as 09:00.")
    if parsed.tzinfo is not None or parsed.second or parsed.microsecond:
        return response("Please say a check-in time in 24-hour format, such as 09:00.")
    await _database_action(
        settings,
        voice_change_action,
        envelope.alexa_account_id,
        "check_in_time",
        parsed.isoformat(timespec="minutes"),
    )
    reminder_message = await _synchronize_reminder(settings, envelope, reminders)
    return response(reminder_message)


async def _synchronize_reminder(
    settings: Settings,
    envelope: AlexaEnvelope,
    reminders: AlexaRemindersClient,
) -> str:
    token, endpoint = envelope.api_access_token, envelope.api_endpoint
    if token is None or endpoint is None:
        return (
            "I could not update the Alexa reminder. "
            "Please grant reminder permission in the Alexa app."
        )
    try:
        await asyncio.wait_for(
            run_in_threadpool(
                synchronize_reminder,
                settings,
                reminders,
                envelope.alexa_account_id,
                endpoint,
                token,
            ),
            timeout=_DATABASE_TIMEOUT_SECONDS,
        )
    except (TimeoutError, AlexaApiError, ValueError):
        logger.exception(
            "alexa_reminder_sync_failed", extra={"event": "alexa_reminder_sync_failed"}
        )
        return (
            "I could not update the Alexa reminder. "
            "Please check your settings in the companion app."
        )
    return "Your daily check-in reminder is set."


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
