"""Real-Postgres tests for Ring's unclaimed-token and account-link flow."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Literal, cast
from unittest.mock import patch
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from httpx2 import Response as ClientResponse
from psycopg import connect
from pydantic import BaseModel, SecretStr
from services.api.login_challenges import private_digest
from services.api.main import create_app
from services.api.routes.ring_oauth import RingOAuthRoutes
from services.api.routes.ring_oauth_contract import LinkRequest, validate_link_request
from services.api.settings import Settings as ApiSettings
from services.api.web_sessions import SESSION_COOKIE_NAME, create_session
from services.worker.ring_token_expiry import sweep_expired_ring_tokens
from services.worker.settings import Settings as WorkerSettings
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from database_settings import DatabaseSettings
from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.ring.client import RingClient
from suresight_core.ring.crypto import TokenKeyring, encrypt_token
from suresight_core.ring.integration_completion import (
    process_ring_integration_completion,
)
from suresight_core.ring.oauth import expected_ring_nonce, ring_account_hash
from suresight_core.ring.settings import RingSettings

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)

_ACCOUNT_ID = "ring-account-integration-test"
_CAMERA_ID = "ring-camera-integration-test"
_UNCOVERED_CAMERA_ID = "ring-camera-uncovered-integration-test"
_LOCATION_ID = "ring-location-integration-test"


class LinkResponse(BaseModel):
    """Typed response returned after Ring linking completes."""

    status: Literal["active"]
    link_id: str
    camera_ids: list[str]
    integration_status: Literal["completed", "pending"]


class RingServerState:
    """Keep synthetic Ring responses and observed integration methods."""

    def __init__(self) -> None:
        self.integration_methods: list[str] = []
        self.request_order: list[str] = []
        self.oauth_exchange_requests = 0
        self.profile_requests = 0
        self.integration_bodies: list[object] = []
        self.device_inventory_requests = 0
        self.empty_device_responses_remaining = 0
        self.integration_post_status = 200
        self.expired_code = False
        self.user_error_status: int | None = None
        self.user_email: str | None = None
        self.fail_camera_configuration = False
        self.integration_persistence_checks: list[bool] = []
        self.patch_failures_remaining = 0
        self.link_persisted: Callable[[], bool] | None = None
        self.lock = threading.Lock()

    def post(self, path: str, body: bytes) -> tuple[int, object]:
        """Return a scripted response for one OAuth or app-integration POST."""
        if path == "/oauth/token":
            self.oauth_exchange_requests += 1
            form = parse_qs(body.decode("ascii"))
            if self.expired_code or form.get("code") == ["expired-code"]:
                return 400, {"error": "invalid_grant"}
            return 200, cast(
                object,
                {
                    "access_token": "synthetic-access-token",
                    "refresh_token": "synthetic-refresh-token",
                    "expires_in": 3600,
                },
            )
        if path == "/v1/accounts/me/app-integrations":
            with self.lock:
                self.request_order.append("POST app-integrations")
                self.integration_methods.append("POST")
                self.integration_bodies.append(json.loads(body))
                if self.link_persisted is not None:
                    self.integration_persistence_checks.append(self.link_persisted())
            return self.integration_post_status, {
                "data": {"type": "app-integrations", "id": "integration"}
            }
        return 404, {"error": "not_found"}

    def get(self, path: str) -> tuple[int, object]:
        """Return a scripted JSON:API response for one account or camera path."""
        if path == "/v1/users/me":
            self.profile_requests += 1
            if self.user_error_status is not None:
                return self.user_error_status, {"error": "Ring account unavailable"}
            attributes = {"email": self.user_email} if self.user_email is not None else {}
            return 200, {"data": {"type": "users", "id": _ACCOUNT_ID, "attributes": attributes}}
        if path.startswith("/v1/devices?include="):
            self.device_inventory_requests += 1
            self.request_order.append("GET devices")
            if self.empty_device_responses_remaining > 0:
                self.empty_device_responses_remaining -= 1
                return 200, {"data": []}
            return 200, cast(
                object,
                {
                    "data": [
                        {
                            "type": "devices",
                            "id": _CAMERA_ID,
                            "attributes": {"name": "Entry camera"},
                            "relationships": {
                                "location": {"data": {"type": "locations", "id": _LOCATION_ID}},
                                "capabilities": {
                                    "data": {
                                        "type": "device-capabilities",
                                        "id": "camera-capabilities",
                                    }
                                },
                            },
                        },
                        {
                            "type": "devices",
                            "id": _UNCOVERED_CAMERA_ID,
                            "attributes": {"name": "Side camera"},
                            "relationships": {
                                "location": {"data": {"type": "locations", "id": _LOCATION_ID}},
                                "capabilities": {
                                    "data": {
                                        "type": "device-capabilities",
                                        "id": "uncovered-camera-capabilities",
                                    }
                                },
                            },
                        },
                    ],
                    "included": [
                        {
                            "type": "device-capabilities",
                            "id": "camera-capabilities",
                            "attributes": {"video": {"max_resolution": 1080, "codecs": ["AVC"]}},
                        },
                        {
                            "type": "device-capabilities",
                            "id": "uncovered-camera-capabilities",
                            "attributes": {"video": {"max_resolution": 1080, "codecs": ["AVC"]}},
                        },
                    ],
                },
            )
        if path == "/v1/accounts/me/subscriptions":
            return 200, cast(
                object,
                {
                    "data": [
                        {
                            "type": "subscriptions",
                            "id": "camera-subscription",
                            "attributes": {
                                "sub_type": "paid",
                                "status": "active",
                                "plan_id": "plan",
                            },
                            "relationships": {
                                "devices": {"data": [{"type": "devices", "id": _CAMERA_ID}]},
                                "locations": {"data": []},
                            },
                        }
                    ]
                },
            )
        if path in {
            f"/v1/devices/{_CAMERA_ID}/status",
            f"/v1/devices/{_UNCOVERED_CAMERA_ID}/status",
        }:
            return 200, {
                "data": {
                    "type": "device-status",
                    "attributes": {"online": True, "power_source": "wired"},
                }
            }
        if path in {
            f"/v1/devices/{_CAMERA_ID}/configurations",
            f"/v1/devices/{_UNCOVERED_CAMERA_ID}/configurations",
        }:
            if self.fail_camera_configuration:
                return 200, {"data": {"type": "device-configurations", "attributes": []}}
            return 200, {
                "data": {
                    "type": "device-configurations",
                    "attributes": {"e2e_encryption": {"enabled": False}},
                }
            }
        return 404, {"error": "not_found"}


@pytest.fixture
def ring_server() -> Iterator[tuple[str, str, RingServerState]]:
    """Run OAuth and partner API mock endpoints on a loopback server."""
    state = RingServerState()

    class RingHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            size = int(self.headers.get("Content-Length", "0"))
            status, payload = state.post(self.path, self.rfile.read(size))
            self._send(status, payload)

        def do_PATCH(self) -> None:
            with state.lock:
                state.integration_methods.append("PATCH")
                if state.link_persisted is not None:
                    state.integration_persistence_checks.append(state.link_persisted())
                should_fail = state.patch_failures_remaining > 0
                if should_fail:
                    state.patch_failures_remaining -= 1
            status = 503 if should_fail else 200
            self._send(
                status,
                {"error": "temporary failure"}
                if should_fail
                else {"data": {"type": "app-integrations", "id": "integration"}},
            )

        def do_GET(self) -> None:
            status, payload = state.get(self.path)
            self._send(status, payload)

        def _send(self, status: int, payload: object) -> None:
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: object) -> None:
            """Suppress request details from stdlib logging."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), RingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    yield base_url, f"{base_url}/oauth/token", state
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def ring_identity() -> Iterator[tuple[UUID, UUID, UUID]]:
    """Create a holder and home for the authenticated Ring link request."""
    database_url = DatabaseSettings.load().database_url
    user_id, home_id, member_id = uuid4(), uuid4(), uuid4()
    with connect(database_url) as connection:
        connection.execute(
            """DELETE FROM app.homes
               WHERE name = 'Other Ring location home'
                 AND holder_user_id IN (
                     SELECT id FROM app.users WHERE email LIKE 'ring-%@example.invalid'
                 )"""
        )
        connection.execute(
            """DELETE FROM app.homes
               WHERE name = 'Ring integration home'
                 AND holder_user_id IN (
                     SELECT id FROM app.users WHERE email LIKE 'ring-%@example.invalid'
                 )"""
        )
        connection.execute("DELETE FROM app.users WHERE email LIKE 'ring-%@example.invalid'")
        connection.execute(
            "DELETE FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s", (_ACCOUNT_ID,)
        )
        connection.execute(
            "INSERT INTO app.users (id, email, display_name) VALUES (%s, %s, %s)",
            (user_id, f"ring-{user_id}@example.invalid", "Ring integration holder"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, user_id, "Ring integration home"),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role, invite_status
               ) VALUES (%s, %s, %s, %s, 'Ring integration holder', 'holder', 'accepted')""",
            (member_id, home_id, user_id, f"m-{member_id}"),
        )
    yield user_id, home_id, uuid4()
    with connect(database_url) as connection:
        connection.execute(
            "DELETE FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s", (_ACCOUNT_ID,)
        )
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _test_settings(
    suresight_test_keys: SureSightTestKeys, token_endpoint: str, api_base_url: str
) -> RingSettings:
    """Build Ring configuration with synthetic credentials and loopback URLs."""
    return RingSettings(
        oauth_client_id=SecretStr("synthetic-client-id"),
        oauth_client_secret=SecretStr("synthetic-client-secret"),
        appstore_hmac_key=suresight_test_keys.secret("ring-appstore-hmac"),
        webhook_signing_key=suresight_test_keys.secret("ring-webhook-signing"),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(suresight_test_keys.base64("ring-token-encryption"))},
        current_key_version=1,
        token_endpoint_url=token_endpoint,
        api_base_url=api_base_url,
    )


def _api_client(
    database_url: str,
    ring_settings: RingSettings,
    user_id: UUID,
    *,
    web_session_signing_key: SecretStr | None = None,
    raise_server_exceptions: bool = True,
    client_host: str = "testclient",
) -> TestClient:
    """Create an app with only the test's verified session identity injected."""
    app = create_app(
        ApiSettings(
            database_url=database_url,
            app_alembic_head="048_ring_activation_lease",
            web_session_signing_key=web_session_signing_key,
        ),
        ring_settings=ring_settings,
    )

    @app.middleware("http")
    async def verified_test_session(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        request.state.user_id = user_id
        return await call_next(request)

    return TestClient(
        app,
        raise_server_exceptions=raise_server_exceptions,
        client=(client_host, 12345),
    )


def _passwordless_session(
    client: TestClient,
    settings: RingSettings,
    *,
    time_ms: int | None = None,
    nonce: str | None = None,
) -> ClientResponse:
    """Submit the fresh Ring nonce used to establish an account session."""
    timestamp = time_ms or int(datetime.now(UTC).timestamp() * 1000)
    signed_nonce = nonce or expected_ring_nonce(
        timestamp, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
    )
    response = client.post(
        "/ring/passwordless-session", json={"time": timestamp, "nonce": signed_nonce}
    )
    return response


@pytest.fixture
def new_ring_user_email() -> Iterator[str]:
    """Return a unique Ring profile email and remove its rows after the test."""
    database_url = DatabaseSettings.load().database_url
    email = f"ring-passwordless-{uuid4()}@example.invalid"
    yield email
    with connect(database_url) as connection:
        connection.execute(
            """DELETE FROM app.homes
               WHERE holder_user_id = (SELECT id FROM app.users WHERE email = %s)""",
            (email,),
        )
        connection.execute("DELETE FROM app.users WHERE email = %s", (email,))


def test_passwordless_session_rejects_invalid_nonce_before_ring_identity_lookup(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    new_ring_user_email: str,
) -> None:
    """OpenSpec ring-passwordless-linking: invalid nonce never fetches Ring identity."""
    api_base_url, token_endpoint, state = ring_server
    state.user_email = new_ring_user_email
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    session_key = suresight_test_keys.secret("web-session-signing")
    with _api_client(
        database_url, settings, user_id, web_session_signing_key=session_key
    ) as client:
        _exchange(client)
        profile_requests_after_exchange = state.profile_requests
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        response = _passwordless_session(client, settings, time_ms=now_ms, nonce="A" * 43)

    assert response.status_code == 400
    assert state.profile_requests == profile_requests_after_exchange
    assert "set-cookie" not in response.headers
    with connect(database_url) as connection:
        assert (
            connection.execute(
                "SELECT id FROM app.users WHERE email = %s", (new_ring_user_email,)
            ).fetchone()
            is None
        )


def test_passwordless_session_rejects_ring_profile_without_email(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    new_ring_user_email: str,
) -> None:
    """OpenSpec ring-passwordless-linking: browser identity is never used as fallback."""
    api_base_url, token_endpoint, state = ring_server
    state.user_email = None
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    session_key = suresight_test_keys.secret("web-session-signing")
    with _api_client(
        database_url, settings, user_id, web_session_signing_key=session_key
    ) as client:
        _exchange(client)
        profile_requests_after_exchange = state.profile_requests
        response = _passwordless_session(client, settings)

    assert response.status_code == 422
    assert state.profile_requests == profile_requests_after_exchange + 1
    assert "set-cookie" not in response.headers
    with connect(database_url) as connection:
        assert (
            connection.execute(
                "SELECT id FROM app.users WHERE email = %s", (new_ring_user_email,)
            ).fetchone()
            is None
        )


def test_passwordless_session_rejects_invalid_ring_profile_email(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    new_ring_user_email: str,
) -> None:
    """OpenSpec ring-passwordless-linking: malformed Ring email cannot create a session."""
    api_base_url, token_endpoint, state = ring_server
    state.user_email = "invalid-ring-email"
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    session_key = suresight_test_keys.secret("web-session-signing")
    with _api_client(
        database_url, settings, user_id, web_session_signing_key=session_key
    ) as client:
        _exchange(client)
        profile_requests_after_exchange = state.profile_requests
        response = _passwordless_session(client, settings)

    assert response.status_code == 422
    assert state.profile_requests == profile_requests_after_exchange + 1
    assert "set-cookie" not in response.headers
    with connect(database_url) as connection:
        assert (
            connection.execute(
                "SELECT id FROM app.users WHERE email = %s", (new_ring_user_email,)
            ).fetchone()
            is None
        )


def test_passwordless_session_rejects_expired_nonce_before_ring_identity_lookup(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec ring-passwordless-linking: expired nonce never fetches Ring identity."""
    api_base_url, token_endpoint, state = ring_server
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    session_key = suresight_test_keys.secret("web-session-signing")
    with _api_client(
        database_url, settings, user_id, web_session_signing_key=session_key
    ) as client:
        _exchange(client)
        profile_requests_after_exchange = state.profile_requests
        expired_time = int(datetime.now(UTC).timestamp() * 1000) - 600_001
        response = _passwordless_session(client, settings, time_ms=expired_time)

    assert response.status_code == 400
    assert state.profile_requests == profile_requests_after_exchange
    assert "set-cookie" not in response.headers


def test_passwordless_session_applies_ip_limit_before_nonce_lookup(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec ring-passwordless-linking: the IP cap runs before staged-token scans."""
    api_base_url, token_endpoint, state = ring_server
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    signing_key = suresight_test_keys.secret("web-session-signing").get_secret_value().encode()
    source_host = "198.51.100.44"
    now = datetime.now(UTC)
    with connect(database_url) as connection:
        connection.execute(
            """INSERT INTO app.auth_rate_limits
               (scope, subject_hash, window_started_at, request_count)
               VALUES ('ring_ip', %s, %s, 20)""",
            (
                private_digest(signing_key, source_host),
                now.replace(minute=0, second=0, microsecond=0),
            ),
        )
        connection.execute(
            """INSERT INTO app.auth_rate_limits
               (scope, subject_hash, window_started_at, request_count)
               VALUES ('ring_ip', %s, %s, 1)""",
            (
                private_digest(signing_key, source_host),
                now.replace(minute=0, second=0, microsecond=0) - timedelta(days=2),
            ),
        )
    with _api_client(
        database_url,
        settings,
        user_id,
        web_session_signing_key=suresight_test_keys.secret("web-session-signing"),
        client_host=source_host,
    ) as client:
        _exchange(client)
        profile_requests_after_exchange = state.profile_requests
        response = _passwordless_session(
            client, settings, time_ms=int(now.timestamp() * 1000), nonce="A" * 43
        )

    assert response.status_code == 429
    assert state.profile_requests == profile_requests_after_exchange
    with connect(database_url) as connection:
        assert connection.execute(
            """SELECT request_count FROM app.auth_rate_limits
               WHERE scope = 'ring_ip' AND subject_hash = %s AND window_started_at = %s""",
            (
                private_digest(signing_key, source_host),
                now.replace(minute=0, second=0, microsecond=0) - timedelta(days=2),
            ),
        ).fetchone() == (1,)


def test_email_sign_in_ip_limit_does_not_block_ring_passwordless_session(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    new_ring_user_email: str,
) -> None:
    """OpenSpec ring-passwordless-linking: Ring and email IP buckets are independent."""
    api_base_url, token_endpoint, state = ring_server
    state.user_email = new_ring_user_email
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    signing_key = suresight_test_keys.secret("web-session-signing").get_secret_value().encode()
    source_host = "198.51.100.45"
    now = datetime.now(UTC)
    with connect(database_url) as connection:
        connection.execute(
            """INSERT INTO app.auth_rate_limits
               (scope, subject_hash, window_started_at, request_count)
               VALUES ('ip', %s, %s, 20)""",
            (
                private_digest(signing_key, source_host),
                now.replace(minute=0, second=0, microsecond=0),
            ),
        )
    with _api_client(
        database_url,
        settings,
        user_id,
        web_session_signing_key=suresight_test_keys.secret("web-session-signing"),
        client_host=source_host,
    ) as client:
        _exchange(client)
        response = _passwordless_session(client, settings)

    assert response.status_code == 200, response.text
    assert response.cookies.get(SESSION_COOKIE_NAME)


def test_passwordless_session_applies_nonce_limit_before_ring_lookup(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    new_ring_user_email: str,
) -> None:
    """OpenSpec ring-passwordless-linking: matched nonce caps Ring profile requests."""
    api_base_url, token_endpoint, state = ring_server
    state.user_email = new_ring_user_email
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    signing_key = suresight_test_keys.secret("web-session-signing").get_secret_value().encode()
    now = datetime.now(UTC)
    time_ms = int(now.timestamp() * 1000)
    nonce = expected_ring_nonce(time_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value())
    with _api_client(
        database_url,
        settings,
        user_id,
        web_session_signing_key=suresight_test_keys.secret("web-session-signing"),
    ) as client:
        _exchange(client)
        profile_requests_after_exchange = state.profile_requests
        with connect(database_url) as connection:
            connection.execute(
                """INSERT INTO app.auth_rate_limits
                   (scope, subject_hash, window_started_at, request_count)
                   VALUES ('ring_nonce', %s, %s, 5)""",
                (
                    private_digest(signing_key, f"{time_ms}:{nonce}"),
                    now.replace(minute=0, second=0, microsecond=0),
                ),
            )
        response = _passwordless_session(client, settings, time_ms=time_ms, nonce=nonce)

    assert response.status_code == 429
    assert state.profile_requests == profile_requests_after_exchange


def test_passwordless_session_creates_ring_home_and_issues_reusable_session(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    new_ring_user_email: str,
) -> None:
    """OpenSpec ring-passwordless-linking: first Ring return creates one holder home."""
    api_base_url, token_endpoint, state = ring_server
    state.user_email = new_ring_user_email
    middleware_user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    session_key = suresight_test_keys.secret("web-session-signing")
    with _api_client(
        database_url, settings, middleware_user_id, web_session_signing_key=session_key
    ) as client:
        _exchange(client)
        first = _passwordless_session(client, settings)
        second = _passwordless_session(client, settings)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    first_body = cast(dict[str, object], first.json())
    second_body = cast(dict[str, object], second.json())
    assert first_body == second_body
    assert isinstance(first_body.get("user_id"), str)
    assert first.cookies.get("suresight_session")
    assert second.cookies.get("suresight_session")
    assert "HttpOnly" in first.headers["set-cookie"]
    assert "Secure" in first.headers["set-cookie"]
    with connect(database_url) as connection:
        user_id = UUID(str(first_body["user_id"]))
        homes = connection.execute(
            "SELECT id, name FROM app.homes WHERE holder_user_id = %s", (user_id,)
        ).fetchall()
        memberships = connection.execute(
            """SELECT role, invite_status FROM app.members
               WHERE user_id = %s AND home_id = %s""",
            (user_id, homes[0][0]),
        ).fetchall()
        sessions = connection.execute(
            "SELECT count(*) FROM app.web_sessions WHERE user_id = %s", (user_id,)
        ).fetchone()
    assert len(homes) == 1
    assert homes[0][1] == "Ring Home"
    assert memberships == [("holder", "accepted")]
    assert sessions == (2,)


def test_passwordless_session_reuses_existing_ring_account_and_home(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec ring-passwordless-linking: returning Ring users keep their home."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    with connect(database_url) as connection:
        email_row = connection.execute(
            "SELECT email FROM app.users WHERE id = %s", (user_id,)
        ).fetchone()
        home_count_row = connection.execute(
            "SELECT count(*) FROM app.homes WHERE holder_user_id = %s", (user_id,)
        ).fetchone()
    if email_row is None or home_count_row is None or not isinstance(email_row[0], str):
        raise AssertionError("Ring identity fixture is incomplete")
    state.user_email = email_row[0]
    original_home_count = home_count_row[0]
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    session_key = suresight_test_keys.secret("web-session-signing")
    with _api_client(
        database_url, settings, user_id, web_session_signing_key=session_key
    ) as client:
        _exchange(client)
        response = _passwordless_session(client, settings)

    assert response.status_code == 200, response.text
    assert response.json() == {"user_id": str(user_id)}
    assert response.cookies.get("suresight_session")
    with connect(database_url) as connection:
        assert connection.execute(
            "SELECT count(*) FROM app.homes WHERE holder_user_id = %s", (user_id,)
        ).fetchone() == (original_home_count,)
        assert connection.execute(
            "SELECT id FROM app.homes WHERE holder_user_id = %s", (user_id,)
        ).fetchone() == (home_id,)


def test_passwordless_session_revokes_the_replaced_browser_session(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    new_ring_user_email: str,
) -> None:
    """OpenSpec ring-passwordless-linking: Ring sign-in rotates the existing cookie."""
    api_base_url, token_endpoint, state = ring_server
    state.user_email = new_ring_user_email
    previous_user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    session_key = suresight_test_keys.secret("web-session-signing").get_secret_value().encode()
    with connect(database_url) as connection:
        previous_session_id, previous_cookie, _ = create_session(
            connection, previous_user_id, session_key, datetime.now(UTC)
        )
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    with _api_client(
        database_url,
        settings,
        previous_user_id,
        web_session_signing_key=suresight_test_keys.secret("web-session-signing"),
    ) as client:
        client.cookies.set(SESSION_COOKIE_NAME, previous_cookie)
        _exchange(client)
        response = _passwordless_session(client, settings)

    assert response.status_code == 200, response.text
    assert response.json()["user_id"] != str(previous_user_id)
    with connect(database_url) as connection:
        assert connection.execute(
            "SELECT revoked_at IS NOT NULL FROM app.web_sessions WHERE id = %s",
            (previous_session_id,),
        ).fetchone() == (True,)


def _exchange(client: TestClient, code: str = "valid-code") -> None:
    """Submit Ring's form-encoded authorization code to the direct API route."""
    response = client.post(
        "/ring/token-exchange", data={"code": code, "client_id": "synthetic-client-id"}
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "received"}


def _claim_link(
    client: TestClient, settings: RingSettings, home_id: UUID
) -> tuple[int, str, object]:
    """Submit one fresh signed Ring nonce for an explicitly mapped camera."""
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    nonce = expected_ring_nonce(now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value())
    response = client.post(
        "/link",
        json={
            "time": now_ms,
            "nonce": nonce,
            "home_id": str(home_id),
            "camera_device_ids": [_CAMERA_ID],
        },
    )
    return response.status_code, response.text, response.json()


def _link_and_camera_are_persisted(database_url: str, home_id: UUID) -> bool:
    """Check both local records before the mocked Ring integration is completed."""
    with connect(database_url) as connection:
        link = connection.execute(
            "SELECT status FROM app.ring_links WHERE home_id = %s", (home_id,)
        ).fetchone()
        camera = connection.execute(
            "SELECT 1 FROM app.devices WHERE home_id = %s", (home_id,)
        ).fetchone()
    return link == ("active",) and camera is not None


def test_ring_token_exchange_and_authenticated_link_complete_integration(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """Stage encrypted credentials, verify nonce, complete integration, and sync camera."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    state.link_persisted = lambda: _link_and_camera_are_persisted(database_url, home_id)
    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        response_status, response_text, response_body = _claim_link(client, settings, home_id)

    assert response_status == 200, response_text
    result = LinkResponse.model_validate(response_body)
    assert result.status == "active"
    assert result.camera_ids
    assert result.integration_status == "completed"
    assert state.integration_methods == ["POST", "PATCH"]
    assert state.integration_persistence_checks == [False, True]
    assert len(state.integration_bodies) == 1
    posted_body = cast(dict[str, object], state.integration_bodies[0])
    assert posted_body["account_identifier"] == "r***@example.invalid"
    assert isinstance(posted_body["nonce"], str)
    assert state.device_inventory_requests == 1
    assert state.request_order.index("POST app-integrations") < state.request_order.index(
        "GET devices"
    )
    with connect(database_url) as connection:
        staged = connection.execute(
            """
            SELECT account_id_hash, claimed_at FROM app.unclaimed_ring_tokens
            WHERE ring_account_id = %s
            """,
            (_ACCOUNT_ID,),
        ).fetchone()
        link = connection.execute(
            """
            SELECT ring_account_id, ring_location_id, status FROM app.ring_links
            WHERE home_id = %s
            """,
            (home_id,),
        ).fetchone()
        camera = connection.execute(
            "SELECT ring_device_id, power_source FROM app.devices WHERE home_id = %s",
            (home_id,),
        ).fetchone()
    assert staged is not None
    assert staged[0] == ring_account_hash(_ACCOUNT_ID)
    assert staged[1] is not None
    assert link == (_ACCOUNT_ID, _LOCATION_ID, "active")
    assert camera == (_CAMERA_ID, "wired")


def test_ring_candidates_does_not_assume_409_means_activation_succeeded(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec ring-account-linking / Reject undocumented Ring activation conflicts."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    state.integration_post_status = 409
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    nonce = expected_ring_nonce(now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value())

    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        payload = {"time": now_ms, "nonce": nonce, "home_id": str(home_id)}
        first = client.post("/ring/candidates", json=payload)
        second = client.post("/ring/candidates", json=payload)

    assert first.status_code == 502, first.text
    assert second.status_code == 502, second.text
    assert state.integration_methods == ["POST", "POST"]
    assert state.device_inventory_requests == 0
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT ring_posted, ring_post_lease_id, ring_post_lease_until "
            "FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s",
            (_ACCOUNT_ID,),
        ).fetchone()
    assert row == (False, None, None)


def test_ring_token_reexchange_resets_nonce_activation_progress(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec ring-account-linking / Activate matched Ring nonces before camera discovery."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    first_time = int(datetime.now(UTC).timestamp() * 1000)
    first_nonce = expected_ring_nonce(
        first_time, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
    )
    second_time = first_time + 1
    second_nonce = expected_ring_nonce(
        second_time, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
    )

    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        first = client.post(
            "/ring/candidates",
            json={"time": first_time, "nonce": first_nonce, "home_id": str(home_id)},
        )
        _exchange(client)
        second = client.post(
            "/ring/candidates",
            json={"time": second_time, "nonce": second_nonce, "home_id": str(home_id)},
        )

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert state.integration_methods == ["POST", "POST"]
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT ring_posted, ring_post_lease_id, ring_post_lease_until "
            "FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s",
            (_ACCOUNT_ID,),
        ).fetchone()
    assert row == (True, None, None)


def test_ring_candidates_preserves_staged_token_conflict_status(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec ring-account-linking / Fence Ring activation outside long database transactions."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    nonce = expected_ring_nonce(now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value())

    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        with connect(database_url) as connection:
            connection.execute(
                """UPDATE app.unclaimed_ring_tokens
                   SET ring_post_lease_id = %s, ring_post_lease_until = %s
                   WHERE ring_account_id = %s""",
                (uuid4(), datetime.now(UTC) + timedelta(minutes=1), _ACCOUNT_ID),
            )
        response = client.post(
            "/ring/candidates",
            json={"time": now_ms, "nonce": nonce, "home_id": str(home_id)},
        )

    assert response.status_code == 409, response.text
    assert state.integration_methods == []
    assert state.device_inventory_requests == 0


def test_ring_activation_lease_does_not_hold_postgres_lock_during_http(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec ring-account-linking / Fence Ring activation outside long database transactions."""
    from services.api.routes.ring_oauth import (
        _ensure_ring_app_integration_posted,  # pyright: ignore[reportPrivateUsage]
        _load_claim_context,  # pyright: ignore[reportPrivateUsage]
    )

    api_base_url, token_endpoint, _ = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    api_settings = ApiSettings(
        database_url=database_url, app_alembic_head="048_ring_activation_lease"
    )
    now = datetime.now(UTC)
    nonce = expected_ring_nonce(
        int(now.timestamp() * 1000), _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
    )
    body = LinkRequest(
        time=int(now.timestamp() * 1000),
        nonce=nonce,
        home_id=home_id,
        camera_device_ids=[_CAMERA_ID],
    )

    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        context = _load_claim_context(api_settings, settings, body, user_id, now)

    started = threading.Event()
    release = threading.Event()
    errors: list[Exception] = []

    class BlockingClient:
        def request_json(self, method: str, path: str, *, payload: object | None = None) -> object:
            del method, path, payload
            started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release Ring request")
            return {}

    def post_activation() -> None:
        try:
            _ensure_ring_app_integration_posted(
                api_settings,
                settings,
                context,
                cast(RingClient, BlockingClient()),
                nonce,
            )
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=post_activation)
    thread.start()
    assert started.wait(timeout=5)
    try:
        with connect(database_url) as connection:
            locked = connection.execute(
                "SELECT id FROM app.unclaimed_ring_tokens WHERE id = %s FOR UPDATE NOWAIT",
                (context.token.id,),
            ).fetchone()
        assert locked == (context.token.id,)
    finally:
        release.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert errors == []
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT ring_posted, ring_post_lease_id FROM app.unclaimed_ring_tokens WHERE id = %s",
            (context.token.id,),
        ).fetchone()
    assert row == (True, None)


def test_ring_candidates_returns_empty_after_three_post_activation_attempts(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec ring-account-linking: empty post-activation inventory gets three tries."""
    from services.api.routes import ring_oauth

    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    state.empty_device_responses_remaining = 4

    def skip_retry_delay(_seconds: float) -> None:
        return None

    monkeypatch.setattr(ring_oauth.time, "sleep", skip_retry_delay)
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    nonce = expected_ring_nonce(now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value())

    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        response = client.post(
            "/ring/candidates",
            json={"time": now_ms, "nonce": nonce, "home_id": str(home_id)},
        )
        repeated = client.post(
            "/ring/candidates",
            json={"time": now_ms, "nonce": nonce, "home_id": str(home_id)},
        )

    assert response.status_code == 200, response.text
    assert response.json() == {"cameras": []}
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == {"cameras": []}
    assert state.integration_methods == ["POST"]
    assert state.device_inventory_requests == 4
    assert state.request_order == [
        "POST app-integrations",
        "GET devices",
        "GET devices",
        "GET devices",
        "GET devices",
    ]


def test_active_link_empty_inventory_does_not_wait_for_activation_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec ring-account-linking / Ring inventory remains empty after activation."""
    from services.api.routes import ring_oauth

    calls = 0
    from suresight_core.billing.subscriptions import RingSubscriptionsResponse

    def empty_inventory(_client: RingClient) -> tuple[int, tuple[object, ...]]:
        nonlocal calls
        calls += 1
        return 0, ()

    def empty_subscriptions(_client: RingClient) -> RingSubscriptionsResponse:
        return RingSubscriptionsResponse.model_validate({"data": []})

    monkeypatch.setattr(ring_oauth, "discover_camera_inventory", empty_inventory)
    monkeypatch.setattr(ring_oauth, "fetch_ring_subscriptions", empty_subscriptions)

    result = ring_oauth._load_camera_inventory_and_subscriptions(  # pyright: ignore[reportPrivateUsage]
        cast(RingClient, object())
    )

    assert result[0] == 0
    assert calls == 1


def test_managed_camera_list_includes_uncovered_devices_without_enabling_add(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec pivot-ring-alexa-camera-health: uncovered cameras are clearly identified."""
    api_base_url, token_endpoint, _ = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        nonce = expected_ring_nonce(
            now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
        )
        candidates = client.post(
            "/ring/candidates",
            json={"time": now_ms, "nonce": nonce, "home_id": str(home_id)},
        )
        assert candidates.status_code == 200, candidates.text
        assert [camera["device_id"] for camera in candidates.json()["cameras"]] == [
            _CAMERA_ID,
            _UNCOVERED_CAMERA_ID,
        ]
        assert candidates.json()["cameras"][0]["subscription_covered"] is True
        assert candidates.json()["cameras"][1]["subscription_covered"] is False
        response_status, response_text, _ = _claim_link(client, settings, home_id)
        assert response_status == 200, response_text

        response = client.get(f"/homes/{home_id}/ring/cameras")

    assert response.status_code == 200, response.text
    cameras = {camera["device_id"]: camera for camera in response.json()["cameras"]}
    assert cameras[_CAMERA_ID]["subscription_covered"] is True
    assert cameras[_CAMERA_ID]["added_to_suresight"] is True
    assert cameras[_UNCOVERED_CAMERA_ID]["subscription_covered"] is False
    assert cameras[_UNCOVERED_CAMERA_ID]["added_to_suresight"] is False


def test_ring_integration_completion_retries_after_post_link_patch_failure(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec ring-account-linking: durable PATCH retries never repost activation."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    state.link_persisted = lambda: _link_and_camera_are_persisted(database_url, home_id)
    state.patch_failures_remaining = 3

    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        response_status, response_text, response_body = _claim_link(client, settings, home_id)

    assert response_status == 200, response_text
    result = LinkResponse.model_validate(response_body)
    assert result.integration_status == "pending"
    assert state.integration_methods == ["POST", "PATCH", "PATCH", "PATCH"]
    assert state.integration_persistence_checks == [False, True, True, True]
    with connect(database_url) as connection:
        row = connection.execute(
            """
            SELECT id, status, attempts, run_at, payload->>'ring_posted'
            FROM app.worker_jobs
            WHERE kind = 'ring_integration_completion'
              AND home_id = %s
            ORDER BY id DESC LIMIT 1
            """,
            (home_id,),
        ).fetchone()
    assert row is not None
    job_id, job_status, attempts, retry_at, ring_posted = row
    assert job_status == "queued"
    assert attempts == 1
    assert ring_posted == "true"

    retry_status = process_ring_integration_completion(
        database_url,
        settings,
        "ring-recovery-test",
        retry_at + timedelta(seconds=1),
        job_id=job_id,
    )
    assert retry_status == "completed"
    assert state.integration_methods == ["POST", "PATCH", "PATCH", "PATCH", "PATCH"]
    with connect(database_url) as connection:
        completed = connection.execute(
            "SELECT status FROM app.worker_jobs WHERE id = %s", (job_id,)
        ).fetchone()
    assert completed == ("completed",)


@pytest.mark.parametrize("existing_status", ["broken", "unlinked"])
def test_ring_link_reactivates_existing_inactive_home_link(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    existing_status: str,
) -> None:
    """Broken and unlinked home rows retain their stable link IDs when relinked."""
    api_base_url, token_endpoint, _ = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    prior_link_id = uuid4()
    with connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO app.ring_links (
                id, home_id, ring_account_id, ring_location_id, status
            ) VALUES (%s, %s, %s, %s, %s)
            """,
            (
                prior_link_id,
                home_id,
                f"previous-account-{prior_link_id}",
                f"previous-location-{prior_link_id}",
                existing_status,
            ),
        )
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        response_status, response_text, response_body = _claim_link(client, settings, home_id)

    assert response_status == 200, response_text
    assert LinkResponse.model_validate(response_body).link_id == str(prior_link_id)
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT status, ring_account_id, ring_location_id FROM app.ring_links WHERE id = %s",
            (prior_link_id,),
        ).fetchone()
    assert row == ("active", _ACCOUNT_ID, _LOCATION_ID)


@pytest.mark.parametrize("endpoint", ["/ring/candidates", "/link"])
def test_active_different_ring_account_returns_conflict(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    endpoint: str,
) -> None:
    """ring-account-linking: account mismatch is a conflict on candidate and claim routes."""
    api_base_url, token_endpoint, _ = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    link_id = uuid4()
    with connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO app.ring_links (
                id, home_id, ring_account_id, ring_location_id, status
            ) VALUES (%s, %s, %s, %s, 'active')
            """,
            (link_id, home_id, f"other-account-{link_id}", f"other-location-{link_id}"),
        )
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        nonce = expected_ring_nonce(
            now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
        )
        payload: dict[str, object] = {
            "time": now_ms,
            "nonce": nonce,
            "home_id": str(home_id),
        }
        if endpoint == "/link":
            payload["camera_device_ids"] = [_CAMERA_ID]
        response = client.post(endpoint, json=payload)

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "This home is linked to a different Ring account."


def test_ring_location_owned_by_another_home_returns_conflict(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """A Ring location assigned to another home yields a conflict without claiming."""
    api_base_url, token_endpoint, _ = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    other_home_id, other_member_id = uuid4(), uuid4()
    other_link_id = uuid4()
    with connect(database_url) as connection:
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (other_home_id, user_id, "Other Ring location home"),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role, invite_status
               ) VALUES (%s, %s, %s, %s, 'Other Ring holder', 'holder', 'accepted')""",
            (other_member_id, other_home_id, user_id, f"m-{other_member_id}"),
        )
        connection.execute(
            """
            INSERT INTO app.ring_links (
                id, home_id, ring_account_id, ring_location_id, status
            ) VALUES (%s, %s, %s, %s, 'active')
            """,
            (other_link_id, other_home_id, f"other-{other_link_id}", _LOCATION_ID),
        )
    try:
        settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
        with _api_client(database_url, settings, user_id) as client:
            _exchange(client)
            response_status, _, _ = _claim_link(client, settings, home_id)

        assert response_status == 409
        with connect(database_url) as connection:
            claim = connection.execute(
                "SELECT claimed_at FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s",
                (_ACCOUNT_ID,),
            ).fetchone()
            home_link = connection.execute(
                "SELECT 1 FROM app.ring_links WHERE home_id = %s", (home_id,)
            ).fetchone()
        assert claim == (None,)
        assert home_link is None
    finally:
        with connect(database_url) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (other_home_id,))


