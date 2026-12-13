"""Nightly lens strike accounting and camera-health projection."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from uuid import UUID

from psycopg import Connection

from suresight_core.alexa.camera_health import record_camera_quality_observation
from suresight_core.alexa.smart_home_store import update_virtual_sensor
from suresight_core.channels.condition_alerts import (
    open_condition_alert,
    resolve_condition_alert,
)
from suresight_core.jobs.job_records import WorkerJob

_BAD_LENS_RESULTS = frozenset({"CAMERA_CANT_SEE", "CAMERA_MOVED"})


def apply_nightly_lens_result(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    result: Mapping[str, object],
    now: datetime,
) -> None:
    """Count terminal nightly frame results and update camera health state."""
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
    if frame_too_dark:
        open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_needs_light",
            body="Your camera needs more light to see clearly.",
            due_at=now + timedelta(minutes=15),
            now=now,
        )
    else:
        resolve_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_needs_light",
            body="Lighting has improved and your camera can see clearly.",
            due_at=now,
            now=now,
        )
