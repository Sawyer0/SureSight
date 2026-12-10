"""Translate LangGraph stream events into the private SSE protocol."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import cast

from langchain_core.messages import AIMessage, AIMessageChunk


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


def sse(event_name: str, payload: Mapping[str, object]) -> bytes:
    """Encode one event in the internal chat SSE format."""
    return f"event: {event_name}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n".encode()
