"""Private streaming chat boundary that mints a fresh MCP identity per turn."""

from __future__ import annotations

import hmac
import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastmcp.client.transports import StreamableHttpTransport
from langchain.mcp import MCPAdapter
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langchain_core.runnables import Runnable
from langgraph.checkpoint.base import BaseCheckpointSaver
from pydantic import TypeAdapter
from services.agent.cards import AgentCard, AgentCardOutput
from services.agent.chat_events import (
    assistant_text_part,
    confirmation_url_part,
    is_progress_event,
    sse,
)
from services.agent.chat_protocol import ChatTurnRequest
from services.agent.chat_resume import resume_superseded
from services.agent.graph import create_agent_graph, create_chat_model
from services.agent.mcp_tools import verified_mcp_tools
from services.agent.metrics import AgentMetrics
from services.agent.resume import session_channel
from services.agent.safety import enforce_card_safety
from services.agent.settings import Settings
from services.agent.tracing import agent_trace_context
from starlette.responses import StreamingResponse

from suresight_core.authz.session_tokens import SessionClaims, mint_session_token
from suresight_core.jobs.ids import new_ulid
from suresight_core.telemetry import current_trace_id, internal_trace_headers, traced_span

logger = logging.getLogger(__name__)
_CARD_ADAPTER = TypeAdapter(AgentCard)


def register_chat_route(app: FastAPI, settings: Settings) -> None:
    """Register authenticated internal streaming chat for the public API service."""

    @app.post("/internal/chat")
    async def stream_chat(
        request: ChatTurnRequest,
        x_suresight_agent_token: str | None = Header(default=None),
    ) -> StreamingResponse:
        expected = settings.internal_token.get_secret_value()
        if x_suresight_agent_token is None or not hmac.compare_digest(
            x_suresight_agent_token, expected
        ):
            raise HTTPException(status_code=401, detail="Unauthorized")
        try:
            request.validate_ids()
        except ValueError as error:
            raise HTTPException(status_code=422, detail="Invalid request identifier") from error
        if settings.bedrock_model_id is None or settings.aws_region is None:
            raise HTTPException(status_code=503, detail="Agent model is not configured")
        checkpointer = getattr(app.state, "checkpointer", None)
        metrics = getattr(app.state, "agent_metrics", None)
        if checkpointer is None or not isinstance(metrics, AgentMetrics):
            raise HTTPException(status_code=503, detail="Agent runtime is unavailable")
        return StreamingResponse(
            stream_turn(request, settings, cast(BaseCheckpointSaver[str], checkpointer), metrics),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )


async def stream_turn(
    request: ChatTurnRequest,
    settings: Settings,
    checkpointer: BaseCheckpointSaver[str],
    metrics: AgentMetrics,
) -> AsyncGenerator[bytes, None]:
    """Run optional interruption cancellation followed by one verified graph turn."""
    yield sse("session", {"thread_id": request.thread_id, "request_id": request.request_id})
    if request.superseded_confirmation is not None:
        await resume_superseded(request, settings, checkpointer)

    now = int(datetime.now(UTC).timestamp())
    claims = _claims_for_turn(request, settings, now)
    authorization = "Bearer " + mint_session_token(
        claims, settings.session_signing_key.get_secret_value().encode("utf-8")
    )
    transport = StreamableHttpTransport(
        settings.mcp_url,
        headers={"Authorization": authorization, **internal_trace_headers()},
    )
    try:
        async with MCPAdapter(transport) as adapter:
            discovered_tools = await adapter.list_tools(cache_mode="bypass")
            tools = verified_mcp_tools(discovered_tools)
            model = create_chat_model(settings)
            graph = create_agent_graph(settings, tools, checkpointer, model=model, metrics=metrics)
            answer_parts: list[str] = []
            answer_message_id: str | None = None
            confirmation_required = False
            langsmith_run_id = uuid4()
            with traced_span("agent.turn", instrumentation_name="suresight.agent") as turn_span:
                turn_span.set_attribute("request_id", request.request_id)
                turn_span.set_attribute("thread_id", request.thread_id)
                turn_span.set_attribute("langsmith_run_id", str(langsmith_run_id))
                active_trace_id = current_trace_id()
                with agent_trace_context(
                    settings,
                    request.request_id,
                    trace_id=active_trace_id,
                    langsmith_run_id=langsmith_run_id,
                ):
                    async with aclosing(
                        graph.astream(
                            {"messages": [HumanMessage(content=request.message)]},
                            {
                                "configurable": {"thread_id": request.thread_id},
                                "metadata": {
                                    "request_id": request.request_id,
                                    "trace_id": active_trace_id,
                                },
                                "run_id": langsmith_run_id,
                            },
                            stream_mode=["messages", "updates"],
                            version="v2",
                        )
                    ) as event_stream:
                        async for event in event_stream:
                            confirmation = confirmation_url_part(event)
                            if confirmation is not None:
                                confirmation_required = True
                                yield sse("confirmation", confirmation)
                            message_id, text_part = assistant_text_part(event)
                            if message_id is not None and message_id != answer_message_id:
                                answer_parts.clear()
                                answer_message_id = message_id
                            if text_part:
                                answer_parts.append(text_part)
                            if is_progress_event(event):
                                yield sse("progress", {"status": "working"})
                    answer = "".join(answer_parts).strip()
                    if confirmation_required:
                        yield sse("done", {"request_id": request.request_id})
                        return
                    if not answer:
                        raise RuntimeError("Agent graph completed without assistant text")
                    structured_card = await _format_card(model, answer)
            card = enforce_card_safety(
                _CARD_ADAPTER.validate_python(structured_card.model_dump(exclude_none=True))
            )
            yield sse("card", card.model_dump(mode="json"))
            yield sse("done", {"request_id": request.request_id})
    except Exception:
        logger.exception(
            "agent_chat_turn_failed",
            extra={"event": "agent_chat_turn_failed", "request_id": request.request_id},
        )
        yield sse("error", {"message": "The chat request could not be completed"})


def _claims_for_turn(request: ChatTurnRequest, settings: Settings, now: int) -> SessionClaims:
    return SessionClaims(
        iss=settings.token_issuer,
        aud=settings.token_audience,
        jti=new_ulid(),
        iat=now,
        exp=now + 120,
        user_id=request.user_id,
        member_id=request.member_id,
        home_id=request.home_id,
        role=request.role,
        is_person_at_home=request.is_person_at_home,
        can_look_in=request.can_look_in,
        channel=session_channel(request.channel),
        thread_id=request.thread_id,
        request_id=request.request_id,
    )


async def _format_card(model: BaseChatModel, answer: str) -> AgentCardOutput:
    """Convert the assistant's final text into the typed UI card response."""
    structured = model.with_structured_output(AgentCardOutput)
    runnable = cast(Runnable[str, object], structured)
    result: object = await runnable.ainvoke(answer)
    if isinstance(result, AgentCardOutput):
        return result
    return AgentCardOutput.model_validate(result)