def test_ring_camera_sync_failure_rolls_back_and_same_nonce_can_retry(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """A failed initial sync rolls back local state and leaves the nonce retryable."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        nonce = expected_ring_nonce(
            now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
        )
        state.fail_camera_configuration = True
        failed = client.post(
            "/link",
            json={
                "time": now_ms,
                "nonce": nonce,
                "home_id": str(home_id),
                "camera_device_ids": [_CAMERA_ID],
            },
        )
        with connect(database_url) as connection:
            failed_claim = connection.execute(
                "SELECT claimed_at FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s",
                (_ACCOUNT_ID,),
            ).fetchone()
            failed_link = connection.execute(
                "SELECT 1 FROM app.ring_links WHERE home_id = %s", (home_id,)
            ).fetchone()
            failed_devices = connection.execute(
                "SELECT count(*) FROM app.devices WHERE home_id = %s", (home_id,)
            ).fetchone()
        state.fail_camera_configuration = False
        retried = client.post(
            "/link",
            json={
                "time": now_ms,
                "nonce": nonce,
                "home_id": str(home_id),
                "camera_device_ids": [_CAMERA_ID],
            },
        )

    assert failed.status_code == 502
    assert failed_claim == (None,)
    assert failed_link is None
    assert failed_devices == (0,)
    assert retried.status_code == 200, retried.text
    with connect(database_url) as connection:
        staged = connection.execute(
            "SELECT claimed_at FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s",
            (_ACCOUNT_ID,),
        ).fetchone()
        link = connection.execute(
            "SELECT status FROM app.ring_links WHERE home_id = %s", (home_id,)
        ).fetchone()
        device_count = connection.execute(
            "SELECT count(*) FROM app.devices WHERE home_id = %s", (home_id,)
        ).fetchone()
    assert staged is not None and staged[0] is not None
    assert link == ("active",)
    assert device_count == (1,)


def test_ring_database_sync_failure_rolls_back_claim_and_link_then_retries(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """An internal sync failure rolls back writes and returns a safe 500."""
    api_base_url, token_endpoint, _ = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    with _api_client(database_url, settings, user_id, raise_server_exceptions=False) as client:
        _exchange(client)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        nonce = expected_ring_nonce(
            now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
        )
        request_body = {
            "time": now_ms,
            "nonce": nonce,
            "home_id": str(home_id),
            "camera_device_ids": [_CAMERA_ID],
        }
        with patch(
            "suresight_core.ring.link_claims.sync_devices",
            side_effect=RuntimeError("synthetic database camera sync failure"),
        ):
            failed = client.post("/link", json=request_body)
        assert failed.status_code == 500
        assert failed.json()["code"] == "INTERNAL_ERROR"
        assert failed.json()["detail"] == "An internal error occurred"
        assert "synthetic database camera sync failure" not in failed.text
        with connect(database_url) as connection:
            staged = connection.execute(
                "SELECT claimed_at FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s",
                (_ACCOUNT_ID,),
            ).fetchone()
            link = connection.execute(
                "SELECT 1 FROM app.ring_links WHERE home_id = %s", (home_id,)
            ).fetchone()
            devices = connection.execute(
                "SELECT count(*) FROM app.devices WHERE home_id = %s", (home_id,)
            ).fetchone()
        retried = client.post("/link", json=request_body)

    assert staged == (None,)
    assert link is None
    assert devices == (0,)
    assert retried.status_code == 200, retried.text


def test_ring_account_verification_error_returns_gateway_status(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """SureSight errors from Ring account lookup become explicit gateway errors."""
    api_base_url, token_endpoint, state = ring_server
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    state.user_error_status = 401

    with _api_client(database_url, settings, user_id) as client:
        response = client.post(
            "/ring/token-exchange",
            data={"code": "valid-code", "client_id": "synthetic-client-id"},
        )

    assert response.status_code == 502
    assert response.json()["detail"] == "Ring account could not be verified"


def test_token_exchange_rejects_wrong_or_missing_client_id_before_ring_call(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec ring-account-linking: reject an unconfigured Ring client identity."""
    api_base_url, token_endpoint, state = ring_server
    user_id, _, _ = ring_identity
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    with _api_client(DatabaseSettings.load().database_url, settings, user_id) as client:
        missing = client.post("/ring/token-exchange", data={"code": "valid-code"})
        wrong = client.post(
            "/ring/token-exchange", data={"code": "valid-code", "client_id": "wrong"}
        )
    assert missing.status_code == 400
    assert wrong.status_code == 400
    assert state.oauth_exchange_requests == 0


def test_future_link_timestamp_is_rejected() -> None:
    """OpenSpec ring-account-linking: reject timestamps ahead of server time."""
    now = datetime.now(UTC)
    body = LinkRequest(
        time=int((now + timedelta(milliseconds=1)).timestamp() * 1000),
        nonce="ring-nonce",
        home_id=uuid4(),
        camera_device_ids=["camera"],
    )
    with pytest.raises(HTTPException, match="Ring link nonce has expired"):
        validate_link_request(body, now)


def test_ring_nonce_mismatch_does_not_claim_token_or_complete_integration(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """Reject an incorrect nonce in constant-time matcher before Ring integration calls."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        time_ms = int(datetime.now(UTC).timestamp() * 1000)
        response = client.post(
            "/link",
            json={
                "time": time_ms,
                "nonce": "A" * 43,
                "home_id": str(home_id),
                "camera_device_ids": [_CAMERA_ID],
            },
        )

    assert response.status_code == 400
    assert state.integration_methods == []
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT claimed_at FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s",
            (_ACCOUNT_ID,),
        ).fetchone()
    assert row == (None,)


def test_expired_unclaimed_token_is_removed_by_periodic_worker_sweep(
    suresight_test_keys: SureSightTestKeys,
    ring_identity: tuple[UUID, UUID, UUID],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OpenSpec ring-account-linking / Activation log redacts abandoned token data."""
    database_url = DatabaseSettings.load().database_url
    _, _, token_id = ring_identity
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    _, access_envelope = encrypt_token(keyring, token_id, "access", "expired-access")
    _, refresh_envelope = encrypt_token(keyring, token_id, "refresh", "expired-refresh")
    now = datetime.now(UTC)
    with connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO app.unclaimed_ring_tokens (
                id, account_id_hash, ring_account_id, access_token_enc, refresh_token_enc,
                key_version, access_expires_at, expires_at, created_at, ring_posted
            ) VALUES (%s, %s, %s, %s, %s, 1, %s, %s, %s, TRUE)
            """,
            (
                token_id,
                hashlib.sha256(f"expired-{token_id}".encode()).hexdigest(),
                f"expired-account-{token_id}",
                access_envelope,
                refresh_envelope,
                now,
                now - timedelta(seconds=1),
                now - timedelta(minutes=16),
            ),
        )
    worker_settings = WorkerSettings(
        database_url=database_url,
        app_alembic_head="020_camera_consent_read_access",
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
    )

    with caplog.at_level("WARNING", logger="suresight_core.ring.oauth"):
        deleted = sweep_expired_ring_tokens(worker_settings, now)

    assert deleted == 1
    abandoned = next(
        record
        for record in caplog.records
        if record.getMessage() == "ring_app_integration_abandoned"
    )
    assert abandoned.__dict__["posted_nonce_count"] == 1
    assert "account_id" not in abandoned.__dict__
    assert "nonce" not in abandoned.__dict__
    assert f"expired-account-{token_id}" not in caplog.text
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT 1 FROM app.unclaimed_ring_tokens WHERE id = %s", (token_id,)
        ).fetchone()
    assert row is None


def test_expired_authorization_code_is_rejected_without_staging_tokens(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """Reject Ring's expired one-use authorization code and leave no token row."""
    api_base_url, token_endpoint, _ = ring_server
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)
    with _api_client(database_url, settings, user_id) as client:
        response = client.post(
            "/ring/token-exchange",
            data={"code": "expired-code", "client_id": "synthetic-client-id"},
        )

    assert response.status_code == 400
    assert response.json()["detail"] == "Ring authorization code expired"
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT 1 FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s",
            (_ACCOUNT_ID,),
        ).fetchone()
    assert row is None


