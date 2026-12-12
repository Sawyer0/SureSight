"""Caller approval transport for persisted change confirmations."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request as UrlRequest
from urllib.request import urlopen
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
from suresight_core.domain.errors import SureSightError
from suresight_core.http.error_boundaries import request_id_for_request
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.telemetry import internal_trace_headers

logger = logging.getLogger(__name__)
ConfirmationAction = Literal["accept", "decline"]


class AgentResumeError(SureSightError):
    """An authenticated internal agent resume request failed."""

    def __init__(self, message: str) -> None:
        super().__init__("AGENT_RESUME_FAILED", message)


class ConfirmationResponse(BaseModel):
    """The only client supplied value accepted by the confirmation route."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    action: ConfirmationAction


class ConfirmationResumeClient(Protocol):
    """Private service interface for resuming a caller's suspended agent turn."""

    def resume(
        self,
        confirmation: PendingConfirmation,
        action: ConfirmationAction,
        request_id: str | None = None,
    ) -> None:
        """Request a durable, authenticated agent resume."""


class HttpConfirmationResumeClient:
    """Authenticated HTTP client for the agent's internal resume endpoint."""

    def __init__(self, settings: Settings) -> None:
        if not settings.agent_internal_url:
            raise ValueError("SURESIGHT_API_AGENT_INTERNAL_URL is required for agent resume")
        if settings.agent_internal_token is None:
            raise ValueError("SURESIGHT_API_AGENT_INTERNAL_TOKEN is required for agent resume")
        self._url = f"{settings.agent_internal_url.rstrip('/')}/internal/resume"
        self._token = settings.agent_internal_token.get_secret_value()

    def resume(
        self,
        confirmation: PendingConfirmation,
        action: ConfirmationAction,
        request_id: str | None = None,
    ) -> None:
        request = UrlRequest(
            self._url,
            data=json.dumps(
                _resume_payload(confirmation, action, request_id)
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-SureSight-Agent-Token": self._token,
                **internal_trace_headers(),
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=5.0) as response:
                if response.status < 200 or response.status >= 300:
                    raise AgentResumeError("Agent rejected the confirmation resume")
        except (HTTPError, URLError, TimeoutError) as error:
            raise AgentResumeError("Agent resume request failed") from error


def register_confirmation_routes(
    app: FastAPI,
    settings: Settings,
    resume_client: ConfirmationResumeClient | None = None,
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
        active_resume_client = resume_client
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

        resume_action: ConfirmationAction | None = None
        if transition.changed and confirmation.status == "approved" and body.action == "accept":
            resume_action = "accept"
        elif transition.changed and confirmation.status == "declined" and body.action == "decline":
            resume_action = "decline"
        if confirmation.approval_mode == "caller_only" and resume_action is not None:
            try:
                if active_resume_client is None:
                    active_resume_client = HttpConfirmationResumeClient(settings)
                active_resume_client.resume(
                    confirmation, resume_action, request_id
                )
            except (AgentResumeError, ValueError):
                logger.exception(
                    "confirmation_resume_request_failed",
                    extra={"confirmation_id": str(confirmation.id)},
                )
                raise HTTPException(
                    status_code=503,
                    detail="Approval was recorded; agent resume is queued for retry",
                ) from None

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


def _resume_payload(
    confirmation: PendingConfirmation,
    action: ConfirmationAction,
    request_id: str | None = None,
) -> dict[str, object]:
    """Send only the persisted session identity snapshot to the private agent."""
    return {
        "confirmation_id": str(confirmation.id),
        "action": action,
        "status": confirmation.status,
        "thread_id": confirmation.langgraph_thread_id,
        "elicitation_id": confirmation.elicitation_id,
        "user_id": str(confirmation.actor_user_id),
        "member_id": str(confirmation.actor_member_id),
        "home_id": str(confirmation.home_id),
        "role": confirmation.actor_role,
        "is_person_at_home": confirmation.actor_is_person_at_home,
        "can_look_in": confirmation.actor_can_look_in,
        "channel": confirmation.channel,
        "request_id": request_id if request_id is not None else new_ulid(),
    }
