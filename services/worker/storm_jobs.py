"""Durable worker camera domain behavior."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from uuid import UUID

from psycopg import Connection
from services.worker.camera_job_queue import enqueue_once
from services.worker.camera_schedules import STORM_COOLDOWN
from services.worker.settings import Settings
from services.worker.storm_notifications import alert_message, notify_members
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.delivery_types import (
    Channel,
    NotificationProvider,
)
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.weather.nws_alerts import (
    GridPoint,
    JsonGetter,
    fetch_grid_point,
    fetch_severe_alerts,
    get_json,
)


def dispatch_storm_check(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    user_agent: str,
    providers: Mapping[Channel, NotificationProvider],
    settings: Settings,
    metrics: WorkerMetrics,
    getter: JsonGetter = get_json,
) -> dict[str, object]:
    """Check severe NWS alerts with a persisted grid mapping and six-hour cooldown."""
    if job.home_id is None:
        raise ValueError("Storm-check job has no home")
    previous_check: datetime | None = None
    with connection.transaction():
        home = connection.execute(
            """SELECT weather_latitude, weather_longitude, weather_grid_office,
                      weather_grid_x, weather_grid_y, weather_grid_checked_at,
                      last_storm_check_at, storm_check_notify_member_ids
               FROM app.homes WHERE id = %s AND storm_check_enabled IS TRUE FOR UPDATE""",
            (job.home_id,),
        ).fetchone()
        if home is None:
            return {"status": "skipped_disabled"}
        (latitude, longitude, office, grid_x, grid_y, checked_at, last_checked, notify_ids) = home
        if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
            raise ValueError("Storm checks require a resolved Census Gazetteer home location")
        if isinstance(last_checked, datetime) and last_checked > now - STORM_COOLDOWN:
            return {"status": "skipped_cooldown"}
        previous_check = last_checked if isinstance(last_checked, datetime) else None
        connection.execute(
            "UPDATE app.homes SET last_storm_check_at = %s WHERE id = %s", (now, job.home_id)
        )
        cache_ttl = timedelta(minutes=settings.weather_grid_cache_ttl_minutes)
        if (
            not isinstance(office, str)
            or not isinstance(grid_x, int)
            or not isinstance(grid_y, int)
            or not isinstance(checked_at, datetime)
            or checked_at <= now - cache_ttl
        ):
            point = fetch_grid_point(float(latitude), float(longitude), user_agent, getter)
            connection.execute(
                """UPDATE app.homes SET weather_grid_office = %s, weather_grid_x = %s,
                       weather_grid_y = %s, weather_grid_checked_at = %s WHERE id = %s""",
                (point.office, point.x, point.y, now, job.home_id),
            )
        else:
            point = GridPoint(office, grid_x, grid_y)
    try:
        alerts = fetch_severe_alerts(float(latitude), float(longitude), user_agent, getter)
    except Exception:
        connection.execute(
            """UPDATE app.homes SET last_storm_check_at = %s
               WHERE id = %s AND last_storm_check_at = %s""",
            (previous_check, job.home_id, now),
        )
        raise
    if not alerts:
        return {"status": "clear", "grid": f"{point.office}/{point.x},{point.y}"}
    camera_rows = connection.execute(
        """SELECT id FROM app.devices WHERE home_id = %s AND is_camera IS TRUE
           AND checks_enabled IS TRUE ORDER BY id""",
        (job.home_id,),
    ).fetchall()
    for (device_id,) in camera_rows:
        if not isinstance(device_id, UUID):
            raise RuntimeError("Postgres returned an invalid storm-check camera")
        enqueue_once(
            connection,
            kind="camera_look",
            home_id=job.home_id,
            payload={
                "device_id": str(device_id),
                "trigger": "storm",
                "alerts": [alert.identifier for alert in alerts],
            },
            run_at=now,
            idempotency_key=f"storm:{job.home_id}:{job.request_id}:{device_id}",
        )
    message = alert_message(alerts)
    delivery_result = notify_members(
        connection,
        job,
        job.home_id,
        notify_ids,
        "storm_check",
        message,
        providers,
        settings,
        metrics,
        now,
    )
    return {
        "status": "alert",
        "alert_count": len(alerts),
        "camera_jobs": len(camera_rows),
        "delivery": delivery_result,
    }
