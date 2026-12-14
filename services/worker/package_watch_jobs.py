"""Durable non-identifying package snapshot classification jobs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, cast
from uuid import UUID, uuid4

from psycopg import Connection
from services.worker.camera_contracts import CameraLookRequest
from services.worker.settings import Settings
from services.worker.watch_state import (
    WatchLimitReached,
    baseline_bytes,
    consume_battery_look,
    required_string,
)

from suresight_core.alexa.smart_home_store import update_virtual_sensor
from suresight_core.billing.coverage import load_device_coverage
from suresight_core.channels.condition_alerts import (
    open_condition_alert,
    resolve_condition_alert,
)
from suresight_core.home_consents import look_in_consent_active, virtual_sensor_consent_active
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.vision.encryption_modes import metadata_only_media_status
from suresight_core.vision.package_detection import (
    PackageClassification,
    PackageDetector,
    package_change_qualifies,
)

_MOTION_COOLDOWN = timedelta(seconds=60)
_UNCONFIRMED_LIMIT = timedelta(hours=24)
_QUALITY_FAILURES = frozenset({"CAMERA_CANT_SEE", "CAMERA_MOVED"})


@dataclass(frozen=True, slots=True)
class PackageCropResult:
    """One quality-gated frame held only in worker memory."""

    outcome: str
    crop_digest: str | None
    frame: bytes | None
    crop_signature: bytes | None = None
    full_frame_fallback: bool = False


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
    baseline_crop_signature: bytes | None = None
    present_signature: bytes | None = None
    package_incident_id: UUID | None = None
    followup_pair_count: int = 0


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
    trigger = _trigger(job)
    if not look_in_consent_active(connection, job.home_id):
        return {"status": "skipped_camera_consent_revoked"}
    device_id = _payload_device_id(job)
    if is_package_delivery_event(job):
        return dispatch_package_delivery(connection, job, now)
    if trigger == "ring_event":
        event_skip = _ring_package_event_skip_status(job)
        if event_skip is not None:
            return {"status": event_skip}
    incident_id = _followup_incident_id(job) if trigger == "package_followup" else None
    camera, skipped = _prepare_package_camera(
        connection,
        device_id,
        job.home_id,
        now,
        allow_followup_pair=trigger == "package_followup",
        expected_incident_id=incident_id,
    )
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
        crop_bbox=None,
        baseline_signature=camera.baseline_signature,
        previous_crop_digest=camera.crop_digest,
        request_id=job.request_id,
        package_reference_signature=(
            camera.present_signature
            if camera.package_present and camera.present_signature is not None
            else camera.baseline_crop_signature
        ),
        event_timestamp=_event_timestamp(job),
    )
    crop = executor.capture_package_crop(request)
    _observe_package_quality(connection, camera, crop, job, now)
    classification, status = _classify_package_crop(connection, camera, crop, now, detector)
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


def dispatch_package_delivery(
    connection: Connection[tuple[object, ...]], job: WorkerJob, now: datetime
) -> dict[str, object]:
    """Open Package Waiting from a delivery event without camera or model access."""
    _require_utc(now)
    if job.home_id is None:
        raise ValueError("Package delivery job has no home")
    if not look_in_consent_active(connection, job.home_id):
        return {"status": "skipped_camera_consent_revoked"}
    if not is_package_delivery_event(job):
        raise ValueError("Package delivery dispatcher requires a Ring package_delivery subtype")
    return _open_package_waiting(connection, _payload_device_id(job), job.home_id, job, now)


def is_package_delivery_event(job: WorkerJob) -> bool:
    """Identify an exact Ring package-delivery motion subtype."""
    return (
        job.payload.get("trigger") == "ring_event"
        and job.payload.get("event_type") == "motion_detected"
        and _event_subtype(job) == "package_delivery"
    )


def package_subtype_eligible(event_subtype: str | None) -> bool:
    """Return whether Ring's exact subtype may start Package Waiting work."""
    return event_subtype not in {"other_motion", "vehicle"}


def _ring_package_event_skip_status(job: WorkerJob) -> str | None:
    """Validate event type and apply the package-only subtype skip list."""
    if not package_subtype_eligible(_event_subtype(job)):
        return "skipped_package_subtype"
    if job.payload.get("event_type") != "motion_detected":
        return "skipped_unsupported_event_type"
    return None