@pytest.mark.asyncio
async def test_link_route_requires_verified_cookie_session(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Ring's /link endpoint rejects requests without a verified browser session."""
    settings = _test_settings(
        suresight_test_keys,
        "http://127.0.0.1/oauth/token",
        "http://127.0.0.1",
    )
    app_settings = ApiSettings(
        database_url="unused-by-the-test",
        app_alembic_head="test-head",
        web_session_signing_key=SecretStr(suresight_test_keys.text("api-auth-session")),
    )
    route = RingOAuthRoutes(app_settings, settings)
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/link",
            "headers": [],
            "query_string": b"",
            "server": ("testserver", 80),
            "client": ("testclient", 12345),
            "scheme": "http",
            "http_version": "1.1",
            "state": {},
        }
    )
    body = LinkRequest(
        time=int(datetime.now(UTC).timestamp() * 1000),
        nonce="synthetic-nonce",
        home_id=uuid4(),
        camera_device_ids=[_CAMERA_ID],
    )

    with pytest.raises(HTTPException) as unauthenticated:
        await route.claim_ring_link(body, request)

    assert unauthenticated.value.status_code == 401


def test_ring_candidates_logs_counts_and_is_idempotent_after_link(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OpenSpec ring-device-coverage-and-billing: uncovered devices remain selectable but gated."""
    api_base_url, token_endpoint, _ = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)

    with _api_client(database_url, settings, user_id) as client:
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        invalid = client.post(
            "/ring/candidates",
            json={"time": now_ms, "nonce": "invalid-nonce", "home_id": str(home_id)},
        )
        assert invalid.status_code == 400

        _exchange(client)
        nonce = expected_ring_nonce(
            now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
        )
        with caplog.at_level("INFO", logger="services.api.routes.ring_oauth"):
            first = client.post(
                "/ring/candidates",
                json={"time": now_ms, "nonce": nonce, "home_id": str(home_id)},
            )
        assert first.status_code == 200, first.text
        assert [camera["device_id"] for camera in first.json()["cameras"]] == [
            _CAMERA_ID,
            _UNCOVERED_CAMERA_ID,
        ]
        candidate_coverage = {
            camera["device_id"]: camera["subscription_covered"]
            for camera in first.json()["cameras"]
        }
        assert candidate_coverage == {_CAMERA_ID: True, _UNCOVERED_CAMERA_ID: False}
        filtered = next(
            item for item in caplog.records if item.getMessage() == "ring_candidates_filtered"
        )
        assert filtered.__dict__["raw_device_count"] == 2
        assert filtered.__dict__["camera_count"] == 2
        assert filtered.__dict__["location_filtered_count"] == 2
        assert filtered.__dict__["subscription_count"] == 1
        assert filtered.__dict__["covered_count"] == 1
        assert filtered.__dict__["final_count"] == 2
        assert filtered.__dict__["has_expected_location"] is False

        claim = client.post(
            "/link",
            json={
                "time": now_ms,
                "nonce": nonce,
                "home_id": str(home_id),
                "camera_device_ids": [_UNCOVERED_CAMERA_ID],
            },
        )
        assert claim.status_code == 200, claim.text
        assert claim.json()["status"] == "active"

        bogus_retry = client.post(
            "/ring/candidates",
            json={"time": now_ms, "nonce": "bogus-nonce-after-link", "home_id": str(home_id)},
        )
        assert bogus_retry.status_code == 400

        caplog.clear()
        with caplog.at_level("INFO", logger="services.api.routes.ring_oauth"):
            claimed_retry = client.post(
                "/ring/candidates",
                json={"time": now_ms, "nonce": nonce, "home_id": str(home_id)},
            )
        assert claimed_retry.status_code == 200, claimed_retry.text
        assert [camera["device_id"] for camera in claimed_retry.json()["cameras"]] == [
            _CAMERA_ID,
            _UNCOVERED_CAMERA_ID,
        ]
        claimed_filtered = next(
            item for item in caplog.records if item.getMessage() == "ring_candidates_filtered"
        )
        assert claimed_filtered.__dict__["has_expected_location"] is True

        _exchange(client)
        retry_ms = int(datetime.now(UTC).timestamp() * 1000)
        retry_nonce = expected_ring_nonce(
            retry_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
        )
        caplog.clear()
        with caplog.at_level("INFO", logger="services.api.routes.ring_oauth"):
            conflict_retry = client.post(
                "/ring/candidates",
                json={"time": retry_ms, "nonce": retry_nonce, "home_id": str(home_id)},
            )
        assert conflict_retry.status_code == 200, conflict_retry.text
        assert [camera["device_id"] for camera in conflict_retry.json()["cameras"]] == [
            _CAMERA_ID,
            _UNCOVERED_CAMERA_ID,
        ]
        conflict_filtered = next(
            item for item in caplog.records if item.getMessage() == "ring_candidates_filtered"
        )
        assert conflict_filtered.__dict__["has_expected_location"] is True


def test_ring_candidates_surfaces_upstream_error_as_502(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Upstream Ring failures return 502 instead of an empty camera list."""
    from suresight_core.domain.errors import SureSightError

    api_base_url, token_endpoint, _ = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)

    def fail_upstream(_client: object, *, retry_empty_inventory: bool) -> object:
        del retry_empty_inventory
        raise SureSightError("RING_UNAVAILABLE", "Ring upstream down")

    with (
        _api_client(database_url, settings, user_id) as client,
        patch(
            "services.api.routes.ring_oauth._load_camera_inventory_and_subscriptions",
            side_effect=fail_upstream,
        ),
        caplog.at_level("WARNING", logger="services.api.routes.ring_oauth"),
    ):
        _exchange(client)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        nonce = expected_ring_nonce(
            now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
        )
        response = client.post(
            "/ring/candidates",
            json={"time": now_ms, "nonce": nonce, "home_id": str(home_id)},
        )

    assert response.status_code == 502
    upstream_record = next(
        item for item in caplog.records if item.getMessage() == "ring_candidates_upstream_failed"
    )
    assert upstream_record.exc_info is None


