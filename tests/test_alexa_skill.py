"""Alexa tests for the single-holder-home-account and safe camera skill requirements."""

# openspec/changes/pivot-ring-alexa-camera-health/specs/single-holder-home-account/spec.md

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
import services.api.routes.alexa as alexa_route
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from services.api import alexa_intents, alexa_persistence
from services.api.alexa_verification import (
    AlexaRequestError,
    verify_alexa_signature,
    verify_alexa_timestamp,
)
from services.api.routes.alexa import register_alexa_routes
from services.api.settings import Settings

from suresight_core.alexa.request_models import AlexaEnvelope


def accept_test_signature(_body: bytes, _signature: str, _certificate_url: str) -> None:
    """Supply a deterministic signature verifier for request-envelope tests."""


def test_alexa_timestamp_rejects_old_requests() -> None:
    now = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
    with pytest.raises(AlexaRequestError, match="outside the allowed window"):
        verify_alexa_timestamp("2026-12-09T14:57:29Z", now)


def test_alexa_persistence_has_no_cut_household_actions() -> None:
    """The single-holder spec excludes check-in, emergency, and approval actions."""
    for name in (
        "answer_action",
        "anything_counts_enabled_action",
        "help_action",
        "voice_change_action",
        "synchronize_reminder",
    ):
        assert not hasattr(alexa_persistence, name)


def test_alexa_certificate_url_rejects_non_amazon_hosts() -> None:
    with pytest.raises(AlexaRequestError, match="URL is not allowed"):
        verify_alexa_signature(
            b"{}",
            "dGVzdA==",
            "https://example.invalid/echo.api/cert.pem",
            fetch_certificate=lambda _url: b"unreachable",
        )


@pytest.mark.asyncio
async def test_alexa_launch_is_skill_scoped_and_privacy_safe() -> None:
    settings = Settings(
        database_url="postgresql://unused",
        app_alembic_head="head",
        alexa_skill_id="skill.test",
    )
    app = FastAPI()
    register_alexa_routes(app, settings, signature_verifier=accept_test_signature)
    body = {
        "version": "1.0",
        "context": {
            "System": {
                "application": {"applicationId": "skill.test"},
                "user": {"userId": "alexa-user"},
            }
        },
        "request": {
            "type": "LaunchRequest",
            "requestId": "request-1",
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        },
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/alexa",
            content=json.dumps(body),
            headers={"Signature-256": "signed", "SignatureCertChainUrl": "verified"},
        )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["response"]["outputSpeech"]["type"] == "PlainText"
    assert result["response"]["outputSpeech"]["text"] == (
        "You can ask if all cameras are watching, which camera needs attention, "
        "or if a package is waiting."
    )
    assert result["response"]["shouldEndSession"] is True
    assert "circle" not in result["response"]["outputSpeech"]["text"].lower()


@pytest.mark.asyncio
async def test_alexa_wrong_skill_id_is_rejected_before_action() -> None:
    settings = Settings(
        database_url="postgresql://unused",
        app_alembic_head="head",
        alexa_skill_id="skill.expected",
    )
    app = FastAPI()
    register_alexa_routes(app, settings, signature_verifier=accept_test_signature)
    body = {
        "version": "1.0",
        "context": {
            "System": {
                "application": {"applicationId": "skill.other"},
                "user": {"userId": "alexa-user"},
            }
        },
        "request": {
            "type": "LaunchRequest",
            "requestId": "request-2",
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        },
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await client.post(
            "/alexa",
            content=json.dumps(body),
            headers={"Signature-256": "signed", "SignatureCertChainUrl": "verified"},
        )
    assert result.status_code == 400


def _intent_envelope(name: str, slots: dict[str, str] | None = None) -> AlexaEnvelope:
    system: dict[str, object] = {
        "application": {"applicationId": "skill.test"},
        "user": {"userId": "alexa-user"},
    }
    system["apiAccessToken"] = uuid4().hex
    system["apiEndpoint"] = "https://api.amazonalexa.com"
    return AlexaEnvelope.model_validate(
        {
            "version": "1.0",
            "context": {"System": system},
            "request": {
                "type": "IntentRequest",
                "requestId": "request-intent",
                "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "intent": {
                    "name": name,
                    "slots": {
                        key: {"name": key, "value": value} for key, value in (slots or {}).items()
                    },
                },
            },
        }
    )


