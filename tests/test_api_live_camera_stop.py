"""Owner authorization and idempotency for live-session stop requests."""

from __future__ import annotations

from collections.abc import Callable
from typing import ParamSpec, TypeVar
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from pydantic import SecretStr
from services.api.routes import live_camera_stop
from services.api.routes.live_camera import register_live_camera_stop_route
from services.api.settings import Settings
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response as StarletteResponse

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.db.live_camera_sessions import DueLiveCameraSession
from suresight_core.ring.settings import RingSettings

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)

P = ParamSpec("P")
R = TypeVar("R")
_LOCATION = "https://api.amazonvision.com/session/abc?location=opaque-value"


async def run_inline[**P, R](func: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Run synchronous database fakes inline without worker threads."""
    return func(*args, **kwargs)


def make_app(
    user_id: UUID, ring_transport: Callable[[httpx.Request], httpx.Response], signing_key: str
) -> FastAPI:
    """Build the authenticated stop endpoint with a fake Ring transport."""
    settings = Settings(
        database_url="postgresql://localhost/test",
        app_alembic_head="head",
        live_view_signing_key=SecretStr(signing_key),
    )
    app = FastAPI()
    ring_settings = RingSettings.model_construct(
        api_base_url="https://api.amazonvision.com",
        app_name="SureSight",
        app_version="test",
        hardware_id=UUID("00000000-0000-4000-8000-000000000001"),
    )
    register_live_camera_stop_route(
        app,
        settings,
        ring_settings,
    )
    app.state.ring_http_client = httpx.AsyncClient(transport=httpx.MockTransport(ring_transport))

    class AuthMiddleware(BaseHTTPMiddleware):
        async def dispatch(
            self, request: Request, call_next: RequestResponseEndpoint
        ) -> StarletteResponse:
            request.state.user_id = user_id
            return await call_next(request)

    app.add_middleware(AuthMiddleware)
    return app


@pytest.mark.asyncio
async def test_owner_stop_deletes_exact_location_once_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Allow the owner to delete the Ring session once and close it idempotently."""
    user_id, session_id, link_id = uuid4(), uuid4(), uuid4()
    deleted: list[str] = []
    state = {"closed": False}

    def ring(request: httpx.Request) -> httpx.Response:
        deleted.append(str(request.url))
        assert request.headers["authorization"] == "Bearer ring-token-test"
        assert request.headers["user-agent"] == "SureSight/test"
        assert request.headers["hardware_id"] == "00000000-0000-4000-8000-000000000001"
        return httpx.Response(204)

    def access_token(*_: object) -> str:
        return "ring-token-test"

    def load_session(*_: object) -> tuple[str, DueLiveCameraSession | None]:
        if state["closed"]:
            return "closed", None
        return "active", DueLiveCameraSession(session_id, link_id, _LOCATION)

    def mark_closed(*_: object) -> None:
        state["closed"] = True

    monkeypatch.setattr(live_camera_stop, "run_in_threadpool", run_inline)
    monkeypatch.setattr(live_camera_stop, "access_token", access_token)
    monkeypatch.setattr(live_camera_stop, "load_owned_session", load_session)
    monkeypatch.setattr(live_camera_stop, "mark_closed", mark_closed)
    app = make_app(user_id, ring, suresight_test_keys.text("api-live-camera-stop"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suresight"
    ) as client:
        first = await client.delete(f"/v1/live/sessions/{session_id}")
        second = await client.delete(f"/v1/live/sessions/{session_id}")
    await app.state.ring_http_client.aclose()
    assert first.status_code == second.status_code == 204
    assert deleted == [_LOCATION]


@pytest.mark.asyncio
async def test_non_owner_cannot_stop_another_members_live_session(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Reject a member who does not own the live Ring session."""
    user_id, session_id = uuid4(), uuid4()
    calls: list[str] = []

    def ring(_: httpx.Request) -> httpx.Response:
        calls.append("ring")
        return httpx.Response(204)

    def no_owned_session(*_: object) -> None:
        return None

    monkeypatch.setattr(live_camera_stop, "run_in_threadpool", run_inline)
    monkeypatch.setattr(live_camera_stop, "load_owned_session", no_owned_session)
    app = make_app(user_id, ring, suresight_test_keys.text("api-live-camera-stop"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suresight"
    ) as client:
        response = await client.delete(f"/v1/live/sessions/{session_id}")
    await app.state.ring_http_client.aclose()
    assert response.status_code == 404
    assert calls == []


@pytest.mark.asyncio
async def test_ring_close_failure_returns_gateway_error_and_keeps_session_retryable(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Keep the session retryable when Ring rejects the close request."""
    user_id, session_id, link_id = uuid4(), uuid4(), uuid4()
    closed: list[UUID] = []

    def ring(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    def access_token(*_: object) -> str:
        return "ring-token-test"

    def load_session(*_: object) -> tuple[str, DueLiveCameraSession]:
        return "active", DueLiveCameraSession(session_id, link_id, _LOCATION)

    def mark_closed(*_: object) -> None:
        closed.append(session_id)

    monkeypatch.setattr(live_camera_stop, "run_in_threadpool", run_inline)
    monkeypatch.setattr(live_camera_stop, "access_token", access_token)
    monkeypatch.setattr(live_camera_stop, "load_owned_session", load_session)
    monkeypatch.setattr(live_camera_stop, "mark_closed", mark_closed)
    app = make_app(user_id, ring, suresight_test_keys.text("api-live-camera-stop"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suresight"
    ) as client:
        response = await client.delete(f"/v1/live/sessions/{session_id}")
    await app.state.ring_http_client.aclose()
    assert response.status_code == 502
    assert closed == []
