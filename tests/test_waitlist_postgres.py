"""PostgreSQL integration tests for migration 046_waitlist_signups and waitlist routes."""

# openspec/changes/landing-waitlist/specs/landing-waitlist/spec.md

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import Connection, connect
from pydantic import SecretStr
from services.api.login_challenges import private_digest
from services.api.routes.waitlist import register_waitlist_routes
from services.api.settings import Settings
from services.api.waitlist_security import WaitlistCorsMiddleware

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.channels.delivery_types import ProviderReceipt


class CaptureWaitlistEmail:
    """Capture waitlist confirmation sends during Postgres integration tests."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    def send_waitlist_confirmation(
        self,
        email: str,
        unsubscribe_url: str,
        connection: Connection[tuple[object, ...]],
        daily_cap: int,
        usage_day: date | None = None,
    ) -> ProviderReceipt:
        assert connection.execute("SELECT 1").fetchone() == (1,)
        self.calls.append((email, unsubscribe_url, daily_cap))
        return ProviderReceipt("sent", provider_message_id="pg-test-msg")


def test_waitlist_postgres_end_to_end_and_turnstile_ordering(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    db_url = DatabaseSettings.load().database_url
    signing_key = suresight_test_keys.text("waitlist-pg-session")
    key_bytes = signing_key.encode("utf-8")
    settings = Settings(
        database_url=db_url,
        app_alembic_head="046_waitlist_signups",
        app_env="test",
        web_session_signing_key=SecretStr(signing_key),
        waitlist_origin="https://suresight.app",
        waitlist_trusted_proxies="10.0.0.0/8",
        waitlist_email_daily_cap=250,
        turnstile_secret_key=SecretStr("pg-turnstile-secret"),
    )
    email = f"waitlist-{uuid4()}@test.invalid"
    email_sender = CaptureWaitlistEmail()
    turnstile_allow = False

    def verifier(_token: str | None, _secret: str, _ip: str) -> bool:
        return turnstile_allow

    app = FastAPI()
    app.add_middleware(WaitlistCorsMiddleware, waitlist_origin=settings.waitlist_origin)
    register_waitlist_routes(app, settings, email_sender, verifier)
    client = TestClient(app)

    try:
        for _ in range(3):
            failed = client.post("/waitlist", json={"email": email, "turnstile_token": "bad-token"})
            assert failed.status_code == 400
            assert failed.json()["detail"]["code"] == "turnstile_failed"

        turnstile_allow = True
        joined = client.post(
            "/waitlist",
            json={
                "email": f"  {email.upper()} ",
                "turnstile_token": "good-token",
                "utm_source": "postgres-test",
                "referrer": "https://example.test/landing?ref=strip-me",
                "mascot_season": "holiday",
            },
        )
        assert joined.status_code == 202
        survey_token = joined.json()["survey_token"]
        assert isinstance(survey_token, str) and len(survey_token) >= 16
        assert len(email_sender.calls) == 1

        duplicate = client.post(
            "/waitlist",
            json={
                "email": email,
                "turnstile_token": "good-token",
                "utm_source": "should-not-overwrite",
            },
        )
        assert duplicate.status_code == 202
        assert len(email_sender.calls) == 1

        with connect(db_url) as conn:
            row = conn.execute(
                """SELECT id, email, utm_source, referrer, mascot_season
                   FROM app.waitlist_signups WHERE email = %s""",
                (email,),
            ).fetchone()
            assert row is not None and isinstance(row[0], UUID)
            assert row[1] == email
            assert row[2] == "postgres-test"
            assert row[3] == "https://example.test/landing"
            assert row[4] == "holiday"

        survey = client.patch(
            "/waitlist/survey",
            json={
                "survey_token": survey_token,
                "ring_camera_types": ["doorbell", "outdoor", "doorbell"],
                "uses_alexa": "yes",
                "top_priority": "camera_health",
            },
        )
        assert survey.status_code == 200
        assert survey.json() == {"status": "saved"}

        with connect(db_url) as conn:
            survey_row = conn.execute(
                """SELECT ring_camera_types, uses_alexa, top_priority
                   FROM app.waitlist_signups WHERE email = %s""",
                (email,),
            ).fetchone()
            assert survey_row == (["doorbell", "outdoor"], "yes", "camera_health")

        unsubscribe_token = email_sender.calls[0][1].split("token=", 1)[1]
        removed = client.post("/waitlist/unsubscribe", json={"token": unsubscribe_token})
        assert removed.status_code == 200
        assert removed.json() == {"status": "removed"}

        with connect(db_url) as conn:
            remaining = conn.execute(
                "SELECT 1 FROM app.waitlist_signups WHERE email = %s", (email,)
            ).fetchone()
            assert remaining is None
    finally:
        client.close()
        now = datetime.now(UTC)
        window_start = now.replace(minute=0, second=0, microsecond=0)
        with connect(db_url) as conn:
            conn.execute("DELETE FROM app.waitlist_signups WHERE email = %s", (email,))
            conn.execute(
                """DELETE FROM app.auth_rate_limits
                   WHERE subject_hash = %s AND window_started_at = %s""",
                (private_digest(key_bytes, email), window_start),
            )
            conn.execute(
                """DELETE FROM app.auth_rate_limits
                   WHERE scope = 'waitlist_ip' AND window_started_at = %s""",
                (window_start,),
            )


def test_email_daily_caps_constraint_stays_scoped_per_provider() -> None:
    db_url = DatabaseSettings.load().database_url
    test_day = date(2099, 12, 31)
    with connect(db_url, autocommit=False) as conn:
        conn.execute(
            """INSERT INTO app.email_provider_daily_caps (provider, usage_day, sent_count)
               VALUES ('resend_waitlist', %s, 250)""",
            (test_day,),
        )
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute(
                """INSERT INTO app.email_provider_daily_caps (provider, usage_day, sent_count)
                   VALUES ('resend', %s, 101)""",
                (test_day,),
            )
        conn.rollback()
