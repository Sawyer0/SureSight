"""Shared redaction for logs and operator-visible diagnostic payloads."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast

_REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(
    r"(?:authorization|cookie|token|secret|password|signature|credential|"
    r"email|phone|webhook.body|raw.body|message.content|messages|content)",
    re.IGNORECASE,
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE = re.compile(r"(?<![\w:])(?:\+?\d[\d ().-]{7,}\d)(?!\w)")
_AWS_URL = re.compile(r"https?://[^\s\"']+\?(?:[^\s\"']*(?:X-Amz-|Signature=))[^\s\"']*", re.I)
_RING_SECRET = re.compile(
    r"(?i)\b(client_secret|refresh_token|access_token|ring_token|"
    r"appstore_hmac_key|webhook_signing_key)(\s*[:=]\s*)[^\s,;]+"
)
_SIGNATURE = re.compile(r"(?i)\b(sig|signature)(\s*[:=]\s*)[^\s,;]+")
_WEBHOOK_BODY = re.compile(r"(?i)(raw[_ -]?webhook[_ -]?body)\s*[:=]\s*.+")


def redact_sensitive_data(value: Any) -> Any:
    """Return a recursively redacted copy of dictionaries, sequences, and messages."""
    if isinstance(value, Mapping):
        return _redact_mapping(cast(Mapping[Any, Any], value))
    if isinstance(value, list | tuple):
        return _redact_sequence(cast(list[Any] | tuple[Any, ...], value))
    if isinstance(value, str):
        return _redact_text(value)
    if _is_langchain_message(value):
        return _redact_message(value)
    if hasattr(value, "model_dump") and callable(value.model_dump):
        return redact_sensitive_data(value.model_dump())
    return value


def _redact_mapping(value: Mapping[Any, Any]) -> dict[Any, Any]:
    return {
        key: _REDACTED if _is_sensitive_key(key) else redact_sensitive_data(item)
        for key, item in value.items()
    }


def _redact_sequence(value: list[Any] | tuple[Any, ...]) -> list[Any] | tuple[Any, ...]:
    items = [redact_sensitive_data(item) for item in value]
    return tuple(items) if isinstance(value, tuple) else items


def _redact_message(value: Any) -> Any:
    update: dict[str, Any] = {"content": _REDACTED}
    for field_name in ("tool_calls", "additional_kwargs", "response_metadata"):
        if hasattr(value, field_name):
            update[field_name] = redact_sensitive_data(getattr(value, field_name))
    model_copy = getattr(value, "model_copy", None)
    if callable(model_copy):
        return model_copy(update=update)
    copied = value.copy()
    for field_name, field_value in update.items():
        setattr(copied, field_name, field_value)
    return copied


def _is_sensitive_key(key: object) -> bool:
    return isinstance(key, str) and _SENSITIVE_KEY.search(key) is not None


def _is_langchain_message(value: object) -> bool:
    return value.__class__.__module__.startswith("langchain_core.messages") and hasattr(
        value, "content"
    )


def _redact_text(value: str) -> str:
    redacted = _AWS_URL.sub(_REDACTED, value)
    redacted = _BEARER.sub(_REDACTED, redacted)
    redacted = _RING_SECRET.sub(
        lambda match: f"{match.group(1)}{match.group(2)}{_REDACTED}", redacted
    )
    redacted = _SIGNATURE.sub(
        lambda match: f"{match.group(1)}{match.group(2)}{_REDACTED}", redacted
    )
    redacted = _WEBHOOK_BODY.sub(lambda match: f"{match.group(1)}={_REDACTED}", redacted)
    redacted = _EMAIL.sub(_REDACTED, redacted)
    return _PHONE.sub(_REDACTED, redacted)