def _prepare_package_camera(
    connection: Connection[tuple[object, ...]],
    device_id: UUID,
    home_id: UUID,
    now: datetime,
    *,
    allow_followup_pair: bool = False,
    expected_incident_id: UUID | None = None,
) -> tuple[_PackageCamera | None, str | None]:
    """Check eligibility and reserve motion/battery limits before capturing."""
    with connection.transaction():
        if not load_device_coverage(connection, device_id, now).covered:
            return None, "skipped_coverage_unavailable"
        camera = _load_package_camera(connection, device_id, home_id)
        if expected_incident_id is not None and (
            not camera.package_present or camera.package_incident_id != expected_incident_id
        ):
            return None, "skipped_package_incident_closed"
        skipped = _eligibility_status(camera)
        if skipped is not None:
            if camera.enabled:
                _mark_unconfirmed_if_due(connection, camera, now)
            if skipped == "skipped_last_look_quality_failure":
                _clear_stale_quality_failure(connection, camera, now)
            return None, skipped
        if not allow_followup_pair and (
            camera.last_motion_look_at is not None
            and now < camera.last_motion_look_at + _MOTION_COOLDOWN
        ):
            return None, "skipped_motion_cooldown"
        if camera.power_source == "battery":
            try:
                consume_battery_look(connection, camera.home_id, camera.id, camera.timezone, now)
            except WatchLimitReached:
                _mark_unconfirmed_if_due(connection, camera, now)
                return None, "skipped_battery_cap"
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
    now: datetime,
    detector: PackageDetector,
) -> tuple[PackageClassification | None, str]:
    """Apply quality and localized package-change gates before Nova Lite."""
    if crop.outcome in _QUALITY_FAILURES:
        _record_look_result(connection, camera, now, crop, crop.outcome)
        return None, crop.outcome.lower()
    reference = (
        camera.present_signature
        if camera.package_present and camera.present_signature is not None
        else camera.baseline_crop_signature
    )
    if not crop.full_frame_fallback and (
        crop.outcome == "clear_no_change"
        or (
            crop.crop_signature is not None
            and reference is not None
            and not package_change_qualifies(crop.crop_signature, reference)
        )
    ):
        _record_look_result(connection, camera, now, crop, "UNCHANGED")
        return None, "skipped_unchanged_crop"
    if (
        crop.outcome != "clear"
        or crop.frame is None
        or crop.crop_digest is None
        or crop.crop_signature is None
    ):
        _record_look_result(connection, camera, now, crop, "UNCLEAR")
        _mark_unconfirmed_if_due(connection, camera, now)
        return None, "held_unclear"
    if reference is None:
        connection.execute(
            """UPDATE app.devices SET package_baseline_signature = %s,
                      package_last_crop_digest = %s, package_last_look_at = %s,
                      package_last_look_outcome = 'BASELINE', updated_at = %s
               WHERE id = %s AND home_id = %s""",
            (crop.crop_signature, crop.crop_digest, now, now, camera.id, camera.home_id),
        )
        return None, "seeded_package_baseline"
    try:
        classification = detector.classify(crop.frame)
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
                  device.day_baseline_sig,
                  device.package_last_crop_digest, device.package_present,
                  device.package_consecutive_clear, device.package_last_confirmed_at,
                  device.package_last_motion_look_at, device.package_last_look_outcome,
                  device.package_watch_enabled_at, device.package_last_look_at, home.timezone,
                  device.package_baseline_signature, device.package_present_signature,
                  device.package_incident_id, device.package_followup_pair_count
           FROM app.devices AS device JOIN app.homes AS home ON home.id = device.home_id
           WHERE device.id = %s AND device.home_id = %s
             AND device.is_camera IS TRUE FOR UPDATE OF device""",
        (device_id, home_id),
    ).fetchone()
    if row is None:
        raise ValueError("Package watch camera does not exist in the requested home")
    if (
        not isinstance(row[0], UUID)
        or not isinstance(row[1], UUID)
        or type(row[4]) is not bool
        or type(row[6]) is not bool
        or type(row[9]) is not bool
        or type(row[10]) is not int
        or (row[6] is True and not isinstance(row[14], datetime))
        or not isinstance(row[16], str)
        or (row[19] is not None and not isinstance(row[19], UUID))
        or type(row[20]) is not int
    ):
        raise RuntimeError("Postgres returned an invalid Package Waiting camera row")
    power_source = row[3]
    if not isinstance(power_source, str) or power_source not in {"wired", "battery"}:
        raise RuntimeError("Postgres returned an unsupported package-watch power source")
    encryption_mode = row[5]
    if not isinstance(encryption_mode, str):
        raise RuntimeError("Postgres returned an invalid camera encryption mode")
    last_confirmed_at = _optional_datetime(row[11], "package_last_confirmed_at")
    last_motion_at = _optional_datetime(row[12], "package_last_motion_look_at")
    watch_enabled_at = _optional_datetime(row[14], "package_watch_enabled_at")
    last_look_at = _optional_datetime(row[15], "package_last_look_at")
    return _PackageCamera(
        id=row[0],
        home_id=row[1],
        ring_device_id=required_string(row[2]),
        power_source=power_source,
        is_online=row[4],
        encryption_mode=encryption_mode,
        enabled=row[6],
        baseline_signature=baseline_bytes(row[7]),
        crop_digest=_optional_string(row[8], "package_last_crop_digest"),
        package_present=row[9],
        consecutive_clear=row[10],
        last_confirmed_at=last_confirmed_at,
        last_motion_look_at=last_motion_at,
        last_look_outcome=_optional_string(row[13], "package_last_look_outcome"),
        watch_enabled_at=watch_enabled_at,
        last_look_at=last_look_at,
        timezone=row[16],
        baseline_crop_signature=_optional_signature(row[17], "package_baseline_signature"),
        present_signature=_optional_signature(row[18], "package_present_signature"),
        package_incident_id=row[19],
        followup_pair_count=row[20],
    )


def _eligibility_status(camera: _PackageCamera) -> str | None:
    """Return a bounded skip reason for an ineligible package snapshot."""
    if not camera.enabled:
        return "skipped_package_watch_disabled"
    if not camera.is_online:
        return "skipped_camera_offline"
    if camera.last_look_outcome in _QUALITY_FAILURES:
        return "skipped_last_look_quality_failure"
    if metadata_only_media_status(camera.encryption_mode) is not None:
        return "skipped_metadata_only"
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
    incident_id = camera.package_incident_id
    followup_pair_count = camera.followup_pair_count
    if classification is PackageClassification.PACKAGE_PRESENT:
        if not current_present or incident_id is None:
            incident_id = uuid4()
            followup_pair_count = 0
        current_present = True
        clear_count = 0
        present_signature = crop.crop_signature
    else:
        clear_count += 1
        if clear_count >= 2:
            current_present = False
            incident_id = None
            followup_pair_count = 0
        present_signature = None if not current_present else camera.present_signature
    connection.execute(
        """UPDATE app.devices SET package_present = %s, package_consecutive_clear = %s,
                  package_last_confirmed_at = %s, package_last_crop_digest = %s,
                  package_last_look_at = %s, package_last_look_outcome = %s,
                  package_baseline_signature = %s, package_present_signature = %s,
                  package_incident_id = %s, package_followup_pair_count = %s,
                  updated_at = %s
           WHERE id = %s AND home_id = %s""",
        (
            current_present,
            clear_count,
            now,
            crop.crop_digest,
            now,
            classification.value,
            crop.crop_signature,
            present_signature,
            incident_id,
            followup_pair_count,
            now,
            camera.id,
            camera.home_id,
        ),
    )
    if current_present:
        wait_hours = _package_wait_hours(connection, camera.home_id)
        open_condition_alert(
            connection,
            home_id=camera.home_id,
            device_id=camera.id,
            condition="package_waiting",
            body="A package has been waiting at the front door.",
            due_at=now + timedelta(hours=wait_hours),
            now=now,
        )
    else:
        resolve_condition_alert(
            connection,
            home_id=camera.home_id,
            device_id=camera.id,
            condition="package_waiting",
            body="The package is no longer in view.",
            due_at=now,
            now=now,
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
                  package_consecutive_clear = CASE WHEN %s = 'UNCLEAR'
                                                   THEN 0
                                                   ELSE package_consecutive_clear END,
                  updated_at = %s
           WHERE id = %s AND home_id = %s""",
        (
            crop.crop_digest,
            now,
            outcome,
            outcome,
            now,
            outcome,
            now,
            camera.id,
            camera.home_id,
        ),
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
               WHERE home_id = %s AND is_camera IS TRUE
                 AND package_watch_enabled IS TRUE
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


