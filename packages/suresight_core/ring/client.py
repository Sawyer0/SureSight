"""Synchronous authenticated Ring API client."""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import OpenerDirector, Request
from uuid import UUID

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.http_transport import build_ring_http_opener
from suresight_core.ring.settings import RingSettings
from suresight_core.telemetry import client_span

logger = logging.getLogger(__name__)


class RingAuthorizationError(SureSightError):
    """Ring refused an API request with an authentication or authorization status."""

    def __init__(self, status_code: int) -> None:
        """Preserve the upstream status without retaining response details."""
        super().__init__("RING_AUTHORIZATION_FAILED", "Ring rejected API authorization")
        self.status_code = status_code


def _is_time_range_not_authorized(error: HTTPError) -> bool:
    """Recognize Ring's consent-window response without exposing response data."""
    try:
        payload: object = json.loads(error.read())
    except (ValueError, OSError):
        return False
    if not isinstance(payload, dict):
        return False
    fields = cast(dict[str, object], payload)
    errors = fields.get("errors")
    if not isinstance(errors, list):
        return False
    error_records = cast(list[object], errors)
    return any(
        isinstance(item, dict)
        and cast(dict[str, object], item).get("code") == "TIME_RANGE_NOT_AUTHORIZED"
        for item in error_records
    )


TokenProvider = Callable[[UUID], str]
Sleep = Callable[[float], None]
Jitter = Callable[[float, float], float]


@dataclass(frozen=True)
class RingMediaResponse:
    """Binary Ring media with capture metadata from response headers."""

    body: bytes
    captured_at_ms: int | None
    media_origin: str | None


