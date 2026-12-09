"""Real-Postgres tests for Ring's unclaimed-token and account-link flow."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from psycopg import connect
from pydantic import SecretStr
from services.api.main import create_app
from services.api.settings import Settings as ApiSettings
from services.worker.confirmation_expiry import sweep_expired_confirmations
from services.worker.settings import Settings as WorkerSettings
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from database_settings import DatabaseSettings
from suresight_core.ring.crypto import TokenKeyring, encrypt_token
from suresight_core.ring.oauth import expected_ring_nonce, ring_account_hash
from suresight_core.ring.settings import RingSettings

_ACCOUNT_ID = "ring-account-integration-test"
_CAMERA_ID = "ring-camera-integration-test"
_LOCATION_ID = "ring-location-integration-test"


class RingServerState:
    """Keep synthetic Ring responses and observed integration methods."""

    def __init__(self) -> None:
        self.integration_methods: list[str] = []
        self.expired_code = False
        self.lock = threading.Lock()

    def post(self, path: str, body: bytes) -> tuple[int, object]:
        """Return a scripted response for one OAuth or app-integration POST."""
        if path == "/oauth/token":
            form = parse_qs(body.decode("ascii"))
            if self.expired_code or form.get("code") == ["expired-code"]:
                return 400, {"error": "invalid_grant"}
            return 200, {
                "access_token": "synthetic-access-token",
                "refresh_token": "synthetic-refresh-token",
                "expires_in": 3600,
            }
        if path == "/v1/accounts/me/app-integrations":
            with self.lock:
                self.integration_methods.append("POST")
            return 200, {"data": {"type": "app-integrations", "id": "integration"}}
        return 404, {"error": "not_found"}

    def get(self, path: str) -> tuple[int, object]:
        """Return a scripted JSON:API response for one account or camera path."""
        if path == "/v1/users/me":
            return 200, {"data": {"type": "users", "id": _ACCOUNT_ID}}
        if path == "/v1/devices":
            return 200, {
                "data": [
                    {
                        "type": "devices",
                        "id": _CAMERA_ID,
                        "attributes": {"name": "Entry camera"},
                        "relationships": {
                            "location": {"data": {"type": "locations", "id": _LOCATION_ID}}
                        },
                    }
                ]
            }
        if path == f"/v1/devices/{_CAMERA_ID}/status":
            return 200, {
                "data": {
                    "type": "device-status",
                    "attributes": {"online": True, "power_source": "wired"},
                }
            }
        if path == f"/v1/devices/{_CAMERA_ID}/configurations":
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
            self._send(200, {"data": {"type": "app-integrations", "id": "integration"}})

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
    user_id, home_id = uuid4(), uuid4()
    with connect(database_url) as connection:
        connection.execute(
            "INSERT INTO app.users (id, email, display_name) VALUES (%s, %s, %s)",
            (user_id, f"ring-{user_id}@example.invalid", "Ring integration holder"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, user_id, "Ring integration home"),
        )
    yield user_id, home_id, uuid4()
    with connect(database_url) as connection:
        connection.execute(
            "DELETE FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s", (_ACCOUNT_ID,)
        )
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _test_settings(token_endpoint: str, api_base_url: str) -> RingSettings:
    """Build Ring configuration with synthetic credentials and loopback URLs."""
    return RingSettings(
        oauth_client_id=SecretStr("synthetic-client-id"),
        oauth_client_secret=SecretStr("synthetic-client-secret"),
        appstore_hmac_key=SecretStr("synthetic-ring-hmac-key-material-32-bytes"),
        webhook_signing_key=SecretStr("synthetic-ring-webhook-signing-key-32-bytes"),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(base64.b64encode(b"k" * 32).decode("ascii"))},
        current_key_version=1,
        token_endpoint_url=token_endpoint,
        api_base_url=api_base_url,
    )


def _api_client(
    database_url: str,
    ring_settings: RingSettings,
    user_id: UUID,
) -> TestClient:
    """Create an app with only the test's verified session identity injected."""
    app = create_app(
        ApiSettings(database_url=database_url, app_alembic_head="007_ring_media_sessions"),
        ring_settings=ring_settings,
    )

    @app.middleware("http")
    async def verified_test_session(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        request.state.user_id = user_id
        return await call_next(request)

    return TestClient(app)


def _exchange(client: TestClient, code: str = "valid-code") -> None:
    """Submit Ring's form-encoded authorization code to the direct API route."""
    response = client.post("/ring/token-exchange", data={"code": code})
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "received"}


def test_ring_token_exchange_and_authenticated_link_complete_integration(
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """Stage encrypted credentials, verify nonce, complete integration, and sync camera."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(token_endpoint, api_base_url)
    with _api_client(database_url, settings, user_id) as client:
        _exchange(client)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        nonce = expected_ring_nonce(
            now_ms, _ACCOUNT_ID, settings.appstore_hmac_key.get_secret_value()
        )
        response = client.post(
            "/link",
            json={
                "time": now_ms,
                "nonce": nonce,
                "home_id": str(home_id),
                "camera_device_ids": [_CAMERA_ID],
            },
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "active"
    assert result["camera_ids"]
    assert state.integration_methods == ["POST", "PATCH"]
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


def test_ring_nonce_mismatch_does_not_claim_token_or_complete_integration(
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """Reject an incorrect nonce in constant-time matcher before Ring integration calls."""
    api_base_url, token_endpoint, state = ring_server
    user_id, home_id, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(token_endpoint, api_base_url)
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
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """The worker's durable periodic sweep removes an expired unclaimed token."""
    database_url = DatabaseSettings.load().database_url
    _, _, token_id = ring_identity
    keyring = TokenKeyring(current_version=1, keys={1: b"e" * 32})
    _, access_envelope = encrypt_token(keyring, token_id, "access", "expired-access")
    _, refresh_envelope = encrypt_token(keyring, token_id, "refresh", "expired-refresh")
    now = datetime.now(UTC)
    with connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO app.unclaimed_ring_tokens (
                id, account_id_hash, ring_account_id, access_token_enc, refresh_token_enc,
                key_version, access_expires_at, expires_at, created_at
            ) VALUES (%s, %s, %s, %s, %s, 1, %s, %s, %s)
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
        app_alembic_head="007_ring_media_sessions",
        agent_internal_url="http://agent.invalid",
        agent_internal_token=SecretStr("synthetic-agent-token-for-tests"),
    )

    deleted = sweep_expired_confirmations(
        worker_settings,
        now,
        resume=lambda _settings, _confirmation: None,
    )

    assert deleted == 0
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT 1 FROM app.unclaimed_ring_tokens WHERE id = %s", (token_id,)
        ).fetchone()
    assert row is None


def test_expired_authorization_code_is_rejected_without_staging_tokens(
    ring_server: tuple[str, str, RingServerState],
    ring_identity: tuple[UUID, UUID, UUID],
) -> None:
    """Reject Ring's expired one-use authorization code and leave no token row."""
    api_base_url, token_endpoint, _ = ring_server
    user_id, _, _ = ring_identity
    database_url = DatabaseSettings.load().database_url
    settings = _test_settings(token_endpoint, api_base_url)
    with _api_client(database_url, settings, user_id) as client:
        response = client.post("/ring/token-exchange", data={"code": "expired-code"})

    assert response.status_code == 400
    assert response.json()["detail"] == "Ring authorization code expired"
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT 1 FROM app.unclaimed_ring_tokens WHERE ring_account_id = %s",
            (_ACCOUNT_ID,),
        ).fetchone()
    assert row is None
