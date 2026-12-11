"""Durable non-identifying package snapshot classification jobs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, cast
from uuid import UUID

from psycopg import Connection
from services.worker.camera_contracts import CameraLookRequest
from services.worker.camera_job_queue import enqueue_once
from services.worker.settings import Settings
from services.worker.watch_state import (
    WatchLimitReached,
    baseline_bytes,
    bbox,
    consume_battery_look,
    required_string,
)

from suresight_core.alexa.smart_home_store import update_virtual_sensor
from suresight_core.checkins.consent import virtual_sensor_consent_active
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.vision.encryption_modes import metadata_only_media_status
from suresight_core.vision.package_detection import PackageClassification, PackageDetector

_MOTION_COOLDOWN = timedelta(seconds=60)
_UNCONFIRMED_LIMIT = timedelta(hours=24)
_QUALITY_FAILURES = frozenset({"CAMERA_CANT_SEE", "CAMERA_MOVED"})


def reconcile_package_watch_jobs(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    """Schedule consented, configured wired camera crops every 15 minutes."""
    _require_utc(now)
    rows = connection.execute(
        """SELECT device.id, device.home_id
           FROM app.devices AS device
           WHERE device.package_watch_enabled IS TRUE
             AND device.package_crop_bbox IS NOT NULL
             AND device.power_source = 'wired'
             AND device.is_online IS TRUE
           ORDER BY device.home_id, device.id"""
    ).fetchall()
    bucket = int(now.timestamp()) // 900
    inserted = 0
    consent_by_home: dict[UUID, bool] = {}
    for device_id, home_id in rows:
        if not isinstance(device_id, UUID) or not isinstance(home_id, UUID):
            raise RuntimeError("Postgres returned an invalid scheduled package camera")
        if home_id not in consent_by_home:
            consent_by_home[home_id] = virtual_sensor_consent_active(connection, home_id)
        has_consent = consent_by_home[home_id]
        if not has_consent:
            continue
        inserted += enqueue_once(
            connection,
            kind="package_watch",
            home_id=home_id,
            payload={"device_id": str(device_id), "trigger": "scheduled"},
            run_at=now,
            idempotency_key=f"package-schedule:{device_id}:{bucket}",
        )
    return inserted


@dataclass(frozen=True, slots=True)
class PackageCropResult:
    """One quality-gated, cropped frame held only in worker memory."""

    outcome: str
    crop_digest: str | None
    frame: bytes | None


class PackageSnapshotExecutor(Protocol):
    """Capture and crop one eligible Ring camera frame without persisting it."""

    def capture_package_crop(self, request: CameraLookRequest) -> PackageCropResult:
        """Return a quality result, crop digest, and in-memory crop bytes."""
        ...


@dataclass(frozen=True, slots=True)
class _PackageCamera:
    id: UUID
    home_id: UUID
    ring_device_id: str
    power_source: str
    is_online: bool
    encryption_mode: str
    enabled: bool
    crop_bbox: tuple[float, float, float, float] | None
    baseline_signature: bytes | None
    crop_digest: str | None
    package_present: bool
    consecutive_clear: int
    last_confirmed_at: datetime | None
    last_motion_look_at: datetime | None
    last_look_outcome: str | None
    watch_enabled_at: datetime | None
    last_look_at: datetime | None
    timezone: str


def dispatch_package_watch(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    executor: PackageSnapshotExecutor,
    detector: PackageDetector,
) -> dict[str, object]:
    """Run one eligible crop check while holding state on any uncertain result."""
    _require_utc(now)
    if job.home_id is None:
        raise ValueError("Package watch job has no home")
    device_id = _payload_device_id(job)
    trigger = _trigger(job)
    if not virtual_sensor_consent_active(connection, job.home_id):
        return {"status": "skipped_consent_revoked"}
    camera, skipped = _prepare_package_camera(connection, device_id, job.home_id, trigger, now)
    if skipped is not None:
        return {"status": skipped}
    if camera is None:
        raise RuntimeError("Package camera preparation returned no camera or skip status")
    request = CameraLookRequest(
        home_id=camera.home_id,
        device_id=camera.id,
        ring_device_id=camera.ring_device_id,
        power_source=camera.power_source,
        question=None,
        crop_bbox=camera.crop_bbox,
        baseline_signature=camera.baseline_signature,
        previous_crop_digest=camera.crop_digest,
        request_id=job.request_id,
    )
    crop = executor.capture_package_crop(request)
    classification, status = _classify_package_crop(
        connection, camera, crop, trigger, now, detector
    )
    if classification is None:
        return {"status": status}
    package_present, clear_count = _persist_classification(
        connection, camera, crop, classification, now
    )
    with connection.transaction():
        if virtual_sensor_consent_active(connection, camera.home_id):
            _update_home_sensor(connection, camera.home_id, now, job.request_id)
    return {
        "status": "classified",
        "classification": classification.value,
        "camera_package_present": package_present,
        "consecutive_clear": clear_count,
    }


def _prepare_package_camera(
    connection: Connection[tuple[object, ...]],
    device_id: UUID,
    home_id: UUID,
    trigger: str,
    now: datetime,
) -> tuple[_PackageCamera | None, str | None]:
    """Check eligibility and reserve motion/battery limits before capturing."""
    with connection.transaction():
        camera = _load_package_camera(connection, device_id, home_id)
        skipped = _eligibility_status(camera, trigger)
        if skipped is not None:
            if camera.enabled:
                _mark_unconfirmed_if_due(connection, camera, now)
            if skipped == "skipped_last_look_quality_failure":
                _clear_stale_quality_failure(connection, camera, now)
            return None, skipped
        if (
            trigger == "motion"
            and camera.last_motion_look_at is not None
            and now < camera.last_motion_look_at + _MOTION_COOLDOWN
        ):
            return None, "skipped_motion_cooldown"
        if camera.power_source == "battery":
            try:
                consume_battery_look(connection, camera.home_id, camera.id, camera.timezone, now)
            except WatchLimitReached:
                _mark_unconfirmed_if_due(connection, camera, now)
                return None, "skipped_battery_cap"
        if trigger == "motion":
            connection.execute(
                """UPDATE app.devices SET package_last_motion_look_at = %s, updated_at = %s
                   WHERE id = %s AND home_id = %s""",
                (now, now, camera.id, camera.home_id),
            )
        return camera, None


def _classify_package_crop(
    connection: Connection[tuple[object, ...]],
    camera: _PackageCamera,
    crop: PackageCropResult,
    trigger: str,
    now: datetime,
    detector: PackageDetector,
) -> tuple[PackageClassification | None, str]:
    """Apply OpenCV gates before Rekognition and Nova Lite classification."""
    if crop.outcome in _QUALITY_FAILURES:
        _record_look_result(connection, camera, now, crop, crop.outcome)
        return None, crop.outcome.lower()
    unchanged = crop.outcome == "clear_no_change" or (
        crop.crop_digest is not None and crop.crop_digest == camera.crop_digest
    )
    if unchanged:
        _record_look_result(connection, camera, now, crop, "UNCHANGED")
        return None, "skipped_unchanged_crop"
    if crop.outcome != "clear" or crop.frame is None or crop.crop_digest is None:
        _record_look_result(connection, camera, now, crop, "UNCLEAR")
        _mark_unconfirmed_if_due(connection, camera, now)
        return None, "held_unclear"
    try:
        classification = detector.classify(
            crop.frame,
            package_delivery=trigger == "package_delivery",
        )
    except Exception:
        _record_look_result(connection, camera, now, crop, "ERROR")
        _mark_unconfirmed_if_due(connection, camera, now)
        raise
    if classification is PackageClassification.UNCLEAR:
        _record_look_result(connection, camera, now, crop, "UNCLEAR")
        _mark_unconfirmed_if_due(connection, camera, now)
        return None, "held_unclear"
    return classification, "classified"


def _load_package_camera(
    connection: Connection[tuple[object, ...]], device_id: UUID, home_id: UUID
) -> _PackageCamera:
    """Lock one camera row and validate the persisted package-watch contract."""
    row = connection.execute(
        """SELECT device.id, device.home_id, device.ring_device_id, device.power_source,
                  device.is_online, device.encryption_mode, device.package_watch_enabled,
                  device.package_crop_bbox, device.day_baseline_sig,
                  device.package_last_crop_digest, device.package_present,
                  device.package_consecutive_clear, device.package_last_confirmed_at,
                  device.package_last_motion_look_at, device.package_last_look_outcome,
                  device.package_watch_enabled_at, device.package_last_look_at, home.timezone
           FROM app.devices AS device JOIN app.homes AS home ON home.id = device.home_id
           WHERE device.id = %s AND device.home_id = %s FOR UPDATE OF device""",
        (device_id, home_id),
    ).fetchone()
    if row is None:
        raise ValueError("Package watch camera does not exist in the requested home")
    if (
        not isinstance(row[0], UUID)
        or not isinstance(row[1], UUID)
        or type(row[4]) is not bool
        or type(row[6]) is not bool
        or type(row[10]) is not bool
        or type(row[11]) is not int
        or (row[6] is True and not isinstance(row[15], datetime))
        or not isinstance(row[17], str)
    ):
        raise RuntimeError("Postgres returned an invalid Package Waiting camera row")
    power_source = row[3]
    if not isinstance(power_source, str) or power_source not in {"wired", "battery"}:
        raise RuntimeError("Postgres returned an unsupported package-watch power source")
    encryption_mode = row[5]
    if not isinstance(encryption_mode, str):
        raise RuntimeError("Postgres returned an invalid camera encryption mode")
    last_confirmed_at = _optional_datetime(row[12], "package_last_confirmed_at")
    last_motion_at = _optional_datetime(row[13], "package_last_motion_look_at")
    watch_enabled_at = _optional_datetime(row[15], "package_watch_enabled_at")
    last_look_at = _optional_datetime(row[16], "package_last_look_at")
    return _PackageCamera(
        id=row[0],
        home_id=row[1],
        ring_device_id=required_string(row[2]),
        power_source=power_source,
        is_online=row[4],
        encryption_mode=encryption_mode,
        enabled=row[6],
        crop_bbox=bbox(row[7]),
        baseline_signature=baseline_bytes(row[8]),
        crop_digest=_optional_string(row[9], "package_last_crop_digest"),
        package_present=row[10],
        consecutive_clear=row[11],
        last_confirmed_at=last_confirmed_at,
        last_motion_look_at=last_motion_at,
        last_look_outcome=_optional_string(row[14], "package_last_look_outcome"),
        watch_enabled_at=watch_enabled_at,
        last_look_at=last_look_at,
        timezone=row[17],
    )


def _eligibility_status(camera: _PackageCamera, trigger: str) -> str | None:
    """Return a bounded skip reason for an ineligible package snapshot."""
    if not camera.enabled:
        return "skipped_package_watch_disabled"
    if camera.crop_bbox is None:
        return "skipped_package_crop_missing"
    if not camera.is_online:
        return "skipped_camera_offline"
    if camera.last_look_outcome in _QUALITY_FAILURES:
        return "skipped_last_look_quality_failure"
    if metadata_only_media_status(camera.encryption_mode) is not None:
        return "skipped_metadata_only"
    if trigger == "scheduled" and camera.power_source == "battery":
        return "skipped_battery_schedule"
    return None


def _persist_classification(
    connection: Connection[tuple[object, ...]],
    camera: _PackageCamera,
    crop: PackageCropResult,
    classification: PackageClassification,
    now: datetime,
) -> tuple[bool, int]:
    """Persist a definite per-camera result and apply the two-clear close rule."""
    current_present = camera.package_present
    clear_count = camera.consecutive_clear
    if classification is PackageClassification.PACKAGE_PRESENT:
        current_present = True
        clear_count = 0
    else:
        clear_count += 1
        if clear_count >= 2:
            current_present = False
    connection.execute(
        """UPDATE app.devices SET package_present = %s, package_consecutive_clear = %s,
                  package_last_confirmed_at = %s, package_last_crop_digest = %s,
                  package_last_look_at = %s, package_last_look_outcome = %s, updated_at = %s
           WHERE id = %s AND home_id = %s""",
        (
            current_present,
            clear_count,
            now,
            crop.crop_digest,
            now,
            classification.value,
            now,
            camera.id,
            camera.home_id,
        ),
    )
    return current_present, clear_count


def _record_look_result(
    connection: Connection[tuple[object, ...]],
    camera: _PackageCamera,
    now: datetime,
    crop: PackageCropResult,
    outcome: str,
) -> None:
    """Persist only compact state and OpenCV digest, never crop bytes."""
    connection.execute(
        """UPDATE app.devices SET package_last_crop_digest = %s,
                  package_last_look_at = %s, package_last_look_outcome = %s,
                  package_last_confirmed_at = CASE WHEN %s = 'UNCHANGED'
                                                   THEN %s
                                                   ELSE package_last_confirmed_at END,
                  updated_at = %s
           WHERE id = %s AND home_id = %s""",
        (crop.crop_digest, now, outcome, outcome, now, now, camera.id, camera.home_id),
    )


def _clear_stale_quality_failure(
    connection: Connection[tuple[object, ...]], camera: _PackageCamera, now: datetime
) -> None:
    """Consume one quality-failure skip so a later run can probe for recovery."""
    connection.execute(
        """UPDATE app.devices SET package_last_look_outcome = NULL, updated_at = %s
           WHERE id = %s AND home_id = %s AND package_last_look_outcome = %s""",
        (now, camera.id, camera.home_id, camera.last_look_outcome),
    )


def _mark_unconfirmed_if_due(
    connection: Connection[tuple[object, ...]], camera: _PackageCamera, now: datetime
) -> None:
    """Expose a bounded cannot-confirm status after 24 hours without a definite result."""
    since = camera.last_confirmed_at or camera.watch_enabled_at
    if since is None:
        raise RuntimeError("Enabled package watch has no timestamp anchor")
    if now >= since + _UNCONFIRMED_LIMIT:
        connection.execute(
            """UPDATE app.devices SET package_last_look_outcome = 'CANT_CONFIRM', updated_at = %s
               WHERE id = %s AND home_id = %s""",
            (now, camera.id, camera.home_id),
        )


def _update_home_sensor(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    now: datetime,
    request_id: str,
) -> None:
    row = connection.execute(
        """SELECT EXISTS (
               SELECT 1 FROM app.devices
               WHERE home_id = %s AND package_watch_enabled IS TRUE
                 AND package_present IS TRUE
           )""",
        (home_id,),
    ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid Package Waiting roll-up state")
    update_virtual_sensor(
        connection,
        home_id=home_id,
        sensor_kind="package_waiting",
        state="NOT_DETECTED" if row[0] else "DETECTED",
        now=now,
        request_id=request_id,
    )


def _payload_device_id(job: WorkerJob) -> UUID:
    raw_value = job.payload.get("device_id")
    if not isinstance(raw_value, str):
        raise ValueError("Package watch job has no device_id")
    try:
        return UUID(raw_value)
    except ValueError as error:
        raise ValueError("Package watch job has an invalid device_id") from error


def _trigger(job: WorkerJob) -> str:
    raw_trigger = job.payload.get("trigger")
    if raw_trigger not in {"scheduled", "motion", "package_delivery"}:
        raise ValueError("Package watch job has an invalid trigger")
    return cast(str, raw_trigger)


def _optional_datetime(value: object, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise RuntimeError(f"Postgres returned invalid {field}")
    return value


def _optional_string(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise RuntimeError(f"Postgres returned invalid {field}")
    return value


def _require_utc(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("Package watch timestamp must be timezone-aware UTC")
