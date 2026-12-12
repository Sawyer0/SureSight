"""Authenticated API chat identity and thread ownership checks."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import nullcontext
from uuid import UUID, uuid4

import httpx
import pytest
import services.api.routes.chat as chat_route
from fastapi import FastAPI, Request
from services.api.routes.chat import register_chat_routes
from services.api.settings import Settings
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response


async def test_chat_uses_verified_membership_and_returns_owned_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, member_id, home_id = uuid4(), uuid4(), uuid4()
    connection = FakeConnection(member_id, is_person_at_home=True)

    def connect_fake(
        _database_url: str, *, autocommit: bool, prepare_threshold: int | None
    ) -> FakeConnection:
        assert autocommit is True
        assert prepare_threshold is None
        return connection

    monkeypatch.setattr(chat_route, "connect", connect_fake)
    forwarded: list[dict[str, object]] = []

    def agent_response(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-suresight-agent-token"] == "x" * 32
        forwarded.append(json.loads(request.content))
        return httpx.Response(200, content=b"event: done\ndata: {}\n\n")

    app = FastAPI()
    app.state.agent_http_client = httpx.AsyncClient(transport=httpx.MockTransport(agent_response))

    @app.middleware("http")
    async def attach_verified_user(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        request.state.user_id = user_id
        return await call_next(request)

    register_chat_routes(app, _settings())

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post("/chat", json={"home_id": str(home_id), "message": "Check in"})
    await app.state.agent_http_client.aclose()

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-suresight-thread-id"]
    assert response.headers["x-suresight-request-id"]
    assert forwarded[0]["user_id"] == str(user_id)
    assert forwarded[0]["member_id"] == str(member_id)
    assert forwarded[0]["home_id"] == str(home_id)
    assert forwarded[0]["role"] == "holder"
    assert forwarded[0]["is_person_at_home"] is True
    assert forwarded[0]["thread_id"] == response.headers["x-suresight-thread-id"]
    assert connection.inserted_thread == response.headers["x-suresight-thread-id"]


async def test_chat_does_not_accept_client_supplied_identity() -> None:
    app = FastAPI()
    app.state.agent_http_client = httpx.AsyncClient()
    register_chat_routes(app, _settings())

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/chat",
            json={
                "home_id": str(uuid4()),
                "message": "Check in",
                "role": "holder",
                "user_id": str(uuid4()),
            },
        )
    await app.state.agent_http_client.aclose()

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_closing_chat_stream_closes_the_private_agent_response() -> None:
    closed = False

    class WaitingStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"event: session\n\n"
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, stream=WaitingStream()))
    )
    stream = chat_route.proxy_agent_stream(
        client,
        _settings(),
        {"message": "Check in"},
    )

    assert await anext(stream) == b"event: session\n\n"
    await stream.aclose()
    await client.aclose()

    assert closed


class FakeResult:
    def __init__(self, one: tuple[object, ...] | None = None) -> None:
        self.one = one

    def fetchone(self) -> tuple[object, ...] | None:
        return self.one

    def fetchall(self) -> list[tuple[object, ...]]:
        return []


class FakeConnection:
    def __init__(self, member_id: UUID, *, is_person_at_home: bool = False) -> None:
        self.member_id = member_id
        self.is_person_at_home = is_person_at_home
        self.inserted_thread: str | None = None

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def transaction(self):
        return nullcontext()

    def execute(self, query: str, params: tuple[object, ...]) -> FakeResult:
        if "SELECT id, role, is_person_at_home, can_look_in FROM app.members" in query:
            return FakeResult((self.member_id, "holder", self.is_person_at_home, False))
        if "INSERT INTO app.agent_threads" in query:
            self.inserted_thread = str(params[0])
            return FakeResult((self.inserted_thread,))
        return FakeResult()


def _settings() -> Settings:
    return Settings.model_validate(
        {
            "database_url": "postgresql://unused",
            "app_alembic_head": "head",
            "agent_internal_url": "http://agent.invalid",
            "agent_internal_token": "x" * 32,
        }
    )
