"""Ring link-lapsed notification delivery."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from psycopg import Connection
from services.worker.checkin_jobs import (
    enqueue_delivery_retry,
    job_home_id,
    text_delivery_enabled,
)
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.delivery_router import deliver_notification
from suresight_core.channels.delivery_types import Channel, Notification, NotificationProvider
from suresight_core.jobs.job_records import WorkerJob


def dispatch_ring_link_lapsed(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    home_id = job_home_id(job)
    holder = connection.execute(
        """SELECT member.id FROM app.homes home JOIN app.members member
           ON member.home_id = home.id AND member.user_id = home.holder_user_id
           WHERE home.id = %s AND member.role = 'holder' AND member.invite_status = 'accepted'
           ORDER BY member.id LIMIT 1""",
        (home_id,),
    ).fetchone()
    if holder is None:
        return {"status": "no_holder_member"}
    if not isinstance(holder[0], UUID):
        raise RuntimeError("Postgres returned an invalid holder membership")
    result = deliver_notification(
        connection,
        Notification(
            home_id=home_id,
            member_id=holder[0],
            kind="ring_link_lapsed",
            request_id=job.request_id,
            body="Your Ring link needs attention.",
        ),
        providers,
        metrics.delivery,
        now,
        text_enabled=text_delivery_enabled(settings),
        app_env=settings.app_env,
        staging_override=settings.billing_staging_override,
    )
    if result.status == "deferred":
        enqueue_delivery_retry(
            connection,
            kind="ring_link_lapsed",
            home_id=home_id,
            payload=dict(job.payload),
            request_id=job.request_id,
            retry_at=result.retry_at,
            idempotency_key_prefix=f"ring-link-lapsed-delivery-retry:{job.request_id}",
        )
    return {"delivery_status": result.status}
