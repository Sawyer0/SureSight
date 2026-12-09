"""Ring API client behavior tests using a local HTTP server."""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from typing import cast
from urllib.error import HTTPError
from urllib.request import OpenerDirector, Request
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient
from suresight_core.ring.settings import DEFAULT_RING_API_BASE_URL, RingSettings


@dataclass
class RingApiState:
    """Captured request metadata and scripted response statuses."""

    statuses: list[int] = field(default_factory=list[int])
    headers: list[dict[str, str]] = field(default_factory=list[dict[str, str]])


@pytest.fixture
def ring_api() -> Iterator[tuple[str, RingApiState]]:
    """Serve deterministic Ring API responses on an ephemeral loopback port."""
    state = RingApiState()

    class RingApiHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.headers.append({key.lower(): value for key, value in self.headers.items()})
            status = state.statuses.pop(0) if state.statuses else 200
            response = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, format: str, *args: object) -> None:
            """Keep request data out of standard server logs."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), RingApiHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", state
    server.shutdown()
    thread.join()
    server.server_close()


def _settings(api_base_url: str, token_endpoint_url: str | None = None) -> RingSettings:
    """Create valid Ring settings for a loopback API endpoint."""
    return RingSettings(
        oauth_client_id=SecretStr("test-client"),
        oauth_client_secret=SecretStr("test-secret"),
        appstore_hmac_key=SecretStr("h" * 32),
        webhook_signing_key=SecretStr("w" * 32),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(base64.b64encode(b"k" * 32).decode("ascii"))},
        current_key_version=1,
        api_base_url=api_base_url,
        token_endpoint_url=token_endpoint_url or "https://oauth.ring.invalid/token",
        api_max_attempts=3,
        api_retry_base_seconds=0.01,
        api_retry_max_seconds=0.02,
    )


def _client(endpoint: str, link_id: UUID, waits: list[float]) -> RingClient:
    """Create a client with deterministic, nonblocking retry timing."""
    settings = _settings(endpoint)
    return RingClient(
        settings,
        link_id,
        lambda requested_link: "ring-access" if requested_link == link_id else "",
        sleep=waits.append,
        jitter=lambda lower, upper: upper,
    )


def test_ring_client_sends_required_headers_and_retries_transient_status(
    ring_api: tuple[str, RingApiState],
) -> None:
    """Transient 5xx responses retry with bounded jitter and required headers."""
    endpoint, state = ring_api
    state.statuses = [503]
    waits: list[float] = []
    link_id = uuid4()
    settings = _settings(endpoint)

    response = RingClient(
        settings,
        link_id,
        lambda requested_link: "ring-access" if requested_link == link_id else "",
        sleep=waits.append,
        jitter=lambda lower, upper: upper,
    ).request_json("GET", "/v1/devices")

    assert response == {"ok": True}
    assert len(state.headers) == 2
    assert state.headers[0]["authorization"] == "Bearer ring-access"
    assert state.headers[0]["user-agent"] == "SureSight-Test/0.1.0"
    assert state.headers[0]["hardware_id"] == str(settings.hardware_id)
    assert waits == [0.01]


def test_ring_client_refreshes_request_headers_for_each_retry() -> None:
    """Each retry obtains fresh authorization headers from the token provider."""
    headers: list[str] = []
    tokens = iter(("first-token", "rotated-token"))

    class Response:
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
        _settings("https://api.ring.invalid"),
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


def test_ring_client_closes_http_error_before_retry() -> None:
    """A transient HTTP error response is closed before the retry is sent."""
    error = HTTPError("https://ring.invalid/devices", 503, "unavailable", Message(), BytesIO(b""))

    class Response:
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
        _settings("https://api.ring.invalid"), uuid4(), lambda _: "token", opener=opener
    )

    assert client.request_json("GET", "/v1/devices") == {"ok": True}


@pytest.mark.parametrize("endpoint", ["http://ring.invalid/token", "ftp://ring.invalid/token"])
def test_ring_settings_reject_insecure_token_endpoint(endpoint: str) -> None:
    """OAuth credentials cannot be sent to non-HTTPS remote endpoints."""
    with pytest.raises(ValueError):
        _settings("https://api.ring.invalid", endpoint)


def test_ring_settings_allow_loopback_token_endpoint_for_tests() -> None:
    """Loopback HTTP remains available for local OAuth protocol fixtures."""
    settings = _settings("https://api.ring.invalid", "http://127.0.0.1:43129/token")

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
    ring_api: tuple[str, RingApiState],
    status: int,
    expected_code: str,
) -> None:
    """Ring egress and authorization failures fail immediately with safe errors."""
    endpoint, state = ring_api
    state.statuses = [status]
    waits: list[float] = []

    with pytest.raises(SureSightError) as raised:
        _client(endpoint, uuid4(), waits).request_json("GET", "/v1/devices")

    assert raised.value.code == expected_code
    assert len(state.headers) == 1
    assert waits == []


def test_ring_settings_reject_insecure_api_and_proxy_urls() -> None:
    """Outbound Ring endpoints cannot silently use unencrypted HTTP."""
    with pytest.raises(ValueError):
        _settings("http://ring.invalid")


def test_ring_api_base_url_uses_documented_ring_host() -> None:
    """The configured default matches Ring's published partner API host."""
    assert DEFAULT_RING_API_BASE_URL == "https://api.amazonvision.com"
