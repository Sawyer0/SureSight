"""Real-Postgres coverage for Ring worker follow-up and unlink teardown."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import connect
from pydantic import SecretStr
from services.worker.camera_contracts import CameraLookRequest
from services.worker.package_watch_jobs import (
    PackageCropResult,
    PackageSnapshotExecutor,
    dispatch_package_watch,
)
from services.worker.ring_webhook_followups import process_one_ring_webhook_followup
from services.worker.settings import Settings as WorkerSettings
from services.worker.worker_metrics import WorkerMetrics

from database_settings import DatabaseSettings
from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.jobs.job_records import WorkerJob, worker_job_from_row
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.ring.crypto import TokenKeyring, encrypt_token
from suresight_core.ring.home_activity import query_unknown_ring_motion_subtype_counts
from suresight_core.ring.sessions import (
    register_ring_media_session,
    ring_media_session_is_active,
)
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.webhooks import ingest_ring_webhook
from suresight_core.vision.package_detection import PackageDetector

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


@pytest.fixture
def ring_api() -> Iterator[str]:
    """Provide one local Ring status endpoint for device-event integration tests."""

    class RingStatusHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            payload = json.dumps(
                {
                    "data": {
                        "type": "device-status",
                        "attributes": {"online": True},
                    }
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            """Keep request headers and paths out of test output."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), RingStatusHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()
    server.server_close()


def _ring_settings(suresight_test_keys: SureSightTestKeys, api_base_url: str) -> RingSettings:
    """Build local-only Ring settings with matching token encryption material."""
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
        api_base_url=api_base_url,
    )


def _worker_settings(suresight_test_keys: SureSightTestKeys, database_url: str) -> WorkerSettings:
    """Build worker settings with synthetic private-service credentials."""
    return WorkerSettings(
        database_url=database_url,
        app_alembic_head="020_camera_consent_read_access",
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
    )


def _insert_ring_home(
    database_url: str,
    keyring: TokenKeyring,
    now: datetime,
    *,
    online: bool,
) -> tuple[UUID, UUID, UUID, UUID, UUID, str]:
    """Create a user, home, active link, camera, and accepted member for tests."""
    user_id, home_id, link_id, device_id, member_id = (uuid4() for _ in range(5))
    account_id = f"ring-account-{uuid4()}"
    _, access_token_enc = encrypt_token(keyring, link_id, "access", "synthetic-access")
    _, refresh_token_enc = encrypt_token(keyring, link_id, "refresh", "synthetic-refresh")
    with connect(database_url) as connection:
        connection.execute("INSERT INTO app.users (id) VALUES (%s)", (user_id,))
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, 'Ring worker')",
            (home_id, user_id),
        )
        connection.execute(
            """
            INSERT INTO app.members (
                id, home_id, user_id, short_ref, display_name, role, invite_status
            ) VALUES (%s, %s, %s, %s, 'Ring holder', 'holder', 'accepted')
            """,
            (member_id, home_id, user_id, f"member-{member_id}"),
        )
        connection.execute(
            """
            INSERT INTO app.ring_links (
                id, home_id, ring_account_id, ring_location_id, status,
                access_token_enc, refresh_token_enc, key_version, access_expires_at
            ) VALUES (%s, %s, %s, %s, 'active', %s, %s, %s, %s)
            """,
            (
                link_id,
                home_id,
                account_id,
                f"location-{link_id}",
                access_token_enc,
                refresh_token_enc,
                keyring.current_version,
                now + timedelta(hours=1),
            ),
        )
        connection.execute(
            """
            INSERT INTO app.devices (
                id, home_id, ring_device_id, short_ref, name, is_online, is_camera
            ) VALUES (%s, %s, %s, %s, 'Entry camera', %s, TRUE)
            """,
            (device_id, home_id, f"device-{device_id}", f"cam-{device_id}", online),
        )
        connection.execute(
            """INSERT INTO app.ring_device_coverage
               (device_id, home_id, ring_device_id, ring_location_id, coverage_status,
                source_updated_at, refreshed_at)
               VALUES (%s, %s, %s, %s, 'active', %s, %s)""",
            (
                device_id,
                home_id,
                f"device-{device_id}",
                f"location-{link_id}",
                now,
                now,
            ),
        )
    return user_id, home_id, link_id, device_id, member_id, account_id


