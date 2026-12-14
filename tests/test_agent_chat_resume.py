"""Resume caller-only confirmation before starting a new chat turn."""

from __future__ import annotations

from uuid import uuid4

import pytest
import services.agent.chat as chat_module
import services.agent.chat_resume as chat_resume_module
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from services.agent.cards import AgentCardOutput
from services.agent.chat import stream_turn
from services.agent.metrics import AgentMetrics
from services.agent.resume import ResumeRequest

from support_keys import SureSightTestKeys
from suresight_core.authz.session_tokens import verify_session_token
from suresight_core.jobs.ids import new_ulid
from test_agent_chat import (
    FakeAdapter,
    FakeGraph,
    FakeTransport,
    ResumeGraph,
    build_request,
    build_test_chat_model,
    configured_settings,
)


@pytest.mark.asyncio
async def test_new_message_cancels_pending_interrupt_with_old_confirmation_token(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    key = suresight_test_keys.text("agent_chat_resume")
    settings = configured_settings(key)
    request_id = new_ulid()
    confirmation_id = uuid4()
    request = build_request(request_id).model_copy(
        update={
            "superseded_confirmation": ResumeRequest(
                confirmation_id=confirmation_id,
                action="cancel",
                status="superseded",
                thread_id="thread-1",
                elicitation_id="el-1",
                user_id=uuid4(),
                member_id=uuid4(),
                home_id=uuid4(),
                role="holder",
                is_person_at_home=False,
                can_look_in=False,
                channel="app",
                request_id=request_id,
            )
        }
    )
    transports: list[FakeTransport] = []
    graphs = [ResumeGraph(), FakeGraph()]

    def transport_factory(url: str, *, headers: dict[str, str]) -> FakeTransport:
        transport = FakeTransport(url, headers)
        transports.append(transport)
        return transport

    def graph_factory(*_args: object, **_kwargs: object) -> FakeGraph | ResumeGraph:
        return graphs.pop(0)

    monkeypatch.setattr(chat_resume_module, "StreamableHttpTransport", transport_factory)
    monkeypatch.setattr(chat_resume_module, "MCPAdapter", FakeAdapter)
    monkeypatch.setattr(chat_resume_module, "create_agent_graph", graph_factory)
    monkeypatch.setattr(chat_module, "StreamableHttpTransport", transport_factory)
    monkeypatch.setattr(chat_module, "MCPAdapter", FakeAdapter)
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

    assert b"event: card" in b"".join(chunks)
    assert len(transports) == 2
    assert graphs == []
    resume_token = transports[0].headers["Authorization"].split(" ", maxsplit=1)[1]
    new_turn_token = transports[1].headers["Authorization"].split(" ", maxsplit=1)[1]
    resume_claims = verify_session_token(
        resume_token,
        key.encode(),
        issuer="suresight-host",
        audience="suresight-mcp",
    )
    new_turn_claims = verify_session_token(
        new_turn_token,
        key.encode(),
        issuer="suresight-host",
        audience="suresight-mcp",
    )
    assert resume_claims.confirmation_id == confirmation_id
    assert resume_claims.is_person_at_home is False
    assert new_turn_claims.confirmation_id is None
    assert resume_claims.request_id == request_id == new_turn_claims.request_id
    command, config = ResumeGraph.calls[0]
    assert isinstance(command, Command)
    assert command.resume == {"responses": {"el-1": {"action": "cancel"}}}
    assert config["configurable"] == {"thread_id": request.thread_id}
