"""Verify and persist Ring webhooks with durable worker dispatch."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.jobs.ids import new_ulid, require_ulid
from suresight_core.jobs.worker_jobs import enqueue_worker_job

_SIGNATURE_PATTERN = re.compile(r"^sha256=([0-9a-f]{64})$")


def verify_ring_signature(raw_body: bytes, signature_header: str, signing_key: str) -> bool:
    """Verify Ring's exact raw-body HMAC-SHA256 signature in constant time."""
    if not raw_body or not signing_key:
        return False
    match = _SIGNATURE_PATTERN.fullmatch(signature_header)
    if match is None:
        return False
    expected = hmac.new(signing_key.encode("utf-8"), raw_body, hashlib.sha256).digest()
    supplied = bytes.fromhex(match.group(1))
    return hmac.compare_digest(expected, supplied)


def ingest_ring_webhook(
    connection: Connection[tuple[object, ...]],
    raw_body: bytes,
    received_at: datetime,
) -> bool:
    """Insert one parsed webhook and its follow-up job in the caller's transaction.

    The caller must verify the raw-body signature before invoking this function.
    The inbox row and follow-up job share a Postgres transaction. A duplicate
    returns ``False`` and creates no additional worker job.
    """
    _require_utc(received_at)
    payload = _parse_webhook(raw_body)
    metadata = _object_field(payload, "meta", required=False)
    data = _object_field(payload, "data", required=True)
    if data is None:
        raise ValueError("Ring webhook data must be an object")
    event_type = _required_text(data, "type")
    request_id = _optional_text(metadata, "request_id")
    account_id = _optional_text(metadata, "account_id")
    dedupe_key = request_id or hashlib.sha256(raw_body).hexdigest()
    job_request_id = _worker_request_id(request_id)
    event_id = uuid4()
    with connection.transaction():
        inserted = connection.execute(
            """
            INSERT INTO app.ring_webhook_events (
                id, dedupe_key, event_type, ring_account_id, payload, received_at
            ) VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (dedupe_key) DO NOTHING
            RETURNING id
            """,
            (event_id, dedupe_key, event_type, account_id, Jsonb(payload), received_at),
        ).fetchone()
        if inserted is None:
            return False
        if inserted[0] != event_id:
            raise RuntimeError("Postgres returned an invalid Ring webhook event ID")

        enqueue_worker_job(
            connection,
            kind="ring_webhook_followup",
            payload={"event_id": str(event_id)},
            run_at=received_at,
            request_id=job_request_id,
            idempotency_key=f"ring-webhook:{dedupe_key}",
        )
    return True


def _parse_webhook(raw_body: bytes) -> dict[str, object]:
    """Decode a JSON object while rejecting non-standard numeric constants."""
    try:
        value = json.loads(raw_body, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError("Ring webhook body is not valid JSON") from error
    if not isinstance(value, dict):
        raise ValueError("Ring webhook body must be a JSON object")
    return cast(dict[str, object], value)


def _object_field(
    payload: Mapping[str, object], field: str, *, required: bool
) -> Mapping[str, object] | None:
    """Read one optional or required nested JSON object."""
    value = payload.get(field)
    if value is None and not required:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"Ring webhook {field} must be an object")
    return cast(dict[str, object], value)


def _required_text(payload: Mapping[str, object], field: str) -> str:
    """Read a non-empty string field from an external webhook object."""
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Ring webhook {field} must be a non-empty string")
    return value


def _optional_text(payload: Mapping[str, object] | None, field: str) -> str | None:
    """Read a nullable string field from Ring webhook metadata."""
    if payload is None:
        return None
    value = payload.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Ring webhook {field} must be a non-empty string")
    return value


def _worker_request_id(external_request_id: str | None) -> str:
    """Keep a vendor request ID only when it already meets our ULID contract."""
    if external_request_id is not None:
        try:
            return require_ulid(external_request_id)
        except ValueError:
            # Ring IDs remain the inbox dedupe key; worker correlation uses our ULID.
            pass
    return new_ulid()


def _reject_json_constant(value: str) -> None:
    """Reject NaN and infinity tokens, which JSON does not permit."""
    raise ValueError(f"Invalid JSON numeric constant: {value}")


def _require_utc(value: datetime) -> None:
    """Require explicit UTC timestamps for durable webhook receipt times."""
    if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
        raise ValueError("received_at must be an aware UTC timestamp")
