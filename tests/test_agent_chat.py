"""Streaming and no-answer behavior for a caller-isolated agent turn."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Literal
from uuid import uuid4

import pytest
import services.agent.chat as chat_module
from langchain_aws import ChatBedrockConverse
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessageChunk
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Interrupt
from services.agent.cards import AgentCardOutput
from services.agent.chat import ChatTurnRequest, stream_turn
from services.agent.metrics import AgentMetrics
from services.agent.resume import ResumeRequest
from services.agent.settings import Settings

from support_keys import SureSightTestKeys
from suresight_core.authz.session_tokens import verify_session_token
from suresight_core.jobs.ids import new_ulid


@pytest.mark.asyncio
async def test_turn_streams_typed_card_and_isolates_fresh_mcp_token(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    key = suresight_test_keys.text("agent-chat-session")
    settings = configured_settings(key)
    request = build_request(new_ulid())
    transports: list[FakeTransport] = []
    adapters: list[FakeAdapter] = []

    def transport_factory(url: str, *, headers: dict[str, str]) -> FakeTransport:
        transport = FakeTransport(url, headers)
        transports.append(transport)
        return transport

    def adapter_factory(transport: FakeTransport) -> FakeAdapter:
        adapter = FakeAdapter(transport)
        adapters.append(adapter)
        return adapter

    monkeypatch.setattr(chat_module, "StreamableHttpTransport", transport_factory)
    monkeypatch.setattr(chat_module, "MCPAdapter", adapter_factory)

    def graph_factory(*_args: object, **_kwargs: object) -> FakeGraph:
        return FakeGraph()

    monkeypatch.setattr(chat_module, "create_agent_graph", graph_factory)
    monkeypatch.setattr(chat_module, "create_chat_model", build_test_chat_model)

    async def format_card(_model: object, _answer: str) -> AgentCardOutput:
        return AgentCardOutput(
            kind="camera_look", message="The front camera is clear.", status="clear"
        )

    monkeypatch.setattr(chat_module, "_format_card", format_card)

    chunks = [
        chunk async for chunk in stream_turn(request, settings, InMemorySaver(), AgentMetrics())
    ]

    text = b"".join(chunks).decode()
    assert "event: session" in text
    assert "event: progress" in text
    assert 'event: card\ndata: {"kind":"camera_look"' in text
    assert "event: done" in text
    assert len(transports) == 1
    assert adapters[0].closed
    bearer, token = transports[0].headers["Authorization"].split(" ", maxsplit=1)
    assert bearer == "Bearer"
    claims = verify_session_token(
        token,
        key.encode(),
        issuer="suresight-host",
        audience="suresight-mcp",
    )
    assert claims.thread_id == request.thread_id
    assert claims.request_id == request.request_id
    assert claims.confirmation_id is None


@pytest.mark.asyncio
async def test_activity_answer_stream_preserves_source_order_and_missing_history_wording(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec home-activity-timeline / Summarize activity without linking identities."""
    settings = configured_settings("y" * 32)
    request = build_request(new_ulid())
    adapter = FakeAdapter(FakeTransport("http://mcp.invalid", {}))
    activity_answer = (
        "At 10:02, Ring reported motion subtype human on Front camera. "
        "At 10:04, the SureSight sensor Front Package Waiting changed to DETECTED. "
        "At 10:05, a separate visual check on Hall camera was UNCLEAR. "
        "No matching retained records were found for the prior hour; that does not prove "
        "nothing happened. I cannot infer whether the same person appeared on both cameras."
    )
    formatted_answers: list[str] = []

    class ActivityGraph(FakeGraph):
        async def astream(
            self,
            value: object,
            config: dict[str, object],
            *,
            stream_mode: list[Literal["messages", "updates"]],
            version: Literal["v2"],
        ) -> AsyncIterator[object]:
            yield {"type": "messages", "data": (AIMessageChunk(content=activity_answer), {})}

    def transport_factory(_url: str, *, headers: dict[str, str]) -> FakeTransport:
        return FakeTransport("http://mcp.invalid", headers)

    def adapter_factory(_transport: FakeTransport) -> FakeAdapter:
        return adapter

    def graph_factory(*_args: object, **_kwargs: object) -> ActivityGraph:
        return ActivityGraph()

    async def format_card(_model: object, answer: str) -> AgentCardOutput:
        formatted_answers.append(answer)
        return AgentCardOutput(kind="camera_look", message=answer, status="unclear")

    monkeypatch.setattr(chat_module, "StreamableHttpTransport", transport_factory)
    monkeypatch.setattr(chat_module, "MCPAdapter", adapter_factory)
    monkeypatch.setattr(chat_module, "create_agent_graph", graph_factory)
    monkeypatch.setattr(chat_module, "create_chat_model", build_test_chat_model)
    monkeypatch.setattr(chat_module, "_format_card", format_card)

    chunks = [
        chunk async for chunk in stream_turn(request, settings, InMemorySaver(), AgentMetrics())
    ]
    rendered = b"".join(chunks).decode()

    assert formatted_answers == [activity_answer]
    assert rendered.index("Ring reported motion") < rendered.index("Package Waiting changed")
    assert rendered.index("Package Waiting changed") < rendered.index("visual check on Hall")
    assert "No matching retained records were found" in rendered
    assert "cannot infer whether the same person appeared on both cameras" in rendered


