"""Alexa Reminders API client using the in-session skill access token."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, time, timedelta
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

REMINDER_TEXT = "It's time for your SureSight check-in."


class AlexaApiError(RuntimeError):
    """An Alexa API call failed or returned an invalid response."""


HttpRequest = Callable[[str, str, str, bytes | None], tuple[int, bytes]]


class AlexaRemindersClient:
    """Create or update the one-way daily check-in reminder for an account."""

    def __init__(self, http_request: HttpRequest | None = None) -> None:
        self._http_request = http_request or _http_request

    def synchronize_daily_reminder(
        self,
        *,
        api_endpoint: str,
        access_token: str,
        now: datetime,
        local_time: time,
        timezone: str,
        days: list[int],
    ) -> str:
        """Update an existing SureSight reminder or create it when absent."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        if not days or any(day < 1 or day > 7 for day in days):
            raise ValueError("days must contain ISO weekdays between 1 and 7")
        base_url = _validated_endpoint(api_endpoint)
        headers_token = _required_access_token(access_token)
        status, response = self._http_request(
            "GET", f"{base_url}/v1/alerts/reminders", headers_token, None
        )
        if status != 200:
            raise AlexaApiError(f"Alexa reminder list failed with status {status}")
        alerts = _alerts(response)
        matching = next((alert for alert in alerts if _reminder_text(alert) == REMINDER_TEXT), None)
        alert_token = matching.get("alertToken") if matching is not None else None
        method = "PUT" if isinstance(alert_token, str) else "POST"
        path = (
            f"/v1/alerts/reminders/{quote(alert_token, safe='')}"
            if isinstance(alert_token, str)
            else "/v1/alerts/reminders"
        )
        payload = _reminder_payload(now, local_time, timezone, days)
        status, body = self._http_request(
            method, f"{base_url}{path}", headers_token, json.dumps(payload).encode()
        )
        if status not in ({200, 204} if method == "PUT" else {201}):
            raise AlexaApiError(f"Alexa reminder save failed with status {status}")
        if method == "PUT" and isinstance(alert_token, str):
            return alert_token
        result = _object(body)
        token = result.get("alertToken")
        if not isinstance(token, str) or not token:
            raise AlexaApiError("Alexa did not return a reminder token")
        return token


def _reminder_payload(
    now: datetime, local_time: time, timezone: str, days: list[int]
) -> dict[str, object]:
    """Build an Alexa absolute-time recurrence in the home's local time zone."""
    zone = ZoneInfo(timezone)
    local_now = now.astimezone(zone)
    first_day = local_now.date()
    if local_now.timetz().replace(tzinfo=None) >= local_time:
        first_day += timedelta(days=1)
    weekday_names = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
    selected_days = sorted(set(days))
    frequency = "DAILY" if selected_days == [1, 2, 3, 4, 5, 6, 7] else "WEEKLY"
    recurrence = (
        f"FREQ={frequency};BYHOUR={local_time.hour};BYMINUTE={local_time.minute};INTERVAL=1"
    )
    if frequency == "WEEKLY":
        recurrence += ";BYDAY=" + ",".join(weekday_names[day - 1] for day in selected_days)
    start_at = datetime.combine(first_day, local_time, zone)
    return {
        "requestTime": now.astimezone(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        "trigger": {
            "type": "SCHEDULED_ABSOLUTE",
            "scheduledTime": start_at.strftime("%Y-%m-%dT%H:%M:%S.000"),
            "timeZoneId": timezone,
            "recurrence": {
                "startDateTime": start_at.astimezone(UTC)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"),
                "recurrenceRules": [recurrence],
            },
        },
        "alertInfo": {
            "spokenInfo": {
                "content": [
                    {"locale": "en-US", "text": REMINDER_TEXT},
                ]
            }
        },
        "pushNotification": {"status": "DISABLED"},
    }


def _validated_endpoint(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    allowed = {"api.amazonalexa.com", "api.eu.amazonalexa.com", "api.fe.amazonalexa.com"}
    if (
        parsed.scheme != "https"
        or parsed.hostname not in allowed
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Alexa API endpoint is not an approved regional endpoint")
    return f"https://{parsed.hostname}"


def _required_access_token(access_token: str) -> str:
    if not access_token or any(character.isspace() for character in access_token):
        raise ValueError("Alexa apiAccessToken is required")
    return access_token


def _http_request(method: str, url: str, token: str, body: bytes | None) -> tuple[int, bytes]:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=2.0) as response:
            return response.status, response.read(65536)
    except HTTPError as error:
        return error.code, error.read(4096)
    except (URLError, TimeoutError) as error:
        raise AlexaApiError("Alexa API request failed") from error


def _alerts(body: bytes) -> list[Mapping[str, object]]:
    result = _object(body)
    raw_alerts = result.get("alerts")
    if not isinstance(raw_alerts, list):
        raise AlexaApiError("Alexa reminder list response has no alerts list")
    alerts: list[Mapping[str, object]] = []
    for raw_item in cast(list[object], raw_alerts):
        if not isinstance(raw_item, Mapping):
            raise AlexaApiError("Alexa reminder list contains an invalid alert")
        alerts.append(cast(Mapping[str, object], raw_item))
    return alerts


def _reminder_text(alert: Mapping[str, object]) -> str | None:
    alert_info = alert.get("alertInfo")
    if not isinstance(alert_info, Mapping):
        return None
    typed_alert_info = cast(Mapping[str, object], alert_info)
    spoken = typed_alert_info.get("spokenInfo")
    if not isinstance(spoken, Mapping):
        return None
    typed_spoken = cast(Mapping[str, object], spoken)
    content = typed_spoken.get("content")
    if not isinstance(content, list) or not content:
        return None
    first = cast(list[object], content)[0]
    if not isinstance(first, Mapping):
        return None
    text_value = cast(Mapping[str, object], first).get("text")
    return text_value if isinstance(text_value, str) else None


def _object(body: bytes) -> Mapping[str, object]:
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise AlexaApiError("Alexa API returned invalid JSON") from error
    if not isinstance(value, Mapping):
        raise AlexaApiError("Alexa API returned a non-object response")
    return cast(Mapping[str, object], value)
