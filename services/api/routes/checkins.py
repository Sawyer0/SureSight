"""Authenticated check-in status, response, and event-stream endpoints."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict
from services.api.routes.auth_common import trusted_user
from services.api.settings import Settings

from suresight_core.checkins.actions import answer_check_in, create_extra_check_in
from suresight_core.checkins.errors import CheckInError

CheckInAnswer = Literal["okay", "help", "later", "away"]


class CheckInAnswerInput(BaseModel):
    """Answer accepted from the verified person-at-home session."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    answer: CheckInAnswer


def register_checkin_routes(app: FastAPI, settings: Settings) -> None:
    """Register home-bound check-in endpoints."""
    app.add_api_route(
        "/homes/{home_id}/checkins",
        _checkins_endpoint(settings),
        methods=["GET"],
    )
    app.add_api_route(
        "/homes/{home_id}/events",
        _events_endpoint(settings),
        methods=["GET"],
    )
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


def _checkins_endpoint(settings: Settings):
    def get_checkins(home_id: UUID, request: Request) -> dict[str, object]:
        user_id = trusted_user(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            _active_member(conn, home_id, user_id)
            return _checkins_payload(conn, home_id)

    return get_checkins


def _events_endpoint(settings: Settings):
    def events(home_id: UUID, request: Request) -> StreamingResponse:
        user_id = trusted_user(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            _active_member(conn, home_id, user_id)
        return StreamingResponse(
            _event_stream(settings, home_id, user_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return events


def _extra_checkin_endpoint(settings: Settings):
    def create_extra(home_id: UUID, request: Request) -> dict[str, str]:
        user_id, now = trusted_user(request), datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            try:
                with conn.transaction():
                    member_id, role = _active_member(conn, home_id, user_id)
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


def _answer_checkin_endpoint(settings: Settings):
    def answer(
        home_id: UUID,
        check_in_id: UUID,
        body: CheckInAnswerInput,
        request: Request,
    ) -> dict[str, str]:
        user_id, now = trusted_user(request), datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            try:
                with conn.transaction():
                    member_id, role = _active_member(conn, home_id, user_id)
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


def _event_stream(settings: Settings, home_id: UUID, user_id: UUID) -> Iterator[str]:
    revision: str | None = None
    while True:
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            _active_member(conn, home_id, user_id)
            payload = _checkins_payload(conn, home_id)
        updated_value = payload["revision"]
        if not isinstance(updated_value, str):
            raise RuntimeError("Check-in revision is invalid")
        updated = updated_value
        if updated != revision:
            revision = updated
            event_id = str(updated).replace(" ", "T")
            event_data = json.dumps(jsonable_encoder(payload), separators=(",", ":"))
            yield f"id: {event_id}\nevent: checkins\ndata: {event_data}\n\n"
        else:
            yield ": keep-alive\n\n"
        time.sleep(10)


def _checkins_payload(conn: Connection[tuple[object, ...]], home_id: UUID) -> dict[str, object]:
    home = conn.execute(
        """SELECT checkins_enabled, timezone, updated_at
           FROM app.homes WHERE id = %s""",
        (home_id,),
    ).fetchone()
    if home is None:
        raise HTTPException(status_code=404, detail="Home was not found")
    rows = conn.execute(
        """SELECT id, kind, scheduled_for, status, prompted_at, confirmed_at, confirmed_via,
                  updated_at
           FROM app.check_ins WHERE home_id = %s
           ORDER BY scheduled_for DESC LIMIT 20""",
        (home_id,),
    ).fetchall()
    if not isinstance(home[1], str):
        raise RuntimeError("Home timezone is invalid")
    check_ins = [
        {
            "id": str(row[0]),
            "kind": row[1],
            "scheduled_for": row[2],
            "status": row[3],
            "prompted_at": row[4],
            "confirmed_at": row[5],
            "confirmed_via": row[6],
        }
        for row in rows
    ]
    timestamps = [home[2], *(row[7] for row in rows)]
    revision = max(timestamp for timestamp in timestamps if isinstance(timestamp, datetime))
    return {
        "home_id": str(home_id),
        "checkins_enabled": home[0],
        "timezone": home[1],
        "check_ins": check_ins,
        "revision": revision.isoformat(),
    }


def _active_member(
    conn: Connection[tuple[object, ...]], home_id: UUID, user_id: UUID
) -> tuple[UUID, str]:
    row = conn.execute(
        """SELECT id, role FROM app.members
           WHERE home_id = %s AND user_id = %s AND invite_status = 'accepted'
           ORDER BY CASE role WHEN 'person_at_home' THEN 0 WHEN 'holder' THEN 1 ELSE 2 END
           LIMIT 1""",
        (home_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=403, detail="Active home membership is required")
    if not isinstance(row[0], UUID) or not isinstance(row[1], str):
        raise RuntimeError("Postgres returned an invalid membership")
    return row[0], row[1]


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
