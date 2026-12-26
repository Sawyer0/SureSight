"""Deterministic API tests for public landing waitlist routes."""

# openspec/changes/landing-waitlist/specs/landing-waitlist/spec.md

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import Connection
from pydantic import SecretStr
from services.api.routes import waitlist as waitlist_routes
from services.api.routes.waitlist import register_waitlist_routes
from services.api.settings import Settings
from services.api.waitlist_security import (
    WaitlistCorsMiddleware,
    issue_noop_survey_token,
    waitlist_token_digest,
)

from suresight_core.channels.delivery_types import ProviderReceipt

_SIGNING_KEY = "s" * 40


class FakeCursor:
    """Minimal cursor returning a single row from in-memory waitlist state."""

    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class FakeTransaction:
    """No-op transaction context manager."""

    def __enter__(self) -> FakeTransaction:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class InMemoryWaitlistStore:
    """Minimal in-memory simulation of app.auth_rate_limits and app.waitlist_signups."""

    def __init__(self) -> None:
        self.rate_limits: dict[tuple[str, bytes, datetime], int] = {}
        self.rows_by_email: dict[str, dict[str, object]] = {}

    def connect(self, *_args: object, **_kwargs: object) -> FakeWaitlistConnection:
        return FakeWaitlistConnection(self)


class FakeWaitlistConnection:
    """Execute the exact SQL patterns used by services/api/routes/waitlist.py."""

    def __init__(self, store: InMemoryWaitlistStore) -> None:
        self._store = store

    def __enter__(self) -> FakeWaitlistConnection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def transaction(self) -> FakeTransaction:
        return FakeTransaction()

    def execute(self, query: str, params: tuple[object, ...]) -> FakeCursor:
        if "INSERT INTO app.auth_rate_limits" in query:
            scope = str(params[0])
            digest = bytes(params[1]) if isinstance(params[1], (bytes, bytearray)) else b""
            window = params[2]
            cap = int(params[3]) if isinstance(params[3], int) else 0
            assert isinstance(window, datetime)
            key = (scope, digest, window)
            current = self._store.rate_limits.get(key, 0)
            if current >= cap:
                return FakeCursor(None)
            self._store.rate_limits[key] = current + 1
            return FakeCursor((current + 1,))
        if "INSERT INTO app.waitlist_signups" in query:
            row_id, email, utm_source, utm_medium, utm_campaign, referrer = params[:6]
            mascot_season, survey_hash, survey_expires, unsubscribe_hash = params[6:10]
            created_at, updated_at = params[10:12]
            email_key = str(email)
            if email_key in self._store.rows_by_email:
                return FakeCursor(None)
            self._store.rows_by_email[email_key] = {
                "id": row_id,
                "email": email_key,
                "ring_camera_types": [],
                "uses_alexa": None,
                "top_priority": None,
                "utm_source": utm_source,
                "utm_medium": utm_medium,
                "utm_campaign": utm_campaign,
                "referrer": referrer,
                "mascot_season": mascot_season,
                "survey_token_hash": survey_hash,
                "survey_token_expires_at": survey_expires,
                "unsubscribe_token_hash": unsubscribe_hash,
                "created_at": created_at,
                "updated_at": updated_at,
            }
            assert isinstance(row_id, UUID)
            return FakeCursor((row_id,))
        if "UPDATE app.waitlist_signups" in query:
            camera_types, uses_alexa, top_priority, updated_at, survey_hash, now = params
            assert isinstance(now, datetime)
            for row in self._store.rows_by_email.values():
                expires_at = row["survey_token_expires_at"]
                if (
                    row["survey_token_hash"] == survey_hash
                    and isinstance(expires_at, datetime)
                    and expires_at > now
                ):
                    row["ring_camera_types"] = camera_types
                    row["uses_alexa"] = uses_alexa
                    row["top_priority"] = top_priority
                    row["updated_at"] = updated_at
                    return FakeCursor((row["id"],))
            return FakeCursor(None)
        if "DELETE FROM app.waitlist_signups" in query:
            (unsubscribe_hash,) = params
            to_delete = [
                email
                for email, row in self._store.rows_by_email.items()
                if row["unsubscribe_token_hash"] == unsubscribe_hash
            ]
            for email in to_delete:
                del self._store.rows_by_email[email]
            return FakeCursor(None)
        raise AssertionError(f"Unexpected waitlist query: {query}")


