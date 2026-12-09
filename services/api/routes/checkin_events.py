"""Authenticated check-in history and nonblocking event-stream routes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from psycopg import Connection, connect
from psycopg import Error as PsycopgError
from services.api.authentication import trusted_user_id
from services.api.checkin_access import active_member
from services.api.settings import Settings


def register_checkin_event_routes(app: FastAPI, settings: Settings) -> None:
    """Register the authenticated check-in list and SSE endpoints."""
    app.add_api_route("/homes/{home_id}/checkins", _checkins_endpoint(settings), methods=["GET"])
    app.add_api_route("/homes/{home_id}/events", _events_endpoint(settings), methods=["GET"])


def _checkins_endpoint(settings: Settings) -> Callable[[UUID, Request], dict[str, object]]:
    def get_checkins(home_id: UUID, request: Request) -> dict[str, object]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            active_member(conn, home_id, user_id)
            return _checkins_payload(conn, home_id)

    return get_checkins


def _events_endpoint(settings: Settings) -> Callable[[UUID, Request], StreamingResponse]:
    def events(home_id: UUID, request: Request) -> StreamingResponse:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            active_member(conn, home_id, user_id)
        return StreamingResponse(
            event_stream(settings, home_id, user_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return events


async def event_stream(settings: Settings, home_id: UUID, user_id: UUID) -> AsyncIterator[str]:
    """Poll revisions off the event loop and close streams cleanly on errors."""
    revision: str | None = None
    while True:
        try:
            payload = await asyncio.to_thread(
                _authorized_checkins_payload, settings, home_id, user_id
            )
        except HTTPException as error:
            if error.status_code in {401, 403, 404}:
                yield "event: session_invalidated\ndata: {}\n\n"
            else:
                yield "event: stream_unavailable\ndata: {}\n\n"
            return
        except PsycopgError:
            yield "event: stream_unavailable\ndata: {}\n\n"
            return
        updated_value = payload["revision"]
        if not isinstance(updated_value, str):
            raise RuntimeError("Check-in revision is invalid")
        if updated_value != revision:
            revision = updated_value
            event_id = updated_value.replace(" ", "T")
            event_data = json.dumps(jsonable_encoder(payload), separators=(",", ":"))
            yield f"id: {event_id}\nevent: checkins\ndata: {event_data}\n\n"
        else:
            yield ": keep-alive\n\n"
        await asyncio.sleep(10)


def _authorized_checkins_payload(
    settings: Settings, home_id: UUID, user_id: UUID
) -> dict[str, object]:
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
        active_member(conn, home_id, user_id)
        return _checkins_payload(conn, home_id)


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
