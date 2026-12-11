"""Real-Postgres tests for the FastAPI Ring webhook boundary."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import connect
from pydantic import SecretStr
from services.api.main import create_app
from services.api.settings import Settings as ApiSettings

from database_settings import DatabaseSettings
from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.ring.settings import RingSettings

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


def _ring_settings(suresight_test_keys: SureSightTestKeys, signing_key: str) -> RingSettings:
    """Build test-only Ring settings without requiring outbound Ring access."""
    return RingSettings(
        oauth_client_id=SecretStr("synthetic-client-id"),
        oauth_client_secret=SecretStr("synthetic-client-secret"),
        appstore_hmac_key=suresight_test_keys.secret("ring-appstore-hmac"),
        webhook_signing_key=SecretStr(signing_key),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(suresight_test_keys.base64("ring-token-encryption"))},
        current_key_version=1,
    )


@pytest.fixture
def webhook_client(suresight_test_keys: SureSightTestKeys) -> Iterator[tuple[TestClient, str]]:
    """Create the HTTP app and signing key for one real-Postgres webhook test."""
    database_url = DatabaseSettings.load().database_url
    signing_key = suresight_test_keys.text("ring-webhook-signing")
    api_settings = ApiSettings(
        database_url=database_url,
        app_alembic_head="020_camera_consent_read_access",
    )
    app = create_app(api_settings, ring_settings=_ring_settings(suresight_test_keys, signing_key))
    with TestClient(app) as client:
        yield client, signing_key


def _signed_header(body: bytes, signing_key: str) -> str:
    digest = hmac.new(signing_key.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_webhook_route_rejects_bad_signature_before_persisting(
    webhook_client: tuple[TestClient, str],
) -> None:
    """Reject bad signatures before invalid JSON can reach the parser or database."""
    client, _ = webhook_client
    response = client.post(
        "/webhooks/ring",
        content=b"not-json",
        headers={"X-Signature": "sha256=" + "0" * 64},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid Ring webhook signature"


def test_webhook_route_acknowledges_duplicate_deliveries_once(
    webhook_client: tuple[TestClient, str],
) -> None:
    """Return HTTP 200 for both original and duplicate Ring request IDs."""
    client, signing_key = webhook_client
    request_id = f"api-webhook-{uuid4()}"
    body = json.dumps(
        {
            "meta": {"request_id": request_id, "account_id": "synthetic-ring-account"},
            "data": {"type": "device_online", "id": f"event-{uuid4()}"},
        },
        separators=(",", ":"),
    ).encode("utf-8")
    signature = _signed_header(body, signing_key)

    first = client.post("/webhooks/ring", content=body, headers={"X-Signature": signature})
    duplicate = client.post("/webhooks/ring", content=body, headers={"X-Signature": signature})

    assert first.status_code == 200
    assert duplicate.status_code == 200
    database_url = DatabaseSettings.load().database_url
    with connect(database_url) as connection:
        events = connection.execute(
            "SELECT count(*) FROM app.ring_webhook_events WHERE dedupe_key = %s",
            (request_id,),
        ).fetchone()
        jobs = connection.execute(
            "SELECT count(*) FROM app.worker_jobs WHERE idempotency_key = %s",
            (f"ring-webhook:{request_id}",),
        ).fetchone()
        connection.execute(
            "DELETE FROM app.worker_jobs WHERE idempotency_key = %s",
            (f"ring-webhook:{request_id}",),
        )
        connection.execute(
            "DELETE FROM app.ring_webhook_events WHERE dedupe_key = %s", (request_id,)
        )
    assert events == (1,)
    assert jobs == (1,)


def test_webhook_route_rejects_validly_signed_malformed_payload(
    webhook_client: tuple[TestClient, str],
) -> None:
    """Parse only after verification and reject malformed signed data explicitly."""
    client, signing_key = webhook_client
    body = b"not-json"
    response = client.post(
        "/webhooks/ring",
        content=body,
        headers={"X-Signature": _signed_header(body, signing_key)},
    )

    assert response.status_code == 400