def _store_event(database_url: str, payload: dict[str, object], now: datetime) -> UUID:
    """Persist a valid webhook and return its durable inbox event ID."""
    metadata_value = payload.get("meta")
    if not isinstance(metadata_value, dict):
        raise ValueError("The test webhook must include metadata")
    metadata = cast(dict[str, object], metadata_value)
    raw_request_id = metadata.get("request_id")
    if not isinstance(raw_request_id, str):
        raise ValueError("The test webhook must include a request ID")
    request_id = raw_request_id
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        with connection.transaction():
            inserted = ingest_ring_webhook(connection, raw_body, now)
        if not inserted:
            raise RuntimeError("A test webhook unexpectedly deduplicated")
        row = connection.execute(
            "SELECT id FROM app.ring_webhook_events WHERE dedupe_key = %s",
            (request_id,),
        ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise RuntimeError("Postgres did not return the test webhook ID")
    return row[0]


def _cleanup(
    database_url: str,
    home_id: UUID,
    user_id: UUID,
    event_id: UUID,
    request_id: str,
) -> None:
    """Remove test-owned webhook state and its cascading home records."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        connection.execute(
            "DELETE FROM app.worker_jobs WHERE idempotency_key = %s",
            (f"ring-webhook:{request_id}",),
        )
        connection.execute("DELETE FROM app.ring_webhook_events WHERE id = %s", (event_id,))
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def test_app_integration_removed_wipes_tokens_cancels_jobs_and_ends_sessions(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Unlink teardown updates link, active sessions, and queued camera work atomically."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    user_id, home_id, link_id, device_id, member_id, account_id = _insert_ring_home(
        database_url, keyring, now, online=True
    )
    session_id = uuid4()
    request_id = f"unlink-{uuid4()}"
    payload: dict[str, object] = {
        "meta": {"request_id": request_id, "account_id": account_id},
        "data": {"type": "app_integration_removed", "id": f"event-{uuid4()}"},
    }
    event_id = _store_event(database_url, payload, now)
    try:
        with (
            connect(database_url, autocommit=True, prepare_threshold=None) as connection,
            connection.transaction(),
        ):
            register_ring_media_session(
                connection,
                session_id,
                link_id,
                device_id,
                now + timedelta(minutes=5),
                now,
            )
            enqueue_worker_job(
                connection,
                kind="camera_look",
                payload={"device_id": str(device_id)},
                run_at=now,
                home_id=home_id,
                idempotency_key=f"camera-look:{uuid4()}",
            )
            enqueue_worker_job(
                connection,
                kind="sweep_aggregate",
                payload={"home_id": str(home_id)},
                run_at=now,
                home_id=home_id,
                idempotency_key=f"sweep-aggregate:{uuid4()}",
            )
            for status in ("active", "paused"):
                connection.execute(
                    """
                INSERT INTO app.watches (
                    id, home_id, device_id, created_by_member_id, question, expires_at, status
                ) VALUES (%s, %s, %s, %s, 'Check the entry', %s, %s)
                """,
                    (uuid4(), home_id, device_id, member_id, now + timedelta(days=1), status),
                )
            assert ring_media_session_is_active(connection, session_id, now)
        worker_settings = _worker_settings(suresight_test_keys, database_url)
        processed = process_one_ring_webhook_followup(
            worker_settings,
            _ring_settings(suresight_test_keys, "https://ring.invalid"),
            "ring-worker-test",
            now,
        )

        assert processed
        with connect(database_url) as connection:
            link = connection.execute(
                """
                SELECT status, access_token_enc, refresh_token_enc
                FROM app.ring_links WHERE id = %s
                """,
                (link_id,),
            ).fetchone()
            session = connection.execute(
                "SELECT status, ended_at FROM app.ring_media_sessions WHERE id = %s",
                (session_id,),
            ).fetchone()
            jobs = connection.execute(
                """
                SELECT kind, status FROM app.worker_jobs
                WHERE home_id = %s AND kind IN ('camera_look', 'sweep_aggregate')
                ORDER BY kind
                """,
                (home_id,),
            ).fetchall()
            watches = connection.execute(
                "SELECT status FROM app.watches WHERE home_id = %s ORDER BY status", (home_id,)
            ).fetchall()
            event = connection.execute(
                "SELECT processed_at FROM app.ring_webhook_events WHERE id = %s", (event_id,)
            ).fetchone()
            assert not ring_media_session_is_active(connection, session_id, now)
        assert link == ("unlinked", None, None)
        assert session is not None and session[0] == "terminated" and session[1] is not None
        assert jobs == [("camera_look", "skipped"), ("sweep_aggregate", "skipped")]
        assert watches == [("canceled",), ("canceled",)]
        assert event is not None and event[0] == now
    finally:
        _cleanup(database_url, home_id, user_id, event_id, request_id)


def test_app_integration_added_is_a_known_completed_event(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """OpenSpec ring-event-ingestion: acknowledge Ring integration-added events."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    request_id = f"integration-added-{uuid4()}"
    account_id = f"account-{uuid4()}"
    payload: dict[str, object] = {
        "meta": {"request_id": request_id, "account_id": account_id},
        "data": {
            "type": "app_integration_added",
            "id": f"event-{uuid4()}",
            "attributes": {"source": account_id, "timestamp": int(now.timestamp() * 1000)},
        },
    }
    event_id = _store_event(database_url, payload, now)
    settings = _worker_settings(suresight_test_keys, database_url)
    try:
        processed = process_one_ring_webhook_followup(
            settings,
            _ring_settings(suresight_test_keys, "https://ring.invalid"),
            "ring-worker-test",
            now,
        )
        assert processed
        with connect(database_url) as connection:
            event = connection.execute(
                "SELECT processed_at FROM app.ring_webhook_events WHERE id = %s", (event_id,)
            ).fetchone()
        assert event is not None and event[0] is not None
    finally:
        _cleanup(database_url, uuid4(), uuid4(), event_id, request_id)


def test_device_online_event_refreshes_camera_status_from_ring(
    suresight_test_keys: SureSightTestKeys,
    ring_api: str,
) -> None:
    """Refresh device status from the authenticated Ring API before updating Postgres."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    user_id, home_id, _link_id, device_id, _member_id, account_id = _insert_ring_home(
        database_url, keyring, now, online=False
    )
    request_id = f"device-online-{uuid4()}"
    source = f"device-{device_id}"
    payload: dict[str, object] = {
        "meta": {"request_id": request_id, "account_id": account_id},
        "data": {
            "type": "device_online",
            "id": f"event-{uuid4()}",
            "attributes": {"source": source},
        },
    }
    event_id = _store_event(database_url, payload, now)
    try:
        processed = process_one_ring_webhook_followup(
            _worker_settings(suresight_test_keys, database_url),
            _ring_settings(suresight_test_keys, ring_api),
            "ring-worker-test",
            now,
        )
        assert processed
        with connect(database_url) as connection:
            status = connection.execute(
                "SELECT is_online, last_seen_at FROM app.devices WHERE id = %s",
                (device_id,),
            ).fetchone()
            event = connection.execute(
                "SELECT processed_at FROM app.ring_webhook_events WHERE id = %s", (event_id,)
            ).fetchone()
        assert status is not None and status[0] is True and status[1] is not None
        assert event is not None and event[0] == now
    finally:
        _cleanup(database_url, home_id, user_id, event_id, request_id)


def test_unknown_ring_event_preserves_exact_activity_context(
    suresight_test_keys: SureSightTestKeys,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ring-event-ingestion: preserve unknown Ring event and subtype facts verbatim."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    user_id, home_id, _link_id, device_id, _member_id, account_id = _insert_ring_home(
        database_url, keyring, now, online=True
    )
    request_id = f"unknown-event-{uuid4()}"
    source = f"device-{device_id}"
    provider_timestamp = "2026-12-11T18:42:13+00:00"
    provider_event_id = f"opaque-{uuid4()}"
    event_subtype = "new-provider-label/v2"
    payload: dict[str, object] = {
        "meta": {"request_id": request_id, "account_id": account_id},
        "data": {
            "type": "new_provider_event",
            "id": provider_event_id,
            "attributes": {
                "source": source,
                "sub_type": event_subtype,
                "timestamp": provider_timestamp,
            },
        },
    }
    event_id = _store_event(database_url, payload, now)
    try:
        assert process_one_ring_webhook_followup(
            _worker_settings(suresight_test_keys, database_url),
            _ring_settings(suresight_test_keys, "https://ring.invalid"),
            "ring-worker-test",
            now,
        )
        with connect(database_url) as connection:
            activity = connection.execute(
                """SELECT home_id, device_id, event_type, event_subtype,
                          provider_event_id, provider_request_id, provider_device_id,
                          provider_timestamp, occurred_at, received_at
                   FROM app.home_activity_events WHERE ring_webhook_event_id = %s""",
                (event_id,),
            ).fetchone()
            job = connection.execute(
                "SELECT status, result FROM app.worker_jobs WHERE idempotency_key = %s",
                (f"ring-webhook:{request_id}",),
            ).fetchone()
        assert activity == (
            home_id,
            device_id,
            "new_provider_event",
            event_subtype,
            provider_event_id,
            request_id,
            source,
            provider_timestamp,
            datetime.fromisoformat(provider_timestamp),
            now,
        )
        assert job is not None and job[0] == "completed"
        assert "worker_ring_webhook_unknown_event_type" in caplog.text
    finally:
        _cleanup(database_url, home_id, user_id, event_id, request_id)


def test_button_press_is_retained_as_a_distinct_doorbell_event(
    suresight_test_keys: SureSightTestKeys,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OpenSpec ring-event-ingestion: retain button presses without motion inference."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    user_id, home_id, _link_id, device_id, _member_id, account_id = _insert_ring_home(
        database_url, keyring, now, online=True
    )
    request_id = f"button-press-{uuid4()}"
    caplog.set_level(logging.INFO, logger="suresight_core.ring.webhook_followups")
    payload: dict[str, object] = {
        "meta": {"request_id": request_id, "account_id": account_id},
        "data": {
            "type": "button_press",
            "id": f"opaque-button-event-{uuid4()}",
            "attributes": {"source": f"device-{device_id}"},
        },
    }
    event_id = _store_event(database_url, payload, now)
    try:
        assert process_one_ring_webhook_followup(
            _worker_settings(suresight_test_keys, database_url),
            _ring_settings(suresight_test_keys, "https://ring.invalid"),
            "ring-worker-test",
            now,
        )
        with connect(database_url) as connection:
            activity = connection.execute(
                """SELECT event_type, event_subtype, device_id
                   FROM app.home_activity_events WHERE ring_webhook_event_id = %s""",
                (event_id,),
            ).fetchone()
            result = connection.execute(
                "SELECT status, result FROM app.worker_jobs WHERE idempotency_key = %s",
                (f"ring-webhook:{request_id}",),
            ).fetchone()
        assert activity == ("button_press", None, device_id)
        assert result == (
            "completed",
            {"doorbell_event_recorded": True, "event_type": "button_press"},
        )
        assert "worker_ring_webhook_unknown_event_type" not in caplog.text
        assert "worker_ring_webhook_doorbell_event_recorded" in caplog.text
    finally:
        _cleanup(database_url, home_id, user_id, event_id, request_id)


def test_motion_subtype_labels_are_durably_queryable_and_bounded(
    suresight_test_keys: SureSightTestKeys,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OpenSpec ring-event-ingestion: count exact unknown labels without metric labels."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    user_id, home_id, _link_id, device_id, _member_id, account_id = _insert_ring_home(
        database_url, keyring, now, online=True
    )
    request_ids: list[str] = []
    event_ids: list[UUID] = []
    unknown_labels = [f"provider-label/{uuid4()}", f"provider-label/{uuid4()}"]
    test_subtypes: list[str | None] = ["human", None, *unknown_labels]
    metrics = WorkerMetrics()
    try:
        for subtype in test_subtypes:
            request_id = f"subtype-observation-{uuid4()}"
            request_ids.append(request_id)
            attributes: dict[str, object] = {
                "source": f"device-{device_id}",
                "timestamp": now.isoformat(),
            }
            if subtype is not None:
                attributes["sub_type"] = subtype
            payload: dict[str, object] = {
                "meta": {"request_id": request_id, "account_id": account_id},
                "data": {
                    "type": "motion_detected",
                    "id": f"opaque-motion-event-{uuid4()}",
                    "attributes": attributes,
                },
            }
            event_ids.append(_store_event(database_url, payload, now))

        for _event_id in event_ids:
            assert process_one_ring_webhook_followup(
                _worker_settings(suresight_test_keys, database_url),
                _ring_settings(suresight_test_keys, "https://ring.invalid"),
                "ring-worker-test",
                now,
                metrics,
            )

        with connect(database_url) as connection:
            counts = query_unknown_ring_motion_subtype_counts(connection)
            event_rows = connection.execute(
                """SELECT event_subtype FROM app.home_activity_events
                   WHERE ring_webhook_event_id = ANY(%s::uuid[])""",
                (event_ids,),
            ).fetchall()

        assert all(counts[label] == 1 for label in unknown_labels)
        assert sorted(row[0] for row in event_rows if row[0] is not None) == sorted(
            ["human", *unknown_labels]
        )
        unknown_records = [
            record
            for record in caplog.records
            if record.getMessage() == "worker_ring_webhook_unknown_subtype"
        ]
        logged_labels = [record.__dict__.get("event_subtype") for record in unknown_records]
        assert all(isinstance(label, str) for label in logged_labels)
        assert sorted(cast(list[str], logged_labels)) == sorted(unknown_labels)
        assert metrics.snapshot()["ring_unknown_subtypes_total"] == len(unknown_labels)
        assert "ring_unknown_subtype_labels" not in metrics.snapshot()
    finally:
        for event_id, request_id in zip(event_ids, request_ids, strict=True):
            _cleanup(database_url, home_id, user_id, event_id, request_id)


def test_motion_subtypes_reach_watch_package_and_visual_routes(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """OpenSpec tasks 1.2 and 2.2: retain exact subtype across feature routing."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    user_id, home_id, _link_id, device_id, member_id, account_id = _insert_ring_home(
        database_url, keyring, now, online=True
    )
    watch_id = uuid4()
    request_ids: list[str] = []
    event_ids: list[UUID] = []
    subtypes: list[str | None] = [
        "human",
        "motion",
        f"provider-added/{uuid4()}",
        "other_motion",
        "vehicle",
        None,
    ]
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        connection.execute(
            """UPDATE app.devices SET package_watch_enabled = TRUE,
                      package_watch_enabled_at = %s,
                      human_event_check_enabled = TRUE,
                      vehicle_event_check_enabled = TRUE
               WHERE id = %s""",
            (now, device_id),
        )
        for purpose in ("look_in", "virtual_sensors"):
            connection.execute(
                """INSERT INTO app.home_consents
                   (home_id, member_id, purpose, accepted_at, channel, consent_text_version,
                    actor_role, actor_is_person_at_home)
                   VALUES (%s, %s, %s, %s, 'app', 'ring-routing-test-v1',
                           'holder', FALSE)""",
                (home_id, member_id, purpose, now),
            )
        connection.execute(
            """INSERT INTO app.watches
               (id, home_id, device_id, created_by_member_id, question, expires_at, status)
               VALUES (%s, %s, %s, %s, 'Check the entry', %s, 'active')""",
            (watch_id, home_id, device_id, member_id, now + timedelta(days=1)),
        )

    try:
        for subtype in subtypes:
            request_id = f"motion-route-{uuid4()}"
            request_ids.append(request_id)
            event_ids.append(
                _store_motion_event(
                    database_url,
                    account_id,
                    device_id,
                    request_id,
                    now,
                    subtype,
                )
            )

        for _event_id in event_ids:
            assert process_one_ring_webhook_followup(
                _worker_settings(suresight_test_keys, database_url),
                _ring_settings(suresight_test_keys, "https://ring.invalid"),
                "ring-worker-test",
                now,
            )

        with connect(database_url) as connection:
            rows = connection.execute(
                """SELECT kind, payload->>'event_id', payload->>'event_subtype',
                          payload->>'event_feature', id, home_id, payload, attempts,
                          max_attempts, request_id, parent_job_id, pending_children, traceparent
                   FROM app.worker_jobs
                   WHERE home_id = %s AND kind IN ('watch', 'package_watch', 'camera_event_check')
                     AND payload->>'event_id' = ANY(%s::text[])""",
                (home_id, [str(event_id) for event_id in event_ids]),
            ).fetchall()

            by_event: dict[str, list[tuple[str, str | None, str | None]]] = {}
            package_jobs_to_skip: list[WorkerJob] = []
            for row in rows:
                kind, raw_event_id, subtype, feature = row[:4]
                assert isinstance(kind, str) and isinstance(raw_event_id, str)
                by_event.setdefault(raw_event_id, []).append((kind, subtype, feature))
                if kind == "package_watch" and subtype in {"other_motion", "vehicle"}:
                    names = (
                        "kind",
                        "payload",
                        "id",
                        "home_id",
                        "attempts",
                        "max_attempts",
                        "request_id",
                        "parent_job_id",
                        "pending_children",
                        "traceparent",
                    )
                    package_jobs_to_skip.append(
                        worker_job_from_row(
                            dict(zip(names, (row[0], row[6], *row[4:6], *row[7:]), strict=True))
                        )
                    )

        assert len(by_event) == len(event_ids)
        for event_id, subtype in zip(event_ids, subtypes, strict=True):
            event_rows = by_event[str(event_id)]
            assert ("watch", subtype, None) in event_rows
            assert ("package_watch", subtype, None) in event_rows
            expected_visual = (
                [("camera_event_check", subtype, subtype)]
                if subtype in {"human", "vehicle"}
                else []
            )
            assert [row for row in event_rows if row[0] == "camera_event_check"] == expected_visual

        class NoPackageCapture:
            def capture_package_crop(self, _request: CameraLookRequest) -> PackageCropResult:
                raise AssertionError("Irrelevant Ring subtype reached package capture")

        assert len(package_jobs_to_skip) == 2
        with connect(database_url) as connection:
            for package_job in package_jobs_to_skip:
                result = dispatch_package_watch(
                    connection,
                    package_job,
                    now,
                    _worker_settings(suresight_test_keys, database_url),
                    cast(PackageSnapshotExecutor, NoPackageCapture()),
                    cast(PackageDetector, object()),
                )
                assert result == {"status": "skipped_package_subtype"}

        with connect(database_url, autocommit=True) as connection:
            connection.execute(
                "UPDATE app.ring_device_coverage SET coverage_status = 'lapsed' "
                "WHERE device_id = %s",
                (device_id,),
            )
        uncovered_request_id = f"motion-uncovered-{uuid4()}"
        request_ids.append(uncovered_request_id)
        uncovered_event_id = _store_motion_event(
            database_url,
            account_id,
            device_id,
            uncovered_request_id,
            now,
            "human",
        )
        event_ids.append(uncovered_event_id)
        assert process_one_ring_webhook_followup(
            _worker_settings(suresight_test_keys, database_url),
            _ring_settings(suresight_test_keys, "https://ring.invalid"),
            "ring-worker-test",
            now,
        )
        with connect(database_url) as connection:
            uncovered_jobs = connection.execute(
                """SELECT count(*) FROM app.worker_jobs
                   WHERE home_id = %s AND kind IN ('watch', 'package_watch', 'camera_event_check')
                     AND payload->>'event_id' = %s""",
                (home_id, str(uncovered_event_id)),
            ).fetchone()
        assert uncovered_jobs == (0,)
    finally:
        for event_id, request_id in zip(event_ids, request_ids, strict=True):
            _cleanup(database_url, home_id, user_id, event_id, request_id)