def _open_package_waiting(
    connection: Connection[tuple[object, ...]],
    device_id: UUID,
    home_id: UUID,
    job: WorkerJob,
    now: datetime,
) -> dict[str, object]:
    """Open per-camera Package Waiting directly from Ring's delivery subtype."""
    with connection.transaction():
        if not load_device_coverage(connection, device_id, now).covered:
            return {"status": "skipped_coverage_unavailable"}
        camera = _load_package_camera(connection, device_id, home_id)
        if not camera.enabled:
            return {"status": "skipped_package_watch_disabled"}
        incident_id = camera.package_incident_id
        pair_count = camera.followup_pair_count
        if not camera.package_present or incident_id is None:
            incident_id = uuid4()
            pair_count = 0
        connection.execute(
            """UPDATE app.devices SET package_present = TRUE,
                      package_consecutive_clear = 0, package_last_confirmed_at = %s,
                      package_last_look_at = %s, package_last_look_outcome = 'PACKAGE_PRESENT',
                      package_incident_id = %s, package_followup_pair_count = %s,
                      updated_at = %s
               WHERE id = %s AND home_id = %s""",
            (now, now, incident_id, pair_count, now, camera.id, camera.home_id),
        )
        wait_hours = _package_wait_hours(connection, home_id)
        open_condition_alert(
            connection,
            home_id=home_id,
            device_id=camera.id,
            condition="package_waiting",
            body="A package has been waiting at the front door.",
            due_at=now + timedelta(hours=wait_hours),
            now=now,
        )
        if virtual_sensor_consent_active(connection, home_id):
            _update_home_sensor(connection, home_id, now, job.request_id)
    return {"status": "package_waiting_opened", "camera_package_present": True}


