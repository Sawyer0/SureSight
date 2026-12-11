"""Real-Postgres coverage for idempotent Ring motion watch look enqueueing."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg import connect
from pydantic import SecretStr
from services.worker.ring_webhook_followups import process_one_ring_webhook_followup
from services.worker.settings import Settings as WorkerSettings

from camera_postgres_support import add_camera, add_watch
from database_settings import DatabaseSettings
from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.ring.crypto import TokenKeyring, encrypt_token
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.webhooks import ingest_ring_webhook


def _ring_settings(suresight_test_keys: SureSightTestKeys) -> RingSettings:
    return RingSettings(
        oauth_client_id=SecretStr("synthetic-client-id"),
        oauth_client_secret=SecretStr("synthetic-client-secret"),
        appstore_hmac_key=suresight_test_keys.secret("ring-appstore-hmac"),
        webhook_signing_key=suresight_test_keys.secret("ring-webhook-signing"),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(suresight_test_keys.base64("ring-token-encryption"))},
        current_key_version=1,
    )


def _worker_settings(suresight_test_keys: SureSightTestKeys, database_url: str) -> WorkerSettings:
    return WorkerSettings(
        database_url=database_url,
        app_alembic_head="020_camera_consent_read_access",
        agent_internal_url="http://agent.invalid",
        agent_internal_token=suresight_test_keys.secret("agent-internal-token"),
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
    )


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_motion_event_enqueues_one_immediate_watch_job_with_source_request_id(
    suresight_test_keys: SureSightTestKeys,
    camera_consented_home: tuple[UUID, UUID, UUID],
) -> None:
    """Assumed: Ring motion webhooks enqueue one idempotent watch job."""
    home_id, *_ = camera_consented_home
    database_url = DatabaseSettings.load().database_url
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    link_id = uuid4()
    ring_account_id = f"motion-account-{uuid4()}"
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    _, access_token = encrypt_token(keyring, link_id, "access", "synthetic-access")
    _, refresh_token = encrypt_token(keyring, link_id, "refresh", "synthetic-refresh")
    event_request_id = new_ulid()
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        connection.execute(
            """INSERT INTO app.ring_links
               (id, home_id, ring_account_id, ring_location_id, status,
                access_token_enc, refresh_token_enc, key_version, access_expires_at)
               VALUES (%s, %s, %s, %s, 'active', %s, %s, 1, %s)""",
            (
                link_id,
                home_id,
                ring_account_id,
                f"motion-location-{link_id}",
                access_token,
                refresh_token,
                now + timedelta(hours=1),
            ),
        )
        device_id = add_camera(connection, home_id)
        ring_device_row = connection.execute(
            "SELECT ring_device_id FROM app.devices WHERE id = %s", (device_id,)
        ).fetchone()
        assert ring_device_row is not None and isinstance(ring_device_row[0], str)
        ring_device_id = ring_device_row[0]
        watch_id = add_watch(
            connection, home_id, device_id, now, expires_at=now + timedelta(days=1)
        )
        payload: dict[str, object] = {
            "meta": {"request_id": event_request_id, "account_id": ring_account_id},
            "data": {
                "type": "motion_detected",
                "id": f"motion-event-{uuid4()}",
                "attributes": {"source": ring_device_id},
            },
        }
        event_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        with connection.transaction():
            assert ingest_ring_webhook(connection, event_body, now)
        event_row = connection.execute(
            "SELECT id FROM app.ring_webhook_events WHERE dedupe_key = %s",
            (event_request_id,),
        ).fetchone()
        assert event_row is not None and isinstance(event_row[0], UUID)
        event_id = event_row[0]
        followup = connection.execute(
            "SELECT request_id FROM app.worker_jobs WHERE idempotency_key = %s",
            (f"ring-webhook:{event_request_id}",),
        ).fetchone()
        assert followup is not None and isinstance(followup[0], str)
        assert followup[0] == event_request_id

    try:
        worker_settings = _worker_settings(suresight_test_keys, database_url)
        assert process_one_ring_webhook_followup(
            worker_settings,
            _ring_settings(suresight_test_keys),
            f"motion-worker-{uuid4()}",
            now,
        )
        with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
            jobs = connection.execute(
                """SELECT run_at, idempotency_key, request_id, payload
                   FROM app.worker_jobs WHERE kind = 'watch'
                     AND idempotency_key = %s""",
                (f"motion:{event_id}:{watch_id}",),
            ).fetchall()
            assert len(jobs) == 1
            assert jobs[0][0] == now
            assert jobs[0][2] == event_request_id
            assert jobs[0][3]["trigger"] == "motion"
            assert jobs[0][3]["event_id"] == str(event_id)

            enqueue_worker_job(
                connection,
                kind="ring_webhook_followup",
                home_id=None,
                payload={"event_id": str(event_id)},
                run_at=now,
                idempotency_key=f"motion-replay:{event_request_id}",
                request_id=event_request_id,
            )
        assert process_one_ring_webhook_followup(
            worker_settings,
            _ring_settings(suresight_test_keys),
            f"motion-worker-{uuid4()}",
            now,
        )
        with connect(database_url) as connection:
            assert connection.execute(
                "SELECT count(*) FROM app.worker_jobs WHERE idempotency_key = %s",
                (f"motion:{event_id}:{watch_id}",),
            ).fetchone() == (1,)
    finally:
        with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
            connection.execute(
                "DELETE FROM app.worker_jobs WHERE idempotency_key LIKE %s",
                (f"%{event_request_id}%",),
            )
            connection.execute("DELETE FROM app.ring_webhook_events WHERE id = %s", (event_id,))
