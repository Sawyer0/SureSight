"""Durable worker camera domain behavior."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

from psycopg import Connection
from services.worker.camera_contracts import CameraLookExecutor, CameraLookRequest
from services.worker.settings import Settings
from services.worker.storm_notifications import notify_members
from services.worker.watch_state import (
    WatchLimitReached,
    baseline_bytes,
    consume_battery_look,
    required_optional_string,
    required_string,
    save_device_baseline,
    save_watch_result,
    watch_battery_available,
)
from services.worker.watch_state import (
    bbox as parse_bbox,
)
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.delivery_types import (
    Channel,
    NotificationProvider,
)
from suresight_core.jobs.ids import derive_ulid
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.vision.encryption_modes import metadata_only_media_status


def dispatch_watch(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    executor: CameraLookExecutor,
    providers: Mapping[Channel, NotificationProvider],
    settings: Settings,
    metrics: WorkerMetrics,
) -> dict[str, object]:
    """Execute one watch look under its home-local battery cap and update baseline."""
    if job.home_id is None:
        raise ValueError("Watch job has no home")
    watch_id = UUID(str(job.payload.get("watch_id")))
    with connection.transaction():
        row = connection.execute(
            """SELECT watch.device_id, watch.created_by_member_id, watch.question,
                      watch.crop_bbox, watch.last_crop_digest, watch.one_time,
                      watch.status, watch.expires_at, watch.notify_member_ids,
                      watch.start_notified_at, device.ring_device_id, device.power_source,
                      device.day_baseline_sig, device.encryption_mode, home.timezone
               FROM app.watches AS watch
               JOIN app.devices AS device ON device.id = watch.device_id
               JOIN app.homes AS home ON home.id = watch.home_id
               WHERE watch.id = %s AND watch.home_id = %s FOR UPDATE OF watch""",
            (watch_id, job.home_id),
        ).fetchone()
        if row is None:
            return {"status": "skipped_missing_watch"}
        (
            device_id,
            creator_id,
            question,
            rawbbox,
            previous_digest,
            one_time,
            status,
            expires_at,
            notify_ids,
            notified_at,
            ring_device_id,
            power_source,
            baseline_json,
            encryption_mode,
            timezone_name,
        ) = row
        if status != "active" or not isinstance(expires_at, datetime) or expires_at <= now:
            connection.execute(
                """UPDATE app.watches SET status = 'expired', updated_at = %s
                   WHERE id = %s AND status = 'active'""",
                (now, watch_id),
            )
            return {"status": "skipped_inactive_watch"}
        if not isinstance(device_id, UUID) or not isinstance(creator_id, UUID):
            raise RuntimeError("Postgres returned invalid watch device or creator")
        if type(one_time) is not bool:
            raise RuntimeError("Postgres returned an invalid one-time watch flag")
        if not isinstance(encryption_mode, str):
            raise RuntimeError("Postgres returned an invalid camera encryption mode")
        metadata_status = metadata_only_media_status(encryption_mode)
        if metadata_status is not None:
            return {"status": f"skipped_{metadata_status.lower()}"}
        if not isinstance(power_source, str) or power_source not in {"battery", "wired", "unknown"}:
            raise RuntimeError("Postgres returned an invalid camera power source")
        crop_box = parse_bbox(rawbbox)
        baseline = baseline_bytes(baseline_json)
        if power_source == "battery" and not watch_battery_available(
            connection, job.home_id, device_id, timezone_name, now, watch_id
        ):
            return {"status": "skipped_battery_cap"}
        should_notify = notified_at is None
    if should_notify:
        notification_result = notify_members(
            connection,
            job,
            job.home_id,
            notify_ids,
            "watch",
            "A scheduled camera watch has started.",
            providers,
            settings,
            metrics,
            now,
        )
        connection.execute(
            """UPDATE app.watches SET start_notified_at = %s, updated_at = %s
               WHERE id = %s AND start_notified_at IS NULL""",
            (now, now, watch_id),
        )
    else:
        notification_result = "already_notified"
    result = executor.look(
        CameraLookRequest(
            home_id=job.home_id,
            device_id=device_id,
            ring_device_id=required_string(ring_device_id),
            power_source=power_source,
            question=required_optional_string(question),
            crop_bbox=crop_box,
            baseline_signature=baseline,
            previous_crop_digest=required_optional_string(previous_digest),
            request_id=job.request_id,
        )
    )
    save_watch_result(connection, watch_id, device_id, result, now)
    answer_notification = _process_watch_answer(
        connection,
        job,
        job.home_id,
        watch_id,
        notify_ids,
        one_time,
        result.answer,
        providers,
        settings,
        metrics,
        now,
    )
    return {
        "status": result.outcome,
        "notification": notification_result,
        "answer_notification": answer_notification,
        "summary": result.summary,
        "answer": result.answer,
    }


def _process_watch_answer(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    home_id: UUID,
    watch_id: UUID,
    notify_ids: object,
    one_time: bool,
    answer: str | None,
    providers: Mapping[Channel, NotificationProvider],
    settings: Settings,
    metrics: WorkerMetrics,
    now: datetime,
) -> str | None:
    """Notify configured recipients when a watch answer starts with yes."""
    if answer is None or re.match(r"^\s*yes\b", answer, re.IGNORECASE) is None:
        return None
    notification = notify_members(
        connection,
        replace(job, request_id=derive_ulid(job.request_id, "watch_answer")),
        home_id,
        notify_ids,
        "watch",
        f"Camera watch answered yes: {answer.strip()}",
        providers,
        settings,
        metrics,
        now,
    )
    if one_time:
        connection.execute(
            """UPDATE app.watches SET status = 'completed', updated_at = %s
               WHERE id = %s AND status = 'active'""",
            (now, watch_id),
        )
    return notification


def dispatch_camera_look(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    executor: CameraLookExecutor,
) -> dict[str, object]:
    """Run one sweep/storm camera child and return metadata for terminal aggregation."""
    if job.home_id is None:
        raise ValueError("Camera look job has no home")
    device_id = UUID(str(job.payload.get("device_id")))
    device = connection.execute(
        """SELECT ring_device_id, day_baseline_sig, power_source, encryption_mode,
                  checks_enabled, is_online, last_seen_at
           FROM app.devices WHERE id = %s AND home_id = %s""",
        (device_id, job.home_id),
    ).fetchone()
    if device is None:
        return {"status": "skipped_missing_device"}
    (
        ring_device_id,
        baseline_json,
        power_source,
        encryption_mode,
        enabled,
        is_online,
        last_seen_at,
    ) = device
    if not enabled:
        return {"status": "skipped_disabled"}
    if not isinstance(encryption_mode, str):
        raise RuntimeError("Postgres returned an invalid camera encryption mode")
    metadata_status = metadata_only_media_status(encryption_mode)
    if metadata_status is not None:
        return {"status": f"skipped_{metadata_status.lower()}"}
    if is_online is False:
        grace_active = isinstance(last_seen_at, datetime) and last_seen_at > now - timedelta(
            minutes=15
        )
        return {"status": "skipped_offline_grace" if grace_active else "skipped_offline"}
    if not isinstance(power_source, str):
        raise RuntimeError("Postgres returned an invalid camera power source")
    if power_source == "battery":
        try:
            consume_battery_look(connection, job.home_id, device_id, None, now)
        except WatchLimitReached:
            return {"status": "skipped_battery_cap"}
    result = executor.look(
        CameraLookRequest(
            home_id=job.home_id,
            device_id=device_id,
            ring_device_id=required_string(ring_device_id),
            power_source=power_source,
            question=None,
            crop_bbox=None,
            baseline_signature=baseline_bytes(baseline_json),
            previous_crop_digest=None,
            request_id=job.request_id,
        )
    )
    save_device_baseline(connection, device_id, result.baseline_signature, now)
    return {"status": result.outcome, "summary": result.summary}
