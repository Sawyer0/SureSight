"""Signature and real-Postgres delivery tests for Ring webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from psycopg import connect

from database_settings import DatabaseSettings
from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.jobs.ids import require_ulid
from suresight_core.ring.webhooks import ingest_ring_webhook, verify_ring_signature

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


@pytest.mark.parametrize(
    ("signature", "expected"),
    [
        (None, False),
        ("", False),
        ("sha256=" + "0" * 64, False),
        ("sha256=" + "g" * 64, False),
    ],
)
def test_ring_signature_rejects_invalid_headers(
    signature: str | None,
    expected: bool,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Reject absent, malformed, or mismatched signature headers."""
    body = b'{"data":{"type":"device_online"}}'
    supplied = signature or ""

    key = suresight_test_keys.text("ring-webhook-invalid-header")
    assert verify_ring_signature(body, supplied, key) is expected


def test_ring_signature_accepts_exact_raw_body_hmac(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Accept only the HMAC computed over the exact raw JSON bytes."""
    body = b'{ "data": {"type":"device_online"} }'
    key = suresight_test_keys.text("ring_webhook_signature")
    digest = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()

    assert verify_ring_signature(body, f"sha256={digest}", key)
    assert not verify_ring_signature(body + b" ", f"sha256={digest}", key)


def test_ring_webhook_insert_and_followup_are_idempotent_in_postgres() -> None:
    """Persist one inbox event and job atomically despite repeated delivery."""
    database_url = DatabaseSettings.load().database_url
    request_id = f"webhook-{uuid4()}"
    idempotency_key = f"ring-webhook:{request_id}"
    payload = {
        "meta": {"request_id": request_id, "account_id": "synthetic-ring-account"},
        "data": {"type": "device_online", "id": "synthetic-event"},
    }
    raw_body = json.dumps(payload, separators=(",", ":")).encode()
    fallback_body = b'{"data":{"type":"device_offline"}}'
    fallback_dedupe_key = hashlib.sha256(fallback_body).hexdigest()
    now = datetime.now(UTC)

    try:
        with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
            with connection.transaction():
                assert ingest_ring_webhook(connection, raw_body, now)
            with connection.transaction():
                assert not ingest_ring_webhook(connection, raw_body, now)
            with connection.transaction():
                assert ingest_ring_webhook(connection, fallback_body, now)
            with connection.transaction():
                assert not ingest_ring_webhook(connection, fallback_body, now)
            event_count = connection.execute(
                "SELECT count(*) FROM app.ring_webhook_events WHERE dedupe_key = %s",
                (request_id,),
            ).fetchone()
            job_count = connection.execute(
                "SELECT count(*) FROM app.worker_jobs WHERE idempotency_key = %s",
                (idempotency_key,),
            ).fetchone()
            worker_request_id = connection.execute(
                "SELECT request_id FROM app.worker_jobs WHERE idempotency_key = %s",
                (idempotency_key,),
            ).fetchone()
            fallback_event_count = connection.execute(
                "SELECT count(*) FROM app.ring_webhook_events WHERE dedupe_key = %s",
                (fallback_dedupe_key,),
            ).fetchone()
            fallback_job_count = connection.execute(
                "SELECT count(*) FROM app.worker_jobs WHERE idempotency_key = %s",
                (f"ring-webhook:{fallback_dedupe_key}",),
            ).fetchone()
        assert event_count == (1,)
        assert job_count == (1,)
        assert worker_request_id is not None and isinstance(worker_request_id[0], str)
        assert require_ulid(worker_request_id[0]) == worker_request_id[0]
        assert worker_request_id[0] != request_id
        assert fallback_event_count == (1,)
        assert fallback_job_count == (1,)
    finally:
        with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
            connection.execute(
                "DELETE FROM app.worker_jobs WHERE idempotency_key = %s", (idempotency_key,)
            )
            connection.execute(
                "DELETE FROM app.ring_webhook_events WHERE dedupe_key = %s", (request_id,)
            )
            connection.execute(
                "DELETE FROM app.worker_jobs WHERE idempotency_key = %s",
                (f"ring-webhook:{fallback_dedupe_key}",),
            )
            connection.execute(
                "DELETE FROM app.ring_webhook_events WHERE dedupe_key = %s",
                (fallback_dedupe_key,),
            )


@pytest.mark.parametrize(
    "raw_body",
    [
        b"not-json",
        b"[]",
        b'{"data": {"type": ""}}',
        b'{"meta": {"request_id": 3}, "data": {"type": "device_online"}}',
    ],
)
def test_ring_webhook_rejects_invalid_payload_shape(raw_body: bytes) -> None:
    """Reject malformed JSON or missing/non-string routing fields."""
    now = datetime.now(UTC)
    with (
        connect(DatabaseSettings.load().database_url) as connection,
        pytest.raises(ValueError),
        connection.transaction(),
    ):
        ingest_ring_webhook(connection, raw_body, now)
