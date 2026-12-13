"""Private account-holder view of sent alerts and camera coverage checks."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import FastAPI, Request
from psycopg import connect
from services.api.account_access import account_holder_member_id
from services.api.authentication import trusted_user_id
from services.api.settings import Settings


def register_dashboard_activity_routes(app: FastAPI, settings: Settings) -> None:
    """Register the app-only activity endpoint for the verified account holder."""
    app.add_api_route(
        "/homes/{home_id}/activity",
        dashboard_activity_endpoint(settings),
        methods=["GET"],
    )


def dashboard_activity_endpoint(
    settings: Settings,
) -> Callable[[UUID, Request], dict[str, list[dict[str, object]]]]:
    """Return recent delivered alert history and private camera-check outcomes."""

    def get_activity(home_id: UUID, request: Request) -> dict[str, list[dict[str, object]]]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            account_holder_member_id(connection, home_id, user_id)
            alert_rows = connection.execute(
                """SELECT outbox.id, incident.condition, outbox.transition, device.name,
                          outbox.body, outbox.sent_at, outbox.delivery_channel
                   FROM app.condition_alert_outbox AS outbox
                   JOIN app.condition_alert_incidents AS incident
                     ON incident.id = outbox.incident_id
                   JOIN app.devices AS device
                     ON device.id = incident.device_id AND device.home_id = incident.home_id
                   WHERE incident.home_id = %s AND outbox.status = 'sent'
                     AND outbox.transition IN ('opened', 'recovered', 'reminder')
                   ORDER BY outbox.sent_at DESC, outbox.id DESC LIMIT 100""",
                (home_id,),
            ).fetchall()
            check_rows = connection.execute(
                """SELECT device.name, observation.outcome, observation.observed_at
                   FROM app.camera_health_observations AS observation
                   JOIN app.devices AS device
                     ON device.id = observation.device_id AND device.home_id = observation.home_id
                   WHERE observation.home_id = %s
                   ORDER BY observation.observed_at DESC, device.id LIMIT 100""",
                (home_id,),
            ).fetchall()

        alerts: list[dict[str, object]] = []
        for row in alert_rows:
            event_id, condition, transition, camera_name, body, sent_at, channel = row
            if (
                not isinstance(event_id, UUID)
                or not isinstance(condition, str)
                or transition not in {"opened", "recovered", "reminder"}
                or not isinstance(camera_name, str)
                or not isinstance(body, str)
                or not isinstance(sent_at, datetime)
                or channel not in {"push", "email"}
            ):
                raise RuntimeError("Postgres returned invalid account-holder alert history")
            alerts.append(
                {
                    "event_id": str(event_id),
                    "condition": condition,
                    "transition": transition,
                    "camera_name": camera_name,
                    "message": body,
                    "delivered_at": _utc(sent_at).isoformat(),
                    "channel": channel,
                }
            )

        checks: list[dict[str, object]] = []
        for row in check_rows:
            camera_name, outcome, observed_at = row
            if (
                not isinstance(camera_name, str)
                or not isinstance(outcome, str)
                or not isinstance(observed_at, datetime)
            ):
                raise RuntimeError("Postgres returned invalid private camera-check history")
            checks.append(
                {
                    "camera_name": camera_name,
                    "outcome": outcome,
                    "checked_at": _utc(observed_at).isoformat(),
                }
            )
        return {"alerts": alerts, "coverage_checks": checks}

    return get_activity


def _utc(value: datetime) -> datetime:
    """Require timezone-aware timestamps before serializing history."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise RuntimeError("Postgres returned a timezone-naive activity timestamp")
    return value.astimezone(UTC)
