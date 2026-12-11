"""SSE stream lifecycle tests without opening database connections."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg import OperationalError
from services.api.routes import checkin_events
from services.api.settings import Settings

from support_keys import SureSightTestKeys


def test_checkin_stream_closes_cleanly_when_membership_is_revoked(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    calls = 0

    async def fake_to_thread(function: Callable[..., object], *args: object) -> dict[str, object]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "revision": "2026-12-09T00:00:00+00:00",
                "check_ins": [],
                "checkins_enabled": True,
            }
        raise HTTPException(status_code=403, detail="Membership was revoked")

    monkeypatch.setattr(checkin_events.asyncio, "to_thread", fake_to_thread)
    settings = Settings(
        database_url="postgresql://invalid",
        app_alembic_head="020_camera_consent_read_access",
        agent_internal_token=suresight_test_keys.secret("api-agent-internal"),
    )

    async def collect() -> list[str]:
        return [chunk async for chunk in checkin_events.event_stream(settings, uuid4(), uuid4())]

    chunks = asyncio.run(collect())
    assert len(chunks) == 2
    assert "event: checkins" in chunks[0]
    assert chunks[1] == "event: session_invalidated\ndata: {}\n\n"


def test_checkin_stream_closes_cleanly_after_database_disconnect(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    async def unavailable_to_thread(
        function: Callable[..., object], *args: object
    ) -> dict[str, object]:
        raise OperationalError("database connection lost")

    monkeypatch.setattr(checkin_events.asyncio, "to_thread", unavailable_to_thread)
    settings = Settings(
        database_url="postgresql://invalid",
        app_alembic_head="020_camera_consent_read_access",
        agent_internal_token=suresight_test_keys.secret("api-agent-internal"),
    )

    async def collect() -> list[str]:
        return [chunk async for chunk in checkin_events.event_stream(settings, uuid4(), uuid4())]

    assert asyncio.run(collect()) == ["event: stream_unavailable\ndata: {}\n\n"]
