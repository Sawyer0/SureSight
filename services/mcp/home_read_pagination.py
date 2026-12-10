"""Validated opaque cursors for bounded home_read pagination."""

from __future__ import annotations

import base64
import binascii
from datetime import UTC, datetime


def parse_since(value: str | None) -> datetime | None:
    """Parse an optional RFC 3339 lower-bound timestamp."""
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("since must include a timezone")
    return parsed.astimezone(UTC)


def decode_cursor(value: str | None, view: str) -> str | None:
    """Decode one view cursor and reject malformed or oversized tokens."""
    if value is None:
        return None
    if len(value) > 512:
        raise ValueError("cursor is too long")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error) as error:
        raise ValueError("cursor is invalid") from error
    if not decoded or (view in {"changes", "events"} and "|" not in decoded):
        raise ValueError("cursor is invalid for this view")
    return decoded


def decode_time_cursor(value: str | None) -> tuple[datetime | None, str | None]:
    """Decode the timestamp and stable row identifier used by timeline views."""
    if value is None:
        return None, None
    timestamp, separator, row_id = value.partition("|")
    if not separator or not row_id:
        raise ValueError("cursor is invalid for this view")
    parsed = parse_since(timestamp)
    if parsed is None:
        raise ValueError("cursor timestamp is missing")
    return parsed, row_id


def next_cursor(view: str, row: dict[str, object]) -> str:
    """Encode the final visible row's continuation key."""
    if view in {"changes", "events"}:
        timestamp = row.get("created_at", row.get("occurred_at"))
        identifier = row.get("page_id")
        if not isinstance(timestamp, datetime) or not isinstance(identifier, str):
            raise RuntimeError("Timeline row lacks its pagination key")
        value = f"{timestamp.astimezone(UTC).isoformat()}|{identifier}"
    else:
        value = str(row["short_ref"])
    return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")
