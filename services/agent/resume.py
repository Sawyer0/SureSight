"""Private LangGraph confirmation resume boundary."""

from __future__ import annotations

import hmac
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, Protocol, cast
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException
from fastmcp.client.transports import StreamableHttpTransport
from langchain.mcp import MCPAdapter
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict
from services.agent.graph import AgentGraph, create_agent_graph
from services.agent.metrics import AgentMetrics
from services.agent.settings import Settings
from services.agent.tracing import agent_trace_context

from suresight_core.authz.session_tokens import (
    MemberAccessRole,
    SessionChannel,
    SessionClaims,
    mint_session_token,
)
from suresight_core.jobs.ids import new_ulid
from suresight_core.telemetry import (
    current_request_id,
    current_trace_id,
    internal_trace_headers,
    traced_span,
)

ResumeAction = Literal["accept", "decline", "cancel"]
ResumeClock = Callable[[], datetime]


class CheckpointedGraph(Protocol):
    """Checkpointed graph interface needed by confirmation resumption."""

    async def ainvoke(self, value: Command[object], config: dict[str, object]) -> object: ...


class ResumeRequest(BaseModel):
    """Authenticated service envelope populated from persisted confirmation state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    confirmation_id: UUID
    action: ResumeAction
    status: Literal["approved", "applied", "declined", "expired", "superseded"]
    thread_id: str | None
    elicitation_id: str
    user_id: UUID
    member_id: UUID
    home_id: UUID
    role: MemberAccessRole
    is_person_at_home: bool
    can_look_in: bool
    channel: Literal["app", "sms", "alexa"]
    request_id: str | None = None


class ResumeResult(BaseModel):
    """Result of attempting to resume a stored confirmation thread."""

    confirmation_id: UUID
    resumed: bool


def register_resume_route(
    app: FastAPI,
    settings: Settings,
    *,
    clock: ResumeClock = lambda: datetime.now(UTC),
) -> None:
    """Register the private endpoint used by API and worker confirmation flows."""

    @app.post("/internal/resume", response_model=ResumeResult)
    async def resume_confirmation(
        request: ResumeRequest,
        x_suresight_agent_token: str | None = Header(default=None),
    ) -> ResumeResult:
        expected = settings.internal_token.get_secret_value()
        if x_suresight_agent_token is None or not hmac.compare_digest(
            x_suresight_agent_token, expected
        ):
            raise HTTPException(status_code=401, detail="Unauthorized")

        validate_resume_state(request.status, request.action)
        if request.thread_id is None:
            return ResumeResult(confirmation_id=request.confirmation_id, resumed=False)
        if len(request.thread_id) >= 255:
            raise HTTPException(status_code=409, detail="Invalid checkpoint thread")

        selected_request_id = request.request_id or current_request_id() or new_ulid()
        now = int(clock().timestamp())
        claims = SessionClaims(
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
            confirmation_id=request.confirmation_id,
            request_id=selected_request_id,
        )
        token = mint_session_token(claims, settings.session_signing_key.get_secret_value().encode())

        graph_factory = getattr(app.state, "resume_graph_factory", None)
        transport = StreamableHttpTransport(
            settings.mcp_url,
            headers={"Authorization": f"Bearer {token}", **internal_trace_headers()},
        )
        async with MCPAdapter(transport) as adapter:
            tools = await adapter.list_tools(cache_mode="bypass")
            if graph_factory is not None:
                graph = cast(AgentGraph, graph_factory(tools))
            else:
                checkpointer = getattr(app.state, "checkpointer", None)
                if checkpointer is None:
                    raise HTTPException(status_code=503, detail="Agent graph is unavailable")
                graph = create_agent_graph(
                    settings,
                    tools,
                    cast(BaseCheckpointSaver[str], checkpointer),
                    metrics=_agent_metrics(app),
                )
            langsmith_run_id = uuid4()
            with traced_span(
                "agent.turn.resume", instrumentation_name="suresight.agent"
            ) as resume_span:
                resume_span.set_attribute("request_id", selected_request_id)
                resume_span.set_attribute("thread_id", request.thread_id)
                resume_span.set_attribute("langsmith_run_id", str(langsmith_run_id))
                active_trace_id = current_trace_id()
                with agent_trace_context(
                    settings,
                    selected_request_id,
                    trace_id=active_trace_id,
                    langsmith_run_id=langsmith_run_id,
                ):
                    await graph.ainvoke(
                        Command(
                            resume={
                                "responses": {request.elicitation_id: {"action": request.action}}
                            }
                        ),
                        {
                            "configurable": {"thread_id": request.thread_id},
                            "metadata": {
                                "request_id": selected_request_id,
                                "trace_id": active_trace_id,
                            },
                            "run_id": langsmith_run_id,
                        },
                    )
        return ResumeResult(confirmation_id=request.confirmation_id, resumed=True)


def validate_resume_state(status: object, action: ResumeAction) -> None:
    allowed = {
        "accept": {"approved", "applied"},
        "decline": {"declined"},
        "cancel": {"expired", "superseded"},
    }
    if status not in allowed[action]:
        raise HTTPException(status_code=409, detail="Confirmation state does not match action")


def _agent_metrics(app: FastAPI) -> AgentMetrics:
    value = getattr(app.state, "agent_metrics", None)
    return value if isinstance(value, AgentMetrics) else AgentMetrics()


def session_channel(channel: object) -> SessionChannel:
    if channel == "app":
        return "app"
    if channel == "sms":
        return "sms"
    if channel == "alexa":
        return "system"
    raise HTTPException(status_code=409, detail="Confirmation channel is invalid")
