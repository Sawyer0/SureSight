"""Real-Postgres acceptance coverage for durable camera watches."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from psycopg import connect
from services.worker.camera_contracts import CameraLookRequest, CameraLookResult
from services.worker.camera_schedules import WATCH_MAX_AGE, reconcile_camera_schedules
from services.worker.settings import Settings as WorkerSettings
from services.worker.watch_jobs import dispatch_watch
from services.worker.worker_metrics import WorkerMetrics

from camera_postgres_support import add_camera, add_watch, camera_worker_settings
from database_settings import DatabaseSettings
from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.job_records import WorkerJob


class FixedCameraExecutor:
    def __init__(self, result: CameraLookResult) -> None:
        self.result = result
        self.requests: list[CameraLookRequest] = []

    def look(self, request: CameraLookRequest) -> CameraLookResult:
        self.requests.append(request)
        return self.result


def _watch_job(home_id: UUID, watch_id: UUID, request_id: str | None = None) -> WorkerJob:
    return WorkerJob(
        id=900,
        home_id=home_id,
        kind="watch",
        payload={"watch_id": str(watch_id)},
        attempts=1,
        max_attempts=3,
        request_id=request_id or new_ulid(),
        parent_job_id=None,
        pending_children=0,
    )


def _providers() -> dict[Channel, NotificationProvider]:
    return {}


def test_active_watch_persists_first_look_and_yes_completes_one_time(
    camera_consented_home: tuple[UUID, UUID, UUID],
) -> None:
    home_id, *_ = camera_consented_home
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    dsn = DatabaseSettings.load().database_url
    settings: WorkerSettings = camera_worker_settings(dsn)
    executor = FixedCameraExecutor(
        CameraLookResult(
            outcome="completed",
            summary="The entry is clear.",
            baseline_signature=b"gray-signature",
            crop_digest="sha256:crop-one",
            first_frame_bbox=(0.1, 0.2, 0.8, 0.9),
            answer=" yes ",
        )
    )
    with connect(dsn, autocommit=True, prepare_threshold=None) as connection:
        device_id = add_camera(connection, home_id)
        connection.execute(
            "UPDATE app.devices SET power_source = 'wired' WHERE id = %s", (device_id,)
        )
        watch_id = add_watch(
            connection,
            home_id,
            device_id,
            now - timedelta(minutes=5),
            one_time=True,
        )

        result = dispatch_watch(
            connection,
            _watch_job(home_id, watch_id),
            now,
            executor,
            _providers(),
            settings,
            WorkerMetrics(),
        )

        assert result["status"] == "completed"
        assert len(executor.requests) == 1
        assert executor.requests[0].baseline_signature is None
        assert executor.requests[0].crop_bbox is None
        watch = connection.execute(
            """SELECT status, crop_bbox, last_crop_digest, last_checked_at,
                      start_notified_at FROM app.watches WHERE id = %s""",
            (watch_id,),
        ).fetchone()
        assert watch == (
            "completed",
            [0.1, 0.2, 0.8, 0.9],
            "sha256:crop-one",
            now,
            now,
        )
        baseline = connection.execute(
            "SELECT day_baseline_sig FROM app.devices WHERE id = %s", (device_id,)
        ).fetchone()
        assert baseline == (
            {"encoding": "base64-gray-signature-v1", "value": "Z3JheS1zaWduYXR1cmU="},
        )


def test_paused_watch_and_battery_cap_skip_without_capture(
    camera_consented_home: tuple[UUID, UUID, UUID],
) -> None:
    home_id, *_ = camera_consented_home
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    dsn = DatabaseSettings.load().database_url
    settings: WorkerSettings = camera_worker_settings(dsn)
    executor = FixedCameraExecutor(CameraLookResult("clear", "Clear", None, None, None))
    with connect(dsn, autocommit=True, prepare_threshold=None) as connection:
        device_id = add_camera(connection, home_id)
        paused_id = add_watch(
            connection,
            home_id,
            device_id,
            now - timedelta(minutes=5),
            status="paused",
        )
        paused_result = dispatch_watch(
            connection,
            _watch_job(home_id, paused_id),
            now,
            executor,
            _providers(),
            settings,
            WorkerMetrics(),
        )
        assert paused_result["status"] == "skipped_inactive_watch"
        assert connection.execute(
            "SELECT status FROM app.watches WHERE id = %s", (paused_id,)
        ).fetchone() == ("paused",)

        battery_id = add_watch(
            connection,
            home_id,
            device_id,
            now - timedelta(minutes=4),
        )
        holder_row = connection.execute(
            "SELECT id FROM app.members WHERE home_id = %s AND role = 'holder'",
            (home_id,),
        ).fetchone()
        assert holder_row is not None and isinstance(holder_row[0], UUID)
        holder_id = holder_row[0]
        connection.execute(
            """INSERT INTO app.usage_counters (home_id, member_id, kind, window_start, count)
               VALUES (%s, %s, 'battery_watch', %s, 12)""",
            (home_id, holder_id, now.replace(hour=0, minute=0, second=0, microsecond=0)),
        )
        battery_result = dispatch_watch(
            connection,
            _watch_job(home_id, battery_id),
            now,
            executor,
            _providers(),
            settings,
            WorkerMetrics(),
        )
        assert battery_result["status"] == "skipped_battery_cap"
        assert connection.execute(
            "SELECT last_checked_at FROM app.watches WHERE id = %s", (battery_id,)
        ).fetchone() == (now,)
        assert executor.requests == []


def test_watch_expiry_is_capped_at_seven_days(
    camera_consented_home: tuple[UUID, UUID, UUID],
) -> None:
    home_id, *_ = camera_consented_home
    dsn = DatabaseSettings.load().database_url
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    created = now - timedelta(days=2)
    with connect(dsn, autocommit=True, prepare_threshold=None) as connection:
        device_id = add_camera(connection, home_id)
        watch_id = add_watch(
            connection,
            home_id,
            device_id,
            created,
            expires_at=created + timedelta(days=30),
        )

        reconcile_camera_schedules(connection, now)

        assert connection.execute(
            "SELECT expires_at FROM app.watches WHERE id = %s", (watch_id,)
        ).fetchone() == (created + WATCH_MAX_AGE,)
        assert connection.execute(
            """SELECT count(*) FROM app.worker_jobs WHERE kind = 'watch'
               AND payload ->> 'watch_id' = %s""",
            (str(watch_id),),
        ).fetchone() == (1,)
