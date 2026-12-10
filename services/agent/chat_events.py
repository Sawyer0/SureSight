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
    interrupts = _interrupts_for_update(event)
    if interrupts is None:
        return None
    for interrupt_value in interrupts:
        request = _url_request_from_interrupt(interrupt_value)
        if request is not None:
            return request
    return None


def _interrupts_for_update(event: object) -> list[object] | tuple[object, ...] | None:
    """Return LangGraph interrupt values from an updates event, when present."""
    if not isinstance(event, Mapping):
        return None
    event_map = cast(Mapping[str, object], event)
    if event_map.get("type") != "updates":
        return None
    update = event_map.get("data")
    if not isinstance(update, Mapping):
        return None
    interrupt_values = cast(Mapping[str, object], update).get("__interrupt__")
    if not isinstance(interrupt_values, (list, tuple)):
        return None
    return cast(list[object] | tuple[object, ...], interrupt_values)


def _url_request_from_interrupt(interrupt_value: object) -> dict[str, str] | None:
    """Return the first URL-mode request from a recognized MCP elicitation."""
    if not isinstance(interrupt_value, Interrupt):
        return None
    value = interrupt_value.value
    if not isinstance(value, Mapping):
        return None
    interrupt_map = cast(Mapping[str, object], value)
    if interrupt_map.get("type") != "mcp_elicitation":
        return None
    requests = interrupt_map.get("requests")
    if not isinstance(requests, list):
        return None
    for request in cast(list[object], requests):
        if not isinstance(request, Mapping):
            continue
        request_map = cast(Mapping[str, object], request)
        message = request_map.get("message")
        url = request_map.get("url")
        if request_map.get("mode") == "url" and isinstance(message, str) and isinstance(url, str):
            return {"message": message, "url": url}
    return None


def sse(event_name: str, payload: Mapping[str, object]) -> bytes:
    """Encode one event in the internal chat SSE format."""
    return f"event: {event_name}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n".encode()