class CaptureWaitlistEmail:
    """Capture confirmation email calls without sending external mail."""

    def __init__(self, receipt: ProviderReceipt | None = None, fail: bool = False) -> None:
        self.calls: list[tuple[str, str, int, date | None]] = []
        self._receipt = receipt or ProviderReceipt("sent", provider_message_id="msg-1")
        self._fail = fail

    def send_waitlist_confirmation(
        self,
        email: str,
        unsubscribe_url: str,
        connection: Connection[tuple[object, ...]],
        daily_cap: int,
        usage_day: date | None = None,
    ) -> ProviderReceipt:
        self.calls.append((email, unsubscribe_url, daily_cap, usage_day))
        if self._fail:
            raise RuntimeError("synthetic resend outage")
        return self._receipt


def _build_client(
    monkeypatch: Any,
    store: InMemoryWaitlistStore,
    email_sender: CaptureWaitlistEmail | None = None,
    turnstile_secret: str | None = None,
    turnstile_ok: bool = True,
) -> tuple[TestClient, list[tuple[str | None, str, str]]]:
    monkeypatch.setattr(waitlist_routes, "connect", store.connect)
    settings = Settings(
        database_url="postgresql://example:example@127.0.0.1:5432/test_db",
        app_alembic_head="048_ring_activation_lease",
        app_env="test",
        web_session_signing_key=SecretStr(_SIGNING_KEY),
        waitlist_origin="https://suresight.app",
        waitlist_trusted_proxies="10.0.0.0/8",
        waitlist_email_daily_cap=250,
        turnstile_secret_key=SecretStr(turnstile_secret) if turnstile_secret else None,
    )
    turnstile_calls: list[tuple[str | None, str, str]] = []

    def fake_turnstile(token: str | None, secret: str, remote_ip: str) -> bool:
        turnstile_calls.append((token, secret, remote_ip))
        return turnstile_ok

    app = FastAPI()
    app.add_middleware(WaitlistCorsMiddleware, waitlist_origin=settings.waitlist_origin)
    register_waitlist_routes(app, settings, email_sender, fake_turnstile)
    return TestClient(app), turnstile_calls


def test_waitlist_join_survey_and_unsubscribe_happy_path(monkeypatch: Any) -> None:
    store = InMemoryWaitlistStore()
    email_sender = CaptureWaitlistEmail()
    client, turnstile_calls = _build_client(
        monkeypatch, store, email_sender, turnstile_secret="ts-secret"
    )

    joined = client.post(
        "/waitlist",
        json={
            "email": "  Neighbor@Example.COM ",
            "turnstile_token": "valid-token",
            "utm_source": "x" * 180,
            "utm_medium": " social ",
            "utm_campaign": "launch",
            "referrer": "https://news.example.com/posts/1?ref=secret#top",
            "mascot_season": "holiday",
        },
        headers={"Origin": "https://suresight.app"},
    )
    assert joined.status_code == 202
    assert joined.headers["access-control-allow-origin"] == "https://suresight.app"
    assert "access-control-allow-credentials" not in joined.headers
    payload = joined.json()
    assert payload["status"] == "joined"
    survey_token = payload["survey_token"]
    assert isinstance(survey_token, str) and len(survey_token) >= 16

    assert len(turnstile_calls) == 1
    assert len(email_sender.calls) == 1
    sent_email, unsubscribe_url, daily_cap, _ = email_sender.calls[0]
    assert sent_email == "neighbor@example.com"
    assert unsubscribe_url.startswith("https://suresight.app/unsubscribe.html?token=")
    assert daily_cap == 250

    stored = store.rows_by_email["neighbor@example.com"]
    assert stored["utm_source"] == "x" * 120
    assert stored["utm_medium"] == "social"
    assert stored["referrer"] == "https://news.example.com/posts/1"
    assert stored["mascot_season"] == "holiday"

    updated = client.patch(
        "/waitlist/survey",
        json={
            "survey_token": survey_token,
            "ring_camera_types": ["doorbell", "outdoor", "doorbell"],
            "uses_alexa": "yes",
            "top_priority": "camera_health",
        },
    )
    assert updated.status_code == 200
    assert updated.json() == {"status": "saved"}
    assert stored["ring_camera_types"] == ["doorbell", "outdoor"]
    assert stored["uses_alexa"] == "yes"
    assert stored["top_priority"] == "camera_health"

    unsubscribe_token = unsubscribe_url.split("token=", 1)[1]
    assert client.get(f"/waitlist/unsubscribe?token={unsubscribe_token}").status_code in {404, 405}
    removed = client.post("/waitlist/unsubscribe", json={"token": unsubscribe_token})
    assert removed.status_code == 200
    assert removed.json() == {"status": "removed"}
    assert store.rows_by_email == {}