@pytest.mark.asyncio
async def test_closing_turn_stream_closes_mcp_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = configured_settings("y" * 32)
    request = build_request(new_ulid())
    adapter = FakeAdapter(FakeTransport("http://mcp.invalid", {}))

    class WaitingGraph(FakeGraph):
        async def astream(
            self,
            value: object,
            config: dict[str, object],
            *,
            stream_mode: list[Literal["messages", "updates"]],
            version: Literal["v2"],
        ) -> AsyncIterator[object]:
            try:
                yield {"type": "messages", "data": "private model output"}
                await asyncio.Event().wait()
            finally:
                self.stream_was_closed = True

    graph = WaitingGraph()

    def transport_factory(_url: str, *, headers: dict[str, str]) -> FakeTransport:
        return FakeTransport("http://mcp.invalid", headers)

    def adapter_factory(_transport: object) -> FakeAdapter:
        return adapter

    def graph_factory(*_args: object, **_kwargs: object) -> WaitingGraph:
        return graph

    monkeypatch.setattr(
        chat_module,
        "StreamableHttpTransport",
        transport_factory,
    )
    monkeypatch.setattr(chat_module, "MCPAdapter", adapter_factory)
    monkeypatch.setattr(chat_module, "create_agent_graph", graph_factory)
    monkeypatch.setattr(chat_module, "create_chat_model", build_test_chat_model)
    stream = stream_turn(request, settings, InMemorySaver(), AgentMetrics())

    assert b"event: session" in await anext(stream)
    assert b"event: progress" in await anext(stream)
    await stream.aclose()

    assert adapter.closed
    assert graph.stream_was_closed


