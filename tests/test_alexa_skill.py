"""Alexa request verification and provider protocol tests."""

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
from services.api import alexa_intents
from services.api.alexa_verification import (
    AlexaRequestError,
    verify_alexa_signature,
    verify_alexa_timestamp,
)
from services.api.routes.alexa import register_alexa_routes
from services.api.settings import Settings

from suresight_core.alexa.progressive import AlexaProgressiveClient, AlexaProgressiveResponseError
from suresight_core.alexa.reminders import AlexaRemindersClient
from suresight_core.alexa.request_models import AlexaEnvelope


def accept_test_signature(_body: bytes, _signature: str, _certificate_url: str) -> None:
    """Supply a deterministic signature verifier for request-envelope tests."""


def test_alexa_timestamp_rejects_old_requests() -> None:
    now = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
    with pytest.raises(AlexaRequestError, match="outside the allowed window"):
        verify_alexa_timestamp("2026-12-09T14:57:29Z", now)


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
    assert result["response"]["outputSpeech"]["text"].startswith("Are you okay?")
    assert result["response"]["shouldEndSession"] is False
    assert "reprompt" in result["response"]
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


def test_alexa_progressive_response_uses_request_id_and_context_token() -> None:
    requests: list[tuple[str, str, bytes]] = []

    def send(endpoint: str, access_value: str, body: bytes) -> int:
        requests.append((endpoint, access_value, body))
        return 204

    AlexaProgressiveClient(send).speak(
        "https://api.amazonalexa.com",
        uuid4().hex,
        "alexa-request-id",
        "Checking the camera now.",
    )
    endpoint, access_value, body = requests[0]
    assert endpoint == "https://api.amazonalexa.com"
    assert access_value
    payload = cast(dict[str, object], json.loads(body))
    header = cast(dict[str, object], payload["header"])
    assert header["requestId"] == "alexa-request-id"


def test_alexa_reminders_reuses_an_existing_suresight_reminder() -> None:
    requests: list[tuple[str, str, str, bytes | None]] = []

    def send(method: str, url: str, access_value: str, body: bytes | None) -> tuple[int, bytes]:
        requests.append((method, url, access_value, body))
        if method == "GET":
            alerts = {
                "alerts": [
                    {
                        "alertToken": "alert-one",
                        "alertInfo": {
                            "spokenInfo": {
                                "content": [{"text": "It's time for your SureSight check-in."}]
                            }
                        },
                    }
                ]
            }
            return 200, json.dumps(alerts).encode()
        return 200, b"{}"

    result_value = AlexaRemindersClient(send).synchronize_daily_reminder(
        api_endpoint="https://api.amazonalexa.com",
        access_token=uuid4().hex,
        now=datetime(2026, 12, 9, 15, 0, tzinfo=UTC),
        local_time=datetime.strptime("09:00", "%H:%M").time(),
        timezone="America/New_York",
        days=[1, 2, 3, 4, 5, 6, 7],
    )
    assert result_value == "alert-one"
    assert [item[0] for item in requests] == ["GET", "PUT"]
    assert requests[1][1].endswith("/alert-one")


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


