"""Ring OAuth grant exchange and token response validation."""

from __future__ import annotations

import json
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import OpenerDirector, Request

from pydantic import BaseModel, ConfigDict, PositiveInt, SecretStr, ValidationError

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.http_transport import build_ring_http_opener
from suresight_core.ring.settings import RingSettings
from suresight_core.telemetry import client_span


class InvalidGrantError(SureSightError):
    """Ring rejected a refresh token that is no longer valid."""

    def __init__(self, message: str) -> None:
        super().__init__("RING_LINK_BROKEN", message)


class RingTokenRefreshError(SureSightError):
    """Ring token exchange failed for a reason other than invalid_grant."""

    def __init__(self, message: str) -> None:
        super().__init__("RING_TOKEN_REFRESH_FAILED", message)


class RefreshedTokens(BaseModel):
    """Validated access and rotating refresh tokens returned by Ring."""

    model_config = ConfigDict(strict=True, extra="ignore")

    access_token: SecretStr
    refresh_token: SecretStr
    expires_in: PositiveInt


class RingTokenClient:
    """Exchange a Ring refresh token or authorization code for credentials."""

    def __init__(self, settings: RingSettings) -> None:
        """Create a client using validated Ring settings."""
        self._settings = settings
        self._opener: OpenerDirector = build_ring_http_opener(settings)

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
            with (
                client_span("ring.oauth.token_request"),
                self._opener.open(
                    request, timeout=self._settings.refresh_timeout_seconds
                ) as response,
            ):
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
