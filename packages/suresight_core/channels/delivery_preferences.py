"""Recipient channel and quiet-hours preferences from Postgres."""

from __future__ import annotations

import json
from datetime import UTC, datetime, time, timedelta
from typing import cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg import Connection

from suresight_core.channels.delivery_types import CHANNEL_ORDER, Channel, Notification


def recipient_preferences(
    connection: Connection[tuple[object, ...]], notification: Notification
) -> tuple[list[Channel], ZoneInfo, dict[str, str] | None]:
    row = connection.execute(
        """SELECT member.channels, member.quiet_hours, home.timezone
           FROM app.members AS member JOIN app.homes AS home ON home.id = member.home_id
           WHERE member.id = %s AND member.home_id = %s AND member.invite_status = 'accepted'""",
        (notification.member_id, notification.home_id),
    ).fetchone()
    if row is None:
        raise LookupError("Accepted notification recipient does not exist in this home")
    raw_channels, raw_quiet, raw_timezone = row
    if not isinstance(raw_channels, list) or not raw_channels:
        raise ValueError("Recipient must have at least one configured notification channel")
    channels: list[Channel] = [delivery_channel(item) for item in cast(list[object], raw_channels)]
    quiet_hours = _quiet_hours(raw_quiet)
    if not isinstance(raw_timezone, str):
        raise ValueError("Home timezone is missing")
    try:
        timezone = ZoneInfo(raw_timezone)
    except ZoneInfoNotFoundError as error:
        raise ValueError("Home timezone is not a valid IANA timezone") from error
    return channels, timezone, quiet_hours


def quiet_end(now: datetime, timezone: ZoneInfo, bounds: dict[str, str] | None) -> datetime | None:
    """Return the next local quiet-hours end while the recipient is quiet."""
    if bounds is None:
        return None
    local_now = now.astimezone(timezone)
    start, end = time.fromisoformat(bounds["start"]), time.fromisoformat(bounds["end"])
    current = local_now.timetz().replace(tzinfo=None)
    quiet = start <= current < end if start < end else current >= start or current < end
    if not quiet:
        return None
    end_date = local_now.date() if current < end else local_now.date() + timedelta(days=1)
    return datetime.combine(end_date, end, timezone).astimezone(UTC)


def delivery_channel(value: object) -> Channel:
    """Validate a channel read from persisted configuration or delivery rows."""
    if value not in CHANNEL_ORDER:
        raise ValueError(f"Unsupported notification channel: {value!r}")
    return value


def _quiet_hours(value: object) -> dict[str, str] | None:
    """Validate the persisted quiet-hours JSON bounds."""
    if value is None:
        return None
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict) or set(cast(dict[object, object], value)) != {
        "start",
        "end",
    }:
        raise ValueError("Stored quiet hours must have start and end local times")
    bounds = cast(dict[str, object], value)
    start, end = bounds["start"], bounds["end"]
    if not isinstance(start, str) or not isinstance(end, str):
        raise ValueError("Stored quiet-hours bounds must be local HH:MM strings")
    for bound in (start, end):
        parsed = time.fromisoformat(bound)
        if parsed.tzinfo is not None or parsed.second or parsed.microsecond:
            raise ValueError("Stored quiet-hours bounds must be local HH:MM strings")
    return {"start": start, "end": end}
