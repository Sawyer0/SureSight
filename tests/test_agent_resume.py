"""Focused tests for the private agent confirmation-resume boundary."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import pytest
import services.agent.resume as resume_module
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from services.agent.resume import (
    ResumeRequest,
    register_resume_route,
    validate_resume_state,
)
from services.agent.settings import Settings

from suresight_core.authz.session_tokens import verify_session_token


def test_resume_request_rejects_caller_identity_fields() -> None:
    with pytest.raises(ValidationError):
        ResumeRequest.model_validate(
            {"confirmation_id": str(uuid4()), "action": "accept", "user_id": str(uuid4())}
        )


@pytest.mark.parametrize(
    ("status", "action"),
    [
        ("approved", "accept"),
        ("applied", "accept"),
        ("declined", "decline"),
        ("expired", "cancel"),
        ("superseded", "cancel"),
    ],
)
def test_resume_action_matches_terminal_status(status: str, action: str) -> None:
    validate_resume_state(status, action)  # type: ignore[arg-type]


def test_resume_rejects_status_action_mismatch() -> None:
    with pytest.raises(HTTPException) as raised:
        validate_resume_state("pending", "accept")  # type: ignore[arg-type]
    assert raised.value.status_code == 409


@pytest.mark.asyncio
async def test_private_resume_route_rejects_missing_internal_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SURESIGHT_AGENT_DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("SURESIGHT_AGENT_DATABASE_URL_DIRECT", "postgresql://unused-direct")
    monkeypatch.setenv("SURESIGHT_AGENT_INTERNAL_TOKEN", "x" * 32)
    monkeypatch.setenv("SURESIGHT_AGENT_MCP_URL", "http://mcp/internal")
    monkeypatch.setenv("SURESIGHT_MCP_SESSION_SIGNING_KEY", "y" * 32)
    settings = Settings.load()
    app = FastAPI()
    register_resume_route(app, settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://agent") as client:
        response = await client.post(
            "/internal/resume",
            json={
                "confirmation_id": str(uuid4()),
                "action": "accept",
                "status": "approved",
                "thread_id": "thread-01",
                "elicitation_id": "el-01",
                "user_id": str(uuid4()),
                "member_id": str(uuid4()),
                "home_id": str(uuid4()),
                "role": "holder",
                "can_look_in": False,
                "channel": "app",
            },
        )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_resume_mints_fresh_token_and_invokes_injected_graph_after_fourteen_minutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resumed turn gets a fresh token and the expected LangGraph Command."""
    monkeypatch.setenv("SURESIGHT_AGENT_DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("SURESIGHT_AGENT_DATABASE_URL_DIRECT", "postgresql://unused-direct")
    monkeypatch.setenv("SURESIGHT_AGENT_INTERNAL_TOKEN", "x" * 32)
    monkeypatch.setenv("SURESIGHT_AGENT_MCP_URL", "http://mcp/internal")
    signing_key = "y" * 32
    monkeypatch.setenv("SURESIGHT_MCP_SESSION_SIGNING_KEY", signing_key)
    settings = Settings.load()
    now = datetime.now(UTC)
    graph_calls: list[tuple[object, dict[str, object]]] = []
    transport_headers: list[dict[str, str]] = []

    class FakeGraph:
        async def ainvoke(self, value: object, config: dict[str, object]) -> object:
            graph_calls.append((value, config))
            return {"status": "resumed"}

    class FakeTransport:
        def __init__(self, url: str, *, headers: dict[str, str]) -> None:
            self.url = url
            self.headers = headers
            transport_headers.append(headers)

    class FakeAdapter:
        def __init__(self, transport: FakeTransport) -> None:
            self.transport = transport

        async def __aenter__(self) -> object:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def list_tools(self, *, cache_mode: str) -> list[object]:
            assert cache_mode == "bypass"
            return []

    monkeypatch.setattr(resume_module, "StreamableHttpTransport", FakeTransport)
    monkeypatch.setattr(resume_module, "MCPAdapter", FakeAdapter)
    app = FastAPI()

    def graph_factory(_tools: Sequence[object]) -> FakeGraph:
        return FakeGraph()

    app.state.resume_graph_factory = graph_factory
    register_resume_route(app, settings, clock=lambda: now)
    request_body = {
        "confirmation_id": str(uuid4()),
        "action": "accept",
        "status": "approved",
        "thread_id": "langgraph-thread-01",
        "elicitation_id": "el-01",
        "user_id": str(uuid4()),
        "member_id": str(uuid4()),
        "home_id": str(uuid4()),
        "role": "holder",
        "can_look_in": False,
        "channel": "app",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://agent") as client:
        response = await client.post(
            "/internal/resume",
            headers={"X-SureSight-Agent-Token": "x" * 32},
            json=request_body,
        )

    assert response.status_code == 200
    assert response.json() == {"confirmation_id": request_body["confirmation_id"], "resumed": True}
    assert len(transport_headers) == 1
    bearer, fresh_token = transport_headers[0]["Authorization"].split(" ", maxsplit=1)
    assert bearer == "Bearer"
    claims = verify_session_token(
        fresh_token,
        signing_key.encode(),
        issuer="suresight-host",
        audience="suresight-mcp",
        now=int(now.timestamp()),
    )
    assert claims.iat > int(now.timestamp()) - 14 * 60
    assert claims.exp - claims.iat <= 120
    assert claims.thread_id == request_body["thread_id"]
    assert len(graph_calls) == 1
    command, config = graph_calls[0]
    assert command.resume == {"responses": {"el-01": {"action": "accept"}}}  # type: ignore[attr-defined]
    assert config == {"configurable": {"thread_id": "langgraph-thread-01"}}