def test_duplicate_and_honeypot_do_not_enumerate_or_overwrite(monkeypatch: Any) -> None:
    store = InMemoryWaitlistStore()
    email_sender = CaptureWaitlistEmail()
    client, turnstile_calls = _build_client(
        monkeypatch, store, email_sender, turnstile_secret="ts-secret"
    )

    first = client.post(
        "/waitlist",
        json={"email": "home@example.com", "turnstile_token": "tok", "utm_source": "first"},
    )
    assert first.status_code == 202
    assert len(email_sender.calls) == 1

    duplicate = client.post(
        "/waitlist",
        json={"email": "home@example.com", "turnstile_token": "tok", "utm_source": "second"},
    )
    assert duplicate.status_code == 202
    assert set(duplicate.json()) == {"status", "survey_token"}
    assert duplicate.json()["status"] == "joined"
    assert len(email_sender.calls) == 1
    assert store.rows_by_email["home@example.com"]["utm_source"] == "first"

    noop_survey = client.patch(
        "/waitlist/survey",
        json={"survey_token": duplicate.json()["survey_token"], "uses_alexa": "no"},
    )
    assert noop_survey.status_code == 200
    assert noop_survey.json() == {"status": "saved"}
    assert store.rows_by_email["home@example.com"]["uses_alexa"] is None

    bot = client.post(
        "/waitlist",
        json={"email": "bot@example.com", "honeypot": "spam-bot-value"},
    )
    assert bot.status_code == 202
    assert bot.json()["status"] == "joined"
    assert "bot@example.com" not in store.rows_by_email
    assert len(turnstile_calls) == 2
    assert len(email_sender.calls) == 1


def test_waitlist_rate_limits_turnstile_failure_and_email_failure(monkeypatch: Any) -> None:
    store = InMemoryWaitlistStore()
    failing_sender = CaptureWaitlistEmail(fail=True)
    client, _ = _build_client(
        monkeypatch, store, failing_sender, turnstile_secret="ts-secret", turnstile_ok=True
    )

    res = client.post("/waitlist", json={"email": "a@example.com", "turnstile_token": "ok"})
    assert res.status_code == 202
    assert "a@example.com" in store.rows_by_email

    for _ in range(3):
        repeated = client.post(
            "/waitlist", json={"email": "a@example.com", "turnstile_token": "ok"}
        )
        assert repeated.status_code == 202

    for idx in range(6):
        extra = client.post(
            "/waitlist", json={"email": f"user{idx}@example.com", "turnstile_token": "ok"}
        )
        assert extra.status_code == 202

    blocked = client.post("/waitlist", json={"email": "last@example.com", "turnstile_token": "ok"})
    assert blocked.status_code == 429

    fresh_store = InMemoryWaitlistStore()
    bad_ts_client, _ = _build_client(
        monkeypatch, fresh_store, turnstile_secret="ts-secret", turnstile_ok=False
    )
    rejected = bad_ts_client.post(
        "/waitlist", json={"email": "b@example.com", "turnstile_token": "bad"}
    )
    assert rejected.status_code == 400
    assert rejected.json()["detail"]["code"] == "turnstile_failed"
    assert fresh_store.rows_by_email == {}
    assert not any(scope == "waitlist_email" for scope, _, _ in fresh_store.rate_limits)


def test_waitlist_survey_token_validation_and_unsubscribe_400(monkeypatch: Any) -> None:
    store = InMemoryWaitlistStore()
    client, _ = _build_client(monkeypatch, store)
    key = _SIGNING_KEY.encode("utf-8")

    bad_survey = client.patch("/waitlist/survey", json={"survey_token": "x" * 24})
    assert bad_survey.status_code == 401

    expired_noop = issue_noop_survey_token(key, datetime.now(UTC) - timedelta(hours=25))
    expired_res = client.patch("/waitlist/survey", json={"survey_token": expired_noop})
    assert expired_res.status_code == 401

    expired_db_hash = waitlist_token_digest(key, "survey", "expired-real-survey-token-123456")
    store.rows_by_email["exp@example.com"] = {
        "id": UUID("00000000-0000-0000-0000-000000000001"),
        "email": "exp@example.com",
        "survey_token_hash": expired_db_hash,
        "survey_token_expires_at": datetime.now(UTC) - timedelta(minutes=5),
        "unsubscribe_token_hash": b"other",
    }
    expired_db_res = client.patch(
        "/waitlist/survey", json={"survey_token": "expired-real-survey-token-123456"}
    )
    assert expired_db_res.status_code == 401

    assert client.post("/waitlist/unsubscribe", json={}).status_code == 400
    assert client.post("/waitlist/unsubscribe", json={"token": "short"}).status_code == 400
    extra_res = client.post("/waitlist/unsubscribe", json={"token": "x" * 24, "extra": 1})
    assert extra_res.status_code == 400
    unknown_res = client.post("/waitlist/unsubscribe", json={"token": "unknown-token-value-1234"})
    assert unknown_res.status_code == 200
