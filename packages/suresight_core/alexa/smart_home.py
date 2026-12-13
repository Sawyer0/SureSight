"""Login with Amazon token lifecycle and Alexa Event Gateway delivery."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from random import random
from time import sleep
from typing import Protocol, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.alexa.endpoints import validated_alexa_endpoint
from suresight_core.alexa.smart_home_store import (
    CHANGE_REPORT_DEBOUNCE,
    SensorState,
    SmartHomeLink,
    VirtualSensor,
    load_locked_smart_home_link,
    mark_sensor_reported,
    mark_smart_home_link_broken,
    save_refreshed_lwa_tokens,
    sensor_for_change_report,
    smart_home_link_id_for_home,
)
from suresight_core.checkins.consent import virtual_sensor_consent_active
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.ring.crypto import TokenKeyring
from suresight_core.telemetry import client_span

_LWA_TOKEN_URL = "https://api.amazon.com/auth/o2/token"
_LWA_PROFILE_URL = "https://api.amazon.com/user/profile"
_REFRESH_THRESHOLD = timedelta(minutes=5)
_MAX_CHANGE_REPORT_RETRIES = 3


class Clock(Protocol):
    """Source of UTC time for token expiry and event timestamps."""

    def now(self) -> datetime:
        """Return the current UTC time."""
        ...


class SystemClock:
    """Read UTC wall-clock time."""

    def now(self) -> datetime:
        """Return the current UTC time."""
        return datetime.now(UTC)


HttpRequest = Callable[[str, str, Mapping[str, str], bytes | None], tuple[int, bytes]]
Sleeper = Callable[[float], None]
Jitter = Callable[[], float]


@dataclass(frozen=True, slots=True)
class LwaTokens:
    """Validated access and refresh tokens returned by Login with Amazon."""

    access_token: str
    refresh_token: str
    expires_in: int


class AlexaSmartHomeError(SureSightError):
    """A safe, redacted error from the Alexa Smart Home integration."""

    def __init__(self, message: str = "Alexa Smart Home request failed") -> None:
        super().__init__("ALEXA_API_ERROR", message)


class LwaInvalidGrantError(AlexaSmartHomeError):
    """LWA rejected a refresh token and the account must be linked again."""

    def __init__(self) -> None:
        SureSightError.__init__(
            self,
            "ALEXA_SMART_HOME_LINK_BROKEN",
            "Login with Amazon requires account relinking",
        )


class AlexaSmartHomeClient:
    """Perform LWA token requests and proactive Alexa ChangeReport events."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        http_request: HttpRequest | None = None,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
        jitter: Jitter | None = None,
    ) -> None:
        if not client_id or not client_secret:
            raise ValueError("Alexa LWA client credentials are required")
        self._client_id = client_id
        self._client_secret = client_secret
        self._http_request = http_request if http_request is not None else _http_request
        self._clock = clock if clock is not None else SystemClock()
        self._sleeper = sleeper if sleeper is not None else sleep
        self._jitter = jitter if jitter is not None else random

    def exchange_authorization_code(self, code: str) -> LwaTokens:
        """Exchange Alexa's AcceptGrant code for encrypted-at-rest LWA tokens."""
        if not code:
            raise ValueError("An Alexa authorization code is required")
        return self._token_request(
            {"grant_type": "authorization_code", "code": code}, invalid_grant=False
        )

    def user_profile(self, access_token: str) -> str:
        """Resolve the immutable LWA user ID from a verified bearer token."""
        if not access_token:
            raise ValueError("An LWA access token is required for profile lookup")
        with client_span("alexa.smart_home.user_profile"):
            status, response = self._http_request(
                "GET",
                _LWA_PROFILE_URL,
                {"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                None,
            )
        if status != 200:
            raise AlexaSmartHomeError("Login with Amazon profile lookup failed")
        profile = _json_object(response, "Login with Amazon profile response")
        user_id = profile.get("user_id")
        if not isinstance(user_id, str) or not user_id:
            raise AlexaSmartHomeError("Login with Amazon profile response has no user ID")
        return user_id

    def refresh(self, refresh_token: str) -> LwaTokens:
        """Refresh LWA tokens or raise a typed invalid-grant error."""
        if not refresh_token:
            raise ValueError("An LWA refresh token is required")
        return self._token_request(
            {"grant_type": "refresh_token", "refresh_token": refresh_token},
            invalid_grant=True,
        )

    def send_change_report(
        self,
        api_endpoint: str,
        access_token: str,
        *,
        endpoint_id: str,
        state: SensorState,
        now: datetime | None = None,
    ) -> int:
        """Send a ContactSensor ChangeReport, retrying 429 responses with spacing."""
        if not access_token or not endpoint_id:
            raise ValueError("Alexa access token and endpoint ID are required")
        sampled_at = now if now is not None else self._clock.now()
        _require_utc(sampled_at, "now")
        event_url = f"{validated_alexa_endpoint(api_endpoint)}/v3/events"
        request_body = json.dumps(
            _change_report_event(access_token, endpoint_id, state, sampled_at),
            separators=(",", ":"),
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        retries = 0
        while True:
            with client_span("alexa.smart_home.change_report"):
                status, _ = self._http_request("POST", event_url, headers, request_body)
            if status != 429:
                if status not in {202, 401}:
                    raise AlexaSmartHomeError(f"Alexa Event Gateway returned status {status}")
                return status
            if retries >= _MAX_CHANGE_REPORT_RETRIES:
                raise AlexaSmartHomeError("Alexa Event Gateway rate limit retries were exhausted")
            jitter_value = self._jitter()
            if not 0 <= jitter_value <= 1:
                raise ValueError("Alexa retry jitter must be between zero and one")
            delay_seconds = max(1.0, (2**retries) * (0.5 + jitter_value))
            self._sleeper(delay_seconds)
            retries += 1

    def _token_request(self, grant_fields: Mapping[str, str], *, invalid_grant: bool) -> LwaTokens:
        form_fields = {
            **grant_fields,
            "client_id": self._client_id,
            "client_secret": self._client_secret,
        }
        body = urlencode(form_fields).encode("ascii")
        with client_span("alexa.smart_home.lwa_token"):
            status, response = self._http_request(
                "POST",
                _LWA_TOKEN_URL,
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                body,
            )
        result = _json_object(response, "Login with Amazon token response")
        error_code = result.get("error")
        if invalid_grant and error_code == "invalid_grant":
            raise LwaInvalidGrantError()
        if status != 200:
            raise AlexaSmartHomeError("Login with Amazon token request failed")
        access_token = result.get("access_token")
        refresh_token = result.get("refresh_token")
        expires_in = result.get("expires_in")
        if (
            not isinstance(access_token, str)
            or not access_token
            or not isinstance(refresh_token, str)
            or not refresh_token
            or not isinstance(expires_in, int)
            or isinstance(expires_in, bool)
            or expires_in < 1
        ):
            raise AlexaSmartHomeError("Login with Amazon returned an invalid token response")
        return LwaTokens(access_token, refresh_token, expires_in)


def dispatch_change_report(
    connection: Connection[tuple[object, ...]],
    sensor_id: UUID,
    client: AlexaSmartHomeClient,
    keyring: TokenKeyring,
    now: datetime,
) -> dict[str, object]:
    """Deliver one due sensor event under token and sensor row locks."""
    _require_utc(now, "now")
    with connection.transaction():
        sensor = sensor_for_change_report(connection, sensor_id)
        if sensor is None:
            return {"status": "sensor_removed"}
        if not virtual_sensor_consent_active(connection, sensor.home_id):
            return {"status": "skipped_consent_revoked"}
        if (
            sensor.last_reported_at is not None
            and sensor.last_changed_at <= sensor.last_reported_at
        ):
            return {"status": "skipped_stale_report"}
        link_id = smart_home_link_id_for_home(connection, sensor.home_id)
        if link_id is None:
            return {"status": "skipped_link_missing"}
        if sensor.last_reported_at is not None:
            next_allowed = sensor.last_reported_at + CHANGE_REPORT_DEBOUNCE
            if now < next_allowed:
                _defer_change_report(connection, sensor, next_allowed)
                return {"status": "deferred_debounce"}

        delivery_status = _deliver_change_report(connection, sensor, link_id, client, keyring, now)
        if delivery_status == "skipped_link_broken":
            return {"status": delivery_status}
    return {"status": "sent"}


def _deliver_change_report(
    connection: Connection[tuple[object, ...]],
    sensor: VirtualSensor,
    link_id: UUID,
    client: AlexaSmartHomeClient,
    keyring: TokenKeyring,
    now: datetime,
) -> str:
    """Send one current state report or return the terminal broken-link result."""
    try:
        current_link, refreshed = _current_link(connection, link_id, client, keyring, now)
        if current_link.status == "broken":
            return "skipped_link_broken"
        status = send_change_report_with_refresh(
            connection,
            sensor,
            current_link,
            client,
            keyring,
            now,
            already_refreshed=refreshed,
        )
        if status != 202:
            raise AlexaSmartHomeError("Alexa Event Gateway did not accept the ChangeReport")
        mark_sensor_reported(connection, sensor.id, now)
    except LwaInvalidGrantError:
        return "skipped_link_broken"
    return "sent"


def _current_link(
    connection: Connection[tuple[object, ...]],
    link_id: UUID,
    client: AlexaSmartHomeClient,
    keyring: TokenKeyring,
    now: datetime,
) -> tuple[SmartHomeLink, bool]:
    """Load the locked home link and refresh it when its access token is near expiry."""
    link = load_locked_smart_home_link(connection, link_id, keyring)
    if link.status != "active":
        return link, False
    if link.access_expires_at <= now + _REFRESH_THRESHOLD:
        return _refresh_link(connection, link, client, keyring, now), True
    return link, False


def send_change_report_with_refresh(
    connection: Connection[tuple[object, ...]],
    sensor: VirtualSensor,
    link: SmartHomeLink,
    client: AlexaSmartHomeClient,
    keyring: TokenKeyring,
    now: datetime,
    *,
    already_refreshed: bool,
) -> int:
    """Send one event and refresh a previously valid token once after HTTP 401."""
    event_gateway = validated_alexa_endpoint(link.event_gateway_url)
    status = client.send_change_report(
        event_gateway,
        link.access_token,
        endpoint_id=sensor.endpoint_id,
        state=sensor.current_state,
        now=now,
    )
    if status != 401:
        return status
    if already_refreshed:
        raise AlexaSmartHomeError("Alexa Event Gateway rejected a refreshed token")
    refreshed_link = _refresh_link(connection, link, client, keyring, now)
    return client.send_change_report(
        event_gateway,
        refreshed_link.access_token,
        endpoint_id=sensor.endpoint_id,
        state=sensor.current_state,
        now=now,
    )


def _refresh_link(
    connection: Connection[tuple[object, ...]],
    link: SmartHomeLink,
    client: AlexaSmartHomeClient,
    keyring: TokenKeyring,
    now: datetime,
) -> SmartHomeLink:
    """Refresh and persist LWA credentials while the link row remains locked."""
    try:
        tokens = client.refresh(link.refresh_token)
    except LwaInvalidGrantError:
        mark_smart_home_link_broken(connection, link_id=link.id, now=now)
        raise
    expires_at = now + timedelta(seconds=tokens.expires_in)
    save_refreshed_lwa_tokens(
        connection,
        link_id=link.id,
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        expires_at=expires_at,
        now=now,
        keyring=keyring,
    )
    return SmartHomeLink(
        id=link.id,
        home_id=link.home_id,
        lwa_user_id=link.lwa_user_id,
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        access_expires_at=expires_at,
        event_gateway_url=link.event_gateway_url,
        status="active",
    )


def _defer_change_report(
    connection: Connection[tuple[object, ...]], sensor: VirtualSensor, run_at: datetime
) -> None:
    """Reschedule a concurrent report that would violate the per-sensor debounce."""
    enqueue_worker_job(
        connection,
        kind="alexa_change_report",
        home_id=sensor.home_id,
        payload={"sensor_id": str(sensor.id)},
        run_at=run_at,
        idempotency_key=f"alexa-change-delay:{sensor.id}:{run_at.isoformat()}",
        ignore_duplicate_idempotency_key=True,
    )


def _change_report_event(
    access_token: str, endpoint_id: str, state: SensorState, now: datetime
) -> dict[str, object]:
    """Create a ContactSensor ChangeReport without camera or person metadata."""
    time_of_sample = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return {
        "event": {
            "header": {
                "namespace": "Alexa",
                "name": "ChangeReport",
                "messageId": str(uuid4()),
                "payloadVersion": "3",
            },
            "endpoint": {
                "scope": {"type": "BearerToken", "token": access_token},
                "endpointId": endpoint_id,
            },
            "payload": {
                "change": {
                    "cause": {"type": "PHYSICAL_INTERACTION"},
                    "properties": [
                        {
                            "namespace": "Alexa.ContactSensor",
                            "name": "detectionState",
                            "value": state,
                            "timeOfSample": time_of_sample,
                            "uncertaintyInMilliseconds": 0,
                        }
                    ],
                }
            },
            "context": {
                "properties": [
                    {
                        "namespace": "Alexa.EndpointHealth",
                        "name": "connectivity",
                        "value": {"value": "OK"},
                        "timeOfSample": time_of_sample,
                        "uncertaintyInMilliseconds": 0,
                    }
                ]
            },
        }
    }


def _json_object(body: bytes, source: str) -> Mapping[str, object]:
    try:
        decoded = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise AlexaSmartHomeError(f"{source} was not valid JSON") from error
    if not isinstance(decoded, Mapping):
        raise AlexaSmartHomeError(f"{source} was not an object")
    return cast(Mapping[str, object], decoded)


def _http_request(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> tuple[int, bytes]:
    request = Request(url, data=body, headers=dict(headers), method=method)
    try:
        with (
            client_span("alexa.smart_home.http_request"),
            urlopen(request, timeout=2.0) as response,
        ):
            return response.status, response.read(65536)
    except HTTPError as error:
        return error.code, error.read(4096)
    except (URLError, TimeoutError) as error:
        raise AlexaSmartHomeError("Alexa Smart Home HTTP request failed") from error


def _require_utc(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{name} must be a timezone-aware UTC timestamp")
