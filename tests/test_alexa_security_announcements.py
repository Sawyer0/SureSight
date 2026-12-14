"""Alexa speech must not announce security-sensitive activity."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

import pytest
from services.api.alexa_intents import dispatch_alexa_request
from services.api.settings import Settings

from suresight_core.alexa.request_models import AlexaEnvelope


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "intent",
    [
        "MotionDetectedIntent",
        "PersonVisibleIntent",
        "UncoveredDoorOpenedIntent",
        "PackageDepartedIntent",
    ],
)
async def test_alexa_does_not_announce_security_sensitive_events(intent: str) -> None:
    """Alexa does not announce security-sensitive events (`alexa-home-sensors-and-voice`)."""
    envelope = AlexaEnvelope.model_validate(
        {
            "version": "1.0",
            "context": {
                "System": {
                    "application": {"applicationId": "skill.test"},
                    "user": {"userId": "alexa-user"},
                }
            },
            "request": {
                "type": "IntentRequest",
                "requestId": "security-event-request",
                "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "intent": {"name": intent, "slots": {}},
            },
        }
    )
    result = await dispatch_alexa_request(
        Settings(database_url="postgresql://unused", app_alembic_head="head"),
        envelope,
    )
    response = result["response"]
    assert isinstance(response, dict)
    typed_response = cast(dict[str, object], response)
    raw_speech = typed_response.get("outputSpeech")
    assert isinstance(raw_speech, dict)
    speech = cast(dict[str, object], raw_speech)
    assert speech["text"] == (
        "You can ask if all cameras are watching, which camera needs attention, "
        "or if a package is waiting."
    )
