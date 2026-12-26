"""Ring API client behavior tests using a local HTTP server."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from typing import cast
from urllib.error import HTTPError
from urllib.parse import parse_qs
from urllib.request import OpenerDirector, Request
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.domain.errors import SureSightError
from suresight_core.ring import oauth_client as ring_oauth_client
from suresight_core.ring.client import RingClient
from suresight_core.ring.settings import DEFAULT_RING_API_BASE_URL, RingSettings

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


@dataclass
class RingApiState:
    """Captured request metadata and scripted response statuses."""

    statuses: list[int] = field(default_factory=list[int])
    headers: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    response_body: object = field(default_factory=lambda: {"ok": True})


@pytest.fixture
def ring_api() -> Iterator[tuple[str, RingApiState]]:
    """Serve deterministic Ring API responses on an ephemeral loopback port."""
    state = RingApiState()

    class RingApiHandler(BaseHTTPRequestHandler):
        def _respond(self) -> None:
            state.headers.append({key.lower(): value for key, value in self.headers.items()})
            status = state.statuses.pop(0) if state.statuses else 200
            response = json.dumps(state.response_body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def do_GET(self) -> None:
            self._respond()

        def do_POST(self) -> None:
            self._respond()

        def log_message(self, format: str, *args: object) -> None:
            """Keep request data out of standard server logs."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), RingApiHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", state
    server.shutdown()
    thread.join()
    server.server_close()


def _settings(
    suresight_test_keys: SureSightTestKeys, api_base_url: str, token_endpoint_url: str | None = None
) -> RingSettings:
    """Create valid Ring settings for a loopback API endpoint."""
    return RingSettings(
        oauth_client_id=SecretStr("test-client"),
        oauth_client_secret=SecretStr("test-secret"),
        appstore_hmac_key=suresight_test_keys.secret("ring-appstore-hmac"),
        webhook_signing_key=suresight_test_keys.secret("ring-webhook-signing"),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(suresight_test_keys.base64("ring-token-encryption"))},
        current_key_version=1,
        api_base_url=api_base_url,
        token_endpoint_url=token_endpoint_url or "https://oauth.ring.invalid/token",
        api_max_attempts=3,
        api_retry_base_seconds=0.01,
        api_retry_max_seconds=0.02,
    )


def _client(
    suresight_test_keys: SureSightTestKeys, endpoint: str, link_id: UUID, waits: list[float]
) -> RingClient:
    """Create a client with deterministic, nonblocking retry timing."""
    settings = _settings(suresight_test_keys, endpoint)
    return RingClient(
        settings,
        link_id,
        lambda requested_link: "ring-access" if requested_link == link_id else "",
        sleep=waits.append,
        jitter=lambda lower, upper: upper,
    )