def _spoken_text(result: dict[str, object]) -> str:
    response = cast(dict[str, object], result["response"])
    speech = cast(dict[str, object], response["outputSpeech"])
    return cast(str, speech["text"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "intent",
    [
        "ImOkayIntent",
        "CheckInOkayIntent",
        "NeedHelpIntent",
        "INeedHelpIntent",
        "CheckInHelpIntent",
        "CheckInLaterIntent",
        "AwayIntent",
        "PauseIntent",
        "ResumeIntent",
        "SetAwayIntent",
        "SetCheckInTimeIntent",
        "SetCheckInReminderIntent",
        "SetLookInAccessIntent",
        "SetMediaSharingIntent",
        "ManageCircleIntent",
        "CameraCheckIntent",
    ],
)
async def test_v1_alexa_does_not_expose_checkin_emergency_or_circle_actions(
    monkeypatch: pytest.MonkeyPatch,
    intent: str,
) -> None:
    """V1 excludes check-in and emergency escalation workflows (`single-holder-home-account`)."""
    calls: list[str] = []

    async def fake_database_action(
        _settings: Settings, action: Callable[..., object], *_arguments: object
    ) -> object:
        calls.append(action.__name__)
        return uuid4()

    monkeypatch.setattr(alexa_intents, "_database_action", fake_database_action)
    result = await alexa_intents.dispatch_alexa_request(
        Settings(database_url="postgresql://unused", app_alembic_head="head"),
        _intent_envelope(intent),
    )

    speech = _spoken_text(result)
    assert calls == []
    assert "check-in" not in speech.lower()
    assert "circle" not in speech.lower()


@pytest.mark.asyncio
async def test_alexa_lifecycle_requests_do_not_announce_home_data() -> None:
    settings = Settings(database_url="postgresql://unused", app_alembic_head="head")
    for request_type in (
        "SessionEndedRequest",
        "System.ExceptionEncounteredRequest",
        "UnknownRequest",
    ):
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
                    "type": request_type,
                    "requestId": "lifecycle-request",
                    "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                },
            }
        )
        result = await alexa_intents.dispatch_alexa_request(settings, envelope)
        speech = _spoken_text(result).lower()
        assert "circle member" not in speech
        assert "garage" not in speech
        assert "motion" not in speech


@pytest.mark.asyncio
async def test_alexa_dispatch_timeout_returns_safe_fallback_within_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        database_url="postgresql://unused",
        app_alembic_head="head",
        alexa_skill_id="skill.test",
    )
    app = FastAPI()
    register_alexa_routes(app, settings, signature_verifier=accept_test_signature)
    assert alexa_route.ALEXA_RESPONSE_TIMEOUT_SECONDS <= 8
    monkeypatch.setattr(alexa_route, "ALEXA_RESPONSE_TIMEOUT_SECONDS", 0.02)

    async def delayed_dispatch(*_args: object) -> dict[str, object]:
        import asyncio

        await asyncio.sleep(1)
        return {"version": "1.0", "response": {}}

    monkeypatch.setattr(alexa_route, "dispatch_alexa_request", delayed_dispatch)
    body = {
        "version": "1.0",
        "context": {
            "System": {
                "application": {"applicationId": "skill.test"},
                "user": {"userId": "alexa-user"},
            }
        },
        "request": {
            "type": "LaunchRequest",
            "requestId": "timeout-request",
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        },
    }
    started_at = datetime.now(UTC)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/alexa",
            content=json.dumps(body),
            headers={"Signature-256": "signed", "SignatureCertChainUrl": "verified"},
        )
    elapsed = (datetime.now(UTC) - started_at).total_seconds()
    assert response.status_code == 200
    assert elapsed < 1
    assert "could not complete that request" in response.json()["response"]["outputSpeech"]["text"]
