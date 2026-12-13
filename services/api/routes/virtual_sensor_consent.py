"""Resident-controlled virtual-sensor consent routes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict
from services.api.account_access import account_holder_member_id
from services.api.authentication import trusted_user_id
from services.api.settings import Settings

from suresight_core.checkins.consent import record_person_at_home_consent

CONSENT_TEXT_VERSION = "virtual-sensors-v1"


class VirtualSensorConsentInput(BaseModel):
    """Only the resident's decision is accepted from the request body."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    accepted: bool


def register_virtual_sensor_consent_routes(app: FastAPI, settings: Settings) -> None:
    """Register authenticated consent read, grant, and withdrawal operations."""
    app.add_api_route(
        "/homes/{home_id}/consent/virtual-sensors",
        get_consent_endpoint(settings),
        methods=["GET"],
    )
    app.add_api_route(
        "/homes/{home_id}/consent/virtual-sensors",
        set_consent_endpoint(settings),
        methods=["POST"],
    )


def get_consent_endpoint(settings: Settings) -> Callable[[UUID, Request], dict[str, bool]]:
    def get_consent(home_id: UUID, request: Request) -> dict[str, bool]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            member_id = account_holder_member_id(conn, home_id, user_id)
            _require_account_holder_at_home(conn, home_id, member_id, user_id)
            row = conn.execute(
                """SELECT revoked_at IS NULL FROM app.home_consents
                   WHERE home_id = %s AND member_id = %s AND purpose = 'virtual_sensors'""",
                (home_id, member_id),
            ).fetchone()
            return {"accepted": row is not None and row[0] is True}

    return get_consent


def set_consent_endpoint(
    settings: Settings,
) -> Callable[[UUID, VirtualSensorConsentInput, Request], dict[str, bool]]:
    def set_consent(
        home_id: UUID, body: VirtualSensorConsentInput, request: Request
    ) -> dict[str, bool]:
        user_id, now = trusted_user_id(request), datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            try:
                with conn.transaction():
                    member_id = account_holder_member_id(conn, home_id, user_id)
                    _require_account_holder_at_home(conn, home_id, member_id, user_id)
                    record_person_at_home_consent(
                        conn,
                        home_id=home_id,
                        member_id=member_id,
                        user_id=user_id,
                        purpose="virtual_sensors",
                        accepted=body.accepted,
                        channel="app",
                        consent_text_version=CONSENT_TEXT_VERSION,
                        now=now,
                    )
            except HTTPException:
                raise
        return {"accepted": body.accepted}

    return set_consent


def _require_account_holder_at_home(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    member_id: UUID,
    user_id: UUID,
) -> None:
    row = connection.execute(
        """SELECT role, is_person_at_home FROM app.members
           WHERE id = %s AND home_id = %s AND user_id = %s AND invite_status = 'accepted'""",
        (member_id, home_id, user_id),
    ).fetchone()
    if row is None or row[0] != "holder" or row[1] is not True:
        raise HTTPException(
            status_code=403, detail="The account holder must be at home to set consent"
        )
