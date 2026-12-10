"""Correlation identifiers used by durable worker jobs."""

from __future__ import annotations

import os
import re
import time
from hashlib import sha256

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ULID_PATTERN = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")


def new_ulid() -> str:
    """Create a 26-character Crockford Base32 ULID using the current millisecond time."""
    timestamp_ms = time.time_ns() // 1_000_000
    if timestamp_ms >= 1 << 48:
        raise RuntimeError("The current time cannot be represented as a ULID")
    value = (timestamp_ms << 80) | int.from_bytes(os.urandom(10), "big")
    encoded = ["0"] * 26
    for index in range(25, -1, -1):
        encoded[index] = _CROCKFORD[value & 31]
        value >>= 5
    return "".join(encoded)


def derive_ulid(request_id: str, namespace: str) -> str:
    """Derive a stable, namespace-specific ULID for a durable sub-event."""
    require_ulid(request_id)
    if not namespace:
        raise ValueError("namespace must not be empty")
    timestamp = 0
    for character in request_id[:10]:
        timestamp = (timestamp << 5) | _CROCKFORD.index(character)
    timestamp &= (1 << 48) - 1
    entropy = int.from_bytes(sha256(f"{request_id}:{namespace}".encode()).digest()[:10], "big")
    value = (timestamp << 80) | entropy
    encoded = ["0"] * 26
    for index in range(25, -1, -1):
        encoded[index] = _CROCKFORD[value & 31]
        value >>= 5
    return "".join(encoded)


def require_ulid(value: str) -> str:
    """Validate and return a canonical uppercase ULID string."""
    if not _ULID_PATTERN.fullmatch(value):
        raise ValueError("request_id must be a 26-character Crockford Base32 ULID")
    return value