def test_ring_client_sends_required_headers_and_retries_transient_status(
    suresight_test_keys: SureSightTestKeys,
    ring_api: tuple[str, RingApiState],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Transient 5xx responses retry with bounded jitter and required headers."""
    caplog.set_level(logging.INFO, logger="suresight_core.ring.client")
    endpoint, state = ring_api
    state.statuses = [503]
    state.response_body = {"data": {"type": "devices"}}
    waits: list[float] = []
    link_id = uuid4()
    settings = _settings(suresight_test_keys, endpoint)

    response = RingClient(
        settings,
        link_id,
        lambda requested_link: "ring-access" if requested_link == link_id else "",
        sleep=waits.append,
        jitter=lambda lower, upper: upper,
    ).request_json("GET", "/v1/devices?access_token=must-not-log")

    assert response == {"data": {"type": "devices"}}
    assert len(state.headers) == 2
    assert state.headers[0]["authorization"] == "Bearer ring-access"
    assert state.headers[0]["user-agent"] == "SureSight-Test/0.1.0"
    assert state.headers[0]["hardware_id"] == str(settings.hardware_id)
    assert waits == [0.01]
    ring_records = [
        record
        for record in caplog.records
        if record.getMessage() in {"ring_api_http_error", "ring_api_request"}
    ]
    assert len(ring_records) == 2
    assert all(getattr(record, "path", None) == "/v1/devices" for record in ring_records)
    assert {getattr(record, "status", None) for record in ring_records} == {200, 503}
    successful_call = next(
        record for record in ring_records if record.getMessage() == "ring_api_request"
    )
    assert getattr(successful_call, "item_count", None) == 1


def test_ring_client_refreshes_request_headers_for_each_retry(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Each retry obtains fresh authorization headers from the token provider."""
    headers: list[str] = []
    tokens = iter(("first-token", "rotated-token"))

    class Response:
        status = 200

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return b'{"ok": true}'

    class Opener:
        attempts = 0

        def open(self, request: Request, timeout: float) -> Response:
            headers.append(request.get_header("Authorization") or "")
            self.attempts += 1
            if self.attempts == 1:
                raise HTTPError(request.full_url, 503, "unavailable", Message(), BytesIO(b""))
            return Response()

    opener = cast(OpenerDirector, Opener())

    client = RingClient(
        _settings(suresight_test_keys, "https://api.ring.invalid"),
        uuid4(),
        lambda _: next(tokens),
        sleep=lambda _: None,
        jitter=lambda lower, upper: upper,
        opener=opener,
    )

    client.request_json("GET", "/v1/devices")

    assert headers == [
        "Bearer first-token",
        "Bearer rotated-token",
    ]


def test_ring_client_closes_http_error_before_retry(suresight_test_keys: SureSightTestKeys) -> None:
    """A transient HTTP error response is closed before the retry is sent."""
    error = HTTPError("https://ring.invalid/devices", 503, "unavailable", Message(), BytesIO(b""))

    class Response:
        status = 200

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return b'{"ok": true}'

    class Opener:
        attempts = 0

        def open(self, request: Request, timeout: float) -> Response:
            self.attempts += 1
            if self.attempts == 1:
                raise error
            assert error.fp is not None and error.fp.closed
            return Response()

    opener = cast(OpenerDirector, Opener())

    client = RingClient(
        _settings(suresight_test_keys, "https://api.ring.invalid"),
        uuid4(),
        lambda _: "token",
        opener=opener,
    )

    assert client.request_json("GET", "/v1/devices") == {"ok": True}


def test_oauth_authorization_code_exchange_uses_oauth_client_module(
    suresight_test_keys: SureSightTestKeys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Ring OAuth client owns code exchange and validates returned tokens."""
    requests: list[Request] = []

    class Response:
        status = 200

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "access_token": "access-value",
                    "refresh_token": "refresh-value",
                    "expires_in": 3600,
                }
            ).encode()

    class Opener:
        def open(self, request: Request, timeout: float) -> Response:
            requests.append(request)
            return Response()

    opener = cast(OpenerDirector, Opener())

    def build_opener_for_test(_settings: RingSettings) -> OpenerDirector:
        return opener

    monkeypatch.setattr(ring_oauth_client, "build_ring_http_opener", build_opener_for_test)
    settings = _settings(suresight_test_keys, "https://api.ring.invalid")

    tokens = ring_oauth_client.RingTokenClient(settings).exchange_authorization_code(
        "authorization-code"
    )

    assert len(requests) == 1
    assert requests[0].full_url == settings.token_endpoint_url
    assert requests[0].get_method() == "POST"
    assert parse_qs(cast(bytes, requests[0].data).decode("ascii")) == {
        "grant_type": ["authorization_code"],
        "code": ["authorization-code"],
        "client_id": ["test-client"],
        "client_secret": ["test-secret"],
    }
    assert tokens.access_token.get_secret_value() == "access-value"
    assert tokens.refresh_token.get_secret_value() == "refresh-value"


def test_media_redirect_strips_ring_credentials_outside_api_origin(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """A Ring bearer token and hardware identity never reach a signed media host."""
    target_headers: list[dict[str, str]] = []

    class MediaTargetHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            target_headers.append({key.lower(): value for key, value in self.headers.items()})
            self.send_response(200)
            self.send_header("X-Media-Timestamp", "1800000000123")
            self.send_header("X-Media-Origin", "ring")
            self.send_header("Content-Length", "10")
            self.end_headers()
            self.wfile.write(b"image-data")

        def log_message(self, format: str, *args: object) -> None:
            """Keep request data out of standard server logs."""

    media_server = ThreadingHTTPServer(("127.0.0.1", 0), MediaTargetHandler)
    media_thread = threading.Thread(target=media_server.serve_forever, daemon=True)
    media_thread.start()
    media_url = f"http://127.0.0.1:{media_server.server_port}/signed-media"

    class RingRedirectHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.send_response(303)
            self.send_header("Location", media_url)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            """Keep request data out of standard server logs."""

    ring_server = ThreadingHTTPServer(("127.0.0.1", 0), RingRedirectHandler)
    ring_thread = threading.Thread(target=ring_server.serve_forever, daemon=True)
    ring_thread.start()
    endpoint = f"http://127.0.0.1:{ring_server.server_port}"
    client = RingClient(_settings(suresight_test_keys, endpoint), uuid4(), lambda _: "ring-access")

    try:
        payload = client.request_media_response("POST", "/v1/media/image/download", payload={})
    finally:
        ring_server.shutdown()
        ring_thread.join()
        ring_server.server_close()
        media_server.shutdown()
        media_thread.join()
        media_server.server_close()

    assert payload.body == b"image-data"
    assert payload.captured_at_ms == 1_800_000_000_123
    assert payload.media_origin == "ring"
    assert len(target_headers) == 1
    assert "authorization" not in target_headers[0]
    assert "hardware_id" not in target_headers[0]


@pytest.mark.parametrize("endpoint", ["http://ring.invalid/token", "ftp://ring.invalid/token"])
def test_ring_settings_reject_insecure_token_endpoint(
    suresight_test_keys: SureSightTestKeys, endpoint: str
) -> None:
    """OAuth credentials cannot be sent to non-HTTPS remote endpoints."""
    with pytest.raises(ValueError):
        _settings(suresight_test_keys, "https://api.ring.invalid", endpoint)


def test_ring_settings_allow_loopback_token_endpoint_for_tests(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Loopback HTTP remains available for local OAuth protocol fixtures."""
    settings = _settings(
        suresight_test_keys, "https://api.ring.invalid", "http://127.0.0.1:43129/token"
    )

    assert settings.token_endpoint_url == "http://127.0.0.1:43129/token"


@pytest.mark.parametrize(
    ("status", "expected_code"),
    [
        (406, "RING_EGRESS_NOT_ALLOWED"),
        (401, "RING_AUTHORIZATION_FAILED"),
        (403, "RING_AUTHORIZATION_FAILED"),
    ],
)
def test_ring_client_maps_permanent_status_without_retry(
    suresight_test_keys: SureSightTestKeys,
    ring_api: tuple[str, RingApiState],
    status: int,
    expected_code: str,
) -> None:
    """Ring egress and authorization failures fail immediately with safe errors."""
    endpoint, state = ring_api
    state.statuses = [status]
    waits: list[float] = []

    with pytest.raises(SureSightError) as raised:
        _client(suresight_test_keys, endpoint, uuid4(), waits).request_json("GET", "/v1/devices")

    assert raised.value.code == expected_code
    assert len(state.headers) == 1
    assert waits == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/accounts/me/app-integrations"),
        ("GET", "/v1/devices"),
    ],
)
def test_ring_client_does_not_mask_http_409(
    suresight_test_keys: SureSightTestKeys,
    ring_api: tuple[str, RingApiState],
    method: str,
    path: str,
) -> None:
    """OpenSpec ring-account-linking / Reject undocumented Ring activation conflicts."""
    endpoint, state = ring_api
    state.statuses = [409]
    waits: list[float] = []

    with pytest.raises(SureSightError) as raised:
        _client(suresight_test_keys, endpoint, uuid4(), waits).request_json(method, path)

    assert raised.value.code == "RING_REQUEST_FAILED"
    assert len(state.headers) == 1
    assert waits == []


def test_ring_settings_reject_insecure_api_and_proxy_urls(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Outbound Ring endpoints cannot silently use unencrypted HTTP."""
    with pytest.raises(ValueError):
        _settings(suresight_test_keys, "http://ring.invalid")


def test_ring_api_base_url_uses_documented_ring_host() -> None:
    """The configured default matches Ring's published partner API host."""
    assert DEFAULT_RING_API_BASE_URL == "https://api.amazonvision.com"
