"""Per-request LangGraph agent construction and bounded model policy."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping, Sequence
from typing import Literal, Protocol, cast

from langchain.agents import create_agent  # pyright: ignore[reportUnknownVariableType]  # LangChain's installed overload returns an untyped graph for structured schemas.
from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelCallLimitMiddleware,
    ModelFallbackMiddleware,
    ModelRetryMiddleware,
    SummarizationMiddleware,
    ToolCallLimitMiddleware,
    ToolRetryMiddleware,
)
from langchain_aws import ChatBedrockConverse
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, RemoveMessage
from langchain_core.messages.utils import trim_messages  # pyright: ignore[reportUnknownVariableType]  # LangChain's generic token counter leaves this helper partially typed.
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from services.agent.metrics import AgentMetrics
from services.agent.middleware import ToolMetricsMiddleware
from services.agent.settings import Settings

_SYSTEM_POLICY = """You are SureSight, a calm home camera assistant.
Use verified MCP tools for household state and actions. Never claim that emergency
services were contacted or dispatched. Never give medical advice, identify a person,
label anyone an intruder, or infer routines. Camera responses may describe only visible
non-identifying details. Change requests may update account-holder-owned settings or
schedules; never invent a caller identity or treat the model as approval. The change tool
enforces the account holder's saved review preference and allowlist for direct application.
Use home_read to resolve camera names to their short refs before requesting camera changes;
ask when the camera is ambiguous. Refer to media by its short-lived URL, never retain image
bytes in prose."""

ACTIVITY_POLICY = """For activity questions, use home_read to retrieve permitted facts.
Keep Ring-reported events, SureSight sensor transitions, and visual checks distinct.
A Ring subtype is a routing hint, not proof of what a camera shows. Summarize facts in
time order and name the source and camera or sensor when available. If no records match,
say no matching records were found; do not infer that nothing happened. State when history
is incomplete. For visual observations, name the camera and time that support each result.
Never link people or
vehicles across cameras, infer identity or occupancy, or describe a routine."""


class AgentGraph(Protocol):
    """Typed subset of the LangGraph API used by this service."""

    def astream(
        self,
        value: object,
        config: dict[str, object],
        *,
        stream_mode: list[Literal["messages", "updates"]],
        version: Literal["v2"],
    ) -> AsyncGenerator[object, None]:
        """Stream typed agent events for one turn."""
        ...

    async def ainvoke(self, value: Command[object], config: dict[str, object]) -> object:
        """Resume a checkpointed interruption."""
        ...


class ConversationTrimmingMiddleware(AgentMiddleware[AgentState[object], None, object]):
    """Trim durable conversation history and remove binary image blocks."""

    def before_model(self, state: AgentState[object], runtime: object) -> dict[str, object] | None:
        messages = state["messages"]
        trimmed = trim_messages(
            messages,
            max_tokens=12000,
            token_counter="approximate",
            strategy="last",
            start_on="human",
            include_system=True,
        )
        retained = [_remove_image_blocks(message) for message in trimmed]
        if len(retained) == len(messages) and all(
            left.id == right.id and left.content == right.content
            for left, right in zip(retained, messages, strict=True)
        ):
            return None
        if any(message.id is None for message in messages):
            raise RuntimeError("LangGraph messages require IDs before trimming")
        removals = [RemoveMessage(id=message.id) for message in messages if message.id is not None]
        return {"messages": [*removals, *retained]}


def _remove_image_blocks(message: BaseMessage) -> BaseMessage:
    content = message.content
    if not isinstance(content, list):
        return message
    cleaned: list[str | dict[str, object]] = []
    changed = False
    for block in content:
        if isinstance(block, Mapping):
            block_type = block.get("type")
            if block_type in {"image", "image_url"} or "image_url" in block:
                cleaned.append({"type": "text", "text": "[Camera image omitted from history]"})
                changed = True
                continue
            if block_type == "text" and isinstance(block.get("text"), str):
                text_value = cast(str, block["text"])
                if "data:image/" in text_value:
                    cleaned.append({"type": "text", "text": "[Camera image omitted from history]"})
                    changed = True
                    continue
        if isinstance(block, str):
            cleaned.append(block)
        else:
            cleaned.append(cast(dict[str, object], block))
    return message.model_copy(update={"content": cleaned}) if changed else message


def create_chat_model(settings: Settings) -> ChatBedrockConverse:
    """Build a Bedrock Converse model from required explicit deployment settings."""
    if settings.bedrock_model_id is None or not settings.bedrock_model_id.strip():
        raise ValueError("SURESIGHT_AGENT_BEDROCK_MODEL_ID must be configured for chat")
    if settings.aws_region is None or not settings.aws_region.strip():
        raise ValueError("SURESIGHT_AGENT_AWS_REGION must be configured for chat")
    return ChatBedrockConverse(
        model=settings.bedrock_model_id,
        region_name=settings.aws_region,
        max_tokens=2048,
        temperature=0,
    )


def create_agent_graph(
    settings: Settings,
    tools: Sequence[BaseTool],
    checkpointer: BaseCheckpointSaver[str],
    *,
    model: BaseChatModel | None = None,
    metrics: AgentMetrics | None = None,
) -> AgentGraph:
    """Create a bounded, identity-isolated graph for one verified caller turn."""
    chat_model = model if model is not None else create_chat_model(settings)
    middleware: list[object] = [
        ModelCallLimitMiddleware(
            run_limit=settings.max_model_calls - 1,
            exit_behavior="error",
        ),
        ToolCallLimitMiddleware(run_limit=settings.max_tool_calls, exit_behavior="error"),
        ModelRetryMiddleware(retry_on=is_transient_error, max_retries=2, jitter=True),
        ToolRetryMiddleware(retry_on=is_transient_error, max_retries=2, jitter=True),
        SummarizationMiddleware(
            model=chat_model,
            trigger=("tokens", 12000),
            keep=("messages", 20),
            trim_tokens_to_summarize=4000,
        ),
        ConversationTrimmingMiddleware(),
        ToolMetricsMiddleware(metrics or AgentMetrics()),
    ]
    if settings.bedrock_fallback_model_id is not None:
        fallback_model = ChatBedrockConverse(
            model=settings.bedrock_fallback_model_id,
            region_name=settings.aws_region,
            max_tokens=2048,
            temperature=0,
        )
        middleware.insert(2, ModelFallbackMiddleware(chat_model, fallback_model))
    graph = create_agent(
        model=chat_model,
        tools=tools,
        system_prompt=f"{_SYSTEM_POLICY}\n\n{ACTIVITY_POLICY}",
        # Middleware subclasses carry distinct internal state types. LangChain accepts
        # this sequence dynamically and dispatches each component by its own schema.
        middleware=cast(Sequence[AgentMiddleware], middleware),
        checkpointer=checkpointer,
        name="suresight_agent",
    )
    # LangChain's runtime graph types are incomplete for structured response output.
    return cast(AgentGraph, graph)


def is_transient_error(error: BaseException) -> bool:
    """Retry network, throttling, timeout, and server-side provider failures only."""
    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    response: object = getattr(error, "response", None)
    if not isinstance(response, Mapping):
        return False
    metadata: object = cast(Mapping[str, object], response).get("ResponseMetadata")
    if not isinstance(metadata, Mapping):
        return False
    status: object = cast(Mapping[str, object], metadata).get("HTTPStatusCode")
    return isinstance(status, int) and (status == 429 or status >= 500)
