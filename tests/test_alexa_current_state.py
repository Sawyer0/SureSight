"""Tests link to pivot-ring-alexa-camera-health/specs/alexa-home-sensors-and-voice/spec.md.

The scenario is Voice answers use current state within the Alexa deadline.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
import services.api.routes.alexa as alexa_route
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from psycopg import Connection
from services.api import alexa_intents
from services.api.alexa_persistence import read_alexa_current_state
from services.api.settings import Settings

from suresight_core.alexa.request_models import AlexaEnvelope


class _Cursor:
    def __init__(
        self,
        one: tuple[object, ...] | None = None,
        many: list[tuple[object, ...]] | None = None,
    ) -> None:
        self.one = one
        self.many = many or []

    def fetchone(self) -> tuple[object, ...] | None:
        return self.one

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.many


class _VoiceStateConnection:
    def __init__(self) -> None:
        self.camera_rows: list[tuple[object, ...]] = []
        self.camera_query = ""
        self.camera_parameters: tuple[object, ...] | None = None
        self.package_row: tuple[object, ...] | None = None
        self.package_devices: list[tuple[object, ...]] = []

    def execute(self, query: str, parameters: tuple[object, ...] | None = None) -> _Cursor:
        if "SELECT home.id, home.timezone" in query:
            return _Cursor((uuid4(), "America/New_York"))
        if "device.package_watch_enabled IS TRUE" in query:
            return _Cursor(many=self.package_devices)
        if "JOIN app.ring_device_coverage" in query:
            self.camera_query = query
            self.camera_parameters = parameters
            return _Cursor(many=self.camera_rows)
        if "sensor_kind = 'package_waiting'" in query:
            return _Cursor(self.package_row)
        raise AssertionError(f"Unexpected persisted-state query: {query}")


def _db(connection: _VoiceStateConnection) -> Connection[tuple[object, ...]]:
    return cast(Connection[tuple[object, ...]], connection)


def test_all_cameras_answer_uses_covered_persisted_camera_state() -> None:
    """The Voice answers scenario reports current state and ignores one-check view changes."""
    connection = _VoiceStateConnection()
    connection.camera_rows = [
        ("Porch", True, 0, "DETECTED"),
        ("Backyard", False, 0, "DETECTED"),
        ("Driveway", True, 1, "DETECTED"),
        ("Front Door", True, 0, "NOT_DETECTED"),
    ]
    assert read_alexa_current_state(_db(connection), "account", "all_cameras_watching") == (
        "2 of 4 are watching. The backyard camera is offline. The front door camera needs light."
    )
    assert "coverage.refreshed_at <= %s" in connection.camera_query
    assert connection.camera_parameters is not None
    lower_bound = cast(datetime, connection.camera_parameters[0])
    upper_bound = cast(datetime, connection.camera_parameters[1])
    assert lower_bound <= upper_bound


def test_camera_attention_answers_only_confirmed_conditions() -> None:
    """Single-check view changes stay excluded; confirmed dark and blocked states count."""
    connection = _VoiceStateConnection()
    connection.camera_rows = [
        ("Driveway", True, 0, "NOT_DETECTED"),
        ("Backyard", True, 1, "DETECTED"),
        ("Porch", True, 2, "DETECTED"),
        ("Garage", False, 0, "DETECTED"),
    ]
    assert read_alexa_current_state(_db(connection), "account", "camera_needs_attention") == (
        "The driveway camera needs light. The porch camera cannot see its view clearly. "
        "The garage camera is offline."
    )


def test_package_answer_uses_persisted_waiting_transition_and_location() -> None:
    """Package waiting speech uses the persisted transition time and active package camera."""
    connection = _VoiceStateConnection()
    connection.package_row = ("NOT_DETECTED", datetime(2026, 12, 13, 19, 15, tzinfo=UTC))
    connection.package_devices = [
        ("Front Door", True, datetime.now(UTC), "active", datetime.now(UTC))
    ]
    assert read_alexa_current_state(_db(connection), "account", "package_waiting") == (
        "Yes, a package has been waiting at the front door since 2:15 PM."
    )


def test_package_answer_does_not_infer_waiting_from_a_closed_sensor() -> None:
    """Only the persisted active Package Waiting state produces an affirmative answer."""
    connection = _VoiceStateConnection()
    connection.package_row = ("DETECTED", datetime(2026, 12, 13, 19, 15, tzinfo=UTC))
    connection.package_devices = [
        ("Front Door", False, datetime.now(UTC), "trialing", datetime.now(UTC))
    ]
    assert read_alexa_current_state(_db(connection), "account", "package_waiting") == (
        "No package is waiting."
    )


def test_package_answer_withholds_stale_or_uncovered_camera_state() -> None:
    """Package Waiting does not speak from stale or uncovered camera state."""
    connection = _VoiceStateConnection()
    connection.package_row = ("NOT_DETECTED", datetime.now(UTC))
    connection.package_devices = [
        ("Front Door", True, datetime.now(UTC), "lapsed", datetime.now(UTC))
    ]
    with pytest.raises(ValueError, match="stale or uncovered"):
        read_alexa_current_state(_db(connection), "account", "package_waiting")


@pytest.mark.parametrize(
    ("coverage_status", "confirmed_offset", "refreshed_offset"),
    [
        ("active", timedelta(0), timedelta(minutes=1)),
        ("active", -timedelta(hours=25), timedelta(0)),
    ],
)
def test_package_answer_rejects_future_or_stale_persisted_coverage(
    coverage_status: str, confirmed_offset: timedelta, refreshed_offset: timedelta
) -> None:
    """Package Waiting requires current covered camera state before it is spoken."""
    now = datetime.now(UTC)
    connection = _VoiceStateConnection()
    connection.package_row = ("NOT_DETECTED", now)
    connection.package_devices = [
        (
            "Front Door",
            True,
            now + confirmed_offset,
            coverage_status,
            now + refreshed_offset,
        )
    ]
    with pytest.raises(ValueError, match="stale or uncovered"):
        read_alexa_current_state(_db(connection), "account", "package_waiting")


def _envelope(intent: str) -> AlexaEnvelope:
    return AlexaEnvelope.model_validate(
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
                "requestId": "request-current-state",
                "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "intent": {"name": intent, "slots": {}},
            },
        }
    )


def _speech(result: dict[str, object]) -> str:
    response = cast(dict[str, object], result["response"])
    speech = cast(dict[str, object], response["outputSpeech"])
    return cast(str, speech["text"])


def _accept_signature(_body: bytes, _signature: str, _certificate_url: str) -> None:
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("intent", "question", "spoken"),
    [
        ("AllCamerasWatchingIntent", "all_cameras_watching", "All 3 cameras are watching."),
        (
            "CameraNeedsAttentionIntent",
            "camera_needs_attention",
            "No cameras need attention right now.",
        ),
        ("PackageWaitingIntent", "package_waiting", "No package is waiting."),
    ],
)
async def test_supported_voice_intents_speak_persisted_state_under_deadline(
    monkeypatch: pytest.MonkeyPatch, intent: str, question: str, spoken: str
) -> None:
    """The Voice answers scenario routes only its three supported topics to persisted state."""
    calls: list[tuple[str, tuple[object, ...]]] = []

    async def read_state(
        _settings: Settings, action: Callable[..., object], *arguments: object
    ) -> str:
        calls.append((action.__name__, arguments))
        return spoken

    monkeypatch.setattr(alexa_intents, "_database_action", read_state)
    result = await asyncio.wait_for(
        alexa_intents.dispatch_alexa_request(
            Settings(database_url="postgresql://unused", app_alembic_head="head"),
            _envelope(intent),
        ),
        timeout=8,
    )
    assert _speech(result) == spoken
    assert calls == [("read_alexa_current_state", ("alexa-user", question))]


@pytest.mark.asyncio
async def test_supported_voice_intent_fails_closed_when_current_state_exceeds_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Alexa route enforces its eight-second voice-answer deadline for state reads."""
    settings = Settings(
        database_url="postgresql://unused",
        app_alembic_head="head",
        alexa_skill_id="skill.test",
    )
    app = FastAPI()
    alexa_route.register_alexa_routes(app, settings, signature_verifier=_accept_signature)
    monkeypatch.setattr(alexa_route, "ALEXA_RESPONSE_TIMEOUT_SECONDS", 0.01)

    async def slow_state(*_args: object) -> str:
        await asyncio.sleep(1)
        return "All cameras are watching."

    monkeypatch.setattr(alexa_intents, "_database_action", slow_state)
    body: dict[str, object] = {
        "version": "1.0",
        "context": {
            "System": {
                "application": {"applicationId": "skill.test"},
                "user": {"userId": "alexa-user"},
            }
        },
        "request": {
            "type": "IntentRequest",
            "requestId": "deadline-current-state",
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "intent": {"name": "AllCamerasWatchingIntent", "slots": {}},
        },
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await client.post(
            "/alexa",
            content=json.dumps(body),
            headers={"Signature-256": "signed", "SignatureCertChainUrl": "verified"},
        )
    assert result.status_code == 200
    assert "could not complete that request" in result.json()["response"]["outputSpeech"]["text"]