def _empty_alerts_request(
    _method: str, _url: str, _access_token: str, _body: bytes | None
) -> tuple[int, bytes]:
    return 200, b'{"alerts":[]}'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("intent", "slots", "expected_action", "expected_value"),
    [
        ("AMAZON.HelpIntent", {}, None, None),
        ("HelpIntent", {}, None, None),
        ("AMAZON.CancelIntent", {}, None, None),
        ("AMAZON.StopIntent", {}, None, None),
        ("ImOkayIntent", {}, "answer_action", "okay"),
        ("CheckInOkayIntent", {}, "answer_action", "okay"),
        ("NeedHelpIntent", {}, "help_action", None),
        ("INeedHelpIntent", {}, "help_action", None),
        ("CheckInHelpIntent", {}, "answer_action", "help"),
        ("CheckInLaterIntent", {}, "answer_action", "later"),
        ("AwayIntent", {}, "answer_action", "away"),
        ("PauseIntent", {}, "voice_change_action", "pause"),
        ("ResumeIntent", {}, "voice_change_action", "resume"),
        ("SetAwayIntent", {"until": "2026-12-10T08:00:00-05:00"}, "voice_change_action", "away"),
        ("SetCheckInTimeIntent", {"time": "09:00"}, "voice_change_action", "check_in_time"),
        ("SetCheckInReminderIntent", {}, "synchronize_reminder", None),
        (
            "CameraCheckIntent",
            {"question": "Is the porch clear?", "device": "porch"},
            "enqueue_camera_check",
            None,
        ),
        ("SetLookInAccessIntent", {}, None, None),
        ("SetMediaSharingIntent", {}, None, None),
        ("ManageCircleIntent", {}, None, None),
    ],
)
async def test_every_supported_alexa_intent_is_scoped_and_privacy_safe(
    monkeypatch: pytest.MonkeyPatch,
    intent: str,
    slots: dict[str, str],
    expected_action: str | None,
    expected_value: str | None,
) -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []

    async def fake_database_action(
        _settings: Settings, action: Callable[..., object], *arguments: object
    ) -> object:
        calls.append((action.__name__, arguments))
        if action.__name__ == "answer_action":
            return uuid4(), "CONFIRMED", uuid4()
        return uuid4()

    async def fake_reminder_sync(
        _settings: Settings,
        _envelope: AlexaEnvelope,
        _reminders: AlexaRemindersClient,
    ) -> str:
        calls.append(("synchronize_reminder", ()))
        return "Your daily check-in reminder is set."

    monkeypatch.setattr(alexa_intents, "_database_action", fake_database_action)
    monkeypatch.setattr(alexa_intents, "_synchronize_reminder", fake_reminder_sync)
    progressive = AlexaProgressiveClient(lambda _endpoint, _token, _body: 204)
    result = await alexa_intents.dispatch_alexa_request(
        Settings(database_url="postgresql://unused", app_alembic_head="head"),
        _intent_envelope(intent, slots),
        AlexaRemindersClient(_empty_alerts_request),
        progressive,
    )

    speech = _spoken_text(result)
    assert "other-member-name" not in speech
    assert "garage motion detected" not in speech.lower()
    assert "security event details" not in speech.lower()
    if expected_action is None:
        assert not calls
        if intent in {"SetLookInAccessIntent", "SetMediaSharingIntent", "ManageCircleIntent"}:
            assert "companion app" in speech
    else:
        assert calls
        assert calls[0][0] == expected_action
        if expected_value is not None:
            assert expected_value in calls[0][1]
    if intent in {"NeedHelpIntent", "INeedHelpIntent", "CheckInHelpIntent"}:
        assert "does not call 911" in speech
        assert "call 911 now" in speech


@pytest.mark.asyncio
async def test_anything_counts_fallback_uses_resident_preference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def fake_database_action(
        _settings: Settings, action: Callable[..., object], *arguments: object
    ) -> object:
        calls.append(action.__name__)
        if action.__name__ == "anything_counts_enabled_action":
            return True
        return uuid4(), "CONFIRMED", uuid4()

    monkeypatch.setattr(alexa_intents, "_database_action", fake_database_action)
    result = await alexa_intents.dispatch_alexa_request(
        Settings(database_url="postgresql://unused", app_alembic_head="head"),
        _intent_envelope("AMAZON.FallbackIntent"),
        AlexaRemindersClient(_empty_alerts_request),
        AlexaProgressiveClient(lambda _endpoint, _token, _body: 204),
    )
    assert calls == ["anything_counts_enabled_action", "answer_action"]
    assert "recorded" in _spoken_text(result).lower()


@pytest.mark.asyncio
async def test_alexa_lifecycle_requests_do_not_announce_home_data() -> None:
    settings = Settings(database_url="postgresql://unused", app_alembic_head="head")
    reminders = AlexaRemindersClient(_empty_alerts_request)
    progressive = AlexaProgressiveClient(lambda _endpoint, _token, _body: 204)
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
        result = await alexa_intents.dispatch_alexa_request(
            settings, envelope, reminders, progressive
        )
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


@pytest.mark.asyncio
async def test_camera_check_queues_async_fallback_when_progressive_response_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def fake_database_action(
        _settings: Settings, action: Callable[..., object], *_arguments: object
    ) -> object:
        calls.append(action.__name__)
        return 1

    def reject_progressive(_endpoint: str, _token: str, _body: bytes) -> int:
        raise AlexaProgressiveResponseError("synthetic unavailable endpoint")

    monkeypatch.setattr(alexa_intents, "_database_action", fake_database_action)
    result = await alexa_intents.dispatch_alexa_request(
        Settings(database_url="postgresql://unused", app_alembic_head="head"),
        _intent_envelope("CameraCheckIntent", {"question": "Is the porch clear?"}),
        AlexaRemindersClient(_empty_alerts_request),
        AlexaProgressiveClient(reject_progressive),
    )
    assert calls == ["enqueue_camera_check"]
    assert "send the answer through your configured channel" in _spoken_text(result)