@pytest.mark.asyncio
async def test_turn_surfaces_caller_confirmation_interrupt_without_assistant_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = configured_settings("y" * 32)
    request = build_request(new_ulid())
    adapter = FakeAdapter(FakeTransport("http://mcp.invalid", {}))
    confirmation_url = "https://app.example.test/confirm/b46ad4a6-1f6c-4c29-b5c5-73b880317f23"

    class InterruptedGraph(FakeGraph):
        async def astream(
            self,
            value: object,
            config: dict[str, object],
            *,
            stream_mode: list[Literal["messages", "updates"]],
            version: Literal["v2"],
        ) -> AsyncIterator[object]:
            yield {
                "type": "updates",
                "data": {
                    "__interrupt__": (
                        Interrupt(
                            id="elicitation-1",
                            value={
                                "type": "mcp_elicitation",
                                "tool_name": "change",
                                "requests": [
                                    {
                                        "key": "elicitation-1",
                                        "message": "Review and approve this change.",
                                        "mode": "url",
                                        "url": confirmation_url,
                                    }
                                ],
                            },
                        ),
                    )
                },
            }

    def transport_factory(_url: str, *, headers: dict[str, str]) -> FakeTransport:
        return FakeTransport("http://mcp.invalid", headers)

    def adapter_factory(_transport: object) -> FakeAdapter:
        return adapter

    def graph_factory(*_args: object, **_kwargs: object) -> InterruptedGraph:
        return InterruptedGraph()

    monkeypatch.setattr(chat_module, "StreamableHttpTransport", transport_factory)
    monkeypatch.setattr(chat_module, "MCPAdapter", adapter_factory)
    monkeypatch.setattr(chat_module, "create_agent_graph", graph_factory)
    monkeypatch.setattr(chat_module, "create_chat_model", build_test_chat_model)

    async def unexpected_card(_model: object, _answer: str) -> AgentCardOutput:
        raise AssertionError("An interrupted confirmation must not format an assistant card")

    monkeypatch.setattr(chat_module, "_format_card", unexpected_card)
    chunks = [
        chunk async for chunk in stream_turn(request, settings, InMemorySaver(), AgentMetrics())
    ]
    text = b"".join(chunks).decode()

    assert 'event: confirmation\ndata: {"message":"Review and approve this change.","url":"' in text
    assert confirmation_url in text
    assert "event: done" in text
    assert "event: card" not in text
    assert "event: error" not in text
    assert adapter.closed


def build_request(
    request_id: str, superseded_confirmation: ResumeRequest | None = None
) -> ChatTurnRequest:
    return ChatTurnRequest(
        user_id=uuid4(),
        member_id=uuid4(),
        home_id=uuid4(),
        role="holder",
        is_person_at_home=False,
        can_look_in=False,
        request_id=request_id,
        thread_id="thread-1",
        message="How is the check-in?",
        superseded_confirmation=superseded_confirmation,
    )


def configured_settings(signing_key: str) -> Settings:
    return Settings.model_validate(
        {
            "database_url": "postgresql://unused",
            "database_url_direct": "postgresql://unused-direct",
            "internal_token": "x" * 32,
            "mcp_url": "http://mcp.invalid",
            "SURESIGHT_MCP_SESSION_SIGNING_KEY": signing_key,
            "bedrock_model_id": "test-model",
            "aws_region": "us-east-1",
        }
    )


def build_test_chat_model(_settings: Settings) -> BaseChatModel:
    return ChatBedrockConverse(model="test-model", region_name="us-east-1")


class FakeTransport:
    def __init__(self, url: str, headers: dict[str, str]) -> None:
        self.url = url
        self.headers = headers


class FakeAdapter:
    def __init__(self, transport: FakeTransport) -> None:
        self.transport = transport
        self.closed = False

    async def __aenter__(self) -> FakeAdapter:
        return self

    async def __aexit__(self, *_args: object) -> None:
        self.closed = True

    async def list_tools(self, *, cache_mode: str) -> list[object]:
        assert cache_mode == "bypass"
        return []


class FakeGraph:
    stream_was_closed = False

    async def astream(
        self,
        value: object,
        config: dict[str, object],
        *,
        stream_mode: list[Literal["messages", "updates"]],
        version: Literal["v2"],
    ) -> AsyncIterator[object]:
        yield {"type": "messages", "data": (AIMessageChunk(content="The check-in is okay."), {})}


class ResumeGraph(FakeGraph):
    calls: list[tuple[object, dict[str, object]]] = []

    async def ainvoke(self, value: object, config: dict[str, object]) -> object:
        self.calls.append((value, config))
        return {"status": "cancelled"}
