"""Authenticated chat ingress with a cancellable private agent SSE stream."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, Field
from services.api.authentication import trusted_user_id
from services.api.routes.chat_confirmations import SupersededResume, supersede_thread_confirmation
from services.api.settings import Settings
from starlette.responses import StreamingResponse

from suresight_core.authz.session_tokens import MemberAccessRole
from suresight_core.http.error_boundaries import request_id_for_request
from suresight_core.jobs.ids import new_ulid
from suresight_core.telemetry import internal_trace_headers


class ChatInput(BaseModel):
    """Public chat input; caller identity is read only from the verified session."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    home_id: UUID
    message: str = Field(min_length=1, max_length=8000)
    thread_id: str | None = Field(default=None, min_length=1, max_length=254)


def register_chat_routes(app: FastAPI, settings: Settings) -> None:
    """Register browser chat streaming without proxying identity from client fields."""

    @app.post("/chat")
    async def chat(body: ChatInput, request: Request) -> StreamingResponse:
        user_id = trusted_user_id(request)
        if settings.agent_internal_url is None or settings.agent_internal_token is None:
            raise HTTPException(status_code=503, detail="Chat service is not configured")
        request_id = request_id_for_request(request)
        now = datetime.now(UTC)
        (
            member_id,
            role,
            is_person_at_home,
            can_look_in,
            thread_id,
            superseded,
        ) = await asyncio.to_thread(_prepare_chat_context, settings, body, user_id, now)
        agent_payload: dict[str, object] = {
            "user_id": str(user_id),
            "member_id": str(member_id),
            "home_id": str(body.home_id),
            "role": role,
            "is_person_at_home": is_person_at_home,
            "can_look_in": can_look_in,
            "channel": "app",
            "request_id": request_id,
            "thread_id": thread_id,
            "message": body.message,
            "superseded_confirmation": (
                superseded.model_dump(mode="json") if superseded is not None else None
            ),
        }
        client = getattr(request.app.state, "agent_http_client", None)
        if not isinstance(client, httpx.AsyncClient):
            raise HTTPException(status_code=503, detail="Chat streaming client is unavailable")
        return StreamingResponse(
            proxy_agent_stream(client, settings, agent_payload),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-SureSight-Request-ID": request_id,
                "X-SureSight-Thread-ID": thread_id,
            },
        )


def _active_chat_member(
    connection: Connection[tuple[object, ...]], home_id: UUID, user_id: UUID
) -> tuple[UUID, MemberAccessRole, bool, bool]:
    row = connection.execute(
        """SELECT id, role, is_person_at_home, can_look_in FROM app.members
           WHERE home_id = %s AND user_id = %s AND invite_status = 'accepted'
           ORDER BY CASE role WHEN 'holder' THEN 0 WHEN 'manager' THEN 1 ELSE 2 END,
                    is_person_at_home DESC
           LIMIT 1""",
        (home_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=403, detail="Active home membership is required")
    if (
        not isinstance(row[0], UUID)
        or type(row[2]) is not bool
        or type(row[3]) is not bool
    ):
        raise RuntimeError("Postgres returned an invalid chat membership")
    if row[1] not in {"holder", "manager", "circle_member"}:
        raise RuntimeError("Postgres returned an invalid chat role")
    role = cast(MemberAccessRole, row[1])
    return row[0], role, row[2], row[3]


def _verify_thread_owner(
    connection: Connection[tuple[object, ...]], thread_id: str, home_id: UUID, member_id: UUID
) -> None:
    row = connection.execute(
        "SELECT 1 FROM app.agent_threads WHERE thread_id = %s AND home_id = %s AND member_id = %s",
        (thread_id, home_id, member_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Chat thread was not found")


def _register_new_thread(
    connection: Connection[tuple[object, ...]],
    thread_id: str,
    home_id: UUID,
    member_id: UUID,
    now: datetime,
) -> None:
    row = connection.execute(
        """INSERT INTO app.agent_threads (thread_id, home_id, member_id, created_at, last_seen_at)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (thread_id) DO NOTHING RETURNING thread_id""",
        (thread_id, home_id, member_id, now, now),
    ).fetchone()
    if row is None or row[0] != thread_id:
        raise HTTPException(status_code=409, detail="Unable to create chat thread")


def _prepare_chat_context(
    settings: Settings, body: ChatInput, user_id: UUID, now: datetime
) -> tuple[
    UUID,
    MemberAccessRole,
    bool,
    bool,
    str,
    SupersededResume | None,
]:
    """Read verified membership and persist thread ownership off the API event loop."""
    with (
        connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
        connection.transaction(),
    ):
        member_id, role, is_person_at_home, can_look_in = _active_chat_member(
            connection, body.home_id, user_id
        )
        thread_id = body.thread_id or new_ulid()
        if body.thread_id is not None:
            _verify_thread_owner(connection, thread_id, body.home_id, member_id)
        else:
            _register_new_thread(connection, thread_id, body.home_id, member_id, now)
        superseded = supersede_thread_confirmation(
            connection, thread_id, body.home_id, member_id, now
        )
    return member_id, role, is_person_at_home, can_look_in, thread_id, superseded


async def proxy_agent_stream(
    client: httpx.AsyncClient, settings: Settings, payload: dict[str, object]
) -> AsyncGenerator[bytes, None]:
    """Proxy the private agent stream and close it when the caller disconnects."""
    if settings.agent_internal_url is None or settings.agent_internal_token is None:
        raise HTTPException(status_code=503, detail="Chat service is not configured")
    request = client.build_request(
        "POST",
        f"{settings.agent_internal_url.rstrip('/')}/internal/chat",
        content=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "X-SureSight-Agent-Token": settings.agent_internal_token.get_secret_value(),
            **internal_trace_headers(),
        },
    )
    response: httpx.Response | None = None
    try:
        response = await client.send(request, stream=True)
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            yield chunk
    except httpx.HTTPError as error:
        raise RuntimeError("Private agent streaming request failed") from error
    finally:
        if response is not None:
            await response.aclose()
