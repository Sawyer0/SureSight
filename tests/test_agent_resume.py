"""Focused tests for the private agent confirmation-resume boundary."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, TypedDict
from uuid import uuid4

import pytest
import services.agent.resume as resume_module
from fastapi import FastAPI, HTTPException
from fastmcp import FastMCP
from fastmcp.tools import InputRequiredToolResult
from httpx import ASGITransport, AsyncClient
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph  # pyright: ignore[reportMissingTypeStubs]
from langgraph.types import Command
from mcp.types import ElicitRequest, ElicitRequestURLParams, InputRequiredResult
from pydantic import ValidationError
from services.agent.resume import (
    ResumeRequest,
    register_resume_route,
    validate_resume_state,
)
from services.agent.settings import Settings

from support_keys import SureSightTestKeys
from suresight_core.authz.session_tokens import verify_session_token
from suresight_core.jobs.ids import new_ulid


class _McpResumeState(TypedDict):
    result: str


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
    suresight_test_keys: SureSightTestKeys,
) -> None:
    monkeypatch.setenv("SURESIGHT_AGENT_DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("SURESIGHT_AGENT_DATABASE_URL_DIRECT", "postgresql://unused-direct")
    monkeypatch.setenv("SURESIGHT_AGENT_INTERNAL_TOKEN", "x" * 32)
    monkeypatch.setenv("SURESIGHT_AGENT_MCP_URL", "http://mcp/internal")
    monkeypatch.setenv(
        "SURESIGHT_MCP_SESSION_SIGNING_KEY",
        suresight_test_keys.text("agent-resume-session"),
    )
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
                    "is_person_at_home": False,
                "can_look_in": False,
                "channel": "app",
            },
        )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_resume_mints_fresh_token_and_invokes_injected_graph_after_fourteen_minutes(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """A resumed turn gets a fresh token and the expected LangGraph Command."""
    monkeypatch.setenv("SURESIGHT_AGENT_DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("SURESIGHT_AGENT_DATABASE_URL_DIRECT", "postgresql://unused-direct")
    monkeypatch.setenv("SURESIGHT_AGENT_INTERNAL_TOKEN", "x" * 32)
    monkeypatch.setenv("SURESIGHT_AGENT_MCP_URL", "http://mcp/internal")
    signing_key = suresight_test_keys.text("agent-resume-session")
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
    confirmation_id = uuid4()
    request_body = {
        "confirmation_id": str(confirmation_id),
        "action": "accept",
        "status": "approved",
        "thread_id": "langgraph-thread-01",
        "elicitation_id": "el-01",
        "user_id": str(uuid4()),
        "member_id": str(uuid4()),
        "home_id": str(uuid4()),
        "role": "holder",
        "is_person_at_home": False,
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
    assert claims.confirmation_id == confirmation_id
    assert claims.is_person_at_home is False
    assert len(graph_calls) == 1
    command, config = graph_calls[0]
    assert command.resume == {"responses": {"el-01": {"action": "accept"}}}  # type: ignore[attr-defined]
    assert config["configurable"] == {"thread_id": "langgraph-thread-01"}
    assert "metadata" in config
    assert "run_id" in config


@pytest.mark.asyncio
async def test_real_mcp_adapter_resumes_url_elicitation_with_persisted_key() -> None:
    """A real adapter accepts Command.resume keyed by the server's opaque request key."""
    elicitation_id = new_ulid()
    invocation_count = 0
    server = FastMCP("MCP elicitation resume test")

    @server.tool(name="change")
    async def change() -> object:
        nonlocal invocation_count
        invocation_count += 1
        if invocation_count == 1:
            request = ElicitRequest(
                params=ElicitRequestURLParams(
                    mode="url",
                    message="Review and approve the pending update.",
                    url="https://app.example.test/confirm/00000000-0000-0000-0000-000000000000",
                )
            )
            return InputRequiredToolResult(
                InputRequiredResult(
                    input_requests={elicitation_id: request},
                    request_state=elicitation_id,
                )
            )
        return "change completed"

    builder: Any = StateGraph(_McpResumeState)

    async with resume_module.MCPAdapter(server) as adapter:
        tools = await adapter.list_tools(cache_mode="bypass")
        change_tool = tools[0]

        async def invoke_change(_state: _McpResumeState) -> _McpResumeState:
            result = await change_tool.ainvoke({})
            return {"result": str(result)}

        builder.add_node("change", invoke_change)
        builder.add_edge(START, "change")
        builder.add_edge("change", END)
        graph: Any = builder.compile(checkpointer=InMemorySaver())
        config: RunnableConfig = {"configurable": {"thread_id": "resume-mcp-thread"}}

        suspended = await graph.ainvoke({"result": ""}, config)
        assert "__interrupt__" in suspended
        interruption = suspended["__interrupt__"][0]
        assert interruption.value["requests"][0]["key"] == elicitation_id

        resumed = await graph.ainvoke(
            Command(resume={"responses": {elicitation_id: {"action": "accept"}}}),
            config,
        )

    assert "change completed" in resumed["result"]
    assert invocation_count == 2
