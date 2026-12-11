"""Real-Postgres coverage for passwordless sessions and verified phone challenges."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import Connection, connect
from pydantic import SecretStr
from services.api.routes.auth import COOKIE_NAME, register_auth_routes
from services.api.settings import Settings

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys


class CaptureEmailCode:
    """Capture generated email codes only inside a test process."""

    def __init__(self) -> None:
        self.code: str | None = None

    def send_code(
        self, email: str, code: str, connection: Connection[tuple[object, ...]]
    ) -> object:
        assert email.endswith("@test.invalid")
        self.code = code
        return type("Receipt", (), {"state": "sent"})()


class CaptureSmsCode:
    """Capture generated phone codes only inside a test process."""

    def __init__(self) -> None:
        self.code: str | None = None

    def send_challenge_code(self, phone_e164: str, code: str) -> object:
        assert phone_e164.startswith("+")
        self.code = code
        return type("Receipt", (), {"state": "sent"})()


@pytest.fixture
def auth_client(
    suresight_test_keys: SureSightTestKeys,
) -> Iterator[tuple[TestClient, CaptureEmailCode, CaptureSmsCode, UUID, str]]:
    email_sender, sms_sender = CaptureEmailCode(), CaptureSmsCode()
    settings = Settings(
        database_url=DatabaseSettings.load().database_url,
        app_alembic_head="test-head",
        web_session_signing_key=SecretStr(suresight_test_keys.text("api-auth-session")),
    )
    app = FastAPI()
    register_auth_routes(app, settings, email_sender, sms_sender)
    client = TestClient(app, base_url="https://testserver")
    email = f"{uuid4()}@test.invalid"
    requested = client.post("/auth/login", json={"email": email})
    assert requested.status_code == 202
    assert email_sender.code is not None
    with connect(settings.database_url) as conn:
        user_row = conn.execute("SELECT id FROM app.users WHERE email = %s", (email,)).fetchone()
    assert user_row is not None and isinstance(user_row[0], UUID)
    user_id = user_row[0]
    yield client, email_sender, sms_sender, user_id, email
    client.close()
    with connect(settings.database_url) as conn:
        conn.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def test_email_code_is_hashed_limited_and_session_is_revocable(
    auth_client: tuple[TestClient, CaptureEmailCode, CaptureSmsCode, UUID, str],
) -> None:
    client, email_sender, _, user_id, email = auth_client
    assert email_sender.code is not None
    with connect(DatabaseSettings.load().database_url) as conn:
        stored = conn.execute(
            "SELECT code_hash, attempt_count FROM app.email_login_codes WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    assert stored is not None and stored[0] != email_sender.code.encode("ascii")
    assert stored[1] == 0

    invalid = client.post(
        "/auth/verify",
        json={"email": email, "code": _wrong_code(email_sender.code)},
    )
    assert invalid.status_code == 400
    with connect(DatabaseSettings.load().database_url) as conn:
        attempts = conn.execute(
            "SELECT attempt_count FROM app.email_login_codes WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    assert attempts == (1,)

    verified = client.post(
        "/auth/verify",
        json={"email": email, "code": email_sender.code},
    )
    assert verified.status_code == 200
    cookie = client.cookies.get(COOKIE_NAME)
    assert cookie is not None
    session = client.get("/auth/me")
    assert session.status_code == 200
    assert session.json()["user_id"] == str(user_id)
    assert session.json()["phone_verified_at"] is None
    assert client.post("/auth/logout").status_code == 204
    assert client.get("/auth/me").status_code == 401
    with connect(DatabaseSettings.load().database_url) as conn:
        revoked = conn.execute(
            "SELECT revoked_at IS NOT NULL FROM app.web_sessions WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    assert revoked == (True,)


def test_phone_challenge_requires_correct_single_use_code(
    auth_client: tuple[TestClient, CaptureEmailCode, CaptureSmsCode, UUID, str],
) -> None:
    client, email_sender, sms_sender, user_id, email = auth_client
    assert email_sender.code is not None
    sign_in = client.post(
        "/auth/verify",
        json={"email": email, "code": email_sender.code},
    )
    assert sign_in.status_code == 200
    requested = client.post("/auth/phone-challenge", json={"phone_e164": "+12025550139"})
    assert requested.status_code == 202 and sms_sender.code is not None
    invalid = client.post("/auth/phone-verify", json={"code": _wrong_code(sms_sender.code)})
    assert invalid.status_code == 400
    with connect(DatabaseSettings.load().database_url) as conn:
        attempt_row = conn.execute(
            """SELECT attempt_count, state FROM app.phone_verification_challenges
               WHERE user_id = %s ORDER BY created_at DESC LIMIT 1""",
            (user_id,),
        ).fetchone()
    assert attempt_row == (1, "pending")
    verified = client.post("/auth/phone-verify", json={"code": sms_sender.code})
    assert verified.status_code == 200
    with connect(DatabaseSettings.load().database_url) as conn:
        result = conn.execute(
            "SELECT phone_e164, phone_verified_at IS NOT NULL FROM app.users WHERE id = %s",
            (user_id,),
        ).fetchone()
    assert result == ("+12025550139", True)
    assert client.post("/auth/phone-verify", json={"code": sms_sender.code}).status_code == 400


def _wrong_code(code: str | None) -> str:
    """Choose a deterministic six-digit value that differs from the captured test code."""
    return "000000" if code != "000000" else "000001"
