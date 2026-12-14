"""Verified account-holder notification and package-wait settings."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, time
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import connect
from psycopg.types.json import Jsonb
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)
from services.api.account_access import account_holder_member_id
from services.api.authentication import trusted_user_id
from services.api.settings import Settings


class QuietHoursInput(BaseModel):
    """Local wall-clock bounds for non-urgent notifications."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    start: StrictStr
    end: StrictStr

    @field_validator("start", "end")
    @classmethod
    def validate_bound(cls, value: str) -> str:
        if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) is None:
            raise ValueError("quiet-hours bounds must use HH:MM")
        time.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def distinct_bounds(self) -> QuietHoursInput:
        if self.start == self.end:
            raise ValueError("quiet-hours start and end must differ")
        return self


class ConditionAlertSettingsInput(BaseModel):
    """Caller-controlled alerts preferences scoped to the verified account holder."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    push_enabled: StrictBool
    email_enabled: StrictBool
    quiet_hours: QuietHoursInput | None
    package_wait_hours: StrictInt = Field(ge=1, le=24)


def register_condition_alert_settings_routes(app: FastAPI, settings: Settings) -> None:
    """Register holder-owned alert settings operations."""

    app.add_api_route(
        "/homes/{home_id}/condition-alert-settings",
        get_condition_alert_settings_endpoint(settings),
        methods=["GET"],
    )
    app.add_api_route(
        "/homes/{home_id}/condition-alert-settings",
        update_condition_alert_settings_endpoint(settings),
        methods=["PUT"],
    )


def get_condition_alert_settings_endpoint(
    settings: Settings,
) -> Callable[[UUID, Request], dict[str, object]]:
    def get_settings(home_id: UUID, request: Request) -> dict[str, object]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            member_id = account_holder_member_id(connection, home_id, user_id)
            row = connection.execute(
                """SELECT member.channels, member.quiet_hours, home.package_wait_hours,
                          (user_row.email IS NOT NULL)
                   FROM app.members member JOIN app.homes home ON home.id = member.home_id
                   JOIN app.users user_row ON user_row.id = member.user_id
                   WHERE member.id = %s AND home.id = %s""",
                (member_id, home_id),
            ).fetchone()
        if row is None:
            raise RuntimeError("Verified holder settings disappeared during read")
        channels, quiet_hours, package_wait_hours, email_verified = row
        if (
            not isinstance(channels, list)
            or type(package_wait_hours) is not int
            or type(email_verified) is not bool
        ):
            raise RuntimeError("Postgres returned invalid account-holder alert settings")
        return {
            "push_enabled": "push" in channels,
            "email_enabled": "email" in channels,
            "email_verified": email_verified,
            "quiet_hours": quiet_hours,
            "package_wait_hours": package_wait_hours,
        }

    return get_settings


def update_condition_alert_settings_endpoint(
    settings: Settings,
) -> Callable[[UUID, ConditionAlertSettingsInput, Request], dict[str, object]]:
    def update_settings(
        home_id: UUID, body: ConditionAlertSettingsInput, request: Request
    ) -> dict[str, object]:
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        if not body.push_enabled and not body.email_enabled:
            raise HTTPException(
                status_code=422, detail="At least one alert channel must stay enabled"
            )
        channels = [
            channel
            for channel, enabled in (("push", body.push_enabled), ("email", body.email_enabled))
            if enabled
        ]
        quiet_hours = None if body.quiet_hours is None else body.quiet_hours.model_dump()
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
            connection.transaction(),
        ):
            member_id = account_holder_member_id(connection, home_id, user_id)
            if body.email_enabled:
                email_row = connection.execute(
                    "SELECT email FROM app.users WHERE id = %s", (user_id,)
                ).fetchone()
                if (
                    email_row is None
                    or not isinstance(email_row[0], str)
                    or "@" not in email_row[0]
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Verify an email address before enabling email alerts",
                    )
            connection.execute(
                """UPDATE app.members SET channels = %s, quiet_hours = %s, updated_at = %s
                   WHERE id = %s AND home_id = %s""",
                (
                    channels,
                    None if quiet_hours is None else Jsonb(quiet_hours),
                    now,
                    member_id,
                    home_id,
                ),
            )
            connection.execute(
                "UPDATE app.homes SET package_wait_hours = %s, updated_at = %s WHERE id = %s",
                (body.package_wait_hours, now, home_id),
            )
            pending_alerts = connection.execute(
                """UPDATE app.condition_alert_outbox AS outbox
                   SET due_at = incident.opened_at + (%s * INTERVAL '1 hour'), updated_at = %s
                   FROM app.condition_alert_incidents AS incident
                   WHERE outbox.incident_id = incident.id AND incident.home_id = %s
                     AND incident.condition = 'package_waiting' AND incident.status = 'open'
                     AND outbox.transition = 'opened' AND outbox.status IN ('queued', 'deferred')
                   RETURNING outbox.id, outbox.due_at""",
                (body.package_wait_hours, now, home_id),
            ).fetchall()
            for outbox_id, due_at in pending_alerts:
                if not isinstance(outbox_id, UUID) or not isinstance(due_at, datetime):
                    raise RuntimeError("Postgres returned an invalid package alert schedule")
                connection.execute(
                    """UPDATE app.worker_jobs SET run_at = %s, updated_at = %s
                       WHERE kind = 'condition_alert_delivery' AND status = 'queued'
                         AND idempotency_key = %s""",
                    (due_at, now, f"condition-alert:{outbox_id}"),
                )
        return {
            "push_enabled": body.push_enabled,
            "email_enabled": body.email_enabled,
            "email_verified": True,
            "quiet_hours": quiet_hours,
            "package_wait_hours": body.package_wait_hours,
        }

    return update_settings
