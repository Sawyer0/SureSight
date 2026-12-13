"""Permission-gated event camera checks with bounded visible-scene outputs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

from psycopg import Connection, sql
from services.worker.camera_contracts import CameraLookExecutor, CameraLookRequest
from services.worker.camera_dark import apply_camera_light_result, apply_quality_observation
from services.worker.settings import Settings
from services.worker.storm_notifications import notify_members
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.billing.coverage import load_device_coverage
from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.checkins.consent import look_in_consent_active
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.vision.encryption_modes import metadata_only_media_status

_EVENT_QUESTIONS = {
    "human": (
        "Is a person visible in this camera view? Answer exactly PRESENT, NOT_PRESENT, or UNCLEAR."
    ),
    "vehicle": (
        "Is a vehicle visible in this camera view? Answer exactly PRESENT, NOT_PRESENT, or UNCLEAR."
    ),
}


@dataclass(frozen=True, slots=True)
class _EventCamera:
    device_id: UUID
    name: str
    short_ref: str
    ring_device_id: str
    power_source: str
    encryption_mode: str
    baseline_signature: bytes | None
    notify_member_ids: list[UUID]


def dispatch_camera_event_check(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    executor: CameraLookExecutor,
    providers: Mapping[Channel, NotificationProvider],
    settings: Settings,
    metrics: WorkerMetrics,
) -> dict[str, object]:
    """Run one enabled human/vehicle check against the event's exact timestamp."""
    if job.home_id is None:
        raise ValueError("Camera event-check job has no home")
    feature = required_feature(job.payload)
    event_id = _required_event_id(job.payload)
    timestamp = _required_event_time(job.payload, now)
    with connection.transaction():
        camera = _load_enabled_camera(connection, job, feature)
        if camera is None:
            return {"status": "skipped_event_check_disabled"}
        if not load_device_coverage(connection, camera.device_id, now).covered:
            return {"status": "skipped_coverage_unavailable"}
        if not look_in_consent_active(connection, job.home_id):
            return {"status": "skipped_look_in_unavailable"}
        if metadata_only_media_status(camera.encryption_mode) is not None:
            return {"status": "skipped_metadata_only_camera"}
        if not camera.notify_member_ids:
            return {"status": "skipped_no_permitted_recipients"}
    result = executor.look(
        CameraLookRequest(
            home_id=job.home_id,
            device_id=camera.device_id,
            ring_device_id=camera.ring_device_id,
            power_source=camera.power_source,
            question=_EVENT_QUESTIONS[feature],
            crop_bbox=None,
            baseline_signature=camera.baseline_signature,
            previous_crop_digest=None,
            request_id=job.request_id,
            event_timestamp=timestamp,
        )
    )
    observation_key = f"frame:{result.crop_digest}" if result.crop_digest else f"event:{event_id}"
    apply_quality_observation(
        connection,
        job.home_id,
        camera.device_id,
        observation_key,
        result.outcome,
        now,
        job.request_id,
    )
    apply_camera_light_result(
        connection,
        job.home_id,
        camera.device_id,
        {"status": result.outcome, "frame_too_dark": result.frame_too_dark},
        now,
        job.request_id,
    )
    classification = event_classification(result.outcome, result.answer)
    response: dict[str, object] = {
        "status": classification,
        "event_id": event_id,
        "event_feature": feature,
        "device": camera.short_ref,
        "observed_at": timestamp.isoformat(),
    }
    if classification == "present":
        label = "Person" if feature == "human" else "Vehicle"
        body = f"{label} visible on {camera.name} ({camera.short_ref}) at {timestamp.isoformat()}."
        notification_status = notify_members(
            connection,
            job,
            job.home_id,
            camera.notify_member_ids,
            "camera_check",
            body,
            providers,
            settings,
            metrics,
            now,
        )
        response["notification"] = notification_status
    return response


