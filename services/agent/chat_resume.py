"""Resume superseded caller-only confirmations before a fresh chat turn."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import cast

from fastapi import HTTPException
from fastmcp.client.transports import StreamableHttpTransport
from langchain.mcp import MCPAdapter
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from services.agent.chat_protocol import ChatTurnRequest
from services.agent.graph import create_agent_graph
from services.agent.resume import session_channel
from services.agent.settings import Settings

from suresight_core.authz.session_tokens import SessionClaims, mint_session_token
from suresight_core.jobs.ids import new_ulid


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
        can_look_in=confirmation.can_look_in,
        channel=session_channel(confirmation.channel),
        thread_id=confirmation.thread_id,
        confirmation_id=confirmation.confirmation_id,
        request_id=request.request_id,
    )
    token = mint_session_token(claims, settings.session_signing_key.get_secret_value().encode())
    transport = StreamableHttpTransport(
        settings.mcp_url, headers={"Authorization": f"Bearer {token}"}
    )
    async with MCPAdapter(transport) as adapter:
        discovered_tools = await adapter.list_tools(cache_mode="bypass")
        graph = create_agent_graph(settings, _verified_tools(discovered_tools), checkpointer)
        await graph.ainvoke(
            Command(resume={"responses": {confirmation.elicitation_id: {"action": "cancel"}}}),
            {
                "configurable": {"thread_id": request.thread_id},
                "metadata": {"request_id": request.request_id},
            },
        )


def _verified_tools(value: object) -> Sequence[BaseTool]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise RuntimeError("MCPAdapter returned an invalid tool list")
    items = cast(Sequence[object], value)
    if any(not isinstance(item, BaseTool) for item in items):
        raise RuntimeError("MCPAdapter returned an invalid tool definition")
    return cast(Sequence[BaseTool], value)
