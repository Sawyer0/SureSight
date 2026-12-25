"""Signed browser sessions with database-backed revocation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import Request
from psycopg import Connection
from starlette.responses import Response

_SESSION_LIFETIME = timedelta(days=14)
SESSION_COOKIE_NAME = "suresight_session"


def create_session(
    connection: Connection[tuple[object, ...]], user_id: UUID, key: bytes, now: datetime
) -> tuple[UUID, str, datetime]:
    """Persist a rotated session and return its signed opaque cookie value."""
    session_id = uuid4()
    expires_at = now + _SESSION_LIFETIME
    nonce = secrets.token_urlsafe(32)
    payload = f"{session_id}.{user_id}.{int(expires_at.timestamp())}.{nonce}"
    encoded = _encode(payload.encode("ascii"))
    signature = _encode(hmac.digest(key, encoded.encode("ascii"), hashlib.sha256))
    token = f"{encoded}.{signature}"
    connection.execute(
        """INSERT INTO app.web_sessions (id, user_id, token_hash, created_at, expires_at)
           VALUES (%s, %s, %s, %s, %s)""",
        (session_id, user_id, _token_hash(token), now, expires_at),
    )
    return session_id, token, expires_at


def issue_session_cookie(
    connection: Connection[tuple[object, ...]],
    user_id: UUID,
    key: bytes,
    now: datetime,
    request: Request,
    response: Response,
) -> None:
    """Rotate the browser session cookie using the shared email/Ring policy."""
    old_token = request.cookies.get(SESSION_COOKIE_NAME)
    if old_token:
        revoke_cookie(connection, old_token, now)
    _, token, expires_at = create_session(connection, user_id, key, now)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        expires=expires_at,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    request.state.user_id = user_id


def authenticate_cookie(
    connection: Connection[tuple[object, ...]], token: str, key: bytes, now: datetime
) -> UUID | None:
    """Verify signature and active DB state before accepting a browser session."""
    try:
        encoded, supplied = token.split(".")
        expected = _encode(hmac.digest(key, encoded.encode("ascii"), hashlib.sha256))
        if not hmac.compare_digest(supplied, expected):
            return None
        session_id, user_id, expiry, nonce = _decode(encoded).decode("ascii").split(".")
        parsed_id, parsed_user = UUID(session_id), UUID(user_id)
        if not nonce or int(expiry) <= int(now.timestamp()):
            return None
    except (ValueError, UnicodeError):
        return None
    row = connection.execute(
        """SELECT user_id FROM app.web_sessions
           WHERE id = %s AND user_id = %s AND token_hash = %s
             AND revoked_at IS NULL AND expires_at > %s""",
        (parsed_id, parsed_user, _token_hash(token), now),
    ).fetchone()
    return parsed_user if row is not None and row[0] == parsed_user else None


def revoke_cookie(connection: Connection[tuple[object, ...]], token: str, now: datetime) -> None:
    """Revoke the matching session token without trusting its embedded identity."""
    connection.execute(
        "UPDATE app.web_sessions SET revoked_at = %s WHERE token_hash = %s AND revoked_at IS NULL",
        (now, _token_hash(token)),
    )


def request_session_token(request: Request, cookie_name: str) -> str | None:
    """Return the raw signed cookie only for revocation or refresh handling."""
    return request.cookies.get(cookie_name)


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
