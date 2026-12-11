"""Durable worker camera domain behavior."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.delivery_router import deliver_notification
from suresight_core.channels.delivery_types import (
    Channel,
    DeliveryKind,
    Notification,
    NotificationProvider,
)
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.weather.nws_alerts import (
    SevereAlert,
)


def notify_members(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    home_id: UUID,
    raw_recipients: object,
    kind: str,
    body: str,
    providers: Mapping[Channel, NotificationProvider],
    settings: Settings,
    metrics: WorkerMetrics,
    now: datetime,
) -> str:
    if not isinstance(raw_recipients, list):
        raise RuntimeError("Notification recipients are invalid")
    sent = 0
    recipient_ids = cast(list[object], raw_recipients)
    for member_id in recipient_ids:
        if not isinstance(member_id, UUID):
            raise RuntimeError("Notification recipient is not a UUID")
        result = deliver_notification(
            connection,
            Notification(
                home_id=home_id,
                member_id=member_id,
                kind=cast(DeliveryKind, kind),
                request_id=job.request_id,
                body=body,
            ),
            providers,
            metrics.delivery,
            now,
            text_enabled=settings.text_enabled,
            app_env=settings.app_env,
            staging_override=settings.billing_staging_override,
        )
        if result.status == "sent":
            sent += 1
    return f"sent:{sent}"


def alert_message(alerts: Sequence[SevereAlert]) -> str:
    titles = "; ".join(alert.headline[:120] for alert in alerts[:3])
    return f"Severe weather alert for your area: {titles}"
