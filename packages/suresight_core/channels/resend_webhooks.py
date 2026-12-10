"""Authenticate and apply Resend delivery, bounce, and complaint events."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from typing import cast

from psycopg import Connection
from pydantic import BaseModel, ConfigDict, ValidationError

_MAX_CLOCK_SKEW = timedelta(minutes=5)
_EVENT_STATUS: dict[str, str] = {
    "email.sent": "sending",
    "email.delivered": "sent",
    "email.delivery_delayed": "sending",
    "email.bounced": "failed",
    "email.complained": "failed",
    "email.failed": "failed",
}


class ResendEvent(BaseModel):
    """Validated event envelope delivered by Resend."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str
    created_at: str
    data: dict[str, object]


def apply_resend_webhook(
    connection: Connection[tuple[object, ...]],
    raw_body: bytes,
    headers: dict[str, str],
    secret: str,
    now: datetime,
) -> bool:
    """Verify a raw Svix-signed event, dedupe it, and update delivery state."""
    _require_utc(now)
    _verify_signature(raw_body, headers, secret, now)
    try:
        event = ResendEvent.model_validate_json(raw_body)
    except ValidationError as error:
        raise ValueError("Resend webhook payload has an invalid shape") from error
    if event.type not in _EVENT_STATUS:
        raise ValueError("Resend webhook event type is not supported")
    provider_event_id = headers["svix-id"]
    email_id = event.data.get("email_id")
    provider_message_id = email_id if isinstance(email_id, str) and email_id else None
    status = _EVENT_STATUS[event.type]
    inserted = connection.execute(
        """INSERT INTO app.email_webhook_events
           (provider_event_id, provider_message_id, event_type, normalized_status, received_at)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (provider_event_id) DO NOTHING
           RETURNING provider_event_id""",
        (provider_event_id, provider_message_id, event.type, status, now),
    ).fetchone()
    if inserted is None:
        return False

    if provider_message_id is not None:
        error = event.type if status == "failed" else None
        connection.execute(
            """UPDATE app.deliveries SET status = %s, last_error = %s,
                      sent_at = CASE WHEN %s = 'sent' THEN %s ELSE sent_at END,
                      updated_at = %s
               WHERE channel = 'email' AND provider_message_id = %s""",
            (status, error, status, now, now, provider_message_id),
        )
    if event.type in {"email.bounced", "email.complained"}:
        for address in _recipient_addresses(event.data.get("to")):
            connection.execute(
                """INSERT INTO app.email_suppressions
                   (email_address, reason, provider_event_id, suppressed_at)
                   VALUES (%s, %s, %s, %s)
                   ON CONFLICT (email_address) DO UPDATE SET reason = EXCLUDED.reason,
                       provider_event_id = EXCLUDED.provider_event_id,
                       suppressed_at = EXCLUDED.suppressed_at""",
                (
                    address,
                    "complaint" if event.type == "email.complained" else "bounce",
                    provider_event_id,
                    now,
                ),
            )
    return True


def _verify_signature(raw_body: bytes, headers: dict[str, str], secret: str, now: datetime) -> None:
    event_id = headers.get("svix-id", "")
    timestamp = headers.get("svix-timestamp", "")
    supplied_signatures = headers.get("svix-signature", "")
    if not event_id or not timestamp or not supplied_signatures:
        raise ValueError("Required Svix signature headers are missing")
    try:
        timestamp_seconds = int(timestamp)
        timestamp_time = datetime.fromtimestamp(timestamp_seconds, UTC)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError("Svix timestamp is invalid") from error
    if abs(now - timestamp_time) > _MAX_CLOCK_SKEW:
        raise ValueError("Svix timestamp is outside the allowed clock skew")
    key = _signing_secret(secret)
    signed_content = event_id.encode("utf-8") + b"." + timestamp.encode("ascii") + b"." + raw_body
    expected = hmac.new(key, signed_content, hashlib.sha256).digest()
    encoded = base64.b64encode(expected).decode("ascii")
    candidates = [
        value.split(",", 1)[1]
        for value in supplied_signatures.split()
        if value.startswith("v1,") and "," in value
    ]
    if not any(hmac.compare_digest(encoded, candidate) for candidate in candidates):
        raise ValueError("Resend webhook signature is invalid")


def _signing_secret(secret: str) -> bytes:
    if not secret.startswith("whsec_"):
        raise ValueError("Resend webhook secret must use the whsec_ format")
    try:
        return base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("Resend webhook secret is malformed") from error


def _recipient_addresses(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        values: list[object] = [value]
    elif isinstance(value, list):
        values = cast(list[object], value)
    else:
        return ()
    addresses = [item.strip().lower() for item in values if isinstance(item, str) and "@" in item]
    return tuple(dict.fromkeys(addresses))


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now must be a timezone-aware UTC timestamp")