def test_ring_candidates_validation_error_logs_only_safe_metadata(
    suresight_test_keys: SureSightTestKeys,
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Validation errors log loc/type only without exc_info or untrusted input values."""
    from pydantic import ValidationError

    from suresight_core.billing.subscriptions import RingSubscriptionsResponse

    api_base_url, token_endpoint, _ = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(suresight_test_keys, token_endpoint, api_base_url)

    def fail_validation(_client: object, *, retry_empty_inventory: bool) -> object:
        del retry_empty_inventory
        try:
            RingSubscriptionsResponse.model_validate(
                {"data": [{"type": "subscriptions", "secret_hint": "untrusted-secret-value"}]}
            )
        except ValidationError as error:
            raise error
        raise AssertionError("Expected ValidationError")

    with (
        _api_client(database_url, settings, user_id) as client,
        patch(
            "services.api.routes.ring_oauth._load_camera_inventory_and_subscriptions",
            side_effect=fail_validation,
        ),
        caplog.at_level("WARNING", logger="services.api.routes.ring_oauth"),
    ):
        _exchange(client)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        nonce = expected_ring_nonce(
            now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
        )
        response = client.post(
            "/ring/candidates",
            json={"time": now_ms, "nonce": nonce, "home_id": str(home_id)},
        )

    assert response.status_code == 422
    record = next(
        item for item in caplog.records if item.getMessage() == "ring_candidates_validation_failed"
    )
    assert record.exc_info is None
    assert "untrusted-secret-value" not in str(record.__dict__)
    assert isinstance(record.__dict__["validation_errors"], list)
    assert record.__dict__["validation_errors"]


def test_resolve_candidates_client_falls_back_only_on_ring_link_already_active(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Generic CONFLICT errors propagate instead of falling back to an active link."""
    from services.api.routes.ring_oauth import _resolve_candidates_client  # pyright: ignore[reportPrivateUsage]
    from services.api.routes.ring_oauth_contract import CameraCandidatesRequest

    from suresight_core.domain.errors import SureSightError

    now = datetime.now(UTC)
    body = CameraCandidatesRequest(
        time=int(now.timestamp() * 1000),
        nonce="0" * 32,
        home_id=uuid4(),
    )
    settings = ApiSettings(
        database_url="postgresql://unused@127.0.0.1:5432/unused",
        app_alembic_head="048_ring_activation_lease",
    )
    ring_settings = RingSettings(
        oauth_client_id=SecretStr("client-id"),
        oauth_client_secret=SecretStr("client-secret"),
        appstore_hmac_key=suresight_test_keys.secret("ring-appstore-hmac"),
        webhook_signing_key=suresight_test_keys.secret("ring-webhook-signing"),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(suresight_test_keys.base64("ring-token-encryption"))},
        current_key_version=1,
        token_endpoint_url="https://ring.example.test/oauth/token",
        api_base_url="https://ring.example.test",
    )
    sentinel_client = object()

    with (
        patch(
            "services.api.routes.ring_oauth._load_claim_context",
            side_effect=SureSightError("CONFLICT", "The home owner needs a verified email address"),
        ),
        patch(
            "services.api.routes.ring_oauth._active_candidates_client",
            return_value=(sentinel_client, "loc-1"),
        ) as active_lookup,
    ):
        with pytest.raises(SureSightError) as raised:
            _resolve_candidates_client(settings, ring_settings, body, uuid4(), now)
        assert raised.value.code == "CONFLICT"
        active_lookup.assert_not_called()

    with (
        patch(
            "services.api.routes.ring_oauth._load_claim_context",
            side_effect=SureSightError(
                "RING_LINK_ALREADY_ACTIVE", "This home already has an active Ring link"
            ),
        ),
        patch(
            "services.api.routes.ring_oauth._active_candidates_client",
            return_value=(sentinel_client, "loc-1"),
        ) as active_lookup,
    ):
        client, location_id, retry_empty_inventory = _resolve_candidates_client(
            settings, ring_settings, body, uuid4(), now
        )
        assert client is sentinel_client
        assert location_id == "loc-1"
        assert retry_empty_inventory is False
        active_lookup.assert_called_once()
