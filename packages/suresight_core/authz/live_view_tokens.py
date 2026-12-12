"""Short-lived, signed tickets for browser live-camera sessions."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictInt, ValidationError

from suresight_core.authz.session_tokens import MemberAccessRole
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import new_ulid, require_ulid

LIVE_VIEW_TICKET_TTL_SECONDS = 180
_HEADER = b'{"alg":"HS256","typ":"JWT"}'
_ALLOWED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
LiveViewRole = MemberAccessRole


class LiveViewClaims(BaseModel):
    """Identity and resource binding carried by one live-view ticket."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    iss: Literal["suresight-mcp"]
    aud: Literal["suresight-live-view"]
    jti: str
    iat: StrictInt
    exp: StrictInt
    user_id: UUID
    member_id: UUID
    home_id: UUID
    camera_id: UUID
    role: LiveViewRole
    is_person_at_home: bool
    snapshot_url: str | None = None

    def validate_time_bounds(self, now: int) -> None:
        """Require a short positive lifetime and a canonical nonce."""
        if self.exp <= self.iat or self.exp - self.iat > LIVE_VIEW_TICKET_TTL_SECONDS:
            raise LiveViewTokenError("Live-view ticket lifetime is invalid")
        if self.iat > now + 5 or self.exp <= now:
            raise LiveViewTokenError("Live-view ticket is expired or not yet valid")
        if self.snapshot_url is not None:
            parsed = urlsplit(self.snapshot_url)
            if (
                len(self.snapshot_url) > 4096
                or parsed.scheme != "https"
                or parsed.username is not None
                or parsed.password is not None
                or parsed.hostname is None
                or not (
                    parsed.hostname == "amazonaws.com" or parsed.hostname.endswith(".amazonaws.com")
                )
            ):
                raise LiveViewTokenError("Live-view snapshot URL is invalid")
        try:
            require_ulid(self.jti)
        except ValueError as error:
            raise LiveViewTokenError("Live-view ticket nonce is invalid") from error


class LiveViewTokenError(SureSightError):
    """A malformed, expired, or incorrectly signed live-view ticket."""

    def __init__(self, message: str = "Live-view ticket is invalid") -> None:
        """Create an unauthorized live-view ticket error."""
        super().__init__("LIVE_VIEW_UNAUTHORIZED", message)


def mint_live_view_ticket(
    *,
    signing_key: bytes,
    user_id: UUID,
    member_id: UUID,
    home_id: UUID,
    camera_id: UUID,
    role: LiveViewRole,
    is_person_at_home: bool,
    snapshot_url: str | None = None,
    now: int | None = None,
) -> tuple[str, LiveViewClaims]:
    """Mint a three-minute ticket; callers persist its nonce for one-use enforcement."""
    _validate_key(signing_key)
    issued_at = int(time.time()) if now is None else now
    claims = LiveViewClaims(
        iss="suresight-mcp",
        aud="suresight-live-view",
        jti=new_ulid(),
        iat=issued_at,
        exp=issued_at + LIVE_VIEW_TICKET_TTL_SECONDS,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        camera_id=camera_id,
        role=role,
        is_person_at_home=is_person_at_home,
        snapshot_url=snapshot_url,
    )
    claims.validate_time_bounds(issued_at)
    header = _encode(_HEADER)
    payload = _encode(claims.model_dump_json().encode("utf-8"))
    message = f"{header}.{payload}".encode("ascii")
    token = f"{header}.{payload}.{_encode(hmac.digest(signing_key, message, hashlib.sha256))}"
    return token, claims


def verify_live_view_ticket(
    token: str, signing_key: bytes, *, now: int | None = None
) -> LiveViewClaims:
    """Verify ticket signature, audience, binding fields, and expiry."""
    _validate_key(signing_key)
    parts = token.split(".")
    if len(parts) != 3:
        raise LiveViewTokenError("Live-view ticket format is invalid")
    header, payload, supplied = parts
    header_bytes, payload_bytes, signature_bytes = (
        _decode(part) for part in (header, payload, supplied)
    )
    expected = hmac.digest(signing_key, f"{header}.{payload}".encode("ascii"), hashlib.sha256)
    if not hmac.compare_digest(signature_bytes, expected):
        raise LiveViewTokenError("Live-view ticket signature is invalid")
    try:
        header_value = json.loads(header_bytes)
        if header_value != {"alg": "HS256", "typ": "JWT"}:
            raise ValueError
        claims = LiveViewClaims.model_validate_json(payload_bytes, strict=True)
    except (ValueError, ValidationError) as error:
        raise LiveViewTokenError("Live-view ticket claims are invalid") from error
    claims.validate_time_bounds(int(time.time()) if now is None else now)
    return claims


def _validate_key(signing_key: bytes) -> None:
    """Reject absent or weak signing material."""
    if len(signing_key) < 32:
        raise ValueError("The live-view signing key must contain at least 32 bytes")


def _encode(value: bytes) -> str:
    """Encode bytes as canonical unpadded base64url."""
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    """Decode canonical unpadded base64url data."""
    if not value or any(char not in _ALLOWED for char in value):
        raise LiveViewTokenError("Live-view ticket encoding is invalid")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except ValueError as error:
        raise LiveViewTokenError("Live-view ticket encoding is invalid") from error
    if _encode(decoded) != value:
        raise LiveViewTokenError("Live-view ticket encoding is not canonical")
    return decoded
