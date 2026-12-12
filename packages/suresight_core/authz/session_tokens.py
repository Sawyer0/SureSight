"""Short-lived HMAC-signed identity tokens for the private MCP boundary."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import time
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import require_ulid

MemberAccessRole = Literal["holder", "manager", "circle_member"]
SessionRole = Literal["holder", "manager", "circle_member", "system_agent"]
SessionChannel = Literal["app", "sms", "system"]
_MAX_TTL_SECONDS = 120
_CLOCK_SKEW_SECONDS = 5
_TOKEN_HEADER = b'{"alg":"HS256","typ":"JWT"}'
_BASE64URL_CHARACTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)


class SessionClaims(BaseModel):
    """Verified host identity carried by each private MCP request."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    iss: str
    aud: str
    jti: str
    iat: StrictInt
    exp: StrictInt
    user_id: UUID | None
    member_id: UUID | None
    home_id: UUID | None
    role: SessionRole
    is_person_at_home: bool
    can_look_in: bool
    channel: SessionChannel
    thread_id: str | None = Field(default=None, min_length=1, max_length=254)
    confirmation_id: UUID | None = None
    request_id: str | None = Field(default=None, min_length=26, max_length=26)

    def validate_time_bounds(self, now: int) -> None:
        """Require a positive lifetime no longer than two minutes and bounded skew."""
        if self.exp <= self.iat or self.exp - self.iat > _MAX_TTL_SECONDS:
            raise SessionTokenError("Session token lifetime must be between 1 and 120 seconds")
        if self.iat > now + _CLOCK_SKEW_SECONDS:
            raise SessionTokenError("Session token was issued in the future")
        if self.exp <= now:
            raise SessionTokenError("Session token has expired")
        if self.role == "system_agent":
            if (
                self.user_id is not None
                or self.member_id is not None
                or self.is_person_at_home
            ):
                raise SessionTokenError(
                    "System-agent tokens cannot claim member identity or resident status"
                )
        elif self.user_id is None or self.member_id is None:
            raise SessionTokenError("Member tokens require user and member identifiers")
        try:
            require_ulid(self.jti)
        except ValueError as error:
            raise SessionTokenError("Session token jti must be a ULID") from error
        if self.request_id is not None:
            try:
                require_ulid(self.request_id)
            except ValueError as error:
                raise SessionTokenError("Session request_id must be a ULID") from error


class SessionTokenError(SureSightError):
    """A missing, malformed, expired, or invalid signed session token."""

    def __init__(self, message: str = "Session token is invalid") -> None:
        """Create an unauthorized session-token error."""
        super().__init__("UNAUTHORIZED", message)


class SessionIdentityError(SureSightError):
    """The signed identity no longer matches a current database membership."""

    def __init__(self, message: str = "Session identity is no longer authorized") -> None:
        """Create a forbidden role or membership error."""
        super().__init__("FORBIDDEN_ROLE", message)


class _TokenHeader(BaseModel):
    """Accepted compact-token header format."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    alg: Literal["HS256"]
    typ: Literal["JWT"]


def mint_session_token(claims: SessionClaims, signing_key: bytes) -> str:
    """Serialize and sign identity claims using HMAC-SHA256."""
    _require_signing_key(signing_key)
    claims.validate_time_bounds(int(time.time()))
    header_segment = _encode_segment(_TOKEN_HEADER)
    payload_segment = _encode_segment(claims.model_dump_json().encode("utf-8"))
    signing_input = f"{header_segment}.{payload_segment}".encode("ascii")
    signature = hmac.digest(signing_key, signing_input, hashlib.sha256)
    return f"{header_segment}.{payload_segment}.{_encode_segment(signature)}"


def verify_session_token(
    token: str,
    signing_key: bytes,
    *,
    issuer: str,
    audience: str,
    now: int | None = None,
) -> SessionClaims:
    """Verify signature, token shape, issuer/audience, ULID, and expiry claims."""
    _require_signing_key(signing_key)
    pieces = token.split(".")
    if len(pieces) != 3:
        raise SessionTokenError("Session token must have three compact segments")
    header_bytes, payload_bytes, supplied_signature = (_decode_segment(piece) for piece in pieces)
    signing_input = f"{pieces[0]}.{pieces[1]}".encode("ascii")
    expected_signature = hmac.digest(signing_key, signing_input, hashlib.sha256)
    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise SessionTokenError("Session token signature is invalid")
    try:
        _TokenHeader.model_validate_json(header_bytes, strict=True)
        claims = SessionClaims.model_validate_json(payload_bytes, strict=True)
    except ValidationError as error:
        raise SessionTokenError("Session token claims are invalid") from error
    if claims.iss != issuer or claims.aud != audience:
        raise SessionTokenError("Session token issuer or audience is invalid")
    claims.validate_time_bounds(int(time.time()) if now is None else now)
    return claims


def _require_signing_key(signing_key: bytes) -> None:
    """Reject weak or missing HMAC key material."""
    if len(signing_key) < 32:
        raise ValueError("The MCP session signing key must contain at least 32 bytes")


def _encode_segment(value: bytes) -> str:
    """Encode one compact-token segment without base64 padding."""
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode_segment(value: str) -> bytes:
    """Decode a canonical base64url token segment or fail closed."""
    if not value or any(character not in _BASE64URL_CHARACTERS for character in value):
        raise SessionTokenError("Session token contains an invalid encoding")
    try:
        decoded = base64.b64decode(
            value + "=" * (-len(value) % 4),
            altchars=b"-_",
            validate=True,
        )
    except (binascii.Error, ValueError) as error:
        raise SessionTokenError("Session token contains an invalid encoding") from error
    if _encode_segment(decoded) != value:
        raise SessionTokenError("Session token contains a non-canonical encoding")
    return decoded
