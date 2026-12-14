"""Caller approval transport for persisted change confirmations."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict
from services.api.authentication import trusted_user_id
from services.api.confirmation_details import register_confirmation_detail_route
from services.api.settings import Settings

from suresight_core.changes.application import apply_confirmed_changes
from suresight_core.changes.confirmation_types import ConfirmationError, PendingConfirmation
from suresight_core.changes.confirmations import (
    lock_pending_confirmation,
    record_confirmation_response,
)
from suresight_core.http.error_boundaries import request_id_for_request
from suresight_core.jobs.worker_jobs import enqueue_worker_job

ConfirmationAction = Literal["accept", "decline"]


class ConfirmationResponse(BaseModel):
    """The only client supplied value accepted by the confirmation route."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    action: ConfirmationAction


def register_confirmation_routes(
    app: FastAPI,
    settings: Settings,
) -> None:
    """Register the verified-user approval endpoint."""
    register_confirmation_detail_route(app, settings)

    @app.post("/confirm/{confirmation_id}", status_code=202)
    def confirm_change(
        confirmation_id: UUID,
        body: ConfirmationResponse,
        request: Request,
    ) -> dict[str, str]:
        user_id = trusted_user_id(request)
        request_id = request_id_for_request(request)
        with connect(
            settings.database_url,
            autocommit=True,
            prepare_threshold=None,
        ) as connection:
            try:
                with connection.transaction():
                    confirmation = lock_pending_confirmation(connection, confirmation_id)
                    member_id = _required_approver_member(connection, confirmation, user_id)
                    transition = record_confirmation_response(
                        connection,
                        confirmation_id=confirmation_id,
                        member_id=member_id,
                        action=body.action,
                        now=datetime.now(UTC),
                    )
                    confirmation = transition.confirmation
                    if transition.ready_to_apply:
                        verify_confirmation_actor(connection, confirmation)
                        apply_confirmed_changes(
                            connection,
                            confirmation,
                            datetime.now(UTC),
                            request_id=request_id,
                            app_env=settings.app_env,
                            staging_override=settings.billing_staging_override,
                        )
                        enqueue_change_applied(
                            connection, confirmation, datetime.now(UTC), request_id=request_id
                        )
                        confirmation = replace(confirmation, status="applied")
            except ConfirmationError:
                raise

        return {"status": confirmation.status}


def _required_approver_member(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    user_id: UUID,
) -> UUID:
    row = connection.execute(
        """
        SELECT id FROM app.members
        WHERE home_id = %s AND user_id = %s AND invite_status = 'accepted'
        FOR SHARE
        """,
        (confirmation.home_id, user_id),
    ).fetchone()
    if row is None or row[0] not in confirmation.required_approver_ids:
        raise HTTPException(status_code=403, detail="User is not a required active approver")
    if not isinstance(row[0], UUID):
        raise RuntimeError("Postgres returned an invalid member ID")
    return row[0]


def verify_confirmation_actor(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
) -> None:
    row = connection.execute(
        """
        SELECT user_id, role, can_look_in, is_person_at_home FROM app.members
        WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
        FOR SHARE
        """,
        (confirmation.actor_member_id, confirmation.home_id),
    ).fetchone()
    expected = (
        confirmation.actor_user_id,
        confirmation.actor_role,
        confirmation.actor_can_look_in,
        confirmation.actor_is_person_at_home,
    )
    if row != expected:
        raise HTTPException(
            status_code=403,
            detail="The initiating member's active role or permissions have changed",
        )


def enqueue_change_applied(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    now: datetime,
    request_id: str | None = None,
) -> None:
    enqueue_worker_job(
        connection,
        kind="change_applied",
        payload={
            "confirmation_id": str(confirmation.id),
            "member_id": str(confirmation.actor_member_id),
        },
        run_at=now,
        home_id=confirmation.home_id,
        idempotency_key=f"change-applied:{confirmation.id}",
        request_id=request_id,
    )
