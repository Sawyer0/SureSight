"""Trusted identity extraction shared by authenticated API routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, Request


def trusted_user_id(request: Request) -> UUID:
    """Return the user ID attached by the verified session middleware."""
    value = getattr(request.state, "user_id", None)
    try:
        if isinstance(value, UUID):
            return value
        if isinstance(value, str):
            return UUID(value)
    except ValueError:
        pass
    raise HTTPException(status_code=401, detail="A verified user session is required")


def require_session_key(key: bytes | None) -> bytes:
    """Reject web-auth operations when the signing key is absent or too short."""
    if key is None or len(key) < 32:
        raise HTTPException(status_code=503, detail="Web authentication is not configured")
    return key
