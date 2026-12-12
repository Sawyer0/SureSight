"""Resume superseded caller-only confirmations before a fresh chat turn."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from fastapi import HTTPException
from fastmcp.client.transports import StreamableHttpTransport
from langchain.mcp import MCPAdapter
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from services.agent.chat_protocol import ChatTurnRequest
from services.agent.graph import create_agent_graph
from services.agent.mcp_tools import verified_mcp_tools
from services.agent.resume import session_channel
from services.agent.settings import Settings
from services.agent.tracing import agent_trace_context

from suresight_core.authz.session_tokens import SessionClaims, mint_session_token
from suresight_core.jobs.ids import new_ulid
from suresight_core.telemetry import current_trace_id, internal_trace_headers, traced_span


async def resume_superseded(
    request: ChatTurnRequest,
    settings: Settings,
    checkpointer: BaseCheckpointSaver[str],
) -> None:
    """Resume the prior interrupted graph with a fresh cancel token before new input."""
    confirmation = request.superseded_confirmation
    if confirmation is None:
        raise RuntimeError("A superseded confirmation is required")
    if confirmation.thread_id != request.thread_id or confirmation.status != "superseded":
        raise HTTPException(status_code=409, detail="Superseded confirmation does not match chat")
    now = int(datetime.now(UTC).timestamp())
    claims = SessionClaims(
        iss=settings.token_issuer,
        aud=settings.token_audience,
        jti=new_ulid(),
        iat=now,
        exp=now + 120,
        user_id=confirmation.user_id,
        member_id=confirmation.member_id,
        home_id=confirmation.home_id,
        role=confirmation.role,
        is_person_at_home=confirmation.is_person_at_home,
        can_look_in=confirmation.can_look_in,
        channel=session_channel(confirmation.channel),
        thread_id=confirmation.thread_id,
        confirmation_id=confirmation.confirmation_id,
        request_id=request.request_id,
    )
    token = mint_session_token(claims, settings.session_signing_key.get_secret_value().encode())
    transport = StreamableHttpTransport(
        settings.mcp_url,
        headers={"Authorization": f"Bearer {token}", **internal_trace_headers()},
    )
    async with MCPAdapter(transport) as adapter:
        discovered_tools = await adapter.list_tools(cache_mode="bypass")
        graph = create_agent_graph(settings, verified_mcp_tools(discovered_tools), checkpointer)
        langsmith_run_id = uuid4()
        with traced_span(
            "agent.turn.resume_superseded", instrumentation_name="suresight.agent"
        ) as resume_span:
            resume_span.set_attribute("request_id", request.request_id)
            resume_span.set_attribute("thread_id", request.thread_id)
            resume_span.set_attribute("langsmith_run_id", str(langsmith_run_id))
            active_trace_id = current_trace_id()
            with agent_trace_context(
                settings,
                request.request_id,
                trace_id=active_trace_id,
                langsmith_run_id=langsmith_run_id,
            ):
                await graph.ainvoke(
                    Command(
                        resume={"responses": {confirmation.elicitation_id: {"action": "cancel"}}}
                    ),
                    {
                        "configurable": {"thread_id": request.thread_id},
                        "metadata": {
                            "request_id": request.request_id,
                            "trace_id": active_trace_id,
                        },
                        "run_id": langsmith_run_id,
                    },
                )