def _load_enabled_camera(
    connection: Connection[tuple[object, ...]], job: WorkerJob, feature: str
) -> _EventCamera | None:
    if job.home_id is None:
        raise ValueError("Camera event-check job has no home")
    device_id = _payload_uuid(job.payload.get("device_id"), "device_id")
    enabled_column = f"{feature}_event_check_enabled"
    recipients_column = f"{feature}_event_check_notify_member_ids"
    row = connection.execute(
        sql.SQL("""SELECT device.id, device.name, device.short_ref, device.ring_device_id,
                   device.power_source, device.encryption_mode, device.day_baseline_sig,
                   device.{}
            FROM app.devices AS device
            WHERE device.id = %s AND device.home_id = %s
              AND device.is_camera IS TRUE
              AND device.{} IS TRUE AND device.is_online IS TRUE
            FOR SHARE""").format(sql.Identifier(recipients_column), sql.Identifier(enabled_column)),
        (device_id, job.home_id),
    ).fetchone()
    if row is None:
        return None
    (
        selected_id,
        name,
        short_ref,
        ring_device_id,
        power_source,
        encryption_mode,
        baseline_json,
        raw_recipients,
    ) = row
    if not isinstance(selected_id, UUID):
        raise RuntimeError("Postgres returned invalid event camera settings")
    if not isinstance(name, str):
        raise RuntimeError("Postgres returned invalid event camera settings")
    if not isinstance(short_ref, str):
        raise RuntimeError("Postgres returned invalid event camera settings")
    if not isinstance(ring_device_id, str):
        raise RuntimeError("Postgres returned invalid event camera settings")
    if not isinstance(power_source, str):
        raise RuntimeError("Postgres returned invalid event camera settings")
    if not isinstance(encryption_mode, str):
        raise RuntimeError("Postgres returned invalid event camera settings")
    if not isinstance(raw_recipients, list):
        raise RuntimeError("Postgres returned invalid event-check recipients")
    recipients = cast(list[object], raw_recipients)
    permitted = _permitted_recipients(connection, job.home_id, recipients)
    return _EventCamera(
        selected_id,
        name,
        short_ref,
        ring_device_id,
        power_source,
        encryption_mode,
        _baseline_signature(baseline_json),
        permitted,
    )


def _permitted_recipients(
    connection: Connection[tuple[object, ...]], home_id: UUID, recipients: list[object]
) -> list[UUID]:
    if any(not isinstance(item, UUID) for item in recipients):
        raise RuntimeError("Postgres returned an invalid event-check recipient ID")
    member_ids = cast(list[UUID], recipients)
    if not member_ids:
        return []
    rows = connection.execute(
        """SELECT id, role, can_look_in FROM app.members
           WHERE home_id = %s AND id = ANY(%s) AND invite_status = 'accepted'
           FOR SHARE""",
        (home_id, member_ids),
    ).fetchall()
    return [
        member_id
        for member_id, role, can_look_in in rows
        if isinstance(member_id, UUID) and (role == "holder" or can_look_in is True)
    ]


def required_feature(payload: Mapping[str, object]) -> str:
    feature = payload.get("event_feature")
    if not isinstance(feature, str) or feature not in _EVENT_QUESTIONS:
        raise ValueError("Camera event-check job has an unsupported feature")
    if payload.get("event_type") != "motion_detected" or payload.get("event_subtype") != feature:
        raise ValueError("Camera event-check job does not match its Ring event")
    return feature


def _required_event_id(payload: Mapping[str, object]) -> str:
    event_id = payload.get("event_id")
    if not isinstance(event_id, str) or not event_id:
        raise ValueError("Camera event-check job is missing its Ring event ID")
    return event_id


def _required_event_time(payload: Mapping[str, object], now: datetime) -> datetime:
    value = payload.get("provider_timestamp")
    if not isinstance(value, str) or not value:
        raise ValueError("Camera event-check job is missing its provider timestamp")
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("Camera event-check provider timestamp is invalid") from error
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Camera event-check provider timestamp must include a timezone")
    timestamp = timestamp.astimezone(UTC)
    if timestamp > now + timedelta(seconds=5):
        raise ValueError("Camera event-check provider timestamp is in the future")
    if timestamp < now - timedelta(hours=24):
        raise ValueError("Camera event-check provider timestamp is outside the media window")
    return timestamp


def _payload_uuid(value: object, field: str) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, TypeError) as error:
        raise ValueError(f"Camera event-check job has an invalid {field}") from error


def _baseline_signature(value: object) -> bytes | None:
    if value is None:
        return None
    from services.worker.watch_state import baseline_bytes

    return baseline_bytes(value)


def event_classification(outcome: str, answer: str | None) -> str:
    if outcome != "completed" or answer is None:
        return "unclear"
    normalized = answer.strip().upper().rstrip(".!? ")
    if normalized == "PRESENT":
        return "present"
    if normalized == "NOT_PRESENT":
        return "not_present"
    return "unclear"
