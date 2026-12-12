"""Nightly lens strike accounting and camera-dark check-in creation."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.alexa.camera_health import record_camera_quality_observation
from suresight_core.alexa.smart_home_store import update_virtual_sensor
from suresight_core.checkins.consent import check_in_consent_active
from suresight_core.db.refs import allocate_short_ref
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import enqueue_worker_job

_BAD_LENS_RESULTS = frozenset({"CAMERA_CANT_SEE", "CAMERA_MOVED"})


def apply_nightly_lens_result(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    result: Mapping[str, object],
    now: datetime,
) -> None:
    """Count only terminal nightly frame results and open check-in on strike two."""
    sweep_date = job.payload.get("sweep_date")
    device_value = job.payload.get("device_id")
    if not isinstance(sweep_date, str) or not isinstance(device_value, str):
        return
    try:
        device_id = UUID(device_value)
    except ValueError:
        return
    status = result.get("status")
    if job.home_id is not None and status in _BAD_LENS_RESULTS | {
        "clear",
        "clear_no_change",
        "completed",
    }:
        frame_digest = result.get("crop_digest")
        observation_key = (
            f"frame:{frame_digest}"
            if isinstance(frame_digest, str) and frame_digest
            else f"nightly:{job.id}"
        )
        apply_quality_observation(
            connection,
            job.home_id,
            device_id,
            observation_key,
            str(status),
            now,
            job.request_id,
        )
    apply_camera_light_result(connection, job.home_id, device_id, result, now, job.request_id)


def apply_quality_observation(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    observation_key: str,
    outcome: str,
    now: datetime,
    request_id: str | None = None,
) -> int | None:
    """Route deterministic quality evidence through the shared health evaluator."""
    strikes = record_camera_quality_observation(
        connection,
        home_id=home_id,
        device_id=device_id,
        observation_key=observation_key,
        outcome=outcome,
        now=now,
        request_id=request_id,
    )
    if outcome in _BAD_LENS_RESULTS and strikes == 2:
        create_camera_dark_check_in(connection, home_id, now)
    return strikes


def apply_camera_light_result(
    connection: Connection[tuple[object, ...]],
    home_id: UUID | None,
    device_id: UUID,
    result: Mapping[str, object],
    now: datetime,
    request_id: str | None = None,
) -> None:
    """Reflect OpenCV's explicit darkness signal without using model output."""
    if home_id is None:
        return
    if result.get("status") not in {
        "CAMERA_CANT_SEE",
        "CAMERA_MOVED",
        "clear",
        "clear_no_change",
        "completed",
    }:
        return
    frame_too_dark = result.get("frame_too_dark")
    if type(frame_too_dark) is not bool:
        return
    update_virtual_sensor(
        connection,
        home_id=home_id,
        device_id=device_id,
        sensor_kind="camera_needs_light",
        state="NOT_DETECTED" if frame_too_dark else "DETECTED",
        now=now,
        request_id=request_id,
    )


def create_camera_dark_check_in(
    connection: Connection[tuple[object, ...]], home_id: UUID, now: datetime
) -> None:
    """Schedule one consented camera-dark check-in with the 15-minute grace period."""
    if not check_in_consent_active(connection, home_id):
        return
    check_in_id = uuid4()
    short_ref = allocate_short_ref(connection, home_id, "check_in")
    row = connection.execute(
        """INSERT INTO app.check_ins (id, home_id, short_ref, kind, scheduled_for, status)
           VALUES (%s, %s, %s, 'camera_dark', %s, 'scheduled')
           ON CONFLICT (home_id, kind, scheduled_for) DO NOTHING RETURNING id""",
        (check_in_id, home_id, short_ref, now),
    ).fetchone()
    if row is None:
        return
    enqueue_worker_job(
        connection,
        kind="check_in_due",
        home_id=home_id,
        payload={"check_in_id": str(check_in_id)},
        run_at=now + timedelta(minutes=15),
        idempotency_key=f"camera-dark-check-in:{check_in_id}",
    )
