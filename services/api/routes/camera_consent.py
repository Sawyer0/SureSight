"""Account-holder camera-access consent routes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import FastAPI, Request
from psycopg import connect
from pydantic import BaseModel, ConfigDict
from services.api.account_access import account_holder_member_id
from services.api.authentication import trusted_user_id
from services.api.settings import Settings

from suresight_core.home_consents import record_account_holder_consent

CONSENT_TEXT_VERSION = "camera-access-v1"


class CameraConsentInput(BaseModel):
    """Only the account holder's decision is accepted from the request body."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    accepted: bool


def register_camera_consent_routes(app: FastAPI, settings: Settings) -> None:
    """Register account-holder camera-access consent read, grant, and withdrawal."""
    app.add_api_route(
        "/homes/{home_id}/consent/camera-access",
        get_camera_consent_endpoint(settings),
        methods=["GET"],
    )
    app.add_api_route(
        "/homes/{home_id}/consent/camera-access",
        set_camera_consent_endpoint(settings),
        methods=["POST"],
    )


def get_camera_consent_endpoint(
    settings: Settings,
) -> Callable[[UUID, Request], dict[str, bool]]:
    def get_camera_consent(home_id: UUID, request: Request) -> dict[str, bool]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            member_id = account_holder_member_id(connection, home_id, user_id)
            row = connection.execute(
                """SELECT revoked_at IS NULL FROM app.home_consents
                   WHERE home_id = %s AND member_id = %s AND purpose = 'look_in'""",
                (home_id, member_id),
            ).fetchone()
        return {"accepted": row is not None and row[0] is True}

    return get_camera_consent


def set_camera_consent_endpoint(
    settings: Settings,
) -> Callable[[UUID, CameraConsentInput, Request], dict[str, bool]]:
    def set_camera_consent(
        home_id: UUID, body: CameraConsentInput, request: Request
    ) -> dict[str, bool]:
        user_id, now = trusted_user_id(request), datetime.now(UTC)
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
            connection.transaction(),
        ):
            member_id = account_holder_member_id(connection, home_id, user_id)
            record_account_holder_consent(
                connection,
                home_id=home_id,
                member_id=member_id,
                user_id=user_id,
                purpose="look_in",
                accepted=body.accepted,
                channel="app",
                consent_text_version=CONSENT_TEXT_VERSION,
                now=now,
            )
        return {"accepted": body.accepted}

    return set_camera_consent
