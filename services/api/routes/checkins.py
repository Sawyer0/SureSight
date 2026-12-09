"""Authenticated check-in creation and response routes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import connect
from pydantic import BaseModel, ConfigDict
from services.api.authentication import trusted_user_id
from services.api.checkin_access import active_member
from services.api.routes.checkin_events import register_checkin_event_routes
from services.api.routes.home_status import register_home_status_route
from services.api.settings import Settings

from suresight_core.checkins.actions import answer_check_in, create_extra_check_in
from suresight_core.checkins.errors import CheckInError

CheckInAnswer = Literal["okay", "help", "later", "away"]


class CheckInAnswerInput(BaseModel):
    """Answer accepted from the verified person-at-home session."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    answer: CheckInAnswer


def register_checkin_routes(app: FastAPI, settings: Settings) -> None:
    """Register authenticated home check-in operations and read routes."""
    register_home_status_route(app, settings)
    register_checkin_event_routes(app, settings)
    app.add_api_route(
        "/homes/{home_id}/checkins/extra",
        _extra_checkin_endpoint(settings),
        methods=["POST"],
        status_code=201,
    )
    app.add_api_route(
        "/homes/{home_id}/checkins/{check_in_id}/answer",
        _answer_checkin_endpoint(settings),
        methods=["POST"],
    )


def _extra_checkin_endpoint(
    settings: Settings,
) -> Callable[[UUID, Request], dict[str, str]]:
    def create_extra(home_id: UUID, request: Request) -> dict[str, str]:
        user_id, now = trusted_user_id(request), datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            try:
                with conn.transaction():
                    member_id, role = active_member(conn, home_id, user_id)
                    check_in_id = create_extra_check_in(
                        conn,
                        home_id=home_id,
                        member_id=member_id,
                        user_id=user_id,
                        member_role=role,
                        now=now,
                    )
            except CheckInError as error:
                raise _http_error(error) from error
        return {"check_in_id": str(check_in_id), "status": "scheduled"}

    return create_extra


def _answer_checkin_endpoint(
    settings: Settings,
) -> Callable[[UUID, UUID, CheckInAnswerInput, Request], dict[str, str]]:
    def answer(
        home_id: UUID,
        check_in_id: UUID,
        body: CheckInAnswerInput,
        request: Request,
    ) -> dict[str, str]:
        user_id, now = trusted_user_id(request), datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            try:
                with conn.transaction():
                    member_id, role = active_member(conn, home_id, user_id)
                    result = answer_check_in(
                        conn,
                        home_id=home_id,
                        check_in_id=check_in_id,
                        member_id=member_id,
                        user_id=user_id,
                        member_role=role,
                        channel="app",
                        answer=body.answer,
                        now=now,
                    )
            except CheckInError as error:
                raise _http_error(error) from error
        return {"status": result}

    return answer


def _http_error(error: CheckInError) -> HTTPException:
    status = {
        "NOT_FOUND": 404,
        "FORBIDDEN_ROLE": 403,
        "NOT_ALLOWED": 409,
        "CONSENT_PENDING": 409,
        "LATER_USED": 409,
        "CONFLICT": 409,
    }.get(error.code, 400)
    return HTTPException(status_code=status, detail=str(error))