def _package_wait_hours(connection: Connection[tuple[object, ...]], home_id: UUID) -> int:
    row = connection.execute(
        "SELECT package_wait_hours FROM app.homes WHERE id = %s", (home_id,)
    ).fetchone()
    if row is None or type(row[0]) is not int or not 1 <= row[0] <= 24:
        raise RuntimeError("Postgres returned an invalid account-holder package wait setting")
    return row[0]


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
    if raw_trigger not in {"ring_event", "package_followup"}:
        raise ValueError("Package watch job has an invalid trigger")
    return cast(str, raw_trigger)


def _followup_incident_id(job: WorkerJob) -> UUID:
    """Validate the incident and look ordinal carried by a follow-up job."""
    raw_incident_id = job.payload.get("incident_id")
    if not isinstance(raw_incident_id, str):
        raise ValueError("Package follow-up job has no incident_id")
    try:
        incident_id = UUID(raw_incident_id)
    except ValueError as error:
        raise ValueError("Package follow-up job has an invalid incident_id") from error
    if job.payload.get("event_type") != "motion_ended":
        raise ValueError("Package follow-up job has an invalid event type")
    pair_number = job.payload.get("pair_number")
    look_number = job.payload.get("look_number")
    if type(pair_number) is not int or pair_number not in {1, 2, 3}:
        raise ValueError("Package follow-up job has an invalid pair_number")
    if type(look_number) is not int or look_number not in {1, 2}:
        raise ValueError("Package follow-up job has an invalid look_number")
    return incident_id


def _event_subtype(job: WorkerJob) -> str | None:
    raw_subtype = job.payload.get("event_subtype")
    if raw_subtype is not None and not isinstance(raw_subtype, str):
        raise ValueError("Ring event subtype must be a string when present")
    return raw_subtype


def _event_timestamp(job: WorkerJob) -> datetime | None:
    raw_timestamp = job.payload.get("provider_timestamp")
    if raw_timestamp is None:
        return None
    if not isinstance(raw_timestamp, str):
        raise ValueError("Ring provider timestamp must be a string when present")
    try:
        parsed = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("Ring provider timestamp must be a valid ISO timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("Ring provider timestamp must be timezone-aware UTC")
    return parsed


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


def _optional_signature(value: object, field: str) -> bytes | None:
    if value is None:
        return None
    if not isinstance(value, bytes) or len(value) != 4096:
        raise RuntimeError(f"Postgres returned invalid {field}")
    return value


def _observe_package_quality(
    connection: Connection[tuple[object, ...]],
    camera: _PackageCamera,
    crop: PackageCropResult,
    job: WorkerJob,
    now: datetime,
) -> None:
    """Feed deterministic capture quality into the shared per-camera evaluator."""
    from services.worker.camera_dark import apply_quality_observation

    if crop.outcome not in {"clear", "clear_no_change", *_QUALITY_FAILURES}:
        return
    if crop.crop_digest is not None:
        observation_key = f"frame:{crop.crop_digest}"
    else:
        event_id = job.payload.get("event_id")
        if isinstance(event_id, str) and event_id:
            observation_key = f"package_event:{event_id}"
        else:
            observation_key = f"package_request:{job.request_id}"
    apply_quality_observation(
        connection,
        camera.home_id,
        camera.id,
        observation_key,
        crop.outcome,
        now,
        job.request_id,
    )


def _require_utc(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("Package watch timestamp must be timezone-aware UTC")
