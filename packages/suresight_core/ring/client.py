"""Synchronous Ring OAuth token-refresh client."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import OpenerDirector, ProxyHandler, Request, build_opener
from uuid import UUID

from pydantic import BaseModel, ConfigDict, PositiveInt, SecretStr, ValidationError

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.settings import RingSettings


class InvalidGrantError(Exception):
    """Ring rejected a refresh token that is no longer valid."""


class RingTokenRefreshError(Exception):
    """Ring token refresh failed for a reason other than invalid_grant."""


class RingAuthorizationError(SureSightError):
    """Ring refused an API request with an authentication or authorization status."""

    def __init__(self, status_code: int) -> None:
        """Preserve the upstream status without retaining response details."""
        super().__init__("RING_AUTHORIZATION_FAILED", "Ring rejected API authorization")
        self.status_code = status_code


class RefreshedTokens(BaseModel):
    """Validated access and rotating refresh tokens returned by Ring."""

    model_config = ConfigDict(strict=True, extra="ignore")

    access_token: SecretStr
    refresh_token: SecretStr
    expires_in: PositiveInt


class RingTokenClient:
    """Exchange an existing Ring refresh token for rotated OAuth credentials."""

    def __init__(self, settings: RingSettings) -> None:
        """Create a client using validated Ring settings."""
        self._settings = settings
        self._opener = _build_ring_opener(settings)

    def refresh(self, refresh_token: str) -> RefreshedTokens:
        """Refresh credentials without exposing tokens in logs or exception text."""
        request_body = urlencode(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self._settings.oauth_client_id.get_secret_value(),
                "client_secret": self._settings.oauth_client_secret.get_secret_value(),
            }
        ).encode("ascii")
        return self._request_tokens(request_body)

    def exchange_authorization_code(self, code: str) -> RefreshedTokens:
        """Exchange a short-lived Ring authorization code for OAuth credentials."""
        if not code:
            raise ValueError("A Ring authorization code is required")
        request_body = urlencode(
            {
                "grant_type": "authorization_code",
                "code": code,
                "client_id": self._settings.oauth_client_id.get_secret_value(),
                "client_secret": self._settings.oauth_client_secret.get_secret_value(),
            }
        ).encode("ascii")
        return self._request_tokens(request_body)

    def _request_tokens(self, request_body: bytes) -> RefreshedTokens:
        """Submit one OAuth grant and validate its response without exposing inputs."""
        request = Request(
            self._settings.token_endpoint_url,
            data=request_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": f"{self._settings.app_name}/{self._settings.app_version}",
                "Hardware_Id": str(self._settings.hardware_id),
            },
            method="POST",
        )
        try:
            with self._opener.open(
                request, timeout=self._settings.refresh_timeout_seconds
            ) as response:
                payload = json.loads(response.read())
        except HTTPError as error:
            if _is_invalid_grant(error):
                raise InvalidGrantError("Ring rejected the refresh token") from error
            raise RingTokenRefreshError(f"Ring token refresh returned HTTP {error.code}") from error
        except (TimeoutError, URLError, OSError) as error:
            raise RingTokenRefreshError("Ring token refresh request failed") from error

        try:
            return RefreshedTokens.model_validate(payload)
        except ValidationError as error:
            raise RingTokenRefreshError("Ring returned an invalid token response") from error


def _is_invalid_grant(error: HTTPError) -> bool:
    """Recognize the OAuth invalid_grant response without retaining its body."""
    try:
        payload: object = json.loads(error.read())
    except (ValueError, OSError):
        return False
    if not isinstance(payload, dict):
        return False
    fields = cast(dict[str, object], payload)
    return fields.get("error") == "invalid_grant"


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


def _build_ring_opener(settings: RingSettings) -> OpenerDirector:
    """Build a Ring opener that uses the configured static egress proxy when present."""
    proxy_url = (
        settings.static_egress_proxy_url.get_secret_value()
        if settings.static_egress_proxy_url is not None
        else None
    )
    proxies = {"https": proxy_url} if proxy_url is not None else {}
    return build_opener(ProxyHandler(proxies))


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
        self._opener = _build_ring_opener(settings) if opener is None else opener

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
            try:
                with self._opener.open(
                    request, timeout=self._settings.api_timeout_seconds
                ) as response:
                    try:
                        return json.loads(response.read())
                    except (ValueError, UnicodeDecodeError) as error:
                        raise SureSightError(
                            "RING_INVALID_RESPONSE", "Ring returned invalid JSON"
                        ) from error
            except HTTPError as error:
                try:
                    self._raise_or_retry(error, attempt)
                finally:
                    error.close()
            except (TimeoutError, URLError, OSError) as error:
                self._retry_transport(error, attempt)
        raise SureSightError("RING_UNAVAILABLE", "Ring API request failed after retries")

    def request_media(self, method: str, path: str, *, payload: object) -> bytes:
        """Download binary media through Ring's authenticated 303 redirect flow."""
        if not path.startswith("/"):
            raise ValueError("Ring API path must be absolute")
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            urljoin(f"{self._settings.api_base_url}/", path.lstrip("/")),
            data=body,
            headers={**self._headers(), "Content-Type": "application/json"},
            method=method.upper(),
        )
        try:
            with self._opener.open(request, timeout=self._settings.api_timeout_seconds) as response:
                if response.status not in {200, 206}:
                    raise SureSightError("RING_INVALID_RESPONSE", "Ring returned invalid media")
                return response.read()
        except HTTPError as error:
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
