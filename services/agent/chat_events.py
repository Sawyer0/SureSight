"""Translate LangGraph stream events into the private SSE protocol."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import cast

from langchain_core.messages import AIMessage, AIMessageChunk
from langgraph.types import Interrupt


def assistant_text_part(event: object) -> tuple[str | None, str | None]:
    """Return an assistant text message id and visible text delta."""
    if not isinstance(event, Mapping):
        return None, None
    event_map = cast(Mapping[str, object], event)
    if event_map.get("type") != "messages":
        return None, None
    data = event_map.get("data")
    if not isinstance(data, tuple) or not data:
        return None, None
    message: object = cast(tuple[object, ...], data)[0]
    if not isinstance(message, (AIMessage, AIMessageChunk)):
        return None, None
    if message.tool_calls or (isinstance(message, AIMessageChunk) and message.tool_call_chunks):
        return None, None
    content = message.content
    if isinstance(content, str):
        return message.id, content
    text_parts: list[str] = []
    for block in cast(list[object], content):
        if not isinstance(block, Mapping):
            continue
        block_map = cast(Mapping[str, object], block)
        value = block_map.get("text")
        if block_map.get("type") == "text" and isinstance(value, str):
            text_parts.append(value)
    return message.id, "".join(text_parts)


def is_progress_event(event: object) -> bool:
    """Return whether a graph event represents non-sensitive progress."""
    return isinstance(event, Mapping) and cast(Mapping[str, object], event).get("type") in {
        "messages",
        "updates",
    }


def confirmation_url_part(event: object) -> dict[str, str] | None:
    """Extract one URL-mode MCP confirmation request from a graph interrupt."""
    interrupt_values = _interrupt_values(event)
    if interrupt_values is None:
        return None
    for interrupt_value in interrupt_values:
        confirmation = _url_request(interrupt_value)
        if confirmation is not None:
            return confirmation
    return None


def _interrupt_values(event: object) -> list[object] | tuple[object, ...] | None:
    if not isinstance(event, Mapping):
        return None
    event_map = cast(Mapping[str, object], event)
    update = event_map.get("data")
    if event_map.get("type") != "updates" or not isinstance(update, Mapping):
        return None
    values = cast(Mapping[str, object], update).get("__interrupt__")
    if isinstance(values, (list, tuple)):
        return cast(list[object] | tuple[object, ...], values)
    return None


def _url_request(interrupt_value: object) -> dict[str, str] | None:
    if not isinstance(interrupt_value, Interrupt):
        return None
    typed_interrupt = cast(Interrupt[object], interrupt_value)
    value = typed_interrupt.value  # pyright: ignore[reportUnknownMemberType]  # LangGraph payload.
    if not isinstance(value, Mapping):
        return None
    interrupt_map = cast(Mapping[str, object], value)
    requests = interrupt_map.get("requests")
    if interrupt_map.get("type") != "mcp_elicitation" or not isinstance(requests, list):
        return None
    for request in cast(list[object], requests):
        if not isinstance(request, Mapping):
            continue
        request_map = cast(Mapping[str, object], request)
        message, url = request_map.get("message"), request_map.get("url")
        if request_map.get("mode") == "url" and isinstance(message, str) and isinstance(url, str):
            return {"message": message, "url": url}
    return None


def sse(event_name: str, payload: Mapping[str, object]) -> bytes:
    """Encode one event in the internal chat SSE format."""
    return f"event: {event_name}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n".encode()