class RingClient:
    """Make authenticated Ring API requests through the configured egress path."""

    def __init__(
        self,
        settings: RingSettings,
        link_id: UUID,
        token_provider: TokenProvider,
        *,
        sleep: Sleep = time.sleep,
        jitter: Jitter = random.uniform,
        opener: OpenerDirector | None = None,
    ) -> None:
        """Create a client with a token provider bound to the serialized refresh path."""
        self._settings = settings
        self._link_id = link_id
        self._token_provider = token_provider
        self._sleep = sleep
        self._jitter = jitter
        self._opener = build_ring_http_opener(settings) if opener is None else opener

    def request_json(
        self,
        method: str,
        path: str,
        *,
        payload: object | None = None,
    ) -> object:
        """Request a Ring API resource and validate its JSON syntax."""
        if not path.startswith("/"):
            raise ValueError("Ring API path must be absolute")
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        for attempt in range(self._settings.api_max_attempts):
            request = Request(
                urljoin(f"{self._settings.api_base_url}/", path.lstrip("/")),
                data=body,
                headers=self._headers(),
                method=method.upper(),
            )
            if body is not None:
                request.add_header("Content-Type", "application/json")
            started = time.perf_counter()
            try:
                with (
                    client_span("ring.api.request"),
                    self._opener.open(
                        request, timeout=self._settings.api_timeout_seconds
                    ) as response,
                ):
                    try:
                        result = json.loads(response.read())
                    except (ValueError, UnicodeDecodeError) as error:
                        _log_ring_call(method, path, response.status, started, None)
                        raise SureSightError(
                            "RING_INVALID_RESPONSE", "Ring returned invalid JSON"
                        ) from error
                    _log_ring_call(
                        method, path, response.status, started, _response_item_count(result)
                    )
                    return result
            except HTTPError as error:
                try:
                    _log_ring_call(method, path, error.code, started, None)
                    self._raise_or_retry(error, attempt)
                finally:
                    error.close()
            except (TimeoutError, URLError, OSError) as error:
                _log_ring_call(method, path, None, started, None)
                self._retry_transport(error, attempt)
        raise SureSightError("RING_UNAVAILABLE", "Ring API request failed after retries")

    def request_media(self, method: str, path: str, *, payload: object) -> bytes:
        """Download binary media through Ring's authenticated 303 redirect flow."""
        return self.request_media_response(method, path, payload=payload).body

    def request_media_response(
        self, method: str, path: str, *, payload: object
    ) -> RingMediaResponse:
        """Download media and preserve Ring's capture timestamp and origin headers."""
        if not path.startswith("/"):
            raise ValueError("Ring API path must be absolute")
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            urljoin(f"{self._settings.api_base_url}/", path.lstrip("/")),
            data=body,
            headers={**self._headers(), "Content-Type": "application/json"},
            method=method.upper(),
        )
        started = time.perf_counter()
        try:
            with (
                client_span("ring.api.media_request"),
                self._opener.open(request, timeout=self._settings.api_timeout_seconds) as response,
            ):
                if response.status not in {200, 206}:
                    _log_ring_call(method, path, response.status, started, None)
                    raise SureSightError("RING_INVALID_RESPONSE", "Ring returned invalid media")
                raw_timestamp = response.headers.get("X-Media-Timestamp")
                try:
                    captured_at_ms = int(raw_timestamp) if raw_timestamp is not None else None
                except ValueError:
                    captured_at_ms = None
                if captured_at_ms is not None and captured_at_ms <= 0:
                    captured_at_ms = None
                result = RingMediaResponse(
                    body=response.read(),
                    captured_at_ms=captured_at_ms,
                    media_origin=response.headers.get("X-Media-Origin"),
                )
                _log_ring_call(method, path, response.status, started, 1)
                return result
        except HTTPError as error:
            _log_ring_call(method, path, error.code, started, None)
            if error.code == 416:
                raise SureSightError(
                    "MEDIA_NOT_FOUND", "No Ring media exists at the requested time"
                ) from error
            if error.code == 403 and _is_time_range_not_authorized(error):
                raise SureSightError(
                    "TIME_RANGE_NOT_AUTHORIZED", "Ring media is outside the consent window"
                ) from error
            if error.code in (401, 403):
                raise RingAuthorizationError(error.code) from error
            raise SureSightError(
                "RING_REQUEST_FAILED", f"Ring media returned HTTP {error.code}"
            ) from error
        except (TimeoutError, URLError, OSError) as error:
            _log_ring_call(method, path, None, started, None)
            raise SureSightError("RING_UNAVAILABLE", "Ring media download failed") from error

    def authorization_token(self) -> str:
        """Return the current token for an authenticated Ring streaming request."""
        return self._token_provider(self._link_id)

    def _headers(self) -> dict[str, str]:
        """Build required Ring identity headers and the current bearer token."""
        return {
            "Authorization": f"Bearer {self._token_provider(self._link_id)}",
            "User-Agent": f"{self._settings.app_name}/{self._settings.app_version}",
            "Hardware_Id": str(self._settings.hardware_id),
            "Accept": "application/json",
        }

    def _raise_or_retry(self, error: HTTPError, attempt: int) -> None:
        """Map permanent Ring responses and retry only transient status codes."""
        if error.code == 406:
            raise SureSightError(
                "RING_EGRESS_NOT_ALLOWED",
                "Ring rejected the configured egress IP or required request headers",
            ) from error
        if error.code in (401, 403):
            raise RingAuthorizationError(error.code) from error
        if error.code == 429 or 500 <= error.code <= 599:
            if attempt + 1 < self._settings.api_max_attempts:
                self._pause(attempt)
                return
            raise SureSightError(
                "RING_UNAVAILABLE", "Ring API remained temporarily unavailable"
            ) from error
        raise SureSightError(
            "RING_REQUEST_FAILED", f"Ring API returned HTTP {error.code}"
        ) from error

    def _retry_transport(self, error: OSError | URLError, attempt: int) -> None:
        """Retry a bounded number of transient network failures."""
        if attempt + 1 < self._settings.api_max_attempts:
            self._pause(attempt)
            return
        raise SureSightError("RING_UNAVAILABLE", "Ring API request failed after retries") from error

    def _pause(self, attempt: int) -> None:
        """Wait for a jittered exponential interval capped by Ring settings."""
        ceiling = min(
            self._settings.api_retry_max_seconds,
            self._settings.api_retry_base_seconds * (2**attempt),
        )
        self._sleep(self._jitter(0.0, ceiling))


def _log_ring_call(
    method: str, path: str, status: int | None, started: float, item_count: int | None
) -> None:
    """Log Ring request metadata without query strings or credential material."""
    logger.info(
        "ring_api_call",
        extra={
            "method": method.upper(),
            "path": urlsplit(path).path,
            "status": status,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "item_count": item_count,
        },
    )


def _response_item_count(payload: object) -> int | None:
    """Count top-level JSON:API resources or a direct JSON list."""
    if isinstance(payload, list):
        return len(cast(list[object], payload))
    if isinstance(payload, dict):
        fields = cast(dict[str, object], payload)
        for key in ("data", "items"):
            values = fields.get(key)
            if isinstance(values, list):
                return len(cast(list[object], values))
    return None
