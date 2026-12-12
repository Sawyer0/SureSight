"""Real-Postgres coverage for passwordless sessions and verified phone challenges."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from time import sleep
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import Connection, connect
from pydantic import SecretStr
from services.api.routes import auth as auth_routes
from services.api.routes.auth import (
    COOKIE_NAME,
    WebSessionAuthenticationMiddleware,
    register_auth_routes,
)
from services.api.settings import Settings
from starlette.types import Message, Receive, Scope, Send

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


@pytest.fixture
def resident_membership(
    auth_client: tuple[TestClient, CaptureEmailCode, CaptureSmsCode, UUID, str],
) -> Iterator[tuple[UUID, UUID]]:
    """Create a circle-member membership carrying the independent resident flag."""
    _, _, _, user_id, _ = auth_client
    holder_user_id, home_id, holder_member_id, member_id = (uuid4() for _ in range(4))
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("INSERT INTO app.users (id) VALUES (%s)", (holder_user_id,))
        connection.execute(
            """INSERT INTO app.homes (id, holder_user_id, name, timezone, checkin_days,
                       checkin_time_local)
               VALUES (%s, %s, 'Resident identity test', 'UTC',
                       ARRAY[1,2,3,4,5,6,7], TIME '09:00')""",
            (home_id, holder_user_id),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role,
                   is_person_at_home, invite_status
               ) VALUES
                   (%s, %s, %s, 'holder', 'Holder', 'holder', FALSE, 'accepted'),
                   (%s, %s, %s, 'resident', 'Resident', 'circle_member', TRUE, 'accepted')""",
            (holder_member_id, home_id, holder_user_id, member_id, home_id, user_id),
        )
    yield home_id, member_id
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (holder_user_id,))


def test_email_code_is_hashed_limited_and_session_is_revocable(
    auth_client: tuple[TestClient, CaptureEmailCode, CaptureSmsCode, UUID, str],
    resident_membership: tuple[UUID, UUID],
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
    resident_home_id, resident_member_id = resident_membership
    assert session.json()["memberships"] == [
        {
            "home_id": str(resident_home_id),
            "member_id": str(resident_member_id),
            "role": "circle_member",
            "is_person_at_home": True,
        }
    ]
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


def test_invalid_cookie_does_not_authenticate(
    auth_client: tuple[TestClient, CaptureEmailCode, CaptureSmsCode, UUID, str],
) -> None:
    client, _, _, _, _ = auth_client
    client.cookies.set(COOKIE_NAME, "invalid-cookie")

    assert client.get("/auth/me").status_code == 401


def test_expired_cookie_does_not_authenticate(
    auth_client: tuple[TestClient, CaptureEmailCode, CaptureSmsCode, UUID, str],
) -> None:
    client, email_sender, _, user_id, email = auth_client
    assert email_sender.code is not None
    verified = client.post("/auth/verify", json={"email": email, "code": email_sender.code})
    assert verified.status_code == 200
    expired_at = datetime.now(UTC) - timedelta(seconds=1)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            "UPDATE app.web_sessions SET created_at = %s, expires_at = %s WHERE user_id = %s",
            (expired_at - timedelta(days=1), expired_at, user_id),
        )

    assert client.get("/auth/me").status_code == 401


@pytest.mark.asyncio
async def test_slow_cookie_database_lookup_does_not_block_other_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unrelated requests complete while cookie database verification is pending."""
    lookup_started = threading.Event()
    lookup_finished = threading.Event()

    def slow_lookup(*_args: object) -> UUID | None:
        lookup_started.set()
        sleep(0.75)
        lookup_finished.set()
        return None

    monkeypatch.setattr(auth_routes, "_authenticate_cookie_from_database", slow_lookup)

    async def downstream(scope: Scope, receive: Receive, send: Send) -> None:
        del scope, receive
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    middleware = WebSessionAuthenticationMiddleware(
        downstream, "unused-by-the-test", b"test-key-material-that-is-not-a-secret"
    )

    async def request(cookie: str | None) -> int:
        headers = [] if cookie is None else [(b"cookie", f"{COOKIE_NAME}={cookie}".encode())]
        scope = cast(
            Scope,
            {
                "type": "http",
                "method": "GET",
                "path": "/ping",
                "headers": headers,
                "query_string": b"",
                "server": ("testserver", 80),
                "client": ("testclient", 12345),
                "scheme": "http",
                "http_version": "1.1",
                "state": {},
            },
        )
        messages: list[Message] = []

        async def receive() -> Message:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: Message) -> None:
            messages.append(message)

        await middleware(scope, receive, send)
        return cast(int, messages[0]["status"])

    slow_request = asyncio.create_task(request("signed-cookie"))
    lookup_deadline = asyncio.get_running_loop().time() + 1
    while not lookup_started.is_set() and asyncio.get_running_loop().time() < lookup_deadline:
        await asyncio.sleep(0.01)
    assert lookup_started.is_set()
    fast_status = await asyncio.wait_for(request(None), timeout=0.5)
    assert fast_status == 200
    assert not lookup_finished.is_set()
    slow_request.cancel()
    await asyncio.gather(slow_request, return_exceptions=True)
    lookup_deadline = asyncio.get_running_loop().time() + 1
    while not lookup_finished.is_set() and asyncio.get_running_loop().time() < lookup_deadline:
        await asyncio.sleep(0.01)
    assert lookup_finished.is_set()