def test_package_followups_stop_after_three_motion_ended_pairs(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """OpenSpec package-waiting: three follow-up pairs produce six durable looks max."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    user_id, home_id, _link_id, device_id, _member_id, account_id = _insert_ring_home(
        database_url, keyring, now, online=True
    )
    incident_id = uuid4()
    request_ids: list[str] = []
    event_ids: list[UUID] = []
    try:
        with connect(database_url, autocommit=True) as connection:
            connection.execute(
                """UPDATE app.devices SET package_watch_enabled = TRUE,
                          package_watch_enabled_at = %s,
                          package_present = TRUE, package_incident_id = %s,
                          package_followup_pair_count = 0
                   WHERE id = %s""",
                (now, incident_id, device_id),
            )
        for event_index in range(4):
            request_id = f"motion-ended-{uuid4()}"
            request_ids.append(request_id)
            payload: dict[str, object] = {
                "meta": {"request_id": request_id, "account_id": account_id},
                "data": {
                    "type": "motion_ended",
                    "id": f"motion-ended-event-{uuid4()}",
                    "attributes": {
                        "source": f"device-{device_id}",
                        "timestamp": (now + timedelta(seconds=event_index * 40)).isoformat(),
                    },
                },
            }
            event_id = _store_event(database_url, payload, now)
            event_ids.append(event_id)
            assert process_one_ring_webhook_followup(
                _worker_settings(suresight_test_keys, database_url),
                _ring_settings(suresight_test_keys, "https://ring.invalid"),
                "ring-worker-test",
                now,
            )

        with connect(database_url) as connection:
            jobs = connection.execute(
                """SELECT payload->>'event_id', payload->>'pair_number',
                          payload->>'look_number', run_at
                   FROM app.worker_jobs
                   WHERE home_id = %s AND kind = 'package_watch'
                     AND payload->>'trigger' = 'package_followup'
                     AND payload->>'incident_id' = %s
                   ORDER BY payload->>'pair_number', payload->>'look_number'""",
                (home_id, str(incident_id)),
            ).fetchall()
            package_state = connection.execute(
                """SELECT package_followup_pair_count, package_present
                   FROM app.devices WHERE id = %s""",
                (device_id,),
            ).fetchone()

        assert len(jobs) == 6
        assert package_state == (3, True)
        grouped: dict[str, list[tuple[str, datetime]]] = {}
        for raw_event_id, _pair, raw_look, run_at in jobs:
            assert isinstance(raw_event_id, str) and isinstance(run_at, datetime)
            assert isinstance(raw_look, str)
            grouped.setdefault(raw_event_id, []).append((raw_look, run_at))
        assert len(grouped) == 3
        for look_rows in grouped.values():
            assert sorted(row[0] for row in look_rows) == ["1", "2"]
            assert look_rows[1][1] - look_rows[0][1] == timedelta(seconds=30)
    finally:
        for event_id, request_id in zip(event_ids, request_ids, strict=True):
            _cleanup(database_url, home_id, user_id, event_id, request_id)


def _store_motion_event(
    database_url: str,
    account_id: str,
    device_id: UUID,
    request_id: str,
    now: datetime,
    subtype: str | None,
) -> UUID:
    """Store one typed or subtype-less motion event for routing integration tests."""
    attributes: dict[str, object] = {
        "source": f"device-{device_id}",
        "timestamp": now.isoformat(),
    }
    if subtype is not None:
        attributes["sub_type"] = subtype
    payload: dict[str, object] = {
        "meta": {"request_id": request_id, "account_id": account_id},
        "data": {
            "type": "motion_detected",
            "id": f"opaque-motion-event-{uuid4()}",
            "attributes": attributes,
        },
    }
    return _store_event(database_url, payload, now)


@pytest.mark.parametrize(
    ("event_type", "sub_type", "ring_status", "expected_status"),
    [
        ("subscription_activated", "paid", "active", "active"),
        ("subscription_activated", "trial", "active", "trialing"),
        ("subscription_deactivated", "paid", "inactive", "lapsed"),
    ],
)
def test_subscription_webhook_reconciles_authoritative_ring_snapshot(
    suresight_test_keys: SureSightTestKeys,
    event_type: str,
    sub_type: str,
    ring_status: str,
    expected_status: str,
) -> None:
    """Subscription webhook triggers read-back and persists the location entitlement."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    user_id, home_id, _link_id, _device_id, _member_id, account_id = _insert_ring_home(
        database_url, keyring, now, online=True
    )
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT ring_location_id FROM app.ring_links WHERE home_id = %s", (home_id,)
        ).fetchone()
    if row is None or not isinstance(row[0], str):
        raise RuntimeError("The test Ring location was not persisted")
    location_id = row[0]
    paths: list[str] = []
    authorization_headers: list[str | None] = []

    class RingBillingHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            paths.append(self.path)
            authorization_headers.append(self.headers.get("Authorization"))
            payload = json.dumps(
                {
                    "data": [
                        {
                            "type": "subscriptions",
                            "id": "subscription-test",
                            "attributes": {
                                "sub_type": sub_type,
                                "status": ring_status,
                                "plan_id": "test-plan" if sub_type == "paid" else None,
                            },
                            "relationships": {
                                "devices": {"data": []},
                                "locations": {"data": [{"type": "location", "id": location_id}]},
                            },
                        }
                    ]
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            """Keep request headers and paths out of test output."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), RingBillingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    api_base_url = f"http://127.0.0.1:{server.server_port}"
    request_id = f"subscription-{uuid4()}"
    payload: dict[str, object] = {
        "meta": {"request_id": request_id, "account_id": account_id},
        "data": {"type": event_type, "id": f"event-{uuid4()}"},
    }
    event_id = _store_event(database_url, payload, now)
    try:
        processed = process_one_ring_webhook_followup(
            _worker_settings(suresight_test_keys, database_url),
            _ring_settings(suresight_test_keys, api_base_url),
            "ring-worker-test",
            now,
        )
        with connect(database_url) as connection:
            status = connection.execute(
                "SELECT subscription_status FROM app.homes WHERE id = %s", (home_id,)
            ).fetchone()
            event = connection.execute(
                "SELECT processed_at FROM app.ring_webhook_events WHERE id = %s", (event_id,)
            ).fetchone()
            job = connection.execute(
                "SELECT status, result FROM app.worker_jobs WHERE idempotency_key = %s",
                (f"ring-webhook:{request_id}",),
            ).fetchone()
        assert processed
        assert status == (expected_status,)
        assert event == (now,)
        assert job is not None and job[0] == "completed"
        assert paths == ["/v1/accounts/me/subscriptions"]
        assert authorization_headers == ["Bearer synthetic-access"]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        _cleanup(database_url, home_id, user_id, event_id, request_id)


def test_malformed_followup_payload_releases_lease_for_retry(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Malformed job payloads fail the claimed job instead of stranding its lease."""
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    idempotency_key = f"malformed-ring-followup-{uuid4()}"
    with (
        connect(database_url, autocommit=True, prepare_threshold=None) as connection,
        connection.transaction(),
    ):
        enqueue_worker_job(
            connection,
            kind="ring_webhook_followup",
            payload={},
            run_at=now,
            idempotency_key=idempotency_key,
        )
    try:
        processed = process_one_ring_webhook_followup(
            _worker_settings(suresight_test_keys, database_url),
            _ring_settings(suresight_test_keys, "https://ring.invalid"),
            "ring-worker-test",
            now,
        )
        with connect(database_url) as connection:
            state = connection.execute(
                """
                SELECT status, locked_by, lease_until, last_error
                FROM app.worker_jobs WHERE idempotency_key = %s
                """,
                (idempotency_key,),
            ).fetchone()
        assert processed
        assert state == ("queued", None, None, "ring_webhook_followup_failed")
    finally:
        with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
            connection.execute(
                "DELETE FROM app.worker_jobs WHERE idempotency_key = %s", (idempotency_key,)
            )
