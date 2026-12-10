"""Validation helpers for persisted W3C trace context."""

from __future__ import annotations

import re

_TRACEPARENT_PATTERN = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")


def parse_traceparent(value: str) -> tuple[int, int, int]:
    """Validate and parse a W3C version 00 traceparent."""
    matched = _TRACEPARENT_PATTERN.fullmatch(value)
    if matched is None:
        raise ValueError("traceparent must be a valid W3C version 00 traceparent")
    trace_id = int(matched.group(1), 16)
    span_id = int(matched.group(2), 16)
    flags = int(matched.group(3), 16)
    if trace_id == 0 or span_id == 0:
        raise ValueError("traceparent must be a valid W3C version 00 traceparent")
    return trace_id, span_id, flags
